"""Slot runner for the three daily briefs.

GitHub `schedule` triggers on shared runners arrive late or get dropped (observed:
an 08:45 CST cron arriving at 14:12 CST, an evening cron arriving 02:26 next day).
The workflow schedules early anchor + on-time triggers for each slot.

This script:
- skips weekends / A-share holidays (akshare calendar, with weekday fallback)
- skips if the same day+session was already sent (data/sector_brief/sent_slots.json)
- if triggered early, waits until the exact Beijing target minute
- if triggered late, it does NOT skip: it re-maps the session by current Beijing time
  (before 11:30 -> premarket, before 14:45 -> midday, after 14:45 -> evening) and
  sends. A late trigger after the close only produces the one evening brief (today's
  review + tomorrow's watch points); the "what to do at the open" list belongs to the
  next morning's premarket brief, so there is no separate postmarket forecast mail.
- an evening trigger that slips past midnight still sends yesterday's evening brief
  when yesterday was a trading day and its evening slot was not sent
- runs main.py with the resolved session

Usage: python slot_runner.py premarket|midday|evening
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

CST = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parent
DATA = (ROOT.parent / "data" / "sector_brief") if (ROOT.parent / ".github").exists() else (ROOT / "data")
SENT_STATE = DATA / "sent_slots.json"

# Intended slot -> (target hour, minute) in Beijing time. Late triggers are re-mapped
# by wall clock rather than skipped, so any delay still delivers a sensible brief.
# Intraday: one flash per hour through the ~4 trading hours (10:15 / 11:15 / 13:15 / 14:15).
SLOTS = {
    "premarket": (8, 45),
    "intraday1": (10, 15),
    "intraday2": (11, 15),
    "midday": (12, 45),
    "intraday3": (13, 15),
    "intraday4": (14, 15),
    "evening": (22, 0),
}
INTRADAY_SLOTS = ("intraday1", "intraday2", "intraday3", "intraday4")
EARLY_MIN = 45                    # anchors may be up to 45 minutes early; wait for target


def _now() -> datetime:
    return datetime.now(CST)


def _stamp() -> str:
    return _now().strftime("%H:%M:%S")


def _load_sent() -> dict:
    try:
        data = json.loads(SENT_STATE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _mark_sent(day: str, session: str) -> None:
    data = _load_sent()
    cutoff = (_now() - timedelta(days=7)).strftime("%Y-%m-%d")
    data = {k: v for k, v in data.items() if k >= cutoff and isinstance(v, list)}
    bucket = data.setdefault(day, [])
    if session not in bucket:
        bucket.append(session)
    DATA.mkdir(parents=True, exist_ok=True)
    SENT_STATE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def _is_trading_day(now: datetime) -> tuple[bool, str]:
    if now.weekday() >= 5:
        return False, "weekend"
    try:
        import sources
        dates = sources.fetch_trading_calendar()
        if dates:
            return (now.strftime("%Y-%m-%d") in dates), "akshare calendar"
    except Exception as exc:  # noqa: BLE001
        return True, f"calendar unavailable ({exc.__class__.__name__}), assume trading day"
    return True, "calendar empty, assume trading day"


def _session_by_clock(now: datetime) -> str:
    """Map the current Beijing clock to the session a report should carry.

    Three fixed briefs: premarket (08:45) / midday (12:45) / evening (22:00).
    A late trigger that lands after the close (>=14:45) maps to evening: that one
    brief does today's review + tomorrow's watch points, and only the next morning's
    premarket brief gives "what to do at the open" — so a late midday/premarket
    trigger never sends an extra "postmarket forecast" mail on top of evening.
    """
    minute = now.hour * 60 + now.minute
    if minute < 11 * 60 + 30:
        return "premarket"
    if minute < 14 * 60 + 45:
        return "midday"
    return "evening"


def _sleep_until(target: datetime) -> None:
    while True:
        left = (target - _now()).total_seconds()
        if left <= 0:
            return
        time.sleep(min(left, 120))
        if left > 120:
            print(f"[slot] {_stamp()} waiting {left - 120:.0f}s for target", flush=True)


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] not in SLOTS:
        print("usage: python slot_runner.py premarket|intraday1..4|midday|evening")
        return 2
    intended = sys.argv[1]
    is_intraday = intended in INTRADAY_SLOTS
    hh, mm = SLOTS[intended]
    now = _now()
    day = now.strftime("%Y-%m-%d")
    target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    sent = _load_sent()

    # Early-morning catch-up: an evening trigger that slips past midnight still belongs
    # to yesterday's evening slot when yesterday was a trading day and it was not sent.
    minute = now.hour * 60 + now.minute
    if intended == "evening" and minute < 8 * 60 + 30:
        yday = now - timedelta(days=1)
        y_key = yday.strftime("%Y-%m-%d")
        y_trading, _ = _is_trading_day(yday.replace(hour=10))
        if y_trading and "evening" not in (sent.get(y_key) or []):
            print(f"[slot] {_stamp()} early-morning catch-up: sending yesterday evening ({y_key})", flush=True)
            result = subprocess.run([sys.executable, "main.py", "--mode", "llm", "--session", "evening"])
            print(f"[slot] {_stamp()} evening({y_key}) exit={result.returncode}", flush=True)
            if result.returncode == 0:
                _mark_sent(y_key, "evening")
            return result.returncode

    trading, why = _is_trading_day(now)
    print(f"[slot] {now.strftime('%Y-%m-%d %H:%M:%S')} CST intended={intended} "
          f"trading={trading} ({why})", flush=True)
    if not trading:
        print("[slot] non-trading day, skip", flush=True)
        return 0

    offset_min = (now - target).total_seconds() / 60
    if offset_min < -EARLY_MIN:
        print(f"[slot] triggered {-offset_min:.0f} min before {intended} target, skip", flush=True)
        return 0

    # Intraday flash is time-sensitive: if the trigger arrives too late (>30 min), skip it
    # instead of sending a stale "盘前/午盘" body under an intraday title.
    if is_intraday and offset_min > 30:
        print(f"[slot] {intended} arrived {offset_min:.0f} min late -> skip (intraday is time-sensitive)", flush=True)
        return 0

    # Resolve the session to send: inside the slot's window use intended; if late,
    # re-map by current Beijing time so a delayed trigger still sends a usable brief.
    session = "intraday" if is_intraday else intended
    if not is_intraday and offset_min > 40:
        mapped = _session_by_clock(now)
        if mapped != intended:
            print(f"[slot] {intended} trigger arrived {offset_min:.0f} min late -> re-map to {mapped}", flush=True)
        session = mapped

    sent_key = intended if is_intraday else session
    if sent_key in (sent.get(day) or []):
        print(f"[slot] {sent_key} already sent today, skip", flush=True)
        return 0

    if offset_min < 0:
        print(f"[slot] early by {-offset_min:.0f} min, waiting until {hh:02d}:{mm:02d} CST", flush=True)
        _sleep_until(target)

    print(f"[slot] {_stamp()} run {session} ({intended})", flush=True)
    cmd = [sys.executable, "main.py", "--mode", "llm", "--session", session]
    if is_intraday:
        cmd += ["--slot", intended]
    result = subprocess.run(cmd)
    print(f"[slot] {_stamp()} {session}({intended}) exit={result.returncode}", flush=True)
    if result.returncode == 0:
        _mark_sent(day, sent_key)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
