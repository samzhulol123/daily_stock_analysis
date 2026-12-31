"""Build one sector brief: fetch data, diff with history, optionally ask the LLM, render Markdown."""
from __future__ import annotations

import concurrent.futures
import json
import re
from datetime import datetime, timedelta
from pathlib import Path

import config
import decision
import llm
import lowbuy_queue
import lowbuy_research
import market_volume
import policy_watch
import portfolio
import retro
import sources
import tech

ROOT = Path(__file__).resolve().parent
# In the combined daily_stock_analysis repo, keep state under data/sector_brief and
# reports/sector_brief so it never collides with DSA's own files and matches the workflow paths.
if (ROOT.parent / ".github").exists():
    DATA = ROOT.parent / "data" / "sector_brief"
    REPORTS = ROOT.parent / "reports" / "sector_brief"
else:
    DATA = ROOT / "data"
    REPORTS = ROOT / "reports"
HISTORY = DATA / "history.json"
NEWS_ARCHIVE = DATA / "news_archive.jsonl"
NEWS_STATE = DATA / "news_state.json"
PREV_BRIEF = DATA / "last_brief.json"
WEEKLY_PLAN = DATA / "weekly_plan.json"
TREND_STATE = DATA / "trend_state.json"
SESSION_CACHE = DATA / "session_cache.json"
TAPE_SNAP = DATA / "tape_snap.json"
HALFDAY_SNAP = DATA / "halfday_snaps.json"

# Broad/index-style concepts that pollute top/bottom concept lists.
JUNK_CONCEPT_KEYS = (
    "融资融券", "深股通", "沪股通", "昨日", "机构重仓", "富时罗素", "MSCI", "标普",
    "上证", "深证", "中证", "HS300", "证金", "QFII", "基金", "转融券", "预增", "预盈",
    "亏损", "低价", "小盘股", "中盘股", "大盘股", "百元股", "破发", "破增发", "破净",
    "趋势股", "专精特新", "新股", "次新股", "高送转", "送转", "ST股", "壳资源",
    "央国企", "国企改革", "广东板块", "江苏板块", "浙江板块", "山东板块", "上海板块",
    "深圳", "北京板块", "成渝", "自贸区", "一带一路", "参股", "重仓", "预亏", "昨日首板",
    "昨日连板", "昨日涨停", "reits", "转债",
    "涉矿", "方舱", "盾构", "黄酒", "供应链金融", "化债",
)


REGIONAL_KEYS = ("海南", "深圳", "自贸区", "自贸", "特区", "大湾区", "雄安", "新疆", "福建",
                 "天津", "粤港澳", "横琴", "前海", "成渝", "西部", "东北", "长三角", "杭州湾",
                 "一带一路")


def is_junk_board(name: str) -> bool:
    lowered = (name or "").lower()
    return any(k.lower() in lowered for k in JUNK_CONCEPT_KEYS)


def is_mainboard_code(code: str) -> bool:
    """User can only trade Shanghai 60 / Shenzhen 000/001/002/003. Drop 300/688."""
    digits = "".join(ch for ch in str(code or "") if ch.isdigit())[-6:]
    return digits.startswith(("60", "000", "001", "002", "003"))


def filter_mainboard_stocks(rows: list[dict] | None) -> list[dict]:
    out = []
    for row in rows or []:
        if is_mainboard_code(str(row.get("code") or "")):
            out.append(row)
    return out


def regional_boards(concepts: list[dict], limit: int = 8) -> list[dict]:
    """Regional / policy-zone concepts (海南/深圳/自贸区等) filtered from the normal concept
    pool but still matter when they become today's movers."""
    rows = [r for r in concepts if any(k in (r.get("name") or "") for k in REGIONAL_KEYS)]
    rows.sort(key=lambda r: -(r.get("pct") or 0))
    return [{k: r.get(k) for k in ("name", "pct", "pct5", "pct20", "main", "main5", "up", "total")}
            for r in rows[:limit]]

# Concept keywords used to tag news to concepts/industries for the LLM context.
# Each entry: (topic, include keywords, exclude keywords) - exclude removes generic false matches.
TAG_RULES: dict[str, tuple[list[str], list[str]]] = {
    "机器人": (["机器人", "人形", "执行器", "减速器", "丝杠", "灵巧手", "机械手"], []),
    "AI/算力": (["算力", "人工智能", "大模型", "智算", "数据中心", "GPU", "英伟达", "OpenAI", "DeepSeek", "AI应用", "AI眼镜", "AI手机", "生成式"], ["AI hardware", "AIGC概念"]),
    "光模块/CPO": (["光模块", "CPO", "光通信", "光芯片"], []),
    "液冷": (["液冷", "液冷服务器", "数据中心散热"], []),
    "存储": (["存储芯片", "存储器", "HBM", "内存芯片", "DRAM", "NAND", "闪存", "长鑫"], []),
    "半导体": (["半导体", "晶圆", "光刻", "封测", "芯片制造", "芯片设计", "台积电", "中芯国际", "半导体设备"], []),
    "消费电子": (["消费电子", "折叠屏", "智能手机", "苹果新机", "MR头显", "AR眼镜", "AI眼镜", "可穿戴", "Vision Pro"], []),
    "消费": (["消费券", "促消费", "社零", "社会消费品零售", "以旧换新", "旅游", "免税", "白酒", "餐饮", "文旅", "春节档", "零售额", "消费贷", "食品饮料", "零食", "乳制品", "预制菜"], ["消费贷集中", "消费电子"]),
    "金融": (["降准", "降息", "LPR", "MLF", "逆回购", "银行板块", "券商板块", "保险板块", "资本市场", "证监会", "央行", "汇率中间价"], []),
    "医药": (["创新药", "医药", "医疗", "集采", "医保", "临床", "CXO", "生物制药", "疫苗", "医疗器械"], ["医药股权", "医药零售"]),
    "军工": (["军工", "国防军工", "航天", "卫星", "低空经济", "飞行汽车", "无人机", "大飞机", "C919", "商业航天"], ["国防投资", "国防部"]),
    "黄金/资源": (["黄金", "贵金属", "稀土", "铜价", "锂价", "原油", "煤炭", "有色", "铁矿", "碳酸锂", "精炼铜", "铜关税"], []),
    "关税/关键矿产": (["精炼铜", "铜关税", "Section 232", "232调查", "关键矿产", "行政令", "加征关税", "对华关税"], []),
    "新能源": (["光伏", "锂电", "储能", "固态电池", "风电", "新能源车", "充电桩", "虚拟电厂", "新型能源体系"], []),
    "地产": (["房地产", "楼市", "住房", "房企", "房贷", "保障房", "城市更新"], ["房地产投资诈骗"]),
    "宏观/外盘": (["美联储", "美股", "纳指", "道指", "美债", "美元指数", "日经", "欧洲央行", "关税", "贸易", "G20", "非农", "CPI", "GDP", "签署"], []),
    "政策": (["国常会", "中央政治局", "政治局会议", "中央经济工作会议", "国务院", "人民银行", "央行", "财政部", "证监会",
              "发改委", "工信部", "商务部", "国家能源局", "住建部", "金融监管总局", "国资委",
              "十五五", "两重", "两新", "以旧换新", "专项债", "特别国债", "降准", "降息", "LPR",
              "稳市机制", "中长期资金", "消费贷", "贴息", "医保", "出口管制", "关税"], []),
}


CONSUMER_EXCLUDE = ("消费电子", "电子", "半导体", "芯片", "算力", "零部件", "新能源车", "光伏", "锂",
                    "储能", "汽车零部件", "汽车电子", "智能汽车", "智能驾驶", "医药", "医疗")


def consumer_boards(industries: list[dict], concepts: list[dict]) -> list[dict]:
    """Consumer / domestic-demand boards, ranked by today's move with money flow attached.

    Excludes tech-flavoured boards that merely contain the word 消费 (e.g. 消费电子).
    """
    import config as _cfg
    kws = _cfg.CONSUMER_KEYWORDS
    seen, out = set(), []
    # Prefer industry boards (cleaner classification), then concepts.
    for row in sorted(industries, key=lambda r: -r.get("pct", 0)) + sorted(concepts, key=lambda r: -r.get("pct", 0)):
        name = row.get("name") or ""
        if name in seen or any(x in name for x in CONSUMER_EXCLUDE):
            continue
        if not any(k in name for k in kws):
            continue
        seen.add(name)
        out.append({k: row.get(k) for k in ("name", "pct", "pct5", "pct20", "main", "main5", "main20", "up", "total", "leader") if k in row})
    return out[:20]


def _parse_mv_yi(raw) -> float | None:
    text = str(raw or "").replace(",", "").strip()
    if not text or text in ("--", "-"):
        return None
    try:
        if text.endswith("亿"):
            return float(text[:-1])
        if text.endswith("万"):
            return float(text[:-1]) / 10000.0
        val = float(text)
        return val / 1e8 if val > 10000 else val
    except (TypeError, ValueError):
        return None


def _filter_consumer_stocks(rows: list[dict], techs: dict[str, dict]) -> list[dict]:
    """Drop ST / chase names; keep out-of-band market-cap names at the back."""
    preferred, watch = [], []
    for s in rows or []:
        name = str(s.get("name") or "")
        code = str(s.get("code") or "")
        if not code or "ST" in name.upper() or not is_mainboard_code(code):
            continue
        tech_row = techs.get(code) or techs.get(code[-6:]) or {}
        ret5 = tech_row.get("ret5")
        if ret5 is not None and ret5 > 25:
            continue
        vr = tech_row.get("vol_ratio")
        if vr is None:
            try:
                vr = float(s.get("volume_ratio")) if s.get("volume_ratio") not in (None, "", "--") else None
            except (TypeError, ValueError):
                vr = None
        item = {
            "code": code,
            "name": name,
            "pct": s.get("pct"),
            "volume_ratio": vr,
            "float_mv": s.get("float_mv"),
            "close": tech_row.get("close"),
            "ma20": tech_row.get("ma20"),
            "low20": tech_row.get("low20"),
            "high20": tech_row.get("high20"),
            "ret5": ret5,
            "drawdown_20": tech_row.get("drawdown_20"),
        }
        mv = _parse_mv_yi(s.get("float_mv"))
        if mv is not None:
            item["float_mv_yi"] = round(mv, 1)
        if mv is not None and not (30 <= mv <= 800):
            item["mv_watch"] = True
            watch.append(item)
        else:
            preferred.append(item)
    preferred.sort(key=lambda r: (-(r.get("ret5") or 0) if (r.get("ret5") or 0) < 12 else 0, -(r.get("volume_ratio") or 0)))
    return (preferred + watch)[:15]


def _build_consumer_stock_pool(consumers: list[dict], lowbuy_etfs: dict,
                               board_rows: list[dict]) -> tuple[dict[str, list[dict]], dict[str, dict]]:
    """Fetch constituents for consumer boards that need a stock-level low-buy anchor."""
    names: list[str] = []
    ranked = sorted(consumers or [], key=lambda r: (-(r.get("main") or 0), -(r.get("pct") or 0)))
    for r in ranked:
        nm = r.get("name") or ""
        if not nm or nm in names:
            continue
        pullback = (r.get("main20") or 0) > 0 and (r.get("pct5") or 0) <= 6
        reversal = (r.get("main") or 0) > 0 or (r.get("pct") or 0) >= 1.0
        no_etf = nm not in (lowbuy_etfs or {})
        if pullback or reversal or no_etf:
            names.append(nm)
        if len(names) >= 6:
            break
    pool: dict[str, list[dict]] = {}
    if not names:
        return pool, {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(names))) as ex:
        fetched = list(ex.map(lambda n: tech.fetch_board_constituents(n, limit=15), names))
    codes = []
    raw_pool: dict[str, list[dict]] = {}
    for nm, cons in zip(names, fetched):
        if not cons:
            continue
        cons = filter_mainboard_stocks(cons)
        if not cons:
            continue
        raw_pool[nm] = cons
        for s in cons:
            c = str(s.get("code") or "")
            if c and c not in codes:
                codes.append(c)
    techs = sources.fetch_stock_technicals(codes[:90]) if codes else {}
    for nm, cons in raw_pool.items():
        filtered = _filter_consumer_stocks(cons, techs)
        if filtered:
            pool[nm] = filtered
    return pool, techs


# The three commodity buckets the user wants every day (石油 / 黄金 / 锂电资源);
# if ranking by pct drops them out, the top member of each bucket is still kept.
_COMMODITY_BUCKETS = {
    "石油": ("石油", "炼化", "油服", "油气", "油改"),
    "黄金": ("黄金", "贵金属", "白银"),
    "锂电": ("能源金属", "锂", "钴", "镍", "稀土", "小金属", "盐湖提锂", "磷酸铁锂"),
}


