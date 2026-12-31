"""Dated policy windows and overnight 'already happened' checks.

News scanners only see headlines that already printed. This module keeps a short
calendar of known decision windows, and marks overnight votes/signings as facts
so the premarket brief cannot treat them as still pending.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))

KNOWN_WINDOWS = (
    {
        "id": "copper_refined_232",
        "title": "美国精炼铜232关税窗口",
        "deadline": "2027-01-01",
        "keywords": ("精炼铜", "铜关税", "Section 232", "232"),
        "boards": ("工业金属", "铜概念", "有色金属"),
        "note": "2025-07-30公告预留：总统可决定是否对精炼铜征税；未签署前属于到期期权，不能等标题出现才看。",
    },
    {
        "id": "export_control_modernization",
        "title": "出口管制现代化法案",
        "deadline": "",
        "keywords": ("出口管制现代化", "MATCH法案", "芯片出口管制", "芯片法案"),
        "boards": ("半导体", "半导体设备", "通信设备", "光模块"),
        "note": "国会表决或总统签署会先冲击海外算力链，盘前必须核对是否已经落地。",
    },
)

DONE_MARKERS = ("通过", "签署", "已签署", "表决通过", "送交特朗普", "落地", "生效")
PENDING_MARKERS = ("待表决", "将表决", "即将", "预期", "可能签署")


def _today(as_of: datetime | None = None) -> datetime:
    return as_of or datetime.now(CST)


def _days_left(deadline: str, today: datetime) -> int | None:
    if not deadline:
        return None
    try:
        d = datetime.strptime(deadline, "%Y-%m-%d").replace(tzinfo=CST)
    except ValueError:
        return None
    return (d.date() - today.date()).days


def _hits(news: list[dict], keywords: tuple[str, ...]) -> list[dict]:
    out = []
    for item in news or []:
        text = str(item.get("text") or "")
        if text and any(k in text for k in keywords):
            out.append({
                "time": item.get("time") or "",
                "source": item.get("source") or "",
                "text": text[:180],
                "url": item.get("url") or "",
            })
        if len(out) >= 4:
            break
    return out


def _status(hits: list[dict]) -> str:
    blob = " ".join(h.get("text") or "" for h in hits)
    if any(k in blob for k in DONE_MARKERS) and not any(k in blob for k in PENDING_MARKERS):
        return "已落地"
    if hits:
        return "有新闻未确认落地"
    return "窗口临近但新闻未覆盖"


def build_policy_watch(news: list[dict], as_of: datetime | None = None) -> dict:
    today = _today(as_of)
    rows = []
    for win in KNOWN_WINDOWS:
        hits = _hits(news, win["keywords"])
        left = _days_left(win.get("deadline") or "", today)
        status = _status(hits)
        near = left is not None and -1 <= left <= 7
        if not hits and not near:
            continue
        action = "按已落地事实写，不得再写成待表决/待签署"
        if status != "已落地":
            action = "盘前必须单列该窗口：未计价就提示风险或映射，不得等开盘后再补"
        rows.append({
            "id": win["id"],
            "title": win["title"],
            "deadline": win.get("deadline") or "",
            "days_left": left,
            "status": status,
            "boards": list(win["boards"]),
            "note": win["note"],
            "action": action,
            "hits": hits,
        })
    overnight_facts = []
    for item in news or []:
        text = str(item.get("text") or "")
        if not text:
            continue
        if any(k in text for k in DONE_MARKERS) and any(
            k in text for k in ("法案", "关税", "出口管制", "行政令", "签署")
        ):
            overnight_facts.append({
                "time": item.get("time") or "",
                "source": item.get("source") or "",
                "text": text[:180],
            })
        if len(overnight_facts) >= 5:
            break
    return {
        "as_of": today.strftime("%Y-%m-%d %H:%M"),
        "windows": rows,
        "overnight_facts": overnight_facts,
        "active": bool(rows or overnight_facts),
    }


def watch_markdown(watch: dict | None) -> str:
    watch = watch or {}
    if not watch.get("active"):
        return ""
    lines = ["## 政策窗口", ""]
    for row in watch.get("windows") or []:
        left = row.get("days_left")
        left_s = f"，剩余 {left} 天" if left is not None else ""
        lines.append(
            f"- {row.get('title')}｜{row.get('status')}{left_s}｜{row.get('action')}"
        )
    for fact in watch.get("overnight_facts") or []:
        lines.append(f"- 隔夜已落地：[{fact.get('source')}] {fact.get('text')}")
    lines.append("")
    return "\n".join(lines)
