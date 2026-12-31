"""Render and send the daily pre-market A-share brief.

Design goals (from research on Morning Brew / Finimize / institutional morning
notes / Chinese pre-market accounts):
- Fixed section order every day, so readers never have to re-orient.
- Conclusion first: deep-dark hero (brand/date/reading time) then a blue callout
  with the one-line call. Everything else supports that call.
- Inline-styled table layout only (no flex/grid/external images), 660px wide,
  red = up/strong, green = down/weak, body text #1e293b.
- One accent colour (blue), red/green only for direction, grey for meta.
- Plain-text fallback attached; local HTML preview saved next to the Markdown.
"""
from __future__ import annotations

import html
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr

SMTP = {
    "qq.com": ("smtp.qq.com", 465),
    "foxmail.com": ("smtp.foxmail.com", 465),
    "163.com": ("smtp.163.com", 465),
    "126.com": ("smtp.126.com", 465),
    "gmail.com": ("smtp.gmail.com", 587),
    "outlook.com": ("smtp-mail.outlook.com", 587),
    "hotmail.com": ("smtp-mail.outlook.com", 587),
    "sina.com": ("smtp.sina.com", 465),
    "139.com": ("smtp.139.com", 465),
    "aliyun.com": ("smtp.aliyun.com", 465),
}

UP = "#dc2626"
DOWN = "#059669"
ACCENT = "#2563eb"
TEXT = "#1e293b"
MUTED = "#64748b"
LINE = "#e2e8f0"
BG = "#f1f5f9"

# Precompiled patterns: email rendering calls these helpers thousands of times per send.
_PLAIN_TIME_COLON = re.compile(r"(\d{1,2}):(\d{2})")
_PLAIN_TIME_DASH = re.compile(r"(\d{1,2})-(\d{2})(?!\d)")
_MD_BOLD = re.compile(r"\*\*(.+?)\*\*")
_MD_CODE = re.compile(r"`(.+?)`")
_MD_LINK = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_TONE_DOWN = re.compile(r"[-−]\d|跌|流出|回落|走弱|转负|退潮|失血|下探|走低|承压")
_TONE_UP = re.compile(r"\+\d|涨|流入|走强|转正|修复|放量|回升|走俏")


def _plain_time(text: str) -> str:
    """Break patterns QQ Mail auto-links (08:30, 12-15, 9.35) without inserting visible chars."""
    if ":" in text:
        text = _PLAIN_TIME_COLON.sub("\\1\u200b:\\2", text)
    if "-" in text:
        text = _PLAIN_TIME_DASH.sub("\\1\u2011\\2", text)
    return text


def _inline(text: str) -> str:
    safe = html.escape(text)
    if "**" in safe:
        safe = _MD_BOLD.sub('<strong style="color:#0f172a">\\1</strong>', safe)
    if "`" in safe:
        safe = _MD_CODE.sub('<code style="background:#f1f5f9;border-radius:3px;padding:0 3px">\\1</code>', safe)
    if "](" in safe:
        safe = _MD_LINK.sub(r'<a href="\2" style="color:#2563eb;text-decoration:none">\1</a>', safe)
    return _plain_time(safe)


# Sector keywords that get bolded in sections 7/8/9 (and anywhere else they appear).
BOARD_NAMES = [
    "半导体设备", "半导体材料", "半导体", "存储器", "长鑫存储", "HBM", "存储芯片", "存储",
    "人形机器人", "机器人执行器", "减速器", "丝杠", "机器人", "电机", "自动化设备",
    "汽车零部件", "乘用车", "特斯拉链", "特斯拉概念", "智能驾驶", "固态电池", "锂电池",
    "白酒", "酒店餐饮", "旅游", "免税", "白色家电", "啤酒", "乳业",
    "AI算力", "AI应用", "AI软件", "算力", "数据中心", "东数西算", "国产软件", "软件", "IT服务", "云计算",
    "光模块", "CPO", "液冷", "消费电子", "消费电子产业", "面板", "通信设备",
    "电力", "煤炭", "燃气", "火电", "风电", "光伏", "储能", "电网设备", "虚拟电厂",
    "银行", "保险", "证券", "红利", "白酒", "旅游及景区", "旅游", "免税", "休闲食品", "食品饮料", "消费",
    "创新药", "医药", "军工", "商业航天", "低空经济", "稀土永磁", "稀土", "黄金", "有色", "铜",
    "房地产", "地产", "基建", "航运", "航空", "化工", "钢铁",
]


_SENTIMENT_PAT = re.compile(r"<strong[^>]*>\s*(利好|利空)\s*</strong>")
_SENTIMENT_STYLE = {
    "利好": f'<span style="display:inline-block;padding:0 5px;border-radius:3px;background:#fef2f2;color:{UP};font-weight:700">利好</span>',
    "利空": f'<span style="display:inline-block;padding:0 5px;border-radius:3px;background:#ecfdf5;color:{DOWN};font-weight:700">利空</span>',
}

# One combined board-name pattern, built once (longest names first so e.g. 半导体设备 beats 半导体).
_BOARD_NAMES = sorted(BOARD_NAMES, key=len, reverse=True)
_BOARD_PAT = re.compile(
    r"(?<![A-Za-z0-9])(?:" + "|".join(re.escape(n) for n in _BOARD_NAMES) + r")(?![A-Za-z0-9])"
)
_TAG_SPLIT = re.compile(r"(<[^>]+>)")
_BOARD_BOLD = lambda m: f'<strong style="color:#0f172a">{m.group(0)}</strong>'  # noqa: E731


def _sentiment_spans(html_text: str) -> str:
    """Color explicit '**利好**' / '**利空**' markers in 06 隔夜外盘 red/green.

    Only markers that were bold in Markdown are colored, so ordinary prose like "利好兑现"
    stays plain. _inline() has already turned **X** into <strong>X</strong>.
    """
    return _SENTIMENT_PAT.sub(lambda m: _SENTIMENT_STYLE[m.group(1)], html_text)


def _bold_boards(html_text: str) -> str:
    """Wrap plain board names in <strong>, but never inside an existing tag or <strong> span."""
    # A stray '**' means the model's bold pair was split across spans/bullets; drop the marker.
    html_text = html_text.replace("**", "")
    if not any(n in html_text for n in BOARD_NAMES):
        return html_text
    out: list[str] = []
    in_strong = 0
    for token in _TAG_SPLIT.split(html_text):
        if token.startswith("<"):
            if token.startswith("<strong"):
                in_strong += 1
            elif token.startswith("</strong"):
                in_strong = max(0, in_strong - 1)
            out.append(token)
            continue
        if in_strong:
            out.append(token)
            continue
        out.append(_BOARD_PAT.sub(_BOARD_BOLD, token))
    return "".join(out)


def _tone(text: str) -> str:
    if _TONE_DOWN.search(text):
        return "down"
    if _TONE_UP.search(text):
        return "up"
    return "flat"


def _rich(text: str) -> str:
    """Common inline pipeline applied to nearly every rendered fragment."""
    if not text:
        return ""
    html_text = _dir_span(_inline(text))
    html_text = _bold_boards(html_text)
    if "利好" in html_text or "利空" in html_text:
        html_text = _sentiment_spans(html_text)
    return html_text


def _pill(label: str) -> str:
    """Small tag pill for board-state labels (共振/分歧/修复/脉冲/退潮)."""
    t = _tone(label)
    fg, bg = {"up": ("#b91c1c", "#fef2f2"), "down": ("#047857", "#ecfdf5"), "flat": ("#334155", "#f1f5f9")}[t]
    return (
        f'<span style="display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:700;'
        f'color:{fg};background:{bg};margin:0 4px 0 0;white-space:nowrap">{html.escape(label)}</span>'
    )


def _decision_pill(label: str) -> str:
    """Action pill: 加仓 (red) / 观望 (slate) / 减仓 (green)."""
    if "加仓" in label:
        fg, bg = "#b91c1c", "#fee2e2"
    elif "减仓" in label:
        fg, bg = "#047857", "#d1fae5"
    else:
        fg, bg = "#334155", "#e2e8f0"
    return (
        f'<span style="display:inline-block;padding:1px 9px;border-radius:999px;font-size:11px;font-weight:800;'
        f'color:{fg};background:{bg};border:1px solid {fg}33;margin:0 4px 0 0;white-space:nowrap">'
        f'决策·{html.escape(label)}</span>'
    )


_CARD_META = re.compile(
    r"[（(]((?:状态|类型|分支|子分支|链条|决策|持有周期|窗口|优先级|ETF)[：:].+)[）)]\s*$"
)


def _split_card_head(head_text: str) -> tuple[str, str]:
    """Split board title from metadata, even when the name itself has parentheses.

    Example: 软件开发/IT服务（含网络安全、信创）（状态：共振｜决策：观望）
    """
    text = (head_text or "").strip()
    m = _CARD_META.search(text)
    if not m:
        m = re.search(r"[（(]([^（）]*?(?:状态|决策|类型|窗口)[^（）]*)[）)]\s*$", text)
    if not m:
        return text, ""
    return text[:m.start()].strip(), m.group(1)


def _head_pills(raw: str) -> str:
    """Render board-state and decision pills when the head label carries '状态：…｜决策：…'."""
    parts = [p for p in re.split(r"[｜|]", raw) if p.strip()]
    out = []
    decision = ""
    decision_note = ""
    states = []
    etf = ""
    branch = ""
    chain = ""
    for part in parts:
        part = part.strip()
        if part.startswith(("决策", "操作")):
            decision = re.sub(r"^(?:决策|操作)\s*[:：]?\s*", "", part).strip()
            dm = re.match(r"(加仓|观望|减仓|持有|回避|低吸)", decision)
            if dm:
                decision = dm.group(1)
            nm = re.search(r"[（(]([^）)]+)[）)]", part)
            if nm:
                decision_note = nm.group(1).strip()
        elif part.startswith("ETF"):
            etf = re.sub(r"^ETF\s*[:：]?\s*", "", part).strip()
        elif part.startswith(("分支", "子分支")):
            branch = re.sub(r"^(?:分支|子分支)\s*[:：]?\s*", "", part).strip()
        elif part.startswith("链条"):
            chain = re.sub(r"^链条\s*[:：]?\s*", "", part).strip()
        elif part.startswith(("状态", "类型")):
            states.append(re.sub(r"^(?:状态|类型)\s*[:：]?\s*", "", part).strip())
        else:
            states.append(part)
    for st in states:
        if st:
            out.append(_pill(st))
    if chain:
        cf, cb = ("#b45309", "#fef3c7") if "海外" in chain else ("#047857", "#d1fae5")
        out.append(
            '<span style="display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:700;'
            f'color:{cf};background:{cb};margin:0 4px 0 0;white-space:nowrap">链条·' + html.escape(chain) + '</span>'
        )
    if branch:
        out.append(
            '<span style="display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:700;'
            'color:#1d4ed8;background:#dbeafe;margin:0 4px 0 0;white-space:nowrap">子分支·' + html.escape(branch) + '</span>'
        )
    if decision:
        out.append(_decision_pill(decision))
        if decision_note:
            out.append(
                '<span style="display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:600;'
                'color:#92400e;background:#fef3c7;margin:0 4px 0 0">' + html.escape(decision_note) + '</span>'
            )
    if etf:
        # Keep the ETF chip short: "sh588710 科创半导体设备ETF华泰柏瑞" -> show code + short name;
        # a sentence like "暂无匹配ETF，以观察标的价位为锚" goes to a muted note pill instead.
        is_note = bool(re.search(r"暂无|无匹配|省略|以观察标的", etf)) or len(etf) > 22
        if is_note:
            out.append(
                '<span style="display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:600;'
                'color:#64748b;background:#f1f5f9;margin:0 4px 0 0">' + html.escape(etf) + '</span>'
            )
        else:
            out.append(
                '<span style="display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:700;'
                'color:#0e7490;background:#ecfeff;margin:0 4px 0 0;white-space:nowrap">ETF ' + html.escape(etf) + '</span>'
            )
    return "".join(out)


_UP_WORDS = ("上扬", "走高", "走强", "回升", "反弹", "上涨", "涨", "升", "增")
_DOWN_WORDS = ("下滑", "回落", "走低", "走弱", "下探", "收窄", "下跌", "跌", "降", "减")


def _dir_span(text: str) -> str:
    """Color signed/verbal change numbers only (red=up, green=down).

    A bare number such as "4.86%" or "10Y 4.86%" is a level, not a direction,
    so it stays uncolored. Only "+x%", "-x%", "涨x%", "跌x%" get a color.
    """
    def repl(m: re.Match) -> str:
        sign = m.group(1) or ""
        word = m.group(2) or ""
        if sign in ("+", "＋"):
            return f'<span style="color:{UP};font-weight:700">{m.group(0)}</span>'
        if sign in ("-", "−", "–", "—"):
            return f'<span style="color:{DOWN};font-weight:700">{m.group(0)}</span>'
        if word:
            if any(word.endswith(w) for w in _DOWN_WORDS):
                return f'<span style="color:{DOWN};font-weight:700">{m.group(0)}</span>'
            if any(word.endswith(w) for w in _UP_WORDS):
                return f'<span style="color:{UP};font-weight:700">{m.group(0)}</span>'
        return m.group(0)

    return _DIR_PAT.sub(repl, text)


_UP_ALT = "|".join(sorted(_UP_WORDS, key=len, reverse=True))
_DOWN_ALT = "|".join(sorted(_DOWN_WORDS, key=len, reverse=True))
_DIR_PAT = re.compile(
    r"([+＋]|[-−–—])?\s*((?:" + _UP_ALT + r"|" + _DOWN_ALT + r"))?\s*(\d+(?:\.\d+)?%)"
)