def commodity_boards(industries: list[dict], concepts: list[dict], limit: int = 16) -> list[dict]:
    """Resource / commodity boards (oil, coal, gold, metals, lithium, steel, chemicals).

    Both industry and concept boards are kept, ranked by today's move, with the
    money-flow fields the model needs to tell real rotation from one-day noise.
    Guarantees at least one row for 石油 / 黄金 / 锂电资源 each so 08 never omits them.
    """
    import config as _cfg
    kws = _cfg.COMMODITY_KEYWORDS
    seen, out = set(), []
    pool = sorted(industries, key=lambda r: -(r.get("pct") or 0)) + sorted(concepts, key=lambda r: -(r.get("pct") or 0))
    for row in pool:
        name = row.get("name") or ""
        if name in seen or not any(k in name for k in kws):
            continue
        seen.add(name)
        out.append({k: row.get(k) for k in ("name", "pct", "pct5", "pct20", "main", "main5", "main20",
                                            "up", "total", "leader") if k in row})
        if len(out) >= limit:
            break
    chosen = {r["name"] for r in out}
    # Backfill each mandatory bucket if it was crowded out by other movers.
    for bucket, keys in _COMMODITY_BUCKETS.items():
        if any(any(k in n for k in keys) for n in chosen):
            continue
        for row in pool:
            name = row.get("name") or ""
            if name in chosen or not any(k in name for k in keys):
                continue
            slim = {k: row.get(k) for k in ("name", "pct", "pct5", "pct20", "main", "main5", "main20",
                                            "up", "total", "leader") if k in row}
            out.append(slim)
            chosen.add(name)
            break
    return out[:limit + 3]


_MAINLINE_TECH_HINTS = (
    "半导体", "芯片", "存储", "光模块", "通信设备", "元件", "消费电子", "PCB", "光学光电子", "软件",
    "IT服务", "计算机设备", "AI应用", "人工智能", "AIGC", "算力", "液冷", "机器人", "自动化设备",
    "游戏", "传媒", "影视", "军工", "航天", "创新药", "医疗器械", "医疗服务", "电池", "光伏", "储能",
    "电子化学品", "减速器", "执行器", "丝杠", "灵巧手", "传感器", "工业母机", "光刻", "先进封装",
    "汽车零部件", "汽车电子", "智能驾驶",
)
_MAINLINE_SATELLITE_HINTS = (
    "电力", "小金属", "银行", "保险", "证券", "煤炭", "航运", "钢铁", "水泥", "建筑", "房地产", "燃气",
    "炼化", "公用", "港口", "公路", "环保", "公用事业", "城商", "农商", "国有大型", "股份制",
)
_CONSUMER_KIND_HINTS = (
    "白酒", "食品", "饮料", "啤酒", "乳", "零食", "餐饮", "酒店", "旅游", "免税", "零售", "百货", "家电",
    "家居", "纺织", "服装", "化妆", "美容", "宠物", "教育", "养殖", "种植", "饲料", "渔业", "汽车整车",
    "乘用车", "商用车", "电商", "消费", "调味", "预制菜", "文娱", "饰品",
)

# 海外链 / 国产链 tags: the user wants the brief to always frame tech branches as
# "受美股/海外龙头驱动" vs "国产替代/自主可控", because they trade on different catalysts.
_OVERSEAS_CHAIN_HINTS = (
    "光模块", "CPO", "共封装", "PCB", "覆铜板", "液冷", "服务器", "存储", "HBM", "先进封装",
    "消费电子", "苹果", "果链", "铜缆", "交换机", "通信设备", "光刻胶", "元件", "被动元件",
    "汽车零部件", "机器人", "人形机器人", "执行器", "减速器", "丝杠", "灵巧手",
    "特斯拉", "英伟达", "AI算力", "AIGC", "AI应用", "大模型", "传媒", "游戏",
)
_DOMESTIC_CHAIN_HINTS = (
    "半导体设备", "国产软件", "国产替代", "信创", "芯片设计", "晶圆代工", "中芯", "长鑫",
    "自主可控", "华为", "昇腾", "鸿蒙", "EDA", "光刻机", "半导体材料", "军工", "商业航天", "卫星",
    "低空经济", "创新药", "医疗器械", "电网设备", "智能驾驶", "华为算力", "东数西算", "数据中心",
    "数据要素", "网络安全", "AI智能体", "国产大模型", "智谱", "Kimi", "DeepSeek",
)


def chain_of(row: dict) -> str:
    """Tag a board as 海外链 (US/HK-led) or 国产链 (domestic substitution).

    Both tags can apply (e.g. 存储 既是海外涨价链又是国产替代)；returned as
    '海外链+国产链' so the model can state the dual driver explicitly.
    """
    name = row.get("name") or ""
    ov = any(k in name for k in _OVERSEAS_CHAIN_HINTS)
    dom = any(k in name for k in _DOMESTIC_CHAIN_HINTS)
    if ov and dom:
        return "海外链+国产链"
    if ov:
        return "海外链"
    if dom:
        return "国产链"
    return ""


def single_leader_warning(rows: list[dict], name: str) -> dict | None:
    """Detect boards whose move is driven by a single 妖股/领涨股 (e.g. 预制菜+东方海洋).

    Signals (any one is enough, all cheap from board-level fields):
    - leader at/near limit-up (>=9.5%) while breadth is weak (up/total < 35%);
    - leader >= 15% (妖股特征) without broad participation (up-ratio < 50%);
    - leader up hard (>=5%) while the board is barely positive / falling (leader masks a
      falling board), or breadth <= 25% with a rising leader;
    - 20-day main inflow is a single-stock artifact (main20 >> turnover, see flow_artifact)
      — 个护用品 case: 50亿 from one stock while 2/12 names rose and the board fell.
    Returns a compact warning dict for the prompt or None.
    """
    row = next((r for r in rows if r.get("name") == name), None)
    if not row:
        return None
    lp = row.get("leader_pct") or 0
    pct = row.get("pct") or 0
    main20 = row.get("main20") or 0
    turnover = row.get("turnover") or 0
    up, total = row.get("up") or 0, row.get("total") or 0
    ratio = (up / total) if total else 0
    reason = ""
    # 单票资金失真（个护用品案例）：与涨跌无关，永远要标——20日主力远超日成交额
    if main20 > 0 and turnover > 0 and main20 / turnover > 1.5:
        reason = "20日主力远超日成交额，疑似单票资金（不是板块承接）"
    # 妖股带板只对"正在涨"的板块有意义：普跌日几乎每个板块都有涨停票/领涨股独红，
    # 若不加 pct 门槛，12-25 会把 390 个板块全标成妖股，告警失去区分度。
    # pct<=1.5% 且领涨股最大 >=5% 时不可能满足"领涨股 >=5% 且板块<0.3%"或"家数<=25%"，
    # 所以用 pct > 1.5 作为统一门槛。
    elif pct > 1.5:
        if lp >= 9.5 and ratio < 0.35:
            reason = "领涨股涨停/大涨但板块家数未跟上"
        elif lp >= 15 and ratio < 0.5:
            reason = "领涨股涨超15%而家数不过半，妖股特征"
        elif lp >= 5 and pct < 0.3:
            reason = "领涨股独涨但板块整体没涨（单票撑着）"
        elif lp >= 5 and ratio <= 0.25:
            reason = "领涨股大涨但仅<=25%家数上涨（普涨不成立）"
    if not reason:
        return None
    return {
        "board": name,
        "leader": row.get("leader") or "",
        "leader_pct": lp,
        "up_ratio": round(ratio * 100, 1),
        "warning": f"{reason}——按妖股/单票题材处理，不当主线/低吸，次日验证前不追",
    }


def mainline_eligible(row: dict) -> dict:
    """Classify a board's mainline eligibility: 大科技子分支 / 消费 / 大宗资源 / 卫星轮动 / 其他.

    The user's thesis: a real mainline must be a major-tech branch (半导体、机器人、PCB、
    光模块/CPO…) or a strong consumer direction; AI-satellite sectors (电力、小金属、银行)
    and pure commodity rotation are not mainlines, even when they lead the daily gainers.
    """
    name = row.get("name") or ""
    sat = next((k for k in _MAINLINE_SATELLITE_HINTS if k in name), None)
    tech = next((k for k in _MAINLINE_TECH_HINTS if k in name), None)
    cons = next((k for k in _CONSUMER_KIND_HINTS if k in name), None)
    comm = any(k in name for k in config.COMMODITY_KEYWORDS)
    if sat:
        kind = "卫星轮动"
    elif tech:
        kind = "大科技子分支"
    elif cons:
        kind = "消费"
    elif comm:
        kind = "大宗资源"
    else:
        kind = "其他"
    reasons = []
    pct = row.get("pct") or 0
    main = row.get("main") or 0
    main5 = row.get("main5") or 0
    main20 = row.get("main20") or 0
    up, total = row.get("up"), row.get("total")
    if pct > 1.2:
        reasons.append("涨幅居前")
    if main > 8:
        reasons.append("主力流入")
    if main5 > 0 and main20 > 0:
        reasons.append("5/20日同向")
    if up and total and total > 0 and up / total >= 0.5:
        reasons.append("家数过半")
    # Only 大科技子分支 (primary) and 消费 (secondary) can be a mainline candidate;
    # a single reason or a big outflow is not enough.
    eligible = kind in ("大科技子分支", "消费") and len(reasons) >= 2 and main > -20
    # 妖股带板：领涨股涨停/大涨而家数没跟上、领涨股独涨掩盖板块下跌、或 20日主力是单票资金
    # → 不是趋势主线（案例：预制菜+东方海洋、个护用品+百亚股份单票 50 亿）。
    league = row.get("leader_pct") or 0
    up_ratio = (up / total) if up and total else 0.0
    single_leader = bool(
        (main20 > 0 and row.get("turnover") and (main20 / row["turnover"]) > 1.5)
        or (pct > 1.5 and ((league >= 9.5 and up_ratio < 0.35)
                           or (league >= 15 and up_ratio < 0.5)
                           or (league >= 5 and pct < 0.3)
                           or (league >= 5 and up_ratio <= 0.25)))
    )
    if single_leader:
        eligible = False
        if "领涨股独涨" not in reasons and not any("妖股" in x for x in reasons):
            reasons.append("妖股/单票主导")
    if eligible:
        tier = "主线候选"
    elif single_leader:
        tier = "妖股题材"
    elif kind in ("大科技子分支", "消费"):
        tier = "观察"
    else:
        tier = "非主线"
    chain = chain_of(row)
    return {
        "name": name, "kind": kind, "reasons": reasons, "eligible": eligible, "tier": tier,
        "pct": pct, "main": main, "main5": main5, "main20": main20,
        "up": up, "total": total, "chain": chain,
        "leader": row.get("leader") or "", "leader_pct": league,
        "single_leader_risk": single_leader,
    }


def mainline_board_rows(industries: list[dict], concepts: list[dict], limit: int = 24) -> list[dict]:
    """Rank the day's tech / consumer boards and tag mainline eligibility for 05.

    Concepts (811) vastly outnumber industries (124), so rank each eligibility class
    separately: tech branches first, then consumer, then a few 非主线 rows so the
    reader can see what was excluded (电力/小金属/银行 etc.) and why.
    """
    rows = {r["name"]: r for r in industries + concepts}
    scored = sorted(rows.values(), key=lambda r: -((r.get("pct") or 0) * 2 + (r.get("main") or 0) / 5))
    tech, cons, others = [], [], []
    for r in scored:
        info = mainline_eligible(r)
        if info["kind"] == "大科技子分支":
            tech.append(info)
        elif info["kind"] == "消费":
            cons.append(info)
        elif info["kind"] in ("卫星轮动", "大宗资源"):
            others.append(info)
    # tech: eligible first (by score), then watch list; consumer: eligible first; others: top few
    tech.sort(key=lambda x: (not x["eligible"], -((x["pct"] or 0) * 2 + (x["main"] or 0) / 5)))
    cons.sort(key=lambda x: (not x["eligible"], -((x["pct"] or 0) * 2 + (x["main"] or 0) / 5)))
    others.sort(key=lambda x: -((x["pct"] or 0) * 2 + (x["main"] or 0) / 5))
    out = tech[:14] + cons[:6] + others[:4]
    return out[:limit]


def holding_period_for(board: str | None, ctx_board_rows: dict | None = None) -> dict:
    """决定一条推荐该写什么持仓周期（用户要求：搞清推荐的持股周期）。

    - 政策/补贴/订单类（主题催化）: 持有 1~4 周，直到兑现或证伪；期间每周重检。
    - 资金反转/趋势回调类（技术买点）: 持有 5~10 个交易日，破 20 日线止损。
    - 盘中脉冲类（当日大涨但无中期驱动）: 只做当日/T+3，不隔周。
    """
    return {"policy": "1~4周（政策兑现或证伪）", "pullback": "5~10个交易日", "pulse": "1~3个交易日"}


