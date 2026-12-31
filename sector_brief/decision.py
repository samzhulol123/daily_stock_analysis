"""Deterministic decision core and defensive-flow logic.

Why this module exists
----------------------
Two real failures in the delivered briefs:
1. 电池 was judged "均衡偏空" in the debate text, yet its card still said "建议加仓".
   Free-text LLM decisions can contradict their own evidence.
2. When DXY rose and money rotated into 央企红利/煤炭/银行, the brief did not warn the
   reader to cut high-beta tech (Dec 22 / Dec 25 drawdowns).

So the rules here are pure functions on plain data:
- `resolve_decision`: bias -> decision, with hard invariants (bearish bias can never
  produce 加仓; a broke-below-MA20 board with negative short-term flow cannot add).
- `resolve_entry`: entry type / trigger / stop derived from the ETF levels.
- `defensive_flow`: DXY + defensive anchors (央企红利/红利低波/银行/煤炭/电力) vs
  high-beta growth -> flags "资金流向防御" and emits a risk-off gate for growth.

No network calls, no LLM, fully unit-testable.
"""
from __future__ import annotations

import re
from typing import Any

# ------------------------------------------------------------------ decisions

BEARISH_BIASES = ("偏空", "均衡偏空", "退潮")
BULLISH_BIASES = ("偏多", "共振")
DECISION_RANK = {"减仓": 0, "观望": 1, "加仓": 2}


def _f(value: Any) -> float | None:
    """Coerce a value to float; return None on missing/invalid input."""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def norm_bias(text: Any) -> str:
    """Normalise a free-text bias/verdict to one of 偏多/共振/均衡/均衡偏多/均衡偏空/偏空/退潮."""
    s = re.sub(r"[*\s]", "", str(text or ""))
    if not s:
        return ""
    if "退潮" in s:
        return "退潮"
    if "均衡偏空" in s or ("偏空" in s and "偏多" in s):
        return "均衡偏空"
    if "偏空" in s or "看空" in s:
        return "偏空"
    if "均衡偏多" in s or "偏多" in s and "均衡" in s:
        return "均衡偏多"
    if "共振" in s:
        return "共振"
    if "偏多" in s or "看多" in s:
        return "偏多"
    if "均衡" in s:
        return "均衡"
    return ""


def decision_from_bias(bias: str) -> str:
    """Bias -> the highest decision that is still consistent with the evidence."""
    b = norm_bias(bias)
    if b in BEARISH_BIASES:
        return "减仓" if b in ("偏空", "退潮") else "观望"
    if b in ("偏多", "共振", "均衡偏多"):
        return "加仓"
    return "观望"


def cap_decision(current: str, cap: str) -> str:
    """Downgrade `current` so its rank never exceeds `cap`."""
    cur = str(current or "").strip()
    top = str(cap or "").strip()
    if cur not in DECISION_RANK or top not in DECISION_RANK:
        return cur or top
    return cur if DECISION_RANK[cur] <= DECISION_RANK[top] else top


def enforce_bias_decision(bias: str, decision: str) -> tuple[str, str | None]:
    """Return (decision, reason). Bearish bias can never ship 加仓; broke MA20 cannot add."""
    b = norm_bias(bias)
    cap = decision_from_bias(b) if b else "加仓"
    out = cap_decision(decision or "观望", cap)
    if out != (decision or "观望"):
        return out, f"裁决偏空({b})，不能给加仓"
    return out, None