class Brief:
    def __init__(self, date: str, board_date: str, title: str = "A股盘前简报", session_cn: str = "盘前") -> None:
        self.date = date
        self.board_date = board_date
        self.title = title
        self.session_cn = session_cn
        self.sections: list[tuple[str, list[str]]] = []

    # ---------- parsing ----------
    @classmethod
    def parse(cls, markdown: str, date: str = "", board_date: str = "", session_cn: str = "盘前") -> "Brief":
        title = "A股盘前简报" if session_cn in ("盘前", "") else f"A股{session_cn}简报"
        if session_cn.startswith("盘中"):
            title = "A股盘中快报"
        b = cls(date, board_date, title=title, session_cn=session_cn)
        current: list[str] | None = None
        # Intraday flash has no "## NN" sections: split by bold sub-headers into a single
        # pseudo-section "盘中快报" instead of dropping the body.
        has_h2 = any(line.strip().startswith("## ") for line in markdown.splitlines())
        flash_lines: list[str] = []
        for raw in markdown.splitlines():
            s = raw.strip()
            if not s:
                continue
            if s.startswith("# "):
                if not date:
                    m = re.search(r"(\d{4}-\d{2}-\d{2})", s)
                    if m:
                        b.date = m.group(1)
                continue
            if s.startswith("## "):
                current = []
                b.sections.append((s[3:].strip(), current))
                continue
            if s.startswith("### "):
                sub = s[4:].strip()
                if "今日推演" in sub:
                    if current is not None:
                        current.append(f"__FORECAST__{sub}")
                elif current is not None:
                    current.append(f"__SUB__{sub}")
                continue
            if s == "---":
                continue
            if current is not None:
                current.append(s)
            elif not has_h2:
                flash_lines.append(s)
        if not b.sections and flash_lines:
            b.sections.append(("盘中快报", flash_lines))
        return b


# ---------- HTML builder ----------

def _hero(b: Brief, reading_min: int) -> str:
    date_cn = b.date
    is_flash = "盘中" in (b.session_cn or "")
    board_tag = f"{html.escape(b.board_date or '—')} 实时" if is_flash else f"{html.escape(b.board_date or '—')} 收盘"
    news_tag = "消息：近 4 小时增量" if is_flash else (
        "消息：近 72 小时" if (b.session_cn or "") == "盘前" else
        "消息：近 36 小时" if (b.session_cn or "") == "午盘" else
        "消息：近 48 小时")
    badges = [f"盘面：{board_tag}", news_tag]
    badges += [f"约 {reading_min} 分钟读完", "红涨绿跌 · 仅供研究"]
    tags = "".join(
        f'<span style="display:inline-block;margin:0 6px 4px 0;padding:2px 9px;border-radius:999px;'
        f'background:#1e293b;border:1px solid #334155;color:#cbd5e1;font-size:11.5px">'
        f'{html.escape(x)}</span>'
        for x in badges
    )
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" width="100%" '
        'style="background:#0f172a;border-radius:12px;margin-bottom:16px;table-layout:fixed">'
        '<tr><td style="padding:20px 22px">'
        f'<div style="font-size:11px;font-weight:700;letter-spacing:.14em;color:#93c5fd;margin-bottom:8px">A-SHARE SECTOR BRIEF · {html.escape(b.session_cn)}</div>'
        f'<div style="font-size:23px;font-weight:700;line-height:1.25;color:#ffffff;margin-bottom:4px;word-break:break-word">{html.escape(b.title)}</div>'
        f'<div style="font-size:13px;color:#cbd5e1;margin-bottom:10px">{html.escape(date_cn)} · {html.escape(b.session_cn)}版</div>'
        f'<div style="line-height:1.9">{tags}</div>'
        '</td></tr></table>'
    )


def _callout(text: str, label: str = "今日定调", color: str = ACCENT) -> str:
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" width="100%" '
        'style="background:#eff6ff;border-radius:10px;margin-bottom:14px;table-layout:fixed">'
        '<tr><td style="padding:13px 15px;border-left:4px solid ' + color + '">'
        f'<div style="font-size:11px;font-weight:700;color:{color};letter-spacing:.06em;margin-bottom:4px">{html.escape(label)}</div>'
        f'<div style="font-size:15.5px;line-height:1.65;color:#0f172a"><strong style="color:#0f172a">{_inline(text)}</strong></div>'
        '</td></tr></table>'
    )


def _action_rows(items: list[str]) -> list[str]:
    """Render the 01 操作清单 as one visual card per action, splitting stuffed paragraphs.

    Models sometimes dump "半导体设备…；通信设备…；半导体…" into one bullet. Split on
    top-level semicolons so each board gets its own row, and add a 「已持有 / 未持有 /
    降仓」 tag so the reader can scan which side the action applies to.
    """
    out: list[str] = []
    for raw in items:
        for chunk in _split_inline_items(raw):
            txt = chunk.strip()
            if not txt:
                continue
            tag = ""
            if re.search(r"^(?:已持有|持仓|持有者)", txt) or "已持有" in txt[:8]:
                tag = ('<span style="display:inline-block;padding:1px 7px;border-radius:999px;font-size:10.5px;'
                       'font-weight:800;color:#b45309;background:#fef3c7;margin-right:5px">已持有</span>')
            elif re.search(r"^(?:未持有|空仓|新买|买入)", txt) or "未持有" in txt[:8]:
                tag = ('<span style="display:inline-block;padding:1px 7px;border-radius:999px;font-size:10.5px;'
                       'font-weight:800;color:#1d4ed8;background:#dbeafe;margin-right:5px">未持有</span>')
            elif re.search(r"降仓|总仓|全线|开关", txt):
                tag = ('<span style="display:inline-block;padding:1px 7px;border-radius:999px;font-size:10.5px;'
                       'font-weight:800;color:#b91c1c;background:#fee2e2;margin-right:5px">降仓开关</span>')
            # strip the leading "已持有者：" / "未持有者：" / "已持有科技链者：" prefix since it is now a tag
            txt = re.sub(r"^(?:已持有|未持有|持仓|空仓|持有)者?[^：:]{0,8}[：:｜|]\s*", "", txt)
            body_html = _rich(txt)
            out.append(
                '<div style="margin:3px 15px;padding:7px 10px;background:#fff7ed;border-radius:6px;'
                'border-left:3px solid #f97316">'
                f'<div style="font-size:13px;line-height:1.65;color:#7c2d12">{tag}{body_html}</div></div>'
            )
    return out


def _callout_section(lines: list[str]) -> str:
    """01 今日推演: 一句话结论 + 盘面与情绪 (bullets) + 今日推演 (cards) + 操作清单 + 全局风险."""
    concl = ""
    blocks = {"board": [], "trends": [], "actions": [], "global": []}
    cur = None
    for l in lines:
        txt = l.replace("**", "").strip()
        if not txt:
            continue
        if txt.startswith(("一句话结论", "结论：")):
            cur = None
            concl = re.sub(r"^(?:一句话结论|结论)\s*[:：]?\s*", "", txt).strip()
        elif txt.startswith(("盘面与情绪", "盘面数据", "情绪与量能")):
            cur = "board"
            rest = re.sub(r"^(?:盘面与情绪|盘面数据|情绪与量能)\s*[（(][^）)]*[）)]\s*[:：]?\s*", "", txt)
            rest = re.sub(r"^(?:盘面与情绪|盘面数据|情绪与量能)\s*[:：]?\s*", "", rest).strip()
            if rest:
                blocks["board"].append(rest)
        elif txt.startswith("今日推演"):
            cur = "trends"
            rest = re.sub(r"^今日推演\s*[（(][^）)]*[）)]\s*[:：]?\s*", "", txt)
            rest = re.sub(r"^今日推演\s*[:：]?\s*", "", rest).strip()
            if rest:
                blocks["trends"].append(rest)
        elif txt.startswith(("操作清单", "今日操作", "持仓动作", "下午操作")):
            cur = "actions"
            rest = re.sub(r"^(?:操作清单|今日操作|持仓动作|下午操作)\s*[（(][^）)]*[）)]\s*[:：]?\s*", "", txt)
            rest = re.sub(r"^(?:操作清单|今日操作|持仓动作|下午操作)\s*[:：]?\s*", "", rest).strip()
            if rest:
                blocks["actions"].append(rest)
        elif txt.startswith("全局风险"):
            cur = "global"
            rest = re.sub(r"^全局风险\s*[（(][^）)]*[）)]\s*[:：]?\s*", "", txt)
            rest = re.sub(r"^全局风险\s*[:：]?\s*", "", rest).strip()
            if rest:
                blocks["global"].append(rest)
        elif cur:
            blocks[cur].append(txt)
        # anything before the first label (old 定调 paragraph) is ignored
    rows = []
    if concl:
        inner = _inline(concl)
        inner = re.sub(r"</?strong[^>]*>", "", inner)  # flatten so the whole line can be one bold span
        rows.append(
            '<div style="background:#eff6ff;padding:13px 15px;border-left:4px solid ' + ACCENT + '">'
            f'<div style="font-size:11px;font-weight:700;color:{ACCENT};letter-spacing:.06em;margin-bottom:4px">一句话结论</div>'
            f'<div style="font-size:15.5px;line-height:1.7;color:#0f172a"><strong style="color:#0f172a">{inner}</strong></div>'
            '</div>'
        )

    def block_head(label: str, color: str) -> str:
        return (f'<div style="font-size:11px;font-weight:700;color:{color};letter-spacing:.06em;'
                f'padding:9px 15px 2px;border-top:1px solid #e2e8f0">{label}</div>')

    def bullet_rows(items: list[str], color: str) -> str:
        return "".join(
            f'<div style="margin:3px 15px 3px 15px;padding:6px 10px;background:#f8fafc;border-radius:6px;border-left:3px solid {color}">'
            f'<div style="font-size:12.5px;line-height:1.65;color:#334155">{_rich(x)}</div></div>'
            for x in items
        )

    if blocks["board"]:
        rows.append(block_head("盘面与情绪", "#64748b"))
        # Highlight the defensive-flow radar line separately so "资金流向防御" never
        # gets lost among ordinary board bullets.
        def_items = [x for x in blocks["board"] if "资金流向防御" in x]
        other_board = [x for x in blocks["board"] if "资金流向防御" not in x]
        if other_board:
            rows.append(bullet_rows(other_board, "#94a3b8"))
        for x in def_items:
            worse = any(k in x for k in ("防御预警", "强美元"))
            fg, bg, bar = (("#991b1b", "#fef2f2", "#dc2626") if worse
                           else ("#92400e", "#fffbeb", "#d97706"))
            rows.append(
                f'<div style="margin:5px 15px;padding:9px 12px;background:{bg};border-radius:8px;border-left:4px solid {bar}">'
                f'<div style="font-size:13px;line-height:1.65;font-weight:600;color:{fg}">'
                f'{_rich(x)}</div></div>'
            )
    if blocks["trends"]:
        rows.append(block_head("今日推演", ACCENT))
        tr = "".join(
            f'<div style="margin:3px 15px;padding:6px 10px;background:#eff6ff;border-radius:6px;border-left:3px solid {ACCENT}">'
            f'<div style="font-size:12.5px;line-height:1.65;color:#1e293b">{_rich(x)}</div></div>'
            for x in blocks["trends"]
        )
        rows.append(tr)
    if blocks["actions"]:
        rows.append(block_head("今天操作清单", "#b91c1c"))
        ar = "".join(_action_rows(blocks["actions"]))
        rows.append(ar)
        # Fixed trading-discipline reminder: plans are set before the open, intraday price
        # moves alone cannot change them (user's 8-day / 230-trade review conclusion).
        rows.append(
            '<div style="margin:8px 15px 4px;padding:9px 11px;background:#f8fafc;border:1px dashed #94a3b8;border-radius:8px">'
            '<div style="font-size:11.5px;font-weight:800;color:#475569;margin-bottom:3px">交易纪律</div>'
            '<div style="font-size:12px;line-height:1.65;color:#334155">'
            '只做计划内动作：到触发价/失效价才动手；盘中只有新基本面、收盘确认破位、更优同条件机会、降低组合风险四类可改计划。'
            '买入后至少隔 1 个完整交易日再卖。</div></div>'
        )
    if blocks["global"]:
        rows.append(block_head("全局风险", DOWN))
        rows.append(bullet_rows(blocks["global"], UP))
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" width="100%" '
        'style="border:1px solid #e2e8f0;border-radius:10px;overflow:hidden;margin-bottom:14px;table-layout:fixed;padding-bottom:8px">'
        f'<tr><td style="padding:0">{"".join(rows)}</td></tr></table>'
    )


def _card_open() -> str:
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" width="100%" '
        'style="background:#ffffff;border:1px solid ' + LINE + ';border-radius:12px;margin-bottom:14px;table-layout:fixed">'
        '<tr><td style="padding:18px 20px">'
    )


CARD_CLOSE = "</td></tr></table>"


def _section_head(num: str, title: str, badge: str = "") -> str:
    num_html = ""
    if num:
        num_html = (
            f'<span style="display:inline-block;min-width:20px;height:20px;line-height:20px;text-align:center;border-radius:5px;'
            f'background:#0f172a;color:#fff;font-size:11px;font-weight:700;margin-right:8px;vertical-align:middle">{html.escape(num)}</span>'
        )
    return (
        '<div style="margin:18px 0 8px;padding-bottom:6px;border-bottom:1px solid ' + LINE + '">'
        + num_html +
        f'<span style="font-size:14px;font-weight:700;color:#0f172a;letter-spacing:.02em;vertical-align:middle">{html.escape(title)}</span>'
        + badge +
        '</div>'
    )


def _sub_head(text: str) -> str:
    """Render a ### subheading (e.g. a news category) as a compact tinted strip."""
    return (
        '<div style="margin:12px 0 5px;padding:4px 10px;background:#eff6ff;border-left:3px solid #2563eb;border-radius:4px;'
        f'font-size:12.5px;font-weight:700;color:#1d4ed8">{_inline(text.replace("**", ""))}</div>'
    )


def _is_table_line(line: str) -> bool:
    s = line.strip()
    return s.startswith("|") and s.endswith("|") and s.count("|") >= 2


