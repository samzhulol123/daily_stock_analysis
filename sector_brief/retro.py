"""Prediction archive + next-session retrospective evaluation.

Every brief stores its structured calls (mainline boards + decisions, low-buy ETFs,
observation stocks, one-liner). On a later run, once a newer trading session has
closed, those calls are scored against the actual board moves / ETF & stock returns,
saved to retro_log.json, and fed back into the next brief as an anti-bias memo.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import decision as _decision
import sources

PREDICTIONS_FILE = "predictions.json"
RETRO_LOG_FILE = "retro_log.json"
RETRO_NOTES_FILE = "retro_notes.json"
MAX_RECORDS = 120
HS300_CODE = "sh000300"
HORIZONS = (1, 3, 5, 10)

_BARS_CACHE: dict[str, list[dict]] = {}


def _load(data_dir: Path, name: str, default):
    path = Path(data_dir) / name
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return default


def _save(data_dir: Path, name: str, payload) -> None:
    path = Path(data_dir) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")


def _norm_code(code: str) -> str:
    c = str(code).strip().lower()
    if c.startswith(("sh", "sz", "bj")):
        return c
    if not re.fullmatch(r"\d{6}", c):
        return ""
    return ("sh" if c.startswith("6") else "sz" if c.startswith(("0", "3")) else "bj") + c


def _plain(text: str) -> str:
    return re.sub(r"\*\*|__", "", str(text or "")).strip()


def _split_sections(body: str) -> dict[str, str]:
    out: dict[str, str] = {}
    parts = re.split(r"(?m)^(?=##\s)", body or "")
    for part in parts:
        m = re.match(r"^##\s*(\d{1,2})", part)
        if m:
            out[m.group(1)] = part
    return out


def _parse_mainline(section: str) -> list[dict]:
    rows = []
    for line in (section or "").splitlines():
        if not line.startswith("###"):
            continue
        head = _plain(line[3:])
        m = re.match(r"^([^（(]+?)\s*[（(](.*)[）)]\s*$", head)
        name = (m.group(1) if m else head).strip()
        meta = m.group(2) if m else ""
        if not name or name in ("弱侧对照",):
            continue
        decision = ""
        dm = re.search(r"决策\s*[:：]\s*([^｜|（(]+)", meta)
        if dm:
            decision = dm.group(1).strip()
            # normalise e.g. "加仓（仅回踩20日线）" -> still bucket as 加仓/观望/减仓
        state = ""
        sm = re.search(r"状态\s*[:：]\s*([^｜|（(]+)", meta)
        if sm:
            state = sm.group(1).strip()
        branch = ""
        bm = re.search(r"(?:子分支|分支)\s*[:：]\s*([^｜|（(]+)", meta)
        if bm:
            branch = bm.group(1).strip()
        rows.append({"board": name, "decision": decision, "state": state, "branch": branch})
    return rows


def _parse_lowbuy(section: str) -> list[dict]:
    rows = []
    for line in (section or "").splitlines():
        if not line.startswith("###"):
            continue
        head = _plain(line[3:])
        m = re.match(r"^([^（(]+?)\s*[（(](.*)[）)]\s*$", head)
        name = (m.group(1) if m else head).strip()
        meta = m.group(2) if m else ""
        if not name:
            continue
        etf = ""
        em = re.search(r"(?:sh|sz|bj)\d{6}", meta, flags=re.I)
        if em:
            etf = em.group(0).lower()
        dm = re.search(r"决策\s*[:：]\s*(加仓|观望|减仓)", meta)
        decision = dm.group(1) if dm else ""
        hm = re.search(r"持有周期\s*[:：]\s*([^｜|]+)", meta)
        hold = hm.group(1).strip() if hm else ""
        rows.append({"board": name, "etf": etf, "decision": decision, "hold": hold,
                     "lb_type": meta.split("｜")[0].replace("类型：", "").replace("类型:", "").strip()})
    return rows


def _parse_ideal_invalid(section: str) -> list[dict]:
    """Parse 07 理想持仓's 失效清单 lines into {board, action, price_note} for retro scoring.

    We only need the board names + whether the brief told holders to reduce/stop; the
    exact wording is kept in price_note for human review.
    """
    rows: list[dict] = []
    in_inval = False
    for line in (section or "").splitlines():
        txt = _plain(line).lstrip("-* ").strip()
        if not txt:
            continue
        if re.match(r"^(?:失效清单|已触发|必须减仓)", txt):
            in_inval = True
            txt = re.sub(r"^(?:失效清单|已触发|必须减仓)[^：:]*[：:]?\s*", "", txt)
        elif re.match(r"^(?:总仓位|进攻仓|防守仓|现金|理想持仓表|合计)", txt):
            in_inval = False
        if not in_inval:
            continue
        m = re.match(r"^([\u4e00-\u9fffA-Za-z0-9（）()·\s]{2,20}?)[：:｜|]\s*(.+)$", txt)
        if m:
            board = re.sub(r"\s+", "", m.group(1))
            rest = m.group(2)
            rows.append({"board": board, "action": rest[:60], "reduce": bool(re.search(r"减仓|止损|清仓|卖出", rest))})
    return rows[:8]


_STOCK_RE = re.compile(r"(?<!\d)(\d{6})\s*([\u4e00-\u9fffA-Za-z*]{1,10})")
_STOCK_RE2 = re.compile(r"([\u4e00-\u9fffA-Za-z]{2,10})\s*[（(]\s*(\d{6})")


def _parse_stocks(body: str) -> list[dict]:
    """Extract code+name pairs from 个股观察 / 观察标的 lines only."""
    out: list[dict] = []
    seen = set()
    for line in (body or "").splitlines():
        if "个股观察" not in line and "观察标的" not in line:
            continue
        clean = _plain(line)
        pairs = [(code, name) for code, name in _STOCK_RE.findall(clean)]
        pairs += [(code, name) for name, code in _STOCK_RE2.findall(clean)]
        for code, name in pairs:
            if code in seen:
                continue
            # skip year-like / pure numeric false positives
            if not code.startswith(("00", "30", "60", "68", "83", "43", "87", "92")):
                continue
            seen.add(code)
            out.append({"code": code, "name": name.rstrip("，。、")})
    return out


def _parse_one_liner(body: str) -> str:
    m = re.search(r"(?m)^\**\s*一句话结论\s*\**\s*[:：]\s*(.+)$", body or "")
    if not m:
        m = re.search(r"(?m)^##\s*01[^\n]*\n+(.+?)(?:\n##|\Z)", body or "", flags=re.S)
        if m:
            return _plain(m.group(1).splitlines()[0])[:120]
        return ""
    return _plain(m.group(1))[:120]


def _parse_scenarios(body: str) -> list[str]:
    out = []
    for line in (body or "").splitlines():
        s = _plain(line).lstrip("- ").strip()
        if s.startswith(("基准情景", "乐观情景", "悲观情景", "主线判定", "上期跟踪")):
            out.append(s[:180])
    return out[:5]


def _structured_mainline(ctx: dict) -> list[dict]:
    """Fallback structured calls from ctx when 05 markdown has no cards (e.g. template mode)."""
    flow = ctx.get("defensive_flow") or {}
    regime = ctx.get("market_regime") or {}
    rows = []
    for r in (ctx.get("mainline_rank") or []):
        if not r.get("eligible") or not r.get("name"):
            continue
        res = _decision.resolve_decision(
            bias="",
            pct=r.get("pct"), main=r.get("main"), main5=r.get("main5"),
            main20=r.get("main20"),
            up_ratio=((r.get("up") or 0) / r.get("total") * 100) if r.get("total") else None,
            hot_regime=bool(regime.get("hot")), washed_out=bool(regime.get("washed_out")),
            defensive_gate=bool(flow.get("growth_gate")) and _decision.is_growth_board(r.get("name") or ""),
            single_leader=bool(r.get("single_leader_risk")),
            lowbuy=False,
        )
        rows.append({"board": r["name"], "decision": res["decision"], "state": "",
                     "branch": str(r.get("kind") or "")})
        if len(rows) >= 2:
            break
    return rows


def _structured_lowbuy(ctx: dict) -> list[dict]:
    """Fallback structured calls from the low-buy queue when 06 markdown has no cards."""
    flow = ctx.get("defensive_flow") or {}
    regime = ctx.get("market_regime") or {}
    rows = []
    source = list(ctx.get("lowbuy_queue") or []) or list(ctx.get("lowbuy_candidates") or [])
    if not source:
        source = [{"board": name, **(info or {})} for name, info in (ctx.get("lowbuy_etfs") or {}).items()]
    for info in source:
        board = str((info or {}).get("board") or (info or {}).get("name") or "")
        if not board or _decision.is_defensive_board(board):
            continue
        if flow.get("growth_gate") and _decision.growth_gate_blocks(board):
            continue
        res = _decision.resolve_decision(
            pct=info.get("pct"), main=info.get("main"), main5=info.get("main5"),
            main20=info.get("main20"),
            hot_regime=bool(regime.get("hot")), washed_out=bool(regime.get("washed_out")),
            lowbuy=True,
        )
        rows.append({"board": board, "etf": "",
                     "lb_type": str(info.get("status") or res.get("entry_type") or "回踩承接"),
                     "decision": res.get("decision"),
                     "hold": info.get("hold") or ""})
        if len(rows) >= 3:
            break
    return rows


def _theme_group_snap(ctx: dict) -> dict:
    linkage = ctx.get("theme_linkage") or {}
    groups = linkage.get("groups") or {}
    out = {}
    for name, row in groups.items():
        if not isinstance(row, dict):
            continue
        out[name] = {"pct": row.get("pct"), "main": row.get("main"),
                     "leader_pct": row.get("leader_pct"),
                     "leaders": [x.get("name") for x in (row.get("leaders") or [])[:3]]}
    return out


def _radar_calls(ctx: dict) -> list[dict]:
    out = []
    tariff = ctx.get("tariff_radar") or {}
    if tariff.get("active"):
        boards = [x.get("name") for x in ((tariff.get("boards") or {}).get("leaders") or []) if x.get("name")]
        out.append({
            "kind": "tariff",
            "state": tariff.get("state"),
            "boards": boards or ["工业金属", "铜概念", "有色金属"],
            "text": ((tariff.get("hits") or [{}])[0] or {}).get("text", "")[:120],
        })
    for it in ctx.get("lead_radar") or []:
        if it.get("priced_in"):
            continue
        if (it.get("score") or 0) < 5:
            continue
        out.append({
            "kind": it.get("kind") or "lead",
            "state": "未计价",
            "boards": it.get("boards") or [],
            "text": str(it.get("text") or "")[:120],
        })
        if len(out) >= 6:
            break
    return out


def _mentioned_themes(body: str, ctx: dict) -> list[str]:
    text = _plain(body)
    hits = []
    for group, keys in _decision.THEME_GROUPS.items():
        if group in text or any(k in text for k in keys):
            hits.append(group)
    one = _parse_one_liner(body)
    for group in _decision.THEME_GROUPS:
        if group not in hits and any(k in one for k in _decision.THEME_GROUPS[group]):
            hits.append(group)
    return hits


def _group_actual(board_map: dict, group: str) -> dict:
    keys = _decision.THEME_GROUPS.get(group) or ()
    members = [r for name, r in board_map.items() if any(k in name for k in keys)]
    pcts = [float(r["pct"]) for r in members if r.get("pct") is not None]
    leader = max(members, key=lambda r: r.get("pct") or -999) if members else {}
    return {
        "group": group,
        "pct": round(sum(pcts) / len(pcts), 2) if pcts else None,
        "leader": leader.get("name"),
        "leader_pct": round(float(leader["pct"]), 2) if leader.get("pct") is not None else None,
        "n": len(members),
    }


def save_prediction(data_dir: Path, title_date: str, session: str, board_date: str,
                    body: str, ctx: dict) -> None:
    """Parse and store one brief's calls. Deduplicated by (board_date, session).

    Markdown parsing is primary; if the body is a template fallback (no 05/06 cards),
    record structured calls directly from ctx so the retro loop never goes empty.
    """
    sections = _split_sections(body)
    mainline = _parse_mainline(sections.get("05", ""))
    lowbuy = _parse_lowbuy(sections.get("06", ""))
    if not mainline:
        mainline = _structured_mainline(ctx)
    if not lowbuy:
        lowbuy = _structured_lowbuy(ctx)
    etfs = ctx.get("lowbuy_etfs") or {}
    techs = ctx.get("stock_techs") or {}
    for row in lowbuy:
        info = etfs.get(row["board"]) or {}
        if not row.get("etf") and info.get("code"):
            row["etf"] = str(info.get("code")).lower()
        row["base_close"] = info.get("close")
        row["ma20"] = info.get("ma20")
        row["high20"] = info.get("high20")
    stocks = _parse_stocks(body)
    for s in stocks:
        info = techs.get(s["code"]) or {}
        s["base_close"] = info.get("close")
        s["ma20"] = info.get("ma20")
        s["high20"] = info.get("high20")
    flow = ctx.get("defensive_flow") or {}
    regime = ctx.get("market_regime") or {}
    record = {
        "id": f"{board_date}#{session}",
        "date": title_date,
        "session": session,
        "board_date": board_date,
        "generated": ctx.get("brief_time") or ctx.get("generated"),
        "one_liner": _parse_one_liner(body),
        "mainline": mainline,
        "lowbuy": lowbuy,
        "stocks": stocks,
        "scenarios": _parse_scenarios(body),
        "defensive_level": flow.get("level"),
        "growth_gate": bool(flow.get("growth_gate")),
        "regime_phase": regime.get("phase"),
        # keep the raw 07 section text so evaluation can parse the invalid/reduce list
        "ideal_invalid_raw": sections.get("07", "")[:4000],
        "theme_groups": _theme_group_snap(ctx),
        "radar_calls": _radar_calls(ctx),
        "mentioned": _mentioned_themes(body, ctx),
    }
    preds = _load(data_dir, PREDICTIONS_FILE, [])
    preds = [p for p in preds if p.get("id") != record["id"]]
    preds.append(record)
    preds.sort(key=lambda p: (str(p.get("board_date") or ""), str(p.get("session") or "")))
    _save(data_dir, PREDICTIONS_FILE, preds[-MAX_RECORDS:])


def _bars_for(code: str) -> list[dict]:
    """Daily bars with a per-run cache so multi-horizon scoring does not refetch."""
    pref = _norm_code(code)
    if not pref:
        return []
    if pref in _BARS_CACHE:
        return _BARS_CACHE[pref]
    try:
        bars = sources._etf_kline(pref, days=80)
    except Exception:  # noqa: BLE001
        bars = []
    _BARS_CACHE[pref] = bars or []
    return _BARS_CACHE[pref]


def _kline_pct(code: str, eval_date: str, horizon: int = 1) -> dict | None:
    """Return the eval_date bar pct/close/low/high plus 1/3/5/10d cumulative pcts.

    `horizon` > 1 measures the cumulative move from the bar before the base date to
    `horizon` bars later, so swing low-buy calls are judged on their holding period,
    not just the next day.
    """
    bars = _bars_for(code)
    if len(bars) < 2:
        return None
    for i in range(len(bars) - 1, 0, -1):
        if str(bars[i].get("date")) != eval_date:
            continue
        prev = bars[i - 1]["close"]
        cur = bars[i]
        out = {
            "pct": round((cur["close"] / prev - 1) * 100, 2) if prev else None,
            "close": round(cur["close"], 3),
            "low": round(cur.get("low", cur["close"]), 3),
            "high": round(cur.get("high", cur["close"]), 3),
        }
        for h in HORIZONS:
            if i + h - 1 < len(bars):
                later = bars[i + h - 1]
                out[f"pct_{h}d"] = round((later["close"] / prev - 1) * 100, 2) if prev else None
        return out
    return None


def _benchmark_returns(eval_date: str) -> dict:
    """Cumulative HS300 move over 1/3/5/10 days after the evaluation date."""
    bars = _bars_for(HS300_CODE)
    out: dict = {}
    if len(bars) < 2:
        return out
    for i in range(len(bars) - 1, 0, -1):
        if str(bars[i].get("date")) != eval_date:
            continue
        prev = bars[i - 1]["close"]
        for h in HORIZONS:
            if i + h - 1 < len(bars):
                later = bars[i + h - 1]
                out[f"pct_{h}d"] = round((later["close"] / prev - 1) * 100, 2) if prev else None
        return out
    return out


def _benchmark(snapshot: dict) -> dict:
    out = {}
    for idx in snapshot.get("indices") or []:
        if idx.get("name") in ("上证指数", "深证成指", "创业板指") and idx.get("pct") is not None:
            out[idx["name"]] = round(float(idx["pct"]), 2)
    return out


def _halfday_board_map(halfday: dict, day: str, window: str) -> dict:
    boards = (((halfday or {}).get(day) or {}).get(window) or {}).get("boards") or {}
    out = {}
    for name, row in boards.items():
        if isinstance(row, dict):
            out[name] = {"name": name, "pct": row.get("pct"), "main": row.get("main")}
    return out


def evaluate_pending(data_dir: Path, snapshot_date: str, today: dict, history: list[dict],
                     evaluate: bool = True, session: str = "", halfday: dict | None = None,
                     title_date: str = "") -> list[dict]:
    """Score premarket calls on that day's morning tape, midday calls on the afternoon tape."""
    if not evaluate:
        return []
    preds = _load(data_dir, PREDICTIONS_FILE, [])
    log = _load(data_dir, RETRO_LOG_FILE, [])
    done = {r.get("id") for r in log if r.get("id")}
    snaps: list[dict] = [h for h in history if h.get("date")] + [today]
    snaps = [s for s in snaps if s.get("date")]
    halfday = halfday or {}
    new_records = []
    for pred in preds:
        pid = pred.get("id")
        pdate = str(pred.get("board_date") or "")
        psess = str(pred.get("session") or "")
        ptitle = str(pred.get("date") or "")
        if not pid or pid in done:
            continue
        window = "next_session"
        eval_date = ""
        board_map = {}
        snap = today
        later = []
        if session and psess in ("premarket", "midday") and ptitle:
            # Half-day windows: premarket -> AM, midday -> PM. Do not use next-day close.
            if psess == "premarket" and session == "midday" and ptitle == (title_date or snapshot_date):
                window = "am"
                eval_date = ptitle
                board_map = _halfday_board_map(halfday, ptitle, "am")
                if not board_map:
                    for r in (today.get("industries") or []) + (today.get("concepts") or []):
                        if r.get("name"):
                            board_map[r["name"]] = r
            elif psess == "premarket" and session in ("postmarket", "evening") and ptitle == (title_date or snapshot_date):
                window = "am"
                eval_date = ptitle
                board_map = _halfday_board_map(halfday, ptitle, "am")
            elif psess == "midday" and session in ("postmarket", "evening") and ptitle == (title_date or snapshot_date):
                window = "pm"
                eval_date = ptitle
                board_map = _halfday_board_map(halfday, ptitle, "pm")
            elif psess == "midday" and session == "premarket":
                window = "pm"
                eval_date = ptitle
                board_map = _halfday_board_map(halfday, ptitle, "pm")
            else:
                continue
            if not board_map or not eval_date:
                continue
        else:
            if not pdate or pdate >= snapshot_date:
                continue
            later = sorted((s for s in snaps if str(s.get("date")) > pdate), key=lambda s: str(s.get("date")))
            if not later:
                continue
            snap = later[0]
            eval_date = str(snap.get("date"))
            if eval_date > snapshot_date:
                continue
            for r in (snap.get("industries") or []) + (snap.get("concepts") or []):
                if r.get("name"):
                    board_map[r["name"]] = r
        ml_out = []
        for m in pred.get("mainline") or []:
            row = board_map.get(m.get("board"))
            ml_out.append({
                "board": m.get("board"), "decision": m.get("decision"),
                "pct": round(float(row.get("pct")), 2) if row and row.get("pct") is not None else None,
                "main": round(float(row.get("main")), 2) if row and row.get("main") is not None else None,
            })
        bench_h = _benchmark_returns(eval_date)
        lb_out = []
        for lb in pred.get("lowbuy") or []:
            row = board_map.get(lb.get("board"))
            etf_px = _kline_pct(lb.get("etf"), eval_date) if lb.get("etf") and window == "next_session" else None
            row_out = {
                "board": lb.get("board"), "etf": lb.get("etf"),
                "decision": lb.get("decision"),
                "hold": lb.get("hold") or "",
                "window": window,
                "board_pct": round(float(row.get("pct")), 2) if row and row.get("pct") is not None else None,
                "etf_pct": etf_px.get("pct") if etf_px else None,
                "etf_pct_3d": etf_px.get("pct_3d") if etf_px else None,
                "etf_pct_5d": etf_px.get("pct_5d") if etf_px else None,
                "etf_pct_10d": etf_px.get("pct_10d") if etf_px else None,
                "etf_close": etf_px.get("close") if etf_px else None,
                "below_ma20": (etf_px["close"] < lb.get("ma20")) if etf_px and lb.get("ma20") else None,
            }
            # Excess vs HS300 tracks whether the pick beat simply holding the index.
            for h in HORIZONS:
                ret = row_out.get("etf_pct" if h == 1 else f"etf_pct_{h}d")
                bm = bench_h.get(f"pct_{h}d")
                if ret is not None and bm is not None:
                    row_out["excess_1d" if h == 1 else f"excess_{h}d"] = round(float(ret) - float(bm), 2)
            lb_out.append(row_out)
        st_out = []
        for s in pred.get("stocks") or []:
            px = _kline_pct(s.get("code"), eval_date)
            st_out.append({
                "code": s.get("code"), "name": s.get("name"),
                "pct": px.get("pct") if px else None,
                "pct_5d": px.get("pct_5d") if px else None,
                "close": px.get("close") if px else None,
            })
        rec = {
            "id": pid,
            "date": pred.get("date"),
            "session": pred.get("session"),
            "board_date": pdate,
            "eval_date": eval_date,
            "window": window,
            "gap_days": max(len(later) - 1, 0),
            "one_liner": pred.get("one_liner"),
            "mainline": ml_out,
            "lowbuy": lb_out,
            "stocks": st_out,
            "benchmark": _benchmark(snap),
            "benchmark_horizons": bench_h,
        }
        if pred.get("defensive_level"):
            rec["defensive_level"] = pred.get("defensive_level")
        if pred.get("growth_gate") is not None:
            rec["growth_gate"] = bool(pred.get("growth_gate"))
        # 07 失效清单: score the boards we told holders to reduce/stop so the retro
        # can tell whether cutting was right (next-day return of those boards).
        inv_out = []
        for inv in _parse_ideal_invalid(pred.get("ideal_invalid_raw") or ""):
            row = board_map.get(inv["board"])
            inv_out.append({
                "board": inv["board"], "action": inv.get("action"),
                "reduce": inv.get("reduce"),
                "pct": round(float(row.get("pct")), 2) if row and row.get("pct") is not None else None,
            })
        if inv_out:
            rec["ideal_invalid"] = inv_out
        group_actual = []
        missed = []
        mentioned = set(pred.get("mentioned") or [])
        one = str(pred.get("one_liner") or "")
        ml_boards = " ".join(str(m.get("board") or "") for m in (pred.get("mainline") or []))
        lb_boards = " ".join(str(m.get("board") or "") for m in (pred.get("lowbuy") or []))
        said = one + ml_boards + lb_boards
        for group in _decision.THEME_GROUPS:
            actual = _group_actual(board_map, group)
            group_actual.append(actual)
            surged = (actual.get("pct") or 0) >= 3 or (actual.get("leader_pct") or 0) >= 4
            named = group in mentioned or any(k in said for k in (_decision.THEME_GROUPS.get(group) or ()))
            if surged and not named:
                missed.append({
                    "group": group,
                    "pct": actual.get("pct"),
                    "leader": actual.get("leader"),
                    "leader_pct": actual.get("leader_pct"),
                    "note": f"上期未点到{group}，次日组涨幅 {actual.get('pct')}%，领涨 {actual.get('leader')} {actual.get('leader_pct')}%",
                })
        if group_actual:
            rec["group_actual"] = group_actual
        if missed:
            rec["missed_groups"] = missed
        radar_out = []
        bench_1d = (bench_h or {}).get("pct_1d")
        if bench_1d is None:
            bench_1d = (rec.get("benchmark") or {}).get("上证指数")
        for call in pred.get("radar_calls") or []:
            boards = call.get("boards") or []
            pcts = []
            for bn in boards:
                row = board_map.get(bn)
                if row and row.get("pct") is not None:
                    pcts.append(float(row["pct"]))
            avg = round(sum(pcts) / len(pcts), 2) if pcts else None
            excess = round(avg - float(bench_1d), 2) if avg is not None and bench_1d is not None else None
            radar_out.append({
                "kind": call.get("kind"), "state": call.get("state"),
                "boards": boards, "avg_pct": avg, "excess": excess,
                "hit": bool(avg is not None and avg > 0),
            })
        if radar_out:
            rec["radar_outcomes"] = radar_out
        log.append(rec)
        new_records.append(rec)
    if new_records:
        log.sort(key=lambda r: (str(r.get("eval_date") or ""), str(r.get("id") or "")))
        _save(data_dir, RETRO_LOG_FILE, log[-MAX_RECORDS:])
    return new_records


