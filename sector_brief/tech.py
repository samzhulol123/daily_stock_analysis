"""Technical-analysis layer for the sector brief.

Fetches daily OHLCV for the focus boards (tech + consumer only) from THS (10jqka)
published board indices, then computes MA20/MA60, Bollinger(20, 2), 20-day drawdown,
volume ratio and a few support/pressure levels. Results are merged into the prompt
context so the model can talk technicals instead of only news/money flow.
"""
from __future__ import annotations

import concurrent.futures
import json
import re
import subprocess
import time
from datetime import datetime

import sources

CURL = sources.CURL
UA = sources.UA
_CURL_EXTRA = sources._CURL_EXTRA

# Board names used in the brief (Tencent naming) -> THS industry / concept names.
# Filled by config: TECH_INDUSTRY_MAP / TECH_CONCEPT_MAP / CONSUMER_* below.
THS_INDUSTRY = {
    # 科技线（含元件、医药、商业航天/军工电子）
    "半导体": "半导体", "消费电子": "消费电子", "元件": "元件", "光学光电子": "光学光电子",
    "通信设备": "通信设备", "软件开发": "软件开发", "计算机设备": "计算机设备", "IT服务Ⅱ": "IT服务",
    "自动化设备": "自动化设备", "电机Ⅱ": "电机", "游戏Ⅱ": "游戏", "其他电子Ⅱ": "其他电子",
    "电子化学品Ⅱ": "电子化学品", "通信服务": "通信服务", "军工电子Ⅱ": "军工电子",
    "航天装备Ⅱ": "军工装备", "航空装备Ⅱ": "军工装备", "电池": "电池", "光伏设备": "光伏设备",
    "风电设备": "风电设备", "医疗服务": "医疗服务", "化学制药": "化学制药", "生物制品": "生物制品",
    "医疗器械": "医疗器械", "中药Ⅱ": "中药", "医药商业": "医药商业",
    # 消费线
    "白酒Ⅱ": "白酒", "白色家电": "白色家电", "饮料乳品": "饮料制造", "食品加工": "食品加工制造",
    "旅游及景区": "旅游及酒店", "家居用品": "家居用品", "纺织制造": "纺织制造", "服装家纺": "服装家纺",
    "化妆品": "美容护理", "小家电": "小家电", "厨卫电器": "厨卫电器", "黑色家电": "黑色家电",
    "互联网电商": "互联网电商", "一般零售": "零售", "教育": "教育", "影视院线": "影视院线",
    "文化传媒": "文化传媒", "汽车零部件": "汽车零部件", "汽车整车": "汽车整车",
    "非白酒": "饮料制造", "调味发酵品Ⅱ": "食品加工制造", "休闲食品": "食品加工制造",
    "酒店餐饮": "旅游及酒店", "个护用品": "美容护理", "文娱用品": "家居用品", "渔业": "养殖业",
    "数字媒体": "文化传媒", "广告营销": "文化传媒", "出版": "文化传媒", "电视广播Ⅱ": "文化传媒",
    # 大宗与资源线（08 大宗与资源）
    "煤炭开采": "煤炭开采加工", "焦炭Ⅱ": "煤炭开采加工", "贵金属": "贵金属", "黄金概念": "贵金属",
    "工业金属": "工业金属", "小金属": "小金属", "能源金属": "能源金属", "稀土永磁": "金属新材料",
    "化学原料": "化学原料", "化学制品": "化学制品", "化学纤维": "化学纤维", "炼化及贸易": "石油加工贸易",
    "油服工程": "油气开采及服务", "航运港口": "港口航运", "燃气Ⅱ": "燃气", "电力": "电力",
    "电池": "电池", "光伏设备": "光伏设备",
}