def _table_cells(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def _is_table_sep(cells: list[str]) -> bool:
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", c.strip()) for c in cells)


def _render_table(rows: list[str]) -> str:
    """Compile a contiguous Markdown pipe table into a clean inline-styled HTML table."""
    parsed = [_table_cells(r) for r in rows]
    parsed = [cells for cells in parsed if cells]
    if not parsed:
        return ""
    sep_idx = next((i for i, cells in enumerate(parsed) if _is_table_sep(cells)), None)
    aligns: list[str] = []
    if sep_idx is not None:
        header = parsed[0] if sep_idx > 0 else []
        body = parsed[sep_idx + 1:]
        for c in parsed[sep_idx]:
            c = c.strip()
            if c.startswith(":") and c.endswith(":"):
                aligns.append("center")
            elif c.endswith(":"):
                aligns.append("right")
            else:
                aligns.append("left")
    else:
        header = parsed[0]
        body = parsed[1:]
    ncols = max([len(header)] + [len(r) for r in body] + [len(aligns)] or [1])
    aligns = (aligns + ["left"] * ncols)[:ncols]

    def cell_html(text: str, col: int, tag: str, row_idx: int) -> str:
        align = aligns[col] if col < len(aligns) else "left"
        if tag == "th":
            return (
                f'<th style="padding:6px 6px;text-align:{align};font-size:11.5px;font-weight:700;color:#475569;'
                f'background:#f8fafc;border-bottom:1px solid #e2e8f0;white-space:nowrap">{_rich(text)}</th>'
            )
        bg = "#ffffff" if row_idx % 2 == 0 else "#fbfcfe"
        weight = "600;" if col == 0 else ""
        return (
            f'<td style="padding:5px 6px;text-align:{align};font-size:12px;line-height:1.5;color:{TEXT};'
            f'font-weight:{weight if col == 0 else "400"};background:{bg};border-bottom:1px solid #f1f5f9;'
            f'word-break:keep-all">{_rich(text)}</td>'
        )

    parts = [
        '<table cellpadding="0" cellspacing="0" width="100%" '
        'style="width:100%;border-collapse:collapse;margin:4px 0 10px;table-layout:auto">'
    ]
    if header:
        hcells = "".join(cell_html(header[c] if c < len(header) else "", c, "th", 0) for c in range(ncols))
        parts.append(f"<tr>{hcells}</tr>")
    for i, row in enumerate(body):
        cells = "".join(cell_html(row[c] if c < len(row) else "", c, "td", i) for c in range(ncols))
        parts.append(f"<tr>{cells}</tr>")
    parts.append("</table>")
    return "".join(parts)


def _render_mixed(lines: list[str]) -> str:
    """Fallback renderer for data sections: tables, __SUB__ headers and numbered rows."""
    out: list[str] = []
    table: list[str] = []
    numbered: list[str] = []

    def flush_table() -> None:
        if table:
            out.append(_render_table(table))
            table.clear()

    def flush_numbered() -> None:
        if numbered:
            out.append(_numbered(numbered))
            numbered.clear()

    for item in lines:
        s = item.strip()
        if not s:
            continue
        if s.startswith("__SUB__"):
            flush_table()
            flush_numbered()
            out.append(_sub_head(s[len("__SUB__"):].strip()))
        elif _is_table_line(s):
            flush_numbered()
            table.append(s)
        else:
            flush_table()
            numbered.append(item)
    flush_table()
    flush_numbered()
    return "".join(out)


def _numbered(items: list[str], accent: str = ACCENT) -> str:
    rows = []
    for i, item in enumerate(items, 1):
        rows.append(
            '<table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="margin:6px 0;table-layout:fixed">'
            f'<tr><td width="26" valign="top" style="width:26px;padding-top:1px">'
            f'<span style="display:inline-block;width:18px;height:18px;line-height:18px;text-align:center;border-radius:999px;'
            f'background:#eff6ff;color:{accent};font-size:11px;font-weight:700">{i}</span></td>'
            f'<td valign="top" style="font-size:13.5px;line-height:1.65;color:{TEXT}">{_rich(item)}</td></tr></table>'
        )
    return "".join(rows)


def _mainline_debate(lines: list[str]) -> str:
    """Render 03 昨日主线 as per-board bull/bear debate cards.

    Input lines come from Brief.parse: each board starts with "__SUB__**板块名**（状态：…）"
    followed by "- 数据：…", "- 多头：…", "- 空头：…", "- 交锋：…", "- 裁决：…".
    Falls back to the single-line card format when the model did not use ### subheads.
    """
    if not any(l.startswith("__SUB__") for l in lines) and not any(l.startswith("__FORECAST__") for l in lines):
        return "".join(_mainline_card(l) for l in lines)

    cards = []
    weak_notes: list[str] = []
    forecast_title: str | None = None
    forecast_lines: list[str] = []
    cur_title: str | None = None
    cur_items: list[str] = []
    in_forecast = False

    def flush() -> None:
        nonlocal cur_title, cur_items
        if cur_title is None:
            return
        head_text = cur_title
        name, meta = _split_card_head(head_text)
        pill = _head_pills(meta) if meta else ""
        head_text = name
        head_html = _inline(head_text.replace("**", "").strip())
        # The copyable stock-screen prompt only belongs to a 决策：加仓 card.
        allow_prompt = "加仓" in meta

        rows = []
        screen_prompt = ""
        for it in cur_items:
            label = ""
            body = it
            mm = re.match(r"^([^：:]{1,6})[：:]\s*(.*)$", it)
            if mm:
                label, body = mm.group(1), mm.group(2)
            # 选股提示词 is rendered as a copy card at the bottom, not a normal row
            if "选股提示词" in label or "选股提示词" in it[:8]:
                screen_prompt = re.sub(r"^选股提示词\s*[:：]?\s*", "", body).strip()
                continue
            joined = f"{label}:{body}"
            if "空头" in label:
                fg, bg, bar = DOWN, "#f0fdf4", DOWN
            elif "多头" in label:
                fg, bg, bar = UP, "#fef2f2", UP
            elif "裁决" in label:
                fg, bg, bar = "#92400e", "#fffbeb", "#d97706"
            elif "技术" in label:
                fg, bg, bar = "#0e7490", "#ecfeff", "#0891b2"
            elif "资金" in label:
                fg, bg, bar = "#6d28d9", "#f5f3ff", "#7c3aed"
            elif "链条" in label:
                if "海外" in body:
                    fg, bg, bar = "#b45309", "#fef3c7", "#f59e0b"
                else:
                    fg, bg, bar = "#047857", "#d1fae5", "#059669"
            elif "风险" in label:
                fg, bg, bar = "#b91c1c", "#fef2f2", "#dc2626"
            elif "个股" in label or "标的" in label:
                fg, bg, bar = "#b45309", "#fffbeb", "#f59e0b"
            else:
                fg, bg, bar = "#334155", "#f8fafc", "#cbd5e1"
            act = ""
            if "裁决" in label:
                if re.search(r"减仓", body):
                    act = '<span style="display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:800;color:#047857;background:#d1fae5;margin-right:4px">已持有者·减仓</span>'
                elif re.search(r"加仓", body):
                    act = '<span style="display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:800;color:#b91c1c;background:#fee2e2;margin-right:4px">已持有者·加仓</span>'
            body_html = act + _rich(body)
            rows.append(
                f'<div style="margin:5px 0;padding:7px 10px;background:{bg};border-radius:6px;border-left:3px solid {bar}">'
                f'<div style="font-size:13px;line-height:1.65;color:{TEXT}"><strong style="color:{fg}">{html.escape(label)}</strong>'
                + (f'　{body_html}' if body_html else "")
                + '</div></div>'
            )
        card_body = "".join(rows) + (_prompt_card(screen_prompt, head_text.replace("**", "").strip()) if allow_prompt else "")
        cards.append(
            '<div style="margin:10px 0;padding:10px 12px;border:1px solid #e2e8f0;border-radius:10px;background:#ffffff">'
            f'<div style="font-size:14px;font-weight:700;color:#0f172a;margin-bottom:6px">{head_html} {pill}</div>'
            + card_body + '</div>'
        )
        cur_title = None
        cur_items = []

    for line in lines:
        if line.startswith("__FORECAST__"):
            flush()
            in_forecast = True
            forecast_title = line[len("__FORECAST__"):].strip()
            continue
        if in_forecast:
            forecast_lines.append(line)
            continue
        if line.startswith("__SUB__"):
            flush()
            cur_title = line[len("__SUB__"):].strip()
        elif re.match(r"^(?:弱侧|弱侧对照|对照)[：:]", line):
            weak_notes.append(re.sub(r"^(?:弱侧对照|弱侧|对照)[：:]\s*", "", line))
        elif cur_title is not None:
            cur_items.append(line)
    flush()
    if forecast_lines:
        rows = []
        for it in forecast_lines:
            body_html = _bold_boards(_dir_span(_inline(it)))
            rows.append(
                f'<div style="margin:5px 0;padding:7px 10px;background:#eff6ff;border-radius:6px;border-left:3px solid {ACCENT}">'
                f'<div style="font-size:13px;line-height:1.65;color:{TEXT}">{body_html}</div></div>'
            )
        title = re.sub(r"[（(][^）)]*[）)]\s*$", "", (forecast_title or "今日推演").replace("**", "")).strip()
        cards.append(
            '<div style="margin:12px 0 4px;padding:8px 12px;border:1px solid #bfdbfe;border-radius:10px;background:#f8fbff">'
            f'<div style="font-size:13.5px;font-weight:700;color:#1d4ed8;margin-bottom:4px">{html.escape(title)}</div>'
            + "".join(rows) + '</div>'
        )
    for note in weak_notes:
        cards.append(
            f'<div style="margin:6px 0;padding:7px 11px;background:#f8fafc;border-radius:6px;border-left:3px solid #cbd5e1">'
            f'<div style="font-size:12.5px;line-height:1.65;color:#64748b"><strong style="color:#94a3b8">弱侧对照</strong>　'
            f'{_bold_boards(_dir_span(_inline(note)))}</div></div>'
        )
    return "".join(cards)


def _lowbuy_cards(lines: list[str]) -> str:
    """Render 08 低吸布局 as per-board setup cards (逻辑 / 位置 / 触发 / 失效 / 空间)."""
    if not any(l.startswith("__SUB__") for l in lines):
        return _bullets(lines, color="#7c3aed")
    cards = []
    cur_title: str | None = None
    cur_items: list[str] = []
    lead: list[str] = []

    def flush() -> None:
        nonlocal cur_title, cur_items
        if cur_title is None:
            return
        if "推演" in cur_title:
            # Forecast sub-block inside 03 右侧: render as bullet cards, not a board pillar.
            rows = []
            for it in cur_items:
                body_html = _bold_boards(_dir_span(_inline(it)))
                rows.append(
                    f'<div style="margin:5px 0;padding:7px 10px;background:#eff6ff;border-radius:6px;border-left:3px solid {ACCENT}">'
                    f'<div style="font-size:13px;line-height:1.65;color:{TEXT}">{body_html}</div></div>'
                )
            title = re.sub(r"[（(][^）)]*[）)]\s*$", "", cur_title.replace("**", "")).strip()
            cards.append(
                '<div style="margin:12px 0 4px;padding:8px 12px;border:1px solid #bfdbfe;border-radius:10px;background:#f8fbff">'
                f'<div style="font-size:13.5px;font-weight:700;color:#1d4ed8;margin-bottom:4px">{html.escape(title)}</div>'
                + "".join(rows) + '</div>'
            )
            cur_title = None
            cur_items = []
            return
        head_text = cur_title
        name, meta = _split_card_head(head_text)
        pill = _head_pills(meta) if meta else ""
        head_text = name
        head_html = _inline(head_text.replace("**", "").strip())
        allow_prompt = "加仓" in meta
        rows = []
        screen_prompt = ""
        tail_notes: list[str] = []
        # Render 持仓应对 first so a holder sees the sell/hold action before the thesis.
        ordered = sorted(cur_items, key=lambda x: 0 if re.match(r"^(?:持仓应对|已持有|应对)[：:]", x) else 1)
        for it in ordered:
            label, body = "", it
            mm = re.match(r"^([^：:]{1,6})[：:]\s*(.*)$", it)
            if mm:
                label, body = mm.group(1), mm.group(2)
            # 淘汰说明 / 已持有上述… / 未纳入 等尾部段落不属于本卡，单独放到卡片后
            if not mm and re.match(r"^(?:淘汰|不纳入|剔除|未纳入|已持有上述|备注|说明)", it):
                tail_notes.append(it)
                continue
            if mm and any(k in label for k in ("淘汰", "不纳入", "剔除", "未纳入", "备注", "说明")):
                tail_notes.append(body)
                continue
            if "选股提示词" in label or "选股提示词" in it[:8]:
                screen_prompt = re.sub(r"^选股提示词\s*[:：]?\s*", "", body).strip()
                continue
            if "触发" in label:
                fg, bg, bar = "#1d4ed8", "#eff6ff", "#2563eb"
            elif "失效" in label:
                fg, bg, bar = "#b91c1c", "#fef2f2", "#dc2626"
            elif "链条" in label:
                if "海外" in body:
                    fg, bg, bar = "#b45309", "#fef3c7", "#f59e0b"
                else:
                    fg, bg, bar = "#047857", "#d1fae5", "#059669"
            elif "持仓" in label or "已持有" in label or "应对" in label:
                fg, bg, bar = "#b91c1c", "#fff7ed", "#f97316"
            elif "新闻" in label:
                fg, bg, bar = "#1e3a8a", "#eff6ff", "#3b82f6"
            elif "情景" in label:
                fg, bg, bar = "#6d28d9", "#f5f3ff", "#7c3aed"
            elif "胜率" in label:
                fg, bg, bar = "#9a3412", "#fff7ed", "#ea580c"
            elif "逻辑" in label:
                fg, bg, bar = "#6d28d9", "#f5f3ff", "#7c3aed"
            elif "位置" in label:
                fg, bg, bar = "#0e7490", "#ecfeff", "#0891b2"
            elif "标的" in label or "个股" in label:
                fg, bg, bar = "#b45309", "#fffbeb", "#f59e0b"
            else:
                fg, bg, bar = "#334155", "#f8fafc", "#cbd5e1"
            # 持仓应对 must stand out: give it a clear action prefix so holders see sell/hold.
            # Explicit sell verbs win; a trailing "止损看X" on a hold line must not flip it to reduce.
            act = ""
            if "持仓" in label or "已持有" in label or "应对" in label:
                if re.search(r"减仓|降仓|清仓|卖出|止损离场|止损出局", body):
                    act = '<span style="display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:800;color:#b91c1c;background:#fee2e2;margin-right:4px">动作·减仓/止损</span>'
                elif re.search(r"继续持有|持有不动|继续拿|不动", body):
                    act = '<span style="display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:800;color:#1d4ed8;background:#dbeafe;margin-right:4px">动作·持有</span>'
                elif re.search(r"加仓|低吸|买入|试探", body):
                    act = '<span style="display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:800;color:#b91c1c;background:#fee2e2;margin-right:4px">动作·加仓/低吸</span>'
                elif re.search(r"止损", body):
                    act = '<span style="display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:800;color:#b91c1c;background:#fee2e2;margin-right:4px">动作·盯止损</span>'
            body_html = act + _rich(body)
            rows.append(
                f'<div style="margin:5px 0;padding:7px 10px;background:{bg};border-radius:6px;border-left:3px solid {bar}">'
                f'<div style="font-size:13px;line-height:1.65;color:{TEXT}"><strong style="color:{fg}">{html.escape(label)}</strong>'
                + (f'　{body_html}' if body_html else "") + '</div></div>'
            )
        card_body = "".join(rows) + (_prompt_card(screen_prompt, head_text.replace("**", "").strip()) if allow_prompt else "")
        cards.append(
            '<div style="margin:10px 0;padding:10px 12px;border:1px solid #e2e8f0;border-radius:10px;background:#ffffff">'
            f'<div style="font-size:14px;font-weight:700;color:#0f172a;margin-bottom:6px">{head_html} {pill}</div>'
            + card_body + '</div>'
        )
        for note in tail_notes:
            cards.append(
                '<div style="margin:6px 0;padding:8px 11px;background:#f5f3ff;border-radius:8px;border-left:3px solid #a78bfa">'
                f'<div style="font-size:12.5px;line-height:1.65;color:#4c1d95">{_rich(note)}</div></div>'
            )
        cur_title = None
        cur_items = []

    for line in lines:
        if line.startswith("__SUB__"):
            flush()
            cur_title = line[len("__SUB__"):].strip()
        elif cur_title is not None:
            cur_items.append(line)
        else:
            lead.append(line)
    flush()
    prefix = _bullets(lead, color="#7c3aed") if lead else ""
    return prefix + "".join(cards)


def _split_inline_items(content: str) -> list[str]:
    """Break one model paragraph into per-board lines when the model ignored the "one per line" rule.

    Splits on '；' / ';' outside parentheses when each chunk looks like a board item
    (starts with a short label followed by ：/（ or is at least 6 chars). Keeps short
    details such as "ETF(0.78)已跌破20日线0.807" attached to their board.
    """
    text = (content or "").strip()
    if not text:
        return []
    # If the text is already short or has no semicolons, keep as one row.
    if "；" not in text and ";" not in text:
        return [text]
    # Split on full-width/half-width semicolons, but not inside brackets.
    parts: list[str] = []
    buf = ""
    depth = 0
    for ch in text:
        if ch in "（(":
            depth += 1
        elif ch in "）)":
            depth = max(0, depth - 1)
        if ch in "；;" and depth == 0:
            if buf.strip():
                parts.append(buf.strip())
            buf = ""
        else:
            buf += ch
    if buf.strip():
        parts.append(buf.strip())
    parts = [p for p in parts if p]
    return parts if len(parts) >= 2 else [text]


def _portfolio_holdings(lines: list[str]) -> str:
    """Render the continuous model-follow portfolio section (07).

    Groups by **bold** subheaders into compact cards; keeps the legacy renderer as
    fallback when the ledger format is not detected.
    """
    clean = [l for l in lines if l.strip()]
    if not clean:
        return ""
    heads = ("组合总览", "持仓延续", "今日调仓", "今日无需操作", "继续持有", "失效与风险", "理想持仓表")
    grouped: dict[str, list[str]] = {}
    order: list[str] = []
    cur = ""
    for raw in clean:
        txt = raw.strip()
        txt = re.sub(r"^[-*]\s*", "", txt)
        m = re.match(r"^\*\*(.+?)\*\*\s*[:：]?\s*(.*)$", txt)
        if m and any(k in m.group(1) for k in heads):
            cur = next(k for k in heads if k in m.group(1))
            if cur not in grouped:
                grouped[cur] = []
                order.append(cur)
            rest = m.group(2).strip()
            if rest:
                grouped[cur].append(rest)
            continue
        if cur:
            grouped[cur].append(txt)
    if not order:
        return _ideal_holdings(lines)
    colors = {
        "组合总览": ("#0f766e", "#ecfdf5", "#0d9488"),
        "持仓延续": ("#1d4ed8", "#eff6ff", "#2563eb"),
        "今日调仓": ("#b91c1c", "#fef2f2", "#dc2626"),
        "今日无需操作": ("#475569", "#f8fafc", "#94a3b8"),
        "继续持有": ("#475569", "#f8fafc", "#94a3b8"),
        "失效与风险": ("#92400e", "#fffbeb", "#d97706"),
        "理想持仓表": ("#334155", "#f8fafc", "#64748b"),
    }
    out = []
    for head in order:
        items = grouped.get(head) or []
        if not items:
            continue
        fg, bg, bar = colors.get(head, ("#334155", "#f8fafc", "#64748b"))
        label = head
        if head == "今日调仓" and any("今天不需要操作" in x for x in items):
            label = "今日调仓（今天不需要操作）"
        rows = "".join(
            '<div style="margin:4px 0;padding:6px 10px;background:#ffffff;border-radius:6px;'
            'border-left:3px solid ' + bar + '">'
            f'<div style="font-size:13px;line-height:1.65;color:{TEXT}">'
            f'{_rich(x)}</div></div>'
            for x in items
        )
        out.append(
            f'<div style="margin:10px 0;padding:10px 12px;border:1px solid #e2e8f0;border-radius:10px;background:{bg}">'
            f'<div style="font-size:13.5px;font-weight:700;color:{fg};margin-bottom:4px">{html.escape(label)}</div>'
            f'{rows}</div>'
        )
    return "".join(out)


def _ideal_holdings(lines: list[str]) -> str:
    """Render 07 理想持仓: 总仓位 / 进攻仓 / 防守仓 / 失效清单 / 理想持仓表.

    Tolerant of models that omit the **bold** label or stuff several boards on one
    line: bare labels (总仓位：...) are recognised too, and long 失效清单 paragraphs
    are split into one row per board.
    """
    if not lines:
        return ""
    clean = [l for l in lines if l.strip()]
    if not clean:
        return ""
    groups: dict[str, list[tuple[str, str]]] = {"total": [], "attack": [], "defend": [], "inval": [], "table": []}
    lead: list[str] = []
    cur: str | None = None

    def classify(head: str) -> str | None:
        # 总述 / 仓位基调 is the lead paragraph, not a group; handle it before classify.
        if any(k in head for k in ("总述", "基调")):
            return None
        if any(k in head for k in ("总仓位", "仓位上限")):
            return "total"
        if "进攻仓" in head:
            return "attack"
        if "防守仓" in head:
            return "defend"
        if "失效" in head:
            return "inval"
        if "理想持仓表" in head or "持仓表" in head:
            return "table"
        return None

    for l in clean:
        txt = l.strip()
        m = re.match(r"^\*\*(.+?)\*\*\s*[:：]?\s*(.*)$", txt)
        if m:
            head, rest = m.group(1).strip(), m.group(2).strip()
            # "**总述**：..." / "**仓位基调**：..." is the lead, not a group
            if any(k in head for k in ("总述", "基调")):
                lead.append(rest.replace("**", "").strip() or txt.replace("**", "").strip())
                continue
        else:
            # Bare label: "总仓位：..." / "进攻仓（右侧）：..." / "失效清单：..." / "理想持仓表（文字行）："
            m2 = re.match(r"^([^：:\n]{2,16})\s*[:：]\s*(.*)$", txt)
            if m2 and any(k in m2.group(1) for k in ("总述", "基调")):
                lead.append((m2.group(1) + "：" + m2.group(2)).replace("**", "").strip())
                continue
            if m2 and "持仓表" in m2.group(1):
                # "理想持仓表（文字行）：" — the label itself is the table header
                head, rest = m2.group(1).strip(), ""
            elif m2 and classify(m2.group(1)):
                head, rest = m2.group(1).strip(), m2.group(2).strip()
            else:
                head, rest = "", txt
        key = classify(head)
        if key:
            cur = key
            content = rest.replace("**", "").strip()
            if not content:
                continue
        elif cur is None:
            # Text before the first recognised label is the lead 总述
            lead.append(txt.replace("**", "").strip())
            continue
        else:
            content = txt.replace("**", "").strip()
        if not content:
            continue
        if cur == "inval":
            for part in _split_inline_items(content):
                groups[cur].append(("", part))
        elif cur == "table":
            # each row: strip leading bullet / label colon form
            content = re.sub(r"^[-*]\s*", "", content)
            groups[cur].append(("", content))
        else:
            groups[cur].append((head, content))

    palette = {
        "total": ("#0f766e", "#ecfdf5", "#0d9488", "总仓位"),
        "attack": ("#b91c1c", "#fef2f2", "#dc2626", "进攻仓（右侧）"),
        "defend": ("#1d4ed8", "#eff6ff", "#2563eb", "防守仓 / 现金"),
        "inval": ("#92400e", "#fffbeb", "#d97706", "失效清单（已触发就减仓）"),
        "table": ("#334155", "#f8fafc", "#64748b", "理想持仓表"),
    }
    blocks = []
    if lead:
        blocks.append(
            '<div style="margin:6px 0 8px;padding:10px 12px;background:#ecfdf5;border-left:4px solid #0d9488;border-radius:6px">'
            f'<div style="font-size:12px;font-weight:700;color:#0f766e;margin-bottom:2px">仓位基调</div>'
            f'<div style="font-size:13.5px;line-height:1.65;color:#115e59">{_rich(" ".join(lead))}</div></div>'
        )
    for key in ("total", "attack", "defend", "inval", "table"):
        items = groups.get(key) or []
        if not items:
            continue
        fg, bg, bar, title = palette[key]
        rows = []
        for head, content in items:
            # For 总仓 / 进攻 / 防守, split "核心结论；依据/操作" into a bold headline
            # line + a smaller secondary line so the reader sees the number first.
            secondary = ""
            main_txt = content
            # 三层仓位（核心/波段/现金）单独拆成一行标签，避免和总仓位混成一句。
            layers = ""
            if key == "total":
                lm = re.search(r"(三层仓位\s*[:：].+)$", content)
                if lm:
                    layers = lm.group(1).strip()
                    content = content[:lm.start()].rstrip("；; ")
                    main_txt = content
            if key in ("total", "attack", "defend") and "；" in content:
                first, _, rest = content.partition("；")
                if len(first.strip()) >= 6:
                    main_txt = first.strip()
                    secondary = rest.strip()
            content_html = _rich(main_txt)
            if secondary:
                content_html += (
                    f'<div style="font-size:12px;line-height:1.6;color:#475569;margin-top:2px">'
                    f'{_rich(secondary)}</div>'
                )
            if layers:
                content_html += (
                    '<div style="margin-top:5px;padding:6px 9px;background:#ffffff;border:1px solid #ccfbf1;border-radius:6px">'
                    '<div style="font-size:11px;font-weight:800;color:#0f766e;margin-bottom:2px">三层仓位</div>'
                    f'<div style="font-size:12px;line-height:1.6;color:#115e59">'
                    f'{_rich(layers)}</div></div>'
                )
            # For 失效清单: bold board name prefix + action tag, then the action text.
            # Board names may carry a parenthesised price: "半导体设备ETF（588710，0.78<20日线0.807）：…"
            if key == "inval":
                bm = re.match(r"^([^：:（(]{2,14}(?:[A-Za-z0-9Ⅱ]+)?)\s*(?:[（(]([^）)]*)[）)])?\s*[：:]\s*(.+)$", content)
                if bm:
                    board_name = bm.group(1).strip()
                    paren = bm.group(2).strip() if bm.group(2) else ""
                    rest_txt = bm.group(3).strip()
                    header = f'<strong style="color:#92400e">{html.escape(board_name)}</strong>'
                    if paren:
                        header += f' <span style="font-size:11.5px;color:#64748b">{html.escape(paren)}</span>'
                    content_html = header + '　' + _rich(rest_txt)
                if re.search(r"减仓|减半|减\d+%|减\d成|止损|清仓|卖出|降仓", content):
                    content_html = ('<span style="display:inline-block;padding:1px 8px;border-radius:999px;'
                                    'font-size:11px;font-weight:800;color:#b91c1c;background:#fee2e2;margin-right:4px">'
                                    '必须减仓/止损</span>') + content_html
                elif re.search(r"持有|继续", content):
                    content_html = ('<span style="display:inline-block;padding:1px 8px;border-radius:999px;'
                                    'font-size:11px;font-weight:800;color:#1d4ed8;background:#dbeafe;margin-right:4px">'
                                    '继续持有</span>') + content_html
                elif re.search(r"涨停股不追|不追", content):
                    content_html = ('<span style="display:inline-block;padding:1px 8px;border-radius:999px;'
                                    'font-size:11px;font-weight:800;color:#047857;background:#d1fae5;margin-right:4px">'
                                    '不追</span>') + content_html
            elif key == "table":
                # highlight the position size "X成" and the decision
                mm = re.match(r"^([^：:]{2,10})[：:]\s*(.+)$", content)
                if mm:
                    cat, rest = mm.group(1), mm.group(2)
                    content_html = (f'<span style="display:inline-block;padding:1px 7px;border-radius:4px;'
                                    f'font-size:11px;font-weight:700;color:#334155;background:#e2e8f0;margin-right:5px">{html.escape(cat)}</span>'
                                    + _rich(rest))
                else:
                    content_html = _rich(content)
            rows.append(
                f'<div style="margin:4px 0;padding:6px 10px;background:{bg};border-radius:6px;border-left:3px solid {bar}">'
                f'<div style="font-size:13px;line-height:1.65;color:{TEXT}">{content_html}</div></div>'
            )
        blocks.append(
            '<div style="margin:10px 0;padding:10px 12px;border:1px solid #e2e8f0;border-radius:10px;background:#ffffff">'
            f'<div style="font-size:13.5px;font-weight:700;color:{fg};margin-bottom:4px">{title}</div>'
            + "".join(rows) + '</div>'
        )
    return "".join(blocks)


def _commodity_section(lines: list[str]) -> str:
    """Render 08 大宗与资源: 结论 + 3~5 个品种行 + 对科技主线的抽血/共振."""
    if not lines:
        return ""
    clean = [l for l in lines if l.strip()]
    if not clean:
        return ""
    # Group: a lead sentence, then widget rows (each row = one 品种 line), then notes.
    rows: list[str] = []
    lead: list[str] = []
    for l in clean:
        txt = l.strip()
        if re.match(r"^(?:结论|总述)[：:]", txt):
            lead.append(txt)
        else:
            rows.append(txt)
    out = []
    if lead:
        lead_txt = " ".join(re.sub(r"^(?:结论|总述)[：:]\s*", "", x) for x in lead)
        out.append(
            '<div style="margin:6px 0 8px;padding:9px 12px;background:#fffbeb;border-left:4px solid #d97706;border-radius:6px">'
            f'<div style="font-size:12px;font-weight:700;color:#92400e;margin-bottom:2px">大宗在交易什么</div>'
            f'<div style="font-size:13px;line-height:1.65;color:#78350f">{_rich(lead_txt)}</div></div>'
        )
    for r in rows:
        txt = r.replace("**", "")
        head, body = "", txt
        m = re.match(r"^([^：:]{2,20})[：:]\s*(.+)$", txt)
        if m:
            head, body = m.group(1).strip(), m.group(2).strip()
        body_html = _rich(body)
        # "能不能跟" verdict chips: 能跟/可观察/等回踩/不追/脉冲/不参与
        chip = ""
        if re.search(r"不追|不参与|脉冲|只是避险|不能跟|别追", body):
            chip = '<span style="display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:800;color:#047857;background:#d1fae5;margin-right:4px">不追/不参与</span>'
        elif re.search(r"等回踩|回踩|观察|轻仓|试", body):
            chip = '<span style="display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:800;color:#92400e;background:#fef3c7;margin-right:4px">等回踩/观察</span>'
        elif re.search(r"能跟|可跟|趋势|做多|加仓|低吸", body):
            chip = '<span style="display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:800;color:#b91c1c;background:#fee2e2;margin-right:4px">可跟/等触发</span>'
        head_html = f'<strong style="color:#92400e">{_inline(head)}</strong>　' if head else ""
        rows_html = (
            f'<div style="margin:4px 0;padding:7px 10px;background:#fffbf2;border-radius:6px;border-left:3px solid #f59e0b">'
            f'<div style="font-size:13px;line-height:1.65;color:{TEXT}">{head_html}{chip}{body_html}</div></div>'
        )
        out.append(rows_html)
    return "".join(out)


def _mainline_card(item: str) -> str:
    """A board card: name + state pill + metrics + persistence + invalidation (split on ｜ or 。)."""
    item = item.replace("**", "")
    parts = [p.strip() for p in re.split(r"[｜|]", item) if p.strip()]
    if len(parts) >= 2:
        head = parts[0]
        pill = ""
        name, meta = _split_card_head(head)
        if meta:
            pill = _head_pills(meta)
            head = name
        body = "　".join(_bold_boards(_dir_span(_inline(p))) for p in parts[1:])
        return (
            f'<div style="margin:7px 0;padding:9px 11px;background:#f8fafc;border-radius:8px;border-left:3px solid {ACCENT}">'
            f'<div style="font-size:13.5px;line-height:1.65;color:{TEXT}"><strong style="color:#0f172a">{_inline(head)}</strong> '
            f'{pill}<span style="color:#475569">{body}</span></div></div>'
        )
    tone = _tone(item)
    bar = {"up": UP, "down": DOWN, "flat": "#cbd5e1"}[tone]
    return f'<div style="margin:6px 0;padding:8px 11px;background:#f8fafc;border-radius:8px;border-left:3px solid {bar}"><div style="font-size:13.5px;line-height:1.65;color:{TEXT}">{_inline(item)}</div></div>'


def _trend_section(lines: list[str]) -> str:
    """Render 09 趋势主线: lead summary + one row per theme (phase / rating / evidence / confirm / invalidate).

    Each theme row is expected as:
    **方向名**（链条：…）｜阶段：…｜综合评级：强/中/弱｜证据：…｜确认：…｜推翻：…
    """
    if not lines:
        return ""
    clean = [l.strip() for l in lines if l.strip()]
    if not clean:
        return ""
    lead: list[str] = []
    change: list[str] = []
    rows: list[str] = []
    pick: list[str] = []
    for l in clean:
        if re.match(r"^(?:变化|变化：|月度变化|较上期)", l, re.S) or ("变化：" in l[:6]):
            change.append(l)
        elif re.match(r"^(?:本月只做|只做|本月结论|本月主做)", l):
            pick.append(l)
        elif re.match(r"^(?:结论|总结|总述|一句话)", l) or (not l.startswith("-") and "｜" not in l and len(l) < 80 and not l.startswith("**")):
            lead.append(l)
        else:
            rows.append(l)
    out = []
    if lead:
        lead_txt = " ".join(lead)
        out.append(
            '<div style="margin:6px 0 8px;padding:9px 12px;background:#eef2ff;border-left:4px solid #4f46e5;border-radius:6px">'
            f'<div style="font-size:12px;font-weight:700;color:#3730a3;margin-bottom:2px">大方向一句话</div>'
            f'<div style="font-size:13px;line-height:1.65;color:#312e81">{_rich(lead_txt)}</div></div>'
        )
    if change:
        chg_txt = " ".join(x.replace("变化：", "").strip() for x in change)
        out.append(
            '<div style="margin:6px 0 8px;padding:8px 12px;background:#fffbeb;border-left:4px solid #d97706;border-radius:6px">'
            '<div style="font-size:12px;font-weight:700;color:#92400e;margin-bottom:2px">较上期变化</div>'
            f'<div style="font-size:12.5px;line-height:1.6;color:#78350f">{_rich(chg_txt)}</div></div>'
        )
    if pick:
        pick_txt = " ".join(x.replace("本月只做：", "").replace("本月只做", "").strip() for x in pick)
        out.append(
            '<div style="margin:6px 0 8px;padding:8px 12px;background:#fef2f2;border-left:4px solid #dc2626;border-radius:6px">'
            '<div style="font-size:12px;font-weight:700;color:#b91c1c;margin-bottom:2px">本月只做</div>'
            f'<div style="font-size:13px;line-height:1.6;color:#7f1d1d"><strong>{_rich(pick_txt)}</strong></div></div>'
        )
    for r in rows:
        txt = r.lstrip("-* ").strip()
        # split on ｜ into segments
        segs = [s.strip() for s in txt.split("｜") if s.strip()]
        name = segs[0].replace("**", "") if segs else txt
        # Model often writes 链条 inside the name parens: 消费（链条：内需）
        m_chain = re.search(r"[（(]\s*链条\s*[:：]\s*([^）)]+)[）)]", name)
        chain_in_name = m_chain.group(1).strip() if m_chain else ""
        if m_chain:
            name = (name[:m_chain.start()] + name[m_chain.end():]).strip()
        name = re.sub(r"[（(]\s*[）)]", "", name).strip()
        # take rating from segments
        rating = ""
        phase = ""
        chain = ""
        evidence = ""
        confirm = ""
        invalid = ""
        month_txt = ""
        week_txt = ""
        for s in segs[1:]:
            if s.startswith(("月线", "月")):
                month_txt = re.sub(r"^月线?\s*[:：]?\s*", "", s)
            elif s.startswith(("周线", "周")):
                week_txt = re.sub(r"^周线?\s*[:：]?\s*", "", s)
            elif "阶段" in s and not month_txt and not week_txt:
                phase = re.sub(r"^阶段\s*[:：]?\s*", "", s)
            elif "链条" in s:
                chain = re.sub(r"^链条\s*[:：]?\s*", "", s)
            elif "评级" in s:
                rating = re.sub(r"^综合评级\s*[:：]?\s*", "", s)
            elif "证据" in s:
                evidence = re.sub(r"^证据\s*[:：]?\s*", "", s)
            elif "确认" in s:
                confirm = re.sub(r"^确认\s*[:：]?\s*", "", s)
            elif "推翻" in s or "失效" in s:
                invalid = re.sub(r"^(?:推翻|失效)\s*[:：]?\s*", "", s)
        if not chain and chain_in_name:
            chain = chain_in_name
        # rating chip
        if "强" in rating:
            chip = '<span style="display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:800;color:#b91c1c;background:#fee2e2;margin-right:4px">评级·强</span>'
            bar = "#dc2626"
        elif "弱" in rating:
            chip = '<span style="display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:800;color:#047857;background:#d1fae5;margin-right:4px">评级·弱</span>'
            bar = "#059669"
        elif "中" in rating:
            chip = '<span style="display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:800;color:#92400e;background:#fef3c7;margin-right:4px">评级·中</span>'
            bar = "#d97706"
        else:
            chip = ""
            bar = "#94a3b8"
        # chain chip
        chain_html = ""
        if chain:
            cf, cb = ("#b45309", "#fef3c7") if "海外" in chain else (("#047857", "#d1fae5") if "国产" in chain else ("#334155", "#e2e8f0"))
            chain_html = f'<span style="display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:700;color:{cf};background:{cb};margin-right:4px">{html.escape(chain)}</span>'
        phase_html = ""
        if phase:
            phase_html = f'<span style="font-size:11.5px;color:#475569;margin-right:6px">阶段：{html.escape(phase)}</span>'
        # 月线 / 周线 chips (multi-timeframe: 月线定方向, 周线定时机)
        if month_txt:
            phase_html += f'<span style="display:inline-block;padding:1px 7px;border-radius:4px;font-size:11px;font-weight:700;color:#3730a3;background:#eef2ff;margin-right:4px">月线 {html.escape(month_txt)}</span>'
        if week_txt:
            phase_html += f'<span style="display:inline-block;padding:1px 7px;border-radius:4px;font-size:11px;font-weight:700;color:#0f766e;background:#ecfdf5;margin-right:4px">周线 {html.escape(week_txt)}</span>'
        ev_html = _rich(evidence) if evidence else ""
        rows_html = ""
        if ev_html:
            rows_html += f'<div style="font-size:12.5px;line-height:1.6;color:{TEXT};margin-top:3px">证据：{ev_html}</div>'
        if confirm:
            rows_html += f'<div style="font-size:11.5px;line-height:1.55;color:#065f46;margin-top:2px">确认：{_rich(confirm)}</div>'
        if invalid:
            rows_html += f'<div style="font-size:11.5px;line-height:1.55;color:#7f1d1d;margin-top:2px">推翻：{_rich(invalid)}</div>'
        out.append(
            f'<div style="margin:6px 0;padding:9px 11px;background:#fafaff;border-radius:8px;border-left:3px solid {bar}">'
            f'<div style="font-size:13.5px;font-weight:700;color:#0f172a;margin-bottom:2px">{_inline(name)} {chip}{chain_html}{phase_html}</div>'
            + rows_html + '</div>'
        )
    return "".join(out)


def _flash_section(lines: list[str]) -> str:
    """Render an intraday hourly flash: groups by **小标题** into compact blocks.

    Expected shape: 一句话 / 盘面变化 / 领先消息 / 是否改计划 / 观察标的 (may be bold headers
    with bullets under them, or plain paragraphs).
    """
    clean = [l.strip() for l in lines if l.strip()]
    if not clean:
        return ""
    blocks: list[tuple[str, list[str]]] = []
    cur_head, cur_items = "", []
    for l in clean:
        m = re.match(r"^\*{0,2}([^*：:]{2,16})\*{0,2}\s*[:：]\s*(.*)$", l)
        if m and not l.startswith("- "):
            if cur_head or cur_items:
                blocks.append((cur_head, cur_items))
            head, rest = m.group(1).strip(), m.group(2).strip()
            cur_head, cur_items = ("", [])
            if rest:
                cur_items.append(rest)
            # use a synthetic header only when the label is a known block name
            if any(k in head for k in ("状态", "这半小时", "一句话", "对照", "计划对照", "量能", "盘面", "领先", "新消息", "国家队", "改计划", "观察", "接下来", "下一观察", "结论", "变化", "组合", "今日动作")):
                cur_head = head
            elif rest:
                cur_items = [head + "：" + rest]
        else:
            cur_items.append(_strip_bullet(l))
    if cur_head or cur_items:
        blocks.append((cur_head, cur_items))

    colors = {"状态": "#7c3aed", "这半小时": "#b91c1c", "一句话": "#dc2626", "对照": "#7c3aed",
              "计划对照": "#7c3aed", "量能": "#0f766e", "盘面": "#0e7490", "领先": "#d97706",
              "新消息": "#d97706", "国家队": "#0d9488", "改计划": "#7c3aed",
              "观察": "#059669", "接下来": "#059669", "下一观察": "#059669",
              "组合": "#0f766e", "今日动作": "#b91c1c"}
    out = []
    for head, items in blocks:
        bar = "#94a3b8"
        for k, c in colors.items():
            if k in head:
                bar = c
                break
        body = "".join(
            f'<div style="margin:3px 0;padding:6px 10px;background:#f8fafc;border-radius:6px">'
            f'<div style="font-size:12.5px;line-height:1.62;color:{TEXT}">{_rich(x)}</div></div>'
            for x in items
        )
        head_html = f'<div style="font-size:12px;font-weight:800;color:{bar};margin:2px 0 3px">{html.escape(head)}</div>' if head else ""
        out.append(f'<div style="margin:6px 0;padding:7px 11px;border-left:3px solid {bar}">{head_html}{body}</div>')
    return "".join(out)


def _weekly_section(lines: list[str]) -> str:
    """Render 10 周度布局: lead + weekly plan cards (本周动作 / 布局方式 / 止损 / 观察点) + 不碰清单.

    Expected row: **方向名**｜周线：…｜本周动作：布局/等回踩/不碰｜布局方式：…｜止损：…｜观察点：…
    """
    if not lines:
        return ""
    clean = [l.strip() for l in lines if l.strip()]
    if not clean:
        return ""
    lead: list[str] = []
    rows: list[str] = []
    for l in clean:
        # Lead sentence: starts with 结论/总结/总述/一句话/本周/开头 and has no ｜ field,
        # or is a plain sentence without any ｜ (no card fields at all).
        if ("｜" not in l and re.match(r"^(?:结论|总结|总述|一句话|本周|开头|导语)", l)) or \
                ("｜" not in l and not l.lstrip("-* ").startswith("**") and len(l) < 90 and
                 not re.match(r"^[^-*]", l)):
            lead.append(l)
        else:
            rows.append(l)
    out = []
    if lead:
        out.append(
            '<div style="margin:6px 0 8px;padding:9px 12px;background:#ecfdf5;border-left:4px solid #0d9488;border-radius:6px">'
            f'<div style="font-size:12px;font-weight:700;color:#0f766e;margin-bottom:2px">本周一句话</div>'
            f'<div style="font-size:13px;line-height:1.65;color:#115e59">{_rich(" ".join(lead))}</div></div>'
        )
    for r in rows:
        txt = r.lstrip("-* ").strip()
        segs = [s.strip() for s in txt.split("｜") if s.strip()]
        name = segs[0].replace("**", "") if segs else txt
        week = action = how = stop = watch = ""
        for s in segs[1:]:
            if s.startswith("周线"):
                week = re.sub(r"^周线\s*[:：]?\s*", "", s)
            elif "本周动作" in s or s.startswith("动作"):
                action = re.sub(r"^(?:本周)?动作\s*[:：]?\s*", "", s)
            elif "布局方式" in s or s.startswith("方式"):
                how = re.sub(r"^(?:布局)?方式\s*[:：]?\s*", "", s)
            elif "止损" in s:
                stop = re.sub(r"^止损\s*[:：]?\s*", "", s)
            elif "观察" in s:
                watch = re.sub(r"^观察点?\s*[:：]?\s*", "", s)
        if "不碰" in action or "不碰" in txt or "回避" in action:
            chip = '<span style="display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:800;color:#047857;background:#d1fae5;margin-right:4px">本周·不碰</span>'
            bar = "#059669"
        elif "等回踩" in action or "观察" in action:
            chip = '<span style="display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:800;color:#92400e;background:#fef3c7;margin-right:4px">本周·等回踩</span>'
            bar = "#d97706"
        elif "布局" in action:
            chip = '<span style="display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:800;color:#b91c1c;background:#fee2e2;margin-right:4px">本周·布局</span>'
            bar = "#dc2626"
        else:
            chip = ""
            bar = "#94a3b8"
        week_html = f'<span style="display:inline-block;padding:1px 7px;border-radius:4px;font-size:11px;font-weight:700;color:#0f766e;background:#ecfdf5;margin-right:4px">周线 {html.escape(week)}</span>' if week else ""
        rows_html = ""
        if how:
            rows_html += f'<div style="font-size:12.5px;line-height:1.6;color:{TEXT};margin-top:3px">布局方式：{_rich(how)}</div>'
        if stop:
            rows_html += f'<div style="font-size:11.5px;line-height:1.55;color:#7f1d1d;margin-top:2px">止损：{_rich(stop)}</div>'
        if watch:
            rows_html += f'<div style="font-size:11.5px;line-height:1.55;color:#475569;margin-top:2px">观察点：{_rich(watch)}</div>'
        out.append(
            f'<div style="margin:6px 0;padding:9px 11px;background:#f0fdfa;border-radius:8px;border-left:3px solid {bar}">'
            f'<div style="font-size:13.5px;font-weight:700;color:#0f172a;margin-bottom:2px">{_inline(name)} {chip}{week_html}</div>'
            + rows_html + '</div>'
        )
    return "".join(out)


def _prompt_card(prompt: str, board: str) -> str:
    """Copyable stock-screening prompt card shown under a 决策：加仓 board.

    Email clients strip <script>, so copying is done with a tiny inline onclick on a
    hidden textarea (works in QQ Mail web/app when scripts are allowed) plus the text
    itself displayed in a <pre> that can be selected manually when JS is blocked.
    """
    text = (prompt or "").strip()
    if not text:
        return ""
    esc = html.escape(text)
    esc_attr = html.escape(text, quote=True)
    return (
        '<div style="margin:8px 0 2px;padding:10px 12px;border:1px dashed #b91c1c;border-radius:8px;background:#fff7f7">'
        '<div style="font-size:11.5px;font-weight:800;color:#b91c1c;letter-spacing:.04em;margin-bottom:4px">'
        f'选股提示词 · {html.escape(board)}（可直接复制到任意 AI）'
        '<button type="button" onclick="var t=this.parentNode.parentNode.querySelector(\'.cp-prompt\');'
        'if(t){t.select();try{document.execCommand(\'copy\')}catch(e){};var b=this;b.textContent=\'已复制\';'
        'setTimeout(function(){b.textContent=\'复制\'},1200)}" '
        'style="margin-left:6px;padding:2px 9px;border:1px solid #b91c1c;border-radius:999px;background:#fff;'
        'color:#b91c1c;font-size:11px;font-weight:700;cursor:pointer">复制</button>'
        '</div>'
        f'<pre class="cp-prompt" style="margin:0;white-space:pre-wrap;word-break:break-all;font-size:12px;'
        f'line-height:1.6;color:#334155;font-family:inherit;background:#fff;border-radius:6px;padding:7px 9px">{esc}</pre>'
        '</div>'
    )


def _strip_bullet(line: str) -> str:
    """Remove a single leading markdown bullet marker without eating ** bold markers."""
    s = line.lstrip()
    if s.startswith(("- ", "* ", "+ ")):
        return s[2:].strip()
    if s.startswith("-"):
        return s[1:].lstrip()
    return s.strip()


def _label_from_content(text: str) -> str:
    """Infer the 06 隔夜外盘 category when the model forgot to prefix a label."""
    rules = [
        (r"美债|10Y|2Y|利差|国债", "美债"),
        (r"原油|布油|WTI|布伦特", "原油"),
        (r"黄金|白银|COMEX金|COMEX铜|铜价|铜\d", "黄金/铜"),
        (r"人民币|离岸|美元|A50|恒指期货|恒生", "美元/A50/恒指"),
        (r"纳指|标普|道指|费半|费城半导体|美股|英伟达|苹果|微软|谷歌|Meta|亚马逊|特斯拉|博通|美光|台积电|AMD|甲骨文|Palantir", "美股/费半"),
        (r"KOSPI|日经|台湾加权|亚太", "亚太"),
    ]
    for pat, label in rules:
        if re.search(pat, text):
            return label
    return "外盘"


def _data_rows(items: list[str]) -> str:
    rows = []
    for item in items:
        label = ""
        body = item
        m = re.match(r"^\*\*(.+?)\*\*\s*[:：]?\s*(.*)$", item) or re.match(r"^([^：:]{2,14})[：:]\s*(.*)$", item)
        if m:
            label, body = m.group(1), m.group(2)
        if not label:
            label = _label_from_content(body)
        body = re.sub(r"^\*{0,2}(?:美债|原油|黄金/铜|美元/A50/恒指|美股/费半|亚太)\*{0,2}\s*[:：]\s*", "", body).strip()
        rows.append(
            '<div style="margin:4px 0;padding:7px 10px;background:#f8fafc;border-radius:6px;border-left:3px solid #0f766e">'
            f'<div style="font-size:12px;font-weight:700;color:#0f766e;margin-bottom:2px">{html.escape(label)}</div>'
            f'<div style="font-size:12.5px;line-height:1.65;color:{TEXT}">{_rich(body)}</div>'
            '</div>'
        )
    return "".join(rows)


def _bullets(items: list[str], color: str | None = None) -> str:
    rows = []
    for item in items:
        tone = _tone(item)
        bar = color or {"up": UP, "down": DOWN, "flat": "#cbd5e1"}[tone]
        bold = ""
        body = item
        m = re.match(r"^\*\*(.+?)\*\*\s*[:：]?\s*(.*)$", item)
        if m:
            bold, body = m.group(1), m.group(2)
        head = f'<strong style="color:#0f172a">{html.escape(bold)}</strong>：' if bold else ""
        content_html = _rich(body)
        rows.append(
            f'<div style="margin:6px 0;padding:8px 11px;background:#f8fafc;border-radius:8px;border-left:3px solid {bar}">'
            f'<div style="font-size:13.5px;line-height:1.65;color:{TEXT}">{head}{content_html}</div></div>'
        )
    return "".join(rows)


def _policy_rows(items: list[str]) -> str:
    """Policy items with a clear two-level hierarchy:
    a tinted header strip (conclusion, bold) and a lighter body block (evidence, small grey).
    """
    cleaned = [it for it in items if it and not it.startswith("近期无")]
    blocks: list[tuple[str, str]] = []
    for item in cleaned:
        if item.startswith("依据") or item.startswith("证据"):
            if blocks:
                blocks[-1] = (blocks[-1][0], (blocks[-1][1] + " " + item).strip())
            else:
                blocks.append(("", item))
            continue
        chunks = [c.strip() for c in re.split(r"[｜|]", item, maxsplit=1) if c.strip()]
        headline = chunks[0]
        evidence = chunks[1] if len(chunks) > 1 else ""
        blocks.append((headline, evidence))

    rows = []
    for headline, evidence in blocks:
        if "｜" in headline:
            parts = re.split(r"｜", headline, maxsplit=1)
            if len(parts) == 2 and not evidence:
                headline, evidence = parts[0], parts[1]
        head_text = headline.replace("**", "").strip()
        ev_text = evidence.replace("**", "").strip()
        # Drop a leading "依据：" because the body block already prints a 依据 label.
        ev_text = re.sub(r"^(?:依据|证据)\s*[:：]?\s*", "", ev_text)
        # Tone of the headline strip: 利好=red, 利空=green, otherwise amber (policy).
        if "·利好·" in head_text:
            hfg, hbg, hbd = UP, "#fef2f2", "#fecaca"
        elif "·利空·" in head_text:
            hfg, hbg, hbd = DOWN, "#ecfdf5", "#a7f3d0"
        elif "利好" in head_text and "利空" not in head_text:
            hfg, hbg, hbd = UP, "#fef2f2", "#fecaca"
        elif "利空" in head_text and "利好" not in head_text:
            hfg, hbg, hbd = DOWN, "#ecfdf5", "#a7f3d0"
        else:
            hfg, hbg, hbd = "#92400e", "#fffbeb", "#fde68a"
        head_html = _inline(head_text)
        head_html = re.sub(r"<strong[^>]*>(.*?)</strong>", r"\1", head_html)
        ev_html = _bold_boards(_dir_span(_inline(ev_text))) if ev_text else ""
        body_html = (
            f'<div style="background:#ffffff;padding:8px 11px;font-size:12px;line-height:1.65;color:#64748b">'
            f'<span style="font-weight:700;color:#94a3b8">依据</span>　{ev_html}</div>'
        ) if ev_html else ""
        rows.append(
            f'<div style="margin:8px 0;border:1px solid {hbd};border-radius:8px;overflow:hidden">'
            f'<div style="background:{hbg};padding:8px 11px;font-size:13.5px;line-height:1.6;font-weight:700;color:{hfg}">{head_html}</div>'
            f'{body_html}</div>'
        )
    return "".join(rows)


def _national_foreign_rows(team_rows: list[str], foreign_rows: list[str]) -> str:
    """Small cards for the national-team proxy and foreign-bank views."""
    out = []
    if team_rows:
        out.append(
            '<div style="font-size:11px;font-weight:700;color:#0f766e;letter-spacing:.06em;margin:10px 0 4px">'
            '国家队每日代理（量比+份额+指数资金+融资，非持仓披露）</div>'
        )
        out.append(
            "".join(
                '<div style="margin:4px 0;padding:8px 11px;background:#f0fdfa;border-radius:6px;border-left:3px solid #0d9488">'
                f'<div style="font-size:12.5px;line-height:1.65;color:{TEXT}">'
                f'{_rich(x)}</div></div>'
                for x in team_rows
            )
        )
    if foreign_rows:
        out.append(
            '<div style="font-size:11px;font-weight:700;color:#92400e;letter-spacing:.06em;margin:10px 0 4px">'
            '外资机构观点（高盛/大摩/瑞银等，机构看法非事实）</div>'
        )
        out.append(
            "".join(
                '<div style="margin:4px 0;padding:8px 11px;background:#fffbeb;border-radius:6px;border-left:3px solid #f59e0b">'
                f'<div style="font-size:12.5px;line-height:1.65;color:{TEXT}">'
                f'{_rich(x)}</div></div>'
                for x in foreign_rows
            )
        )
    return "".join(out)


def _yesterday_and_global(lines: list[str]) -> str:
    """02 昨日A股与外盘: A-share summary + team proxy + foreign views + external rows."""
    a_rows: list[str] = []
    ext_rows: list[str] = []
    team_rows: list[str] = []
    foreign_rows: list[str] = []
    a_labels = ("大盘", "资金", "杠杆与ETF", "杠杆", "ETF", "昨日A股", "盘面")
    for item in lines:
        if not item:
            continue
        plain = item.replace("**", "").strip()
        if plain.startswith(("国家队代理", "国家队")):
            team_rows.append(item)
        elif plain.startswith(("外资观点", "外资机构")):
            foreign_rows.append(item)
        elif any(plain.startswith(lbl) for lbl in a_labels):
            a_rows.append(item)
        else:
            ext_rows.append(item)
    out = []
    if a_rows:
        out.append(
            '<div style="font-size:11px;font-weight:700;color:#0f766e;letter-spacing:.06em;margin:2px 0 4px">昨日A股（大盘 · 资金 · 杠杆/ETF）</div>'
        )
        out.append(_bullets(a_rows, color="#0f766e"))
    out.append(_national_foreign_rows(team_rows, foreign_rows))
    if ext_rows:
        out.append(
            '<div style="font-size:11px;font-weight:700;color:#0f766e;letter-spacing:.06em;margin:12px 0 4px">隔夜外盘（含美股头部股链条）</div>'
        )
        out.append(_data_rows(ext_rows))
    return "".join(out)


def _event_row_style(label: str, body: str) -> tuple[str, str, str]:
    blob = f"{label}{body}"
    if any(k in blob for k in ("反向", "风险", "利空", "承压")):
        return "#047857", "#ecfdf5", "#059669"
    if any(k in blob for k in ("正向", "受益", "利好", "机会")):
        return "#b91c1c", "#fef2f2", "#dc2626"
    if any(k in blob for k in ("胜负", "验证", "辩证")):
        return "#1d4ed8", "#eff6ff", "#2563eb"
    if any(k in blob for k in ("催化", "政策窗口", "内核")):
        return "#92400e", "#fffbeb", "#d97706"
    return "#334155", "#f8fafc", "#64748b"


def _event_outlook(lines: list[str]) -> str:
    """Render 04 as dialectical opportunity cards instead of flat gray bullets."""
    if not lines:
        return ""
    if not any(l.startswith("__SUB__") for l in lines):
        rows = []
        for item in lines:
            text = _strip_bullet(item)
            if not text:
                continue
            fg, bg, bar = _event_row_style("", text)
            rows.append(
                f'<div style="margin:6px 0;padding:8px 11px;background:{bg};border-radius:8px;border-left:3px solid {bar}">'
                f'<div style="font-size:13.5px;line-height:1.65;color:{TEXT}">{_rich(text)}</div></div>'
            )
        return "".join(rows)

    cards: list[str] = []
    lead: list[str] = []
    cur_title: str | None = None
    cur_items: list[str] = []

    def flush() -> None:
        nonlocal cur_title, cur_items
        if cur_title is None:
            return
        name, meta = _split_card_head(cur_title)
        pill = _head_pills(meta) if meta else ""
        head_html = _inline(name.replace("**", "").strip())
        rows = []
        for it in cur_items:
            label, body = "", it
            mm = re.match(r"^([^：:]{1,8})[：:]\s*(.*)$", it)
            if mm:
                label, body = mm.group(1), mm.group(2)
            fg, bg, bar = _event_row_style(label, body)
            label_html = (
                f'<strong style="color:{fg}">{html.escape(label)}</strong>　' if label else ""
            )
            rows.append(
                f'<div style="margin:5px 0;padding:7px 10px;background:{bg};border-radius:6px;border-left:3px solid {bar}">'
                f'<div style="font-size:13px;line-height:1.65;color:{TEXT}">{label_html}{_rich(body)}</div></div>'
            )
        cards.append(
            '<div style="margin:10px 0;padding:10px 12px;border:1px solid #e2e8f0;border-radius:10px;background:#ffffff">'
            f'<div style="font-size:14px;font-weight:700;color:#0f172a;margin-bottom:6px">{head_html} {pill}</div>'
            + "".join(rows) + "</div>"
        )
        cur_title = None
        cur_items = []

    for line in lines:
        if line.startswith("__SUB__"):
            flush()
            cur_title = line[len("__SUB__"):].strip()
        elif cur_title is not None:
            cur_items.append(_strip_bullet(line) if not line.startswith("__") else line)
        else:
            lead.append(line)
    flush()
    prefix = _event_outlook(lead) if lead else ""
    return prefix + "".join(cards)


def _numbered_with_policy(items: list[str]) -> str:
    """03 重要大事（含政策）: numbered events + inline policy cards (no standalone heading)."""
    events: list[str] = []
    policy: list[str] = []
    for it in items:
        s = it.strip()
        if not s:
            continue
        plain = s.replace("**", "").strip()
        if plain.startswith("【"):
            policy.append(s)
        else:
            events.append(s)
    out = _numbered(events) if events else ""
    if policy:
        out += (
            '<div style="font-size:11.5px;color:#64748b;margin:10px 0 4px">政策：结论（彩色条）在上，依据（白底小字）在下</div>'
        )
        out += _policy_rows(policy)
    return out


def _vol_color(delta) -> str:
    try:
        v = float(delta)
    except (TypeError, ValueError):
        return TEXT
    if v > 0:
        return UP
    if v < 0:
        return DOWN
    return TEXT


def _volume_card(vt: dict | None) -> str:
    """Deterministic volume tracker card; independent of the LLM prose."""
    vt = vt or {}
    if not vt.get("ok"):
        return ""
    def fmt(v, suffix=""):
        return "—" if v is None else f"{v}{suffix}"
    delta = vt.get("delta_yi")
    rows = [
        ("实际量能", f"{fmt(vt.get('actual_yi'))}亿", TEXT),
        ("昨日同期", f"{fmt(vt.get('prev_same_time_yi'))}亿", TEXT),
        ("较昨日同期", f"{'+' if (delta or 0) > 0 else ''}{fmt(delta)}亿（{fmt(vt.get('delta_pct'), '%')}）", _vol_color(delta)),
        ("区间节奏", f"{vt.get('accel_label') or '—'}（{fmt(vt.get('accel_pp'))}pct）", _vol_color(vt.get("accel_pp"))),
        ("状态", str(vt.get("label") or "—"), TEXT),
    ]
    if vt.get("mode") != "closed":
        rows.append(("预估全天", f"{fmt(vt.get('projected_full_yi'))}亿，较昨日全天 {fmt(vt.get('full_delta_yi'))}亿（{fmt(vt.get('full_delta_pct'), '%')}）",
                     _vol_color(vt.get("full_delta_yi"))))
    else:
        rows.append(("昨日全天", f"{fmt(vt.get('prev_full_yi'))}亿", TEXT))
    cells = []
    for k, v, c in rows:
        cells.append(
            '<tr>'
            f'<td style="padding:5px 8px;border-bottom:1px solid #e2e8f0;font-size:12px;color:#64748b;width:26%">{html.escape(k)}</td>'
            f'<td style="padding:5px 8px;border-bottom:1px solid #e2e8f0;font-size:12.5px;font-weight:700;color:{c}">{html.escape(str(v))}</td>'
            '</tr>'
        )
    iv_rows = []
    for iv in vt.get("intervals") or []:
        dp = iv.get("delta_pct")
        iv_rows.append(
            "<tr>"
            f'<td style="padding:4px 6px;border-bottom:1px solid #f1f5f9;font-size:11.5px">{html.escape(str(iv.get("start")))}-{html.escape(str(iv.get("end")))}</td>'
            f'<td style="padding:4px 6px;border-bottom:1px solid #f1f5f9;font-size:11.5px;text-align:right">{fmt(iv.get("amount_yi"))}</td>'
            f'<td style="padding:4px 6px;border-bottom:1px solid #f1f5f9;font-size:11.5px;text-align:right">{fmt(iv.get("prev_yi"))}</td>'
            f'<td style="padding:4px 6px;border-bottom:1px solid #f1f5f9;font-size:11.5px;text-align:right;color:{_vol_color(dp)};font-weight:700">{("—" if dp is None else f"{dp:+.1f}%")}</td>'
            "</tr>"
        )
    table = ""
    if iv_rows:
        table = (
            '<div style="font-size:11px;font-weight:700;color:#0f766e;margin:10px 0 4px">15分钟区间量能（亿）</div>'
            '<table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="border-collapse:collapse">'
            '<tr>'
            '<th style="text-align:left;font-size:11px;color:#64748b;padding:4px 6px">区间</th>'
            '<th style="text-align:right;font-size:11px;color:#64748b;padding:4px 6px">今日</th>'
            '<th style="text-align:right;font-size:11px;color:#64748b;padding:4px 6px">昨日</th>'
            '<th style="text-align:right;font-size:11px;color:#64748b;padding:4px 6px">同比</th>'
            "</tr>"
            + "".join(iv_rows) +
            "</table>"
        )
    note = html.escape(str(vt.get("note") or ""))
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" width="100%" '
        'style="background:#ffffff;border:1px solid #e2e8f0;border-radius:12px;margin-bottom:14px;table-layout:fixed">'
        '<tr><td style="padding:14px 16px">'
        f'<div style="font-size:13px;font-weight:800;color:#0f172a;margin-bottom:6px">量能追踪 · 截至 {html.escape(str(vt.get("as_of") or ""))}</div>'
        '<table role="presentation" cellpadding="0" cellspacing="0" width="100%">'
        + "".join(cells) +
        "</table>"
        + table +
        (f'<div style="font-size:11px;color:#94a3b8;margin-top:6px">{note}</div>' if note else "")
        + "</td></tr></table>"
    )