def refresh_holding_windows(log: list[dict]) -> list[dict]:
    """Fill 3d/5d/10d low-buy ETF returns and HS300 excess once enough bars exist.

    Low-buy plans carry a 5~10 trading-day holding period (policy 1~4 weeks), so a
    single next-day verdict is too short. This refreshes old records from klines and
    leaves missing windows blank until the data is available.
    """
    changed = False
    for rec in log[-80:]:
        eval_date = str(rec.get("eval_date") or "")
        if not eval_date:
            continue
        bench_h = rec.get("benchmark_horizons")
        if not isinstance(bench_h, dict) or not any(f"pct_{h}d" in bench_h for h in HORIZONS):
            bench_h = _benchmark_returns(eval_date)
            if bench_h:
                rec["benchmark_horizons"] = bench_h
                changed = True
        for lb in rec.get("lowbuy") or []:
            etf = lb.get("etf")
            if not etf:
                continue
            px = None
            for key, horizon in (("etf_pct_3d", 3), ("etf_pct_5d", 5), ("etf_pct_10d", 10)):
                if lb.get(key) is not None:
                    continue
                if px is None:
                    px = _kline_pct(etf, eval_date, horizon)
                if px and px.get(f"pct_{horizon}d") is not None:
                    lb[key] = px.get(f"pct_{horizon}d")
                    changed = True
            for suffix, base_key in (("1d", "etf_pct"), ("3d", "etf_pct_3d"),
                                     ("5d", "etf_pct_5d"), ("10d", "etf_pct_10d")):
                ex_key = "excess_1d" if suffix == "1d" else f"excess_{suffix}"
                if lb.get(ex_key) is not None:
                    continue
                ret = lb.get(base_key)
                bm = bench_h.get("pct_1d" if suffix == "1d" else f"pct_{suffix}")
                if ret is not None and bm is not None:
                    lb[ex_key] = round(float(ret) - float(bm), 2)
                    changed = True
    return log if changed else log