# Concept names: THS concept board names (must match stock_board_concept_name_ths exactly).
THS_CONCEPT = {
    # 科技线（仅保留同花顺真实存在且语义一致的板块，其余标技术面缺失）
    "人形机器人": "人形机器人", "机器人概念": "机器人概念", "人工智能": "人工智能", "AI应用": "AI应用",
    "AI眼镜": "AI眼镜", "AI手机": "AI手机", "AI智能体": "AI智能体", "AIPC": "AI PC",
    "存储芯片": "存储芯片", "长鑫存储": "存储芯片", "高带宽存储器HBM": "存储芯片", "存储器": "存储芯片",
    "共封装光学(CPO)": "共封装光学(CPO)", "东数西算(算力)": "东数西算(算力)", "算力租赁": "算力租赁",
    "液冷服务器": "液冷服务器", "数据中心(AIDC)": "数据中心(AIDC)", "数据中心": "数据中心(AIDC)",
    "芯片概念": "芯片概念", "第三代半导体": "第三代半导体", "光刻机": "光刻机", "光刻胶": "光刻胶",
    "先进封装(Chiplet)": "先进封装", "固态电池": "固态电池", "锂电池概念": "锂电池概念",
    "光伏概念": "光伏概念", "创新药": "创新药", "军工": "军工", "低空经济": "低空经济",
    "商业航天": "商业航天", "卫星互联网": "卫星导航", "消费电子概念": "消费电子概念",
    "消费电子产业": "消费电子概念", "AI算力芯片": "芯片概念", "华为算力": "华为算力",
    "网络安全": "网络安全", "信创": "信创", "国产软件": "国产软件",
    "液冷概念": "液冷服务器", "机器人执行器概念": "机器人概念", "半导体设备概念": "光刻机",
    "半导体材料概念": "光刻胶", "DeepSeek概念": "DeepSeek概念", "网络游戏": "网络游戏",
    "AIGC": "人工智能", "DeepSeek概念股": "人工智能",
    # 消费线（同花顺概念板块；无对应板块的消费名称由行业板块覆盖或标缺失）
    "白酒概念": "白酒概念", "啤酒概念": "啤酒概念", "乳业": "乳业", "旅游概念": "旅游概念",
    "在线旅游": "旅游概念", "免税店概念": "免税店", "预制菜": "预制菜", "宠物经济": "宠物经济",
    "体育产业": "体育产业", "养老概念": "养老概念", "智能家居": "智能家居",
    "电商概念": "跨境电商", "教育信息化": "在线教育", "汽车零部件概念": "新能源汽车",
}

_CACHE: dict[str, tuple[float, str]] = {}
_THS_CODE_CACHE: dict[str, dict[str, str]] = {}


def _get(url: str, timeout: int = 15) -> str:
    cmd = [CURL, "-sS", "--compressed", *_CURL_EXTRA, "-m", str(timeout), "-A", UA, url]
    proc = subprocess.run(cmd, capture_output=True, timeout=timeout + 10)
    if proc.returncode != 0 or not proc.stdout.strip():
        raise sources.FetchError((proc.stderr.decode("utf-8", "replace")[:160] or "curl failed") + f" <- {url[:80]}")
    return proc.stdout.decode("utf-8", "replace")


def _ths_codes(kind: str) -> dict[str, str]:
    """name -> THS board code (industry 88xxxx or concept 30xxxx). Cached per process."""
    if kind in _THS_CODE_CACHE:
        return _THS_CODE_CACHE[kind]
    try:
        import akshare as ak
    except Exception:  # noqa: BLE001
        _THS_CODE_CACHE[kind] = {}
        return {}
    try:
        df = ak.stock_board_industry_name_ths() if kind == "industry" else ak.stock_board_concept_name_ths()
        out = {str(r["name"]): str(r["code"]) for _, r in df.iterrows()}
    except Exception:  # noqa: BLE001
        out = {}
    _THS_CODE_CACHE[kind] = out
    return out


def _concept_inner_code(ths_concept_code: str) -> str | None:
    """THS website concept code (30xxxx) -> line API code (885xxx); resolved once per code."""
    cache_key = f"inner:{ths_concept_code}"
    hit = _CACHE.get(cache_key)
    if hit:
        return hit[1] or None
    try:
        html = _get(f"https://q.10jqka.com.cn/gn/detail/code/{ths_concept_code}")
        m = re.search(r'id=["\']clid["\'][^>]*value=["\'](\d+)["\']', html) or \
            re.search(r'value=["\'](\d+)["\'][^>]*id=["\']clid["\']', html)
        inner = m.group(1) if m else ""
    except Exception:  # noqa: BLE001
        inner = ""
    _CACHE[cache_key] = (time.time(), inner)
    return inner or None


