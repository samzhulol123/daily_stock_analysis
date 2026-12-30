"""Persistent paper portfolio for the sector brief (model-follow account).

The ledger is deterministic Python state; the LLM only explains it. Holdings carried
from the previous session are always shown and only conditional orders can change them.
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timedelta
from pathlib import Path

import sources

ROOT = Path(__file__).resolve().parent
if (ROOT.parent / ".github").exists():
    DATA = ROOT.parent / "data" / "sector_brief"
else:
    DATA = ROOT / "data"

STATE_FILE = DATA / "portfolio.json"
TRADES_FILE = DATA / "portfolio_trades.json"
HISTORY_FILE = DATA / "portfolio_history.json"

INITIAL_CAPITAL = 1_000_000.0
MAX_POSITIONS = 3
MAX_POSITION_PCT = 0.20
MIN_CASH_PCT = 0.20
SLIPPAGE = 0.0005
COMMISSION = 0.0002
MAX_NEW_BUYS_PER_DAY = 1

HOLD_LIMITS = {"policy": 20, "pullback": 10, "pulse": 3}

import decision as _decision


def _today_cst() -> str:
    return datetime.now(sources.CST).strftime("%Y-%m-%d")


def _load(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return default


def _save(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")


def load_state() -> dict:
    state = _load(STATE_FILE, {})
    if not isinstance(state, dict) or "cash" not in state:
        state = {
            "created": _today_cst(),
            "initial_capital": INITIAL_CAPITAL,
            "cash": INITIAL_CAPITAL,
            "holdings": [],
            "pending": [],
            "nav": INITIAL_CAPITAL,
            "benchmark_nav": 1.0,
            "last_valuation_date": "",
            "last_board_date": "",
            "today_actions": [],
            "today_new_buys": 0,
            "today_new_buys_date": "",
        }
    state.setdefault("initial_capital", INITIAL_CAPITAL)
    state.setdefault("cash", INITIAL_CAPITAL)
    state.setdefault("holdings", [])
    state.setdefault("pending", [])
    state.setdefault("nav", INITIAL_CAPITAL)
    state.setdefault("benchmark_nav", 1.0)
    state.setdefault("today_actions", [])
    state.setdefault("today_new_buys", 0)
    return state


def save_state(state: dict) -> None:
    _save(STATE_FILE, state)


def load_trades() -> list[dict]:
    data = _load(TRADES_FILE, [])
    return data if isinstance(data, list) else []


def save_trades(trades: list[dict]) -> None:
    # Single atomic write: the old code wrote the file twice per execution.
    _save(TRADES_FILE, trades[-500:])


def load_history() -> list[dict]:
    data = _load(HISTORY_FILE, [])
    return data if isinstance(data, list) else []


def save_history(history: list[dict]) -> None:
    history.sort(key=lambda x: (x.get("date") or "", x.get("time") or ""))
    _save(HISTORY_FILE, history[-500:])


def _write_trades(state_trades: list[dict]) -> None:
    _save(TRADES_FILE, state_trades)


def _is_588(code: str) -> bool:
    c = str(code or "").lower()
    return c.startswith(("sh588", "sh589"))


def _f(v, default=0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _market_value(holding: dict, price: float) -> float:
    return _f(holding.get("shares")) * _f(price)


def valuate(state: dict, quotes: dict[str, dict], date: str = "") -> dict:
    """Mark holdings to market and compute NAV basics; no order execution."""
    date = date or _today_cst()
    total_mv = 0.0
    positions = []
    for h in state.get("holdings", []):
        q = quotes.get(h.get("code")) or {}
        price = _f(q.get("close"), _f(h.get("last_price"), _f(h.get("cost"))))
        if price:
            h["last_price"] = round(price, 3)
            h["last_date"] = q.get("date") or h.get("last_date")
        mv = _market_value(h, price)
        total_mv += mv
        cost = _f(h.get("cost"))
        pnl_pct = round((price / cost - 1) * 100, 2) if cost and price else None
        positions.append({
            "code": h.get("code"), "name": h.get("name"), "board": h.get("board"),
            "shares": h.get("shares"), "cost": round(cost, 3), "price": round(price, 3),
            "market_value": round(mv, 2), "pnl_pct": pnl_pct,
            "weight_pct": None,
            "buy_date": h.get("buy_date"), "hold_days_limit": h.get("hold_days_limit"),
            "stop": h.get("stop"), "plan_type": h.get("plan_type"),
        })
    nav = _f(state.get("cash")) + total_mv
    for pos in positions:
        pos["weight_pct"] = round(pos["market_value"] / nav * 100, 1) if nav else None
    state["nav"] = round(nav, 2)
    state["last_valuation_date"] = date
    state["market_value"] = round(total_mv, 2)
    return {
        "nav": round(nav, 2),
        "cash": round(_f(state.get("cash")), 2),
        "market_value": round(total_mv, 2),
        "positions": positions,
    }


def _business_days(start: str, end: str) -> int:
    try:
        d0 = datetime.strptime(str(start)[:10], "%Y-%m-%d").date()
        d1 = datetime.strptime(str(end)[:10], "%Y-%m-%d").date()
    except ValueError:
        return 0
    if d1 <= d0:
        return 0
    n = 0
    d = d0
    while d < d1:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


def _next_deadline(buy_date: str, limit: int) -> str:
    try:
        d = datetime.strptime(str(buy_date)[:10], "%Y-%m-%d").date()
    except ValueError:
        d = datetime.now(sources.CST).date()
    left = max(0, int(limit))
    while left > 0:
        d += timedelta(days=1)
        if d.weekday() < 5:
            left -= 1
    return d.strftime("%Y-%m-%d")


def _order_code(order: dict) -> str:
    return str(order.get("code") or "").lower()


def _cancel_expired(state: dict, today: str) -> None:
    kept = []
    for o in state.get("pending", []):
        exp = str(o.get("expires_at") or "")
        if o.get("side") == "buy" and exp and exp < today:
            continue
        kept.append(o)
    state["pending"] = kept


def _ensure_stop_orders(state: dict) -> None:
    existing = {(_order_code(o)) for o in state.get("pending", []) if o.get("side") == "sell"}
    for h in state.get("holdings", []):
        code = str(h.get("code") or "").lower()
        if code and code not in existing:
            state.setdefault("pending", []).append({
                "id": f"stop-{code}",
                "side": "sell",
                "code": code,
                "name": h.get("name"),
                "board": h.get("board"),
                "trigger": round(_f(h.get("stop")), 3),
                "shares": h.get("shares"),
                "plan_type": h.get("plan_type"),
                "reason": "跌破止损价清仓",
                "expires_at": "",
                "source": "stop",
            })
            existing.add(code)


def _find_lowbuy_candidate(lowbuy_etfs: dict, state: dict, regime: dict,
                           defensive_flow: dict | None = None) -> dict | None:
    held = {str(h.get("code") or "").lower() for h in state.get("holdings", [])}
    pending_buy = [o for o in state.get("pending", []) if o.get("side") == "buy"]
    if pending_buy:
        return None
    if len(held) >= MAX_POSITIONS:
        return None
    if regime and regime.get("hot"):
        return None
    # Defensive flow gate: when money rotates to defense, high-beta growth cannot be
    # added, and defensive/dividend ETFs are NEVER bought (tracked only as risk anchors).
    growth_gate = bool((defensive_flow or {}).get("growth_gate"))
    candidates = []
    for board, info in (lowbuy_etfs or {}).items():
        code = str(info.get("code") or "").lower()
        if not code or code in held or _is_588(code):
            continue
        # Never put defensive/dividend/bank/coal/power ETFs into the paper portfolio.
        if _decision.is_defensive_board(board) or _decision.is_defensive_board(str(info.get("name") or "")):
            continue
        if growth_gate and _decision.is_growth_board(board):
            continue
        ma20 = _f(info.get("ma20"))
        low20 = _f(info.get("low20"))
        close = _f(info.get("close"))
        ma5 = _f(info.get("ma5"))
        high20 = _f(info.get("high20"))
        pct = _f(info.get("pct"))
        ret5 = _f(info.get("ret5"))
        if ma20 <= 0 or close <= 0:
            continue
        if pct > 5 or ret5 > 12:
            continue
        if regime and regime.get("washed_out") and pct < 0:
            continue
        board_row = info.get("_board") or {}
        if board_row and (board_row.get("single_leader_risk") or board_row.get("tier") == "妖股题材"):
            continue
        # Triple entry: pullback at MA20, right-side breakout above MA5/20d high, or
        # bottom reversal reclaiming MA5 while still below MA20.
        entry = _decision.resolve_entry(
            close=close, ma5=ma5 or None, ma20=ma20, high20=high20 or None,
            low20=low20 or None, bias="偏多", decision="加仓", lowbuy=True,
        )
        if entry["entry_type"] in ("数据缺失", "观望等确认"):
            continue
        if close < ma20 and entry["entry_type"] != "底部反转":
            continue
        candidates.append({
            "board": board, "code": code, "name": info.get("name") or code,
            "close": close, "ma20": ma20, "ma5": ma5, "low20": low20, "high20": high20,
            "pct": pct, "ret5": ret5, "vol_ratio": _f(info.get("vol_ratio")),
            "main20": _f(board_row.get("main20")), "pct5": _f(board_row.get("pct5")),
            "lb_type": entry["entry_type"],
            "entry_type": entry["entry_type"], "trigger": entry["trigger"],
            "stop": entry["stop"], "order_type": entry["order_type"],
        })
    if not candidates:
        return None
    # Fillability first: prefer the entry whose trigger is closest to current price
    # (a far-below-MA20 pullback limit order never fills in a trend, which used to
    # leave the portfolio perpetually in cash), then strongest 20-day main inflow.
    def _fill_gap(c: dict) -> float:
        trig = _f(c.get("trigger"))
        close = _f(c.get("close"))
        return abs(trig / close - 1) if close and trig else 9.9

    candidates.sort(key=lambda c: (
        0 if "回踩" in str(c.get("lb_type")) else 1,
        round(_fill_gap(c), 4),
        -c["main20"],
    ))
    # If the best pullback trigger sits more than 4% below price, prefer the nearest
    # breakout/reversal stop order instead of waiting at a level unlikely to be hit.
    best = candidates[0]
    if _fill_gap(best) > 0.04:
        nearest = min(candidates, key=lambda c: (_fill_gap(c), -c["main20"]))
        if _fill_gap(nearest) < _fill_gap(best):
            return nearest
    return best


def generate_orders(state: dict, ctx_data: dict, session: str, title_date: str) -> list[dict]:
    """Create/replace today's conditional orders from deterministic rules.

    Only premarket and midday may add a new buy order; there is at most one pending
    buy and at most one new buy per day. Existing holdings and their stop orders are
    never removed by this step.
    """
    created: list[dict] = []
    if session not in ("premarket", "midday"):
        return created
    _cancel_expired(state, title_date)
    _ensure_stop_orders(state)
    if state.get("today_new_buys_date") != title_date:
        state["today_new_buys_date"] = title_date
        state["today_new_buys"] = 0
    if int(state.get("today_new_buys") or 0) >= MAX_NEW_BUYS_PER_DAY:
        return created
    if any(o.get("side") == "buy" for o in state.get("pending", [])):
        return created
    lowbuy_etfs = ctx_data.get("lowbuy_etfs") or {}
    regime = ctx_data.get("market_regime") or {}
    def_flow = ctx_data.get("defensive_flow") or {}
    cand = _find_lowbuy_candidate(lowbuy_etfs, state, regime, def_flow)
    if not cand:
        return created
    trigger = round(_f(cand.get("trigger"), cand["ma20"]), 3)
    stop = round(_f(cand.get("stop"), trigger * 0.97), 3)
    order_type = str(cand.get("order_type") or "limit")
    nav = _f(state.get("nav"), INITIAL_CAPITAL)
    cash = _f(state.get("cash"), INITIAL_CAPITAL)
    budget = min(nav * MAX_POSITION_PCT, max(0.0, cash - nav * MIN_CASH_PCT))
    if budget < 5000:
        return created
    entry_type = str(cand.get("entry_type") or "回踩承接")
    flow_note = f"板块主力20日{cand['main20']:+.1f}亿" if cand.get("main20") else "板块资金待确认"
    if entry_type == "底部反转":
        reason = f"底部反转（ETF站上5日线后放量突破{trigger}确认），{flow_note}"
    elif order_type == "stop":
        reason = f"右侧突破（ETF价站上{trigger}放量确认）分批低吸，{flow_note}"
    else:
        reason = f"回踩20日线（ETF价{trigger}）分批低吸，{flow_note}"
    order = {
        "id": f"buy-{title_date}-{cand['code']}",
        "side": "buy",
        "code": cand["code"], "name": cand["name"], "board": cand["board"],
        "trigger": trigger, "stop": stop, "order_type": order_type,
        "budget": round(budget, 2),
        "plan_type": "pullback",
        "hold_days_limit": HOLD_LIMITS["pullback"],
        "reason": reason,
        "expires_at": title_date,
        "source": f"低吸候选·{entry_type}",
        "meta": {
            "close": cand["close"], "ma20": cand["ma20"], "low20": cand["low20"],
            "pct": cand["pct"], "ret5": cand["ret5"], "vol_ratio": cand["vol_ratio"],
            "entry_type": entry_type, "order_type": order_type,
        },
    }
    state.setdefault("pending", []).append(order)
    created.append(order)
    return created


def _buy_fill_price(order: dict, bar: dict) -> float | None:
    """Conservative fill: touched trigger, gap-down fills at open, gap-up no fill.

    Limit orders (回踩) need low <= trigger; stop orders (右侧突破) need high >= trigger
    and fill conservatively at max(open, trigger).
    """
    trigger = _f(order.get("trigger"))
    op, hi, lo = _f(bar.get("open")), _f(bar.get("high")), _f(bar.get("low"))
    if not trigger:
        return None
    order_type = str(order.get("order_type") or "limit")
    if order_type == "stop":
        if not hi or hi < trigger:
            return None
        # Breakout stop order: if it gap-opens above trigger, pay the open (worse fill).
        return op if (op and op > trigger) else trigger
    if not lo:
        return None
    if lo > trigger:
        return None
    if op and op <= trigger:
        return op
    if hi >= trigger:
        return trigger
    return None


def _sell_fill_price(trigger: float, bar: dict) -> float | None:
    op, lo = _f(bar.get("open")), _f(bar.get("low"))
    if not trigger or not lo:
        return None
    if lo > trigger:
        return None
    if op and op < trigger:
        return op
    return trigger


def _execute_orders(state: dict, quotes: dict[str, dict], session: str, board_date: str) -> list[dict]:
    actions: list[dict] = []
    trades = load_trades()
    remaining = []
    for order in state.get("pending", []):
        code = _order_code(order)
        q = quotes.get(code) or {}
        qdate = str(q.get("date") or "")
        # Only execute against a bar for the current closed/partial session.
        if not q or (board_date and qdate and qdate != board_date):
            if order.get("side") == "buy" and str(order.get("expires_at") or "") and str(order.get("expires_at")) < board_date:
                continue
            remaining.append(order)
            continue
        if order.get("side") == "buy":
            fill = _buy_fill_price(order, q)
            if fill is None:
                if str(order.get("expires_at") or "") and str(order.get("expires_at")) < board_date:
                    continue
                remaining.append(order)
                continue
            fill = round(fill * (1 + SLIPPAGE), 4)
            nav = _f(state.get("nav"), INITIAL_CAPITAL)
            cash = _f(state.get("cash"), INITIAL_CAPITAL)
            budget = min(_f(order.get("budget"), nav * MAX_POSITION_PCT), max(0.0, cash - nav * MIN_CASH_PCT))
            if budget < 5000:
                remaining.append(order)
                continue
            shares = int(math.floor(budget / (fill * (1 + COMMISSION)) / 100) * 100)
            if shares <= 0:
                remaining.append(order)
                continue
            cost_total = shares * fill * (1 + COMMISSION)
            if cost_total > cash:
                continue
            state["cash"] = round(cash - cost_total, 2)
            avg_cost = round(cost_total / shares, 4)
            buy_date = board_date or qdate or _today_cst()
            hold_limit = int(order.get("hold_days_limit") or HOLD_LIMITS.get(order.get("plan_type"), 10))
            holding = {
                "code": code, "name": order.get("name"), "board": order.get("board"),
                "shares": shares, "cost": avg_cost, "buy_price": fill,
                "buy_date": buy_date, "hold_days_limit": hold_limit,
                "hold_deadline": _next_deadline(buy_date, hold_limit),
                "stop": round(_f(order.get("stop")), 3),
                "plan_type": order.get("plan_type") or "pullback",
                "source": order.get("source") or "",
                "reason": order.get("reason") or "",
                "last_price": fill, "last_date": qdate,
            }
            state.setdefault("holdings", []).append(holding)
            state["today_new_buys"] = int(state.get("today_new_buys") or 0) + 1
            trade = {
                "date": buy_date, "time": datetime.now(sources.CST).strftime("%H:%M"),
                "session": session, "side": "buy", "code": code, "name": order.get("name"),
                "board": order.get("board"), "shares": shares, "price": round(fill, 4),
                "amount": round(cost_total, 2), "fee": round(shares * fill * COMMISSION, 2),
                "net_pnl": None, "reason": order.get("reason"),
            }
            trades.append(trade)
            action = {
                "date": buy_date, "session": session, "action": "买入成交",
                "code": code, "name": order.get("name"), "board": order.get("board"),
                "shares": shares, "price": round(fill, 4), "amount": round(cost_total, 2),
                "stop": holding["stop"], "reason": order.get("reason"),
            }
            actions.append(action)
            state.setdefault("today_actions", []).append(action)
            continue
        # sell / stop
        holding = next((h for h in state.get("holdings", []) if str(h.get("code")).lower() == code), None)
        if not holding:
            continue
        if str(holding.get("buy_date") or "") == str(board_date or qdate):
            # T+1: cannot sell on the buy date; keep the stop for the next session
            remaining.append(order)
            continue
        fill = _sell_fill_price(_f(order.get("trigger")), q)
        if fill is None:
            remaining.append(order)
            continue
        fill = round(fill * (1 - SLIPPAGE), 4)
        shares = int(holding.get("shares") or 0)
        proceeds = round(shares * fill * (1 - COMMISSION), 2)
        cost_total = _f(holding.get("cost")) * shares
        pnl = round(proceeds - cost_total, 2)
        state["cash"] = round(_f(state.get("cash")) + proceeds, 2)
        state["holdings"] = [h for h in state.get("holdings", []) if str(h.get("code")).lower() != code]
        trade = {
            "date": board_date or qdate, "time": datetime.now(sources.CST).strftime("%H:%M"),
            "session": session, "side": "sell", "code": code, "name": holding.get("name"),
            "board": holding.get("board"), "shares": shares, "price": round(fill, 4),
            "amount": proceeds, "fee": round(shares * fill * COMMISSION, 2),
            "net_pnl": pnl, "net_pnl_pct": round((fill / _f(holding.get("cost")) - 1) * 100, 2) if _f(holding.get("cost")) else None,
            "reason": order.get("reason") or "止损/到期",
        }
        trades.append(trade)
        action = {
            "date": board_date or qdate, "session": session, "action": "卖出成交",
            "code": code, "name": holding.get("name"), "board": holding.get("board"),
            "shares": shares, "price": round(fill, 4), "amount": proceeds, "pnl": pnl,
            "reason": order.get("reason") or "止损/到期",
        }
        actions.append(action)
        state.setdefault("today_actions", []).append(action)
    state["pending"] = remaining
    _ensure_stop_orders(state)
    save_trades(trades)
    return actions


def execute_for_session(state: dict, quotes: dict[str, dict], session: str,
                        board_date: str, title_date: str, regime: dict | None = None) -> list[dict]:
    """Run pending triggers/stops (not in premarket), handle expiry at evening."""
    actions: list[dict] = []
    if session == "premarket":
        return actions
    _ensure_stop_orders(state)
    actions.extend(_execute_orders(state, quotes, session, board_date))
    # Expiry check: swing plans that failed by their holding window are closed at close.
    if session in ("evening", "postmarket", "midday"):
        for h in list(state.get("holdings", [])):
            code = str(h.get("code") or "").lower()
            limit = int(h.get("hold_days_limit") or 10)
            held = _business_days(h.get("buy_date"), board_date)
            if held < limit:
                continue
            q = quotes.get(code) or {}
            price = _f(q.get("close"), _f(h.get("last_price")))
            cost = _f(h.get("cost"))
            pnl_pct = (price / cost - 1) * 100 if cost and price else 0
            if pnl_pct <= 0:
                prev = state.get("cash")
                proceeds = round(_f(h.get("shares")) * price * (1 - SLIPPAGE) * (1 - COMMISSION), 2)
                state["cash"] = round(_f(prev) + proceeds, 2)
                state["holdings"] = [x for x in state.get("holdings", []) if str(x.get("code")).lower() != code]
                action = {
                    "date": board_date or _today_cst(), "session": session, "action": "到期卖出",
                    "code": code, "name": h.get("name"), "board": h.get("board"),
                    "shares": h.get("shares"), "price": round(price, 4),
                    "pnl": round(proceeds - cost * _f(h.get("shares")), 2),
                    "reason": f"持有{limit}个交易日仍未兑现，按纪律退出",
                }
                state.setdefault("today_actions", []).append(action)
                actions.append(action)
    return actions


def refresh_after_actions(state: dict, quotes: dict[str, dict], board_date: str) -> None:
    valuate(state, quotes, date=board_date or _today_cst())
    state["today_actions"] = [a for a in state.get("today_actions", []) if a.get("date") == (_today_cst() if not board_date else board_date)]


def snapshot_history(state: dict, session: str, date: str, hs300_pct: float | None = None) -> None:
    """Append a NAV snapshot once per session/date and update benchmark NAV."""
    history = load_history()
    pos = _f(state.get("initial_capital"), INITIAL_CAPITAL)
    nav = _f(state.get("nav"), pos)
    if hs300_pct is not None and session in ("premarket", "midday", "evening", "postmarket"):
        last = next((h for h in reversed(history) if h.get("date") == date and h.get("session") == "premarket" and "benchmark_nav" in h), None)
        pass
    record = {
        "date": date, "session": session,
        "time": datetime.now(sources.CST).strftime("%H:%M"),
        "nav": round(nav, 2), "cash": round(_f(state.get("cash")), 2),
        "market_value": round(_f(state.get("market_value")), 2),
        "pnl_pct": round((nav / pos - 1) * 100, 2) if pos else 0.0,
        "holdings": [{"code": h.get("code"), "name": h.get("name"), "shares": h.get("shares"),
                      "cost": h.get("cost"), "last_price": h.get("last_price")}
                     for h in state.get("holdings", [])],
    }
    if hs300_pct is not None:
        record["hs300_pct"] = round(float(hs300_pct), 2)
    # keep one snapshot per date+session, overwriting earlier same-session entry
    history = [h for h in history if not (h.get("date") == date and h.get("session") == session)]
    history.append(record)
    save_history(history)


def _max_drawdown(history: list[dict]) -> float:
    peak = 0.0
    mdd = 0.0
    for h in history:
        nav = _f(h.get("nav"))
        if nav <= 0:
            continue
        peak = max(peak, nav)
        if peak:
            mdd = min(mdd, nav / peak - 1)
    return round(mdd * 100, 2)


def stats() -> dict:
    state = load_state()
    history = load_history()
    trades = load_trades()
    pos = _f(state.get("initial_capital"), INITIAL_CAPITAL)
    nav = _f(state.get("nav"), pos)
    sells = [t for t in trades if t.get("side") == "sell" and t.get("net_pnl") is not None]
    wins = [t for t in sells if _f(t.get("net_pnl")) > 0]
    losses = [t for t in sells if _f(t.get("net_pnl")) <= 0]
    avg_win = (sum(_f(t.get("net_pnl")) for t in wins) / len(wins)) if wins else None
    avg_loss = (sum(_f(t.get("net_pnl")) for t in losses) / len(losses)) if losses else None
    # Benchmark NAV is updated once per board date, so stats must use that single
    # cumulative series instead of multiplying every session's duplicate pct.
    bench = _f(state.get("benchmark_nav"), 1.0)
    bench_ret = round((bench - 1) * 100, 2) if bench else 0.0
    returns = [h for h in history if h.get("session") in ("premarket", "evening", "postmarket")]
    by_horizon = {}
    for horizon in (5, 10, 20):
        vals = []
        if len(returns) > horizon:
            base = returns[0]
            for i in range(horizon, len(returns)):
                prev = returns[i - horizon]
                if _f(prev.get("nav")) and _f(returns[i].get("nav")):
                    vals.append(round((_f(returns[i]["nav"]) / _f(prev["nav"]) - 1) * 100, 2))
        by_horizon[f"ret_{horizon}d"] = {
            "n": len(vals),
            "win_rate": round(sum(1 for x in vals if x > 0) / len(vals) * 100, 1) if vals else None,
            "avg_pct": round(sum(vals) / len(vals), 2) if vals else None,
        }
    return {
        "nav": round(nav, 2), "pnl_pct": round((nav / pos - 1) * 100, 2) if pos else 0.0,
        "benchmark_pct": bench_ret,
        "excess_pct": round(((nav / pos - 1) * 100 if pos else 0.0) - bench_ret, 2),
        "cash_pct": round(_f(state.get("cash")) / nav * 100, 1) if nav else 0.0,
        "positions": len(state.get("holdings", [])),
        "trades": len(trades), "closed_trades": len(sells),
        "win_rate": round(len(wins) / len(sells) * 100, 1) if sells else None,
        "avg_win": round(avg_win, 2) if avg_win is not None else None,
        "avg_loss": round(avg_loss, 2) if avg_loss is not None else None,
        "payoff": round(avg_win / abs(avg_loss), 2) if avg_win and avg_loss else None,
        "max_drawdown_pct": _max_drawdown(history),
        "horizons": by_horizon,
        "history_points": len(history),
    }


def summary_for_llm(state: dict) -> dict:
    """Compact portfolio block injected into the LLM context."""
    holdings = []
    for h in state.get("holdings", []):
        cost = _f(h.get("cost"))
        px = _f(h.get("last_price"), cost)
        holdings.append({
            "code": h.get("code"), "name": h.get("name"), "board": h.get("board"),
            "shares": h.get("shares"), "cost": round(cost, 3), "price": round(px, 3),
            "pnl_pct": round((px / cost - 1) * 100, 2) if cost and px else None,
            "buy_date": h.get("buy_date"), "hold_days_limit": h.get("hold_days_limit"),
            "hold_deadline": h.get("hold_deadline"), "stop": h.get("stop"),
            "plan_type": h.get("plan_type"), "reason": h.get("reason"),
        })
    return {
        "nav": state.get("nav"), "initial_capital": state.get("initial_capital"),
        "cash": state.get("cash"), "holdings": holdings,
        "pending": state.get("pending", []),
        "today_actions": state.get("today_actions", []),
        "today_new_buys": state.get("today_new_buys", 0),
        "rules": {
            "max_positions": MAX_POSITIONS, "max_position_pct": MAX_POSITION_PCT,
            "min_cash_pct": MIN_CASH_PCT, "max_new_buys_per_day": MAX_NEW_BUYS_PER_DAY,
            "etf_only": True, "exclude_588": True,
        },
    }


def prune_actions(state: dict, date: str) -> None:
    """Drop action records that do not belong to the current session date."""
    if not date:
        return
    state["today_actions"] = [a for a in state.get("today_actions", [])
                              if str(a.get("date") or "") == date]


def action_lines(state: dict, session: str, date: str = "") -> list[str]:
    """Human-readable today's actions for 01 操作清单 / 07 今日调仓."""
    actions = state.get("today_actions") or []
    if date:
        actions = [a for a in actions if str(a.get("date") or "") == date]
    lines = []
    for a in actions:
        side = a.get("action") or ""
        if "买入" in side:
            lines.append(
                f"未持有｜{a.get('name')}（{a.get('code')}）：{side} {a.get('shares')}份@{a.get('price')}，"
                f"止损{a.get('stop')}；{a.get('reason','')}"
            )
        elif "卖出" in side or "到期" in side:
            lines.append(
                f"已持有｜{a.get('name')}（{a.get('code')}）：{side}@{a.get('price')}，盈亏{a.get('pnl')}；{a.get('reason','')}"
            )
    for o in state.get("pending", []):
        if o.get("side") == "buy":
            lines.append(
                f"未持有｜{o.get('name')}（{o.get('code')}）：条件单，触及{o.get('trigger')}买入"
                f"（上限约{_f(o.get('budget'))/10000:.0f}万），止损{o.get('stop')}"
            )
    if not lines:
        if state.get("holdings"):
            return ["今天不调仓，继续持有现有持仓（无新挂单，也不主动换股）"]
        return ["当前空仓，现金等待条件触发（今天不调仓）"]
    return lines


