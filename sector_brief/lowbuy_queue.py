"""Carry low-buy watch names across sessions so later pullbacks are not dropped.

The queue is deterministic. The brief writer must discuss every live name; it may
not replace yesterday's software/cyber watch with an unrelated defensive board.
"""
from __future__ import annotations

import json
from pathlib import Path

import decision

QUEUE_FILE = "lowbuy_queue.json"
LIVE = ("等回踩", "等次日确认", "可触发")
MAX_LIVE = 8


def _load(path: Path) -> list[dict]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:  # noqa: BLE001
        return []


def _save(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows[-40:], ensure_ascii=False, indent=1), encoding="utf-8")


def load_queue(data_dir: Path | str | None) -> list[dict]:
    if not data_dir:
        return []
    return _load(Path(data_dir) / QUEUE_FILE)


def _board_map(ctx: dict) -> dict[str, dict]:
    out = {}
    for row in (ctx.get("industries") or []) + (ctx.get("focus_concepts") or []) + (ctx.get("consumer_boards") or []):
        name = str(row.get("name") or "")
        if name:
            out[name] = row
    return out


def _status_for(row: dict | None, prev: dict | None = None) -> str:
    row = row or {}
    pct = row.get("pct")
    pct5 = row.get("pct5") or 0
    main = row.get("main") or 0
    main5 = row.get("main5") or 0
    main20 = row.get("main20") or 0
    if pct is not None and pct <= -4 and main < 0:
        return "失效剔除"
    if pct is not None and (pct >= 5 or pct5 >= 12):
        return "等回踩"
    prev_status = str((prev or {}).get("status") or "")
    if prev_status == "等次日确认" and main > 0 and (pct or 0) >= 0:
        return "等回踩" if (pct or 0) >= 2 else "可触发"
    if main20 <= 0 and main >= 10 and main5 <= 0:
        return "等次日确认"
    if (pct or 0) < 2 and (main > 0 or main5 > 0):
        return "可触发"
    if prev_status in LIVE:
        return prev_status
    return "等回踩"


def _hold_for(status: str, row: dict | None = None) -> str:
    row = row or {}
    if status == "等次日确认" or (row.get("pct") or 0) >= 5:
        return "1~3个交易日或不做"
    if (row.get("main20") or 0) > 0:
        return "5~10个交易日"
    return "5~10个交易日"


def seed_from_context(ctx: dict, prev: list[dict] | None = None) -> list[dict]:
    """Build today's live queue from yesterday's names, candidates and hot sub-branches."""
    boards = _board_map(ctx)
    prev_map = {str(x.get("board") or ""): x for x in (prev or []) if x.get("board")}
    names: list[str] = []

    def add(name: str) -> None:
        if name and name not in names and decision.is_lowbuy_theme(name):
            names.append(name)

    for item in prev or []:
        if item.get("status") in LIVE:
            add(str(item.get("board") or ""))
    for item in ctx.get("lowbuy_candidates") or []:
        add(str(item.get("name") or ""))
    for row in boards.values():
        name = str(row.get("name") or "")
        pct = row.get("pct") or 0
        if pct >= 3 and any(k in name for k in (
            "网络安全", "信创", "国产软件", "华为算力", "软件开发", "IT服务",
            "人形机器人", "减速器", "丝杠", "执行器", "汽车零部件",
            "白酒", "酒店", "餐饮", "旅游", "免税", "家电", "工业金属",
        )):
            add(name)
    live = []
    for name in names:
        row = boards.get(name) or {}
        status = _status_for(row, prev_map.get(name))
        live.append({
            "board": name,
            "status": status,
            "hold": _hold_for(status, row),
            "pct": row.get("pct"),
            "main": row.get("main"),
            "main5": row.get("main5"),
            "note": _note(status),
        })
    kept = [x for x in live if x["status"] in LIVE][:MAX_LIVE]
    dropped = [x for x in live if x["status"] == "失效剔除"][:4]
    return kept + dropped


def _note(status: str) -> str:
    return {
        "等回踩": "已经涨过，今天不追，等回踩后再看",
        "等次日确认": "刚启动，先看第二天资金和涨跌家数能否续上",
        "可触发": "位置回到可观察区，仍要等对应半日窗口确认",
        "失效剔除": "逻辑或承接已坏，从低吸名单拿掉",
    }.get(status, "")


def update_queue(data_dir: Path | str, ctx: dict, body: str = "") -> list[dict]:
    prev = load_queue(data_dir)
    rows = seed_from_context(ctx, prev)
    # Keep names the brief actually discussed, even if the seeder missed them.
    text = body or ""
    boards = _board_map(ctx)
    have = {x["board"] for x in rows}
    for name, row in boards.items():
        if name in have or name not in text:
            continue
        if not decision.is_lowbuy_theme(name):
            continue
        if "低吸" not in text and "06" not in text:
            break
        status = _status_for(row)
        rows.append({
            "board": name, "status": status, "hold": _hold_for(status, row),
            "pct": row.get("pct"), "main": row.get("main"), "main5": row.get("main5"),
            "note": _note(status),
        })
        have.add(name)
    _save(Path(data_dir) / QUEUE_FILE, rows)
    return rows


def queue_markdown(rows: list[dict] | None) -> str:
    rows = rows or []
    if not rows:
        return ""
    lines = ["## 低吸后续队列", ""]
    for row in rows:
        lines.append(
            f"- {row.get('board')}｜{row.get('status')}｜持股周期：{row.get('hold')}｜{row.get('note')}"
        )
    lines.append("")
    return "\n".join(lines)
