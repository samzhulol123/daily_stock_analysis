"""Punctual slot runner for the three daily briefs.

GitHub `schedule` triggers on shared runners arrive late or get dropped (observed:
12:30 CST slot arrived 14:40; other slots missing; legacy 18:00 arrived 03:46 next day).
The workflow schedules an early "anchor" trigger plus an on-time trigger for each slot.

This script:
- skips weekends / A-share holidays (akshare calendar, with weekday fallback)
- skips if the same day+session was already sent (data/sector_brief/sent_slots.json)
- if triggered early, waits until the exact Beijing target minute
- if triggered very late (outside the catch-up window), skips instead of sending at a weird hour
- runs main.py with the slot's --session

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

# session -> (target hour, minute, catch-up window in minutes after target)
SLOTS = {
    "premarket": (8, 45, 40),   # usable until 09:25
    "midday": (12, 45, 35),     # usable until 13:20
    "evening": (22, 0, 90),     # usable until 23:30
}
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
        print("usage: python slot_runner.py premarket|midday|evening")
        return 2
    session = sys.argv[1]
    hh, mm, window = SLOTS[session]
    now = _now()
    day = now.strftime("%Y-%m-%d")
    target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)

    trading, why = _is_trading_day(now)
    print(f"[slot] {now.strftime('%Y-%m-%d %H:%M:%S')} CST session={session} "
          f"trading={trading} ({why})", flush=True)
    if not trading:
        return 0

    if session in _load_sent().get(day, []):
        print(f"[slot] {session} already sent today, skip", flush=True)
        return 0

    offset_min = (now - target).total_seconds() / 60
    if offset_min < -EARLY_MIN:
        print(f"[slot] triggered {-offset_min:.0f} min early, skip", flush=True)
        return 0
    if offset_min > window:
        print(f"[slot] triggered {offset_min:.0f} min late (window {window} min), skip", flush=True)
        return 0
    if offset_min < 0:
        print(f"[slot] early by {-offset_min:.0f} min, waiting until {hh:02d}:{mm:02d} CST", flush=True)
        _sleep_until(target)

    print(f"[slot] {_stamp()} run {session}", flush=True)
    result = subprocess.run([sys.executable, "main.py", "--mode", "llm", "--session", session])
    print(f"[slot] {_stamp()} {session} exit={result.returncode}", flush=True)
    if result.returncode == 0:
        _mark_sent(day, session)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