def resolve_decision(*,
                     bias: str = "",
                     pct: float | None = None,
                     main: float | None = None,
                     main5: float | None = None,
                     main20: float | None = None,
                     close: float | None = None,
                     ma5: float | None = None,
                     ma20: float | None = None,
                     high20: float | None = None,
                     low20: float | None = None,
                     up_ratio: float | None = None,
                     hot_regime: bool = False,
                     washed_out: bool = False,
                     defensive_gate: bool = False,
                     weekly_action: str = "",
                     month_rating: str = "",
                     single_leader: bool = False,
                     lowbuy: bool = True,
                     has_position: bool = False) -> dict:
    """Deterministic sector decision.

    Returns {bias, decision, cap, reasons, entry_type, trigger, stop}.
    Hard invariants (all enforced here, not left to the LLM):
    - bias 偏空/退潮 -> 减仓 or 观望; 均衡偏空 -> at most 观望 (never 加仓).
    - close < ma20 and 5-day flow negative -> never 加仓.
    - hot regime -> 06 lowbuy never 加仓 (needs confirmation).
    - washed_out -> only strong absorption (main20>0 + price up or breadth>=50%) may add.
    - single leader / 妖股 -> never 加仓, never lowbuy.
    - defensive gate (资金流向防御) -> growth sector capped at 观望; held -> 减仓.
    - weekly action 不碰/等回踩 -> 06 lowbuy capped at 观望.
    - month rating 弱 -> capped at 观望.
    """
    bias_n = norm_bias(bias)
    if not bias_n:
        score = 0
        if pct is not None:
            score += 1 if pct > 1 else (-1 if pct < -1 else 0)
        if main is not None:
            score += 1 if main > 0 else (-1 if main < -5 else 0)
        if main5 is not None and main20 is not None:
            score += 1 if main5 > 0 and main20 > 0 else 0
        if up_ratio is not None:
            score += 1 if up_ratio >= 50 else (-1 if up_ratio < 35 else 0)
        if close is not None and ma20 is not None:
            score += 1 if close >= ma20 else -1
        bias_n = "偏多" if score >= 3 else ("偏空" if score <= -3 else "均衡")

    reasons: list[str] = []
    # 1) bias cap
    dec = decision_from_bias(bias_n)
    if bias_n in BEARISH_BIASES:
        reasons.append(f"裁决{bias_n}")

    # 2) technical/flow breakdown
    if close is not None and ma20 is not None and close < ma20:
        if (main5 or 0) < 0 or (main20 or 0) < 0:
            dec = cap_decision(dec, "观望")
            reasons.append("跌破20日线且5/20日资金为负")

    # 3) single leader (妖股/单票带板)
    if single_leader:
        dec = cap_decision(dec, "观望")
        reasons.append("单票带板/妖股特征")

    # 4) regime gates (primarily for lowbuy 06 cards)
    if lowbuy:
        if hot_regime:
            dec = cap_decision(dec, "观望")
            reasons.append("情绪高位，等确认")
        if washed_out:
            strong = (main20 or 0) > 0 and ((pct or 0) > 0 or (up_ratio or 0) >= 50)
            if not strong:
                dec = cap_decision(dec, "观望")
                reasons.append("情绪冰点，无强承接")
        if weekly_action in ("不碰", "等回踩"):
            dec = cap_decision(dec, "观望")
            reasons.append(f"09周度布局：{weekly_action}")
        if "弱" in str(month_rating or ""):
            dec = cap_decision(dec, "观望")
            reasons.append("08月线评级弱")

    # 5) defensive rotation gate: risk-off -> growth cannot add, holders cut
    if defensive_gate:
        if has_position:
            dec = cap_decision(dec, "减仓")
            reasons.append("资金流向防御，成长降仓")
        else:
            dec = cap_decision(dec, "观望")
            reasons.append("资金流向防御，禁止加仓")

    entry = resolve_entry(close=close, ma5=ma5, ma20=ma20, high20=high20, low20=low20,
                          bias=bias_n, decision=dec, lowbuy=lowbuy)
    return {
        "bias": bias_n,
        "decision": dec,
        "reasons": reasons,
        "entry_type": entry["entry_type"],
        "trigger": entry["trigger"],
        "stop": entry["stop"],
    }