def lead_signal_radar(news: list[dict], industries: list[dict], concepts: list[dict]) -> list[dict]:
    """领先消息雷达：找出"还没被价格/资金充分定价"的消息，优先给用户。

    用户痛点：前一天推荐了国补新能源车 → 今天电池涨；但"机器人可能进国补"这种
    前沿消息当天没抓到/没当高优先级。这里把消息按"可交易性"重排：
    - 政策/补贴/法案/订单/出口管制/国补/以旧换新 等"实质催化"得分最高；
    - 明确点名板块且板块当日未大涨（未抢跑）的再加分；
    - "传闻/小作文/或将/有望纳入"标为可信度低，但不能丢——单独列，提示"传闻待证实"。
    返回：[{text, time, source, score, kind, boards, priced_in, rumored}]
    """
    rows = (industries or []) + (concepts or [])
    names = [r.get("name") for r in rows if r.get("name")]
    kws_strong = ("国补", "补贴", "以旧换新", "设备更新", "出口管制", "实体清单", "法案", "细则", "招标",
                  "中标", "订单", "涨价", "提价", "降准", "降息", "立项", "规划", "政策", "试点",
                  "关税", "加征", "行政令", "Section 232", "关键矿产", "精炼铜")
    kws_rumor = ("传闻", "小作文", "据传", "知情人士", "消息人士", "或将", "有望", "预计将", "传闻称")
    out = []
    seen = set()
    for it in news or []:
        text = str(it.get("text") or "").strip()
        if not text:
            continue
        if llm._is_corp_noise(text):
            continue
        key = text[:32]
        if key in seen:
            continue
        seen.add(key)
        strong = any(k in text for k in kws_strong)
        rumor = any(k in text for k in kws_rumor)
        hit_boards = [r for r in rows if r.get("name") and (r["name"] in text or
                     (len(r["name"]) >= 2 and r["name"].rstrip("概念股产业ⅡⅢ指数") in text))]
        hit_boards = sorted({b["name"]: b for b in hit_boards}.values(), key=lambda r: -(r.get("pct") or 0))[:3]
        score = 0
        if strong:
            score += 3
        if rumor:
            score += 1
        if hit_boards:
            score += 2
        if it.get("important"):
            score += 2
        score += int(it.get("hot") or 0)
        priced = False
        if hit_boards:
            top = hit_boards[0]
            # Board already ran today / 5-day +20% → 抢跑，不算领先
            if (top.get("pct") or 0) >= 3 or (top.get("pct5") or 0) >= 8 or (top.get("main") or 0) >= 10:
                priced = True
        out.append({
            "text": text[:180], "time": it.get("time"), "source": it.get("source"),
            # 传闻优先：含"知情人士/传闻/或将"且有政策词的，仍按传闻待证实处理并标 rumored
            "score": score, "kind": ("传闻待证实" if rumor else
                                     ("实质催化" if strong else "其他消息")),
            "boards": [b["name"] for b in hit_boards],
            "priced_in": priced, "rumored": bool(rumor),
        })
    out.sort(key=lambda x: (-x["score"], x["time"] or ""))
    return out[:16]


_FOREIGN_INSTITUTIONS = (
    "高盛", "摩根士丹利", "摩根大通", "大摩", "小摩", "瑞银", "花旗", "美银", "美国银行",
    "杰富瑞", "巴克莱", "野村", "汇丰", "麦格理", "里昂", "德意志银行", "法兴", "贝莱德",
)
_FOREIGN_DIRECTION = (
    ("看多", ("看多", "看涨", "买入", "增持", "超配", "上调", "推荐", "唱多", "乐观")),
    ("看空", ("看空", "看跌", "卖出", "减持", "低配", "下调", "唱空", "谨慎")),
)


def foreign_views(news: list[dict], industries: list[dict], concepts: list[dict]) -> list[dict]:
    """Extract Goldman Sachs / foreign-bank views from the news stream.

    These are opinions, not facts. We keep the institution, the direction, the
    affected boards, and whether the A-share board has already priced the view.
    """
    rows = (industries or []) + (concepts or [])
    out = []
    seen = set()
    for it in news or []:
        text = str(it.get("text") or "").strip()
        if not text:
            continue
        inst = next((x for x in _FOREIGN_INSTITUTIONS if x in text), "")
        if not inst:
            continue
        direction = ""
        for label, kws in _FOREIGN_DIRECTION:
            if any(k in text for k in kws):
                direction = label
                break
        if not direction:
            continue
        key = (inst, text[:36])
        if key in seen:
            continue
        seen.add(key)
        hits = [r for r in rows if r.get("name") and r["name"] in text]
        hits = sorted({b["name"]: b for b in hits}.values(), key=lambda r: -(r.get("pct") or 0))[:4]
        priced = any(
            ((b.get("pct") or 0) >= 3 or (b.get("pct5") or 0) >= 8 or (b.get("main") or 0) >= 10)
            for b in hits
        )
        out.append({
            "institution": inst,
            "direction": direction,
            "time": it.get("time"),
            "source": it.get("source"),
            "text": text[:200],
            "boards": [b["name"] for b in hits],
            "priced_in": priced,
        })
    out.sort(key=lambda x: x.get("time") or "", reverse=True)
    return out[:12]


def overseas_policy_shock(news: list[dict], industries: list[dict], concepts: list[dict]) -> dict:
    """Detect US/overseas policy shocks (chip bills, export controls, sanctions, tariffs) and
    map them to A-share chains.

    Case (2026-12-22/25): US Congress passed the 《2026年出口管制现代化法案》(MATCH Act) on 12-21;
    ASML/Nvidia/SK Hynix/AMD fell 3-4%; A-share semis fell hard on 12-25 (半导体 -3.78%, 元件 -4.20%,
    PCB -4.03%, CPO -4.61%), even though "国产替代" was supposed to be a positive logic. Why:
    (a) 海外链 (光模块/CPO/PCB/存储/消费电子/算力) is repriced by overseas customers and SOX;
    (b) 国产链 (半导体设备/材料) also falls because the market first prices the shock as
        "全球半导体供应链 + 需求 / 风险偏好" and only later sorts out substitution winners;
    (c) the "法案 → 国产替代利好" narrative is a medium-term story, not a next-day trade.
    So we surface the shock + both chains' exposure and tell the model to explain this path.
    """
    kws = ("出口管制", "实体清单", "芯片法案", "出口管制现代化", "MATCH", "技术封锁", "制裁",
           "关税", "芯片限制", "对华禁令", "管制法案", "长臂管辖")
    hits: list[dict] = []
    for it in news or []:
        text = str(it.get("text") or "")
        if not text:
            continue
        if any(k in text for k in kws):
            hits.append({"time": it.get("time"), "source": it.get("source"), "text": text[:220]})
    hits = hits[:6]
    if not hits:
        return {"active": False, "hits": []}

    def by_names(rows: list[dict], keys: tuple[str, ...]) -> list[dict]:
        out = []
        for r in rows:
            nm = r.get("name") or ""
            if any(k in nm for k in keys):
                out.append({"name": nm, "pct": r.get("pct"), "main": r.get("main"),
                            "main5": r.get("main5"), "main20": r.get("main20")})
        return sorted(out, key=lambda x: (x.get("pct") if x.get("pct") is not None else 0))[:6]

    allrows = (industries or []) + (concepts or [])
    overseas_chain = by_names(allrows, (
        "光模块", "CPO", "PCB", "液冷", "消费电子", "存储", "HBM", "元件", "算力", "云计算", "服务器",
        "半导体产业", "半导体材料", "光学光电子", "通信设备", "其他电子",
    ))
    domestic_chain = by_names(allrows, (
        "半导体设备", "光刻", "刻蚀", "EDA", "国产软件", "信创", "军工", "商业航天", "半导体",
    ))
    return {
        "active": True,
        "hits": hits,
        "affected": {
            "海外链": overseas_chain,
            "国产链": domestic_chain,
        },
        "note": ("海外政策冲击（法案/出口管制/制裁/关税）：先杀风险偏好与海外链估值，国产链短期也常被带跌；"
                 "「国产替代利好」是中期叙事，不是次日交易。判断顺序：①冲击是否超预期/是否已提前反应 "
                 "②海外链（费半/英伟达/ASML）跌了多少、A股是否已提前 ③国产链是否出现「跌一天就被资金抢」的逆势承接 "
                 "④不要因为「长期利好国产替代」就在下跌当天低吸。"),
    }


def _group_members(rows: list[dict], keys: tuple[str, ...]) -> list[dict]:
    seen, out = set(), []
    for r in rows:
        nm = r.get("name") or ""
        if not nm or nm in seen:
            continue
        if any(k in nm for k in keys):
            seen.add(nm)
            out.append(r)
    return out


def _group_snapshot(name: str, members: list[dict]) -> dict:
    if not members:
        return {"name": name, "n": 0, "pct": None, "main": None, "up_ratio": None,
                "leaders": [], "laggards": []}
    pcts = [r.get("pct") for r in members if r.get("pct") is not None]
    mains = [r.get("main") for r in members if r.get("main") is not None]
    ups = sum((r.get("up") or 0) for r in members)
    totals = sum((r.get("total") or 0) for r in members)
    ranked = sorted(members, key=lambda r: -(r.get("pct") or 0))
    return {
        "name": name,
        "n": len(members),
        "pct": round(sum(pcts) / len(pcts), 2) if pcts else None,
        "main": round(sum(mains), 2) if mains else None,
        "up_ratio": round(ups / totals * 100, 1) if totals else None,
        "leaders": [{"name": r.get("name"), "pct": r.get("pct"), "main": r.get("main")} for r in ranked[:3]],
        "laggards": [{"name": r.get("name"), "pct": r.get("pct")} for r in ranked[-2:]],
        "leader_pct": ranked[0].get("pct") if ranked else None,
    }


def theme_linkage(industries: list[dict], concepts: list[dict]) -> dict:
    """Score AI application / robot / hardware / copper groups and rotation signals."""
    rows = (industries or []) + (concepts or [])
    groups = {}
    for gname, keys in decision.THEME_GROUPS.items():
        groups[gname] = _group_snapshot(gname, _group_members(rows, keys))
    app_groups = [groups.get(n) or {} for n in ("网络安全", "信创", "软件开发", "AI应用")]
    app_pcts = [g.get("pct") for g in app_groups if g.get("pct") is not None]
    app_mains = [g.get("main") for g in app_groups if g.get("main") is not None]
    app = {
        "pct": round(sum(app_pcts) / len(app_pcts), 2) if app_pcts else None,
        "main": round(sum(app_mains), 2) if app_mains else None,
    }
    robot_members = [groups.get(n) or {} for n in decision.ROBOT_CHAIN_GROUPS]
    robot_pcts = [g.get("pct") for g in robot_members if g.get("pct") is not None]
    robot_mains = [g.get("main") for g in robot_members if g.get("main") is not None]
    robot = {
        "name": "机器人链",
        "pct": round(sum(robot_pcts) / len(robot_pcts), 2) if robot_pcts else None,
        "main": round(sum(robot_mains), 2) if robot_mains else None,
        "members": {n: groups.get(n) for n in decision.ROBOT_CHAIN_GROUPS},
    }
    hardware = groups.get("AI硬件/算力") or {}
    copper = groups.get("关键金属/铜") or {}
    huawei = groups.get("华为算力") or {}
    auto_parts = groups.get("汽车零部件") or {}
    consumer = {n: groups.get(n) for n in decision.CONSUMER_CHAIN_GROUPS}
    down_pcts = [g.get("pct") for g in (app, robot) if g.get("pct") is not None]
    down_mains = [g.get("main") for g in (app, robot) if g.get("main") is not None]
    downstream = {
        "name": "AI下游应用",
        "pct": round(sum(down_pcts) / len(down_pcts), 2) if down_pcts else None,
        "main": round(sum(down_mains), 2) if down_mains else None,
        "members": ["网络安全", "信创", "软件开发", "AI应用", "人形机器人", "减速器/丝杠", "机器人执行器"],
        "note": "软件、网安、信创与人形机器人同属 AI 下游应用；减速器/丝杠、机器人执行器、汽车零部件必须分开比较，不能收成一张机器人卡。华为算力单独看，不并进光模块。消费必须拆开白酒/酒店餐饮/旅游免税/家电。",
        "huawei_pct": huawei.get("pct"),
        "auto_parts_pct": auto_parts.get("pct"),
        "robot_members": robot.get("members"),
        "consumer_members": consumer,
    }
    signals = []
    app_pct, hw_pct = app.get("pct"), hardware.get("pct")
    if app_pct is not None and hw_pct is not None:
        gap = round(app_pct - hw_pct, 2)
        if gap >= 1.5 and (app.get("main") or 0) > 0:
            signals.append({
                "kind": "AI硬件→AI应用",
                "gap": gap,
                "text": f"AI应用组 {app_pct:+.2f}% 强于硬件组 {hw_pct:+.2f}%（差 {gap:.2f}pct），资金从高资本开支硬件切向下游软件/应用。",
            })
        elif gap <= -1.5 and (hardware.get("main") or 0) > 0:
            signals.append({
                "kind": "AI应用→AI硬件",
                "gap": gap,
                "text": f"AI硬件组 {hw_pct:+.2f}% 强于应用组 {app_pct:+.2f}%（差 {-gap:.2f}pct），资金回流上游算力/光模块。",
            })
    sw, rb = app.get("pct"), robot.get("pct")
    if sw is not None and rb is not None:
        if sw >= 2 and rb < 0.6:
            signals.append({
                "kind": "软件强/机器人未跟",
                "text": f"软件/AI应用组 {sw:+.2f}%，机器人组仅 {rb:+.2f}%，同属下游应用但尚未同步，需核对机器人是否补涨或资金分流。",
            })
        elif rb >= 2 and sw < 0.6:
            signals.append({
                "kind": "机器人强/软件未跟",
                "text": f"机器人组 {rb:+.2f}%，软件/AI应用组仅 {sw:+.2f}%，应用链内部仍分化。",
            })
        elif sw >= 1.5 and rb >= 1.5:
            signals.append({
                "kind": "AI下游同步走强",
                "text": f"软件组 {sw:+.2f}% 与机器人组 {rb:+.2f}% 同步走强，按 AI 下游应用共振处理。",
            })
    return {
        "groups": groups,
        "downstream": downstream,
        "copper": copper,
        "signals": signals,
    }


