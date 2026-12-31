"""Clock-driven slot runner for the daily briefs.

GitHub `schedule` on this fork is often delayed by hours or dropped. This script
does not trust the cron payload: every invocation reads Beijing time, picks the
latest due-but-unsent slot, sends it, and records the slot in sent_slots.json.

Usage:
  python slot_runner.py auto
  python slot_runner.py            # same as auto
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

CST = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parent
DATA = (ROOT.parent / "data" / "sector_brief") if (ROOT.parent / ".github").exists() else (ROOT / "data")
SENT_STATE = DATA / "sent_slots.json"

# name, target hour, target minute, window start minute-of-day, window end (exclusive)
# Non-trading: premarket 08:45 / midday 12:45 / evening 22:00, once each.
# Trading session: every 30 minutes.
SLOTS = (
    ("premarket", 8, 45, 8 * 60 + 30, 9 * 60 + 25),
    ("t1000", 10, 0, 10 * 60 + 0, 10 * 60 + 30),
    ("t1030", 10, 30, 10 * 60 + 30, 11 * 60 + 0),
    ("t1100", 11, 0, 11 * 60 + 0, 11 * 60 + 30),
    ("t1130", 11, 30, 11 * 60 + 30, 12 * 60 + 45),
    ("midday", 12, 45, 12 * 60 + 45, 13 * 60 + 0),
    ("t1300", 13, 0, 13 * 60 + 0, 13 * 60 + 30),
    ("t1330", 13, 30, 13 * 60 + 30, 14 * 60 + 0),
    ("t1400", 14, 0, 14 * 60 + 0, 14 * 60 + 30),
    ("t1430", 14, 30, 14 * 60 + 30, 15 * 60 + 0),
    ("t1500", 15, 0, 15 * 60 + 0, 15 * 60 + 30),
    ("evening", 22, 0, 21 * 60 + 50, 24 * 60),
)
SLOT_NAMES = tuple(s[0] for s in SLOTS)
INTRADAY_SLOTS = tuple(name for name in SLOT_NAMES if name.startswith("t"))
SESSION_OF = {
    "premarket": "premarket",
    "midday": "midday",
    "evening": "evening",
    **{name: "intraday" for name in INTRADAY_SLOTS},
}


def _now() -> datetime:
    return datetime.now(CST)


def _stamp() -> str:
    return _now().strftime("%H:%M:%S")


def _minute_of(now: datetime) -> int:
    return now.hour * 60 + now.minute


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


def slot_by_name(name: str) -> tuple | None:
    for row in SLOTS:
        if row[0] == name:
            return row
    return None


def in_window(name: str, now: datetime) -> bool:
    row = slot_by_name(name)
    if not row:
        return False
    minute = _minute_of(now)
    return row[3] <= minute < row[4]


def due_slots(now: datetime, sent_today: list[str] | None = None) -> list[str]:
    """Slots whose window has opened and that have not been sent yet."""
    sent_today = sent_today or []
    minute = _minute_of(now)
    out = []
    for name, _hh, _mm, start, end in SLOTS:
        if start <= minute < end and name not in sent_today:
            out.append(name)
    return out


def latest_due_slot(now: datetime, sent_today: list[str] | None = None) -> str | None:
    due = due_slots(now, sent_today)
    return due[-1] if due else None


def expired_unsent(now: datetime, sent_today: list[str] | None = None) -> list[str]:
    """Slots whose window has already closed today and were never sent."""
    sent_today = sent_today or []
    minute = _minute_of(now)
    out = []
    for name, _hh, _mm, _start, end in SLOTS:
        if minute >= end and name not in sent_today:
            out.append(name)
    return out


def previous_trading_day(now: datetime) -> str | None:
    """Last A-share session before `now`. Monday looks back to Friday."""
    day = now - timedelta(days=1)
    for _ in range(10):
        trading, _why = _is_trading_day(day.replace(hour=10, minute=0, second=0, microsecond=0))
        if trading:
            return day.strftime("%Y-%m-%d")
        day -= timedelta(days=1)
    return None


def evening_catchup_day(now: datetime, sent: dict, last_trading_day: str | None) -> str | None:
    """Catch up the last trading day's evening brief, but never on Saturday/Sunday.

    Friday evening is a normal slot. If it was missed, Monday morning before 08:30
    may send Friday's evening. Weekend itself stays silent.
    """
    if now.weekday() >= 5:
        return None
    minute = _minute_of(now)
    if minute >= 8 * 60 + 30:
        return None
    if last_trading_day and "evening" not in (sent.get(last_trading_day) or []):
        return last_trading_day
    return None


def _sleep_until(target: datetime) -> None:
    while True:
        left = (target - _now()).total_seconds()
        if left <= 0:
            return
        time.sleep(min(left, 120))
        if left > 120:
            print(f"[slot] {_stamp()} waiting {left - 120:.0f}s for target", flush=True)


def _run_main(session: str, slot: str = "") -> int:
    mode = os.environ.get("BRIEF_MODE") or "llm"
    cmd = [sys.executable, "main.py", "--mode", mode, "--session", session]
    if slot:
        cmd += ["--slot", slot]
    if str(os.environ.get("BRIEF_NO_EMAIL") or "").lower() == "true":
        cmd.append("--no-email")
    print(f"[slot] {_stamp()} run {' '.join(cmd[1:])}", flush=True)
    result = subprocess.run(cmd)
    print(f"[slot] {_stamp()} {session}({slot or session}) exit={result.returncode}", flush=True)
    return result.returncode


def resolve_auto(now: datetime | None = None, sent: dict | None = None,
                 trading: bool | None = None, yesterday_trading: bool | None = None,
                 last_trading_day: str | None = None) -> dict:
    """Pure resolver used by tests: decide catch-up / send / skip without side effects."""
    now = now or _now()
    sent = sent if sent is not None else _load_sent()
    day = now.strftime("%Y-%m-%d")
    if now.weekday() >= 5:
        return {"action": "skip", "reason": "weekend", "day": day}
    if last_trading_day is None:
        if yesterday_trading is False:
            last_trading_day = previous_trading_day(now)
        elif yesterday_trading is True:
            last_trading_day = (now - timedelta(days=1)).strftime("%Y-%m-%d")
        else:
            last_trading_day = previous_trading_day(now)
    catch = evening_catchup_day(now, sent, last_trading_day)
    if catch:
        return {"action": "catchup_evening", "day": catch, "slot": "evening"}
    if trading is None:
        trading, _ = _is_trading_day(now)
    if not trading:
        return {"action": "skip", "reason": "non-trading day", "day": day}
    sent_today = list(sent.get(day) or [])
    expired = expired_unsent(now, sent_today)
    slot = latest_due_slot(now, sent_today)
    if not slot:
        return {"action": "skip", "reason": "no due slot", "day": day, "expired": expired}
    return {"action": "send", "day": day, "slot": slot, "expired": expired}


def main() -> int:
    arg = (sys.argv[1] if len(sys.argv) > 1 else "auto").strip().lower()
    if arg not in ("auto", "") and arg not in SLOT_NAMES:
        print("usage: python slot_runner.py auto|premarket|midday|evening|t1000|t1030|...")
        return 2

    now = _now()
    sent = _load_sent()
    print(f"[slot] {now.strftime('%Y-%m-%d %H:%M:%S')} CST arg={arg or 'auto'}", flush=True)

    # Manual override still allowed for a forced session, but schedule uses auto.
    if arg in SLOT_NAMES:
        decision = {"action": "send", "day": now.strftime("%Y-%m-%d"), "slot": arg, "expired": []}
        trading, why = _is_trading_day(now)
        if arg == "evening" and _minute_of(now) < 8 * 60 + 30:
            catch = evening_catchup_day(now, sent, previous_trading_day(now))
            if catch:
                decision = {"action": "catchup_evening", "day": catch, "slot": "evening"}
        elif not trading:
            print(f"[slot] non-trading day ({why}), skip", flush=True)
            return 0
    else:
        decision = resolve_auto(now, sent)

    if decision["action"] == "skip":
        print(f"[slot] skip: {decision.get('reason')}", flush=True)
        for name in decision.get("expired") or []:
            _mark_sent(decision["day"], name)
        return 0

    day = decision["day"]
    slot = decision["slot"]
    if decision["action"] != "catchup_evening":
        if slot in (_load_sent().get(day) or []):
            print(f"[slot] {slot} already sent today, skip", flush=True)
            return 0
        row = slot_by_name(slot)
        if row and arg in ("auto", ""):
            target = now.replace(hour=row[1], minute=row[2], second=0, microsecond=0)
            if _now() < target:
                print(f"[slot] early, waiting until {row[1]:02d}:{row[2]:02d} CST", flush=True)
                _sleep_until(target)

    session = SESSION_OF[slot]
    code = _run_main(session, slot if slot in INTRADAY_SLOTS else "")
    if code == 0:
        _mark_sent(day, slot)
        if decision["action"] != "catchup_evening":
            for name in decision.get("expired") or []:
                _mark_sent(day, name)
            # Earlier windows that closed while this run was waiting should not fire later.
            for name in expired_unsent(_now(), _load_sent().get(day) or []):
                if name != slot:
                    _mark_sent(day, name)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