def _today_bar(ths_code: str) -> dict | None:
    """Today's OHLCV row from THS today.js (the yearly file lags by one session).

    Fields: 1=date(YYYYMMDD), 7/8/9 = open/high/low, 11 = last price, 13 = volume,
    19 = amount. A same-day close is not published in the yearly file until later.
    """
    try:
        raw = _get(f"https://d.10jqka.com.cn/v4/line/bk_{ths_code}/01/today.js")
    except Exception:  # noqa: BLE001
        return None
    m = re.search(r'"1"\s*:\s*"(\d{8})"', raw)
    if not m:
        return None
    def num(key: str):
        hit = re.search(rf'"{key}"\s*:\s*"?([-\d.]+)"?', raw)
        return float(hit.group(1)) if hit else None
    date, last = m.group(1), num("11")
    if not date or last is None or last <= 0:
        return None
    return {
        "date": date, "open": num("7") or last, "high": num("8") or last,
        "low": num("9") or last, "close": last,
        "volume": num("13") or 0.0, "amount": num("19") or 0.0,
    }


def _board_bars(ths_code: str) -> list[dict]:
    """Daily OHLCV rows for the current year from THS line JS (+ today.js if missing)."""
    cache_key = f"bars:{ths_code}"
    hit = _CACHE.get(cache_key)
    if hit and time.time() - hit[0] < 3600:
        return json.loads(hit[1]) if hit[1] else []
    year = datetime.now(sources.CST).year
    rows: list[dict] = []
    try:
        raw = _get(f"https://d.10jqka.com.cn/v4/line/bk_{ths_code}/01/{year}.js")
        start = raw.find('{"data"')
        if start >= 0:
            obj = json.loads(raw[start:raw.rfind("}") + 1])
            for part in str(obj.get("data") or "").split(";"):
                bits = part.split(",")
                if len(bits) >= 7 and re.fullmatch(r"\d{8}", bits[0]):
                    rows.append({
                        "date": bits[0], "open": float(bits[1]), "high": float(bits[2]),
                        "low": float(bits[3]), "close": float(bits[4]),
                        "volume": float(bits[5]), "amount": float(bits[6]),
                    })
    except Exception:  # noqa: BLE001
        rows = []
    today = _today_bar(ths_code)
    if today and (not rows or rows[-1]["date"] < today["date"]):
        rows.append(today)
    _CACHE[cache_key] = (time.time(), json.dumps(rows) if rows else "")
    return rows


def _indicators(bars: list[dict]) -> dict:
    closes = [b["close"] for b in bars]
    if len(closes) < 25:
        return {}
    last = bars[-1]
    close = closes[-1]
    ma5 = sum(closes[-5:]) / 5
    ma20 = sum(closes[-20:]) / 20
    ma60 = sum(closes[-60:]) / 60 if len(closes) >= 60 else None
    # Bollinger (20, 2)
    mean = ma20
    var = sum((c - mean) ** 2 for c in closes[-20:]) / 20
    std = var ** 0.5
    upper, lower = mean + 2 * std, mean - 2 * std
    pct_b = (close - lower) / (upper - lower) * 100 if upper > lower else 50.0
    bandwidth = (upper - lower) / mean * 100 if mean else 0.0
    prev_close = closes[-2]
    prev_band = None
    if len(closes) >= 21:
        m2 = sum(closes[-21:-1]) / 20
        v2 = sum((c - m2) ** 2 for c in closes[-21:-1]) / 20
        s2 = v2 ** 0.5
        prev_band = (m2 + 2 * s2 - (m2 - 2 * s2)) / m2 * 100 if m2 else None
    high20 = max(b["high"] for b in bars[-20:])
    high60 = max(b["high"] for b in bars[-60:]) if len(bars) >= 60 else high20
    low20 = min(b["low"] for b in bars[-20:])
    vol5 = sum(b["volume"] for b in bars[-6:-1]) / 5 if len(bars) >= 6 else 0
    vol_today = last["volume"]
    ret5 = (closes[-1] / closes[-6] - 1) * 100 if len(closes) >= 6 else None
    ret20 = (closes[-1] / closes[-21] - 1) * 100 if len(closes) >= 21 else None
    # Consecutive up/down days
    streak = 0
    for i in range(len(closes) - 1, 0, -1):
        up = closes[i] >= closes[i - 1]
        if streak == 0 or (up and streak > 0) or ((not up) and streak < 0):
            streak = streak + 1 if up else streak - 1
        else:
            break
    return {
        "date": last["date"],
        "close": round(close, 2),
        "pct": round((close / prev_close - 1) * 100, 2) if prev_close else None,
        "ma5": round(ma5, 2),
        "ma20": round(ma20, 2),
        "ma60": round(ma60, 2) if ma60 else None,
        "above_ma20": bool(close >= ma20),
        "above_ma60": bool(ma60 and close >= ma60),
        "boll_upper": round(upper, 2),
        "boll_mid": round(mean, 2),
        "boll_lower": round(lower, 2),
        "boll_pct_b": round(pct_b, 1),
        "boll_bandwidth": round(bandwidth, 2),
        "boll_squeeze": bool(prev_band is not None and bandwidth < prev_band * 0.92),
        "drawdown_20": round((close / high20 - 1) * 100, 2) if high20 else None,
        "drawdown_60": round((close / high60 - 1) * 100, 2) if high60 else None,
        "volume_ratio": round(vol_today / vol5, 2) if vol5 else None,
        "ret5": round(ret5, 2) if ret5 is not None else None,
        "ret20": round(ret20, 2) if ret20 is not None else None,
        "streak": streak,
        "support": round(low20, 2),
        "pressure": round(high20, 2),
    }


