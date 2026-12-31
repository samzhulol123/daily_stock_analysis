"""Intraday market-volume tracker: same-time cumulative, 15-min rhythm, acceleration.

Data: Tencent 5-day minute bars for 上证指数 / 深证成指 / 北证50.
Shanghai and Shenzhen rows carry cumulative turnover; Beijing 50 only has volume,
so amount is estimated from the live quote amount/volume factor.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import sources

CST = timezone(timedelta(hours=8))
INDEX_CODES = ("sh000001", "sz399001", "bj899050")
# 15-minute checkpoints after the open. First interval is 09:30-09:45.
CHECKPOINTS = (
    "0945", "1000", "1015", "1030", "1045", "1100", "1115", "1130",
    "1315", "1330", "1345", "1400", "1415", "1430", "1445", "1500",
)
ACCEL_BAND = 2.0  # percentage points; inside this band the rhythm is 平稳


def _hhmm(raw: str) -> str:
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    return digits[:4].zfill(4) if digits else ""


def _yi(amount_yuan: float | None) -> float | None:
    if amount_yuan is None:
        return None
    return round(amount_yuan / 1e8, 1)


def _pct(numer: float | None, denom: float | None) -> float | None:
    if numer is None or denom in (None, 0):
        return None
    return round(numer / denom * 100, 2)


def parse_minute_row(row: str, amount_factor: float | None = None) -> tuple[str, float] | None:
    """Parse one Tencent minute row into (HHMM, cumulative_amount_yuan)."""
    parts = str(row or "").split()
    if len(parts) < 3:
        return None
    stamp = _hhmm(parts[0])
    if len(stamp) != 4:
        return None
    try:
        if len(parts) >= 4:
            amount = float(parts[3])
        elif amount_factor:
            amount = float(parts[2]) * amount_factor
        else:
            return None
    except (TypeError, ValueError):
        return None
    return stamp, amount


def parse_day_minutes(day: dict, amount_factor: float | None = None) -> dict[str, float]:
    """Return {HHMM: cumulative_amount_yuan} for one trading day."""
    out: dict[str, float] = {}
    for row in day.get("data") or []:
        parsed = parse_minute_row(row, amount_factor=amount_factor)
        if parsed:
            out[parsed[0]] = parsed[1]
    return out


def cum_at(minutes: dict[str, float], hhmm: str) -> float | None:
    """Cumulative amount at hhmm, or the last print at or before that time."""
    target = _hhmm(hhmm)
    if not minutes or not target:
        return None
    if target in minutes:
        return minutes[target]
    earlier = [k for k in minutes if k <= target]
    if not earlier:
        return None
    return minutes[max(earlier)]


def last_hhmm(minutes: dict[str, float]) -> str:
    return max(minutes) if minutes else ""


def _interval_amount(minutes: dict[str, float], start_excl: str, end_incl: str) -> float | None:
    end_v = cum_at(minutes, end_incl)
    if end_v is None:
        return None
    if not start_excl:
        return end_v
    start_v = cum_at(minutes, start_excl)
    if start_v is None:
        return end_v
    return max(0.0, end_v - start_v)


def _accel_label(delta_pct: float | None, accel_pp: float | None) -> str:
    if delta_pct is None or accel_pp is None:
        return "数据不足"
    expanding = delta_pct >= 0
    if abs(accel_pp) < ACCEL_BAND:
        return "放量平稳" if expanding else "缩量平稳"
    if expanding and accel_pp >= ACCEL_BAND:
        return "放量加速"
    if expanding and accel_pp <= -ACCEL_BAND:
        return "放量减速"
    if (not expanding) and accel_pp <= -ACCEL_BAND:
        return "缩量加速"
    return "缩量减速"


def _tape_label(delta_pct: float | None, index_pct: float | None, accel_label: str) -> str:
    vol_up = (delta_pct or 0) >= 3
    vol_dn = (delta_pct or 0) <= -3
    px = index_pct or 0
    if vol_up and px >= 0.2:
        base = "放量上涨"
    elif vol_up and px < 0.2:
        base = "放量滞涨"
    elif vol_dn and px >= 0.2:
        base = "缩量反弹"
    elif vol_dn and px <= -0.2:
        base = "缩量下跌"
    elif vol_dn:
        base = "缩量整理"
    elif vol_up:
        base = "放量整理"
    else:
        base = "量能平稳"
    if accel_label in ("放量加速", "缩量加速", "放量减速", "缩量减速"):
        return f"{base}·{accel_label}"
    return base


def combine_days(series: dict[str, list[dict]], bj_factor: float | None) -> list[dict]:
    """Align SH/SZ/BJ days by date and sum cumulative turnover.

    series: {code: [{date, minutes:{HHMM: amount_yuan}}, ...]} newest first.
    """
    by_date: dict[str, dict[str, dict[str, float]]] = {}
    for code, days in series.items():
        for day in days:
            date = str(day.get("date") or "")
            minutes = day.get("minutes") or {}
            if not date or not minutes:
                continue
            by_date.setdefault(date, {})[code] = minutes
    out = []
    for date in sorted(by_date, reverse=True):
        parts = by_date[date]
        if "sh000001" not in parts or "sz399001" not in parts:
            continue
        stamps = set(parts["sh000001"]) | set(parts["sz399001"])
        if "bj899050" in parts:
            stamps |= set(parts["bj899050"])
        combined: dict[str, float] = {}
        for stamp in stamps:
            total = 0.0
            ok = True
            for code in ("sh000001", "sz399001"):
                val = cum_at(parts[code], stamp)
                if val is None:
                    ok = False
                    break
                total += val
            if not ok:
                continue
            if "bj899050" in parts:
                bj = cum_at(parts["bj899050"], stamp)
                if bj is not None:
                    total += bj
            combined[stamp] = total
        if combined:
            out.append({"date": date, "minutes": combined, "has_bj": "bj899050" in parts})
    return out


def _pick_session_day(days: list[dict], now: datetime, session: str) -> tuple[int, str]:
    """Return (index, mode) for the day the tracker should describe."""
    today = now.strftime("%Y%m%d")
    minute = now.hour * 60 + now.minute
    dates = [d.get("date") for d in days]
    live = session in ("intraday", "midday") or (9 * 60 + 30 <= minute < 15 * 60 and session not in ("premarket",))
    if session in ("evening", "postmarket"):
        live = False
        if today in dates:
            return dates.index(today), "closed"
        return 0, "closed"
    if session == "premarket" or minute < 9 * 60 + 30:
        if dates and dates[0] == today and len(days) > 1:
            return 1, "closed"
        return 0, "closed"
    if live and today in dates:
        return dates.index(today), "intraday"
    return 0, "closed"


def _as_of_hhmm(minutes: dict[str, float], now: datetime, mode: str) -> str:
    last = last_hhmm(minutes)
    if mode == "closed":
        return "1500" if cum_at(minutes, "1500") is not None else last
    clock = now.strftime("%H%M")
    if clock < "0930":
        return last
    if "1130" <= clock < "1300":
        return "1130" if cum_at(minutes, "1130") is not None else last
    if clock >= "1500":
        return "1500" if cum_at(minutes, "1500") is not None else last
    return last if last and last <= clock else (last or clock)


def build_tracker(days: list[dict], *, as_of: str, mode: str,
                  index_pct: float | None = None, bj_estimated: bool = False) -> dict:
    """Compute the volume tracker from already-combined daily minute maps.

    `days` is newest-first: [{date, minutes:{HHMM: yuan}}, ...].
    """
    if not days:
        return {"ok": False, "note": "量能分时缺失"}
    today = days[0]
    prev = days[1] if len(days) > 1 else None
    minutes = today.get("minutes") or {}
    as_of = _hhmm(as_of) or last_hhmm(minutes)
    actual = cum_at(minutes, as_of)
    prev_same = cum_at((prev or {}).get("minutes") or {}, as_of) if prev else None
    prev_full = cum_at((prev or {}).get("minutes") or {}, "1500") if prev else None
    today_full = cum_at(minutes, "1500") if mode == "closed" else None

    delta = (actual - prev_same) if actual is not None and prev_same is not None else None
    delta_pct = _pct(delta, prev_same) if delta is not None else None

    checkpoints = [c for c in CHECKPOINTS if c <= as_of]
    if as_of and as_of not in checkpoints and as_of >= "0930":
        checkpoints.append(as_of)

    intervals = []
    prev_minutes = (prev or {}).get("minutes") or {}
    hist_days = days[1:5]
    for i, end in enumerate(checkpoints):
        start = checkpoints[i - 1] if i else ""
        # First slice starts at the open; later slices are (prev_checkpoint, this].
        amt = _interval_amount(minutes, start, end)
        prev_amt = _interval_amount(prev_minutes, start, end) if prev_minutes else None
        hist_amts = []
        for hd in hist_days:
            hv = _interval_amount(hd.get("minutes") or {}, start, end)
            if hv:
                hist_amts.append(hv)
        avg4 = (sum(hist_amts) / len(hist_amts)) if hist_amts else None
        dlt = (amt - prev_amt) if amt is not None and prev_amt is not None else None
        intervals.append({
            "start": start or "0930",
            "end": end,
            "amount_yi": _yi(amt),
            "prev_yi": _yi(prev_amt),
            "delta_yi": _yi(dlt) if dlt is not None else None,
            "delta_pct": _pct(dlt, prev_amt) if dlt is not None else None,
            "avg4_yi": _yi(avg4),
            "vs_avg4_pct": _pct((amt - avg4) if amt is not None and avg4 else None, avg4),
        })

    accel_pp = None
    accel_label = "数据不足"
    completed = [iv for iv in intervals if iv.get("end") in CHECKPOINTS]
    cur_iv = completed[-1] if completed else (intervals[-1] if intervals else None)
    prev_iv = completed[-2] if len(completed) >= 2 else None
    if cur_iv and prev_iv and cur_iv.get("delta_pct") is not None and prev_iv.get("delta_pct") is not None:
        accel_pp = round(cur_iv["delta_pct"] - prev_iv["delta_pct"], 2)
        accel_label = _accel_label(cur_iv.get("delta_pct"), accel_pp)

    share_used = None
    projected = None
    full_delta = None
    full_delta_pct = None
    if mode == "closed":
        projected = today_full if today_full is not None else actual
        share_used = 1.0
    elif actual is not None:
        shares = []
        for hd in hist_days:
            hm = hd.get("minutes") or {}
            same = cum_at(hm, as_of)
            full = cum_at(hm, "1500")
            if same and full:
                shares.append(same / full)
        if shares:
            share_used = round(sum(shares) / len(shares), 4)
            if share_used > 0:
                projected = actual / share_used
    if projected is not None and prev_full:
        full_delta = projected - prev_full
        full_delta_pct = _pct(full_delta, prev_full)

    label = _tape_label(delta_pct, index_pct, accel_label)
    note_bits = ["沪深京合计"]
    if bj_estimated:
        note_bits.append("北证成交额按当日量价系数估算")
    if mode != "closed" and share_used:
        note_bits.append(f"全天预估按近{min(4, len(hist_days))}日同时刻占比 {share_used:.1%}")

    return {
        "ok": actual is not None,
        "mode": mode,
        "date": today.get("date"),
        "as_of": f"{as_of[:2]}:{as_of[2:]}" if len(as_of) == 4 else as_of,
        "actual_yi": _yi(actual),
        "prev_same_time_yi": _yi(prev_same),
        "delta_yi": _yi(delta) if delta is not None else None,
        "delta_pct": delta_pct,
        "intervals": intervals[-8:],  # keep the latest rhythm; full list is still computed
        "interval_now": intervals[-1] if intervals else cur_iv,
        "accel_pp": accel_pp,
        "accel_label": accel_label,
        "projected_full_yi": _yi(projected) if projected is not None else None,
        "prev_full_yi": _yi(prev_full),
        "full_delta_yi": _yi(full_delta) if full_delta is not None else None,
        "full_delta_pct": full_delta_pct,
        "share_used": share_used,
        "index_pct": index_pct,
        "label": label,
        "bj_estimated": bj_estimated,
        "note": "；".join(note_bits),
    }


def _fetch_bj_factor() -> float | None:
    """Yuan of turnover per Beijing-50 volume unit, from the live simplified quote."""
    raw = sources.http("https://qt.gtimg.cn/q=s_bj899050", timeout=12).decode("gbk", "replace")
    for chunk in raw.split(";"):
        if "bj899050" not in chunk or "~" not in chunk:
            continue
        parts = chunk.split("=", 1)[-1].strip().strip('"').split("~")
        if len(parts) < 8:
            continue
        try:
            volume = float(parts[6])
            amount_wan = float(parts[7])
        except (TypeError, ValueError):
            continue
        if volume > 0 and amount_wan > 0:
            return amount_wan * 10000.0 / volume
    return None


def _fetch_index_days(code: str, amount_factor: float | None = None) -> list[dict]:
    url = f"https://web.ifzq.gtimg.cn/appstock/app/day/query?code={code}"
    payload = sources.get_json(url, headers={"Referer": "https://gu.qq.com/"}, timeout=15)
    block = ((payload.get("data") or {}).get(code) or {})
    days = []
    for day in block.get("data") or []:
        minutes = parse_day_minutes(day, amount_factor=amount_factor if code.startswith("bj") else None)
        if minutes:
            days.append({"date": str(day.get("date") or ""), "minutes": minutes})
    return days


def fetch_market_volume_tracker(as_of: datetime | None = None, session: str = "",
                                index_pct: float | None = None) -> dict:
    """Download 5-day minutes and return the structured volume_tracker dict."""
    now = as_of or datetime.now(CST)
    if now.tzinfo is None:
        now = now.replace(tzinfo=CST)
    bj_factor = None
    bj_estimated = False
    try:
        bj_factor = _fetch_bj_factor()
        bj_estimated = bj_factor is not None
    except Exception:  # noqa: BLE001
        bj_factor = None
    series: dict[str, list[dict]] = {}
    errors = []
    for code in INDEX_CODES:
        try:
            factor = bj_factor if code.startswith("bj") else None
            if code.startswith("bj") and not factor:
                errors.append("bj factor missing")
                continue
            series[code] = _fetch_index_days(code, amount_factor=factor)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{code}: {exc}")
    days = combine_days(series, bj_factor)
    if not days:
        return {"ok": False, "note": "量能分时缺失", "errors": errors}
    idx, mode = _pick_session_day(days, now, session or "")
    chosen = days[idx:]
    as_of_hhmm = _as_of_hhmm(chosen[0].get("minutes") or {}, now, mode)
    tracker = build_tracker(chosen, as_of=as_of_hhmm, mode=mode,
                            index_pct=index_pct, bj_estimated=bj_estimated)
    if errors:
        tracker["errors"] = errors
    return tracker


def tracker_markdown(vt: dict | None) -> str:
    """Deterministic markdown block injected into every brief."""
    vt = vt or {}
    if not vt.get("ok"):
        return "## 量能追踪\n- 量能分时缺失，本段不做估算。\n"
    sign = lambda v: "—" if v is None else (f"{v:+.1f}" if isinstance(v, (int, float)) else str(v))
    pct = lambda v: "—" if v is None else f"{v:+.2f}%"
    lines = [
        "## 量能追踪",
        (f"- 截至 {vt.get('as_of')} 实际量能 **{vt.get('actual_yi')}亿**，"
         f"昨日同期 {vt.get('prev_same_time_yi')}亿，"
         f"增减 {sign(vt.get('delta_yi'))}亿（{pct(vt.get('delta_pct'))}）"),
    ]
    iv = vt.get("interval_now") or {}
    if iv:
        lines.append(
            f"- 本区间 {iv.get('start')}-{iv.get('end')} 成交 {iv.get('amount_yi')}亿，"
            f"昨日同区间 {iv.get('prev_yi')}亿，同比 {pct(iv.get('delta_pct'))}"
        )
    lines.append(
        f"- 加速度 {sign(vt.get('accel_pp'))} 个百分点，节奏 **{vt.get('accel_label') or '—'}**；"
        f"状态 **{vt.get('label') or '—'}**"
    )
    if vt.get("mode") != "closed":
        lines.append(
            f"- 预估全天 {vt.get('projected_full_yi')}亿，昨日全天 {vt.get('prev_full_yi')}亿，"
            f"增减 {sign(vt.get('full_delta_yi'))}亿（{pct(vt.get('full_delta_pct'))}）"
        )
    else:
        lines.append(
            f"- 全天 {vt.get('actual_yi')}亿，昨日全天 {vt.get('prev_full_yi')}亿，"
            f"增减 {sign(vt.get('delta_yi'))}亿（{pct(vt.get('delta_pct'))}）"
        )
    if vt.get("note"):
        lines.append(f"- 口径：{vt.get('note')}")
    return "\n".join(lines) + "\n"