def _portfolio_section(state: dict, session: str, date: str = "") -> str:
    """Render 07 理想持仓 as a continuous portfolio ledger section."""
    pos = _f(state.get("initial_capital"), INITIAL_CAPITAL)
    nav = _f(state.get("nav"), pos)
    cash = _f(state.get("cash"), pos)
    mv = _f(state.get("market_value"), 0.0)
    total_pct = (nav / pos - 1) * 100 if pos else 0
    lines = ["## 07 理想持仓", ""]
    lines.append(
        f"- **组合总览**：总资产 {nav/10000:.1f}万｜现金 {cash/10000:.1f}万（{cash/nav*100 if nav else 0:.0f}%）｜"
        f"持仓 {mv/10000:.1f}万（{len(state.get('holdings', []))}只）｜累计 {total_pct:+.2f}%"
    )
    lines.append("- **持仓延续**：")
    holdings = state.get("holdings", [])
    if holdings:
        for h in holdings:
            cost = _f(h.get("cost"))
            px = _f(h.get("last_price"), cost)
            pnl = (px / cost - 1) * 100 if cost and px else 0
            weight = (_f(h.get("shares")) * px / nav * 100) if nav else 0
            held = _business_days(h.get("buy_date"), state.get("last_valuation_date") or _today_cst())
            limit = int(h.get("hold_days_limit") or 10)
            lines.append(
                f"  - {h.get('name')}（{h.get('code')}）：{weight:.1f}%｜成本{cost:.3f}｜现价{px:.3f}｜"
                f"浮盈{pnl:+.2f}%｜持有{held}/{limit}日｜止损{_f(h.get('stop')):.3f}"
            )
    else:
        lines.append("  - 当前空仓（现金等待触发）")
    lines.append("- **今日调仓**：")
    actions = state.get("today_actions") or []
    if date:
        actions = [a for a in actions if str(a.get("date") or "") == date]
    for a in actions:
        lines.append(
            f"  - {a.get('action')}｜{a.get('name')}（{a.get('code')}）｜"
            f"{a.get('price') or a.get('trigger')}｜{a.get('reason','')}"
        )
    for o in state.get("pending", []):
        if o.get("side") == "buy":
            lines.append(f"  - 挂单买入｜{o.get('name')}（{o.get('code')}）｜触发{o.get('trigger')}｜止损{o.get('stop')}｜{o.get('reason','')}")
    if not actions and not any(o.get("side") == "buy" for o in state.get("pending", [])):
        lines.append("  - 今天不需要操作")
    lines.append("- **今日无需操作**：")
    hold_lines = [
        f"{h.get('name')}（{h.get('code')}）" for h in holdings
    ]
    lines.append("  - " + ("继续持有 " + "、".join(hold_lines) if hold_lines else "无"))
    lines.append("- **失效与风险**：")
    if holdings:
        for h in holdings:
            deadline = h.get("hold_deadline") or ""
            lines.append(
                f"  - {h.get('name')}（{h.get('code')}）：跌破{_f(h.get('stop')):.3f}无条件止损；"
                f"持有到期{deadline}仍未兑现则检查退出"
            )
    else:
        lines.append("  - 空仓无持仓风险；新挂单未触发前不产生亏损")
    lines.append("- **理想持仓表**：")
    for h in holdings:
        cost = _f(h.get("cost"))
        px = _f(h.get("last_price"), cost)
        weight = (_f(h.get("shares")) * px / nav * 100) if nav else 0
        lines.append(f"  - 进攻：{h.get('name')} {weight:.1f}%（持有中）")
    lines.append(f"  - 现金：{cash/nav*100 if nav else 0:.0f}%")
    lines.append(f"  - 合计：100%（实投≤{100 - cash/nav*100 if nav else 0:.0f}%）")
    return "\n".join(lines)