def _bucket_decision(decision: str) -> str:
    d = str(decision or "")
    if "减仓" in d:
        return "减仓"
    if "加仓" in d:
        return "加仓"
    if "观望" in d:
        return "观望"
    return "其他"


def compute_stats(log: list[dict], window: int = 24) -> dict:
    recent = log[-window:]
    dec: dict[str, dict] = {}
    lb_pcts, lb_3d, lb_5d, lb_10d = [], [], [], []
    lb_ex1, lb_ex3, lb_ex5, lb_ex10 = [], [], [], []
    st_pcts, rels = [], []
    def_notes: dict[str, list[float]] = {}
    lb_dec: dict[str, list[float]] = {}
    for rec in recent:
        bench = rec.get("benchmark") or {}
        b = bench.get("创业板指")
        if b is None:
            b = bench.get("上证指数")
        for m in rec.get("mainline") or []:
            pct = m.get("pct")
            if pct is None:
                continue
            k = _bucket_decision(m.get("decision"))
            item = dec.setdefault(k, {"n": 0, "wins": 0, "sum": 0.0})
            item["n"] += 1
            item["sum"] += pct
            # hit: 加仓 wants pct>0; 减仓 wants pct<0; 观望 is a hit when it does not run away (pct<=1)
            if k == "加仓" and pct > 0:
                item["wins"] += 1
            elif k == "减仓" and pct < 0:
                item["wins"] += 1
            elif k == "观望" and pct <= 1:
                item["wins"] += 1
        for lb in rec.get("lowbuy") or []:
            if lb.get("window") in ("am", "pm"):
                pct = lb.get("board_pct")
            else:
                pct = lb.get("etf_pct") if lb.get("etf_pct") is not None else lb.get("board_pct")
            if pct is not None:
                lb_pcts.append(pct)
                dk = str(lb.get("decision") or "其他") or "其他"
                lb_dec.setdefault(dk, []).append(float(pct))
            if lb.get("etf_pct_3d") is not None:
                lb_3d.append(float(lb["etf_pct_3d"]))
            if lb.get("etf_pct_5d") is not None:
                lb_5d.append(float(lb["etf_pct_5d"]))
            if lb.get("etf_pct_10d") is not None:
                lb_10d.append(float(lb["etf_pct_10d"]))
            for key, bucket in (("excess_1d", lb_ex1), ("excess_3d", lb_ex3),
                                ("excess_5d", lb_ex5), ("excess_10d", lb_ex10)):
                if lb.get(key) is not None:
                    bucket.append(float(lb[key]))
        for s in rec.get("stocks") or []:
            pct = s.get("pct")
            if pct is not None:
                st_pcts.append(pct)
                if b is not None:
                    rels.append(pct - b)
        lvl = rec.get("defensive_level")
        if lvl:
            for lb in rec.get("lowbuy") or []:
                pct = lb.get("etf_pct") if lb.get("etf_pct") is not None else lb.get("board_pct")
                if pct is not None:
                    def_notes.setdefault(str(lvl), []).append(float(pct))
    dec_out = {}
    for k, v in dec.items():
        dec_out[k] = {
            "n": v["n"],
            "hit_rate": round(v["wins"] / v["n"] * 100, 1) if v["n"] else None,
            "avg_pct": round(v["sum"] / v["n"], 2) if v["n"] else None,
        }

    def agg(vals: list[float]) -> dict | None:
        if not vals:
            return None
        return {
            "n": len(vals),
            "win_rate": round(sum(1 for x in vals if x > 0) / len(vals) * 100, 1),
            "avg_pct": round(sum(vals) / len(vals), 2),
        }

    return {
        "records": len(log),
        "recent_records": len(recent),
        "mainline_by_decision": dec_out,
        "lowbuy_next_day": agg(lb_pcts),
        "lowbuy_3d": agg(lb_3d),
        "lowbuy_5d": agg(lb_5d),
        "lowbuy_10d": agg(lb_10d),
        "lowbuy_excess_1d": agg(lb_ex1),
        "lowbuy_excess_3d": agg(lb_ex3),
        "lowbuy_excess_5d": agg(lb_ex5),
        "lowbuy_excess_10d": agg(lb_ex10),
        "lowbuy_by_decision": {k: agg(v) for k, v in lb_dec.items()},
        "lowbuy_by_defensive_level": {k: agg(v) for k, v in def_notes.items()},
        "lowbuy_loss_rate": round(sum(1 for x in lb_pcts if x < 0) / len(lb_pcts) * 100, 1) if lb_pcts else None,
        "stock_pick_next_day": agg(st_pcts),
        "stock_excess_vs_index": agg(rels),
        # 追涨杀跌诊断：低吸次日亏损比例高、或"加仓"决策次日胜率低，说明在追涨
        "chase_penalty": (
            "低吸推荐次日亏损比例偏高，说明左侧买得太早或选错方向，需要更严格的触发确认"
            if lb_pcts and sum(1 for x in lb_pcts if x < 0) / len(lb_pcts) >= 0.45 else None
        ),
        # 换方向成本：昨日 06 的低吸方向次日表现 vs 今日新推方向，用来提示"不要因为
        # 昨天提示的没涨就换方向"。只在有相邻两期记录时才有值。
        "direction_switch": _direction_switch(recent),
        "group_miss_counts": _group_miss_counts(recent),
        "radar_next_day": _radar_stats(recent),
    }