def _copper_future(global_markets: dict | None) -> dict:
    for row in (global_markets or {}).get("futures") or []:
        if "铜" in str(row.get("name") or "") or str(row.get("symbol") or "") == "hf_HG":
            return row
    return {}


def tariff_radar(news: list[dict], industries: list[dict], concepts: list[dict],
                 global_markets: dict | None = None) -> dict:
    """Pre-emptive tariff / critical-minerals radar for copper and related A-share boards."""
    kws = ("精炼铜", "铜关税", "铜", "关税", "加征", "签署", "行政令",
           "Section 232", "232调查", "关键矿产", "稀土", "出口管制", "制裁")
    metal_kws = ("精炼铜", "铜关税", "铜", "关键矿产", "稀土", "Section 232", "232")
    hits = []
    seen = set()
    for it in news or []:
        text = str(it.get("text") or "")
        if not text or not any(k in text for k in kws):
            continue
        if not any(k in text for k in metal_kws + ("关税", "加征", "行政令", "签署")):
            continue
        # Require a metal/tariff pair so generic 签署/制裁 headlines do not flood the radar.
        metal = any(k in text for k in metal_kws)
        tariff = any(k in text for k in ("关税", "加征", "行政令", "Section 232", "232调查", "签署"))
        if not (metal and (tariff or "铜" in text or "稀土" in text or "关键矿产" in text)):
            continue
        key = text[:36]
        if key in seen:
            continue
        seen.add(key)
        hits.append({"time": it.get("time"), "source": it.get("source"), "text": text[:200]})
        if len(hits) >= 6:
            break
    rows = (industries or []) + (concepts or [])
    boards = _group_members(rows, decision.THEME_GROUPS["关键金属/铜"])
    snap = _group_snapshot("关键金属/铜", boards)
    fut = _copper_future(global_markets)
    a_pct = snap.get("pct")
    fut_pct = fut.get("pct")
    if not hits:
        state = "无新关税催化"
    elif a_pct is not None and a_pct >= 3:
        state = "已抢跑"
    elif fut_pct is not None and fut_pct >= 1.5 and (a_pct is None or a_pct < 3):
        state = "海外已抢跑·A股待映射"
    else:
        state = "未计价"
    return {
        "active": bool(hits),
        "hits": hits,
        "state": state,
        "boards": snap,
        "comex_copper": {"name": fut.get("name"), "price": fut.get("price"), "pct": fut_pct} if fut else {},
        "chain": "行政令/232/关键矿产 → COMEX铜 → A股工业金属/铜概念/有色",
        "note": ("关税新闻刚出且 A 股铜/有色未涨=未计价；COMEX 已大涨而 A 股未动=海外已抢跑、A股待映射；"
                 "A 股板块已大涨=已抢跑，只写防兑现。"),
    }


def market_regime(market: dict, indices: list[dict] | None = None) -> dict:
    """Coarse market regime for low-buy gating.

    Backtest of real briefs (12-18..12-24): 06 low-buy picks next-day avg -0.95% / 25% win,
    and the worst days were right after a euphoric breadth surge (12-21: up 86%, premium
    +3.01 -> 12-22 crash; 12-24: up 56%, premium +1.58 -> 12-25 crash with 66 limit-downs).
    So when the tape is hot (broad advance + positive premium + many limit-ups), low-buy
    requires confirmation rather than chasing; when the tape is washed out (breadth<25%,
    premium<0), only real money-in candidates qualify.
    """
    m = market or {}
    raw_up, raw_down = m.get("up"), m.get("down")
    total = (raw_up or 0) + (raw_down or 0)
    # Missing breadth (e.g. Eastmoney blocked from CI) must NOT be read as "0% up" ->
    # 普跌/冰点. Treat it as unknown, use indices only as context, stay neutral for gating.
    breadth_missing = raw_up is None or raw_down is None or total <= 0
    up_ratio = (raw_up / total) if not breadth_missing else None
    prem = m.get("yesterday_premium")
    zt, dt = m.get("zt") or 0, m.get("dt") or 0
    score = 0
    reasons = []
    if not breadth_missing:
        if up_ratio >= 0.75:
            score += 2
            reasons.append(f"普涨({up_ratio*100:.0f}%上涨)")
        elif up_ratio >= 0.55:
            score += 1
            reasons.append(f"偏暖({up_ratio*100:.0f}%上涨)")
        elif up_ratio <= 0.25:
            score -= 2
            reasons.append(f"普跌({up_ratio*100:.0f}%上涨)")
        elif up_ratio <= 0.45:
            score -= 1
            reasons.append(f"偏弱({up_ratio*100:.0f}%上涨)")
    else:
        idx_pcts = []
        for idx in indices or []:
            try:
                if idx.get("pct") is not None:
                    idx_pcts.append(float(idx["pct"]))
            except (TypeError, ValueError):
                continue
        if idx_pcts:
            avg = sum(idx_pcts) / len(idx_pcts)
            if avg <= -1.5:
                score -= 1
                reasons.append(f"涨跌家数缺失，指数均值{avg:+.1f}%偏弱")
            elif avg >= 1.0:
                score += 1
                reasons.append(f"涨跌家数缺失，指数均值{avg:+.1f}%偏强")
            else:
                reasons.append(f"涨跌家数缺失，指数均值{avg:+.1f}%")
        else:
            reasons.append("涨跌家数与指数均缺失，按中性处理")
    if prem is not None:
        if prem >= 2:
            score += 2
            reasons.append(f"昨日涨停溢价{prem:+.2f}%偏高")
        elif prem >= 1:
            score += 1
        elif prem <= -1:
            score -= 2
            reasons.append(f"昨日涨停溢价{prem:+.2f}%为负")
        elif prem <= 0:
            score -= 1
    if zt >= 70:
        score += 1
    if dt >= 40:
        score -= 2
        reasons.append(f"跌停{dt}家")
    if breadth_missing:
        phase = "数据缺失"
        # Unknown regime is never allowed to trigger hot/washed-out gates.
        hot = False
        washed = False
        lowbuy_gate = ("涨跌家数缺失：不按普涨/普跌处理，默认偏观望；06 低吸仅按板块自身资金与价格确认")
    else:
        if score >= 3:
            phase = "高潮/普涨"
        elif score >= 1:
            phase = "偏暖"
        elif score >= -1:
            phase = "震荡"
        elif score >= -3:
            phase = "偏弱"
        else:
            phase = "冰点/普跌"
        # hot: 普涨/偏暖 + 溢价偏高的日子 → 次日低吸必须等确认（回测：12-21 分数5、12-24 分数2
        # 两天的 06 推荐次日分别是 -2.68% / -3.20%）。阈值取 2，宁可错过不可追高。
        hot = score >= 2
        washed = score <= -2
        lowbuy_gate = ("情绪高位(普涨/高溢价)后次日低吸容易接最后一棒：06 只能给「观望/等确认」，不得给「加仓」；"
                       "必须等开盘 30 分钟量比>1.2 且板块主力转正" if hot else
                       ("情绪冰点/普跌：只保留「20日主力仍为正 + 今日逆势收涨/家数过半」的强承接，"
                        "其余一律观望" if washed else "情绪中性：按常规条件筛低吸"))
    return {
        "phase": phase, "score": score,
        "up_ratio": (round(up_ratio * 100, 1) if up_ratio is not None else None),
        "premium": prem, "zt": zt, "dt": dt,
        "breadth_missing": breadth_missing,
        "hot": hot, "washed_out": washed,
        "lowbuy_gate": lowbuy_gate,
        "reasons": reasons,
    }


def assess_data_quality(market: dict, *, industries: list | None = None,
                        concepts: list | None = None, indices: list | None = None,
                        news: list | None = None) -> dict:
    """Score whether the core data needed for a reliable tape read is present.

    Missing breadth/limit-up stats are common CI outages; marking them explicitly
    stops downstream rules from turning a blank into "普跌".
    """
    m = market or {}
    missing: list[str] = []
    up, down = m.get("up"), m.get("down")
    if up is None or down is None or ((up or 0) + (down or 0)) <= 0:
        missing.append("涨跌家数")
    if m.get("zt") is None:
        missing.append("涨停家数")
    if m.get("dt") is None:
        missing.append("跌停家数")
    if industries is not None and not industries:
        missing.append("行业行情")
    if concepts is not None and not concepts:
        missing.append("概念行情")
    if indices is not None and not indices:
        missing.append("指数行情")
    if news is not None and not news:
        missing.append("新闻")
    total = 7
    score = round((total - len(missing)) / total * 100)
    return {
        "score": score,
        "level": "完整" if score >= 85 else ("部分缺失" if score >= 55 else "严重缺失"),
        "missing": missing,
        "breadth_ok": "涨跌家数" not in missing,
    }


def tag_news(items: list[dict]) -> list[dict]:
    tagged = []
    for item in items:
        text = item.get("text", "")
        hits = []
        for topic, (include, exclude) in TAG_RULES.items():
            if any(k in text for k in include) and not any(k in text for k in exclude):
                hits.append(topic)
        # Policy wording from Sina/WSCN/CLS is as valuable as the gov.cn feed: keep the tag.
        if "政策" in (item.get("tags") or []) and "政策" not in hits:
            hits.insert(0, "政策")
        tagged.append({**item, "topics": hits})
    return tagged


def now_cst() -> datetime:
    return datetime.now(sources.CST)


def derive_board_date(indices: list[dict], breadth_date: str | None,
                      history: list[dict]) -> str:
    """Return the last closed session the board data belongs to (YYYY-MM-DD)."""
    # 1. Eastmoney breadth returns qdate=YYYYMMDD when available.
    if breadth_date and len(str(breadth_date)) >= 8:
        raw = str(breadth_date)
        try:
            return f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}"
        except ValueError:
            pass
    # 2. Tencent index quotes carry a timestamp YYYYMMDDHHMMSS in field 30.
    for idx in indices:
        stamp = str(idx.get("time") or "")
        if len(stamp) >= 8:
            try:
                return f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}"
            except ValueError:
                pass
    # 3. Fall back to the most recent snapshot date already on disk, then today.
    for item in reversed(history):
        if item.get("date"):
            return item["date"]
    return now_cst().strftime("%Y-%m-%d")


