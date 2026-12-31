"""Free data fetchers for the sector brief (stdlib + curl only).

Primary board data: Tencent rank API (stable, 124 sub-industries + 800+ concepts).
Market breadth / limit-up: Eastmoney push2ex (fallback: mark as missing).
News: Sina 7x24, Wallstreetcn live, CLS telegraph (signed).
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"
CURL = shutil.which("curl.exe") or shutil.which("curl") or "curl"
# --ssl-no-revoke is a Windows schannel flag; Linux curl rejects it.
_CURL_EXTRA: list[str] = []
if "windows" in sys.platform.lower():
    _CURL_EXTRA = ["--ssl-no-revoke"]


class FetchError(RuntimeError):
    pass


def http(url: str, headers: dict | None = None, timeout: int = 20, tries: int = 4) -> bytes:
    cmd = [CURL, "-sS", "--compressed", *_CURL_EXTRA, "-m", str(timeout), "-A", UA]
    for key, value in (headers or {}).items():
        cmd += ["-H", f"{key}: {value}"]
    cmd.append(url)
    last = ""
    for attempt in range(tries):
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout + 10)
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout
        last = proc.stderr.decode("utf-8", "replace").strip()[:200] or f"exit {proc.returncode}"
        time.sleep(0.5 * (attempt + 1))
    raise FetchError(f"{last} <- {url[:90]}")


def http_with_files(url: str, body_file, header_file, timeout: int = 180, tries: int = 2) -> bytes:
    """POST a file body with headers read from a curl header file (keeps secrets off argv)."""
    cmd = [CURL, "-sS", "--compressed", *_CURL_EXTRA, "-m", str(timeout), "-A", UA,
           "-X", "POST", "--data-binary", f"@{body_file}", "-H", f"@{header_file}", url]
    last = ""
    for attempt in range(tries):
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout + 15)
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout
        last = proc.stderr.decode("utf-8", "replace").strip()[:200] or f"exit {proc.returncode}"
        time.sleep(1.0 * (attempt + 1))
    raise FetchError(f"llm request failed: {last}")


def get_json(url: str, headers: dict | None = None, **kwargs):
    raw = http(url, headers=headers, **kwargs).decode("utf-8", "replace").strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise FetchError(f"not json ({raw[:80]!r}) <- {url[:80]}") from exc


def _f(value, default=0.0) -> float:
    try:
        if value in (None, "", "-"):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------- boards

def _tencent_board(board_type: str) -> list[dict]:
    rows, offset = [], 0
    while offset < 1200:
        q = urllib.parse.urlencode({
            "board_type": board_type, "sort_type": "price", "direct": "down",
            "offset": str(offset), "count": "200",
        })
        data = get_json("https://proxy.finance.qq.com/cgi/cgi-bin/rank/pt/getRank?" + q)
        payload = data.get("data") or {}
        block = payload.get("rank_list") or []
        if not block:
            break
        rows.extend(block)
        total = int(_f(payload.get("total"), 0)) or 0
        offset += len(block)
        if total and offset >= total:
            break
        time.sleep(0.25)
    out = []
    for row in rows:
        zgb = str(row.get("zgb") or "0/0")
        up, _, total_n = zgb.partition("/")
        leader = row.get("lzg") or {}
        out.append({
            "code": row.get("code"),
            "name": str(row.get("name") or "").strip(),
            "pct": _f(row.get("zdf")),
            "pct5": _f(row.get("zdf_d5")),
            "pct20": _f(row.get("zdf_d20")),
            # Tencent money fields are in 万元; store 亿元
            "main": round(_f(row.get("zljlr")) / 1e4, 2),
            "main5": round(_f(row.get("zljlr_d5")) / 1e4, 2),
            "main20": round(_f(row.get("zljlr_d20")) / 1e4, 2),
            "up": int(_f(up, 0)),
            "total": int(_f(total_n, 0)),
            "leader": str(leader.get("name") or ""),
            "leader_pct": _f(leader.get("zdf")),
            "turnover": round(_f(row.get("turnover")) / 1e4, 1),
        })
    return out


def fetch_industries() -> list[dict]:
    """All second-level industries (124 on Tencent)."""
    return _tencent_board("hy2")


def fetch_concepts() -> list[dict]:
    """All concepts (800+)."""
    return _tencent_board("gn")


def _em_board(kind: str) -> list[dict]:
    rows = []
    for pn in range(1, 8):
        q = urllib.parse.urlencode({
            "pn": str(pn), "pz": "100", "po": "1", "np": "1",
            "ut": "b2884a393a59ad64002292a3e90d46a5", "fltt": "2", "invt": "2",
            "fid": "f3", "fs": f"m:90 t:{kind}",
            "fields": "f12,f14,f3,f62,f164,f104,f105,f136,f140",
        })
        data = get_json("https://push2.eastmoney.com/api/qt/clist/get?" + q,
                        {"Referer": "https://quote.eastmoney.com/"})
        payload = data.get("data") or {}
        block = payload.get("diff") or []
        if isinstance(block, dict):
            block = list(block.values())
        if not block:
            break
        for item in block:
            rows.append({
                "code": item.get("f12"),
                "name": str(item.get("f14") or "").strip(),
                "pct": _f(item.get("f3")),
                "main": round(_f(item.get("f62")) / 1e8, 2),
                "main5": round(_f(item.get("f164")) / 1e8, 2),
                "up": int(_f(item.get("f104"), 0)),
                "down": int(_f(item.get("f105"), 0)),
                "leader": str(item.get("f140") or ""),
            })
        if pn * 100 >= int(_f(payload.get("total"), 0)):
            break
        time.sleep(0.6)
    return rows


# ---------------------------------------------------------------- market

INDEX_CODES = [
    ("上证指数", "sh000001"),
    ("深证成指", "sz399001"),
    ("创业板指", "sz399006"),
    ("科创50", "sh000688"),
    ("沪深300", "sh000300"),
    ("上证50", "sh000016"),
    ("中证1000", "sh000852"),
    ("中证红利", "sh000922"),
]


def fetch_indices() -> list[dict]:
    symbols = ",".join(code for _, code in INDEX_CODES)
    raw = http("https://qt.gtimg.cn/q=" + symbols).decode("gbk", "replace")
    found = {}
    for chunk in raw.split(";"):
        if "~" not in chunk:
            continue
        parts = chunk.split("=", 1)[-1].strip().strip('"').split("~")
        if len(parts) < 35:
            continue
        found[parts[2]] = parts
    out = []
    for name, symbol in INDEX_CODES:
        parts = found.get(symbol[2:])
        if not parts:
            continue
        amount = None
        for token in parts:
            if token.count("/") == 2:
                bits = token.split("/")
                try:
                    amount = float(bits[2])
                except (ValueError, IndexError):
                    amount = None
                break
        out.append({
            "name": name,
            "code": symbol,
            "price": _f(parts[3]),
            "pct": _f(parts[32]),
            "amount": amount,  # 元
            "time": parts[30] if len(parts) > 30 else "",
        })
    return out


def fetch_index_pct_history(days: int = 6) -> dict[str, list[float]]:
    """Daily pct change for our tracked indices via Sina (for style leadership trends)."""
    out: dict[str, list[float]] = {}

    def _one(pair: tuple[str, str]) -> tuple[str, list[float]] | None:  # noqa: E306
        name, symbol = pair
        try:
            q = urllib.parse.urlencode({
                "symbol": symbol, "scale": "240", "ma": "no", "datalen": str(days + 1),
            })
            raw = http("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData?" + q)
            rows = json.loads(raw.decode("utf-8", "replace").strip() or "[]")
            closes = [float(r["close"]) for r in rows if r.get("close")]
            pcts = [round((closes[i] / closes[i - 1] - 1) * 100, 2) for i in range(1, len(closes))]
            return (name, pcts) if pcts else None
        except Exception as exc:  # noqa: BLE001 - per-index best effort
            print(f"[index-flow] {name} failed: {exc}", flush=True)
            return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(INDEX_CODES))) as ex:
        for res in ex.map(_one, INDEX_CODES):
            if res:
                out[res[0]] = res[1]
    return out


INDEX_FLOW_CODES = [
    ("上证指数", "1.000001"),
    ("深证成指", "0.399001"),
    ("创业板指", "0.399006"),
]


def _market_flow_from_industries() -> dict | None:
    """Fallback market money-flow proxy: sum of Tencent industry main inflows (124 industries).

    The Tencent rank API works from CI runners; summing all industries' main/main5/main20
    closely tracks the market-wide main net inflow (verified within a few 亿 vs Eastmoney).
    """
    try:
        rows = fetch_industries()
    except Exception:  # noqa: BLE001
        return None
    if not rows:
        return None
    main = sum(r.get("main") or 0 for r in rows)
    main5 = sum(r.get("main5") or 0 for r in rows)
    main20 = sum(r.get("main20") or 0 for r in rows)
    top_in = sorted(rows, key=lambda r: -(r.get("main") or 0))[:5]
    top_out = sorted(rows, key=lambda r: (r.get("main") or 0))[:5]
    return {
        "source": "industry_sum",
        "main_yi": round(main, 1),
        "main5_yi": round(main5, 1),
        "main20_yi": round(main20, 1),
        "top_in": [{"name": r["name"], "main_yi": r.get("main")} for r in top_in],
        "top_out": [{"name": r["name"], "main_yi": r.get("main")} for r in top_out],
    }


def fetch_index_moneyflow() -> list[dict]:
    """Main-force money flow for the three major A-share indices (Eastmoney fflow kline).

    Falls back to a market-wide industry-sum proxy (see fetch_global_markets) when Eastmoney
    is blocked from the runner. Returns per-index main/super/large and 3-day main sum (亿).
    """
    def _one(pair: tuple[str, str]) -> dict | None:
        name, secid = pair
        for host in ("push2.eastmoney.com", "push2delay.eastmoney.com"):
            try:
                u = (f"https://{host}/api/qt/stock/fflow/kline/get?"
                     f"lmt=5&klt=101&secid={secid}&fields1=f1,f2,f3,f7&"
                     "fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65")
                data = get_json(u, {"Referer": "https://quote.eastmoney.com/"}, timeout=15)
                klines = ((data.get("data") or {}).get("klines")) or []
                rows = []
                for k in klines:
                    parts = str(k).split(",")
                    if len(parts) >= 6:
                        try:
                            rows.append({"date": parts[0], "main": float(parts[1]),
                                         "small": float(parts[6]) if len(parts) > 6 else 0.0,
                                         "medium": float(parts[4]) if len(parts) > 4 else 0.0,
                                         "large": float(parts[3]) if len(parts) > 3 else 0.0,
                                         "super": float(parts[2]) if len(parts) > 2 else 0.0})
                        except ValueError:
                            continue
                if not rows:
                    continue
                last = rows[-1]
                return {
                    "name": name,
                    "date": last["date"],
                    "main_yi": round(last["main"] / 1e8, 1),
                    "super_yi": round(last["super"] / 1e8, 1),
                    "large_yi": round(last["large"] / 1e8, 1),
                    "main3_yi": round(sum(r["main"] for r in rows[-3:]) / 1e8, 1),
                }
            except Exception as exc:  # noqa: BLE001 - try next host
                print(f"[index-flow] {name}@{host} failed: {exc}", flush=True)
                continue
        return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(INDEX_FLOW_CODES))) as ex:
        return [r for r in ex.map(_one, INDEX_FLOW_CODES) if r]


ETF_SHARE_CODES = [
    ("沪深300ETF", "1.510300"),
    ("沪深300ETF华夏", "1.510330"),
    ("上证50ETF", "1.510050"),
    ("中证500ETF", "1.510500"),
    ("创业板ETF", "0.159915"),
    ("科创50ETF", "1.588000"),
]


def _sse_etf_shares(date_str: str) -> dict[str, float]:
    """SSE official ETF share table for one date (YYYY-MM-DD): code -> shares (份).

    Called via curl against query.sse.com.cn so it works on CI runners too.
    """
    try:
        q = urllib.parse.urlencode({
            "isPagination": "true", "pageHelp.pageSize": "10000", "pageHelp.pageNo": "1",
            "pageHelp.beginPage": "1", "pageHelp.cacheSize": "1", "pageHelp.endPage": "1",
            "sqlId": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L", "STAT_DATE": date_str,
        })
        raw = http("https://query.sse.com.cn/commonQuery.do?" + q,
                   {"Referer": "https://www.sse.com.cn/"}, timeout=20)
        data = json.loads(raw.decode("utf-8", "replace"))
        out: dict[str, float] = {}
        for row in data.get("result") or []:
            code = str(row.get("SEC_CODE") or "").zfill(6)
            vol = row.get("TOT_VOL")
            if code and vol not in (None, ""):
                try:
                    # TOT_VOL is in 万份 on the SSE table; convert to 份
                    out[code] = float(vol) * 1e4
                except (TypeError, ValueError):
                    continue
        return out
    except Exception as exc:  # noqa: BLE001
        print(f"[etf] sse {date_str} failed: {exc}", flush=True)
        return {}


def fetch_etf_shares(state_path) -> dict:
    """Broad-based ETF total shares + day-over-day change (state-team proxy).

    Primary: SSE official ETF share table for today (or latest available day) minus the
    previous trading day's table. Fallback: Eastmoney f85 quote minus prior snapshot
    persisted in state_path.
    """
    out = {"rows": [], "total_change_yi": None, "date": datetime.now(CST).strftime("%Y-%m-%d")}
    today = datetime.now(CST).replace(hour=0, minute=0, second=0, microsecond=0)

    # Find the latest SSE date with data (today may not be published yet) and the day before.
    cur_map: dict[str, float] = {}
    prev_map: dict[str, float] = {}
    cur_date = ""
    for off in (0, 1, 2, 3, 4):
        d = (today - timedelta(days=off)).strftime("%Y-%m-%d")
        m = _sse_etf_shares(d)
        if m:
            if not cur_date:
                cur_date, cur_map = d, m
            else:
                prev_map = m
                break
    if cur_map:
        out["date"] = cur_date

    # Prior snapshot fallback (for change when SSE lacks previous day).
    prev_snap: dict = {}
    try:
        if state_path and state_path.exists():
            prev_snap = json.loads(state_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        prev_snap = {}
    prev_rows = {r["name"]: r for r in (prev_snap.get("rows") or [])} if isinstance(prev_snap, dict) else {}
    prev_shares_by_code = {str(r.get("code")): float(r.get("shares_yi")) for r in prev_rows.values() if r.get("code") and r.get("shares_yi")}

    total_change = 0.0
    has_change = False
    for name, secid in ETF_SHARE_CODES:
        code = secid.split(".")[-1]
        shares = 0.0
        price = 0.0
        is_sz = code.startswith(("15", "16", "18"))
        # SSE official table (SZ codes are not in it)
        if not is_sz and code in cur_map:
            shares = cur_map[code]
        # Eastmoney live quote fallback (f85 total shares, f43 price in 0.001)
        if not shares:
            for host in ("push2.eastmoney.com", "push2delay.eastmoney.com"):
                try:
                    u = f"https://{host}/api/qt/stock/get?secid={secid}&fields=f57,f58,f43,f60,f85,f116"
                    data = get_json(u, {"Referer": "https://quote.eastmoney.com/"}, timeout=15).get("data") or {}
                    shares = float(data.get("f85") or 0)
                    price = float(data.get("f43") or 0) / 1000.0
                    if shares:
                        break
                except Exception as exc:  # noqa: BLE001
                    print(f"[etf] {name}@{host} failed: {exc}", flush=True)
        if not shares:
            continue
        row = {"name": name, "code": code, "price": round(price, 3),
               "shares_yi": round(shares / 1e8, 1)}
        # day-over-day change: SSE previous-day table first, then snapshot
        prev_shares = 0.0
        if not is_sz and code in prev_map:
            prev_shares = prev_map[code]
        elif code in prev_shares_by_code:
            prev_shares = prev_shares_by_code[code] * 1e8
        if prev_shares:
            chg = round((row["shares_yi"] - round(prev_shares / 1e8, 1)), 1)
            row["change_yi"] = chg
            row["change_pct"] = round(chg / (prev_shares / 1e8) * 100, 2) if prev_shares else None
            total_change += chg
            has_change = True
        out["rows"].append(row)
    if has_change:
        out["total_change_yi"] = round(total_change, 1)
    try:
        if state_path and out["rows"]:
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(json.dumps({"date": out["date"], "rows": out["rows"]}, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    return out


def fetch_breadth_and_limits() -> dict:
    result = {"up": None, "down": None, "flat": None, "zt": None, "dt": None,
              "height": None, "top_streaks": [], "date": None, "errors": []}
    try:
        data = get_json("https://push2ex.eastmoney.com/getTopicZDFenBu?ut=7eea3edcaed734bea9cbfc24409ed989&dpt=wz.ztzt")
        payload = data.get("data") or {}
        up = down = flat = 0
        for item in payload.get("fenbu") or []:
            for key, value in item.items():
                n, count = int(key), int(value)
                if n > 0:
                    up += count
                elif n < 0:
                    down += count
                else:
                    flat += count
        result.update(up=up, down=down, flat=flat, date=str(payload.get("qdate") or ""))
    except Exception as exc:  # noqa: BLE001
        result["errors"].append(f"breadth: {exc}")

    day = result["date"] or datetime.now(CST).strftime("%Y%m%d")
    try:
        q = urllib.parse.urlencode({
            "ut": "7eea3edcaed734bea9cbfc24409ed989", "dpt": "wz.ztzt",
            "Pageindex": "0", "pagesize": "5000", "sort": "zs:desc", "date": day,
        })
        y = get_json("https://push2ex.eastmoney.com/getYesterdayZTPool?" + q)
        ypool = (y.get("data") or {}).get("pool") or []
        zdps = [_f(it.get("zdp")) for it in ypool if it.get("zdp") is not None]
        if zdps:
            result["yesterday_premium"] = round(sum(zdps) / len(zdps), 2)
            result["yesterday_limit_up_n"] = len(zdps)
            result["yesterday_red_rate"] = round(sum(1 for z in zdps if z > 0) / len(zdps) * 100, 1)
            result["yesterday_limit_up_rate"] = round(sum(1 for z in zdps if z >= 9.5) / len(zdps) * 100, 1)
    except Exception as exc:  # noqa: BLE001
        result["errors"].append(f"yesterday pool: {exc}")
    for kind, pool in (("zt", "getTopicZTPool"), ("dt", "getTopicDTPool")):
        try:
            q = urllib.parse.urlencode({
                "ut": "7eea3edcaed734bea9cbfc24409ed989", "dpt": "wz.ztzt",
                "Pageindex": "0", "pagesize": "10000", "sort": "lbc:desc", "date": day,
            })
            data = get_json(f"https://push2ex.eastmoney.com/{pool}?" + q)
            payload = data.get("data") or {}
            items = payload.get("pool") or []
            count = int(_f(payload.get("tc"), len(items)))
            result[kind] = count
            if kind == "zt":
                items.sort(key=lambda it: (-int(it.get("lbc") or 0), int(it.get("fbt") or 0)))
                top = items[0] if items else None
                result["height"] = int(top.get("lbc") or 0) if top else 0
                streaks = []
                for it in items:
                    if int(it.get("lbc") or 0) < 2:
                        continue
                    stats = it.get("zttj") or {}
                    streaks.append({
                        "name": it.get("n"), "lbc": int(it.get("lbc") or 0),
                        "days": int(stats.get("days") or 0), "ct": int(stats.get("ct") or 0),
                        "industry": it.get("hybk"), "fund_yi": round(_f(it.get("fund")) / 1e8, 2),
                    })
                result["top_streaks"] = streaks[:8]
                # Industry distribution of limit-ups: where the money is chasing.
                by_ind: dict[str, int] = {}
                for it in items:
                    ind = str(it.get("hybk") or "未分类")
                    by_ind[ind] = by_ind.get(ind, 0) + 1
                result["zt_by_industry"] = sorted(by_ind.items(), key=lambda kv: -kv[1])[:8]
                # Promotion rate within the pool: how many are >=2 boards vs total.
                result["promotion"] = {
                    "two_plus": sum(1 for it in items if int(it.get("lbc") or 0) >= 2),
                    "total": len(items),
                }
        except Exception as exc:  # noqa: BLE001
            result["errors"].append(f"{kind}: {exc}")

    # Fallback when Eastmoney breadth is blocked from CI runners: sum Tencent's 124
    # industries (up/total fields). It slightly over-counts vs the market-wide number
    # (sector double counting) but preserves the up-ratio direction and fills the
    # missing 涨跌家数 so the reader is not left with "数据缺失".
    if result.get("up") is None:
        try:
            inds = fetch_industries()
            up = sum(int(r.get("up") or 0) for r in inds)
            tot = sum(int(r.get("total") or 0) for r in inds)
            if up and tot:
                result["up"] = up
                result["down"] = max(0, tot - up)
                result["flat"] = 0
                result["breadth_source"] = "tencent_industry_sum"
                result["breadth_up_ratio"] = round(up / tot * 100, 1)
        except Exception as exc:  # noqa: BLE001
            result["errors"].append(f"breadth fallback: {exc}")
    return result


# ---------------------------------------------------------------- global / cross-asset

# Tencent global symbols. hf_* rows: price, pct, bid, ask, high, low, time, prev_settle, prev_close, ...
# us*/hk* rows are ~-delimited: [3]=price, [4]=prev_close, [31]=time, [32]=pct.
GLOBAL_FUTURES = [
    ("WTI原油", "hf_CL", "美元/桶"),
    ("布伦特原油", "hf_OIL", "美元/桶"),
    ("COMEX黄金", "hf_GC", "美元/盎司"),
    ("COMEX白银", "hf_SI", "美元/盎司"),
    ("COMEX铜", "hf_HG", "美分/磅"),
    ("标普500期货", "hf_ES", "点"),
]
GLOBAL_INDICES = [
    ("纳斯达克", "usIXIC", "点"),
    ("标普500", "usINX", "点"),
    ("道琼斯", "usDJI", "点"),
    ("恒生指数", "hkHSI", "点"),
]

# US mega-cap tech leaders tracked for the cross-market chain (Tencent us<SYMBOL> quotes).
# symbol -> (Chinese label, A-share boards it transmits to)
US_LEADERS = [
    # AI算力 / 芯片 / 半导体设备
    ("usNVDA", "英伟达", ["AI算力", "CPO/光模块", "液冷", "服务器", "半导体"]),
    ("usAVGO", "博通", ["光模块", "CPO", "半导体", "通信设备"]),
    ("usAMD", "AMD", ["AI算力", "半导体"]),
    ("usMU", "美光", ["存储", "HBM", "半导体"]),
    ("usTSM", "台积电", ["半导体", "先进封装", "半导体设备"]),
    ("usARM", "Arm", ["半导体", "AI算力"]),
    ("usQCOM", "高通", ["消费电子", "AI手机", "芯片"]),
    ("usINTC", "英特尔", ["半导体"]),
    ("usTXN", "德州仪器", ["模拟芯片", "半导体"]),
    ("usMRVL", "迈威尔科技", ["光通信", "AI算力", "交换机"]),
    ("usLRCX", "泛林集团", ["半导体设备", "刻蚀"]),
    ("usAMAT", "应用材料", ["半导体设备", "薄膜", "材料"]),
    ("usKLAC", "科磊", ["半导体设备", "量测"]),
    ("usASML", "阿斯麦", ["光刻机", "半导体设备"]),
    ("usCDNS", "铿腾电子", ["EDA", "芯片设计软件"]),
    ("usSNPS", "新思科技", ["EDA", "芯片设计软件"]),
    # 服务器/网络/数据中心
    ("usSMCI", "超微电脑", ["服务器", "液冷", "数据中心"]),
    ("usDELL", "戴尔科技", ["AI服务器", "液冷", "PCB"]),
    ("usANET", "Arista", ["数据中心", "通信设备", "交换机"]),
    ("usCSCO", "思科", ["交换机", "通信设备"]),
    ("usIBM", "IBM", ["AI应用", "企业软件", "量子计算"]),
    # 存储/PC
    ("usWDC", "西部数据", ["存储", "HBM", "存储模组"]),
    ("usSTX", "希捷科技", ["存储", "HDD"]),
    # 消费电子 / 互联网 / 软件
    ("usAAPL", "苹果", ["消费电子", "消费电子代工", "AI眼镜"]),
    ("usMSFT", "微软", ["AI应用", "数据中心", "云计算", "国产软件"]),
    ("usGOOGL", "谷歌", ["AI应用", "数据中心", "光模块", "算力"]),
    ("usAMZN", "亚马逊", ["云计算", "数据中心", "跨境电商"]),
    ("usMETA", "Meta", ["AI应用", "光模块", "通信设备", "数据中心"]),
    ("usORCL", "甲骨文", ["数据中心", "云计算", "AI应用"]),
    ("usPLTR", "Palantir", ["AI应用", "软件", "国产软件"]),
    ("usNOW", "ServiceNow", ["AI应用", "企业软件"]),
    ("usADBE", "Adobe", ["AI应用", "创意软件", "AIGC"]),
    ("usCRM", "赛富时", ["AI应用", "SaaS", "企业软件"]),
    ("usNFLX", "奈飞", ["传媒", "游戏", "AI应用"]),
    ("usCRWD", "CrowdStrike", ["网络安全", "软件"]),
    # 大模型/AI 应用
    ("usANT", "Anthropic", ["AI应用", "软件", "大模型", "AI智能体"]),
        ("usDOCU", "DocuSign", ["AI应用", "软件"]),
    ("usSNOW", "Snowflake", ["AI应用", "数据要素", "云计算"]),
    ("usDDOG", "Datadog", ["AI应用", "云计算", "软件"]),
    ("usTEAM", "Atlassian", ["AI应用", "软件"]),
    ("usPANW", "Palo Alto", ["网络安全", "AI应用"]),
    ("usZS", "Zscaler", ["网络安全", "AI应用"]),
    # 汽车 / 机器人 / 消费
    ("usTSLA", "特斯拉", ["汽车零部件", "锂电池", "机器人", "智能驾驶"]),
    ("usSHOP", "Shopify", ["跨境电商", "SaaS"]),
    ("usCOST", "好市多", ["商超", "零售"]),
    ("usWMT", "沃尔玛", ["商超", "零售", "跨境电商"]),
    ("usNKE", "耐克", ["纺织制造", "运动服饰"]),
    ("usLULU", "露露乐蒙", ["纺织制造", "运动服饰"]),
    ("usSBUX", "星巴克", ["食品饮料", "餐饮供应链"]),
    ("usMCD", "麦当劳", ["餐饮", "预制菜"]),
    ("usHD", "家得宝", ["家居", "建材"]),
]


# Hong Kong tech / AI-model names (Tencent hk<code> quotes): these move with US AI
# sentiment and often lead A-share AI应用/软件 the next day.
HK_TECH_LEADERS = [
    ("hk00700", "腾讯控股", ["游戏", "AI应用", "互联网"]),
    ("hk09988", "阿里巴巴-W", ["云计算", "AI应用", "电商"]),
    ("hk09888", "百度集团-W", ["AI应用", "大模型", "智能驾驶"]),
    ("hk01024", "快手-W", ["AI应用", "传媒", "短视频"]),
    ("hk00020", "商汤-W", ["AI应用", "大模型", "算力"]),
    ("hk01810", "小米集团-W", ["消费电子", "AI手机", "智能汽车"]),
    ("hk00981", "中芯国际", ["半导体", "晶圆代工"]),
    ("hk09618", "京东集团-SW", ["电商", "消费"]),
    ("hk06682", "范式智能", ["AI应用", "大模型", "软件"]),
    ("hk02628", "中国人寿", ["保险", "金融"]),
    # 国产大模型/港股AI应用：MiniMax、智谱等是A股AI应用/软件/传媒的情绪锚
    ("hk00100", "MiniMax-W", ["AI应用", "大模型", "AIGC", "传媒"]),
    ("hk02513", "智谱", ["AI应用", "大模型", "AIGC", "软件"]),
    ("hk02723", "深演智能", ["AI应用", "AI营销", "软件"]),
    ("hk01384", "滴普科技", ["AI应用", "大模型", "软件"]),
    ("hk02718", "明略科技-W", ["AI应用", "大模型", "软件"]),
    ("hk09660", "地平线机器人-W", ["AI应用", "智能驾驶", "机器人"]),
]


def fetch_hk_tech() -> list[dict]:
    """HK tech / AI-model leaders + Hang Seng Tech index (Tencent hk quotes)."""
    syms = [s for s, _, _ in HK_TECH_LEADERS] + ["hkHSTECH", "hkHSI"]
    try:
        raw = http("https://qt.gtimg.cn/q=" + ",".join(syms), timeout=15).decode("gbk", "replace")
    except Exception:  # noqa: BLE001
        return []
    found: dict[str, dict] = {}
    for chunk in raw.split(";"):
        m = re.search(r'v_(hk\w+)="([^"]*)"', chunk)
        if not m or not m.group(2):
            continue
        p = m.group(2).split("~")
        if len(p) < 33:
            continue
        try:
            price = float(p[3])
            pct = float(p[32]) if p[32] not in ("", "-") else 0.0
        except ValueError:
            continue
        found[m.group(1).lower()] = {"price": round(price, 2), "pct": round(pct, 2),
                                     "name": p[1]}
    out = []
    for sym, label, boards in HK_TECH_LEADERS:
        q = found.get(sym.lower())
        if q:
            out.append({"symbol": sym[2:].upper(), "name": label, "pct": q["pct"],
                        "price": q["price"], "boards": boards})
    if "hkhstech" in found:
        out.append({"symbol": "HSTECH", "name": "恒生科技指数", "pct": found["hkhstech"]["pct"],
                    "price": found["hkhstech"]["price"], "boards": ["AI应用", "软件", "互联网"]})
    if "hkhsi" in found:
        out.append({"symbol": "HSI", "name": "恒生指数", "pct": found["hkhsi"]["pct"],
                    "price": found["hkhsi"]["price"], "boards": ["港股"]})
    return out


def fetch_us_leaders() -> list[dict]:
    """Quotes for US mega-cap tech leaders (last close or pre-market, Tencent)."""
    try:
        raw = http("https://qt.gtimg.cn/q=" + ",".join(s for s, _, _ in US_LEADERS)).decode("gbk", "replace")
    except Exception:  # noqa: BLE001
        return []
    found: dict[str, dict] = {}
    for chunk in raw.split(";"):
        m = re.search(r'v_(us\w+)="([^"]*)"', chunk)
        if not m or not m.group(2):
            continue
        p = m.group(2).split("~")
        if len(p) < 33:
            continue
        try:
            price = float(p[3])
            pct = float(p[32]) if p[32] not in ("", "-") else 0.0
        except ValueError:
            continue
        found[m.group(1).lower()] = {"price": round(price, 2), "pct": round(pct, 2), "time": p[30] if len(p) > 30 else ""}
    out = []
    for sym, label, boards in US_LEADERS:
        q = found.get(sym.lower())
        if q:
            out.append({"symbol": sym[2:], "name": label, "price": q["price"], "pct": q["pct"],
                        "time": q["time"], "boards": boards})
    return out
# Sina daily series appended with pct vs previous close (SOX is the key A-share tech clock).
GLOBAL_SINA_DAILY = [
    ("费城半导体", ".SOX", "点"),
]


def fetch_trading_calendar() -> list[str]:
    """A-share trading dates (akshare Sina calendar, fallback to index daily bars).

    akshare renamed the calendar helper (tool_trade_date_hist_sina ->
    calendar_trade_date_hist_sina in newer releases), so try both names and
    fall back to the SSE daily bars if neither is available.
    """
    try:
        import akshare as ak
        fn = (getattr(ak, "calendar_trade_date_hist_sina", None)
              or getattr(ak, "tool_trade_date_hist_sina", None))
        if fn is not None:
            df = fn()
            if df is not None and len(df):
                col = "trade_date" if "trade_date" in df.columns else df.columns[0]
                return [str(d)[:10] for d in df[col].astype(str).tolist()]
    except Exception:  # noqa: BLE001
        pass
    try:
        q = urllib.parse.urlencode({
            "symbol": "sh000001", "scale": "240", "ma": "no", "datalen": "30",
        })
        raw = http("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData?" + q)
        rows = json.loads(raw.decode("utf-8", "replace").strip() or "[]")
        return [str(r.get("day")) for r in rows if r.get("day")]
    except Exception:  # noqa: BLE001
        return []
# Symbols with no free real-time quote; kept in config so they are easy to swap later.
GLOBAL_UNAVAILABLE = [
    ("美债实际利率", "FRED T+1，早 8 点未必更新，未纳入"),
    ("人民币中间价", "可用 Offshore CNH 替代，见 fx"),
]


def _global_quotes() -> dict[str, dict]:
    symbols = [s for _, s, _ in GLOBAL_FUTURES] + [s for _, s, _ in GLOBAL_INDICES]
    raw = http("https://qt.gtimg.cn/q=" + ",".join(symbols)).decode("gbk", "replace")
    out: dict[str, dict] = {}
    for chunk in raw.split(";"):
        m = re.search(r'v_(\w+)="([^"]*)"', chunk)
        if not m:
            continue
        sym, val = m.group(1), m.group(2)
        if not val:
            continue
        if sym.startswith("hf_"):
            p = val.split(",")
            if len(p) < 14:
                continue
            try:
                price, pct = float(p[0]), float(p[1])
            except ValueError:
                continue
            out[sym] = {"price": price, "pct": pct, "time": f"{p[12]} {p[6]}" if len(p) > 12 else p[6]}
        else:
            p = val.split("~")
            if len(p) < 33:
                continue
            try:
                price = float(p[3])
                pct = float(p[32]) if p[32] not in ("", "-") else 0.0
            except ValueError:
                continue
            out[sym] = {"price": price, "pct": pct, "time": p[30] if len(p) > 30 else ""}
    return out


def fetch_a50_and_hsi_futures() -> list[dict]:
    """FTSE China A50 futures (Sina) and Hang Seng futures (Tencent) — the pre-open clock."""
    out = []
    try:
        raw = http("https://hq.sinajs.cn/list=hf_CHA50CFD", {"Referer": "https://finance.sina.com.cn/"}).decode("gbk", "replace")
        m = re.search(r'="([^"]*)"', raw)
        if m and m.group(1):
            p = m.group(1).split(",")
            out.append({"name": "A50期货", "price": float(p[0]), "pct": float(p[1]) if p[1] else 0.0,
                        "time": f"{p[12]} {p[6]}" if len(p) > 12 else p[6], "unit": "点"})
    except Exception:  # noqa: BLE001
        pass
    try:
        raw = http("https://qt.gtimg.cn/q=hf_HSI").decode("gbk", "replace")
        m = re.search(r'="([^"]*)"', raw)
        if m and m.group(1):
            p = m.group(1).split(",")
            out.append({"name": "恒指期货", "price": float(p[0]), "pct": float(p[1]) if p[1] else 0.0,
                        "time": f"{p[12]} {p[6]}" if len(p) > 12 else p[6], "unit": "点"})
    except Exception:  # noqa: BLE001
        pass
    return out


ASIA_PEERS = [
    ("韩国KOSPI", "100.KS11", "znb_KOSPI"),
    ("日经225", "100.N225", "znb_N225"),
    ("台湾加权", "100.TWII", "znb_TWSE"),
]


def _sina_asia(symbol: str) -> dict | None:
    """Fallback for Asia peers: Sina znb_* returns name,price,change,pct,..."""
    try:
        raw = http("https://hq.sinajs.cn/list=" + symbol,
                   {"Referer": "https://finance.sina.com.cn/"}).decode("gbk", "replace")
        m = re.search(r'="([^"]*)"', raw)
        if not m or not m.group(1):
            return None
        p = m.group(1).split(",")
        price = float(p[1]); change = float(p[2]) if p[2] else 0.0; pct = float(p[3]) if p[3] else 0.0
        if not price:
            return None
        return {"price": price, "pct": pct, "change": change, "unit": "点"}
    except Exception:  # noqa: BLE001
        return None


def fetch_asia_peers() -> list[dict]:
    """Asian equity peers open before the A-share session (Korea opens 08:00 Beijing)."""
    def _one(item: tuple[str, str, str]) -> dict | None:
        name, secid, sina_symbol = item
        row = None
        try:
            q = urllib.parse.urlencode({"secid": secid, "fltt": "2",
                                        "fields": "f43,f57,f58,f169,f170,f60"})
            data = get_json("https://push2.eastmoney.com/api/qt/stock/get?" + q,
                            {"Referer": "https://quote.eastmoney.com/"})
            payload = data.get("data") or {}
            price = payload.get("f43")
            pct = payload.get("f170")
            if price not in (None, "-") and pct not in (None, "-"):
                row = {"price": float(price), "pct": float(pct),
                       "change": float(payload.get("f169") or 0), "unit": "点"}
        except Exception:  # noqa: BLE001 - Eastmoney may block overseas runners
            row = None
        if row is None:
            row = _sina_asia(sina_symbol)
        return {"name": name, **row} if row else None

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(ASIA_PEERS))) as ex:
        return [r for r in ex.map(_one, ASIA_PEERS) if r]


def _fx_from_frankfurter(days: int = 40) -> dict:
    """DXY proxy + USD/CNY proxy from ECB daily FX rates (Frankfurter), no key needed.

    Frankfurter `base=USD` gives units of each currency per 1 USD:
      EUR=1/EURUSD, GBP=1/GBPUSD, JPY=USDJPY, CAD=USDCAD, SEK=USDSEK, CHF=USDCHF.
    Official ICE DXY formula:
      DXY = 50.14348112 * EURUSD^-0.576 * USDJPY^0.136 * GBPUSD^-0.119
            * USDCAD^0.091 * USDSEK^0.042 * USDCHF^0.036
    Substituting the inverted EUR/GBP/CHF quotes gives:
      DXY = 50.14348112 * EUR^0.576 * JPY^0.136 * GBP^0.119
            * CAD^0.091 * SEK^0.042 * CHF^-0.036.
    Used only when Eastmoney/Sina live FX quotes are unreachable (SChannel/TLS blocks).
    Note: Frankfurter is daily ECB reference data (T-1), not intraday.
    """
    out: dict = {}
    try:
        start = (datetime.now(CST) - timedelta(days=days)).strftime("%Y-%m-%d")
        raw = http(f"https://api.frankfurter.dev/v1/{start}..?base=USD&symbols=EUR,JPY,GBP,CAD,SEK,CHF,CNY", timeout=12, tries=2)
        data = json.loads(raw.decode("utf-8", "replace"))
        rates = data.get("rates") or {}
        dates = sorted(rates)
        if len(dates) < 2:
            return out
        need = ("EUR", "JPY", "GBP", "CAD", "SEK", "CHF")
        dxy_pts = []
        for d in dates:
            r = rates[d]
            if all(k in r for k in need):
                v = (50.14348112
                     * r["EUR"] ** 0.576 * r["JPY"] ** 0.136
                     * r["GBP"] ** 0.119 * r["CAD"] ** 0.091
                     * r["SEK"] ** 0.042 * (1.0 / r["CHF"]) ** 0.036)
                dxy_pts.append((d, v))
        if len(dxy_pts) >= 2:
            (_, cur), (_, prev) = dxy_pts[-1], dxy_pts[-2]
            out["dxy"] = {
                "price": round(cur, 3),
                "pct": round((cur / prev - 1) * 100, 3) if prev else None,
                "ret5": round((cur / dxy_pts[-6][1] - 1) * 100, 3) if len(dxy_pts) >= 6 else None,
                "date": dxy_pts[-1][0], "source": "frankfurter_proxy",
            }
        cny_pts = [(d, rates[d]["CNY"]) for d in dates if "CNY" in rates[d]]
        if len(cny_pts) >= 2:
            (_, c_cur), (_, c_prev) = cny_pts[-1], cny_pts[-2]
            out["usdcnh"] = {
                "price": round(c_cur, 4),
                "pct": round((c_cur / c_prev - 1) * 100, 3) if c_prev else None,
                "date": cny_pts[-1][0], "source": "frankfurter_cny_proxy",
            }
    except Exception:  # noqa: BLE001
        return out
    return out


def fetch_dollar_and_cnh() -> dict:
    """Dollar index (UDI) and offshore yuan (USD/CNH) from Eastmoney; fall back to Sina fx + Frankfurter DXY proxy."""
    out: dict = {}
    try:
        q = urllib.parse.urlencode({
            "fltt": "2", "secids": "100.UDI,100.USDCNH", "fields": "f2,f3,f4,f12,f14",
        })
        data = get_json("https://push2.eastmoney.com/api/qt/ulist.np/get?" + q,
                        {"Referer": "https://quote.eastmoney.com/"}, timeout=6, tries=1)
        for item in (data.get("data") or {}).get("diff") or []:
            code = item.get("f12")
            if code == "UDI":
                out["dxy"] = {"price": item.get("f2"), "pct": item.get("f3")}
            elif code == "USDCNH":
                out["usdcnh"] = {"price": item.get("f2"), "pct": item.get("f3")}
        if "dxy" in out and "usdcnh" in out:
            return out
    except Exception:  # noqa: BLE001 - try the Sina fallback below
        pass
    # Fallback: Sina fx_susdcnh (offshore yuan). DXY has no stable free Sina symbol, so skip it.
    try:
        raw = http("https://hq.sinajs.cn/list=fx_susdcnh", {"Referer": "https://finance.sina.com.cn/"}, timeout=6, tries=1).decode("gbk", "replace")
        m = re.search(r'="([^"]*)"', raw)
        if m and m.group(1):
            p = m.group(1).split(",")
            price = float(p[1]); prev = float(p[3])
            out["usdcnh"] = {"price": round(price, 4), "pct": round((price / prev - 1) * 100, 3) if prev else None}
    except Exception:  # noqa: BLE001
        pass
    if "dxy" not in out or "usdcnh" not in out:
        proxy = _fx_from_frankfurter()
        if "dxy" not in out and proxy.get("dxy"):
            out["dxy"] = proxy["dxy"]
        if "usdcnh" not in out and proxy.get("usdcnh"):
            out["usdcnh"] = proxy["usdcnh"]
    return out if out else {"error": "dxy/usdcnh unavailable"}


def fetch_economic_calendar(days_ahead: int = 2) -> dict:
    """US/CN/EU/JP macro & corporate events for today + next N days (Wallstreetcn macro calendar).

    Calls the WSCN API directly (unix-timestamp start/end) with curl, which works from
    CI runners; falls back to akshare if the direct call fails. Importance >=3 only.
    Returns {"today": [...], "upcoming": [...], "date": "YYYY-MM-DD"}.
    """
    out = {"today": [], "upcoming": [], "date": "", "errors": []}
    now = datetime.now(CST)
    out["date"] = now.strftime("%Y-%m-%d")
    seen: set[str] = set()
    regions = ("美国", "中国", "欧元区", "日本", "英国", "德国")

    def _fmt_num(v) -> str:
        s = str(v) if v is not None else ""
        return "" if s in ("", "nan", "None", "NaN") else s

    def _fetch_day(offset: int) -> tuple[int, list[dict], str | None]:
        day = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=offset)
        s_ts = int(day.timestamp())
        e_ts = int((day + timedelta(days=1)).timestamp())
        rows: list[dict] = []
        err: str | None = None
        # Primary: direct WSCN API
        try:
            url = f"https://api-one-wscn.awtmt.com/apiv1/finance/macrodatas?start={s_ts}&end={e_ts}"
            data = get_json(url, headers={"Referer": "https://wallstreetcn.com/calendar"}, timeout=20)
            items = (data.get("data") or {}).get("items") or []
            for it in items:
                ts = it.get("public_date")
                try:
                    tstr = datetime.fromtimestamp(int(ts), CST).strftime("%m-%d %H:%M") if ts else day.strftime("%m-%d")
                except (TypeError, ValueError, OSError):
                    tstr = day.strftime("%m-%d")
                rows.append({
                    "time": tstr,
                    "region": str(it.get("country") or "").strip(),
                    "event": str(it.get("title") or "").strip(),
                    "importance": int(it.get("importance") or 0),
                    "actual": _fmt_num(it.get("actual")),
                    "forecast": _fmt_num(it.get("forecast")),
                    "previous": _fmt_num(it.get("previous")),
                })
        except Exception as exc:  # noqa: BLE001
            err = f"calendar direct: {exc}"
        # Fallback: akshare wrapper
        if not rows:
            try:
                import akshare as ak
                df = ak.macro_info_ws(date=day.strftime("%Y%m%d"))
                if df is not None and len(df):
                    for _, row in df.iterrows():
                        rows.append({
                            "time": str(row.get("时间") or "")[:16],
                            "region": str(row.get("地区") or "").strip(),
                            "event": str(row.get("事件") or "").strip(),
                            "importance": int(float(row.get("重要性") or 0)) if str(row.get("重要性") or "").replace(".", "", 1).isdigit() else 0,
                            "actual": _fmt_num(row.get("今值")),
                            "forecast": _fmt_num(row.get("预期")),
                            "previous": _fmt_num(row.get("前值")),
                        })
            except Exception:  # noqa: BLE001
                pass
        return offset, rows, err

    # Independent days -> fetch concurrently, then merge in day order.
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, days_ahead + 1)) as ex:
        day_results = list(ex.map(_fetch_day, range(0, days_ahead + 1)))
    for offset, rows, err in day_results:
        if err:
            out["errors"].append(err)
        for it in rows:
            if it["region"] not in regions or it["importance"] < 3 or not it["event"]:
                continue
            key = it["event"][:30] + "|" + it["time"]
            if key in seen:
                continue
            seen.add(key)
            it["event"] = it["event"][:80]
            if offset == 0:
                out["today"].append(it)
            else:
                out["upcoming"].append(it)

    out["today"] = sorted(out["today"], key=lambda x: (x["time"], -x["importance"]))[:10]
    out["upcoming"] = sorted(out["upcoming"], key=lambda x: (x["time"], -x["importance"]))[:12]
    return out


# Board -> representative ETF (code, name) that retail investors actually trade.
# Used as the anchor for 06 低吸布局: entry/stops are written on the ETF price, not on the
# board index (which retail cannot trade).
BOARD_ETF = [
    (("半导体设备", "半导体材料", "半导体"), "sh512480", "半导体ETF国联安"),
    (("半导体", "芯片", "存储", "HBM", "存储器"), "sh512480", "半导体ETF国联安"),
    (("网络安全", "信息安全", "网安"), "sz159613", "信息安全ETF嘉实"),
    (("信创",), "sz159537", "信创ETF国泰"),
    (("通信设备", "光模块", "CPO"), "sh515880", "通信ETF国泰"),
    (("消费电子",), "sz159732", "消费电子ETF华夏"),
    (("机器人", "人形机器人", "执行器", "自动化设备", "减速器", "丝杠"), "sh562500", "机器人ETF华夏"),
    (("人工智能", "AI应用", "AIGC", "AI算力"), "sz159819", "人工智能ETF易方达"),
    (("创新药", "生物医药", "CRO"), "sz159992", "创新药ETF银华"),
    (("医疗", "医疗器械", "医疗服务"), "sh512170", "医疗ETF华宝"),
    (("光伏",), "sh515790", "光伏ETF华泰柏瑞"),
    (("固态电池", "锂电池", "电池"), "sz159755", "电池ETF广发"),
    (("食品饮料",), "sh515170", "食品饮料ETF华夏"),
    (("白酒",), "sh512690", "酒ETF鹏华"),
    (("旅游", "免税"), "sz159766", "旅游ETF富国"),
    (("证券", "券商"), "sh512880", "证券ETF国泰"),
    (("军工", "商业航天", "低空经济"), "sh512660", "军工ETF国泰"),
    (("黄金", "贵金属"), "sh518880", "黄金ETF华安"),
    (("有色", "稀土", "铜"), "sh512400", "有色金属ETF南方"),
    (("汽车零部件", "汽车"), "sh516110", "汽车ETF国泰"),
    (("软件", "IT服务", "ChatGPT", "AI应用", "AIGC", "Sora", "数据要素", "云计算",
       "DeepSeek", "大模型", "TMT", "人工智能", "AI智能体", "国产软件", "EDA"), "sz159899", "软件ETF招商"),
    (("软件开发",), "sz159036", "软件开发ETF华宝"),
    (("传媒", "影视", "短剧", "文化传媒"), "sh512980", "传媒ETF广发"),
    (("游戏", "网络游戏", "云游戏"), "sz159869", "游戏ETF华夏"),
    (("云计算", "数据中心"), "sh516510", "云计算ETF易方达"),
    (("消费",), "sz159928", "消费ETF汇添富"),  # only broad 消费* indices; see _board_etf_match
    (("沪深300", "大盘"), "sh510300", "沪深300ETF华泰柏瑞"),
    (("医药",), "sh512170", "医疗ETF华宝"),
    (("电网设备", "电力", "绿电"), "sh561560", "电力ETF华泰柏瑞"),
]


_KLINE_CACHE: dict[tuple[str, int], tuple[float, list[dict]]] = {}
_KLINE_TTL = 180.0  # seconds; same-code calls within a run (ETF anchor / watchlist / portfolio) share one fetch


def _tencent_kline_bars(code: str, days: int = 60) -> list[dict]:
    """Daily bars for an A-share/ETF from Tencent, tolerating WAF on the qfq endpoint.

    web.ifzq.gtimg.cn fqkline sometimes returns an HTML WAF challenge (to curl from
    some hosts), so fall back to the unadjusted kline endpoint which answers JSON.
    """
    key = (code, int(days))
    hit = _KLINE_CACHE.get(key)
    if hit and time.time() - hit[0] < _KLINE_TTL:
        return [dict(r) for r in hit[1]]
    urls = [
        f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={code},day,,,{days},qfq",
        f"https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param={code},day,,,{days}",
    ]
    for url in urls:
        try:
            raw = http(url, timeout=15)
            if not raw.lstrip().startswith(b"{"):
                continue
            data = json.loads(raw.decode("utf-8", "replace"))
            k = (data.get("data") or {}).get(code) or {}
            rows = k.get("qfqday") or k.get("day") or []
            out = []
            for r in rows:
                if len(r) < 6:
                    continue
                try:
                    out.append({"date": r[0], "open": float(r[1]), "close": float(r[2]),
                                "high": float(r[3]), "low": float(r[4]), "volume": float(r[5])})
                except (TypeError, ValueError):
                    continue
            if out:
                _KLINE_CACHE[key] = (time.time(), out)
                return out
        except Exception:  # noqa: BLE001
            continue
    return []


def _etf_kline(code: str, days: int = 60) -> list[dict]:
    """Daily bars for an ETF from Tencent (qfq, falling back to raw)."""
    return _tencent_kline_bars(code, days)


def fetch_etf_quotes(codes: list[str]) -> dict[str, dict]:
    """Live daily OHLC quotes for portfolio ETFs (Tencent qt, kline fallback).

    Returns {code: {date, open, high, low, close, pct}}; used by the paper
    portfolio to trigger conditional orders and mark positions to market.
    """
    wanted = []
    for c in codes or []:
        code = str(c or "").strip().lower()
        if not code:
            continue
        if not code.startswith(("sh", "sz", "bj")):
            code = ("sh" if code.startswith("6") else "sz") + code
        if code not in wanted:
            wanted.append(code)
    out: dict[str, dict] = {}
    if not wanted:
        return out
    try:
        raw = http("https://qt.gtimg.cn/q=" + ",".join(wanted), timeout=15).decode("gbk", "replace")
        for chunk in raw.split(";"):
            m = re.search(r'v_(\w+)="([^"]*)"', chunk)
            if not m or not m.group(2):
                continue
            code = m.group(1).lower()
            p = m.group(2).split("~")
            if code not in wanted or len(p) < 35:
                continue
            try:
                close = float(p[3])
                prev = float(p[4])
                open_ = float(p[5]) if p[5] not in ("", "0") else close
                high = float(p[33]) if len(p) > 33 and p[33] not in ("", "0") else close
                low = float(p[34]) if len(p) > 34 and p[34] not in ("", "0") else close
                stamp = p[30] if len(p) > 30 else ""
            except (TypeError, ValueError):
                continue
            date = ""
            if len(stamp) >= 8:
                date = f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}"
            out[code] = {
                "name": p[1] if len(p) > 1 else code,
                "date": date, "open": round(open_, 3), "high": round(high, 3),
                "low": round(low, 3), "close": round(close, 3),
                "pct": round((close / prev - 1) * 100, 2) if prev else None,
            }
    except Exception as exc:  # noqa: BLE001
        print(f"[etf-quotes] qt failed: {exc}", flush=True)
    missing = [code for code in wanted if code not in out]
    if not missing:
        return out

    def _fallback_one(code: str) -> tuple[str, dict | None]:
        try:
            bars = _etf_kline(code, days=3)
            if not bars:
                return code, None
            last = bars[-1]
            prev_close = bars[-2]["close"] if len(bars) >= 2 else last["close"]
            return code, {
                "name": code, "date": last["date"], "open": round(last["open"], 3),
                "high": round(last["high"], 3), "low": round(last["low"], 3),
                "close": round(last["close"], 3),
                "pct": round((last["close"] / prev_close - 1) * 100, 2) if prev_close else None,
            }
        except Exception:  # noqa: BLE001
            return code, None

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(missing))) as ex:
        for code, q in ex.map(_fallback_one, missing):
            if q:
                out[code] = q
    return out


def _etf_indicators(rows: list[dict]) -> dict:
    if len(rows) < 25:
        return {}
    closes = [b["close"] for b in rows]
    last = rows[-1]
    close = closes[-1]
    ma5 = sum(closes[-5:]) / 5
    ma20 = sum(closes[-20:]) / 20
    ma60 = sum(closes[-60:]) / 60 if len(closes) >= 60 else None
    std = (sum((c - ma20) ** 2 for c in closes[-20:]) / 20) ** 0.5
    upper, lower = ma20 + 2 * std, ma20 - 2 * std
    high20 = max(b["high"] for b in rows[-20:])
    low20 = min(b["low"] for b in rows[-20:])
    vol5 = sum(b["volume"] for b in rows[-6:-1]) / 5 if len(rows) >= 6 else 0
    return {
        "date": last["date"],
        "close": round(close, 3),
        "pct": round((close / closes[-2] - 1) * 100, 2) if len(closes) >= 2 else None,
        "ma5": round(ma5, 3), "ma20": round(ma20, 3),
        "ma60": round(ma60, 3) if ma60 else None,
        "boll_upper": round(upper, 3), "boll_lower": round(lower, 3),
        "high20": round(high20, 3), "low20": round(low20, 3),
        "vol_ratio": round(last["volume"] / vol5, 2) if vol5 else None,
        "above_ma20": close >= ma20,
        "above_ma60": bool(ma60 and close >= ma60),
        "ret5": round((closes[-1] / closes[-6] - 1) * 100, 2) if len(closes) >= 6 else None,
        "ret20": round((closes[-1] / closes[-21] - 1) * 100, 2) if len(closes) >= 21 else None,
    }


# Broad index / national-team proxy ETFs: sudden volume spikes here are how the
# "国家队放量" shows up before individual boards react.
TEAM_ETFS = [
    ("sh510300", "沪深300ETF华泰柏瑞"),
    ("sh510050", "上证50ETF华夏"),
    ("sh510500", "中证500ETF南方"),
    ("sh588000", "科创50ETF华夏"),
    ("sz159915", "创业板ETF易方达"),
]


def fetch_team_volume(days: int = 12) -> dict:
    """Daily volume of broad index ETFs to detect sudden state-team buying.

    Returns {code: {name, date, volume_ratio (today vs 5-day avg), pct, amount_ratio}}.
    Data comes from the same Tencent kline endpoint as ETF anchors (no key needed).
    """
    out: dict[str, dict] = {}
    for code, label in TEAM_ETFS:
        try:
            rows = _etf_kline(code, days=days)
            if len(rows) < 7:
                continue
            vols = [r["volume"] for r in rows]
            last = rows[-1]
            vol5 = sum(vols[-6:-1]) / 5 if len(vols) >= 6 else 1
            out[code] = {
                "name": label, "date": last["date"],
                "pct": round((last["close"] / rows[-2]["close"] - 1) * 100, 2) if len(rows) >= 2 else None,
                "vol_ratio": round(last["volume"] / vol5, 2) if vol5 else None,
                "volume_yi": round(last["volume"] / 1e8, 1),
            }
        except Exception:  # noqa: BLE001
            continue
    return out


# Long-term theme watchlist: 7 industrial directions, each with representative tradable ETFs,
# for the 09 趋势主线 section (trend phase / 60-120d strength / score / confirm-or-invalidate).
LONG_TREND_THEMES = [
    {
        "theme": "AI大模型/应用", "chain": "海外链+国产链",
        "etfs": [("sz159899", "软件ETF招商"), ("sz159819", "人工智能ETF易方达"),
                 ("sh512980", "传媒ETF广发"), ("sz159869", "游戏ETF华夏")],
        "keywords": ["软件", "AI应用", "AIGC", "DeepSeek", "Kimi", "智谱", "AI智能体", "国产软件",
                     "数据要素", "云计算", "传媒", "影视", "游戏", "大模型", "人工智能"],
    },
    {
        "theme": "人形机器人", "chain": "海外链",
        "etfs": [("sh562500", "机器人ETF华夏"), ("sz159770", "机器人ETF易方达")],
        "keywords": ["人形机器人", "机器人执行器", "减速器", "机器人", "自动化设备", "电机", "丝杠", "灵巧手"],
    },
    {
        "theme": "半导体/国产替代", "chain": "国产链",
        "etfs": [("sh512480", "半导体ETF国联安"), ("sh588710", "科创半导体设备ETF华泰柏瑞"),
                 ("sh512760", "芯片ETF国联安")],
        "keywords": ["半导体", "半导体设备", "半导体材料", "光刻机", "光刻胶", "先进封装", "芯片概念",
                     "长鑫存储", "中芯国际", "国产替代"],
    },
    {
        "theme": "海外算力链", "chain": "海外链",
        "etfs": [("sh515880", "通信ETF国泰"), ("sh516510", "云计算ETF易方达")],
        "keywords": ["共封装", "CPO", "光模块", "液冷", "数据中心", "东数西算", "算力", "通信设备",
                     "服务器", "铜缆", "交换机", "算力芯片"],
    },
    {
        "theme": "创新药/医疗", "chain": "国产链",
        "etfs": [("sz159992", "创新药ETF银华"), ("sh512170", "医疗ETF华宝")],
        "keywords": ["创新药", "医疗器械", "医疗服务", "CRO", "生物医药", "化学制药"],
    },
    {
        "theme": "商业航天/军工", "chain": "国产链",
        "etfs": [("sh512660", "军工ETF国泰"), ("sh512710", "军工龙头ETF")],
        "keywords": ["商业航天", "卫星", "军工", "低空经济", "航天", "航空装备", "军工电子"],
    },
    {
        "theme": "消费", "chain": "内需",
        "etfs": [("sz159928", "消费ETF汇添富"), ("sh512690", "酒ETF鹏华"), ("sh515170", "食品饮料ETF华夏")],
        "keywords": ["白酒", "休闲食品", "食品加工", "饮料", "旅游", "免税", "白色家电", "化妆品",
                     "个护", "宠物", "预制菜", "零售"],
    },
]


def _period_bars(code: str, period: str, count: int = 80) -> list[dict]:
    """Weekly/monthly bars from Tencent qfq kline. period: 'week' or 'month'.

    The qfq endpoint sometimes answers an HTML WAF challenge instead of JSON, so retry
    and fall back to the unadjusted kline endpoint (same trick as _tencent_kline_bars).
    """
    key = "qfq" + period
    urls = [
        f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={code},{period},,,{count},qfq",
        f"https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param={code},{period},,,{count}",
    ]
    for attempt, url in enumerate(urls + urls[:1]):  # one retry on the primary
        try:
            raw = http(url, timeout=15)
            if not raw.lstrip().startswith(b"{"):
                continue
            data = json.loads(raw.decode("utf-8", "replace"))
            k = (data.get("data") or {}).get(code) or {}
            rows = k.get(key) or k.get(period) or []
            out = []
            for r in rows:
                if len(r) < 6:
                    continue
                try:
                    out.append({"date": r[0], "open": float(r[1]), "close": float(r[2]),
                                "high": float(r[3]), "low": float(r[4]), "volume": float(r[5])})
                except (TypeError, ValueError):
                    continue
            if out:
                _KLINE_CACHE[key] = (time.time(), out)
                return out
        except Exception:  # noqa: BLE001
            continue
    return []


def _fix_split_gaps(rows: list[dict], thresh: float = 0.20) -> list[dict]:
    """Adjust backward for ETF split/换份额 jumps (qfq sometimes misses them).

    Case: sh588710 (科创半导体设备ETF) shows a -64.7% single-day drop on 2026-08-17 in
    Tencent qfq data — that is a share split, not a real crash. Left uncorrected it made
    ret120 ≈ -81% / dd120 ≈ -84% and dragged the whole 半导体 theme score to 0.
    A single-day jump beyond ±thresh is treated as a split: multiply all earlier bars so
    the jump disappears (keeps returns/MAs drawn from the adjusted series consistent).
    """
    if len(rows) < 2:
        return rows
    out = [dict(r) for r in rows]
    for i in range(1, len(out)):
        prev = out[i - 1]["close"]
        cur = out[i]["close"]
        if prev <= 0 or cur <= 0:
            continue
        chg = cur / prev - 1
        if abs(chg) > thresh:
            factor = cur / prev
            for j in range(i):
                for k in ("open", "close", "high", "low"):
                    out[j][k] = round(out[j][k] * factor, 4)
    return out


def _period_metrics(code: str, period: str, count: int = 80) -> dict:
    """Weekly/monthly trend metrics: close vs MA, returns, phase, score."""
    rows = _fix_split_gaps(_period_bars(code, period, count))
    if len(rows) < 12:
        return {}
    closes = [r["close"] for r in rows]
    close = closes[-1]
    n = len(rows)

    def ret(k: int):
        return round((close / closes[-1 - k] - 1) * 100, 2) if n > k else None

    ma10 = round(sum(closes[-10:]) / 10, 3) if n >= 10 else None
    ma20 = round(sum(closes[-20:]) / 20, 3) if n >= 20 else None
    ma30 = round(sum(closes[-30:]) / 30, 3) if n >= 30 else None
    hi = max(r["high"] for r in rows[-40:]) if n >= 40 else max(r["high"] for r in rows)
    lo = min(r["low"] for r in rows[-40:]) if n >= 40 else min(r["low"] for r in rows)
    dd = round((close / hi - 1) * 100, 1) if hi else None
    score = 50.0
    r1 = ret(1) or 0.0
    r5 = ret(5) or 0.0
    r10 = ret(10) or 0.0
    score += max(-15, min(15, r1 * 0.4))
    score += max(-20, min(20, r5 * 0.6))
    score += max(-20, min(20, r10 * 0.3))
    if ma10 and close >= ma10:
        score += 8
    if ma20 and close >= ma20:
        score += 12
    if ma30 and close >= ma30:
        score += 8
    if dd is not None:
        score += max(-15, min(10, (dd + 15) * 0.4))
    score = max(0, min(100, round(score, 1)))
    above10 = bool(ma10 and close >= ma10)
    above20 = bool(ma20 and close >= ma20)
    above30 = bool(ma30 and close >= ma30)
    if r5 > 3 and above10 and above20:
        phase = "上升趋势"
    elif r5 > 0 and above10:
        phase = "修复中"
    elif r5 < -3 and not above10:
        phase = "下跌趋势"
    else:
        phase = "底部震荡"
    return {
        "date": rows[-1]["date"], "close": round(close, 3),
        "ret1": ret(1), "ret5": ret(5), "ret10": ret(10),
        "ma10": ma10, "ma20": ma20, "ma30": ma30,
        "above_ma10": above10, "above_ma20": above20, "above_ma30": above30,
        "dd40": dd, "phase": phase, "score": score,
    }


def _pullback_signal(daily: dict | None, month_phase: str | None) -> dict:
    """The one timing edge that survived backtest: 强势方向回调买.

    Backtest on 18 theme ETFs (daily bars 2024-2026, 5355 obs):
      all days: next-5d +0.00% (win 46%)
      month up/repair + 5日回撤>3% + 收盘站上60日线: next-5d +1.81% (win 54%),
        next-10d +2.75% (win 60%); 2024-25 +2.54%, 2026 +1.46%.
    Chasing (month up + 5日涨>5%) is negative in 2026 (next-10d -1.50%).
    So this is a BUY-THE-PULLBACK signal, not a chase signal, and it only fires
    when it fires (average 3 of 18 ETFs per signal day) — on other days the brief
    must say 没有可买点 instead of inventing one.
    """
    d = daily or {}
    r5 = d.get("ret5")
    above60 = d.get("above_ma60")
    above20 = d.get("above_ma20")
    strong = month_phase in ("上升趋势", "修复中")
    if strong and r5 is not None and r5 <= -3 and above60:
        return {"signal": "买点·强趋势回调", "hold_period": "5~10个交易日",
                "note": f"月线{month_phase}+5日回撤{r5:+.1f}%+站上60日线；回测该信号未来5日+1.8%/10日+2.8%"}
    if strong and r5 is not None and r5 >= 5:
        return {"signal": "不追·已加速", "hold_period": "—",
                "note": f"月线{month_phase}但5日已涨{r5:+.1f}%；回测追涨2026年10日-1.5%"}
    if strong and above60 and (above20 is not None and not above20):
        return {"signal": "等回踩确认", "hold_period": "—",
                "note": "月线强但日线跌破20日线，等收回20日线"}
    if strong:
        return {"signal": "回调才买", "hold_period": "—",
                "note": "月线强；等5日回撤>3%且守住60日线再买"}
    return {"signal": "不做", "hold_period": "—",
            "note": f"月线{month_phase or '未知'}，不在回测有效区"}


def week_month_trend(boards: list[dict]) -> dict:
    """Weekly/monthly multi-timeframe block for 09 (月线定方向 / 周线定时机 / 日线回调买点).

    Backtest says the score ranking itself is ~random for 1-week holds (+0.75% vs
    +0.40% random); the real edge is "month up/repair + 5日回撤>3% + 站上60日线".
    So each theme also carries `signal`/`hold_period` from _pullback_signal.
    """
    import concurrent.futures as _cf
    jobs: list[tuple[str, str, str]] = []
    for t in LONG_TREND_THEMES:
        for code, label in t["etfs"]:
            jobs.append((code, label, "week"))
            jobs.append((code, label, "month"))
    results: dict[tuple[str, str], dict] = {}
    with _cf.ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(_period_metrics, code, period, 80 if period == "week" else 60): (code, period)
                for code, _, period in jobs}
        for fut in _cf.as_completed(futs):
            key = futs[fut]
            try:
                results[key] = fut.result()
            except Exception:  # noqa: BLE001
                results[key] = {}
    daily: dict[str, dict] = {}
    with _cf.ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(_trend_metrics, code): code for t in LONG_TREND_THEMES for code, _ in t["etfs"]}
        for fut in _cf.as_completed(futs):
            code = futs[fut]
            try:
                daily[code] = fut.result()
            except Exception:  # noqa: BLE001
                daily[code] = {}
    out = []
    for t in LONG_TREND_THEMES:
        kws = t["keywords"]
        matched = [b for b in boards if any(k in (b.get("name") or "") for k in kws)]
        uniq = {}
        for b in matched:
            uniq.setdefault(b.get("name"), b)
        matched = sorted(uniq.values(), key=lambda r: -(r.get("main") or 0))[:6]

        def agg(period: str) -> dict:
            """Equal-weight aggregate across all ETFs of this theme (no cherry-pick)."""
            items = []
            for code, label in t["etfs"]:
                m = results.get((code, period)) or {}
                if m:
                    items.append({"code": code, "name": label, **m})
            if not items:
                return {}

            def avg(key: str):
                vals = [i.get(key) for i in items if i.get(key) is not None]
                return round(sum(vals) / len(vals), 2) if vals else None

            phases = [i.get("phase") for i in items if i.get("phase")]
            phase = max(set(phases), key=phases.count) if phases else None
            if phases and phases.count(phase) < len(phases) / 2:
                phase = "底部震荡"
            score = avg("score")
            if score is None and phases:
                score = 0.0
            return {
                "date": items[0].get("date"), "close": None,
                "ret1": avg("ret1"), "ret5": avg("ret5"), "ret10": avg("ret10"),
                "ma10": None, "ma20": None, "ma30": None,
                "above_ma10": sum(1 for i in items if i.get("above_ma10")) > len(items) / 2,
                "above_ma20": sum(1 for i in items if i.get("above_ma20")) > len(items) / 2,
                "above_ma30": sum(1 for i in items if i.get("above_ma30")) > len(items) / 2,
                "dd40": avg("dd40"),
                "phase": phase, "score": round(score, 1) if score is not None else None,
                "etfs": [{"code": i["code"], "name": i["name"], "phase": i.get("phase"),
                          "score": i.get("score"), "ret5": i.get("ret5")} for i in items],
            }

        w = agg("week")
        m = agg("month")
        # daily equal-weight for the pullback signal
        d_items = [daily.get(code) for code, _ in t["etfs"] if daily.get(code)]
        if d_items:
            d5 = [i.get("ret5") for i in d_items if i.get("ret5") is not None]
            d20 = [i.get("ret20") for i in d_items if i.get("ret20") is not None]
            d60 = [i.get("ret60") for i in d_items if i.get("ret60") is not None]
            ag = {
                "ret5": round(sum(d5) / len(d5), 2) if d5 else None,
                "ret20": round(sum(d20) / len(d20), 2) if d20 else None,
                "ret60": round(sum(d60) / len(d60), 2) if d60 else None,
                "above_ma60": sum(1 for i in d_items if i.get("above_ma60")) > len(d_items) / 2,
                "above_ma20": sum(1 for i in d_items if i.get("above_ma20")) > len(d_items) / 2,
            }
        else:
            ag = {}
        signal = _pullback_signal(ag, (m or {}).get("phase"))
        out.append({
            "theme": t["theme"], "chain": t["chain"],
            "week": w, "month": m, "daily": ag, "signal": signal,
            "boards": [r.get("name") for r in matched[:4]],
        })
    # Rank by monthly score (long-term direction) then weekly score (timing).
    out.sort(key=lambda x: (-((x.get("month") or {}).get("score") or 0), -((x.get("week") or {}).get("score") or 0)))
    return {"themes": out, "as_of": None}


def _trend_metrics(code: str, days: int = 130) -> dict:
    """Long-horizon metrics for one ETF: 20/60/120d returns, MAs, 120d drawdown, position."""
    rows = _fix_split_gaps(_tencent_kline_bars(code, days=days))
    if len(rows) < 25:
        return {}
    closes = [r["close"] for r in rows]
    n = len(rows)
    last = rows[-1]
    close = closes[-1]

    def ret(k: int):
        return round((close / closes[-1 - k] - 1) * 100, 2) if n > k else None

    ma60 = round(sum(closes[-60:]) / 60, 3) if n >= 60 else None
    ma120 = round(sum(closes[-120:]) / 120, 3) if n >= 120 else None
    ma20 = round(sum(closes[-20:]) / 20, 3) if n >= 20 else None
    hi120 = max(r["high"] for r in rows[-120:]) if n >= 120 else max(r["high"] for r in rows)
    lo120 = min(r["low"] for r in rows[-120:]) if n >= 120 else min(r["low"] for r in rows)
    ret120 = ret(120)
    dd120 = round((close / hi120 - 1) * 100, 1) if hi120 else None
    return {
        "code": code, "date": last["date"], "close": round(close, 3),
        "ret5": ret(5), "ret20": ret(20), "ret60": ret(60), "ret120": ret120,
        "ma20": ma20, "ma60": ma60, "ma120": ma120,
        "above_ma20": bool(ma20 and close >= ma20),
        "above_ma60": bool(ma60 and close >= ma60),
        "above_ma120": bool(ma120 and close >= ma120),
        "dd120": dd120,
        "pos120": round((close - lo120) / (hi120 - lo120) * 100, 1) if hi120 > lo120 else None,
    }


def trend_phase(metrics: dict) -> dict:
    """Classify a theme's trend phase from 60/120-day price structure.

    Phases: 上升趋势 / 修复中 / 底部震荡 / 下跌趋势；plus a 0-100 long-term score
    (higher = healthier trend) so the brief can rank the 7 themes instead of only daily noise.
    """
    if not metrics:
        return {"phase": "数据缺失", "score": None}
    r60 = metrics.get("ret60")
    r120 = metrics.get("ret120")
    a60 = metrics.get("above_ma60")
    a120 = metrics.get("above_ma120")
    dd = metrics.get("dd120")
    score = 50.0
    if r60 is not None:
        score += max(-25, min(25, r60 * 0.8))
    if r120 is not None:
        score += max(-25, min(25, r120 * 0.4))
    if a60:
        score += 10
    if a120:
        score += 10
    if dd is not None:
        score += max(-15, min(10, (dd + 15) * 0.4))  # shallow drawdown = healthier; -15% neutral
    score = max(0, min(100, round(score, 1)))
    if (r60 or 0) > 8 and a60 and (r120 or 0) > -5:
        phase = "上升趋势"
    elif (r60 or 0) > 0 and a60:
        phase = "修复中"
    elif (r60 or 0) < -15 and not a60:
        phase = "下跌趋势"
    else:
        phase = "底部震荡"
    return {"phase": phase, "score": score}


def fetch_long_trend(boards: list[dict]) -> list[dict]:
    """Build the 09 趋势主线 block: 7 themes with ETF long-term metrics + board sums.

    boards: all industries+concepts rows for today (used to aggregate theme flow/breadth).
    """
    import concurrent.futures as _cf
    codes = [(code, label) for t in LONG_TREND_THEMES for code, label in t["etfs"]]
    daily: dict[str, dict] = {}
    with _cf.ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(_trend_metrics, code): code for code, _ in codes}
        for fut in _cf.as_completed(futs):
            code = futs[fut]
            try:
                daily[code] = fut.result()
            except Exception:  # noqa: BLE001
                daily[code] = {}
    out = []
    for t in LONG_TREND_THEMES:
        kws = t["keywords"]
        matched = [b for b in boards if any(k in (b.get("name") or "") for k in kws)]
        uniq = {}
        for b in matched:
            uniq.setdefault(b.get("name"), b)
        matched = sorted(uniq.values(), key=lambda r: -(r.get("main") or 0))[:6]
        pct = round(sum(r.get("pct") or 0 for r in matched) / len(matched), 2) if matched else None
        main = round(sum(r.get("main") or 0 for r in matched), 1) if matched else None
        main5 = round(sum(r.get("main5") or 0 for r in matched), 1) if matched else None
        main20 = round(sum(r.get("main20") or 0 for r in matched), 1) if matched else None
        items = []
        for code, label in t["etfs"]:
            m = daily.get(code) or {}
            if not m:
                continue
            ph = trend_phase(m)
            items.append({"code": code, "name": label, **m, **ph})

        def avg(key: str):
            vals = [i.get(key) for i in items if i.get(key) is not None]
            return round(sum(vals) / len(vals), 2) if vals else None

        # Equal-weight across the theme's ETFs (no cherry-pick): the old "best score" pick
        # made a direction look strong whenever one of its ETFs was hot.
        phs = [i.get("phase") for i in items if i.get("phase")]
        phase = max(set(phs), key=phs.count) if phs else None
        if phs and phase and phs.count(phase) < len(phs) / 2:
            phase = "底部震荡"
        agg = {
            "code": items[0]["code"] if items else None, "name": "/".join(i["name"] for i in items[:2]),
            "date": items[0].get("date") if items else None,
            "close": None,
            "ret20": avg("ret20"), "ret60": avg("ret60"), "ret120": avg("ret120"),
            "ma60": None, "ma120": None,
            "above_ma60": sum(1 for i in items if i.get("above_ma60")) > len(items) / 2 if items else False,
            "above_ma120": sum(1 for i in items if i.get("above_ma120")) > len(items) / 2 if items else False,
            "dd120": avg("dd120"), "pos120": avg("pos120"),
            "phase": phase, "score": avg("score"),
            "etfs": items,
        }
        out.append({
            "theme": t["theme"], "chain": t["chain"],
            "board_pct": pct, "board_main": main, "board_main5": main5, "board_main20": main20,
            "boards": [r.get("name") for r in matched[:4]],
            "etf": agg,
        })
    out.sort(key=lambda x: -((x.get("etf") or {}).get("score") or 0))
    return out


def fetch_stock_technicals(codes: list[str], days: int = 40) -> dict[str, dict]:
    """Compact technical snapshot for individual A-share stocks (Tencent daily kline).

    codes: list of 6-digit codes (with or without sh/sz prefix). Returns
    {code: {close, pct, ma5, ma20, ret5, high20, low20, vol_ratio}}. Bounded to ~30 codes.
    """
    out: dict[str, dict] = {}

    def _one(raw_code: str) -> tuple[str, dict] | None:
        code = str(raw_code).strip().lower()
        if not code:
            return None
        if not code.startswith(("sh", "sz", "bj")):
            code = ("sh" if code.startswith("6") else "sz" if code.startswith(("0", "3")) else "bj") + code
        try:
            bars = _tencent_kline_bars(code, days)
            if len(bars) < 21:
                return None
            closes = [b["close"] for b in bars]
            close = closes[-1]
            ma5 = sum(closes[-5:]) / 5
            ma20 = sum(closes[-20:]) / 20
            high20 = max(b["high"] for b in bars[-20:])
            low20 = min(b["low"] for b in bars[-20:])
            vol5 = sum(b["volume"] for b in bars[-6:-1]) / 5 if len(bars) >= 6 else 0
            return code[2:], {
                "date": bars[-1]["date"],
                "close": round(close, 2),
                "pct": round((close / closes[-2] - 1) * 100, 2) if len(closes) >= 2 else None,
                "ma5": round(ma5, 2), "ma20": round(ma20, 2),
                "above_ma20": close >= ma20,
                "ret5": round((closes[-1] / closes[-6] - 1) * 100, 2) if len(closes) >= 6 else None,
                "high20": round(high20, 2), "low20": round(low20, 2),
                "drawdown_20": round((close / high20 - 1) * 100, 2) if high20 else None,
                "vol_ratio": round(bars[-1]["volume"] / vol5, 2) if vol5 else None,
            }
        except Exception:  # noqa: BLE001
            return None

    wanted = list(codes[:90])
    if not wanted:
        return out
    # Each kline is an independent HTTP call; fetch concurrently (same results, ~6x faster).
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(wanted))) as ex:
        for res in ex.map(_one, wanted):
            if res:
                out[res[0]] = res[1]
    return out


def is_consumer_board(name: str) -> bool:
    """True for consumer / domestic-demand boards, excluding tech names that contain 消费."""
    import config as _cfg
    text = name or ""
    if any(x in text for x in ("消费电子", "电子", "半导体", "芯片", "算力", "零部件")):
        return False
    return any(k in text for k in _cfg.CONSUMER_KEYWORDS)


def _board_etf_match(name: str, keys: tuple[str, ...]) -> bool:
    """Match BOARD_ETF keys. Bare '消费' only hits broad consumer indices, not 零售/化妆品."""
    for key in keys:
        if key == "消费":
            if name.startswith("消费") or name in ("大消费", "服务消费", "消费精选"):
                return True
            continue
        if key in name:
            return True
    return False


def fetch_lowbuy_etfs(boards: list[str]) -> dict:
    """For each low-buy board, resolve a representative tradable ETF + its technical levels."""
    resolved: list[tuple[str, str, str]] = []
    for board in boards:
        name = str(board or "")
        if not name:
            continue
        for keys, code, etf_name in BOARD_ETF:
            if _board_etf_match(name, keys):
                resolved.append((name, code, etf_name))
                break
    if not resolved:
        return {}

    # Several boards often map to the same ETF; fetch each code once in parallel, but emit
    # the dict in the original board order so downstream ordering stays deterministic.
    unique_codes = list(dict.fromkeys(code for _, code, _ in resolved))
    klines: dict[str, list[dict]] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(unique_codes))) as ex:
        futs = {ex.submit(_etf_kline, code): code for code in unique_codes}
        for fut in concurrent.futures.as_completed(futs):
            code = futs[fut]
            try:
                klines[code] = fut.result() or []
            except Exception:  # noqa: BLE001
                klines[code] = []
    inds: dict[str, dict] = {}
    for code in unique_codes:
        ind = _etf_indicators(klines.get(code) or [])
        if ind:
            inds[code] = ind
    out: dict[str, dict] = {}
    for name, code, etf_name in resolved:
        if code in inds:
            out[name] = {"code": code, "name": etf_name, **inds[code]}
    return out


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


def fetch_defensive_anchors() -> dict[str, dict]:
    """Daily indicators for defensive / dividend anchors (央企红利/红利低波/银行/煤炭/电力).

    These are tracked only to read whether money is rotating to defense; they are
    never buy candidates (the reader explicitly does not trade them). Uses Tencent
    klines, which work reliably on Windows/GitHub runners.
    """
    out: dict[str, dict] = {}

    def _one(item: tuple[str, str, str]) -> tuple[str, dict] | None:
        code, label, klass = item
        try:
            rows = _etf_kline(code, days=60)
            ind = _etf_indicators(rows)
            if ind:
                return code, {"name": label, "class": klass, **ind}
        except Exception:  # noqa: BLE001
            return None
        return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(DEFENSIVE_ETFS))) as ex:
        for res in ex.map(_one, DEFENSIVE_ETFS):
            if res:
                out[res[0]] = res[1]
    return out


def _margin_from_eastmoney() -> dict:
    """Margin financing balance via Eastmoney datacenter (works when SSE/akshare blocks CI).

    RPTA_RZRQ_LSHJ: RZYE 融资余额 / RZMRE 融资买入额 (元); DIM_DATE is the trading day.
    """
    out: dict = {"rows": []}
    try:
        u = ("https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPTA_RZRQ_LSHJ"
             "&columns=ALL&sortColumns=DIM_DATE&sortTypes=-1&pageSize=8")
        raw = http(u, {"Referer": "https://data.eastmoney.com/"}, timeout=15)
        data = json.loads(raw.decode("utf-8", "replace"))
        rows = []
        for r in (data.get("result") or {}).get("data") or []:
            try:
                rows.append({
                    "date": str(r.get("DIM_DATE") or "")[:10],
                    "balance_yi": round(float(r.get("RZYE") or 0) / 1e8, 1),
                    "buy_yi": round(float(r.get("RZMRE") or 0) / 1e8, 1),
                })
            except (TypeError, ValueError):
                continue
        rows.sort(key=lambda x: x["date"])
        if len(rows) >= 2:
            last, prev = rows[-1], rows[-2]
            out.update(date=last["date"], balance_yi=last["balance_yi"],
                       change_yi=round(last["balance_yi"] - prev["balance_yi"], 1),
                       buy_yi=last["buy_yi"], rows=rows[-5:], source="eastmoney")
    except Exception as exc:  # noqa: BLE001
        print(f"[margin] eastmoney fallback failed: {exc}", flush=True)
    return out


def fetch_margin_balance() -> dict:
    """Margin financing balance (daily, T-1) with day-over-day change — leverage sentiment.

    Primary: akshare SSE margin table. Fallback: Eastmoney datacenter RPTA_RZRQ_LSHJ,
    which stays reachable when query.sse.com.cn is throttled from CI runners.
    """
    out = {"rows": []}
    try:
        import akshare as ak
        now = datetime.now(CST)
        start = (now - timedelta(days=12)).strftime("%Y%m%d")
        end = now.strftime("%Y%m%d")
        df = ak.stock_margin_sse(start_date=start, end_date=end)
        if df is not None and len(df):
            col_date = [c for c in df.columns if "日期" in str(c)][0]
            col_bal = [c for c in df.columns if "融资余额" in str(c)][0]
            col_buy = [c for c in df.columns if "融资买入额" in str(c)][0]
            rows = []
            for _, r in df.iterrows():
                try:
                    rows.append({"date": str(r[col_date]), "balance_yi": round(float(r[col_bal]) / 1e8, 1),
                                 "buy_yi": round(float(r[col_buy]) / 1e8, 1)})
                except (TypeError, ValueError):
                    continue
            rows.sort(key=lambda x: x["date"])
            if len(rows) >= 2:
                last, prev = rows[-1], rows[-2]
                out["date"] = last["date"]
                out["balance_yi"] = last["balance_yi"]
                out["change_yi"] = round(last["balance_yi"] - prev["balance_yi"], 1)
                out["buy_yi"] = last["buy_yi"]
                out["rows"] = rows[-5:]
    except Exception as exc:  # noqa: BLE001
        print(f"[margin] akshare failed: {exc}", flush=True)
    if not out.get("rows"):
        out = _margin_from_eastmoney()
    return out


def build_national_team(team_volume: dict, global_markets: dict) -> dict:
    """Daily proxy for the national-team / broad-index ETF activity.

    This is not a shareholder disclosure: it combines broad-index ETF volume spikes
    with share creation/redemption, index money flow and margin leverage so the brief
    can say what the state-team proxy did today. Missing share data is never filled in.
    """
    gm = global_markets or {}
    tv = team_volume or {}
    shares = gm.get("etf_shares") or {}
    share_rows = shares.get("rows") or []
    share_by_code = {str(r.get("code") or "").zfill(6): r for r in share_rows}
    rows = []
    for code, info in tv.items():
        pure = str(code or "")[-6:]
        sh = share_by_code.get(pure) or {}
        rows.append({
            "code": code,
            "name": info.get("name") or sh.get("name") or code,
            "date": info.get("date"),
            "pct": info.get("pct"),
            "vol_ratio": info.get("vol_ratio"),
            "volume_yi": info.get("volume_yi"),
            "shares_change_yi": sh.get("change_yi"),
        })
    hot = [r for r in rows if (r.get("vol_ratio") or 0) >= 1.5]
    up_hot = [r for r in hot if (r.get("pct") or 0) >= 0]
    down_hot = [r for r in hot if (r.get("pct") or 0) < 0]
    share_total = shares.get("total_change_yi")
    index_flow = gm.get("index_flow") or []
    margin = gm.get("margin") or {}
    if hot and up_hot and not down_hot:
        action = "托底/护盘"
    elif hot and down_hot and not up_hot:
        action = "放量下跌（护盘出货或砸盘）"
    elif hot:
        action = "多空分化放量"
    elif share_total is not None and share_total > 0:
        action = "份额小幅净申购"
    elif share_total is not None and share_total < 0:
        action = "份额净赎回"
    else:
        action = "缩量无动作"
    evidence = []
    for r in hot:
        evidence.append(f"{r['name']} 量比{r['vol_ratio']}x、涨跌{r['pct']:+.2f}%")
    if share_total is not None:
        evidence.append(f"宽基ETF份额净变化 {share_total:+.1f} 亿份")
    if index_flow:
        main_sum = sum(float(x.get("main_yi") or 0) for x in index_flow)
        evidence.append(f"三大指数主力合计 {main_sum:+.1f} 亿")
    if margin.get("change_yi") is not None:
        evidence.append(f"融资余额环比 {margin.get('change_yi'):+.1f} 亿")
    return {
        "action": action,
        "brief": "；".join(evidence) if evidence else "宽基ETF无明显放量/份额变化",
        "rows": rows,
        "hot": hot,
        "shares_total_change_yi": share_total,
        "index_flow": index_flow,
        "margin": margin,
        "is_proxy": True,
        "note": "代理指标，非汇金/证金持仓披露",
    }


def fetch_global_markets() -> dict:
    """Overnight cross-asset snapshot: oil, metals, US futures/indices, HSI, and bond yields."""
    result: dict = {"futures": [], "indices": [], "bonds": {}, "fx": {}, "errors": [], "unavailable": GLOBAL_UNAVAILABLE}
    try:
        quotes = _global_quotes()
        for name, sym, unit in GLOBAL_FUTURES:
            q = quotes.get(sym)
            if q:
                result["futures"].append({"name": name, **q, "unit": unit})
        for name, sym, unit in GLOBAL_INDICES:
            q = quotes.get(sym)
            if q:
                result["indices"].append({"name": name, **q, "unit": unit})
    except Exception as exc:  # noqa: BLE001
        result["errors"].append(f"global quotes: {exc}")

    # These blocks are independent HTTP/akshare calls; run the whole set concurrently so
    # total latency is the slowest source rather than the sum of ~12 sequential calls.
    def _hk():
        return fetch_hk_tech() or None

    def _flow():
        rows = fetch_index_moneyflow()
        if rows:
            return [("index_flow", rows)]
        proxy = _market_flow_from_industries()
        return [("market_flow", proxy)] if proxy else []

    def _etf_shares_task():
        from pathlib import Path as _P
        root = _P(__file__).resolve().parent
        state = (root.parent / "data" / "sector_brief" / "etf_shares.json") if (root.parent / ".github").exists() else (root / "data" / "etf_shares.json")
        etf = fetch_etf_shares(state)
        return etf if etf.get("rows") else None

    def _cal_task():
        cal = fetch_economic_calendar()
        return cal if (cal.get("today") or cal.get("upcoming")) else None

    def _sox_task():
        try:
            import akshare as ak
        except Exception:  # noqa: BLE001
            return []
        us_daily = getattr(ak, "index_us_stock_sina", None) or getattr(ak, "index_us_daily_sina", None)
        rows = []
        for name, symbol, unit in GLOBAL_SINA_DAILY:
            try:
                df = us_daily(symbol=symbol)
                if df is not None and len(df) >= 2:
                    last = df.iloc[-1]
                    prev = df.iloc[-2]
                    close, old = float(last["close"]), float(prev["close"])
                    pct = round((close / old - 1) * 100, 2) if old else 0.0
                    rows.append({
                        "name": name, "price": round(close, 2), "pct": pct,
                        "time": str(last["date"]), "unit": unit,
                    })
            except Exception:  # noqa: BLE001
                continue
        return rows

    def _bonds_task():
        """US/CN treasury yields via akshare (daily close; US row is often one day behind)."""
        import akshare as ak  # lazy import; only needed for the bond block
        bond_fn = getattr(ak, "bond_zh_us_yield_em", None) or getattr(ak, "bond_zh_us_rate", None)
        if bond_fn is None:
            raise AttributeError("akshare has neither bond_zh_us_yield_em nor bond_zh_us_rate")
        df = bond_fn(start_date=(datetime.now(CST) - timedelta(days=40)).strftime("%Y%m%d"))
        if df is None or not len(df):
            return {}
        df = df.dropna(subset=["日期"])
        row = df.iloc[-1].to_dict()

        # US yields are often blank on the latest row (published a day later), so take the
        # last non-null value and its previous non-null value per series.
        def pair(column: str):
            if column not in df.columns:
                alt = column.replace("收益率", "")
                if alt in df.columns:
                    column = alt
                else:
                    return None, None, None
            series = df[column].dropna().tolist()
            if not series:
                return None, None, None
            cur = float(series[-1])
            old = float(series[-2]) if len(series) > 1 else None
            change = None if old is None else round((cur - old) * 100, 1)
            return round(cur, 3), change, None

        us10, us10_chg, _ = pair("美国国债收益率10年")
        us2, us2_chg, _ = pair("美国国债收益率2年")
        us30, us30_chg, _ = pair("美国国债收益率30年")
        cn10, cn10_chg, _ = pair("中国国债收益率10年")
        spread, spread_chg, _ = pair("美国国债收益率10年-2年")
        us_dates = df.dropna(subset=["美国国债收益率10年"])["日期"].tolist()
        us_date = str(us_dates[-1]) if us_dates else None
        return {
            "date": str(row.get("日期")),
            "us_date": us_date,
            "us10": us10, "us10_chg": us10_chg,
            "us2": us2, "us2_chg": us2_chg,
            "us30": us30, "us30_chg": us30_chg,
            "us_spread_10_2": spread, "us_spread_chg": spread_chg,
            "cn10": cn10, "cn10_chg": cn10_chg,
        }

    def _margin_task():
        margin = fetch_margin_balance()
        return margin if margin.get("rows") else None

    tasks = [
        ("us_leaders", fetch_us_leaders),
        ("hk_tech", _hk),
        ("flow", _flow),
        ("margin", _margin_task),
        ("etf_shares", _etf_shares_task),
        ("calendar", _cal_task),
        ("futures_asia", fetch_a50_and_hsi_futures),
        ("asia_peers", fetch_asia_peers),
        ("fx", fetch_dollar_and_cnh),
        ("sox", _sox_task),
        ("bonds", _bonds_task),
    ]
    def _run(key: str, fn):
        try:
            return key, fn(), None
        except Exception as exc:  # noqa: BLE001
            return key, None, exc

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(10, len(tasks))) as ex:
        futs = [ex.submit(_run, key, fn) for key, fn in tasks]
        outcomes = [fut.result() for fut in futs]
    # Merge in the original task order so section ordering stays deterministic.
    for key, val, err in outcomes:
        if err is not None:
            result["errors"].append(f"{key}: {err}")
            continue
        if key in ("us_leaders", "hk_tech", "margin", "etf_shares", "calendar"):
            if val:
                result[key] = val
        elif key == "flow":
            for name, payload in (val or []):
                result[name] = payload
        elif key == "futures_asia":
            result["futures"] += val or []
        elif key == "asia_peers":
            if val:
                result["asia_peers"] = val
        elif key == "fx":
            if isinstance(val, dict) and "error" in val:
                result["errors"].append(f"fx: {val['error']}")
            elif val:
                result["fx"] = val
        elif key == "sox":
            result["indices"] += val or []
        elif key == "bonds":
            if val:
                result["bonds"] = val
    return result


# ---------------------------------------------------------------- news

def _clean_text(text: str) -> str:
    text = re.sub(r"<[^>]+>", "", str(text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _news_key(text: str) -> str:
    norm = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", text)[:40]
    return hashlib.md5(norm.encode("utf-8")).hexdigest()


def fetch_sina(limit: int = 800, pages: int = 30) -> list[dict]:
    items = []
    # 7x24 feed has ~50 items/page, ~35 pages/day on busy days. 30 pages (~1500 items)
    # covers a full weekend + Monday morning so weekend news is not lost.
    pages = max(1, int(pages or 30))

    def _page(page: int) -> list[dict] | None:
        q = urllib.parse.urlencode({
            "page": str(page), "page_size": "50", "zhibo_id": "152",
            "tag_id": "0", "type": "0", "dire": "f", "dpc": "1",
        })
        try:
            data = get_json("https://zhibo.sina.com.cn/api/zhibo/feed?" + q,
                            {"Referer": "https://finance.sina.com.cn/7x24/"})
        except Exception:  # noqa: BLE001 - keep other pages if one fails
            return None
        feed = ((data.get("result") or {}).get("data") or {}).get("feed") or {}
        page_items: list[dict] = []
        for row in feed.get("list") or []:
            text = _clean_text(row.get("rich_text"))
            if not text:
                continue
            tags = [t.get("name") for t in (row.get("tag") or []) if isinstance(t, dict)]
            important = bool(row.get("is_focus") or row.get("is_top") or (row.get("top_value") or 0))
            page_items.append({
                "source": "新浪7x24",
                "time": str(row.get("create_time") or ""),
                "text": text,
                "tags": tags,
                "important": important,
                "hot": int(row.get("top_value") or 0),
            })
        return page_items

    # Pages are independent; fetch in order-preserving batches so results stay newest-first.
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, pages)) as ex:
        for page_items in ex.map(_page, range(1, pages + 1)):
            if page_items:
                items.extend(page_items)
    return items[:limit]


def fetch_wallstreetcn(limit: int = 400, pages: int = 4) -> list[dict]:
    items = []
    pages = max(1, int(pages or 4))
    for channel in ("a-stock-channel", "global-channel"):
        cursor = ""
        for _page in range(pages):
            q = urllib.parse.urlencode({"channel": channel, "client": "pc", "limit": "100"})
            if cursor:
                q += "&cursor=" + str(cursor)
            data = get_json("https://api-one-wscn.awtmt.com/apiv1/content/lives?" + q,
                            {"Referer": "https://wallstreetcn.com/"})
            payload = data.get("data") or {}
            batch = payload.get("items") or []
            if not batch:
                break
            for row in batch:
                text = _clean_text(row.get("content_text") or row.get("title"))
                if not text:
                    continue
                ts = row.get("display_time")
                score = int(row.get("score") or 0)
                items.append({
                    "source": "华尔街见闻",
                    "time": datetime.fromtimestamp(int(ts), CST).strftime("%Y-%m-%d %H:%M") if ts else "",
                    "text": text,
                    "tags": list(row.get("channels") or [])[:2],
                    "important": score >= 2 or bool(row.get("title")),
                    "hot": score,
                })
            cursor = payload.get("next_cursor") or ""
            if not cursor:
                break
            time.sleep(0.2)
    return items[:limit]


def _cls_sign(params: dict) -> str:
    query = "&".join(f"{k}={v}" for k, v in sorted(params.items()))
    return hashlib.md5(hashlib.sha1(query.encode()).hexdigest().encode()).hexdigest()


def fetch_cls(limit: int = 80) -> list[dict]:
    rn = str(max(20, min(int(limit or 80), 100)))
    params = {"appName": "CailianpressWeb", "os": "web", "sv": "7.7.5", "rn": rn}
    params["sign"] = _cls_sign(params)
    data = get_json("https://www.cls.cn/v1/roll/get_roll_list?" + urllib.parse.urlencode(params),
                    {"Referer": "https://www.cls.cn/telegraph"})
    items = []
    for row in ((data.get("data") or {}).get("roll_data") or []):
        text = _clean_text(row.get("title") + " " + row.get("content")) if row.get("title") else _clean_text(row.get("content"))
        if not text:
            continue
        subjects = [s.get("subject_name") for s in (row.get("subjects") or []) if isinstance(s, dict)]
        ts = row.get("ctime")
        level = str(row.get("level") or "").upper()
        important = level in ("A", "B") or bool(row.get("is_top")) or bool(row.get("bold"))
        items.append({
            "source": "财联社",
            "time": datetime.fromtimestamp(int(ts), CST).strftime("%Y-%m-%d %H:%M") if ts else "",
            "text": text,
            "tags": subjects[:3],
            "important": important,
            "hot": {"A": 3, "B": 2, "C": 0}.get(level, 0) + (2 if row.get("is_top") else 0),
        })
    return items[:limit]


def _is_older(ts: str, cutoff: datetime) -> bool:
    """True when ts (YYYY-MM-DD HH:MM or YYYY-MM-DD) is before cutoff."""
    if not ts:
        return False
    try:
        parsed = datetime.strptime(ts[:16], "%Y-%m-%d %H:%M").replace(tzinfo=CST)
    except ValueError:
        try:
            parsed = datetime.strptime(ts[:10], "%Y-%m-%d").replace(tzinfo=CST)
        except ValueError:
            return False
    return parsed < cutoff


def fetch_gov_policy(limit: int = 30) -> list[dict]:
    """First-hand policy headlines from the State Council (gov.cn) RSS."""
    raw = http("https://www.gov.cn/pushinfo/v150203/rss.xml", timeout=20).decode("utf-8", "replace")
    items = []
    for block in re.findall(r"<item>(.*?)</item>", raw, flags=re.S)[:limit * 2]:
        title = _clean_text(re.search(r"<title>(.*?)</title>", block, flags=re.S).group(1) if re.search(r"<title>(.*?)</title>", block, flags=re.S) else "")
        link = re.search(r"<link>(.*?)</link>", block, flags=re.S)
        pub = re.search(r"<pubDate>(.*?)</pubDate>", block, flags=re.S)
        if not title:
            continue
        ts = ""
        if pub:
            try:
                from email.utils import parsedate_to_datetime
                # gov.cn labels Beijing local time as GMT; read it as-is to avoid +8h drift.
                ts = parsedate_to_datetime(pub.group(1)).strftime("%Y-%m-%d %H:%M")
            except Exception:  # noqa: BLE001
                ts = pub.group(1)
        items.append({
            "source": "中国政府网",
            "time": ts,
            "text": title,
            "url": link.group(1).strip() if link else "",
            "tags": ["政策"],
            "important": True,
            "hot": 2,
        })
    return items


def fetch_news(since: datetime | None = None, policy_since: datetime | None = None,
               fast: bool = False) -> dict:
    """Return deduped news list within time window and per-source error notes.

    Deep sessions (premarket/midday/evening) pull a wide window so unpriced policy
    and rumor items are not missed. Intraday `fast=True` only needs the last few
    hours, so each source is truncated and the four sources run in parallel.
    """
    out, errors = [], []
    if fast:
        jobs = {
            "sina": lambda: fetch_sina(limit=250, pages=4),
            "wallstreetcn": lambda: fetch_wallstreetcn(limit=120, pages=1),
            "cls": lambda: fetch_cls(limit=50),
            "gov": lambda: fetch_gov_policy(limit=20),
        }
    else:
        jobs = {
            "sina": lambda: fetch_sina(limit=1500, pages=30),
            "wallstreetcn": lambda: fetch_wallstreetcn(limit=400, pages=4),
            "cls": lambda: fetch_cls(limit=80),
            "gov": lambda: fetch_gov_policy(limit=40),
        }
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(fn): name for name, fn in jobs.items()}
        for fut in concurrent.futures.as_completed(futs):
            name = futs[fut]
            try:
                out.extend(fut.result() or [])
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{name}: {exc}")
    if policy_since:
        # State Council RSS keeps older items; only keep policies inside the recent window.
        out = [it for it in out
               if not (it.get("source") == "中国政府网" and _is_older(it.get("time", ""), policy_since))]
    deduped, seen = [], set()
    for item in out:
        key = _news_key(item["text"])
        if key in seen:
            continue
        seen.add(key)
        if since and item["time"]:
            try:
                ts = datetime.strptime(item["time"], "%Y-%m-%d %H:%M").replace(tzinfo=CST)
                if ts < since:
                    continue
            except ValueError:
                pass
        deduped.append(item)
    deduped.sort(key=lambda it: it["time"], reverse=True)
    return {"items": deduped, "errors": errors}
