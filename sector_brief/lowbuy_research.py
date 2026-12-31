"""Attach related news, scenario notes and historical win rates to low-buy names.

Win rates come only from this system's own retro log. Small samples stay labeled
as insufficient; they are not rewritten as expected-value claims.
"""
from __future__ import annotations

import json
from pathlib import Path

MIN_SAMPLE = 5
NEWS_LIMIT = 4
STOCK_LIMIT = 2

BOARD_ALIASES = {
    "软件开发": ("软件开发", "软件"),
    "IT服务": ("IT服务",),
    "网络安全": ("网络安全", "信息安全", "网安"),
    "信创": ("信创", "国产软件"),
    "国产软件": ("国产软件", "信创"),
    "华为算力": ("华为算力", "昇腾", "华为"),
    "工业金属": ("铜", "有色", "工业金属"),
    "旅游及景区": ("旅游", "景区"),
    "酒店餐饮": ("酒店", "餐饮"),
    "白酒Ⅱ": ("白酒",),
    "白酒概念": ("白酒",),
    "互联网电商": ("电商",),
    "非白酒": ("啤酒",),
    "黑色家电": ("家电", "电视"),
    "白色家电": ("家电", "白电"),
    "人形机器人": ("人形机器人", "具身智能"),
    "减速器": ("减速器", "丝杠"),
    "汽车零部件": ("汽车零部件", "汽零", "特斯拉"),
    "机器人执行器概念": ("执行器", "伺服"),
    "服装家纺": ("服装", "家纺"),
    "纺织制造": ("纺织",),
}

BULL_KEYS = ("中标", "订单", "回购", "增持", "补贴", "纳入", "获批", "签约", "涨价", "政策")
BEAR_KEYS = ("减持", "立案", "处罚", "亏损", "下调", "问询", "诉讼", "违约", "出口管制", "制裁")
RUMOR_KEYS = ("传闻", "或将", "据悉", "市场消息")
DEEP_KEYS = ("点评", "研报", "公告", "指南", "白宫", "工信部", "证监会", "每经", "深度")


def _text(item: dict) -> str:
    return str(item.get("text") or "")


def _needles(board: str, stock: dict | None = None) -> list[str]:
    out = [board]
    out.extend(BOARD_ALIASES.get(board) or ())
    if stock:
        name = str(stock.get("name") or "").strip()
        code = str(stock.get("code") or "").strip()
        if name and len(name) >= 2:
            out.append(name)
        if code:
            out.append(code)
    seen, uniq = set(), []
    for x in out:
        if x and x not in seen:
            seen.add(x)
            uniq.append(x)
    return uniq


def match_news(news: list[dict], needles: list[str], limit: int = NEWS_LIMIT) -> list[dict]:
    hits = []
    for item in news or []:
        text = _text(item)
        if not text or not any(n in text for n in needles):
            continue
        hits.append({
            "time": item.get("time") or "",
            "source": item.get("source") or "",
            "text": text[:180],
            "url": item.get("url") or "",
        })
        if len(hits) >= limit:
            break
    return hits


def _tone(text: str) -> str:
    if any(k in text for k in RUMOR_KEYS):
        return "传闻"
    if any(k in text for k in BEAR_KEYS):
        return "利空"
    if any(k in text for k in BULL_KEYS):
        return "利好"
    return "中性"


def summarize_news(hits: list[dict]) -> str:
    if not hits:
        return "近窗新闻里没有直接点到该方向或该股的条目。"
    tones = [_tone(h["text"]) for h in hits]
    bull = tones.count("利好")
    bear = tones.count("利空")
    rumor = tones.count("传闻")
    head = hits[0]["text"][:48]
    return f"抓到 {len(hits)} 条相关新闻，利好 {bull} / 利空 {bear} / 传闻 {rumor}。最近一条：{head}"