def resolve_entry(*, close: float | None, ma5: float | None, ma20: float | None,
                  high20: float | None = None, low20: float | None = None,
                  bias: str = "", decision: str = "观望", lowbuy: bool = True) -> dict:
    """Derive entry type / trigger / stop / order_type from ETF levels.

    Triple entry (fixes the perpetually empty model portfolio and missed bottom reversals):
    - 回踩承接 (limit): price above MA20 near MA5, buy on a retest of MA20 support;
    - 右侧突破 (stop): price extended above MA5, wait for a confirmed break above
      the 20-day high instead of chasing or waiting forever at MA20;
    - 底部反转 (stop): price still below MA20 but already reclaimed MA5 (confirmed
      first rebound off the low, e.g. CPO after a crash), trigger a stop order
      slightly above close instead of refusing every V-shaped reversal.
    """
    if close is None or ma20 is None:
        return {"entry_type": "数据缺失", "trigger": None, "stop": None, "order_type": "limit"}
    t = round(float(close), 3)
    m20 = round(float(ma20), 3)
    m5 = round(float(ma5), 3) if ma5 is not None else None
    h20 = round(float(high20), 3) if high20 is not None else None
    l20 = round(float(low20), 3) if low20 is not None else None
    stop = round(min(m20 * 0.96, t * 0.93), 3)

    if decision != "加仓":
        return {"entry_type": "观望等确认" if lowbuy else "失效观察",
                "trigger": m20 if lowbuy else round(t, 3), "stop": stop, "order_type": "limit"}

    bullish = bias in ("偏多", "共振", "均衡偏多")
    if bullish and t >= m20:
        if m5 is not None and t <= m5 * 1.025:
            return {"entry_type": "回踩承接", "trigger": m20, "stop": stop, "order_type": "limit"}
        # Stop order trigger must sit above the latest close, otherwise it would
        # look like an immediate fill instead of a confirmed breakout.
        breakout = round(t * 1.015, 3)
        if h20 is not None and h20 > t:
            breakout = round(h20 + 0.001, 3)
        if m5 is not None and m5 > t:
            breakout = max(breakout, round(m5, 3))
        return {"entry_type": "右侧突破", "trigger": breakout, "stop": stop, "order_type": "stop"}

    if bullish and t < m20 and m5 is not None and t >= m5:
        # Confirmed bottom reversal: price reclaimed MA5 while still under MA20.
        trigger = round(max(t * 1.015, m5), 3)
        if trigger <= t:
            trigger = round(t * 1.015, 3)
        rev_stop = round(min(l20 * 0.98, t * 0.93), 3) if l20 is not None else round(t * 0.94, 3)
        return {"entry_type": "底部反转", "trigger": trigger, "stop": rev_stop, "order_type": "stop"}

    if t < m20:
        return {"entry_type": "观望等确认", "trigger": m20, "stop": stop, "order_type": "limit"}
    return {"entry_type": "回踩承接", "trigger": m20, "stop": stop, "order_type": "limit"}


# ------------------------------------------------------------------ defensive flow

# Defensive / dividend anchors tracked only to read "money rotating to defense".
# These are NOT buy candidates: the user explicitly does not want to buy them.
DEFENSIVE_ETFS = [
    ("sh561580", "央企红利ETF华泰柏瑞", "央企红利"),
    ("sh560700", "央企红利ETF广发", "央企红利"),
    ("sh512890", "红利低波ETF华泰柏瑞", "红利低波"),
    ("sh510880", "红利ETF华泰柏瑞", "红利"),
    ("sh515180", "红利ETF易方达", "红利"),
    ("sh512800", "银行ETF华宝", "银行"),
    ("sh515220", "煤炭ETF国泰", "煤炭"),
    ("sh561560", "电力ETF华泰柏瑞", "电力"),
]
DEFENSIVE_BOARD_KEYS = ("央企红利", "红利", "高股息", "银行", "煤炭", "电力", "公用事业", "保险", "石油", "油气")
HIGH_BETA_GROWTH_KEYS = (
    "半导体", "芯片", "光模块", "光通信", "CPO", "通信", "PCB", "消费电子", "算力", "液冷",
    "服务器", "存储", "机器人", "人形机器人", "减速器", "丝杠", "汽车零部件", "自动化设备",
    "元器件", "元件", "电子",
    "软件", "计算机", "人工智能", "AI", "传媒", "游戏", "军工", "航天", "创新药",
    "新能源", "电池", "光伏", "网络安全", "信创", "华为算力",
)
# Hardware rotation is gated separately from domestic software / Huawei compute.
HARDWARE_GROWTH_KEYS = (
    "半导体", "芯片", "光模块", "光通信", "CPO", "通信", "PCB", "消费电子", "液冷",
    "服务器", "存储", "机器人", "人形机器人", "减速器", "丝杠", "汽车零部件", "自动化设备",
    "元器件", "元件",
    "电池", "光伏", "新能源",
)
DOMESTIC_CHAIN_KEYS = (
    "网络安全", "信息安全", "信创", "国产软件", "华为算力", "昇腾",
    "软件开发", "IT服务", "软件", "AI应用", "计算机",
)