def _group_miss_counts(recent: list[dict]) -> dict:
    counts: dict[str, int] = {}
    for rec in recent:
        for miss in rec.get("missed_groups") or []:
            g = miss.get("group") or ""
            if g:
                counts[g] = counts.get(g, 0) + 1
    return counts


def _radar_stats(recent: list[dict]) -> dict | None:
    hits, excesses = [], []
    for rec in recent:
        for row in rec.get("radar_outcomes") or []:
            if row.get("avg_pct") is None:
                continue
            hits.append(1 if row.get("hit") else 0)
            if row.get("excess") is not None:
                excesses.append(float(row["excess"]))
    if not hits:
        return None
    return {
        "n": len(hits),
        "win_rate": round(sum(hits) / len(hits) * 100, 1),
        "avg_excess": round(sum(excesses) / len(excesses), 2) if excesses else None,
    }


def _direction_switch(recent: list[dict]) -> dict | None:
    if len(recent) < 2:
        return None
    prev, cur = recent[-2], recent[-1]
    prev_lb = [x.get("board") for x in (prev.get("lowbuy") or []) if x.get("board")]
    cur_lb = [x.get("board") for x in (cur.get("lowbuy") or []) if x.get("board")]
    held = [b for b in prev_lb if b in cur_lb]
    dropped = [b for b in prev_lb if b not in cur_lb]
    if not dropped and not held:
        return None
    prev_ret = {}
    for x in prev.get("lowbuy") or []:
        r = x.get("etf_pct") if x.get("etf_pct") is not None else x.get("board_pct")
        if x.get("board") and r is not None:
            prev_ret[x["board"]] = round(float(r), 2)
    return {
        "prev_board_date": prev.get("board_date"),
        "kept": held[:6],
        "dropped": dropped[:6],
        "dropped_next_day": {b: prev_ret[b] for b in dropped[:6] if b in prev_ret},
        "note": "被换掉的昨日低吸方向次日涨跌如上；若为正=卖飞/换错，若为负=换对。用来提醒别因一天价格波动换方向。",
    }


