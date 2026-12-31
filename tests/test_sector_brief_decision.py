# -*- coding: utf-8 -*-
"""Unit tests for sector_brief deterministic decision / defensive-flow core."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "sector_brief") not in sys.path:
    sys.path.insert(0, str(ROOT / "sector_brief"))

import decision  # noqa: E402
import llm  # noqa: E402
import portfolio  # noqa: E402
import retro  # noqa: E402


def test_norm_bias_and_no_bearish_add():
    assert decision.norm_bias("均衡偏空") == "均衡偏空"
    assert decision.norm_bias("偏空/退潮") == "退潮"
    assert decision.decision_from_bias("均衡偏空") == "观望"
    assert decision.decision_from_bias("偏空") == "减仓"
    assert decision.decision_from_bias("退潮") == "减仓"
    out, reason = decision.enforce_bias_decision("均衡偏空", "加仓")
    assert out == "观望" and reason
    out2, reason2 = decision.enforce_bias_decision("偏多", "加仓")
    assert out2 == "加仓" and reason2 is None


def test_resolve_decision_invariants():
    # Bearish bias can never produce 加仓
    res = decision.resolve_decision(bias="均衡偏空", close=1.0, ma5=0.99, ma20=0.95)
    assert res["decision"] == "观望"

    # Breakdown below MA20 with negative flow cannot add
    res = decision.resolve_decision(bias="偏多", close=0.90, ma20=0.95, main5=-1, main20=-2)
    assert res["decision"] == "观望"

    # Defensive gate blocks growth adds, cuts positions
    res = decision.resolve_decision(bias="偏多", close=1.0, ma5=0.99, ma20=0.95,
                                    defensive_gate=True, has_position=False)
    assert res["decision"] == "观望"
    res_held = decision.resolve_decision(bias="偏多", close=1.0, ma5=0.99, ma20=0.95,
                                         defensive_gate=True, has_position=True)
    assert res_held["decision"] == "减仓"

    # Hot regime caps low-buy at 观望
    hot = decision.resolve_decision(bias="偏多", close=1.0, ma5=0.99, ma20=0.95,
                                    hot_regime=True, lowbuy=True)
    assert hot["decision"] == "观望"


def test_resolve_entry_dual_entry():
    # Pullback: price near MA5 -> limit order at MA20
    pull = decision.resolve_entry(close=1.0, ma5=0.99, ma20=0.95, high20=1.02,
                                  bias="偏多", decision="加仓")
    assert pull["entry_type"] == "回踩承接"
    assert pull["order_type"] == "limit"
    assert pull["trigger"] == 0.95

    # Extended above MA5 -> right-side breakout stop order above close
    brk = decision.resolve_entry(close=1.10, ma5=1.02, ma20=0.95, high20=1.08,
                                 bias="偏多", decision="加仓")
    assert brk["entry_type"] == "右侧突破"
    assert brk["order_type"] == "stop"
    assert brk["trigger"] > 1.10

    # Non-add decision must never create a breakout trigger
    wait = decision.resolve_entry(close=1.10, ma5=1.02, ma20=0.95, high20=1.08,
                                  bias="均衡偏空", decision="观望")
    assert wait["entry_type"] == "观望等确认"
    assert wait["order_type"] == "limit"


def test_defensive_flow_gates_growth():
    anchors = [
        {"class": "央企红利", "code": "sh561580", "name": "央企红利ETF",
         "pct": 1.2, "ret5": 2.0, "vol_ratio": 1.8, "above_ma20": True},
        {"class": "红利低波", "code": "sh512890", "name": "红利低波ETF",
         "pct": 0.8, "ret5": 1.5, "vol_ratio": 1.6, "above_ma20": True},
        {"class": "银行", "code": "sh512800", "name": "银行ETF",
         "pct": 1.4, "ret5": 2.2, "vol_ratio": 1.5, "above_ma20": True},
    ]
    high_beta = [
        {"name": "半导体", "close": 0.90, "ma5": 0.95, "ma20": 0.92, "pct": -1.8, "main": -5},
        {"name": "光模块", "close": 0.88, "ma5": 0.93, "ma20": 0.91, "pct": -2.1, "main": -8},
        {"name": "机器人", "close": 0.95, "ma5": 0.98, "ma20": 0.94, "pct": -1.5, "main": -4},
    ]
    fx = {
        "dxy": {"price": 107.2, "pct": 0.8, "ret5": 1.8, "source": "eastmoney"},
        "usdcnh": {"price": 7.25, "pct": 0.4},
    }
    flow = decision.defensive_flow(dxy=fx, anchors=anchors, high_beta=high_beta,
                                   bonds={"us10": 4.5})
    assert flow["level"] == "防御预警"
    assert flow["growth_gate"] is True
    assert "资金流向防御" in flow["note"]


def test_portfolio_excludes_defensive_and_respects_growth_gate():
    etfs = {
        "央企红利": {"code": "sh561580", "name": "央企红利ETF", "close": 1.1, "ma20": 1.0,
                     "ma5": 1.08, "high20": 1.12, "low20": 0.95, "pct": 1.0, "ret5": 2.0},
        "半导体": {"code": "sh512480", "name": "半导体ETF", "close": 1.1, "ma20": 1.0,
                   "ma5": 1.08, "high20": 1.12, "low20": 0.95, "pct": 1.0, "ret5": 2.0},
    }
    state = {"holdings": [], "pending": [], "cash": 1000000.0, "nav": 1000000.0}
    # Defensive ETF never selected.
    cand = portfolio._find_lowbuy_candidate({"央企红利": etfs["央企红利"]}, state, {})
    assert cand is None
    # Growth blocked under growth_gate.
    cand2 = portfolio._find_lowbuy_candidate({"半导体": etfs["半导体"]}, state, {},
                                             defensive_flow={"growth_gate": True})
    assert cand2 is None
    # Without gate, non-defensive ETF can be selected.
    cand3 = portfolio._find_lowbuy_candidate({"半导体": etfs["半导体"]}, state, {})
    assert cand3 is not None and cand3["code"] == "sh512480"


def test_llm_gates_downgrade_under_defensive_flow():
    ctx = {
        "market_regime": {"phase": "震荡", "up_ratio": 40, "premium": 0.2, "zt": 30, "dt": 5,
                          "lowbuy_gate": ""},
        "defensive_flow": {"level": "防御预警", "growth_gate": True, "brief": "美元强；红利放量",
                           "note": "资金流向防御", "flags": ["美元走强", "防御品种放量"]},
    }
    body = (
        "## 05 主线博弈\n"
        "### **半导体**（状态：共振｜决策：加仓｜持有周期：5个交易日）\n"
        "## 06 低吸布局\n"
        "### **光模块**（类型：回踩承接｜决策：加仓｜ETF：sh515880 通信ETF）\n"
    )
    gated = llm.enforce_lowbuy_gate(body, ctx)
    assert "决策：观望（资金流向防御，禁止加仓）" in gated
    assert "决策：加仓" not in gated

    injected = llm._inject_regime(
        "## 01 今日定调\n**盘面与情绪**\n- 涨停 30 家\n", ctx)
    assert "资金流向防御" in injected


def test_enforce_bias_gate_downgrades_bearish_cards():
    body = (
        "## 05 主线博弈\n"
        "### **电池**（状态：均衡｜决策：加仓｜持有周期：5个交易日）\n"
        "- 裁决：均衡偏空，资金连续流出，这里不能加仓\n"
        "- 风险：跌破20日线\n"
        "### **半导体**（状态：共振｜决策：加仓）\n"
        "- 裁决：偏多，主力流入\n"
        "## 06 低吸布局\n"
        "### **光模块**（类型：回踩承接｜决策：加仓｜ETF：sh515880 通信ETF）\n"
        "- 裁决：偏空，反弹未确认\n"
        "### **机器人**（类型：超跌修复｜决策：减仓）\n"
    )
    out = llm.enforce_bias_gate(body)
    # 电池 stated 均衡偏空 -> cannot stay 加仓 (downgraded to 观望 with reason)
    battery_line = [l for l in out.splitlines() if "电池" in l][0]
    assert "决策：观望" in battery_line
    assert "均衡偏空" in battery_line
    # 半导体 stated 偏多 -> keep 加仓
    semi_line = [l for l in out.splitlines() if "半导体" in l][0]
    assert "决策：加仓" in semi_line
    # 光模块 card verdict 偏空 -> cannot 加仓 in 06
    lgb_line = [l for l in out.splitlines() if "光模块" in l][0]
    assert "决策：观望" in lgb_line
    # 06 never carries 减仓
    robot_line = [l for l in out.splitlines() if "机器人" in l][0]
    assert "决策：观望" in robot_line
    assert "决策：减仓" not in out.split("## 06")[1]


def test_enforce_decision_consistency_aligns_table():
    verdict = "【决策表】\n半导体｜主线｜决策：观望｜理由：冲高回落\n"
    body = (
        "## 05 主线博弈\n"
        "### **半导体**（状态：共振｜决策：加仓）\n"
        "## 06 低吸布局\n"
        "### **光模块**（类型：回踩承接｜决策：加仓）\n"
    )
    out = llm.enforce_decision_consistency(body, {}, verdict)
    semi_line = [l for l in out.splitlines() if "半导体" in l][0]
    assert "决策：观望" in semi_line
    # Unnamed board untouched
    lgb_line = [l for l in out.splitlines() if "光模块" in l][0]
    assert "决策：加仓" in lgb_line


def test_retro_structured_fallback_and_multi_horizon():
    import tempfile

    # Template-mode body has no 05/06 cards: prediction must come from structured ctx.
    ctx = {
        "mainline_rank": [
            {"name": "半导体", "eligible": True, "pct": 2.0, "main": 10,
             "main5": 5, "main20": 8, "up": 30, "total": 50, "kind": "大科技子分支"},
        ],
        "lowbuy_queue": [
            {"board": "光模块", "status": "可触发", "hold": "5~10个交易日", "pct": 1.0, "main": 3, "main5": 2, "main20": 4},
        ],
        "lowbuy_etfs": {
            "光模块": {"code": "sh515880", "name": "通信ETF", "close": 1.0, "ma5": 0.99,
                       "ma20": 0.95, "high20": 1.02, "low20": 0.90, "pct": 1.0, "ret5": 2.0},
        },
        "market_regime": {"hot": False, "washed_out": False, "phase": "震荡"},
        "defensive_flow": {"level": "中性", "growth_gate": False},
    }
    tmp_path = Path(tempfile.mkdtemp(prefix="sb_retro_"))
    retro.save_prediction(tmp_path, "2026-12-30", "premarket", "2026-12-29", "# brief\n", ctx)
    preds = retro._load(tmp_path, retro.PREDICTIONS_FILE, [])
    assert len(preds) == 1
    assert preds[0]["mainline"], "structured mainline fallback should populate rows"
    assert preds[0]["lowbuy"], "structured lowbuy fallback should populate rows"

    # Evaluation across horizons with cached fake bars (no network).
    def fake_bars(code, days=80):
        if code == retro.HS300_CODE:
            return [
                {"date": "2026-12-29", "close": 100.0, "open": 100, "high": 100, "low": 100, "volume": 1},
                {"date": "2026-12-30", "close": 101.0, "open": 100, "high": 101, "low": 100, "volume": 1},
                {"date": "2026-12-31", "close": 102.0, "open": 101, "high": 102, "low": 101, "volume": 1},
                {"date": "2027-01-02", "close": 102.0, "open": 102, "high": 102, "low": 101, "volume": 1},
                {"date": "2027-01-05", "close": 105.0, "open": 102, "high": 105, "low": 102, "volume": 1},
            ]
        return [
            {"date": "2026-12-29", "close": 1.00, "open": 1.0, "high": 1.0, "low": 1.0, "volume": 1},
            {"date": "2026-12-30", "close": 1.05, "open": 1.05, "high": 1.06, "low": 1.04, "volume": 1},
            {"date": "2026-12-31", "close": 1.10, "open": 1.05, "high": 1.11, "low": 1.05, "volume": 1},
            {"date": "2027-01-02", "close": 1.09, "open": 1.10, "high": 1.10, "low": 1.08, "volume": 1},
            {"date": "2027-01-05", "close": 1.15, "open": 1.09, "high": 1.15, "low": 1.09, "volume": 1},
        ]

    orig_kline = retro.sources._etf_kline
    retro.sources._etf_kline = fake_bars
    retro._BARS_CACHE.clear()
    try:
        today = {"date": "2026-12-30", "industries": [{"name": "半导体", "pct": 1.0, "main": 2.0}],
                 "concepts": [], "indices": [{"name": "沪深300", "pct": 0.5}]}
        new_recs = retro.evaluate_pending(tmp_path, "2026-12-30", today, [], evaluate=True)
    finally:
        retro.sources._etf_kline = orig_kline
        retro._BARS_CACHE.clear()
    assert len(new_recs) == 1
    rec = new_recs[0]
    lb = rec["lowbuy"][0]
    # base 2026-12-29 close=1.00; 3d bar = 2027-01-02 close=1.09 -> +9.0%
    assert lb["etf_pct"] == 5.0
    assert lb["etf_pct_3d"] == 9.0
    assert lb["excess_1d"] == 4.0

    log = retro._load(tmp_path, retro.RETRO_LOG_FILE, [])
    refreshed = retro.refresh_holding_windows(log)
    assert refreshed == log  # signature returns list; content was mutated in place
    stats = retro.compute_stats(log)
    assert stats["lowbuy_next_day"]["avg_pct"] == 5.0
    assert stats["lowbuy_excess_1d"]["avg_pct"] == 4.0
    assert stats["lowbuy_by_decision"]["观望"]["n"] == 1
    assert stats["lowbuy_by_defensive_level"]["中性"]["n"] == 1


def test_market_regime_missing_breadth_is_not_washed_out():
    import build

    idx = [{"name": "上证指数", "pct": 0.59}, {"name": "沪深300", "pct": 0.98}]
    reg = build.market_regime({"up": None, "down": None}, idx)
    assert reg["phase"] == "数据缺失"
    assert reg["breadth_missing"] is True
    assert reg["washed_out"] is False
    assert reg["hot"] is False
    assert reg["up_ratio"] is None
    assert "普跌" not in " ".join(reg["reasons"])
    assert "不按普涨/普跌处理" in reg["lowbuy_gate"]

    # Real crash still detected when breadth is present.
    crash = build.market_regime({"up": 200, "down": 4700, "yesterday_premium": -1.5}, idx)
    assert crash["washed_out"] is True
    assert crash["up_ratio"] is not None and crash["up_ratio"] < 25

    dq = build.assess_data_quality({"up": None, "down": None}, industries=[1], concepts=[1],
                                   indices=idx, news=[1])
    assert dq["level"] == "部分缺失"
    assert "涨跌家数" in dq["missing"]
    assert dq["breadth_ok"] is False

    body = llm.template_report({
        "date": "2026-12-31", "session": "premarket", "session_cn": "盘前",
        "market": {"up": None, "down": None}, "indices": idx, "industries": [],
        "data_quality": dq,
    })
    assert "## 数据质量" in body
    assert "缺失项按中性处理" in body
    injected = llm.inject_data_quality("# A股板块简报 · 2026-12-31\n\n## 01 今日推演\n", {"data_quality": dq})
    assert "## 数据质量" in injected
    # Missing breadth line in regime injection must not read like 0% advance.
    call = llm._inject_regime("## 01 今日推演\n**盘面与情绪**\n- 涨停 30 家\n",
                              {"market_regime": reg})
    assert "缺失(按中性处理，非普跌)" in call


def test_watchlist_real_stock_and_etf_holdings():
    import watchlist

    # Seed template must exist with the real holdings from the broker screenshot.
    seed = watchlist.load()
    assert seed["source"] == "file"
    assert len(seed["holdings"]) == 14
    by = {h["name"]: h for h in seed["holdings"]}
    assert by["东山精密"]["code"] == "sz002384" and by["东山精密"]["cost"] == 72.356
    assert by["机器人ETF广发"]["code"] == "sz159770" and by["机器人ETF广发"]["shares"] == 26500
    assert by["科创半导体设备ETF"]["code"] == "sh588710"

    # A stock holding with a missing quote is never declared broken; with a real quote
    # below its own MA20 and deep loss it gets a reduce/stop alert.
    cfg = {"holdings": [
        {"name": "东山精密", "code": "sz002384", "board": "消费电子", "cost": 72.356, "shares": 200, "stop": 65.84},
        {"name": "皇台酒业", "code": "sz000995", "board": "白酒", "cost": 14.321, "shares": 200, "stop": 13.03},
    ], "watch": []}
    ev = watchlist.evaluate({
        "industries": [{"name": "消费电子", "main": 1, "main5": 2, "main20": 5, "pct5": 1}],
        "defensive_flow": {"growth_gate": False},
        "market_regime": {"hot": False, "washed_out": False},
    }, cfg, {
        "sz002384": {"close": 64.77, "pct": -3.46, "ma5": 65.51, "ma20": 73.38, "ret5": -3.83},
        "sz000995": {"close": 14.53, "pct": -0.55, "ma5": 14.52, "ma20": 15.86, "ret5": -11.51},
    })
    h = {x["code"]: x for x in ev["holdings"]}
    assert h["sz002384"]["action"] in ("止损", "减仓/止损")
    assert h["sz002384"]["pnl_pct"] == round((64.77 / 72.356 - 1) * 100, 2)
    assert h["sz000995"]["action"] == "持有观察"
    assert any(a["level"] == "高" and a["name"] == "东山精密" for a in ev["alerts"])


def test_watchlist_dynamic_holdings_and_themes():
    import watchlist

    # 1) Default watch themes always evaluated, with missing data kept neutral (no fake break).
    ind = {
        "sh515880": {"close": 1.085, "pct": 0.5, "ma5": 1.09, "ma20": 1.08, "high20": 1.15,
                     "low20": 1.00, "vol_ratio": 1.1, "ret5": 2.0},
        "sh512480": {"close": 0.90, "pct": -1.2, "ma5": 0.92, "ma20": 0.93, "high20": 1.0,
                     "low20": 0.85, "vol_ratio": 1.0, "ret5": -3.0},
    }
    ev = watchlist.evaluate({
        "industries": [{"name": "共封装光模块(CPO）", "main": 3, "main5": 2, "main20": 10, "pct5": 4}],
        "defensive_flow": {"growth_gate": False},
        "market_regime": {"hot": False, "washed_out": False},
    }, {"holdings": [], "watch": watchlist.DEFAULT_THEMES}, ind)
    by = {w["name"]: w for w in ev["watch"]}
    # 光模块 near MA20 with positive flow -> low-buy window alert
    assert "20日线附近" in by["光模块"]["signal"]
    assert any(a["scope"] == "观察" and a["name"] == "光模块" for a in ev["alerts"])
    # 半导体 below MA20 -> breakdown observation, never a buy
    assert "跌破20日线" in by["半导体"]["signal"]

    # 2) Real holdings are read from config each run; breakdown + stop produce high alerts.
    cfg = {"holdings": [
        {"name": "机器人ETF", "code": "562500", "board": "人形机器人", "cost": 1.05, "stop": 0.95},
        {"name": "光模块ETF", "code": "sh515880", "board": "光模块", "cost": 1.00, "stop": 0.90},
        {"name": "无数据ETF", "code": "sz159755", "board": "电池"},
    ], "watch": []}
    ind2 = {
        "sh562500": {"close": 0.94, "pct": -4.0, "ma5": 0.98, "ma20": 1.00, "ret5": -8.0},
        "sh515880": {"close": 1.12, "pct": 0.8, "ma5": 1.10, "ma20": 1.08, "ret5": 6.0},
    }
    rows = {
        "人形机器人": {"main": -12, "main5": -8, "main20": -5, "pct5": -9},
        "光模块": {"main": 2, "main5": 3, "main20": 8, "pct5": 5},
    }
    ev2 = watchlist.evaluate({
        "industries": [{"name": k, **v} for k, v in rows.items()],
        "defensive_flow": {"growth_gate": False},
        "market_regime": {"hot": False, "washed_out": False},
    }, cfg, ind2, {"sh562500": {"close": 0.94, "pct": -4.0}})
    h = {x["code"]: x for x in ev2["holdings"]}
    assert h["sh562500"]["action"] == "止损"
    assert h["sh562500"]["pnl_pct"] == round((0.94 / 1.05 - 1) * 100, 2)
    assert h["sh515880"]["action"] == "持有"
    assert h["sz159755"]["action"] == "数据缺失"
    assert any(a["level"] == "高" and a["name"] == "机器人ETF" for a in ev2["alerts"])
    # The same holdings file changed next day changes actions (dynamic, not static).
    ind3 = {"sh562500": {"close": 1.03, "pct": 1.5, "ma5": 1.01, "ma20": 1.00, "ret5": 3.0},
            "sh515880": {"close": 1.05, "pct": -2.0, "ma5": 1.08, "ma20": 1.08, "ret5": -2.0}}
    ev3 = watchlist.evaluate({
        "industries": [{"name": "人形机器人", "main": 4, "main5": 3, "main20": 6, "pct5": 2},
                       {"name": "光模块", "main": -5, "main5": -4, "main20": -6, "pct5": -3}],
        "defensive_flow": {"growth_gate": False},
        "market_regime": {"hot": False, "washed_out": False},
    }, cfg, ind3)
    h3 = {x["code"]: x for x in ev3["holdings"]}
    assert h3["sh562500"]["action"] == "持有"  # no stop hit now
    assert "减仓" in h3["sh515880"]["action"] or "止损" in h3["sh515880"]["action"]
    # Defense gate tightens all growth holdings (and blocks growth watch buys).
    ev3d = watchlist.evaluate({
        "industries": [{"name": "人形机器人", "main": 4, "main5": 3, "main20": 6, "pct5": 2},
                       {"name": "光模块", "main": -5, "main5": -4, "main20": -6, "pct5": -3}],
        "defensive_flow": {"growth_gate": True},
        "market_regime": {"hot": False, "washed_out": False},
    }, cfg, ind3)
    assert "降仓" in {x["code"]: x for x in ev3d["holdings"]}["sh562500"]["action"]
    # Defense gate blocks growth watch buys.
    w3 = {w["name"]: w for w in watchlist.evaluate({
        "industries": [{"name": "共封装光模块(CPO）", "main": 2, "main5": 3, "main20": 8, "pct5": 4}],
        "defensive_flow": {"growth_gate": True},
        "market_regime": {"hot": False, "washed_out": False},
    }, {"holdings": [], "watch": watchlist.DEFAULT_THEMES}, ind3)["watch"]}
    # 人形机器人 above MA20, but defensive rotation blocks new growth buys.
    assert "防御" in w3["人形机器人"]["signal"]
    # 光模块 below MA20 is a breakdown first (never a buy).
    assert "跌破20日线" in w3["光模块"]["signal"]

    # 3) Personal holdings are decoupled from the brief: no injection into the report,
    # no watchlist block in the LLM context, and real holdings never reach HTML.
    md = "# A股板块简报 · 2026-12-31\n\n## 06 低吸布局\n- x\n\n## 07 理想持仓\n- y\n"
    out = llm.inject_watchlist(md, {"watchlist": ev2})
    assert out == md and "持仓与观察体检" not in out
    assert "watchlist" not in llm.sanitize_context({"date": "2026-12-31", "watchlist": {"holdings": ev2["holdings"]}})
    import send_email
    doc = send_email.build_html(out, date="2026-12-31", board_date="2026-12-30", session_cn="盘前")
    assert "持仓与观察体检" not in doc and "机器人ETF" not in doc

    # 4) CLI persists holdings to a data dir and load round-trips.
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        assert watchlist.load(td)["source"] == "default"
        assert watchlist._cli(["add-holding", "--data-dir", td, "--code", "562500",
                               "--name", "机器人ETF", "--board", "人形机器人",
                               "--cost", "1.05", "--stop", "0.95"]) == 0
        got = watchlist.load(td)
        assert got["source"] == "file"
        h0 = got["holdings"][0]
        assert h0["code"] == "sh562500" and h0["cost"] == 1.05 and h0["stop"] == 0.95
        assert watchlist._cli(["remove", "sh562500", "--data-dir", td]) == 0
        assert watchlist.load(td)["holdings"] == []