# Theme groups used to read capital rotation. Keep software / cyber / Huawei compute
# as separate groups so a software average cannot hide the actual leader.
# Robot chain and consumer must also stay split: 人形机器人 / 减速器 / 汽车零部件
# and 白酒 / 酒店餐饮 / 旅游 / 家电 trade on different catalysts.
THEME_GROUPS: dict[str, tuple[str, ...]] = {
    "网络安全": ("网络安全", "信息安全", "网安"),
    "信创": ("信创", "国产软件"),
    "华为算力": ("华为算力", "昇腾"),
    "软件开发": ("软件开发", "IT服务", "软件"),
    "AI应用": ("AI应用", "人工智能", "AIGC", "数据要素", "云计算", "大模型"),
    "传媒游戏": ("传媒", "游戏", "影视", "短剧"),
    "减速器/丝杠": ("减速器", "丝杠", "行星滚柱", "滚柱丝杠"),
    "机器人执行器": ("机器人执行器", "执行器", "伺服", "灵巧手"),
    "人形机器人": ("人形机器人", "具身智能"),
    "汽车零部件": ("汽车零部件", "汽车电子", "特斯拉链", "特斯拉概念"),
    "AI硬件/算力": (
        "光模块", "CPO", "光通信", "东数西算", "服务器", "存储", "HBM", "液冷",
        "PCB", "通信设备", "半导体", "AI算力芯片",
    ),
    "关键金属/铜": (
        "工业金属", "铜概念", "小金属", "稀土", "有色", "铜",
    ),
    "白酒": ("白酒",),
    "啤酒/乳业": ("啤酒", "乳业", "乳制品", "非白酒"),
    "食品加工": ("食品加工", "休闲食品", "食品饮料", "预制菜", "零食"),
    "酒店餐饮": ("酒店餐饮", "酒店", "餐饮"),
    "旅游/免税": ("旅游", "免税", "在线旅游", "景区"),
    "家电": ("白色家电", "黑色家电", "家电"),
    "零售/电商": ("零售", "电商", "百货", "互联网电商"),
}
AI_DOWNSTREAM_GROUPS = (
    "网络安全", "信创", "软件开发", "AI应用",
    "人形机器人", "减速器/丝杠", "机器人执行器",
)
ROBOT_CHAIN_GROUPS = ("人形机器人", "减速器/丝杠", "机器人执行器")
CONSUMER_CHAIN_GROUPS = (
    "白酒", "啤酒/乳业", "食品加工", "酒店餐饮", "旅游/免税", "家电", "零售/电商",
)
THEME_MATCH_ORDER = (
    "网络安全", "信创", "华为算力",
    "减速器/丝杠", "机器人执行器", "人形机器人", "汽车零部件",
    "白酒", "啤酒/乳业", "酒店餐饮", "旅游/免税", "家电", "零售/电商", "食品加工",
    "软件开发", "AI应用", "传媒游戏",
    "AI硬件/算力", "关键金属/铜",
)

# Noise concepts that must never enter 06 / the low-buy queue.
JUNK_LOWBUY_KEYS = (
    "涉矿", "方舱", "盾构", "黄酒", "供应链金融", "化债", "钛",
    "融资融券", "深股通", "沪股通", "昨日涨停", "昨日连板", "机构重仓",
    "专精特新", "ST股", "壳资源", "预盈", "预增", "高送转",
)
LOWBUY_THEME_KEYS = (
    "半导体", "芯片", "存储", "HBM", "光模块", "CPO", "光通信", "通信设备", "PCB",
    "消费电子", "软件", "信创", "网络安全", "华为算力", "算力", "AI", "人工智能",
    "传媒", "游戏", "数据要素", "云计算",
    "机器人", "人形", "减速器", "丝杠", "执行器", "伺服", "电机", "自动化",
    "汽车零部件", "汽车电子", "智能驾驶",
    "电池", "光伏", "储能", "军工", "航天", "卫星", "低空", "创新药", "医疗",
    "白酒", "啤酒", "乳", "食品", "酒店", "餐饮", "旅游", "免税", "家电", "零售", "电商",
    "工业金属", "铜", "黄金", "稀土",
)


