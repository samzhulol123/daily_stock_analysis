"""Dated policy windows and overnight 'already happened' checks.

News scanners only see headlines that already printed. This module keeps a short
calendar of known decision windows, and marks overnight votes/signings as facts
so the premarket brief cannot treat them as still pending.

Only systemic / macro windows belong here. Local framework agreements, single-company
asset transfers, guarantees and loan extensions are noise and must not enter the brief.
"""
from __future__ import annotations

import re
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
    {
        "id": "consumer_loan_subsidy",
        "title": "消费贷贴息 / 促消费窗口",
        "deadline": "2027-12-31",
        "keywords": ("消费贷", "贴息", "以旧换新", "促消费", "国补"),
        "boards": ("白酒", "酒店餐饮", "旅游", "白色家电", "汽车零部件"),
        "note": "消费刺激若延期到2027，要拆开白酒、酒店餐饮、旅游免税、家电，不能写成大消费一笔带过。",
    },
    {
        "id": "medical_insurance_law",
        "title": "医保执法 / 医保支付改革",
        "deadline": "",
        "keywords": ("医保法", "医保执法", "医保支付", "集采"),
        "boards": ("创新药", "医疗器械", "医疗服务"),
        "note": "医保规则落地是中期催化，先分清创新药受益还是仿制药/器械承压。",
    },
)

DONE_MARKERS = ("通过", "签署", "已签署", "表决通过", "送交特朗普", "落地", "生效")
PENDING_MARKERS = ("待表决", "将表决", "即将", "预期", "可能签署")
SYSTEMIC_KEYS = (
    "法案", "关税", "出口管制", "行政令", "国常会", "政治局", "国务院",
    "央行", "证监会", "财政部", "发改委", "降准", "降息", "专项债", "以旧换新",
    "消费贷", "贴息", "医保", "集采", "芯片", "制裁", "实体清单",
    "总统签署", "签署法案",
)
CORP_NOISE = re.compile(
    r"框架协议|资产重组|资产转让|股权转让|受让.+股权|对外担保|融资担保|提供担保|"
    r"担保额度|展期|延期至|减持计划|回购进展|工商变更|设立子公司|"
    r"董事会决议|监事会决议|股东会决议"
)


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


def is_systemic_policy(text: str) -> bool:
    blob = text or ""
    if not blob:
        return False
    if CORP_NOISE.search(blob) and not any(k in blob for k in SYSTEMIC_KEYS):
        return False
    return any(k in blob for k in SYSTEMIC_KEYS)


def _hits(news: list[dict], keywords: tuple[str, ...]) -> list[dict]:
    out = []
    for item in news or []:
        text = str(item.get("text") or "")
        if text and any(k in text for k in keywords) and is_systemic_policy(text):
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
        near = left is not None and -1 <= left <= 21
        long_horizon = win["id"] in ("consumer_loan_subsidy", "medical_insurance_law")
        if not hits and not near and not (long_horizon and left is not None and 0 < left <= 120):
            continue
        action = "按已落地事实写，不得再写成待表决/待签署"
        if status != "已落地":
            action = "写入 03/04：未计价就提示风险或映射，不得等开盘后再补"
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
        if not text or not is_systemic_policy(text):
            continue
        if any(k in text for k in DONE_MARKERS) and any(
            k in text for k in ("法案", "关税", "出口管制", "行政令", "签署", "国常会", "政治局")
        ):
            overnight_facts.append({
                "time": item.get("time") or "",
                "source": item.get("source") or "",
                "text": text[:180],
            })
        if len(overnight_facts) >= 4:
            break
    return {
        "as_of": today.strftime("%Y-%m-%d %H:%M"),
        "windows": rows,
        "overnight_facts": overnight_facts,
        "active": bool(rows or overnight_facts),
    }


def watch_markdown(watch: dict | None) -> str:
    """Compact bullets for merging into 03/04. Never emit a standalone 政策窗口 heading."""
    watch = watch or {}
    if not watch.get("active"):
        return ""
    lines = []
    for row in watch.get("windows") or []:
        left = row.get("days_left")
        left_s = f"，剩余 {left} 天" if left is not None else ""
        boards = "、".join(row.get("boards") or [])
        lines.append(
            f"- 政策窗口｜{row.get('title')}｜{row.get('status')}{left_s}｜映射 {boards}｜{row.get('action')}"
        )
    for fact in watch.get("overnight_facts") or []:
        lines.append(f"- 隔夜已落地：[{fact.get('source')}] {fact.get('text')}")
    return "\n".join(lines)
