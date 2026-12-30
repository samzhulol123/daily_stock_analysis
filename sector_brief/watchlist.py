"""User watchlist and real-holding health check (daily, dynamic).

Why this module exists
----------------------
The user changes real holdings almost every day, so the brief must not hardwire a
portfolio. Instead each run reads `data/sector_brief/user_watchlist.json` (holdings +
themes to watch) and evaluates them against *today's* data:
- holdings: MA5/MA20 position, daily/5d main flow, defensive rotation gate, stop/PNL;
- watch themes: entry window near MA20, breakout, breakdown, crowding;
- alerts are dynamic thresholds (MA20 break, 3% single-day drop, main outflow, defense
  rotation), never fixed price alerts.

No LLM, no network here: callers pass context + ETF indicators.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

try:
    import decision as _decision
except Exception:  # pragma: no cover - allows package-style import
    from . import decision as _decision

ROOT = Path(__file__).resolve().parent
if (ROOT.parent / ".github").exists():
    DEFAULT_DATA = ROOT.parent / "data" / "sector_brief"
else:
    DEFAULT_DATA = ROOT / "data"
FILE_NAME = "user_watchlist.json"

DEFAULT_THEMES = [
    {"name": "光模块", "board": "共封装光模块(CPO）", "code": "sh515880"},
    {"name": "半导体", "board": "半导体产业", "code": "sh512480"},
    {"name": "人形机器人", "board": "人形机器人", "code": "sh562500"},
    {"name": "电池", "board": "电池", "code": "sz159755"},
]


def _f(v) -> float | None:
    try:
        if v is None or v == "":
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def _stock_radar_batch(codes: list[str]) -> dict[str, tuple[str, float, float]]:
    """One multi-symbol Tencent qt call -> {code: (name, close, pct)}."""
    import sources
    out: dict[str, tuple[str, float, float]] = {}
    wanted = [str(c).strip().lower() for c in codes or [] if str(c or "").strip()]
    if not wanted:
        return out
    try:
        raw = sources.http("https://qt.gtimg.cn/q=" + ",".join(wanted), timeout=10).decode("gbk", "replace")
        for chunk in raw.split(";"):
            if "~" not in chunk:
                continue
            m = re.search(r'v_(\w+)="([^"]*)"', chunk)
            if not m:
                continue
            code = m.group(1).lower()
            p = m.group(2).split("~")
            if code not in wanted or len(p) <= 34:
                continue
            try:
                close = float(p[3])
                prev = float(p[4])
            except (TypeError, ValueError):
                continue
            out[code] = (
                p[1],
                round(close, 3),
                round((close / prev - 1) * 100, 2) if prev else None,
            )
    except Exception:  # noqa: BLE001
        pass
    return out


def _stock_quote(code: str, seed: tuple[str, float, float] | None = None) -> dict:
    """Best-effort A-share stock quote via Tencent (close/pct/ret5 from daily bars).

    `seed` (name, close, pct) from `_stock_radar_batch` avoids the per-stock qt request.
    """
    import sources
    out: dict = {}
    if seed:
        name, close, pct = seed
        if close is not None:
            out = {"name": name, "close": close, "pct": pct}
    else:
        try:
            raw = sources.http(f"https://qt.gtimg.cn/q={code}", timeout=10).decode("gbk", "replace")
            m = re.search(r'"([^"]*)"', raw)
            if m:
                p = m.group(1).split("~")
                if len(p) > 34:
                    close = float(p[3])
                    prev = float(p[4])
                    out = {"name": p[1], "close": round(close, 3),
                           "pct": round((close / prev - 1) * 100, 2) if prev else None}
        except Exception:  # noqa: BLE001
            pass
    try:
        rows = sources._tencent_kline_bars(code, days=30)
        if len(rows) >= 6:
            closes = [b["close"] for b in rows]
            out.setdefault("close", round(closes[-1], 3))
            out.setdefault("pct", round((closes[-1] / closes[-2] - 1) * 100, 2))
            out["ret5"] = round((closes[-1] / closes[-6] - 1) * 100, 2)
            out["ma5"] = round(sum(closes[-5:]) / 5, 3)
            out["ma20"] = round(sum(closes[-20:]) / 20, 3) if len(closes) >= 20 else None
        elif len(rows) >= 20:
            closes = [b["close"] for b in rows]
            out.setdefault("close", round(closes[-1], 3))
            out["ma5"] = round(sum(closes[-5:]) / 5, 3)
            out["ma20"] = round(sum(closes[-20:]) / 20, 3)
    except Exception:  # noqa: BLE001
        pass
    return out


def stock_quotes(codes: list[str]) -> dict[str, dict]:
    """Fetch quotes for many A-share codes concurrently (same result shape as _stock_quote)."""
    import concurrent.futures

    wanted = list(dict.fromkeys(str(c).strip().lower() for c in codes or [] if str(c or "").strip()))
    if not wanted:
        return {}
    radar = _stock_radar_batch(wanted)  # 1 request instead of N for the real-time leg
    out: dict[str, dict] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(wanted))) as ex:
        futs = {ex.submit(_stock_quote, c, radar.get(c)): c for c in wanted}
        for fut in concurrent.futures.as_completed(futs):
            code = futs[fut]
            try:
                q = fut.result()
            except Exception:  # noqa: BLE001
                q = {}
            if q:
                out[code] = q
    return out


def norm_code(code: str) -> str:
    c = str(code or "").strip().lower()
    if not c:
        return ""
    if c.startswith(("sh", "sz", "bj")):
        return c
    if re.fullmatch(r"\d{6}", c):
        return ("sh" if c[0] in ("5", "6", "9") else "sz" if c[0] in ("0", "1", "2", "3") else "bj") + c
    return ""


def path_for(data_dir: Path | str | None = None) -> Path:
    return Path(data_dir or DEFAULT_DATA) / FILE_NAME


def seed_path() -> Path:
    """Committed watchlist seed (visible on GitHub Actions; /data/ is ignored)."""
    return ROOT / FILE_NAME


def _seed_template() -> list[dict]:
    """Real A-share holdings snapshot exported from a broker app (2026-12-31)."""
    return [
        {"name": "皇台酒业", "code": "sz000995", "board": "白酒", "group": "消费",
         "cost": 14.321, "shares": 200, "stop": 13.03},
        {"name": "迎驾贡酒", "code": "sh603198", "board": "白酒", "group": "消费",
         "cost": 44.001, "shares": 100, "stop": 40.06},
        {"name": "水井坊", "code": "sh600779", "board": "白酒", "group": "消费",
         "cost": 24.870, "shares": 200, "stop": 22.63},
        {"name": "先导基电", "code": "sh600641", "board": "半导体设备", "group": "大科技",
         "cost": 31.904, "shares": 100, "stop": 29.03},
        {"name": "东方锆业", "code": "sz002167", "board": "小金属", "group": "大科技",
         "cost": 11.531, "shares": 600, "stop": 10.49},
        {"name": "工业富联", "code": "sh601138", "board": "消费电子", "group": "大科技",
         "cost": 35.373, "shares": 200, "stop": 32.19},
        {"name": "东山精密", "code": "sz002384", "board": "消费电子", "group": "大科技",
         "cost": 72.356, "shares": 200, "stop": 65.84},
        {"name": "科创半导体设备ETF", "code": "sh588710", "board": "半导体设备", "group": "大科技",
         "cost": 0.890, "shares": 24000, "stop": 0.81},
        {"name": "襄阳轴承", "code": "sz000678", "board": "人形机器人", "group": "机器人",
         "cost": 14.896, "shares": 300, "stop": 13.56},
        {"name": "克来机电", "code": "sh603960", "board": "人形机器人", "group": "机器人",
         "cost": 16.938, "shares": 400, "stop": 15.41},
        {"name": "福莱新材", "code": "sh605488", "board": "人形机器人", "group": "机器人",
         "cost": 47.390, "shares": 200, "stop": 43.12},
        {"name": "机器人ETF易方达", "code": "sz159530", "board": "人形机器人", "group": "机器人",
         "cost": 1.402, "shares": 11600, "stop": 1.276},
        {"name": "埃斯顿", "code": "sz002747", "board": "人形机器人", "group": "机器人",
         "cost": 26.449, "shares": 600, "stop": 24.07},
        {"name": "机器人ETF广发", "code": "sz159770", "board": "人形机器人", "group": "机器人",
         "cost": 0.857, "shares": 26500, "stop": 0.780},
    ]


def load(data_dir: Path | str | None = None) -> dict:
    """Load user_watchlist.json; fall back to committed seed, then default themes."""
    candidates: list[Path] = [path_for(data_dir)]
    seed = seed_path()
    runtime_dir = data_dir is None or Path(data_dir).resolve() == Path(DEFAULT_DATA).resolve()
    if runtime_dir and all(str(seed) != str(p) for p in candidates):
        candidates.append(seed)
    for p in candidates:
        if not p.exists():
            continue
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                holdings = [h for h in (raw.get("holdings") or []) if isinstance(h, dict)]
                watch = [w for w in (raw.get("watch") or []) if isinstance(w, dict)]
                if watch or holdings:
                    return {"holdings": holdings, "watch": watch, "source": "file"}
        except (json.JSONDecodeError, OSError):
            continue
    return {"holdings": [], "watch": [dict(w) for w in DEFAULT_THEMES], "source": "default"}
    if p.exists():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                holdings = [h for h in (raw.get("holdings") or []) if isinstance(h, dict)]
                watch = [w for w in (raw.get("watch") or []) if isinstance(w, dict)]
                if watch or holdings:
                    return {"holdings": holdings, "watch": watch, "source": "file"}
        except (json.JSONDecodeError, OSError):
            pass
    return {"holdings": [], "watch": [dict(w) for w in DEFAULT_THEMES], "source": "default"}


def save(cfg: dict, data_dir: Path | str | None = None) -> None:
    p = path_for(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {"holdings": cfg.get("holdings") or [], "watch": cfg.get("watch") or []}
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")


def _board_row(board: str, ctx: dict) -> dict:
    name = str(board or "").strip()
    if not name:
        return {}
    for r in (ctx.get("industries") or []) + (ctx.get("all_concepts") or []) + (ctx.get("focus_concepts") or []):
        if r.get("name") == name:
            return r
    # fuzzy: one name contains the other (e.g. 光模块 vs 共封装光模块)
    for r in (ctx.get("industries") or []) + (ctx.get("all_concepts") or []) + (ctx.get("focus_concepts") or []):
        rn = str(r.get("name") or "")
        if rn and (rn in name or name in rn):
            return r
    return {}


def _ind_for(code: str, indicators: dict, fallback: dict | None = None) -> dict:
    c = norm_code(code)
    if c and c in (indicators or {}):
        return indicators[c] or {}
    # also accept keys like "512480" or "sh512480"
    for k, v in (indicators or {}).items():
        if norm_code(k) == c and c:
            return v or {}
    return fallback or {}


def _level_rank(level: str) -> int:
    return {"高": 3, "中": 2, "低": 1}.get(level, 0)


def evaluate(ctx: dict, cfg: dict | None = None, indicators: dict | None = None,
             quotes: dict | None = None) -> dict:
    """Evaluate real holdings + watch themes against current data.

    ctx keys used: industries / all_concepts / focus_concepts / defensive_flow /
    market_regime / lowbuy_etfs / data_quality.
    indicators: {code: {close, pct, ma5, ma20, high20, low20, vol_ratio, ret5}}
    quotes: {code: {close, pct, date}} (used when indicators lack a value)
    """
    ctx = ctx or {}
    cfg = cfg or {"holdings": [], "watch": []}
    indicators = indicators or {}
    quotes = quotes or {}
    regime = ctx.get("market_regime") or {}
    def_flow = ctx.get("defensive_flow") or {}
    growth_gate = bool(def_flow.get("growth_gate"))
    dq = ctx.get("data_quality") or {}
    alerts: list[dict] = []
    holdings_out: list[dict] = []
    watch_out: list[dict] = []

    def add_alert(level: str, scope: str, name: str, message: str, action: str = "") -> None:
        alerts.append({"level": level, "scope": scope, "name": name, "message": message, "action": action})

    for h in cfg.get("holdings") or []:
        name = str(h.get("name") or h.get("board") or h.get("code") or "持仓")
        code = norm_code(h.get("code"))
        q = quotes.get(code) or {}
        ind = _ind_for(code, indicators)
        close = _f(ind.get("close")) or _f(q.get("close")) or _f(h.get("last_price"))
        pct = _f(ind.get("pct")) if ind.get("pct") is not None else _f(q.get("pct"))
        ma5, ma20 = _f(ind.get("ma5")), _f(ind.get("ma20"))
        vol_ratio, ret5 = _f(ind.get("vol_ratio")), _f(ind.get("ret5"))
        cost = _f(h.get("cost"))
        stop = _f(h.get("stop"))
        pnl = round((close / cost - 1) * 100, 2) if close and cost else None
        row = _board_row(h.get("board") or name, ctx)
        main, main5, main20 = _f(row.get("main")), _f(row.get("main5")), _f(row.get("main20"))
        pct5 = _f(row.get("pct5"))
        is_growth = _decision.is_growth_board(str(h.get("board") or name))

        reasons: list[str] = []
        action = "持有"
        level = "低"
        # Personal stocks (non-ETF) use their own 5/20-day MA, not a board ETF's.
        try:
            is_etf = ("ETF" in str(h.get("name") or "").upper()) or code.startswith(("sh51", "sh56", "sh58", "sz15", "sz16"))
        except Exception:  # noqa: BLE001
            is_etf = False
        stock_like = bool(code) and not is_etf

        # 1) data completeness: never invent a breakdown when quote data is missing
        if close is None:
            action = "数据缺失"
            level = "低"
            reasons.append("行情数据缺失，暂不判断")
        else:
            if stop is not None and close <= stop:
                action = "止损"
                level = "高"
                reasons.append(f"跌破止损位{stop:.3f}")
                add_alert("高", "持仓", name, f"现价{close:.3f}跌破止损位{stop:.3f}", "按纪律止损/清仓")
            elif ma20 is not None and close < ma20 and not stock_like:
                weak_flow = (main5 is not None and main5 < 0) or (main20 is not None and main20 < 0)
                if weak_flow or (pct is not None and pct <= -1.5):
                    action = "减仓/止损"
                    level = "高"
                    reasons.append(f"跌破20日线{ma20:.3f}且资金/价格走弱")
                    add_alert("高", "持仓", name, f"跌破20日线{ma20:.3f}，5/20日主力为负", "反抽不过20日线减半，破位止损")
                else:
                    action = "持有观察"
                    level = "中"
                    reasons.append(f"跌破20日线{ma20:.3f}，但资金未明显流出")
                    add_alert("中", "持仓", name, f"跌破20日线{ma20:.3f}，观察能否收回", "不补仓，等收回20日线")
            elif stock_like and ma20 is not None and close < ma20 and pnl is not None and pnl <= -7:
                action = "减仓/止损"
                level = "高"
                reasons.append(f"个股跌破20日线{ma20:.3f}且浮亏{pnl:+.1f}%")
                add_alert("高", "持仓", name, f"个股跌破20日线{ma20:.3f}且浮亏{pnl:+.1f}%", "反抽不过20日线减半，破止损清仓")
            elif stock_like and ma20 is not None and close < ma20:
                action = "持有观察"
                level = "中"
                reasons.append(f"个股跌破20日线{ma20:.3f}，浮亏{pnl:+.1f}%" if pnl is not None else f"跌破20日线{ma20:.3f}")
                add_alert("中", "持仓", name, f"跌破20日线{ma20:.3f}", "不补仓，反抽不过20日线减半")
            elif is_growth and growth_gate:
                action = "收紧止损/降仓"
                level = "高"
                reasons.append("资金流向防御，成长持仓降仓")
                add_alert("高", "持仓", name, "防御预警：资金流向防御，高贝塔成长降仓或收紧止损", "反抽减半，剩余按止损线持有")
            elif (ret5 is not None and ret5 >= 10) and (main is not None and main < 0):
                action = "高位兑现"
                level = "中"
                reasons.append(f"5日涨{ret5:+.1f}%且今日主力{main:+.1f}亿流出")
                add_alert("中", "持仓", name, f"5日涨{ret5:+.1f}%但主力流出{main:+.1f}亿", "放量滞涨先减半")
            elif pnl is not None and pnl <= -7:
                action = "止损观察"
                level = "中"
                reasons.append(f"浮亏{pnl:+.1f}%接近风控线")
                add_alert("中", "持仓", name, f"浮亏{pnl:+.1f}%", "跌破20日线或反弹无力则减半")
            else:
                if ma5 is not None and close >= ma5:
                    reasons.append(f"站上5日线{ma5:.3f}")
                if main20 is not None and main20 > 0:
                    reasons.append(f"20日主力{main20:+.1f}亿为正")
                if not reasons:
                    reasons.append("结构未破，按止损线持有")
            if pct is not None and pct <= -3:
                add_alert("高", "持仓", name, f"单日跌{pct:.2f}%", "检查止损位，破位不犹豫")
            elif pct is not None and pct <= -1.8:
                add_alert("中", "持仓", name, f"单日跌{pct:.2f}%", "盯20日线与止损")
            if main is not None and main <= -10:
                add_alert("中", "持仓", name, f"板块今日主力{main:+.1f}亿大额流出", "反弹减仓，不补仓")

        holdings_out.append({
            "name": name, "code": code, "board": h.get("board") or name,
            "cost": cost, "stop": stop, "close": close, "pct": pct, "pnl_pct": pnl,
            "ma5": ma5, "ma20": ma20, "ret5": ret5, "main": main, "main5": main5,
            "main20": main20, "pct5": pct5, "action": action, "level": level,
            "reasons": reasons,
        })

    # Watch themes: only signal when a real entry/breakdown condition appears.
    for w in cfg.get("watch") or []:
        name = str(w.get("name") or w.get("board") or w.get("code") or "观察")
        code = norm_code(w.get("code"))
        board = str(w.get("board") or name)
        row = _board_row(board, ctx)
        ind = _ind_for(code, indicators)
        lb = _f(ind.get("close")) or _f(row.get("pct"))
        # Prefer lowbuy_etfs entry metadata when available (already has MA5/MA20/high20).
        for key, info in (ctx.get("lowbuy_etfs") or {}).items():
            if norm_code(info.get("code")) == code or key == board:
                ind = {**info, **ind} if ind else info
                break
        close = _f(ind.get("close"))
        pct = _f(ind.get("pct"))
        ma5, ma20 = _f(ind.get("ma5")), _f(ind.get("ma20"))
        high20, low20 = _f(ind.get("high20")), _f(ind.get("low20"))
        vol_ratio, ret5 = _f(ind.get("vol_ratio")), _f(ind.get("ret5"))
        main, main5, main20 = _f(row.get("main")), _f(row.get("main5")), _f(row.get("main20"))
        pct5 = _f(row.get("pct5"))
        is_growth = _decision.is_growth_board(board)
        signal, trigger, stop_level, note, alert_level = "观望", None, None, "", ""
        if close is None or ma20 is None:
            signal = "数据缺失"
            note = "ETF/均线数据缺失，不判断"
        else:
            dist20 = (close / ma20 - 1) * 100
            flow_pos = (main20 or 0) > 0 or (main5 or 0) > 0
            bias = "偏多" if flow_pos and close >= ma20 and (pct or 0) >= 0 else ("均衡" if close >= ma20 else "均衡偏空")
            dec = _decision.resolve_decision(
                bias=bias, pct=pct, main=main, main5=main5, main20=main20,
                close=close, ma5=ma5, ma20=ma20, high20=high20, low20=low20,
                hot_regime=bool(regime.get("hot")), washed_out=bool(regime.get("washed_out")),
                defensive_gate=is_growth and growth_gate, lowbuy=True,
            )
            entry = dec
            signal = {"回踩承接": "回踩承接窗口", "右侧突破": "放量突破等待确认",
                      "底部反转": "底部反转等待确认"}.get(dec.get("entry_type"), "观望")
            trigger, stop_level = dec.get("trigger"), dec.get("stop")
            note = "；".join(dec.get("reasons") or []) or ("站上20日线" if close >= ma20 else "未站上20日线")
            if close < ma20:
                signal = "跌破20日线（失效观察）"
                trigger, stop_level = ma20, round(ma20 * 0.95, 3)
                alert_level = "中"
                add_alert("中", "观察", name, f"跌破20日线{ma20:.3f}，低吸逻辑失效", "等收回20日线再看，不抄底")
            elif is_growth and growth_gate:
                signal = "防御压制"
                trigger, stop_level = ma20, round(ma20 * 0.95, 3)
                alert_level = "中"
                add_alert("中", "观察", name, "防御预警，成长方向暂缓新开仓", "等防御降温或收回5日线")
            elif high20 is not None and close > high20 and (vol_ratio or 0) >= 1.3 and (pct or 0) > 1.5:
                signal = "放量突破20日高点"
                alert_level = "中"
                add_alert("中", "观察", name, f"放量{vol_ratio:.2f}x突破20日高点{high20:.3f}", "等回踩不破再低吸，不追高")
            elif -1.0 <= dist20 <= 1.5 and (main5 or 0) > 0:
                signal = "20日线附近（低吸窗口）"
                alert_level = "中"
                add_alert("中", "观察", name, f"回踩至20日线{ma20:.3f}附近且5日主力为正", f"分批低吸，止损{stop_level}")
            elif (main is not None and main <= -10) or ((pct5 or 0) > 8 and (main or 0) < 0):
                signal = "主力流出/拥挤"
                alert_level = "中"
                add_alert("中", "观察", name, f"主力{main:+.1f}亿，5日{pct5:+.1f}%", "不追，等回踩确认")
        watch_out.append({
            "name": name, "code": code, "board": board, "close": close, "pct": pct,
            "ma5": ma5, "ma20": ma20, "high20": high20, "low20": low20,
            "vol_ratio": vol_ratio, "ret5": ret5, "main": main, "main5": main5,
            "main20": main20, "pct5": pct5, "signal": signal, "trigger": trigger,
            "stop": stop_level, "note": note,
            "entry_type": ind.get("entry_type") or "",
        })

    alerts.sort(key=lambda a: -_level_rank(a.get("level")))
    return {
        "holdings": holdings_out,
        "watch": watch_out,
        "alerts": alerts,
        "source": cfg.get("source") or ("file" if (cfg.get("holdings") or cfg.get("watch")) else "default"),
        "data_quality": dq.get("level") or "",
    }


def format_section(ev: dict) -> str:
    """Render 持仓与观察体检 markdown (single formatter used by CLI/tests/LLM injection)."""
    if not isinstance(ev, dict):
        return ""
    if not (ev.get("holdings") or ev.get("watch") or ev.get("alerts")):
        return ""
    lines = ["## 持仓与观察体检", ""]
    alerts = ev.get("alerts") or []
    emoji = {"高": "🔴", "中": "🟠", "低": "⚪"}
    if alerts:
        lines.append("- **动态告警**：")
        for a in alerts[:8]:
            act = f" → {a.get('action')}" if a.get("action") else ""
            lines.append(f"  - {emoji.get(a.get('level'), '•')} {a.get('scope')}｜{a.get('name')}：{a.get('message')}{act}")
    else:
        lines.append("- **动态告警**：无（持仓未破位，观察池无触发条件）")
    holdings = ev.get("holdings") or []
    if holdings:
        lines.append("- **持仓体检**：")
        for h in holdings:
            px = f"{h['close']:.3f}" if h.get("close") is not None else "缺失"
            ma20 = f"{h['ma20']:.3f}" if h.get("ma20") is not None else "缺失"
            pnl = f"{h['pnl_pct']:+.2f}%" if h.get("pnl_pct") is not None else "—"
            lines.append(
                f"  - {h['name']}（{h['code']}）：现价{px}｜20日线{ma20}｜浮盈{pnl}｜"
                f"动作：{h['action']}｜{('；'.join(h.get('reasons') or []))[:60]}"
            )
    else:
        lines.append("- **持仓体检**：未配置真实持仓（可在 user_watchlist.json 添加，每日自动动态分析）")
    watch = ev.get("watch") or []
    if watch:
        lines.append("- **观察池**：")
        for w in watch:
            close = f"{w['close']:.3f}" if w.get("close") is not None else "缺失"
            ma20 = f"{w['ma20']:.3f}" if w.get("ma20") is not None else "缺失"
            trig = f"｜触发{w['trigger']}" if w.get("trigger") is not None else ""
            stop = f"｜止损{w['stop']}" if w.get("stop") is not None else ""
            lines.append(
                f"  - {w['name']}（{w['code']}）：现价{close}｜20日线{ma20}｜{w['signal']}{trig}{stop}"
            )
    lines.append("")
    return "\n".join(lines)


def apply_to_report(body: str, ev: dict) -> str:
    """Insert a deterministic 持仓与观察体检 section before 07 (or at end)."""
    if not body or not isinstance(ev, dict):
        return body
    if not (ev.get("holdings") or ev.get("watch") or ev.get("alerts")):
        return body
    if "## 持仓与观察体检" in body:
        return body
    section = format_section(ev)
    if not section:
        return body
    m = re.search(r"(?m)^##\s*07", body)
    if m:
        return body[:m.start()] + section + "\n" + body[m.start():]
    return body.rstrip() + "\n\n" + section


def _cli(argv: list[str]) -> int:
    data_dir = None
    args = list(argv)
    if "--data-dir" in args:
        i = args.index("--data-dir")
        data_dir = args[i + 1]
        del args[i:i + 2]
    cmd = args[0] if args else "list"
    cfg = load(data_dir)
    if cmd == "list":
        print(json.dumps(cfg, ensure_ascii=False, indent=1))
        return 0
    if cmd == "init":
        # Write the committed real-holdings template to the local data dir.
        payload = {"holdings": _seed_template(), "watch": [dict(w) for w in DEFAULT_THEMES]}
        p = path_for(data_dir) if data_dir else path_for(DEFAULT_DATA)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        print("initialized", p)
        return 0
    if cmd in ("add-holding", "add-watch"):
        keys = {}
        i = 1
        while i < len(args):
            if args[i].startswith("--") and i + 1 < len(args):
                keys[args[i][2:]] = args[i + 1]
                i += 2
            else:
                i += 1
        item = {
            "name": keys.get("name") or keys.get("code"),
            "code": norm_code(keys.get("code", "")),
            "board": keys.get("board") or keys.get("name") or keys.get("code"),
        }
        if cmd == "add-holding":
            for k in ("cost", "shares", "stop"):
                if keys.get(k):
                    try:
                        item[k] = float(keys[k]) if k != "shares" else int(float(keys[k]))
                    except ValueError:
                        pass
            if keys.get("buy_date"):
                item["buy_date"] = keys["buy_date"]
            cfg.setdefault("holdings", []).append(item)
        else:
            cfg.setdefault("watch", []).append(item)
        save(cfg, data_dir)
        print("saved", item)
        return 0
    if cmd == "remove":
        code = norm_code(args[1] if len(args) > 1 else "")
        cfg["holdings"] = [h for h in cfg.get("holdings") or [] if norm_code(h.get("code")) != code]
        cfg["watch"] = [w for w in cfg.get("watch") or [] if norm_code(w.get("code")) != code]
        save(cfg, data_dir)
        print("removed", code)
        return 0
    if cmd == "clear":
        cfg = {"holdings": [], "watch": cfg.get("watch") or []}
        save(cfg, data_dir)
        print("cleared holdings")
        return 0
    print("usage: python watchlist.py [list|add-holding|add-watch|remove|clear] [--code sh515880 --name ... --cost ... --stop ...]")
    return 2


if __name__ == "__main__":
    import sys
    raise SystemExit(_cli(sys.argv[1:]))