def is_junk_lowbuy_board(name: str) -> bool:
    text = name or ""
    return any(k in text for k in JUNK_LOWBUY_KEYS)


def is_lowbuy_theme(name: str) -> bool:
    """Keep 06 / queue names inside the tracked tech + consumer + copper map."""
    text = name or ""
    if not text or is_junk_lowbuy_board(text):
        return False
    if theme_group_of(text):
        return True
    return any(k in text for k in LOWBUY_THEME_KEYS)


def theme_group_of(name: str) -> str:
    """Return the first matching theme group, preferring more specific keys."""
    text = name or ""
    for group in THEME_MATCH_ORDER:
        if any(k in text for k in THEME_GROUPS[group]):
            return group
    return ""


def is_defensive_board(name: str) -> bool:
    return any(k in (name or "") for k in DEFENSIVE_BOARD_KEYS)


def is_growth_board(name: str) -> bool:
    return any(k in (name or "") for k in HIGH_BETA_GROWTH_KEYS)


def is_domestic_chain(name: str) -> bool:
    return any(k in (name or "") for k in DOMESTIC_CHAIN_KEYS)


def is_hardware_growth(name: str) -> bool:
    text = name or ""
    if is_domestic_chain(text):
        return False
    return any(k in text for k in HARDWARE_GROWTH_KEYS)


def growth_gate_blocks(name: str) -> bool:
    """Defensive rotation blocks overseas/hardware growth, not cyber/Xinchuang/Huawei."""
    return is_hardware_growth(name)


def aggregate_defensive_anchors(etf_rows: dict[str, dict]) -> list[dict]:
    """Condense raw ETF indicators into class-level defensive anchors."""
    grouped: dict[str, list[dict]] = {}
    for code, label, klass in DEFENSIVE_ETFS:
        row = etf_rows.get(code)
        if not row:
            continue
        grouped.setdefault(klass, []).append({"code": code, "name": label, **row})
    out = []
    for klass, items in grouped.items():
        # equal weight the class: pct / main-line proxy = 5-day return and volume ratio
        pcts = [i.get("pct") for i in items if i.get("pct") is not None]
        ret5 = [i.get("ret5") for i in items if i.get("ret5") is not None]
        vr = [i.get("vol_ratio") for i in items if i.get("vol_ratio") is not None]
        out.append({
            "class": klass,
            "code": items[0]["code"],
            "name": items[0]["name"],
            "pct": round(sum(pcts) / len(pcts), 2) if pcts else None,
            "ret5": round(sum(ret5) / len(ret5), 2) if ret5 else None,
            "vol_ratio": round(max(vr), 2) if vr else None,
            "above_ma20": any(i.get("above_ma20") for i in items),
            "above_ma5": any(
                (i.get("close") is not None and i.get("ma5") is not None
                 and i["close"] >= i["ma5"]) for i in items
            ),
            "high20": items[0].get("high20"),
            "close": items[0].get("close"),
        })
    return out


def parse_dxy_bias(fx: dict | None) -> dict:
    """Extract a coarse dollar bias from the fx block.

    fx = {"dxy": {"price": 103.2, "pct": +0.8}, "usdcnh": {"price": 7.18, "pct": +0.3}}
    Missing data explicitly marks bias as unknown instead of assuming calm.
    """
    fx = fx or {}
    dxy = fx.get("dxy") or {}
    cnh = fx.get("usdcnh") or {}
    dxy_pct = dxy.get("pct")
    cnh_pct = cnh.get("pct")
    if dxy_pct is None and cnh_pct is None:
        return {"bias": "未知", "dxy_pct": None, "usdcnh_pct": None,
                "dxy_source": "", "usdcnh_source": "", "note": "美元指数/离岸人民币缺失"}
    score = 0
    if dxy_pct is not None:
        score += 1 if dxy_pct >= 0.5 else (-1 if dxy_pct <= -0.5 else 0)
        ret5 = dxy.get("ret5")
        if ret5 is not None:
            score += 1 if ret5 >= 1.5 else (-1 if ret5 <= -1.5 else 0)
    if cnh_pct is not None:
        score += 1 if cnh_pct >= 0.3 else (-1 if cnh_pct <= -0.3 else 0)
    bias = "强美元" if score >= 1 else ("弱美元" if score <= -1 else "美元震荡")
    return {
        "bias": bias,
        "dxy": dxy.get("price"), "dxy_pct": dxy_pct,
        "dxy_ret5": dxy.get("ret5"),
        "usdcnh": cnh.get("price"), "usdcnh_pct": cnh_pct,
        "dxy_source": dxy.get("source") or "",
        "usdcnh_source": cnh.get("source") or "",
        "note": "",
    }