def apply_to_report(body: str, state: dict, session: str, date: str = "") -> str:
    """Replace 07 with the deterministic ledger and align 01 actions with it.

    The LLM's prose in 01/05/06 is still kept; only 07 and the 操作清单 bullets are
    overwritten so the reader can follow the model portfolio without contradictions.
    """
    if not body:
        return body
    section = _portfolio_section(state, session, date)
    body = re.sub(r"(?ms)^##\s*07[^\n]*\n.*?(?=^##\s\d|\Z)", section + "\n\n", body)
    if "## 07" not in body:
        footer = "\n*自动生成，仅供研究，不构成买卖建议。*"
        if body.rstrip().endswith(footer.strip()):
            body = body.rstrip()[: -len(footer.strip())].rstrip() + "\n\n" + section + "\n\n" + footer.strip() + "\n"
        else:
            body = body.rstrip() + "\n\n" + section + "\n"
    acts = action_lines(state, session, date)
    block = "\n".join(f"- {x}" for x in acts)
    # Replace existing 操作清单 block inside 01 if present.
    pat = r"(?ms)(^\**\s*(?:操作清单|下午操作|今日操作|持仓动作)[^\n]*\n)(?:.*?)(?=^\**\s*(?:全局风险|$)|^##\s|\Z)"
    if re.search(pat, body):
        label = "下午操作" if session == "midday" else "操作清单"
        body = re.sub(pat, f"**{label}**\n{block}\n", body, count=1)
    else:
        # If the model omitted the block, insert before 02.
        m = re.search(r"(?m)^##\s*02", body)
        extra = f"\n**操作清单**\n{block}\n"
        if m:
            body = body[:m.start()] + extra + "\n" + body[m.start():]
    return body


def record_benchmark(state: dict, hs300_pct: float | None, board_date: str) -> None:
    """Update benchmark NAV once per board date (used for excess return stats)."""
    if hs300_pct is None or not board_date:
        return
    if state.get("benchmark_date") == board_date:
        return
    prev = _f(state.get("benchmark_nav"), 1.0)
    state["benchmark_nav"] = round(prev * (1 + float(hs300_pct) / 100), 6)
    state["benchmark_date"] = board_date