def load_history() -> list[dict]:
    if HISTORY.exists():
        try:
            return json.loads(HISTORY.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return []
    return []


def save_history(history: list[dict], today: dict) -> None:
    days = [h for h in history if h.get("date") != today["date"]]
    days.append(today)
    days.sort(key=lambda h: h.get("date", ""))
    days = days[-90:]
    DATA.mkdir(parents=True, exist_ok=True)
    HISTORY.write_text(json.dumps(days, ensure_ascii=False, indent=1), encoding="utf-8")


def _extract_section(body: str, names: tuple[str, ...]) -> str:
    """Return the text of the first matching '## ' section, flattened to one line.

    Also handles inline bold sub-labels inside a section (e.g. 01's `**全局风险**` /
    `**一句话结论**`): if the requested name is a bold sub-label, capture from that label
    until the next `## ` or the next `**...**` sub-label. This matters for 上期跟踪:
    without it `last_brief.json`'s watch/call fields stayed empty and the next brief had
    nothing real to score.
    """
    lines = body.splitlines()
    capture = False
    inline = False
    buf: list[str] = []
    for line in lines:
        if line.startswith("## "):
            # Numbered sections look like '## 01 今日定调'
            title = line[3:].strip()
            title = title[3:].strip() if title[:2].isdigit() else title
            if capture:
                break
            capture = any(n in title for n in names)
            continue
        if not capture:
            # look for an inline bold label like "**全局风险**" / "**一句话结论**"
            m = re.match(r"^\s*\*\*([^*]{2,12})\*\*", line)
            if m and any(n in m.group(1) for n in names):
                capture = True
                inline = True
                rest = line[m.end():].strip(":： ").strip()
                if rest:
                    buf.append(rest)
            continue
        if inline and re.match(r"^\s*\*\*[^*]{2,12}\*\*", line):
            break
        if line.strip():
            buf.append(line.strip().lstrip("-* ").strip())
    return " ".join(buf)[:600]


def resolve_session(options: dict, brief_time: datetime) -> tuple[str, str, str, str]:
    """Return (session, title_suffix, slot, slot_cn) from forced option or clock."""
    forced = (options.get("session") or "").strip().lower() or None
    minute = brief_time.hour * 60 + brief_time.minute
    if forced in ("midday", "premarket") and minute >= 14 * 60 + 45:
        print(f"[build] forced {forced} at {brief_time.strftime('%H:%M')} -> evening (after close)", flush=True)
        forced = "evening"
    if forced in ("premarket", "midday", "postmarket", "evening", "intraday"):
        session = forced
    elif minute < 9 * 60 + 30:
        session = "premarket"
    elif 11 * 60 + 30 <= minute < 13 * 60:
        session = "midday"
    elif minute >= 15 * 60:
        session = "evening"
    elif minute >= 14 * 60 + 45:
        session = "evening"
    else:
        session = "intraday"
    slot = str(options.get("slot") or "").strip().lower()
    title_suffix = {"premarket": "盘前", "midday": "午盘", "postmarket": "收盘",
                    "evening": "晚间", "intraday": "盘中"}.get(session, "盘前")
    slot_cn = ""
    if session == "intraday":
        slot_cn = brief_time.strftime("%H:%M")
        title_suffix = f"盘中{slot_cn}"
    return session, title_suffix, slot, slot_cn


def _run_jobs(jobs: dict) -> dict:
    """Run named callables concurrently; exceptions are returned as values."""
    out: dict = {}
    if not jobs:
        return out
    workers = min(8, max(1, len(jobs)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(fn): name for name, fn in jobs.items()}
        for fut in concurrent.futures.as_completed(futs):
            name = futs[fut]
            try:
                out[name] = fut.result()
            except Exception as exc:  # noqa: BLE001
                out[name] = exc
    return out


def load_session_cache(day: str) -> dict:
    """Load today's reusable analysis cache (plans, week/month trend, stocks)."""
    if not SESSION_CACHE.exists():
        return {}
    try:
        data = json.loads(SESSION_CACHE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(data, dict) or str(data.get("date") or "") != day:
        return {}
    return data


def save_session_cache(day: str, session: str, payload: dict) -> None:
    """Persist reusable fields so later intraday flashes do not recompute them."""
    prev = load_session_cache(day)
    plans = dict(prev.get("plans") or {})
    plan = payload.pop("plan", None)
    if isinstance(plan, dict) and plan:
        plans[session] = plan
    merged = {**prev, **payload, "date": day, "session": session, "plans": plans,
              "saved_at": now_cst().isoformat()}
    DATA.mkdir(parents=True, exist_ok=True)
    SESSION_CACHE.write_text(json.dumps(merged, ensure_ascii=False, indent=1), encoding="utf-8")


def extract_plan(body: str, session: str) -> dict:
    """Distil the executable plan that later flashes must check against."""
    return {
        "session": session,
        "call": _extract_section(body, ("一句话结论",)),
        "forecast": _extract_section(body, ("今日推演",)),
        "actions": (_extract_section(body, ("下午操作",))
                    or _extract_section(body, ("操作清单", "今日操作"))),
        "mainline": _extract_section(body, ("主线博弈",)),
        "lowbuy": _extract_section(body, ("低吸布局",)),
        "holdings": _extract_section(body, ("理想持仓",)),
        "watch": _extract_section(body, ("全局风险",)),
    }


def pick_baseline_plan(cache: dict, slot: str) -> dict:
    """Afternoon flashes check the midday plan; morning flashes check premarket."""
    plans = cache.get("plans") or {}
    afternoon = str(slot or "") in (
        "intraday3", "intraday4", "t1300", "t1330", "t1400", "t1430", "t1500",
    )
    if afternoon and plans.get("midday"):
        row = dict(plans["midday"])
        row["baseline"] = "午盘下午计划"
        return row
    if plans.get("premarket"):
        row = dict(plans["premarket"])
        row["baseline"] = "盘前计划"
        return row
    if plans.get("midday"):
        row = dict(plans["midday"])
        row["baseline"] = "午盘下午计划"
        return row
    # Last resort: rebuild a thin plan from the last saved brief text.
    if PREV_BRIEF.exists():
        try:
            prev = json.loads(PREV_BRIEF.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            prev = {}
        body = str(prev.get("body") or prev.get("markdown") or "")
        if body:
            row = extract_plan(body, str(prev.get("session") or "premarket"))
            row["baseline"] = "回读上一份简报"
            return row
    return {}


def load_tape_snap(day: str) -> dict:
    if not TAPE_SNAP.exists():
        return {}
    try:
        data = json.loads(TAPE_SNAP.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(data, dict) or str(data.get("date") or "") != day:
        return {}
    return data


def make_tape_snap(day: str, session: str, slot: str, indices: list[dict],
                   industries: list[dict], market: dict) -> dict:
    ranked = sorted(industries or [], key=lambda r: -(r.get("pct") or 0))
    def slim(rows: list[dict]) -> list[dict]:
        return [{"name": r.get("name"), "pct": r.get("pct"), "main": r.get("main")} for r in rows]
    return {
        "date": day,
        "session": session,
        "slot": slot,
        "time": now_cst().strftime("%H:%M"),
        "indices": [{"name": i.get("name"), "pct": i.get("pct"), "amount": i.get("amount")}
                    for i in (indices or [])],
        "up": (market or {}).get("up"),
        "down": (market or {}).get("down"),
        "zt": (market or {}).get("zt"),
        "dt": (market or {}).get("dt"),
        "top": slim(ranked[:6]),
        "bottom": slim(ranked[-4:][::-1] if ranked else []),
    }


def save_tape_snap(snap: dict) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    TAPE_SNAP.write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")


def load_halfday_snaps() -> dict:
    if not HALFDAY_SNAP.exists():
        return {}
    try:
        data = json.loads(HALFDAY_SNAP.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _slim_halfday_boards(today: dict) -> dict:
    out = {}
    for row in (today.get("industries") or []) + (today.get("concepts") or []):
        name = row.get("name")
        if name:
            out[name] = {"pct": row.get("pct"), "main": row.get("main")}
    return out


def save_halfday_snap(day: str, session: str, today: dict) -> dict:
    """Keep AM and full-day board moves so premarket/midday can be scored on the right window."""
    data = load_halfday_snaps()
    slot = "am" if session == "midday" else ("day" if session in ("postmarket", "evening") else "")
    if not day or not slot:
        return data
    row = data.setdefault(day, {})
    row[slot] = {
        "boards": _slim_halfday_boards(today),
        "indices": today.get("indices") or [],
    }
    am = ((row.get("am") or {}).get("boards") or {})
    full = ((row.get("day") or {}).get("boards") or {})
    if am and full:
        pm = {}
        for name, drow in full.items():
            d = drow.get("pct")
            a = (am.get(name) or {}).get("pct")
            if d is None or a is None:
                continue
            pm[name] = {"pct": round(((1 + float(d) / 100) / (1 + float(a) / 100) - 1) * 100, 2)}
        row["pm"] = {"boards": pm}
    HALFDAY_SNAP.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return data


def _extract_scenario(body: str) -> str:
    """今日推演 lives inside 01 今日定调 now (### form or inline **今日推演** label)."""
    m = re.search(r"(?ms)^###\s*今日推演[^\n]*\n(.*?)(?=^##\s|\Z)", body)
    if m:
        return " ".join(l.strip().lstrip("-* ").strip() for l in m.group(1).splitlines() if l.strip())[:600]
    # Inline form: from **今日推演** to the next bold sub-label (操作清单/全局风险/...) or ##.
    m = re.search(r"(?ms)^\s*\*{0,2}今日推演\*{0,2}\s*[:：]?\s*(.*?)(?=^\s*\*{2}(?:操作清单|全局风险|盘面与情绪|一句话结论)|\n\s*\*\*[^*]{2,12}\*\*|^##\s|\Z)", body)
    if m:
        txt = " ".join(l.strip().lstrip("-* ").strip() for l in m.group(1).splitlines() if l.strip())
        return txt[:600]
    return _extract_section(body, ("今日推演", "推演"))


def _iso_week(date_str: str) -> str:
    """ISO year-week key (YYYY-Www) so weekly plans reset on Monday."""
    try:
        d = datetime.strptime(str(date_str)[:10], "%Y-%m-%d")
        y, w, _ = d.isocalendar()
        return f"{y}-W{w:02d}"
    except Exception:  # noqa: BLE001
        return ""


def _trend_snapshot(week_trend: dict) -> dict:
    """Compact {theme: {month_phase, month_score, week_phase, week_score}} from week_trend."""
    out = {}
    for t in (week_trend or {}).get("themes") or []:
        m = t.get("month") or {}
        w = t.get("week") or {}
        if not t.get("theme"):
            continue
        out[t["theme"]] = {
            "month_phase": m.get("phase"), "month_score": m.get("score"),
            "week_phase": w.get("phase"), "week_score": w.get("score"),
        }
    return out


def load_prev_trend(board_date: str) -> dict:
    """Prior full-day trend snapshot (for 09 '变化' comparison), only if its date < today."""
    if not TREND_STATE.exists() or not board_date:
        return {}
    try:
        prev = json.loads(TREND_STATE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    if not prev.get("themes"):
        return {}
    # Same board date: not a "previous" snapshot (premarket/midday share the day).
    if str(prev.get("board_date") or "") >= str(board_date):
        return {}
    return prev


def save_trend_state(board_date: str, week_trend: dict, full_day: bool = True) -> None:
    """Persist today's full-day trend snapshot for tomorrow's 09 变化 comparison."""
    if not board_date or not full_day:
        return
    snap = _trend_snapshot(week_trend)
    if not snap:
        return
    DATA.mkdir(parents=True, exist_ok=True)
    TREND_STATE.write_text(json.dumps(
        {"board_date": board_date, "themes": snap}, ensure_ascii=False, indent=1), encoding="utf-8")


def load_weekly_plan(board_date: str) -> dict:
    """Last saved weekly plan for the same ISO week (for '本周计划不改' continuity)."""
    if not WEEKLY_PLAN.exists() or not board_date:
        return {}
    try:
        plan = json.loads(WEEKLY_PLAN.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    wk = _iso_week(board_date)
    if not wk or plan.get("week") != wk:
        return {}
    return plan


def save_weekly_plan(board_date: str, body: str) -> None:
    """Persist this week's 10 周度布局 (first brief of the ISO week wins).

    A weekly plan is meant to be executed for a week; keeping the first snapshot lets the
    next day's brief see what was already decided so it does not flip direction on noise.
    """
    if not board_date or not body:
        return
    wk = _iso_week(board_date)
    if not wk:
        return
    existing = load_weekly_plan(board_date)
    if existing:
        return  # keep the first plan of the week
    m = re.search(r"(?ms)^##\s*(?:09|10)[^\n]*周度[^\n]*\n(.*?)(?=^##\s|\Z)", body)
    if not m:
        m = re.search(r"(?ms)^##\s*10[^\n]*\n(.*?)(?=^##\s|\Z)", body)
    if not m:
        return
    plan = {"week": wk, "board_date": board_date, "section": m.group(1).strip()[:2500]}
    DATA.mkdir(parents=True, exist_ok=True)
    WEEKLY_PLAN.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")


def load_prev_brief(title_date: str, session: str = "premarket", board_date: str = "") -> dict:
    """Load the most recent earlier brief summary for '上期跟踪' (any earlier session).

    A brief can only be scored once a NEWER board session has closed. The 12-21 evening
    brief and the 12-22 premarket brief both carry board_date=2026-12-21, so comparing
    them would feed 12-21's own moves back as the "next day" and invert the verdict.
    Require prev.board_date < current board_date whenever both are recorded.
    """
    if not PREV_BRIEF.exists():
        return {}
    try:
        prev = json.loads(PREV_BRIEF.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    if not prev.get("date"):
        return {}
    prev_board = str(prev.get("board_date") or "")
    if prev_board and board_date:
        if prev_board >= board_date:
            return {}
        return prev
    key = f"{prev['date']}#{prev.get('session', 'premarket')}"
    cur = f"{title_date}#{session}"
    # Order: date first, then session order prem < midday < post
    order = {"premarket": 0, "midday": 1, "postmarket": 2, "evening": 3}
    p_date, _, p_sess = key.partition("#")
    c_date, _, c_sess = cur.partition("#")
    if (p_date, order.get(p_sess, 0)) >= (c_date, order.get(c_sess, 0)):
        return {}
    return prev


def save_prev_brief(title_date: str, body: str, session: str = "premarket", board_date: str = "") -> None:
    """Persist today's call and watch items so the next session can mark them."""
    prev = {
        "date": title_date,
        "session": session,
        "board_date": board_date,
        "body": body[:12000],
        "call": (_extract_section(body, ("一句话结论",))
                 or _extract_section(body, ("今日推演", "今日定调"))),
        "mainline": _extract_section(body, ("主线博弈", "昨日主线", "主线")),
        "watch": _extract_section(body, ("全局风险", "右侧风险", "风险与证伪", "风险")) or _extract_section(body, ("今日观察", "观察")),
        "scenario": _extract_scenario(body),
    }
    DATA.mkdir(parents=True, exist_ok=True)
    PREV_BRIEF.write_text(json.dumps(prev, ensure_ascii=False, indent=1), encoding="utf-8")


def board_lookup(rows: list[dict]) -> dict[str, dict]:
    return {r["name"]: r for r in rows}


def compute_diff(today: dict, history: list[dict]) -> dict:
    """Compare today's boards with the most recent earlier snapshot."""
    prev = None
    for h in reversed(history):
        if h.get("date") and h["date"] < today["date"]:
            prev = h
            break
    if not prev:
        return {"prev_date": None}
    prev_lookup = {r["name"]: r for r in (prev.get("industries") or []) + (prev.get("concepts") or [])}

    def delta(rows: list[dict], key: str) -> dict:
        out = {}
        for r in rows:
            p = prev_lookup.get(r["name"])
            if not p:
                continue
            out[r["name"]] = {
                "pct": round(r.get("pct", 0) - p.get("pct", 0), 2),
                "main": round(r.get("main", 0) - p.get("main", 0), 2),
                "main5": round(r.get("main5", 0) - p.get("main5", 0), 2),
            }
        return out

    return {
        "prev_date": prev["date"],
        "industries": delta(today["industries"], "industries"),
        "concepts": delta(today["concepts"], "concepts"),
    }


def pick_news(items: list[dict], topics: list[str], limit: int = 3) -> list[dict]:
    if not topics:
        return []
    picked = [it for it in items if set(it.get("topics", [])) & set(topics)]
    return picked[:limit]


def dedupe_news(items: list[dict]) -> list[dict]:
    out, seen = [], set()
    for item in items:
        key = sources._news_key(item.get("text", ""))
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    out.sort(key=lambda it: it.get("time", ""), reverse=True)
    return out


def load_archived_news(since: datetime) -> list[dict]:
    if not NEWS_ARCHIVE.exists():
        return []
    out = []
    for line in NEWS_ARCHIVE.read_text(encoding="utf-8").splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        ts = item.get("time") or ""
        if not ts:
            continue
        try:
            if datetime.strptime(ts[:16], "%Y-%m-%d %H:%M").replace(tzinfo=sources.CST) < since:
                continue
        except ValueError:
            continue
        out.append(item)
    return out


def archive_news(items: list[dict], since: datetime) -> None:
    """Append new items to a JSONL archive (bounded by a 7-day window on read)."""
    if not items:
        return
    DATA.mkdir(parents=True, exist_ok=True)
    existing = load_archived_news(since - timedelta(days=7))
    seen = {sources._news_key(it.get("text", "")) for it in existing}
    with NEWS_ARCHIVE.open("a", encoding="utf-8") as fh:
        for item in items:
            key = sources._news_key(item.get("text", ""))
            if key in seen:
                continue
            seen.add(key)
            fh.write(json.dumps(item, ensure_ascii=False) + "\n")


# Individual stock names are removed from the brief: the product is sector-level only.
def sanitize_stock_names(body: str, context: dict) -> str:
    """Replace company names that leaked into the model output with sector-neutral wording."""
    names: set[str] = set()
    for row in (context.get("industries") or []) + (context.get("focus_concepts") or []):
        leader = str(row.get("leader") or "").strip()
        if leader and len(leader) >= 2:
            names.add(leader)
    for row in ((context.get("market") or {}).get("top_streaks") or []):
        nm = str(row.get("name") or "").strip()
        if nm and len(nm) >= 2:
            names.add(nm)
    # Split by '## ' sections: 05 低吸布局 allows observation stock names on purpose.
    parts = re.split(r"(?m)^(?=##\s)", body)
    cleaned = []
    for part in parts:
        is_lowbuy = (
            part.startswith(("## 05", "## 06", "## 07"))
            or "低吸布局" in part[:24] or "主线博弈" in part[:24] or "理想持仓" in part[:24]
            or "消费低吸个股池" in part[:24]
            or "低吸机会卡" in part[:24]
            or "深度阅读" in part[:24]
            or "政策窗口" in part[:24]
        )
        if is_lowbuy:
            cleaned.append(part)
            continue
        for nm in sorted(names, key=len, reverse=True):
            if nm in part:
                part = part.replace(nm, "某领涨股")
        cleaned.append(part)
    return "".join(cleaned)


SESSION_BY_SCHEDULE = {
    # UTC hour -> session (cron times are UTC: 00:45, 04:30, 07:05)
    "premarket": "premarket",
    "midday": "midday",
    "postmarket": "postmarket",
}


def is_trading_day(day: datetime) -> bool:
    """Best-effort A-share trading-day check (weekday + not a weekend)."""
    return day.weekday() < 5


def build(options: dict | None = None) -> dict:
    options = options or {}
    cfg = config.load()
    brief_time = now_cst()
    day = brief_time.strftime("%Y-%m-%d")
    errors = []
    session, title_suffix, slot, slot_cn = resolve_session(options, brief_time)
    cache = load_session_cache(day)
    last_tape = load_tape_snap(day)
    reuse = session == "intraday" and bool(
        cache.get("plans") or cache.get("week_trend") or cache.get("long_trend")
    )
    if session == "intraday":
        print(f"[build] intraday reuse={'yes' if reuse else 'no'} cache_session={cache.get('session') or '-'}", flush=True)

    # Weekend-aware window: Friday evening -> Monday morning is ~60h; on Mondays (and
    # after holidays) widen the cut-off so weekend news is not dropped.
    # Deep sessions pull more news; intraday only needs the last few hours.
    now_c = brief_time
    hours = int(cfg["news_hours"])
    if session == "intraday":
        hours = 4
    elif session == "premarket":
        hours = max(hours, 72)
    elif session == "midday":
        hours = max(hours, 36)
    elif session in ("evening", "postmarket"):
        hours = max(hours, 48)
    if now_c.weekday() == 0 and session != "intraday":
        hours = max(hours, 72)
    elif now_c.weekday() == 6 and session != "intraday":
        hours = max(hours, 48)
    since = now_c - timedelta(hours=hours)
    policy_since = now_cst() - timedelta(days=cfg.get("policy_max_age_days", 21))
    last_run = None
    if NEWS_STATE.exists():
        try:
            last_run = datetime.fromisoformat(json.loads(NEWS_STATE.read_text(encoding="utf-8"))["last_run"])
        except Exception:  # noqa: BLE001
            last_run = None
    fetch_since = min(since, last_run) if last_run else since
    if session == "intraday":
        fetch_since = since

    jobs: dict = {
        "industries": sources.fetch_industries,
        "concepts": sources.fetch_concepts,
        "indices": sources.fetch_indices,
        "market": sources.fetch_breadth_and_limits,
        # Defensive anchors (央企红利/红利低波/银行/煤炭/电力) are tracked ONLY to read
        # whether money is rotating to defense; they are never buy candidates.
        "defensive": sources.fetch_defensive_anchors,
    }
    if not options.get("no_global"):
        jobs["team"] = sources.fetch_team_volume
        # Overnight US/HK does not change during the A-share session; flashes reuse cache.
        if session != "intraday":
            jobs["global"] = sources.fetch_global_markets
    if not options.get("no_news"):
        jobs["news"] = lambda: sources.fetch_news(
            since=fetch_since, policy_since=policy_since, fast=(session == "intraday"))
    if session != "intraday":
        jobs["style"] = lambda: sources.fetch_index_pct_history(6)
    jobs["volume"] = lambda: market_volume.fetch_market_volume_tracker(
        as_of=brief_time, session=session)

    fetched = _run_jobs(jobs)
    industries = fetched.get("industries") if isinstance(fetched.get("industries"), list) else []
    concepts = fetched.get("concepts") if isinstance(fetched.get("concepts"), list) else []
    indices = fetched.get("indices") if isinstance(fetched.get("indices"), list) else []
    market = fetched.get("market") if isinstance(fetched.get("market"), dict) else {}
    news = fetched.get("news") if isinstance(fetched.get("news"), dict) else {"items": [], "errors": []}
    for key, label in (("industries", "industries"), ("concepts", "concepts"),
                       ("indices", "indices"), ("market", "market"), ("news", "news"),
                       ("global", "global"), ("team", "team volume"), ("style", "style"),
                       ("defensive", "defensive anchors"), ("volume", "volume tracker")):
        val = fetched.get(key)
        if isinstance(val, Exception):
            errors.append(f"{label}: {val}")
    if market.get("errors"):
        errors.extend(market.get("errors") or [])
    if news.get("errors"):
        errors.extend(news.get("errors") or [])

    if not industries or not concepts:
        try:
            if not industries:
                industries = sources._em_board("2")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"eastmoney industries: {exc}")
        try:
            if not concepts:
                concepts = sources._em_board("3")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"eastmoney concepts: {exc}")

    global_markets = {}
    if session == "intraday":
        global_markets = dict(cache.get("global_markets") or {})
    elif isinstance(fetched.get("global"), dict):
        global_markets = fetched.get("global") or {}
        errors.extend(global_markets.get("errors") or [])

    team_volume: dict = fetched.get("team") if isinstance(fetched.get("team"), dict) else {}
    if reuse and not team_volume and cache.get("team_volume"):
        team_volume = cache.get("team_volume") or {}
    defensive_raw: dict = fetched.get("defensive") if isinstance(fetched.get("defensive"), dict) else {}
    if session == "intraday" and cache.get("defensive_anchors"):
        defensive_raw = defensive_raw or dict(cache.get("defensive_anchors") or {})

    if not options.get("no_news"):
        archive_news(news.get("items") or [], since)
    archived = load_archived_news(since)
    merged = dedupe_news((news.get("items") or []) + archived)
    merged = [it for it in merged
              if not (it.get("source") == "中国政府网" and sources._is_older(it.get("time", ""), policy_since))]
    tagged = tag_news(merged)
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        NEWS_STATE.write_text(json.dumps({"last_run": now_cst().isoformat()}, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass

    focus_names = cfg["focus_concepts"]
    concept_lookup = board_lookup(concepts)
    focus = [concept_lookup[n] for n in focus_names if n in concept_lookup]
    missing_focus = [n for n in focus_names if n not in concept_lookup]
    consumers = consumer_boards(industries, [r for r in concepts if not is_junk_board(r["name"])])
    regionals = regional_boards(concepts)
    commodities = commodity_boards(industries, [r for r in concepts if not is_junk_board(r["name"])])
    mainline_rank = mainline_board_rows(industries, [r for r in concepts if not is_junk_board(r["name"])])
    clean_concepts = [r for r in concepts if not is_junk_board(r["name"])]
    national_team = sources.build_national_team(team_volume, global_markets)
    views = foreign_views(tagged, industries, clean_concepts)

    # Macro liquidity & defensive flow: DXY + 央企红利/红利低波/银行/煤炭/电力 vs
    # high-beta growth. Never recommends buying 红利; it is an early risk-off gate.
    def_anchors = decision.aggregate_defensive_anchors(defensive_raw)
    growth_rows = [r for r in (industries + clean_concepts) if decision.is_growth_board(r.get("name") or "")]
    def_flow = decision.defensive_flow(
        dxy=(global_markets.get("fx") or {}),
        anchors=def_anchors,
        high_beta=growth_rows,
        bonds=(global_markets.get("bonds") or {}),
    )
    if session == "intraday" and not def_anchors and cache.get("defensive_flow"):
        def_flow = dict(cache.get("defensive_flow") or def_flow)

    # Deterministic gate: in a defense rotation (资金流向防御), high-beta growth boards
    # cannot be added to; never buy the defensive ETFs themselves.
    growth_gate = bool(def_flow.get("growth_gate"))
    if growth_gate:
        for row in mainline_rank:
            if decision.is_growth_board(row.get("name") or ""):
                row["defensive_gate"] = True

    long_trend: list[dict] = []
    week_trend: dict = {}
    technicals: dict = {}
    slow_jobs: dict = {}
    if session == "intraday":
        # Flash path never recomputes weekly/monthly/long-trend; reuse morning cache.
        long_trend = list(cache.get("long_trend") or [])
        week_trend = dict(cache.get("week_trend") or {})
        technicals = dict(cache.get("technicals") or {})
    else:
        if not options.get("no_global"):
            slow_jobs["long"] = lambda: sources.fetch_long_trend(industries + concepts)
            slow_jobs["week"] = lambda: sources.week_month_trend(industries + concepts)
        if not options.get("no_tech"):
            slow_jobs["tech"] = lambda: tech.attach_technicals(
                industries, clean_concepts, focus=focus, consumers=consumers,
                commodities=commodities, limit=56)
        slow = _run_jobs(slow_jobs)
        if isinstance(slow.get("long"), list):
            long_trend = slow["long"]
        elif isinstance(slow.get("long"), Exception):
            errors.append(f"long trend: {slow['long']}")
        if isinstance(slow.get("week"), dict):
            week_trend = slow["week"]
        elif isinstance(slow.get("week"), Exception):
            errors.append(f"week trend: {slow['week']}")
        if isinstance(slow.get("tech"), dict):
            technicals = slow["tech"]
        elif isinstance(slow.get("tech"), Exception):
            errors.append(f"tech: {slow['tech']}")

    history = load_history()

    style_hist = {}
    if session == "intraday":
        indices_style = dict(cache.get("indices_style") or {})
    else:
        if isinstance(fetched.get("style"), dict):
            style_hist = fetched.get("style") or {}
        indices_style = {}
        today_pct = {i["name"]: i.get("pct") for i in indices}
        for name, pcts in style_hist.items():
            if pcts:
                indices_style[name] = {
                    "pct_today": today_pct.get(name),
                    "pct_5d": round(sum(pcts[-5:]), 2) if len(pcts) >= 5 else round(sum(pcts), 2),
                    "recent_daily_pct": pcts[-5:],
                }

    # The email opens at 08:00 the next morning. Board data always reflects the last closed
    # session, so derive that date from the data instead of assuming it is "today".
    board_date = derive_board_date(indices, market.get("date"), history)
    # Key snapshots by the data date (last closed session), not the run date: the 08:45
    # premarket run still holds yesterday's close and must diff against the day before.
    snapshot_date = board_date or day
    today = {
        "date": snapshot_date,
        "generated": now_cst().strftime("%Y-%m-%d %H:%M"),
        "industries": [{k: r[k] for k in ("name", "pct", "pct5", "pct20", "main5", "main", "main20", "up", "total", "leader", "leader_pct", "turnover") if k in r} for r in industries],
        "concepts": [{k: r[k] for k in ("name", "pct", "pct5", "pct20", "main", "main5", "main20", "up", "total", "leader", "leader_pct", "turnover") if k in r}
                     for r in clean_concepts],
        "indices": [{k: r[k] for k in ("name", "price", "pct", "amount")} for r in indices],
        "market": {k: market.get(k) for k in (
            "up", "down", "flat", "zt", "dt", "height", "top_streaks", "date",
            "zt_by_industry", "promotion", "yesterday_premium", "yesterday_limit_up_n",
            "yesterday_red_rate", "yesterday_limit_up_rate")},
    }
    diff = compute_diff(today, history)

    # Total two-market turnover and its change vs the previous snapshot.
    def total_amount(day_indices: list[dict]) -> float | None:
        vals = [i["amount"] for i in day_indices if i.get("name") in ("上证指数", "深证成指") and i.get("amount")]
        return sum(vals) if len(vals) == 2 else None
    amt_today = total_amount(today["indices"])
    amt_prev = None
    for h in reversed(history):
        if h.get("date", "") < board_date:
            amt_prev = total_amount(h.get("indices") or [])
            break
    amount_change = None
    if amt_today and amt_prev:
        amount_change = {
            "today_yi": round(amt_today / 1e8),
            "prev_yi": round(amt_prev / 1e8),
            "change_pct": round((amt_today / amt_prev - 1) * 100, 1),
        }
    volume_tracker: dict = {}
    raw_volume = fetched.get("volume")
    if isinstance(raw_volume, dict):
        volume_tracker = raw_volume
        sh_pct = next((i.get("pct") for i in indices if i.get("name") == "上证指数"), None)
        if volume_tracker.get("ok") and sh_pct is not None:
            volume_tracker["index_pct"] = sh_pct
            volume_tracker["label"] = market_volume._tape_label(
                volume_tracker.get("delta_pct"), sh_pct, volume_tracker.get("accel_label") or "")
        if volume_tracker.get("ok"):
            # Same-time comparison replaces the old half-day vs full-day amount_change.
            amount_change = {
                "today_yi": volume_tracker.get("actual_yi"),
                "prev_yi": volume_tracker.get("prev_same_time_yi") or volume_tracker.get("prev_full_yi"),
                "change_pct": volume_tracker.get("delta_pct"),
                "same_time": True,
                "projected_full_yi": volume_tracker.get("projected_full_yi"),
                "accel_label": volume_tracker.get("accel_label"),
            }
    elif isinstance(raw_volume, Exception):
        errors.append(f"volume tracker: {raw_volume}")

    # Representative ETF anchors for low-buy boards (tradable price levels for 06).
    # Intraday flashes reuse the morning candidate pools; live board quotes still refresh.
    lowbuy_etfs: dict[str, dict] = {}
    lowbuy_stocks: dict[str, list[dict]] = {}
    mainline_stocks: dict[str, list[dict]] = {}
    stock_techs: dict[str, dict] = {}
    consumer_stocks: dict[str, list[dict]] = {}
    if session == "intraday":
        lowbuy_etfs = dict(cache.get("lowbuy_etfs") or {})
        lowbuy_stocks = dict(cache.get("lowbuy_stocks") or {})
        mainline_stocks = dict(cache.get("mainline_stocks") or {})
        stock_techs = dict(cache.get("stock_techs") or {})
        consumer_stocks = dict(cache.get("consumer_stocks") or {})
    else:
        try:
            def _lb_artifact(r: dict) -> bool:
                t = r.get("turnover") or 0
                return (r.get("main20") or 0) > 0 and t > 0 and (r.get("main20") or 0) / t > 1.5

            def _confirmed_reversal(r: dict) -> bool:
                m5 = r.get("main5") or 0
                pct = r.get("pct") or 0
                up, total = r.get("up") or 0, r.get("total") or 0
                return m5 > 0 or pct >= 0 or (total > 0 and up / total >= 0.5)

            # Low-buy candidate pool: pullback (20d inflow positive) + confirmed
            # bottom reversal (today strong inflow with price/breadth confirmation).
            # Defensive boards (银行/煤炭/电力/红利) are excluded: tracked only as
            # risk-off anchors, never as buy candidates.
            prelim_lb: list[tuple[float, str]] = []
            for r in industries + focus + consumers:
                nm = r.get("name") or ""
                if not nm or decision.is_defensive_board(nm) or not decision.is_lowbuy_theme(nm):
                    continue
                if _lb_artifact(r) or single_leader_warning(industries + clean_concepts, nm):
                    continue
                pullback = (r.get("main20") or 0) > 0 and (r.get("pct5") or 0) <= 6
                reversal = ((r.get("main") or 0) >= 10 and (r.get("pct5") or 0) <= 12
                            and _confirmed_reversal(r))
                if decision.growth_gate_blocks(nm) and def_flow.get("growth_gate"):
                    continue
                if pullback or reversal:
                    score = (r.get("main20") or 0) + (r.get("main") or 0) * 2
                    prelim_lb.append((score, nm))
            prelim_lb.sort(key=lambda kv: -kv[0])
            board_names = []
            for _, nm in prelim_lb:
                if len(board_names) >= 10:
                    break
                if nm and nm not in board_names:
                    board_names.append(nm)
            # ETF price anchors are no longer fetched: they wasted tokens and
            # pushed the brief into fake precision. Keep board names only.
            lowbuy_etfs = {}
        except Exception as exc:  # noqa: BLE001
            errors.append(f"lowbuy_pool: {exc}")

        try:
            prelim = [r for r in industries + focus + consumers
                      if (r.get("main20") or 0) > 0 and (r.get("pct5") or 0) <= 6
                      and not _lb_artifact(r)
                      and decision.is_lowbuy_theme(r.get("name") or "")
                      and not single_leader_warning(industries + clean_concepts, r.get("name") or "")]
            prelim.sort(key=lambda r: -(r.get("main20") or 0))
            seen_lb = set()
            names_lb: list[str] = []
            for r in prelim[:8]:
                nm = r.get("name")
                if not nm or nm in seen_lb:
                    continue
                seen_lb.add(nm)
                names_lb.append(nm)
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, max(1, len(names_lb)))) as ex:
                for nm, cons in zip(names_lb, ex.map(lambda n: tech.fetch_board_constituents(n, limit=10), names_lb)):
                    cons = filter_mainboard_stocks(cons)
                    if cons:
                        lowbuy_stocks[nm] = cons
        except Exception as exc:  # noqa: BLE001
            errors.append(f"constituents: {exc}")

        try:
            eligible_names = [r["name"] for r in mainline_rank if r.get("eligible")]
            scored = []
            for r in industries + clean_concepts:
                nm = r.get("name") or ""
                if nm in eligible_names:
                    scored.append((1000 + (r.get("pct") or 0) * 2 + (r.get("main") or 0) / 5, r))
            for r in industries + [x for x in clean_concepts if any(k in x["name"] for k in ("软件", "AI", "传媒", "游戏", "存储", "半导体", "光模块", "通信设备", "算力", "元件", "消费电子", "机器人", "电池", "光伏", "汽车零部件"))][:120]:
                pct = r.get("pct") or 0
                main = r.get("main") or 0
                if pct > 1.2 or main > 8:
                    scored.append((pct * 2 + main / 5, r))
            scored.sort(key=lambda kv: -kv[0])
            seen_ml: set[str] = set()
            names_ml: list[str] = []
            for _, r in scored[:4]:
                nm = r.get("name")
                if not nm or nm in seen_ml:
                    continue
                seen_ml.add(nm)
                names_ml.append(nm)
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, max(1, len(names_ml)))) as ex:
                for nm, cons in zip(names_ml, ex.map(lambda n: tech.fetch_board_constituents(n, limit=12), names_ml)):
                    cons = filter_mainboard_stocks(cons)
                    if cons:
                        mainline_stocks[nm] = cons
        except Exception as exc:  # noqa: BLE001
            errors.append(f"mainline stocks: {exc}")

        try:
            def _confirmed_reversal(r: dict) -> bool:
                m5 = r.get("main5") or 0
                pct = r.get("pct") or 0
                up, total = r.get("up") or 0, r.get("total") or 0
                return m5 > 0 or pct >= 0 or (total > 0 and up / total >= 0.5)

            def _artifact(r: dict) -> bool:
                t = r.get("turnover") or 0
                return (r.get("main20") or 0) > 0 and t > 0 and (r.get("main20") or 0) / t > 1.5

            prelim2 = [r for r in industries + focus + consumers
                       if (((r.get("main20") or 0) > 0 and (r.get("pct5") or 0) <= 6)
                           or ((r.get("main") or 0) >= 10 and (r.get("pct5") or 0) <= 12 and _confirmed_reversal(r)))
                       and not _artifact(r)
                       and decision.is_lowbuy_theme(r.get("name") or "")
                       and not single_leader_warning(industries + clean_concepts, r.get("name") or "")]
            prelim2.sort(key=lambda r: -((r.get("main20") or 0) + (r.get("main") or 0) * 2))
            seen_lb2 = set(lowbuy_stocks.keys())
            names_lb2: list[str] = []
            for r in prelim2[:8]:
                nm = r.get("name")
                if not nm or nm in seen_lb2:
                    continue
                seen_lb2.add(nm)
                names_lb2.append(nm)
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, max(1, len(names_lb2)))) as ex:
                for nm, cons in zip(names_lb2, ex.map(lambda n: tech.fetch_board_constituents(n, limit=10), names_lb2)):
                    cons = filter_mainboard_stocks(cons)
                    if cons:
                        lowbuy_stocks[nm] = cons
        except Exception as exc:  # noqa: BLE001
            errors.append(f"lowbuy constituents: {exc}")

        try:
            codes = []
            for rows in list(mainline_stocks.values()) + list(lowbuy_stocks.values()):
                for s in rows[:8]:
                    c = str(s.get("code") or "")
                    if c and c not in codes:
                        codes.append(c)
            if codes:
                stock_techs = sources.fetch_stock_technicals(codes[:60])
        except Exception as exc:  # noqa: BLE001
            errors.append(f"stock tech: {exc}")

        # Dedicated consumer low-buy pool: granular consumer boards often have no ETF,
        # so 06 must be able to write stock-level trigger/stop levels.
        consumer_stocks: dict[str, list[dict]] = {}
        try:
            consumer_stocks, extra_techs = _build_consumer_stock_pool(
                consumers, lowbuy_etfs, industries + clean_concepts)
            if extra_techs:
                stock_techs.update(extra_techs)
            for nm, rows in consumer_stocks.items():
                if nm not in lowbuy_stocks:
                    lowbuy_stocks[nm] = rows
        except Exception as exc:  # noqa: BLE001
            errors.append(f"consumer stocks: {exc}")
            consumer_stocks = {}

    # Money-flow signals: sustained accumulation vs one-day spike, and price/money divergence.
    def classify_flow(r: dict) -> str:
        main, m5, m20 = r.get("main") or 0, r.get("main5") or 0, r.get("main20") or 0
        pct5 = r.get("pct5") or 0
        if main > 0 and m5 > 0 and m20 > 0:
            return "持续净流入"
        if main > 0 and m20 < 0:
            return "单日试探（20日为负）"
        if main > 0 and m5 > 0 and m20 <= 0:
            return "5日回补（20日仍负）"
        if main < 0 and m20 > 0:
            return "高位兑现"
        if main < 0 and m5 < 0 and m20 < 0:
            return "持续流出"
        if pct5 > 8 and main < 0:
            return "价涨钱走（拥挤）"
        return "中性"

    flow_rows = []
    flow_artifacts = []
    for r in industries + clean_concepts:
        label = classify_flow(r)
        # 单个板块的 20日主力 远大于它的日成交额（如个护用品 50亿 vs 11亿，一只股票贡献）
        # 且当天价格/家数不确认 → 标成"单票资金"，不列进持续净流入、不进低吸。
        turnover = r.get("turnover") or 0
        if (r.get("main20") or 0) > 0 and turnover > 0 and (r.get("main20") or 0) / turnover > 1.5:
            flow_artifacts.append({
                "name": r["name"], "main20": r.get("main20"), "turnover": turnover,
                "pct": r.get("pct"), "up": r.get("up"), "total": r.get("total"),
                "note": "20日主力远超日成交额，疑似单票主导，不算板块承接",
            })
            continue
        if label == "中性":
            continue
        flow_rows.append({
            "name": r["name"], "type": label,
            "pct": r.get("pct"), "pct5": r.get("pct5"),
            "main": r.get("main"), "main5": r.get("main5"), "main20": r.get("main20"),
            "up": r.get("up"), "total": r.get("total"),
        })
    flow_signals = {
        "sustained_in": [x for x in flow_rows if x["type"] == "持续净流入"][:8],
        "probe": [x for x in flow_rows if x["type"] in ("单日试探（20日为负）", "5日回补（20日仍负）")][:8],
        "distribute": [x for x in flow_rows if x["type"] == "高位兑现"][:8],
        "crowded": [x for x in flow_rows if x["type"] == "价涨钱走（拥挤）"][:6],
        "artifacts": flow_artifacts[:8],
    }

    title_date = brief_time.strftime("%Y-%m-%d")
    regime = market_regime(market, indices)
    data_quality = assess_data_quality(market, industries=industries, concepts=clean_concepts,
                                       indices=indices, news=tagged)

    # Personal holdings are intentionally not part of this brief: no user watchlist
    # is loaded, evaluated, or injected. Only market-wide data and the objective
    # paper portfolio (portfolio.py) are tracked here.

    # Persistent model-follow paper portfolio: carry holdings, execute pending
    # conditional orders, valuate, and (premarket/midday only) place at most one
    # new buy order. The ledger is deterministic; the LLM may only explain it.
    port_state: dict = {}
    port_stats: dict = {}
    port_section_text = ""
    try:
        port_state = portfolio.load_state()
        action_date = title_date if session == "premarket" else snapshot_date
        portfolio.prune_actions(port_state, action_date)
        follow_codes = [h.get("code") for h in port_state.get("holdings", [])] + \
                       [o.get("code") for o in port_state.get("pending", [])]
        quotes = sources.fetch_etf_quotes(follow_codes) if follow_codes else {}
        port_quotes = dict(quotes)
        if session != "premarket":
            portfolio.execute_for_session(port_state, port_quotes, session, snapshot_date, title_date, regime)
        portfolio.valuate(port_state, port_quotes, date=snapshot_date or title_date)
        if session in ("premarket", "midday"):
            portfolio.generate_orders(port_state, {
                "lowbuy_etfs": lowbuy_etfs,
                "market_regime": regime,
                "mainline_rank": mainline_rank,
                "lead_radar": lead_signal_radar(tagged, industries, clean_concepts),
                "defensive_flow": def_flow,
            }, session, title_date)
            # refresh quotes for any newly added conditional code
            new_codes = [o.get("code") for o in port_state.get("pending", []) if o.get("side") == "buy"]
            if new_codes:
                port_quotes.update({k: v for k, v in sources.fetch_etf_quotes(new_codes).items() if k not in port_quotes})
            portfolio.valuate(port_state, port_quotes, date=snapshot_date or title_date)
        hs300 = next((i.get("pct") for i in indices if i.get("name") == "沪深300"), None)
        if session in ("premarket", "midday", "evening", "postmarket"):
            portfolio.record_benchmark(port_state, hs300, snapshot_date)
        portfolio.snapshot_history(port_state, session, snapshot_date, hs300)
        portfolio.save_state(port_state)
        port_stats = portfolio.stats()
    except Exception as exc:  # noqa: BLE001
        errors.append(f"portfolio: {exc}")

    # Keep a half-day flag only when the minute tracker is missing.
    if amount_change and session in ("midday", "intraday") and not (volume_tracker or {}).get("ok"):
        amount_change["half_day"] = True
    linkage = theme_linkage(industries, clean_concepts)
    tariff = tariff_radar(tagged, industries, clean_concepts, global_markets)
    radar = lead_signal_radar(tagged, industries, clean_concepts)
    if tariff.get("active"):
        for hit in tariff.get("hits") or []:
            radar.insert(0, {
                "text": hit.get("text"), "time": hit.get("time"), "source": hit.get("source"),
                "score": 8, "kind": "关税/关键矿产",
                "boards": [x.get("name") for x in ((tariff.get("boards") or {}).get("leaders") or [])],
                "priced_in": tariff.get("state") == "已抢跑",
                "rumored": False,
            })
        radar = radar[:16]
    shock = overseas_policy_shock(tagged, industries, clean_concepts)
    if tariff.get("active"):
        shock = dict(shock or {})
        shock["tariff"] = {"state": tariff.get("state"), "hits": tariff.get("hits"),
                           "comex_copper": tariff.get("comex_copper")}
        shock["active"] = True
    # 晚上提前生成（>18:00）视为明早盘前，日期用次日
    if session == "premarket" and brief_time.hour >= 18:
        title_date = (brief_time + timedelta(days=1)).strftime("%Y-%m-%d")

    try:
        save_halfday_snap(title_date or snapshot_date, session, today)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"halfday snap: {exc}")
    # Score premarket against this morning, midday against this afternoon.
    retro_ctx: dict = {}
    try:
        allow_eval = session not in ("intraday",)
        retro_ctx = retro.build_retro(
            DATA, snapshot_date, today, history, evaluate=allow_eval,
            session=session, halfday=load_halfday_snaps(), title_date=title_date,
        )
    except Exception as exc:  # noqa: BLE001
        errors.append(f"retro: {exc}")
    context = {
        "date": title_date,
        "session": session,
        "session_cn": title_suffix,
        "slot": slot,
        "slot_cn": slot_cn,
        "brief_time": brief_time.strftime("%Y-%m-%d %H:%M"),
        "board_date": board_date,
        "generated": today["generated"],
        "is_premarket": session == "premarket",
        "generated_evening": brief_time.hour >= 18,
        "indices": today["indices"],
        "indices_style": indices_style,
        "amount_change": amount_change,
        "volume_tracker": volume_tracker,
        "market": today["market"],
        "industries": industries,
        "focus_concepts": focus,
        "consumer_boards": consumers,
        "regional_boards": regionals,
        "commodity_boards": commodities,
        "mainline_rank": mainline_rank,
        "all_concepts": clean_concepts,
        "news": tagged,
        "diff": diff,
        "missing_focus": missing_focus,
        "technicals": technicals,
        "flow_signals": flow_signals,
        "lowbuy_stocks": lowbuy_stocks,
        "lowbuy_etfs": {},
        "lowbuy_queue": lowbuy_queue.seed_from_context({
            "industries": industries,
            "focus_concepts": focus,
            "consumer_boards": consumers,
            "lowbuy_candidates": [],
        }, [x for x in lowbuy_queue.load_queue(DATA) if decision.is_lowbuy_theme(str(x.get("board") or ""))]),
        "consumer_stocks": consumer_stocks,
        "mainline_stocks": mainline_stocks,
        "stock_techs": stock_techs,
        "global_markets": global_markets,
        "team_volume": team_volume,
        "national_team": national_team,
        "foreign_views": views,
        "long_trend": long_trend,
        "week_trend": week_trend,
        "prev_trend": load_prev_trend(snapshot_date),
        "market_regime": regime,
        "data_quality": data_quality,
        "defensive_flow": def_flow,
        "defensive_anchors": def_anchors,
        "overseas_policy_shock": shock,
        "lead_radar": radar,
        "theme_linkage": linkage,
        "tariff_radar": tariff,
        "policy_watch": policy_watch.build_policy_watch(tagged),
        "single_leader_warnings": [w for w in (
            single_leader_warning(industries + clean_concepts, r["name"])
            for r in (mainline_rank + commodities + consumers)
        ) if w],
        "prev_brief": load_prev_brief(title_date, session, board_date=snapshot_date),
        "weekly_plan": load_weekly_plan(snapshot_date) or (cache.get("weekly_plan") or {}),
        "portfolio": portfolio.summary_for_llm(port_state) if port_state else {},
        "portfolio_stats": port_stats,
        "portfolio_actions": portfolio.action_lines(port_state, session) if port_state else [],
        "retro": retro_ctx,
        "errors": errors,
    }
    context["lowbuy_candidates"] = llm._lowbuy_candidates(
        (context.get("industries") or []) + (context.get("focus_concepts") or [])
        + (context.get("all_concepts") or []) + (context.get("consumer_boards") or []),
        regime=context.get("market_regime"),
    )
    context["lowbuy_queue"] = lowbuy_queue.seed_from_context(context, lowbuy_queue.load_queue(DATA))
    context["lowbuy_research"] = lowbuy_research.build_lowbuy_research(context, DATA)
    context.update({
        "history_days": len(history),
        "morning_plan": pick_baseline_plan(cache, slot) if session == "intraday" else {},
        "last_tape": last_tape if session == "intraday" else {},
        "cache_hit": bool(reuse),
        "news_hours": hours,
    })

    mode = options.get("mode") or "auto"
    use_llm = bool(cfg["api_key"]) and not options.get("no_llm")
    if mode == "template" or not use_llm:
        body = llm.template_report(context)
        llm_used = False
    else:
        try:
            body = llm.call_llm(context, cfg)
            llm_used = True
        except Exception as exc:  # noqa: BLE001
            errors.append(f"llm: {exc}")
            body = llm.template_report(context)
            llm_used = False

    # Board names are bolded on purpose; only cap runaway bold usage (safety net).
    # Safety net only: prompt asks for bold board names + 3 key judgments (~10-15 spans).
    body = sanitize_stock_names(body.strip(), context)
    if session != "intraday":
        # Intraday flash is a short 5-block note, not the 10-section brief: do NOT
        # reorder/normalize sections or overwrite last_brief / predictions with it.
        body = llm.reorder_sections(body)
        body = llm.inject_data_quality(body, context)
        if session in ("evening", "postmarket"):
            body = llm.enforce_evening_review(body)
        body = llm.inject_volume_tracker(body, context)
    if session != "intraday":
        body = llm.inject_policy_watch(body, context)
        body = llm.inject_lowbuy_research(body, context)
        body = llm.strip_layout_noise(body)
        body = llm.strip_exact_prices(body)
    # Protect **利好**/**利空** markers (they drive red/green coloring) before capping bold spans.
    body = re.sub(r"\*\*(利好|利空)\*\*", r"__SENT_\1__", body)
    body = llm.limit_bold(body, max_bold=40)
    body = body.replace("__SENT_利好__", "**利好**").replace("__SENT_利空__", "**利空**")
    if session != "intraday":
        body = llm.drop_ideal_and_renumber(body)
    if session in ("evening", "postmarket"):
        body = llm.enforce_evening_review(body)
    report = body + "\n"
    tape = make_tape_snap(day, session, slot, indices, industries, market)
    try:
        save_tape_snap(tape)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"tape snap: {exc}")
    # Persist and update the continuous paper portfolio after the session report.
    if session != "intraday" and port_state:
        try:
            portfolio.snapshot_history(port_state, session, snapshot_date,
                                       next((i.get("pct") for i in indices if i.get("name") == "沪深300"), None))
            portfolio.save_state(port_state)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"portfolio save: {exc}")
    if session != "intraday":
        save_prev_brief(title_date, body, session, board_date=snapshot_date)
        try:
            lowbuy_queue.update_queue(DATA, context, body)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"lowbuy queue: {exc}")
        # First brief of the ISO week saves the 10 周度布局 so later days inherit the plan.
        try:
            save_weekly_plan(snapshot_date, body)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"weekly plan: {exc}")
        try:
            save_session_cache(day, session, {
                "plan": extract_plan(body, session),
                "long_trend": long_trend,
                "week_trend": week_trend,
                "weekly_plan": load_weekly_plan(snapshot_date),
                "technicals": technicals,
                "global_markets": global_markets,
                "team_volume": team_volume,
                "national_team": national_team,
                "foreign_views": views,
                "defensive_anchors": defensive_raw,
                "defensive_flow": def_flow,
                "data_quality": data_quality,
                "portfolio": portfolio.summary_for_llm(port_state) if port_state else {},
                "portfolio_stats": port_stats,
                "indices_style": indices_style,
                "lowbuy_etfs": lowbuy_etfs,
                "lowbuy_stocks": lowbuy_stocks,
                "mainline_stocks": mainline_stocks,
                "stock_techs": stock_techs,
                "consumer_stocks": consumer_stocks,
                "theme_linkage": linkage,
                "tariff_radar": tariff,
            })
        except Exception as exc:  # noqa: BLE001
            errors.append(f"session cache: {exc}")
        # Archive structured calls so the next closed session can score them against reality.
        # Save in template mode too (fallback builds structured calls from context), otherwise
        # a model outage breaks the retro loop and leaves predictions empty.
        try:
            retro.save_prediction(DATA, title_date, session, snapshot_date, body, context)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"retro save: {exc}")
    # Only a full-day snapshot should become the "previous" trend baseline for 09.
    try:
        save_trend_state(snapshot_date, week_trend, full_day=(session not in ("midday", "intraday")))
    except Exception as exc:  # noqa: BLE001
        errors.append(f"trend state: {exc}")
    # Persist the distilled lesson so future runs inherit the self-improvement memo.
    lesson = (context.get("retro_lesson") or {}).get("lesson") if isinstance(context.get("retro_lesson"), dict) else ""
    if lesson:
        try:
            retro.save_lesson(DATA, snapshot_date, lesson)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"retro lesson: {exc}")
    if errors:
        # Keep only short labels in the report: raw URLs / curl lines would turn into stray links.
        labels = []
        for e in errors:
            label = str(e).split(":", 1)[0].strip() or "data"
            if re.fullmatch(r"[A-Za-z_\- ]{1,24}", label):
                labels.append(label)
        report += "\n---\n数据缺口：" + ("、".join(dict.fromkeys(labels)) if labels else "部分数据缺失") + "\n"

    REPORTS.mkdir(parents=True, exist_ok=True)
    suffix = title_suffix if title_suffix != "盘前" else ""
    if session == "intraday" and slot_cn:
        suffix = f"盘中{slot_cn.replace(':', '')}"
    out_name = f"sector_brief_{title_date}{('_' + suffix) if suffix else ''}.md"
    out_path = REPORTS / out_name
    out_path.write_text(report, encoding="utf-8")
    # Only a full-day snapshot should enter history: a midday run holds half-day prices
    # and turnover and would corrupt next day's comparisons. Premarket may fill a gap
    # when yesterday's close run was missed, but never overwrite it.
    has_snapshot = any(h.get("date") == snapshot_date for h in history)
    if session in ("postmarket", "evening") or (session == "premarket" and not has_snapshot):
        save_history(history, today)

    return {
        "date": title_date,
        "session": session,
        "session_cn": title_suffix,
        "board_date": board_date,
        "path": str(out_path),
        "report": report,
        "llm_used": llm_used,
        "volume_tracker": volume_tracker,
        "errors": errors,
        "cfg": cfg,
        "stats": {
            "industries": len(industries),
            "concepts": len(concepts),
            "focus_concepts": len(focus),
            "news": len(tagged),
        },
    }