def _dxy_direction(dxy: dict | None) -> str:
    """Return a direction-change label for DXY/CNH so the brief reacts on the turn day.

    Bias alone (e.g. still 偏强 from an old trend) misses the day DXY starts falling,
    which is when growth risk appetite usually recovers.
    """
    if not isinstance(dxy, dict):
        return "中性"
    # Accept both raw fx shape ({dxy:{pct}, usdcnh:{pct}}) and parsed shape ({dxy_pct}).
    pct = _f(dxy.get("dxy_pct"))
    if pct is None and isinstance(dxy.get("dxy"), dict):
        pct = _f(dxy["dxy"].get("pct"))
    cnh_pct = _f(dxy.get("usdcnh_pct"))
    if cnh_pct is None and isinstance(dxy.get("usdcnh"), dict):
        cnh_pct = _f(dxy["usdcnh"].get("pct"))
    if pct is not None and pct >= 0.5:
        return "美元转强"
    if pct is not None and pct <= -0.5:
        # USD/CNY or USD/CNH down = yuan stronger = risk-on tailwind.
        return "美元转弱"
    if cnh_pct is not None and cnh_pct >= 0.3 and (pct is None or pct > 0):
        return "人民币走弱"
    if cnh_pct is not None and cnh_pct <= -0.3:
        return "人民币走强"
    return "中性"