def _resolve_codes(names: list[str], mapping_kind: str) -> dict[str, str]:
    """Map brief board names to THS line codes (industry or concept)."""
    codes = _ths_codes(mapping_kind)
    out: dict[str, str] = {}
    for name in names:
        ths_name = (THS_INDUSTRY if mapping_kind == "industry" else THS_CONCEPT).get(name)
        if not ths_name:
            continue
        code = codes.get(ths_name)
        if not code:
            continue
        if mapping_kind == "concept":
            inner = _concept_inner_code(code)
            if not inner:
                continue
            code = inner
        out[name] = code
    return out


_CONS_CACHE: dict[str, list[dict]] = {}
_TENCENT_BOARD_CODES: dict[str, str] = {}


def _tencent_board_code(name: str) -> str:
    """Resolve a Tencent industry/concept board code (pt...) by brief board name."""
    global _TENCENT_BOARD_CODES
    if not _TENCENT_BOARD_CODES:
        try:
            rows = sources.fetch_industries() + sources.fetch_concepts()
        except Exception:  # noqa: BLE001
            rows = []
        _TENCENT_BOARD_CODES = {
            str(r.get("name") or ""): str(r.get("code") or "")
            for r in rows if r.get("name") and r.get("code")
        }
    return _TENCENT_BOARD_CODES.get(name) or ""


def _tencent_constituents(name: str, limit: int) -> list[dict]:
    """Fallback constituents from Tencent board rank; works when 10jqka SSL is blocked."""
    code = _tencent_board_code(name)
    if not code:
        return []
    q = (
        "https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList?"
        f"board_code={code}&sort_type=PriceRatio&direct=down&offset=0&count={max(limit, 15)}"
    )
    try:
        data = sources.get_json(q, timeout=12)
    except Exception:  # noqa: BLE001
        return []
    rows = []
    for item in ((data.get("data") or {}).get("rank_list") or []):
        raw = str(item.get("code") or "")
        digits = raw[-6:] if len(raw) >= 6 else raw
        if not digits.isdigit():
            continue
        try:
            pct = float(item.get("zdf")) if item.get("zdf") not in (None, "", "-") else None
        except (TypeError, ValueError):
            pct = None
        rows.append({
            "code": digits,
            "name": str(item.get("name") or ""),
            "pct": pct,
            "turnover": item.get("hsl") or "",
            "volume_ratio": item.get("lb") or "",
            "amount": item.get("turnover") or "",
            "float_mv": item.get("ltsz") or "",
        })
        if len(rows) >= limit:
            break
    return rows


def _ths_detail_url(name: str) -> str | None:
    """THS detail page for industry (88xxxx line code) or concept (30xxxx site code)."""
    if name in THS_INDUSTRY:
        code = _ths_codes("industry").get(THS_INDUSTRY[name])
        if code:
            return f"https://q.10jqka.com.cn/thshy/detail/code/{code}/"
        return None
    site_code = _ths_codes("concept").get(THS_CONCEPT.get(name, ""))
    if site_code:
        return f"https://q.10jqka.com.cn/gn/detail/code/{site_code}/"
    return None