def scenarios(board: str, hits: list[dict], pct: float | None) -> list[str]:
    tone_set = {_tone(h["text"]) for h in hits}
    moved = pct is not None and pct >= 3
    base = f"{board}：新闻没有新的订单或资金确认前，先观察，不把标题当成买点。"
    good = f"{board}：利好要等主力回流、上涨家数跟上，才讨论回踩后的低吸；已经大涨就只等回踩。"
    bad = f"{board}：若出现减持、处罚、出口管制，或消息已经被价格抢跑，这条低吸逻辑作废。"
    if "利空" in tone_set:
        base = f"{board}：当前新闻偏利空，基准是继续消化，不抢反弹。"
    elif "传闻" in tone_set:
        base = f"{board}：当前以传闻为主，等证实，不按传闻开仓。"
    elif "利好" in tone_set and not moved:
        good = f"{board}：利好还没被价格充分反映，乐观情景是资金确认后的回踩窗口。"
    elif moved:
        good = f"{board}：价格已经动了，乐观情景只剩回踩后还能不能站住，不追高。"
    return [base, good, bad]


def _agg(vals: list[float]) -> dict:
    if not vals:
        return {"n": 0, "win_rate": None, "avg_pct": None, "enough": False}
    wins = sum(1 for x in vals if x > 0)
    return {
        "n": len(vals),
        "win_rate": round(wins / len(vals) * 100, 1),
        "avg_pct": round(sum(vals) / len(vals), 2),
        "enough": len(vals) >= MIN_SAMPLE,
    }


def board_win_rates(retro_log: list[dict], board: str) -> dict:
    vals_1d, vals_5d = [], []
    for rec in retro_log or []:
        for lb in rec.get("lowbuy") or []:
            if str(lb.get("board") or "") != board:
                continue
            p1 = lb.get("etf_pct") if lb.get("etf_pct") is not None else lb.get("board_pct")
            p5 = lb.get("etf_pct_5d") if lb.get("etf_pct_5d") is not None else lb.get("board_pct_5d")
            if p1 is not None:
                vals_1d.append(float(p1))
            if p5 is not None:
                vals_5d.append(float(p5))
    return {"next_day": _agg(vals_1d), "d5": _agg(vals_5d)}


def win_rate_text(stats: dict, board_stats: dict | None = None) -> str:
    overall = (stats or {}).get("lowbuy_5d") or (stats or {}).get("lowbuy_next_day") or {}
    parts = []
    if overall.get("n"):
        wr = overall.get("win_rate")
        parts.append(f"系统低吸样本 {overall.get('n')} 次，胜率 {wr}% ，均值 {overall.get('avg_pct')}%")
    else:
        parts.append("系统低吸历史样本不足")
    b5 = ((board_stats or {}).get("d5") or {})
    if b5.get("n"):
        tag = "" if b5.get("enough") else "，样本不足只作参考"
        parts.append(f"该方向近窗 {b5.get('n')} 次，5日胜率 {b5.get('win_rate')}%{tag}")
    else:
        parts.append("该方向样本不足，不写胜率结论")
    parts.append("这是本系统复盘统计，不是正期望承诺")
    return "；".join(parts)


def pick_deep_reads(news: list[dict], limit: int = 3) -> list[dict]:
    scored = []
    for item in news or []:
        text = _text(item)
        url = str(item.get("url") or "").strip()
        if not text:
            continue
        score = 0
        if url:
            score += 2
        if any(k in text for k in DEEP_KEYS):
            score += 3
        if item.get("important"):
            score += 1
        if score <= 0:
            continue
        scored.append((score, {
            "title": text[:72],
            "source": item.get("source") or "",
            "time": item.get("time") or "",
            "url": url,
        }))
    scored.sort(key=lambda x: x[0], reverse=True)
    out, seen = [], set()
    for _, row in scored:
        key = row["url"] or row["title"]
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
        if len(out) >= limit:
            break
    return out