def load_notes(data_dir: Path) -> list[dict]:
    return _load(data_dir, RETRO_NOTES_FILE, [])


def save_lesson(data_dir: Path, eval_date: str, lesson: str) -> None:
    text = str(lesson or "").strip()
    if not text:
        return
    notes = load_notes(data_dir)
    notes = [n for n in notes if n.get("date") != eval_date]
    notes.append({"date": eval_date, "lesson": text[:2500]})
    notes.sort(key=lambda n: str(n.get("date") or ""))
    _save(data_dir, RETRO_NOTES_FILE, notes[-12:])


def build_retro(data_dir: Path, snapshot_date: str, today: dict, history: list[dict],
                evaluate: bool = True, session: str = "", halfday: dict | None = None,
                title_date: str = "") -> dict:
    """Evaluate pending predictions and return the compact context block for the LLM."""
    new_records = evaluate_pending(
        data_dir, snapshot_date, today, history, evaluate=evaluate,
        session=session, halfday=halfday, title_date=title_date,
    )
    log = _load(data_dir, RETRO_LOG_FILE, [])
    if log:
        log = refresh_holding_windows(log)
        _save(data_dir, RETRO_LOG_FILE, log[-MAX_RECORDS:])
    notes = load_notes(data_dir)
    # Keep the 3 most recent eval dates so the analyst sees concrete hits/misses.
    by_date: dict[str, list[dict]] = {}
    for rec in log:
        by_date.setdefault(str(rec.get("eval_date") or ""), []).append(rec)
    recent_dates = sorted(by_date.keys(), reverse=True)[:3]
    evaluated = []
    for d in reversed(recent_dates):
        evaluated.extend(by_date[d])
    try:
        import portfolio as _pf
        pstats = _pf.stats()
    except Exception:  # noqa: BLE001
        pstats = {}
    out = {
        "evaluated": evaluated[-6:],
        "stats": compute_stats(log),
        "portfolio_stats": pstats,
        "lessons": [{"date": n.get("date"), "lesson": n.get("lesson")} for n in notes[-2:]],
        "new_evaluations": len(new_records),
    }
    if not log:
        out["note"] = "暂无历史预测可对照：系统从现在开始自动记录每期判断，下一次运行起产生对照。"
    return out