def build_html(markdown: str, date: str = "", board_date: str = "", session_cn: str = "盘前",
               volume_tracker: dict | None = None) -> str:
    b = Brief.parse(markdown, date=date, board_date=board_date, session_cn=session_cn)
    plain_chars = len(re.sub(r"\s", "", markdown))
    reading_min = max(1, round(plain_chars / 450))
    parts: list[str] = [_hero(b, reading_min)]
    card = _volume_card(volume_tracker)
    if card:
        parts.append(card)

    # Numbered sections stay 01..09. Drop helper blocks that used to pile up above 01
    # (政策窗口 / 量能追踪 / 低吸队列). Volume already has a dedicated card under the hero.
    skip_unnumbered = (
        "量能追踪", "政策窗口", "低吸后续队列", "低吸机会卡", "技术面",
        "消息面", "资金流向信号", "主线个股候选", "低吸观察个股",
    )
    numbered: list[tuple[int, int, str, list[str]]] = []
    tail_unnumbered: list[tuple[str, list[str]]] = []
    for idx, (name, lines) in enumerate(b.sections):
        m = re.match(r"\s*(\d{1,2})(?!\d)", name)
        if m:
            numbered.append((int(m.group(1)), idx, name, lines))
            continue
        title = name.strip()
        if any(title.startswith(k) or k in title[:12] for k in skip_unnumbered):
            continue
        tail_unnumbered.append((name, lines))
    ordered = [(n, l) for _, _, n, l in sorted(numbered, key=lambda x: (x[0], x[1]))]
    sections: list[tuple[str, list[str]]] = []
    if ordered:
        sections.append(ordered[0])
        sections.extend(tail_unnumbered)
        sections.extend(ordered[1:])
    else:
        sections.extend(tail_unnumbered)

    def render_section(name: str, lines: list[str]) -> str:
        m_num = re.match(r"\s*(\d{1,2})(?!\d)\s*(.*)$", name)
        if m_num and m_num.group(2).strip():
            num, title = m_num.group(1), m_num.group(2).strip()
        else:
            num, title = "", name.strip()
        badge = ""
        if "右侧" in title:
            badge = ('<span style="display:inline-block;margin-left:6px;padding:1px 8px;border-radius:999px;'
                     'background:#fef2f2;color:#b91c1c;font-size:11px;font-weight:700;vertical-align:middle">右侧·顺势</span>')
        elif "左侧" in title:
            badge = ('<span style="display:inline-block;margin-left:6px;padding:1px 8px;border-radius:999px;'
                     'background:#f5f3ff;color:#6d28d9;font-size:11px;font-weight:700;vertical-align:middle">左侧·低吸</span>')
        elif "理想持仓" in title or "理想仓位" in title:
            badge = ('<span style="display:inline-block;margin-left:6px;padding:1px 8px;border-radius:999px;'
                     'background:#ecfdf5;color:#047857;font-size:11px;font-weight:700;vertical-align:middle">仓位·纪律</span>')
        elif "大宗" in title:
            badge = ('<span style="display:inline-block;margin-left:6px;padding:1px 8px;border-radius:999px;'
                     'background:#fffbeb;color:#b45309;font-size:11px;font-weight:700;vertical-align:middle">资源·轮动</span>')
        elif "趋势" in title:
            badge = ('<span style="display:inline-block;margin-left:6px;padding:1px 8px;border-radius:999px;'
                     'background:#eef2ff;color:#4338ca;font-size:11px;font-weight:700;vertical-align:middle">长期·趋势</span>')
        elif "周度" in title:
            badge = ('<span style="display:inline-block;margin-left:6px;padding:1px 8px;border-radius:999px;'
                     'background:#ecfdf5;color:#0f766e;font-size:11px;font-weight:700;vertical-align:middle">周·布局</span>')
        elif "事件前瞻" in title:
            badge = ('<span style="display:inline-block;margin-left:6px;padding:1px 8px;border-radius:999px;'
                     'background:#fff7ed;color:#c2410c;font-size:11px;font-weight:700;vertical-align:middle">前瞻·辩证</span>')
        title = re.sub(r"\s*[（(][^）)]*[）)]\s*$", "", title).strip()
        out = _section_head(num, title, badge=badge)
        clean = [_strip_bullet(l) for l in lines]
        if title in ("今日推演", "今日定调", "今日复盘"):
            return out + _callout_section(clean)
        if title in ("昨日A股与外盘", "昨日A股与外盘（含隔夜外盘）"):
            return out + _yesterday_and_global(clean)
        if title in ("三件大事", "重要大事", "重要大事（含政策）", "重要大事(含政策)"):
            return out + _numbered_with_policy(clean)
        # NOTE: 趋势主线/周度布局 must be matched BEFORE the generic "主线" check below,
        # otherwise "09 趋势主线" is captured by `if "主线" in title` and rendered as 05.
        if "趋势主线" in title or title in ("趋势", "大方向"):
            legend = ('<div style="font-size:11.5px;color:#64748b;margin:-2px 0 8px">'
                      '7 大方向的长周期趋势：月线定方向（主）+ 周线定时机 + 20日资金/政策催化；与每日短线区分，避免追涨杀跌。</div>')
            raw_lines = [_strip_bullet(l) if not (l.startswith("__SUB__") or l.startswith("__FORECAST__")) else l for l in lines]
            return out + legend + _trend_section(raw_lines)
        if "周度布局" in title or title in ("周度", "周线布局"):
            legend = ('<div style="font-size:11.5px;color:#64748b;margin:-2px 0 8px">'
                      '按周操作的计划：本周布局哪条、等哪条、不碰哪些；一周做一次，周中不因一天涨跌改方向。</div>')
            raw_lines = [_strip_bullet(l) if not (l.startswith("__SUB__") or l.startswith("__FORECAST__")) else l for l in lines]
            return out + legend + _weekly_section(raw_lines)
        if "主线" in title:
            raw_lines = [_strip_bullet(l) if not (l.startswith("__SUB__") or l.startswith("__FORECAST__")) else l for l in lines]
            return out + _mainline_debate(raw_lines)
        if title == "低吸布局":
            # Split out any board that was (wrongly) given 决策：减仓 before rendering:
            # a reduce verdict is not a low-buy setup; show it in the red 失效提醒
            # block so the section never contradicts itself.
            reduce_heads: list[str] = []
            kept: list[str] = []
            cur_sub: str | None = None
            cur_items: list[str] = []
            for l in lines:
                if l.startswith("__SUB__"):
                    if cur_sub is not None and re.search(r"决策\s*[:：]\s*减仓", cur_sub):
                        reduce_heads.append(cur_sub[len("__SUB__"):].strip())
                        cur_sub, cur_items = None, []
                    elif cur_sub is not None:
                        kept.append(cur_sub)
                        kept.extend(cur_items)
                    cur_sub, cur_items = l, []
                elif l.startswith("__FORECAST__"):
                    kept.append(l)
                elif cur_sub is not None:
                    cur_items.append(l)
                else:
                    kept.append(l)
            if cur_sub is not None:
                if re.search(r"决策\s*[:：]\s*减仓", cur_sub):
                    reduce_heads.append(cur_sub[len("__SUB__"):].strip())
                else:
                    kept.append(cur_sub)
                    kept.extend(cur_items)
            legend = ('<div style="font-size:11.5px;color:#64748b;margin:-2px 0 8px">'
                      '只放还能买、等回踩或等确认的方向。已大涨的写后续回踩，不写买卖点位。</div>')
            warn = ('<div style="margin:6px 0 8px;padding:8px 11px;border-left:3px solid #dc2626;background:#fef2f2;border-radius:6px">'
                    '<div style="font-size:12px;font-weight:700;color:#b91c1c;margin-bottom:3px">已触发失效：以下方向已不是低吸</div>'
                    + "".join(f'<div style="font-size:12.5px;color:#7f1d1d;line-height:1.6">• {_inline(h.replace("**", "").strip())}</div>'
                              for h in reduce_heads)
                    + '</div>') if reduce_heads else ''
            raw_lines = [_strip_bullet(l) if not (l.startswith("__SUB__") or l.startswith("__FORECAST__")) else l for l in kept]
            return out + legend + warn + _lowbuy_cards(raw_lines)
        if title in ("理想持仓", "理想仓位", "理想持仓（模型跟单组合，连续账本）"):
            return ""
        if "大宗" in title or title in ("资源与大宗", "大宗资源"):
            legend = ('<div style="font-size:11.5px;color:#64748b;margin:-2px 0 8px">'
                      '石油/黄金/锂电资源等大宗与资源：只看位置与资金，不与科技主线抢位置；每行末尾给"能不能跟"。</div>')
            raw_lines = [_strip_bullet(l) if not (l.startswith("__SUB__") or l.startswith("__FORECAST__")) else l for l in lines]
            return out + legend + _commodity_section(raw_lines)
        if title.startswith("数据质量"):
            return out + _bullets(clean, color="#d97706")
        if title == "隔夜外盘":
            return out + _data_rows(clean)
        if title == "政策与消息面":
            legend = ('<div style="font-size:11.5px;color:#64748b;margin:-2px 0 8px">'
                      '每条：彩色标题条是结论，下方白底小字是依据。</div>')
            return out + legend + _policy_rows(clean)
        if title == "事件前瞻" or title.startswith("事件前瞻"):
            legend = ('<div style="font-size:11.5px;color:#64748b;margin:-2px 0 8px">'
                      '短窗日历 + 1~4周中长线机会。红=正向受益，绿=反向风险，蓝=辩证胜负手，琥珀=催化内核。</div>')
            raw_lines = [_strip_bullet(l) if not (l.startswith("__SUB__") or l.startswith("__FORECAST__")) else l for l in lines]
            return out + legend + _event_outlook(raw_lines)
        if title in ("资金与情绪",):
            return out + _bullets(clean)
        if title == "今日推演":
            legend = ('<div style="font-size:11.5px;color:#64748b;margin:-2px 0 8px">'
                      '三种情景：基准=最可能的走法，乐观=转强的条件，悲观=转弱的条件；括号内是主观概率，合计 100%。</div>')
            return out + legend + _bullets(clean, color=ACCENT)
        if title == "右侧风险":
            return out + _bullets(clean, color=UP)
        if title == "风险与证伪":
            return out + _bullets(clean, color=UP)
        if title in ("本期结论",):
            return out + _callout(" ".join(clean).replace("**", ""), label="本期结论", color="#0f766e")
        if name == "盘中快报" or title == "盘中快报":
            return out + _flash_section(clean)
        return out + _render_mixed(clean)

    # Render in a single card for compactness, except conclusion sections.
    parts.append(_card_open())
    for name, lines in sections:
        parts.append(render_section(name, lines))
    parts.append(CARD_CLOSE)
    parts.append(
        '<div style="font-size:11.5px;color:#94a3b8;line-height:1.7;text-align:center;padding:4px 0 12px">'
        "数据：腾讯板块 · 东财涨跌停/指数 · 新浪 7x24 · 华尔街见闻 · 财联社 · 中国政府网 · akshare（美债/费半）<br>"
        "自动生成，仅供研究，不构成买卖建议 · 如需退订请直接回复本邮件"
        "</div>"
    )
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="color-scheme" content="light">'
        '<style>@media only screen and (max-width:520px){.wrap{padding:0 2px!important}}</style></head>'
        '<body style="margin:0;padding:14px 8px;background:' + BG + '">'
        '<table role="presentation" class="wrap" cellpadding="0" cellspacing="0" align="center" '
        'style="max-width:660px;width:100%;margin:0 auto;table-layout:fixed">'
        f'<tr><td style="padding:0">{"".join(parts)}</td></tr></table></body></html>'
    )