def load_retro_log(data_dir: Path | str | None) -> list[dict]:
    if not data_dir:
        return []
    path = Path(data_dir) / "retro_log.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:  # noqa: BLE001
        return []


def build_lowbuy_research(ctx: dict, data_dir: Path | str | None = None) -> dict:
    news = ctx.get("news") or []
    stocks_map: dict[str, list[dict]] = {}
    for src in (ctx.get("lowbuy_stocks") or {}, ctx.get("consumer_stocks") or {}):
        for board, rows in src.items():
            stocks_map.setdefault(board, [])
            seen = {str(x.get("code")) for x in stocks_map[board]}
            for row in rows or []:
                code = str(row.get("code") or "")
                if code and code not in seen:
                    stocks_map[board].append(row)
                    seen.add(code)
    board_pct = {}
    for row in (ctx.get("industries") or []) + (ctx.get("focus_concepts") or []) + (ctx.get("consumer_boards") or []):
        if row.get("name"):
            board_pct[row["name"]] = row.get("pct")
    retro_log = load_retro_log(data_dir)
    stats = ((ctx.get("retro") or {}).get("stats") or {})
    cards = []
    wanted = []
    for item in ctx.get("lowbuy_queue") or []:
        name = str(item.get("board") or "")
        if name and name not in wanted:
            wanted.append(name)
    for item in ctx.get("lowbuy_candidates") or []:
        name = str(item.get("name") or "")
        if name and name not in wanted:
            wanted.append(name)
    for name in stocks_map:
        if name not in wanted:
            wanted.append(name)
    for board in wanted[:8]:
        rows = stocks_map.get(board) or []
        board_hits = match_news(news, _needles(board))
        bstats = board_win_rates(retro_log, board)
        stock_cards = []
        for stock in rows[:STOCK_LIMIT]:
            hits = match_news(news, _needles(board, stock))
            stock_cards.append({
                "code": stock.get("code"),
                "name": stock.get("name"),
                "close": stock.get("close") or stock.get("price"),
                "ma20": stock.get("ma20"),
                "news": hits,
                "news_summary": summarize_news(hits),
                "scenarios": scenarios(str(stock.get("name") or board), hits, stock.get("pct")),
            })
        cards.append({
            "board": board,
            "pct": board_pct.get(board),
            "news": board_hits,
            "news_summary": summarize_news(board_hits),
            "scenarios": scenarios(board, board_hits, board_pct.get(board)),
            "win_rate": bstats,
            "win_rate_text": win_rate_text(stats, bstats),
            "stocks": stock_cards,
        })
    return {
        "cards": cards,
        "deep_reads": pick_deep_reads(news),
        "overall_win_rate": stats.get("lowbuy_5d") or stats.get("lowbuy_next_day") or {},
    }


def research_markdown(research: dict | None) -> str:
    research = research or {}
    cards = research.get("cards") or []
    lines = ["## 低吸机会卡", ""]
    if not cards:
        lines += ["- 今天没有进入低吸池的方向，不硬凑机会卡。", ""]
    for card in cards:
        lines.append(f"### {card.get('board')}")
        lines.append(f"- 新闻：{card.get('news_summary')}")
        for hit in card.get("news") or []:
            link = f" {hit['url']}" if hit.get("url") else ""
            lines.append(f"- 新闻摘录：[{hit.get('source')}] {hit.get('text')}{link}")
        for sc in card.get("scenarios") or []:
            lines.append(f"- 情景：{sc}")
        lines.append(f"- 胜率：{card.get('win_rate_text')}")
        for st in card.get("stocks") or []:
            lines.append(
                f"- 个股：{st.get('code')} {st.get('name')}｜{st.get('news_summary')}"
            )
        lines.append("")
    reads = research.get("deep_reads") or []
    if reads:
        lines.append("## 深度阅读")
        for row in reads:
            link = row.get("url") or "无链接"
            lines.append(f"- [{row.get('source')}] {row.get('title')}｜{link}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
