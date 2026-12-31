# -*- coding: utf-8 -*-
"""Unit tests for volume tracker, theme linkage, tariff radar, consumer ETF map, slot clock."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "sector_brief") not in sys.path:
    sys.path.insert(0, str(ROOT / "sector_brief"))

import build  # noqa: E402
import decision  # noqa: E402
import llm  # noqa: E402
import lowbuy_research  # noqa: E402
import market_volume  # noqa: E402
import policy_watch  # noqa: E402
import send_email  # noqa: E402
import slot_runner  # noqa: E402
import sources  # noqa: E402

CST = timezone(timedelta(hours=8))


def _minutes_from_intervals(interval_yi: list[float], start="0945") -> dict[str, float]:
    """Build a cumulative minute map with one print at each 15-min checkpoint."""
    checkpoints = list(market_volume.CHECKPOINTS[: len(interval_yi)])
    cum = 0.0
    out = {"0930": 0.0}
    for stamp, yi in zip(checkpoints, interval_yi):
        cum += yi * 1e8
        out[stamp] = cum
        out["1500"] = cum
    return out


def test_parse_minute_row_and_bj_factor():
    sh = market_volume.parse_minute_row("1130 3589.09 274226744 352773624338")
    assert sh == ("1130", 352773624338.0)
    bj = market_volume.parse_minute_row("1130 774.19 3136222", amount_factor=1848.73)
    assert bj[0] == "1130"
    assert abs(bj[1] / 1e8 - 57.98) < 0.05


def test_volume_interval_accel_and_projection():
    # Yesterday intervals: 100, 100, 100, 100 yi at 09:45/10:00/10:15/10:30
    y_iv = [100, 100, 100, 100]
    # Today: 120, 90, 130, 80 -> last interval shrinks, previous expanded
    t_iv = [120, 90, 130, 80]
    days = [
        {"date": "20261231", "minutes": _minutes_from_intervals(t_iv)},
        {"date": "20261230", "minutes": _minutes_from_intervals(y_iv)},
        {"date": "20261229", "minutes": _minutes_from_intervals(y_iv)},
        {"date": "20261228", "minutes": _minutes_from_intervals(y_iv)},
        {"date": "20261225", "minutes": _minutes_from_intervals(y_iv)},
    ]
    vt = market_volume.build_tracker(days, as_of="1030", mode="intraday", index_pct=0.4)
    assert vt["ok"] is True
    assert vt["actual_yi"] == 420.0  # 120+90+130+80
    assert vt["prev_same_time_yi"] == 400.0
    assert vt["delta_yi"] == 20.0
    last = vt["interval_now"]
    assert last["end"] == "1030"
    assert last["amount_yi"] == 80.0
    assert last["prev_yi"] == 100.0
    # current interval -20%, previous interval (10:15) +30%, accel = -50
    assert vt["accel_pp"] == -50.0
    assert vt["accel_label"] == "缩量加速"
    assert vt["projected_full_yi"] is not None
    assert vt["share_used"] is not None


def test_volume_html_card_renders_numbers():
    vt = {
        "ok": True, "mode": "intraday", "as_of": "11:30",
        "actual_yi": 7909.9, "prev_same_time_yi": 7954.5,
        "delta_yi": -44.6, "delta_pct": -0.56,
        "accel_pp": -2.4, "accel_label": "缩量减速",
        "projected_full_yi": 12280, "prev_full_yi": 12577,
        "full_delta_yi": -297, "full_delta_pct": -2.36,
        "label": "缩量反弹",
        "intervals": [{"start": "1115", "end": "1130", "amount_yi": 800, "prev_yi": 820, "delta_pct": -2.4}],
        "note": "沪深京合计",
    }
    html = send_email.build_html("# t\n\n## 01 今日推演\nhello\n", volume_tracker=vt)
    assert "量能追踪" in html
    assert "7909.9" in html
    assert "缩量减速" in html


def test_theme_groups_link_software_and_robots():
    assert decision.theme_group_of("软件开发") == "软件开发"
    assert decision.theme_group_of("网络安全") == "网络安全"
    assert decision.theme_group_of("信创") == "信创"
    assert decision.theme_group_of("国产软件") == "信创"
    assert decision.theme_group_of("华为算力") == "华为算力"
    assert decision.theme_group_of("人形机器人") == "人形机器人"
    assert decision.theme_group_of("减速器") == "减速器/丝杠"
    assert decision.theme_group_of("机器人执行器概念") == "机器人执行器"
    assert decision.theme_group_of("汽车零部件概念") == "汽车零部件"
    assert decision.theme_group_of("白酒概念") == "白酒"
    assert decision.theme_group_of("酒店餐饮") == "酒店餐饮"
    assert decision.theme_group_of("旅游概念") == "旅游/免税"
    assert decision.theme_group_of("白色家电") == "家电"
    assert decision.theme_group_of("共封装光模块(CPO）") == "AI硬件/算力"
    assert decision.growth_gate_blocks("半导体")
    assert not decision.growth_gate_blocks("网络安全")
    assert not decision.growth_gate_blocks("华为算力")
    industries = [
        {"name": "软件开发", "pct": 4.2, "main": 12, "up": 40, "total": 50},
        {"name": "IT服务", "pct": 3.1, "main": 6, "up": 20, "total": 30},
        {"name": "人形机器人", "pct": 0.2, "main": 1, "up": 8, "total": 20},
        {"name": "光模块", "pct": 0.4, "main": -3, "up": 5, "total": 18},
        {"name": "通信设备", "pct": 0.1, "main": -2, "up": 6, "total": 20},
    ]
    link = build.theme_linkage(industries, [])
    kinds = {s["kind"] for s in link["signals"]}
    assert "AI硬件→AI应用" in kinds
    assert "软件强/机器人未跟" in kinds
    assert link["downstream"]["name"] == "AI下游应用"


def test_tariff_radar_unpriced_copper():
    news = [{"text": "特朗普签署行政令，对精炼铜加征关税并启动关键矿产审查", "time": "08:10", "source": "test"}]
    industries = [
        {"name": "工业金属", "pct": 0.3, "pct5": 1.0, "main": 1.2, "up": 10, "total": 20},
        {"name": "铜概念", "pct": 0.4, "pct5": 0.8, "main": 0.5, "up": 6, "total": 12},
    ]
    gm = {"futures": [{"name": "COMEX铜", "price": 4.5, "pct": 0.4}]}
    radar = build.tariff_radar(news, industries, [], gm)
    assert radar["active"] is True
    assert radar["state"] == "未计价"

    gm_hot = {"futures": [{"name": "COMEX铜", "price": 4.7, "pct": 2.2}]}
    radar2 = build.tariff_radar(news, industries, [], gm_hot)
    assert radar2["state"] == "海外已抢跑·A股待映射"

    industries_ran = [
        {"name": "工业金属", "pct": 3.6, "pct5": 4.0, "main": 12, "up": 18, "total": 20},
    ]
    radar3 = build.tariff_radar(news, industries_ran, [], gm)
    assert radar3["state"] == "已抢跑"

    industries_lag = [
        {"name": "工业金属", "pct": 2.37, "pct5": 1.0, "main": 4.0, "up": 12, "total": 20},
    ]
    gm_spike = {"futures": [{"name": "COMEX铜", "price": 4.8, "pct": 17.5}]}
    radar4 = build.tariff_radar(news, industries_lag, [], gm_spike)
    assert radar4["state"] == "海外已抢跑·A股待映射"


def test_consumer_etf_mapping_not_too_broad():
    assert sources._board_etf_match("消费精选", ("消费",))
    assert sources._board_etf_match("大消费", ("消费",))
    assert not sources._board_etf_match("化妆品概念", ("消费",))
    assert not sources._board_etf_match("纺织服装概念", ("消费",))
    assert not sources._board_etf_match("零售", ("消费",))
    # 食品饮料 must hit the food ETF rule before any leftover 白酒/消费 fallback.
    keys_food = None
    keys_baijiu = None
    for keys, code, _name in sources.BOARD_ETF:
        if "食品饮料" in keys and keys_food is None:
            keys_food = code
        if keys == ("白酒",) and keys_baijiu is None:
            keys_baijiu = code
    assert keys_food == "sh515170"
    assert keys_baijiu == "sh512690"
    assert sources.is_consumer_board("化妆品概念")
    assert sources.is_consumer_board("零售")
    assert not sources.is_consumer_board("消费电子")


def test_slot_clock_windows_and_midnight_catchup():
    def at(h, m, day=31):
        return datetime(2026, 12, day, h, m, tzinfo=CST)

    assert slot_runner.latest_due_slot(at(8, 20), []) is None
    assert slot_runner.latest_due_slot(at(8, 45), []) == "premarket"
    assert slot_runner.latest_due_slot(at(10, 5), []) == "t1000"
    assert slot_runner.latest_due_slot(at(10, 40), ["t1000"]) == "t1030"
    assert slot_runner.latest_due_slot(at(11, 35), []) == "t1130"
    assert slot_runner.latest_due_slot(at(12, 50), []) == "midday"
    assert slot_runner.latest_due_slot(at(14, 5), []) == "t1400"
    assert slot_runner.latest_due_slot(at(15, 5), []) == "t1500"
    assert slot_runner.latest_due_slot(at(16, 0), []) is None
    assert slot_runner.latest_due_slot(at(22, 5), []) == "evening"
    # Afternoon must not revive the morning premarket slot.
    assert "premarket" in slot_runner.expired_unsent(at(14, 20), [])

    sent = {"2026-12-30": []}
    catch = slot_runner.evening_catchup_day(at(5, 10, day=31), sent, "2026-12-30")
    assert catch == "2026-12-30"
    sent2 = {"2026-12-30": ["evening"]}
    assert slot_runner.evening_catchup_day(at(5, 10, day=31), sent2, "2026-12-30") is None
    # After 08:30 the overnight catch-up window is closed.
    assert slot_runner.evening_catchup_day(at(8, 40, day=31), sent, "2026-12-30") is None

    decision = slot_runner.resolve_auto(at(10, 40), {"2026-12-31": []}, trading=True, yesterday_trading=True)
    assert decision["action"] == "send" and decision["slot"] == "t1030"

    # Weekend stays silent. Friday evening and Monday morning still send.
    saturday = datetime(2027, 1, 2, 10, 15, tzinfo=CST)
    sunday = datetime(2027, 1, 3, 22, 5, tzinfo=CST)
    assert slot_runner.resolve_auto(saturday, {}, trading=False)["reason"] == "weekend"
    assert slot_runner.resolve_auto(sunday, {}, trading=False)["reason"] == "weekend"
    friday_evening = datetime(2027, 1, 1, 22, 5, tzinfo=CST)
    assert slot_runner.resolve_auto(friday_evening, {"2027-01-01": []}, trading=True)["slot"] == "evening"
    monday_morning = datetime(2027, 1, 4, 5, 10, tzinfo=CST)
    catch_mon = slot_runner.resolve_auto(
        monday_morning, {"2027-01-01": []}, trading=True, last_trading_day="2027-01-01")
    assert catch_mon["action"] == "catchup_evening" and catch_mon["day"] == "2027-01-01"
    monday_premarket = datetime(2027, 1, 4, 8, 45, tzinfo=CST)
    assert slot_runner.resolve_auto(
        monday_premarket, {"2027-01-01": ["evening"]}, trading=True,
        last_trading_day="2027-01-01")["slot"] == "premarket"


def test_lowbuy_research_matches_news_and_labels_small_sample():
    news = [
        {"time": "10:00", "source": "test", "text": "九华旅游签订景区合作订单", "url": "https://example.com/a"},
        {"time": "11:00", "source": "test", "text": "无关宏观数据公布"},
    ]
    ctx = {
        "news": news,
        "lowbuy_stocks": {"旅游及景区": [{"code": "603199", "name": "九华旅游", "close": 37.0, "pct": 0.4}]},
        "consumer_stocks": {},
        "industries": [{"name": "旅游及景区", "pct": 0.4}],
        "retro": {"stats": {"lowbuy_5d": {"n": 3, "win_rate": 33.3, "avg_pct": -0.8}}},
    }
    research = lowbuy_research.build_lowbuy_research(ctx)
    card = research["cards"][0]
    assert card["board"] == "旅游及景区"
    assert card["news"]
    assert "九华旅游" in card["stocks"][0]["news_summary"] or card["stocks"][0]["news"]
    assert "样本不足" in card["win_rate_text"]
    md = lowbuy_research.research_markdown(research)
    assert "低吸机会卡" in md and "胜率" in md


def test_policy_watch_marks_overnight_passage_as_done():
    news = [{"time": "05:34", "source": "新浪", "text": "美国众议院通过芯片出口管制法案，并送交特朗普"}]
    watch = policy_watch.build_policy_watch(news, as_of=datetime(2026, 12, 22, 8, 45, tzinfo=CST))
    row = next(x for x in watch["windows"] if x["id"] == "export_control_modernization")
    assert row["status"] == "已落地"
    assert "不得再写成待表决" in row["action"]


def test_evening_review_strips_next_day_forecast():
    raw = (
        "# A股晚间简报\n\n## 01 今日推演\n"
        "**今日推演**\n"
        "- 基准情景（约55%）：明日低开\n"
        "- 乐观情景（约20%）：明日修复\n"
        "**操作清单**\n"
        "- 明天开盘买软件\n"
        "**全局风险**\n"
        "- 量能不足\n"
    )
    out = llm.enforce_evening_review(raw)
    assert "## 01 今日复盘" in out
    assert "基准情景" not in out
    assert "明天开盘买软件" not in out
    assert "收盘记录" in out
    assert "量能不足" in out


def test_drop_ideal_holdings_and_renumber():
    raw = (
        "# brief\n\n## 06 低吸布局\n- x\n\n"
        "## 07 理想持仓\n- 现金 100%\n\n"
        "## 08 大宗与资源\n- 铜\n\n"
        "## 09 趋势主线\n- 消费\n\n"
        "## 10 周度布局\n- 本周不碰\n"
    )
    out = llm.drop_ideal_and_renumber(raw)
    assert "理想持仓" not in out
    assert "## 07 大宗" in out
    assert "## 08 趋势主线" in out
    assert "## 09 周度布局" in out


def test_lowbuy_prompt_is_qualitative_not_etf_priced():
    assert "不要用 ETF 做价格锚" in llm.SYSTEM_PROMPT
    assert "禁止预测具体买卖点位" in llm.SYSTEM_PROMPT
    assert "用可交易的 ETF 做锚" not in llm.SYSTEM_PROMPT
    assert "理想持仓" not in llm.SYSTEM_PROMPT.split("## 06")[1][:800]
    assert "机器人链必须拆开写" in llm.SYSTEM_PROMPT
    assert "辩证胜负手" in llm.SYSTEM_PROMPT
    assert "禁止创业板 300、科创板 688" in llm.SYSTEM_PROMPT


def test_lowbuy_queue_keeps_cyber_after_surge():
    import lowbuy_queue
    prev = [{"board": "网络安全", "status": "等次日确认", "hold": "1~3个交易日或不做"}]
    ctx = {
        "industries": [],
        "focus_concepts": [
            {"name": "网络安全", "pct": 4.8, "pct5": 6.0, "main": 20, "main5": 12, "main20": -10},
            {"name": "软件开发", "pct": 2.1, "pct5": 3.0, "main": 15, "main5": 8, "main20": -5},
        ],
        "consumer_boards": [],
        "lowbuy_candidates": [],
    }
    rows = lowbuy_queue.seed_from_context(ctx, prev)
    names = {r["board"]: r["status"] for r in rows}
    assert names["网络安全"] == "等回踩"


def test_premarket_scored_on_morning_window():
    import tempfile
    import retro

    tmp = Path(tempfile.mkdtemp(prefix="sb_half_"))
    retro.save_prediction(
        tmp, "2026-12-31", "premarket", "2026-12-30",
        "# brief\n\n## 05 主线博弈\n### 网络安全（决策：观望）\n",
        {"mainline_rank": [], "market_regime": {}, "defensive_flow": {}},
    )
    today = {
        "date": "2026-12-31",
        "industries": [],
        "concepts": [{"name": "网络安全", "pct": 6.65, "main": 20}],
        "indices": [],
    }
    halfday = {"2026-12-31": {"am": {"boards": {"网络安全": {"pct": 6.65, "main": 20}}}}}
    recs = retro.evaluate_pending(
        tmp, "2026-12-31", today, [], evaluate=True,
        session="midday", halfday=halfday, title_date="2026-12-31",
    )
    assert len(recs) == 1
    assert recs[0]["window"] == "am"
    assert recs[0]["mainline"][0]["pct"] == 6.65


def test_inject_lowbuy_research_does_not_duplicate_cards():
    body = "# t\n\n## 06 低吸布局\n- 网络安全\n"
    out = llm.inject_lowbuy_research(body, {"lowbuy_research": {"cards": [{"board": "网络安全"}]}})
    assert out == body
    assert "低吸机会卡" not in out


def test_policy_watch_drops_corporate_noise_and_stays_inside_04():
    news = [
        {"time": "08:00", "source": "test", "text": "贵州燃气签署资产转让框架协议并提供融资担保"},
        {"time": "08:10", "source": "test", "text": "美国众议院通过芯片出口管制法案，并送交特朗普"},
    ]
    watch = policy_watch.build_policy_watch(news, as_of=datetime(2026, 12, 22, 8, 45, tzinfo=CST))
    blob = " ".join(x.get("text") or "" for x in watch.get("overnight_facts") or [])
    assert "贵州燃气" not in blob
    md = policy_watch.watch_markdown(watch)
    assert "## 政策窗口" not in md
    body = "# t\n\n## 03 重要大事\n- 宏观\n\n## 04 事件前瞻\n- 日历\n"
    out = llm.inject_policy_watch(body, {"policy_watch": watch})
    assert "## 政策窗口" not in out
    assert out.index("## 04") < out.index("政策窗口｜") or "出口管制" in out


def test_email_starts_with_section_01_and_skips_policy_spam():
    md = (
        "# A股晚间简报\n\n"
        "## 量能追踪\n- 重复量能\n\n"
        "## 政策窗口\n- 贵州燃气资产转让\n\n"
        "## 01 今日复盘\nhello\n\n"
        "## 04 事件前瞻\n"
        "### **消费贷贴息延期**（窗口：1~4周｜优先级：高）\n"
        "- 催化内核：贴息拉长\n"
        "- 正向推演：酒店餐饮与旅游免税\n"
        "- 反向风险：白酒渠道仍弱\n"
        "- 辩证胜负手：看节后酒店入住\n\n"
        "## 05 主线博弈\n"
        "### **软件开发/IT服务（含网络安全、信创）**（状态：共振｜决策：观望）\n"
        "- 裁决：观望\n"
    )
    html = send_email.build_html(md, date="2026-12-31", session_cn="晚间")
    assert html.index("今日复盘") < html.index("事件前瞻")
    assert "贵州燃气资产转让" not in html
    assert "重复量能" not in html
    assert "催化内核" in html
    assert "辩证胜负手" in html
    assert "含网络安全、信创" in html
    assert "软件开发/IT服务" in html


def test_lowbuy_queue_drops_junk_concepts():
    import lowbuy_queue
    ctx = {
        "industries": [],
        "focus_concepts": [
            {"name": "网络安全", "pct": 4.8, "pct5": 6.0, "main": 20, "main5": 12, "main20": -10},
            {"name": "涉矿概念", "pct": 5.2, "pct5": 6.0, "main": 18, "main5": 9, "main20": 3},
            {"name": "方舱医院", "pct": 4.1, "pct5": 5.0, "main": 11, "main5": 4, "main20": 2},
            {"name": "减速器", "pct": 3.4, "pct5": 4.0, "main": 9, "main5": 3, "main20": 1},
        ],
        "consumer_boards": [
            {"name": "黄酒概念", "pct": 3.8, "main": 6, "main5": 2, "main20": 1},
            {"name": "白酒概念", "pct": 3.2, "main": 8, "main5": 3, "main20": 2},
        ],
        "lowbuy_candidates": [
            {"name": "供应链金融"},
            {"name": "汽车零部件概念"},
        ],
    }
    rows = lowbuy_queue.seed_from_context(ctx, [{"board": "盾构机", "status": "等回踩"}])
    names = {r["board"] for r in rows}
    assert "网络安全" in names
    assert "减速器" in names
    assert "汽车零部件概念" in names
    assert "白酒概念" in names
    assert "涉矿概念" not in names
    assert "方舱医院" not in names
    assert "黄酒概念" not in names
    assert "供应链金融" not in names
    assert "盾构机" not in names
    assert not decision.is_lowbuy_theme("涉矿概念")
    assert decision.is_lowbuy_theme("人形机器人")


def test_mainboard_filter_drops_chinext_and_star():
    assert build.is_mainboard_code("600519")
    assert build.is_mainboard_code("002050")
    assert not build.is_mainboard_code("300750")
    assert not build.is_mainboard_code("688981")
    pool = llm._mainboard_pool({
        "白酒": [{"code": "600519", "name": "茅台"}, {"code": "300750", "name": "宁德"}],
    })
    assert [x["code"] for x in pool["白酒"]] == ["600519"]


def test_card_head_keeps_nested_board_name():
    name, meta = send_email._split_card_head("软件开发/IT服务（含网络安全、信创）（状态：共振｜决策：观望）")
    assert name == "软件开发/IT服务（含网络安全、信创）"
    assert "状态：共振" in meta
    assert "决策：观望" in meta