_SCRIPT_STYLE_RE = re.compile(r"<(script|style).*?</\1>", re.S)
_BLOCK_END_RE = re.compile(r"</(?:p|div|li|tr|h[1-6])>")
_BR_RE = re.compile(r"<br\s*/?>")
_ANY_TAG_RE = re.compile(r"<[^>]+>")
_MULTI_NL_RE = re.compile(r"\n{3,}")


def plain_text_from_html(doc: str) -> str:
    text = _SCRIPT_STYLE_RE.sub("", doc)
    text = _BLOCK_END_RE.sub("\n", text)
    text = _BR_RE.sub("\n", text)
    text = _ANY_TAG_RE.sub("", text)
    text = html.unescape(text)
    return _MULTI_NL_RE.sub("\n\n", text).strip()


def subject_for(markdown: str, date: str, board_date: str = "", session_cn: str = "盘前") -> str:
    """Subject line from the 01 call: '{date} {session}｜{核心判断（短）}'."""
    call = ""
    for raw in markdown.splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if call == "" and ("定调" in s or len(call) == 0):
            pass
    # extract the 01 section text
    m = re.search(r"##\s*01[^\n]*\n+(.+?)(?:\n##|\Z)", markdown, flags=re.S)
    if m:
        txt = re.sub(r"[*#>-]", " ", m.group(1))
        txt = re.sub(r"\s+", " ", txt).strip()
        call = txt[:30]
    if not call:
        # Intraday flash: take the 一句话 line (or first non-heading line)
        fm = re.search(r"(?m)^\*{0,2}一句话\*{0,2}\s*[:：]?\s*(.+)$", markdown)
        if fm:
            call = re.sub(r"\s+", " ", fm.group(1).replace("**", "")).strip()
    if not call:
        call = "板块结构 + 隔夜外盘 + 今日验证"
    # Subject should carry one concrete phrase, not the whole callout: take the clause after the
    # first "：" when present, cut at the next punctuation, cap at ~26 chars.
    body = call.split("：", 1)[1] if "：" in call else call
    short = re.split(r"[，,。；;]", body, maxsplit=1)[0].strip()
    short = short[:26]
    return f"{date} {session_cn}｜{short}"