def fetch_board_constituents(name: str, limit: int = 12) -> list[dict]:
    """Top constituents for a board from the THS board detail page (10jqka).

    Returns code/name/pct/turnover/volume_ratio/amount/float_mv rows sorted by pct desc,
    as published by the page. Used only for 08 低吸布局 observation names.
    """
    if name in _CONS_CACHE:
        return _CONS_CACHE[name][:limit]
    # Tencent board rank is the stable path on hosts where 10jqka/akshare SSL fails.
    tencent_rows = _tencent_constituents(name, max(limit, 15))
    if tencent_rows:
        _CONS_CACHE[name] = tencent_rows
        return tencent_rows[:limit]
    url = _ths_detail_url(name)
    if not url:
        _CONS_CACHE[name] = []
        return []
    try:
        cmd = [CURL, "-sS", "--compressed", *_CURL_EXTRA, "-m", "15", "-A", UA,
               "-H", "Referer: https://q.10jqka.com.cn/", url]
        proc = subprocess.run(cmd, capture_output=True, timeout=25)
        page = proc.stdout.decode("gb18030", "replace")
    except Exception:  # noqa: BLE001
        page = ""
    rows: list[dict] = []
    if page:
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S):
            cells = [re.sub(r"<[^>]+>", "", c).replace("&nbsp;", " ").strip()
                     for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S)]
            if len(cells) < 9 or not re.fullmatch(r"\d{6}", cells[1]):
                continue
            try:
                rows.append({
                    "code": cells[1],
                    "name": cells[2],
                    "pct": float(cells[4].replace("%", "")) if cells[4] not in ("--", "") else None,
                    "turnover": cells[7] if len(cells) > 7 else "",
                    "volume_ratio": cells[8] if len(cells) > 8 else "",
                    "amount": cells[10] if len(cells) > 10 else "",
                    "float_mv": cells[12] if len(cells) > 12 else "",
                })
            except ValueError:
                continue
    if not rows:
        rows = _tencent_constituents(name, max(limit, 15))
    _CONS_CACHE[name] = rows
    return rows[:limit]


def attach_technicals(industries: list[dict], concepts: list[dict],
                      focus: list[dict] | None = None, consumers: list[dict] | None = None,
                      commodities: list[dict] | None = None,
                      limit: int = 56) -> dict[str, dict]:
    """Compute technical summaries for the boards the brief is likely to discuss.

    Priority: focus concepts, consumer boards, top/bottom industry movers by price and
    main-money flow, then the largest concept money flows. Bounded so the run stays fast.
    """
    by_name: dict[str, dict] = {}
    for row in industries + concepts:
        name = row.get("name") or ""
        if name and name not in by_name:
            by_name[name] = row

    wanted: list[str] = []

    def add(rows: list[dict]) -> None:
        for r in rows:
            n = r.get("name") or ""
            if n and n not in wanted and (n in THS_INDUSTRY or n in THS_CONCEPT):
                wanted.append(n)

    # Highest priority: the day's strongest industry movers and money-flow leaders, because
    # they become 03 主线 cards; focus concepts must not crowd them out of the limit.
    ind_rows = [r for r in industries if r.get("name") in by_name]
    con_rows = [r for r in concepts if r.get("name") in by_name]
    add(sorted(ind_rows, key=lambda r: -r.get("pct", 0))[:12])
    add(sorted(ind_rows, key=lambda r: r.get("pct", 0))[:6])
    add(sorted(ind_rows, key=lambda r: -r.get("main", 0))[:10])
    add(sorted(ind_rows, key=lambda r: r.get("main", 0))[:6])
    add(focus or [])
    add(consumers or [])
    # 08 大宗与资源 boards need technicals too (石油/黄金/煤炭/锂电等)
    add(commodities or [])
    add(sorted(con_rows, key=lambda r: -r.get("main", 0))[:10])
    add(sorted(con_rows, key=lambda r: -r.get("pct", 0))[:10])
    add(sorted(con_rows, key=lambda r: r.get("pct", 0))[:6])
    chosen = wanted[:limit]

    ind_names = [n for n in chosen if n in THS_INDUSTRY]
    con_names = [n for n in chosen if n in THS_CONCEPT and n not in THS_INDUSTRY]
    code_map: dict[str, str] = {}
    code_map.update(_resolve_codes(ind_names, "industry"))
    code_map.update(_resolve_codes(con_names, "concept"))

    if not code_map:
        return {}

    # Each board's daily bars is an independent HTTP call; fetch concurrently (same output).
    def _one(pair: tuple[str, str]) -> tuple[str, dict]:
        name, code = pair
        try:
            bars = _board_bars(code)
            return name, (_indicators(bars) if bars else {}) or {}
        except Exception:  # noqa: BLE001
            return name, {}

    out: dict[str, dict] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(code_map))) as ex:
        for name, ind in ex.map(_one, list(code_map.items())):
            if ind:
                out[name] = ind
    return out