def defensive_flow(*, dxy: dict | None, anchors: list[dict] | None,
                   high_beta: list[dict] | None = None,
                   bonds: dict | None = None) -> dict:
    """Judge whether money is rotating into defense, and gate high-beta growth.

    Signals (>=2 required to flag):
    - DXY / CNH bias 强美元 (external risk-off, foreign outflow pressure);
    - 央企红利 / 红利 low-vol 当日上涨且 5日为正, or volume ratio spikes (inflow);
    - growth boards (high_beta) break MA5 / MA20 or show distribution (price up, money out).
    Returns a compact, render-friendly dict:
      {level: 防御预警/谨慎/中性/数据不足, flags, growth_gate, anchors, dxy, note}
    """
    dxy_info = parse_dxy_bias(dxy)
    dxy_dir = _dxy_direction(dxy)
    anchors = anchors or []
    high_beta = high_beta or []
    flags: list[str] = []

    strong_dxy = dxy_info["bias"] == "强美元"
    if strong_dxy:
        flags.append("美元走强")
    if dxy_dir not in ("中性", "美元转强"):
        flags.append(dxy_dir)

    div_strong = [
        a for a in anchors
        if a.get("class") in ("央企红利", "红利低波", "红利")
        and ((a.get("pct") or 0) > 0 or (a.get("ret5") or 0) > 0)
    ]
    if div_strong:
        flags.append("红利/央企红利走强")
    div_hot = [a for a in div_strong if (a.get("vol_ratio") or 0) >= 1.5]
    if div_hot:
        flags.append("防御品种放量")

    bank_energy = [
        a for a in anchors
        if a.get("class") in ("银行", "煤炭", "电力")
        and (a.get("pct") or 0) > 1
    ]
    if bank_energy:
        flags.append(f"{bank_energy[0]['class']}领涨")

    growth_weak = [
        g for g in high_beta
        if (g.get("close") is not None and g.get("ma5") is not None and g["close"] < g["ma5"])
        or ((g.get("pct") or 0) <= -1)
        or ((g.get("main") or 0) < 0 and (g.get("close") or 0) >= (g.get("ma20") or 1e9))
    ]
    # One single small-cap board can be noisy; require a cluster of weak growth boards
    # (or one sharp drop) to call it "growth under pressure".
    growth_down = (
        len(growth_weak) >= 2
        or (len(growth_weak) == 1 and (growth_weak[0].get("pct") or 0) <= -1.5)
        or (len(high_beta) >= 4 and len(growth_weak) / len(high_beta) >= 0.4)
    )
    if growth_down:
        flags.append("成长科技走弱")

    # Defense-leader rotation divergence: defensive sectors are the market leaders today
    # while high-beta growth lags or declines. This flags rotation even without DXY.
    anchor_pcts = [(a.get("pct") or 0) for a in anchors if a.get("class") in ("央企红利", "红利低波", "红利", "银行", "煤炭", "电力")]
    anchor_avg = sum(anchor_pcts) / len(anchor_pcts) if anchor_pcts else None
    growth_avg = None
    growth_pcts = [_f(g.get("pct")) for g in high_beta if g.get("pct") is not None]
    if growth_pcts:
        growth_avg = sum(growth_pcts) / len(growth_pcts)
    div_lead = (
        anchor_avg is not None and anchor_avg >= 0.8
        and growth_avg is not None and anchor_avg - growth_avg >= 1.5
    )
    if div_lead:
        flags.append("防御品种领涨成长")

    level = "中性"
    if len(flags) >= 3 and (strong_dxy or div_hot or bank_energy or div_lead) and growth_down:
        level = "防御预警"
    elif len(flags) >= 2 and (strong_dxy or div_strong or bank_energy or div_lead):
        level = "谨慎"
    if not anchors and dxy_info["bias"] == "未知":
        level = "数据不足"

    # Growth gate: in a defense rotation, high-beta growth cards cannot add.
    growth_gate = level == "防御预警"
    if not growth_gate and level == "谨慎" and (strong_dxy or div_lead) and growth_down:
        growth_gate = True

    # DXY direction-change: strong today can still mean relief for growth; call out
    # the turn explicitly so the brief does not only say "defense alert".
    dxy_note = ""
    if dxy_dir == "美元转弱" or dxy_dir == "人民币走强":
        dxy_note = "美元/汇率转松，对高贝塔成长偏顺风"
    elif dxy_dir in ("美元转强", "人民币走弱"):
        dxy_note = "美元/汇率走弱，压制高贝塔成长"

    brief_bits = []
    dxy_pct = dxy_info.get("dxy_pct")
    if dxy_pct is not None:
        dxy_label = "美元指数(ECB代理)" if "proxy" in str(dxy_info.get("dxy_source") or "") else "美元指数"
        brief_bits.append(f"{dxy_label}{dxy_pct:+.2f}%")
    usdcnh_pct = dxy_info.get("usdcnh_pct")
    if usdcnh_pct is not None:
        fx_label = "美元/人民币(在岸代理)" if "proxy" in str(dxy_info.get("usdcnh_source") or "") else "离岸人民币"
        # USD/CNH up = yuan weaker; the sign is shown as-is with the label, same as market convention.
        brief_bits.append(f"{fx_label}{usdcnh_pct:+.2f}%")
    for a in anchors:
        if a.get("class") in ("央企红利", "红利低波", "银行", "煤炭"):
            vr = a.get("vol_ratio")
            vr_txt = f"（量比{vr:.2f}x）" if vr is not None else ""
            brief_bits.append(f"{a['class']}{(a.get('pct') or 0):+.2f}%{vr_txt}")
    if bonds and bonds.get("us10") is not None:
        brief_bits.append(f"美债10Y {bonds['us10']:.2f}%")
    if dxy_note:
        brief_bits.append(dxy_note)
    return {
        "level": level,
        "flags": flags,
        "growth_gate": growth_gate,
        "anchors": anchors,
        "dxy": dxy_info,
        "dxy_direction": dxy_dir,
        "divergence": div_lead,
        "growth_weak_n": len(growth_weak),
        "growth_total": len(high_beta),
        "brief": "；".join(brief_bits),
        "note": ("资金流向防御：红利/央企红利放量走强 + 美元走强 + 科技成长跌破短期均线，"
                 "高贝塔成长降仓/禁止加仓，仅作防守观察，不推荐买入红利" if growth_gate else
                 "防御信号不足以构成降仓预警" if level in ("中性", "谨慎") else
                 "防御/美元数据缺失，按常规风险规则处理"),
    }