def send(cfg: dict, subject: str, markdown: str, date: str = "", board_date: str = "", session_cn: str = "盘前",
         volume_tracker: dict | None = None) -> None:
    sender = (cfg.get("email_sender") or "").strip()
    password = (cfg.get("email_password") or "").strip()
    receivers = [r.strip() for r in (cfg.get("email_receivers") or "").split(",") if r.strip()]
    if not receiver_ok(receivers):
        receivers = [sender] if sender else []
    if not (sender and password and receivers):
        raise RuntimeError("邮件配置不完整：需要 EMAIL_SENDER / EMAIL_PASSWORD / EMAIL_RECEIVERS")

    domain = sender.split("@")[-1].lower()
    host, port = SMTP.get(domain, (f"smtp.{domain}", 465))
    html_body = build_html(markdown, date=date, board_date=board_date, session_cn=session_cn,
                           volume_tracker=volume_tracker)
    text_body = plain_text_from_html(html_body)

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr(("A股盘前简报", sender))
    msg["To"] = ", ".join(receivers)
    msg.set_content(text_body, subtype="plain", charset="utf-8")
    msg.add_alternative(html_body, subtype="html", charset="utf-8")

    ctx = ssl.create_default_context()
    try:
        _deliver(host, port, sender, password, receivers, msg, ctx)
    except ssl.SSLCertVerificationError:
        fallback = ssl.create_default_context()
        fallback.check_hostname = False
        fallback.verify_mode = ssl.CERT_NONE
        _deliver(host, port, sender, password, receivers, msg, fallback)


