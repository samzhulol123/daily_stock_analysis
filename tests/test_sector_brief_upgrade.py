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
import market_volume  # noqa: E402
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
    assert decision.theme_group_of("软件开发") == "AI应用/软件"
    assert decision.theme_group_of("人形机器人") == "具身智能/机器人"
    assert decision.theme_group_of("共封装光模块(CPO）") == "AI硬件/算力"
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