def _deliver(host: str, port: int, sender: str, password: str,
             receivers: list[str], msg: EmailMessage, ctx: ssl.SSLContext) -> None:
    payload = msg.as_string()  # serialize once (small win, also avoids resend re-encoding)
    if port == 587:
        with smtplib.SMTP(host, port, timeout=30) as server:
            server.starttls(context=ctx)
            server.login(sender, password)
            server.sendmail(sender, receivers, payload)
    else:
        with smtplib.SMTP_SSL(host, port, timeout=30, context=ctx) as server:
            server.login(sender, password)
            server.sendmail(sender, receivers, payload)


def receiver_ok(receivers: list[str]) -> bool:
    return bool(receivers) and all("@" in r and "." in r.split("@")[-1] for r in receivers)


def build_alert(title: str, lines: list[str]) -> str:
    """Plain HTML alert card used when the normal brief fails or falls back to the template."""
    rows = "".join(
        '<div style="font-size:13.5px;line-height:1.8;color:#334155">' + html.escape(str(x)) + "</div>"
        for x in lines
    )
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"></head>'
        '<body style="margin:0;padding:16px;background:#f5f6f8">'
        '<table role="presentation" cellpadding="0" cellspacing="0" align="center" '
        'style="max-width:600px;width:100%;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;'
        'border-radius:10px;padding:18px">'
        '<tr><td>'
        '<div style="font-size:16px;font-weight:700;color:#b91c1c;margin-bottom:8px">'
        + html.escape(title) + "</div>" + rows +
        '<div style="font-size:12px;color:#94a3b8;margin-top:12px">自动监控 · 若持续异常请查看 GitHub Actions 日志</div>'
        "</td></tr></table></body></html>"
    )


def send_raw(cfg: dict, subject: str, html_body: str) -> None:
    """Send a plain one-off HTML alert without touching the normal report pipeline."""
    sender = (cfg.get("email_sender") or "").strip()
    password = (cfg.get("email_password") or "").strip()
    receivers = [r.strip() for r in (cfg.get("email_receivers") or "").split(",") if r.strip()]
    if not receiver_ok(receivers):
        receivers = [sender] if sender else []
    if not (sender and password and receivers):
        raise RuntimeError("邮件配置不完整：需要 EMAIL_SENDER / EMAIL_PASSWORD / EMAIL_RECEIVERS")
    domain = sender.split("@")[-1].lower()
    host, port = SMTP.get(domain, (f"smtp.{domain}", 465))
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr(("A股盘前简报", sender))
    msg["To"] = ", ".join(receivers)
    msg.set_content(plain_text_from_html(html_body), subtype="plain", charset="utf-8")
    msg.add_alternative(html_body, subtype="html", charset="utf-8")
    ctx = ssl.create_default_context()
    try:
        _deliver(host, port, sender, password, receivers, msg, ctx)
    except ssl.SSLCertVerificationError:
        fallback = ssl.create_default_context()
        fallback.check_hostname = False
        fallback.verify_mode = ssl.CERT_NONE
        _deliver(host, port, sender, password, receivers, msg, fallback)
