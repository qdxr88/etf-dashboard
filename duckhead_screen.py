"""Full A-share pure-pattern scanner (纯体态选妃) with isolated 2-year daily cache."""
import json
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from threading import Lock, Thread

import pandas as pd
import requests

import tushare_factor_screen
import duckhead_metrics
import sxfeed
import ts_funds
from etf_analysis import CHINA_TIME, tencent_daily
from stock_patterns import CHIP_ACTIVATION_HILL, VOL_PRICE_HEALTHY, should_retain_watch, watch_pool_limit
from stock_screen import (
    apply_selection,
    check_turnover,
    company_industry,
    fetch_turnovers,
    load_profiles,
    market_caps,
    niuniugu_daily,
    patch_live_kline60,
    pool_broken,
    positive_daily_values,
    profile_lock,
    public_industries,
    signals,
    sina_daily,
    update_profiles,
)

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / ".tushare-cache" / "duckhead"
BARS_DIR = CACHE / "bars"
UNIVERSE_CACHE = CACHE / "universe.json"
HK_UNIVERSE_CACHE = CACHE / "hk_universe.json"
REPORT = CACHE / "report.json"
POOL = CACHE / "pool.json"

PRICES = ["open", "close", "high", "low"]
CNINFO_STOCKS = "https://www.cninfo.com.cn/new/data/szse_stock.json"
A_SHARE_PREFIX = ("60", "68", "00", "30", "43", "83", "87", "92")
_DIRECT = requests.Session()
_DIRECT.trust_env = False

lock = Lock()
progress = ""
progress_done = 0
progress_total = 0
progress_hits = 0
error = ""
last_attempt = 0
profile_attempt = 0


def _set_progress(text, done=0, total=0, hits=0):
    global progress, progress_done, progress_total, progress_hits
    progress = text
    progress_done = done
    progress_total = total
    progress_hits = hits


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False), encoding="utf8")
    tmp.replace(path)


def load_pool():
    if POOL.exists():
        try:
            data = json.loads(POOL.read_text(encoding="utf8"))
            if isinstance(data, dict):
                return {code: info for code, info in data.items()
                        if has_multiple_patterns(info.get("entry_patterns"))}
        except (ValueError, OSError):
            pass
    if REPORT.exists():
        try:
            report = json.loads(REPORT.read_text(encoding="utf8"))
            day = report.get("day", "")
            return {
                r["code"]: dict(
                    code=r["code"],
                    name=r.get("name", r["code"]),
                    entry_day=r.get("entry_day") or day,
                    entry_price=r.get("entry_price") or r.get("price"),
                    entry_patterns=list(r.get("entry_patterns") or r.get("patterns") or []),
                    watch_limit=r.get("watch_limit") or watch_pool_limit(r.get("patterns")),
                )
                for r in report.get("rows", [])
                if r.get("code") and meets_market_cap(r) and eligible_patterns(r)
            }
        except (ValueError, OSError):
            pass
    return {}


def save_pool(selected, day):
    data = {
        r["code"]: dict(
            code=r["code"],
            name=r.get("name", r["code"]),
            entry_day=r.get("entry_day") or day,
            entry_price=r.get("entry_price") or r.get("price"),
            entry_patterns=list(r.get("entry_patterns") or r.get("patterns") or []),
            watch_limit=int(r.get("watch_limit") or watch_pool_limit(r.get("entry_patterns") or r.get("patterns"))),
        )
        for r in selected
    }
    save(POOL, data)


def is_st(name):
    return bool(name and "ST" in str(name).upper())


def _is_hk(code):
    return str(code or "").upper().endswith(".HK")


def _tencent_symbol(code):
    code = str(code or "")
    if code.upper().endswith(".HK"):
        return "hk" + code[:-3]
    if code.startswith(("6", "9")):
        return "sh" + code
    if code.startswith(("0", "2", "3")):
        return "sz" + code
    return "bj" + code


def _safe_float(val):
    try:
        v = float(val)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def fetch_tencent_quotes(symbols):
    """Batch-fetch live intraday quotes from qt.gtimg.cn (direct session, no proxy)."""
    syms = list(dict.fromkeys(symbols))
    if not syms:
        return {}
    chunks = [syms[i:i + 60] for i in range(0, len(syms), 60)]
    results = {}

    def _fetch_chunk(chunk):
        out = {}
        url = "https://qt.gtimg.cn/q=" + ",".join(chunk)
        for attempt in range(2):
            try:
                r = _DIRECT.get(url, timeout=12)
                r.raise_for_status()
                text = r.text
                break
            except Exception:
                if attempt == 1:
                    return out
                time.sleep(0.4)
        for line in text.splitlines():
            if "=" not in line or "~" not in line:
                continue
            head, body = line.split("=", 1)
            sym = head.strip()
            if sym.startswith("v_"):
                sym = sym[2:]
            body = body.strip().strip(';').strip('"')
            parts = body.split("~")
            if len(parts) < 46:
                continue
            price = _safe_float(parts[3])
            op = _safe_float(parts[5])
            hi = _safe_float(parts[33])
            lo = _safe_float(parts[34])
            vol_raw = _safe_float(parts[6])
            amt_raw = _safe_float(parts[37])
            fcap = _safe_float(parts[44])
            cap = _safe_float(parts[45])
            tstr = str(parts[30] or "").strip()
            day_iso = ""
            if len(tstr) >= 10 and "/" in tstr[:10]:
                day_iso = tstr[:10].replace("/", "-")
            elif len(tstr) >= 8 and tstr[:8].isdigit():
                day_iso = f"{tstr[:4]}-{tstr[4:6]}-{tstr[6:8]}"
            if not day_iso or not price or price <= 0 or not op or op <= 0 or not hi or not lo or not vol_raw or vol_raw <= 0:
                continue
            extra_hk = {}
            if sym.startswith("hk"):
                vol = vol_raw
                pe_v = _safe_float(parts[39]) if len(parts) > 39 else None
                pb_v = _safe_float(parts[58]) if len(parts) > 58 else None
                tr_v = _safe_float(parts[59]) if len(parts) > 59 else None
                extra_hk = dict(
                    pe=round(pe_v, 2) if pe_v and pe_v > 0 else None,
                    pb=round(pb_v, 2) if pb_v and pb_v > 0 else None,
                    turnover=round(tr_v, 2) if tr_v and tr_v > 0 else None,
                )
            else:
                # qt.gtimg.cn reports STAR (688/689) volume in shares, main/SZ/BJ in lots (100 shares).
                # Self-verify against parts[37] (amount in 万元) so units always match Tushare daily.vol (lots).
                if amt_raw and amt_raw > 0:
                    err_shares = abs((vol_raw * price / 1e4) - amt_raw)
                    err_lots = abs((vol_raw * 100.0 * price / 1e4) - amt_raw)
                    vol = (vol_raw / 100.0) if err_shares < err_lots else vol_raw
                elif sym[2:].startswith(("688", "689")):
                    vol = vol_raw / 100.0
                else:
                    vol = vol_raw
            out[sym] = dict(
                day=day_iso,
                name=parts[1],
                open=op,
                price=price,
                high=hi,
                low=lo,
                vol=vol,
                cap=round(cap, 2) if cap and cap > 0 else None,
                float_cap=round(fcap, 2) if fcap and fcap > 0 else (round(cap, 2) if cap and cap > 0 else None),
                **extra_hk,
            )
        return out

    with ThreadPoolExecutor(8) as pool:
        for chunk_res in pool.map(_fetch_chunk, chunks):
            results.update(chunk_res)
    return results


def _overlay_live_bar(bars, vol_map, quote):
    """Return (bars, vol_map) with today's live intraday bar appended or updated."""
    if not bars or not quote:
        return bars, vol_map
    qday = quote["day"]
    last_day = bars[-1][0]
    if qday < last_day:
        return bars, vol_map
    live_bar = [qday, quote["open"], quote["price"], quote["high"], quote["low"]]
    new_vol = dict(vol_map)
    new_vol[qday] = quote["vol"]
    if qday == last_day:
        return [*bars[:-1], live_bar], new_vol
    return [*bars, live_bar], new_vol


def fetch_hk_universe(day):
    """Fetch Hong Kong main-board stock list via Tushare hk_basic (cached up to 7 days)."""
    if HK_UNIVERSE_CACHE.exists():
        try:
            cached = json.loads(HK_UNIVERSE_CACHE.read_text(encoding="utf8"))
            cday = cached.get("day", "")
            if cday and (pd.Timestamp(str(day)) - pd.Timestamp(cday)).days <= 7 and len(cached.get("stocks", [])) >= 500:
                return cached["stocks"]
        except (ValueError, OSError):
            pass
    if not sxfeed.available():
        return []
    try:
        df = sxfeed.api("hk_basic", list_status="L")
    except Exception:
        return []
    stocks = []
    for row in df.itertuples(index=False):
        ts = str(getattr(row, "ts_code", "") or "")
        name = str(getattr(row, "name", "") or ts)
        mkt = str(getattr(row, "market", "") or "")
        if not re.fullmatch(r"\d{5}\.HK", ts) or (mkt and mkt != "主板"):
            continue
        ld = str(getattr(row, "list_date", "") or "").strip()
        stocks.append(dict(code=ts, symbol="hk" + ts[:5], name=name, list_date=ld))
    if stocks:
        save(HK_UNIVERSE_CACHE, dict(day=str(day), stocks=stocks))
    return stocks


def download_hk_two_year(code, start):
    """Download 2 years of forward-adjusted daily OHLCV bars for one HK stock from Tencent."""
    sym = _tencent_symbol(code)
    url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,,,540,qfq"
    r = _DIRECT.get(url, timeout=12)
    r.raise_for_status()
    node = (r.json().get("data") or {}).get(sym) or {}
    raw = node.get("qfqday") or node.get("day") or []
    start_iso = str(start)
    bars = []
    vol_map = {}
    for item in raw:
        if len(item) < 6:
            continue
        d = str(item[0])[:10]
        if d < start_iso:
            continue
        o, c, h, l, v = (_safe_float(item[i]) for i in (1, 2, 3, 4, 5))
        if not (o and c and h and l and o > 0 and c > 0 and h > 0 and l > 0):
            continue
        bars.append([d, o, c, h, l])
        if v and v > 0:
            vol_map[d] = v
    if not bars:
        raise ValueError("Missing HK prices")
    return dict(adjusted=bars, volume=vol_map, source="腾讯港股", start=start_iso)


def _scan_hk_stocks(day, start, existing_pool):
    """Scan liquid Hong Kong main-board stocks (30 <= cap < 5000 亿 HKD) with live intraday bars."""
    hk_list = fetch_hk_universe(day)
    if not hk_list:
        return [], [], {}, {}, 0, 0
    _set_progress(f"正在拉取 {len(hk_list)} 只港股实时行情初筛…", 0, len(hk_list), 0)
    quotes = fetch_tencent_quotes([s["symbol"] for s in hk_list])
    active = []
    meta_hk = {}
    for s in hk_list:
        q = quotes.get(s["symbol"])
        if not q:
            continue
        cap = q.get("cap") or 0
        fcap = q.get("float_cap") or cap
        if (30 <= cap < 5000 and fcap >= 30 and q["price"] >= 1.0) or (s["code"] in existing_pool):
            active.append((s, q))
            meta_hk[s["code"]] = dict(
                code=s["code"], name=s["name"], industry="港股", market="HK",
                cap=q.get("cap"), float_cap=fcap,
            )
    if not active:
        return [], [], {}, {}, len(hk_list), 0

    candidates = []
    watch_candidates = []
    bars_by_code = {}
    scanned = 0
    done = 0
    total_active = len(active)
    counter_lock = Lock()

    def _proc_hk(item):
        nonlocal done, scanned
        s, q = item
        code, name = s["code"], s["name"]
        qday = q["day"]
        cp = BARS_DIR / ("hk_" + code[:-3] + ".json")
        cd = None
        if cp.exists():
            try:
                cached = json.loads(cp.read_bytes())
                if cached.get("adjusted"):
                    last_d = cached["adjusted"][-1][0]
                    if (pd.Timestamp(qday) - pd.Timestamp(last_d)).days <= 4:
                        cd = cached
            except (OSError, ValueError):
                cd = None
        if cd is None:
            try:
                cd = download_hk_two_year(code, start)
                save(cp, cd)
            except Exception:
                cd = None
        hit = None
        ok = False
        bars_live = None
        if cd and cd.get("adjusted"):
            bars_live, vol_live = _overlay_live_bar(cd["adjusted"], cd.get("volume") or {}, q)
            if bars_live and bars_live[-1][0] == qday:
                ok = True
                hit = evaluate_bars(code, name, bars_live, vol_live, qday, include_watch=(code in existing_pool))
                if hit:
                    hit["source"] = "腾讯港股"
                    hit["market"] = "HK"
                    hit["industry"] = "港股"
        with counter_lock:
            done += 1
            if ok:
                scanned += 1
            if hit:
                if hit.get("pick"):
                    candidates.append(hit)
                else:
                    watch_candidates.append(hit)
                bars_by_code[code] = bars_live
            if done % 25 == 0 or done == total_active:
                _set_progress(
                    f"正在扫描港股日线 {done}/{total_active}（初筛命中 {len(candidates)} 只）",
                    done, total_active, len(candidates),
                )

    with ThreadPoolExecutor(10) as pool:
        list(pool.map(_proc_hk, active))
    return candidates, watch_candidates, bars_by_code, meta_hk, total_active, scanned


def latest_trading_day():
    """Determine the latest completed A-share trading date with fallbacks."""
    if sxfeed.available():
        now = datetime.now(CHINA_TIME)
        try:
            dates = sxfeed.api("daily", ts_code="000001.SZ",
                               start_date=(now-pd.Timedelta(days=14)).strftime("%Y%m%d"),
                               end_date=now.strftime("%Y%m%d"))
            if not dates.empty:
                return datetime.strptime(str(dates.trade_date.max()), "%Y%m%d").date()
        except (RuntimeError, ValueError, AttributeError):
            pass
    for code in ("000001", "600519"):
        for attempt in range(2):
            try:
                quotes = tencent_daily(code, adjusted=True, count=5)
                return quotes["日期"].iloc[-1].date()
            except Exception:
                time.sleep(1 + attempt)
    try:
        r = requests.post("https://niuniugu.cn/api/stock/flowRank", timeout=10,
                          json=dict(days=1, pageNum=1, pageSize=1, orderBy="mainMoney", order="desc"))
        r.raise_for_status()
        return pd.Timestamp(r.json()["data"]["endDate"]).date()
    except Exception:
        pass
    for cache in (UNIVERSE_CACHE, REPORT):
        if cache.exists():
            try:
                return pd.Timestamp(json.loads(cache.read_text(encoding="utf8"))["day"]).date()
            except Exception:
                pass
    raise RuntimeError("无法获取最新交易日期")


def make_kline(bars, volume, count=60):
    return [
        [b[0], round(float(b[1]), 2), round(float(b[2]), 2),
         round(float(b[3]), 2), round(float(b[4]), 2),
         round(float(volume.get(b[0]) or 0), 1)]
        for b in bars[-count:]
    ]


def make_kline15(bars, volume):
    return make_kline(bars, volume, 15)


def has_multiple_patterns(patterns):
    uniq = {p.strip() for p in patterns or [] if p and p.strip()}
    return len(uniq) >= 2 or CHIP_ACTIVATION_HILL in uniq


def meets_market_cap(row):
    return row.get("cap") is None or row["cap"] >= 30


def eligible_patterns(row):
    """Only watch rows without a new signal may rely on their entry patterns."""
    patterns = row.get("patterns")
    if row.get("watch_only"):
        if not has_multiple_patterns(row.get("entry_patterns")):
            return False
        if not patterns:
            return True
    return has_multiple_patterns(patterns)


MIN_TWO_WEEK_YANG_PCT = 4.0


def _attach_recent_yang(row, bars=None):
    """Populate recent_yang_10d (2-week / 10 trading days) and recent_yang_pct (15d) max single-day bullish gain."""
    seq = bars if bars is not None else (row.get("kline60") or [])
    if len(seq) >= 2:
        for win, pct_key, day_key in ((11, "recent_yang_10d", "recent_yang_10d_day"),
                                      (16, "recent_yang_pct", "recent_yang_day")):
            sub = seq[-win:]
            best, best_day = None, ""
            for i in range(1, len(sub)):
                prev_c, op, cl = sub[i - 1][2], sub[i][1], sub[i][2]
                if prev_c and prev_c > 0 and cl >= op:
                    g = (cl / prev_c - 1.0) * 100.0
                    if best is None or g > best:
                        best = g
                        best_day = str(sub[i][0])
            row[pct_key] = round(best, 2) if best is not None else 0.0
            row[day_key] = best_day
    return row


def has_two_week_mid_yang(row, bars=None, min_pct=MIN_TWO_WEEK_YANG_PCT):
    """Require at least one bullish candle with >= 4% single-day gain within the past 2 weeks (10 trading days)."""
    _attach_recent_yang(row, bars)
    val = row.get("recent_yang_10d")
    if val is None:
        return True
    return float(val) >= min_pct - 1e-9


def compute_my_score(row):
    """Compute 0-100 composite score for 我的因子:
    1) Recent gain sweet-spot (0-30): rewards early gentle start, penalizes overextended run-ups;
    2) Matched factor count (0-30);
    3) Recent hot sector/industry resonance (0-20);
    4) Market cap sweet-spot near 100-300B CNY (0-20);
    5) Recent 15d bullish activation adjustment: >=+5% big yang (+8), 3%~5% mid yang (0), <3% no mid yang (-15).
    Returns (score: float, detail: str).
    """
    # 1. Recent gain (week 0-16 + gain20 0-14 = 0-30)
    w = row.get("week")
    if w is None:
        s_w = 8.0
    elif 1.0 <= w <= 7.0:
        s_w = 16.0  # 刚开始温和上涨：加分满分
    elif -2.0 <= w < 1.0:
        s_w = 12.0  # 蓄势待发
    elif 7.0 < w <= 11.0:
        s_w = 11.0  # 略有加速
    elif -6.0 <= w < -2.0:
        s_w = 9.0   # 温和回踩
    elif 11.0 < w <= 15.0:
        s_w = 5.0   # 短期偏高降分
    else:
        s_w = 2.0   # 短期过热或明显走弱低分

    g20 = row.get("gain20")
    if g20 is None:
        s_20 = 7.0
    elif 2.0 <= g20 <= 10.0:
        s_20 = 14.0  # 月度刚起势：满分
    elif -5.0 <= g20 < 2.0:
        s_20 = 11.0  # 底部横盘
    elif 10.0 < g20 <= 14.0:
        s_20 = 9.0   # 趋势初成
    elif -12.0 <= g20 < -5.0:
        s_20 = 8.0
    elif 14.0 < g20 <= 20.0:
        s_20 = 3.0   # 近一月涨太多明显降分
    else:
        s_20 = 5.0 if g20 < -12.0 else 1.0
    gain_score = s_w + s_20

    # 2. Matched factor count (0-30)
    pats = row.get("patterns") or []
    eff_pats = pats if pats else (row.get("entry_patterns") or [])
    n_pat = len(eff_pats)
    pat_map = {0: 0.0, 1: 10.0, 2: 17.0, 3: 23.0, 4: 27.0}
    pat_score = pat_map.get(n_pat, 30.0)
    if row.get("watch_only") and not pats:
        pat_score = round(pat_score * 0.75, 1)

    # 3. Recent hot industry / sector resonance (0-20)
    if row.get("hot_sector"):
        n_hot = max(1, len(row.get("hot_sectors") or []))
        hot_score = min(20.0, 16.0 + (n_hot - 1) * 2.0)
    else:
        hot_score = 4.0

    # 4. Market cap sweet-spot near 100-300B CNY (0-20)
    cap = row.get("cap")
    if cap is None or cap <= 0:
        cap_score = 10.0
    elif 100.0 <= cap <= 300.0:
        cap_score = 20.0
    elif (70.0 <= cap < 100.0) or (300.0 < cap <= 500.0):
        cap_score = 15.0
    elif (50.0 <= cap < 70.0) or (500.0 < cap <= 800.0):
        cap_score = 11.0
    elif (35.0 <= cap < 50.0) or (800.0 < cap <= 1500.0):
        cap_score = 7.0
    else:
        cap_score = 3.0

    # 5. Recent 15d bullish candle activation adjustment:
    #    >=5% big yang: +8 pts; 3%-5% mid yang: 0 pts; <3% (no medium yang, dead flat): -15 pts
    ry = row.get("recent_yang_pct")
    if ry is None:
        yang_adj = 8.0 if row.get("hot") else 0.0
        yang_txt = " · 阳+8" if yang_adj > 0 else ""
    elif ry >= 5.0 - 1e-9:
        yang_adj = 8.0
        yang_txt = " · 阳+8"
    elif ry >= 3.0 - 1e-9:
        yang_adj = 0.0
        yang_txt = ""
    else:
        yang_adj = -15.0
        yang_txt = " · 无中阳-15"

    total = round(min(100.0, max(0.0, gain_score + pat_score + hot_score + cap_score + yang_adj)), 1)
    detail = f"涨{gain_score:g} · 因{pat_score:g} · 热{hot_score:g} · 值{cap_score:g}{yang_txt}"
    return total, detail


def evaluate_bars(code, name, bars, volume, day_str, *, include_watch=False):
    """Run unified pattern matching & technical exclusion rules on one stock's daily bars."""
    if is_st(name) or not bars or bars[-1][0] != day_str:
        return None
    row = dict(code=code, name=name)
    row.update(signals(bars, volume, code))
    apply_selection(row, day_str)
    if not has_multiple_patterns(row.get("patterns")):
        row["pick"] = False
    if not has_two_week_mid_yang(row, bars):
        row["pick"] = False
    if not row["pick"] and not include_watch:
        return None
    row["kline60"] = make_kline(bars, volume, 180)
    row["kline15"] = row["kline60"][-15:]
    return row


def detect_duckhead(bars, volume):
    """Check if bars match the unified 老鸭头 pattern and return summary + kline60/kline15."""
    if not bars or len(bars) < 60:
        return None
    row = signals(bars, volume, "000001")
    if "老鸭头" not in row["patterns"]:
        return None
    row["kline60"] = make_kline(bars, volume, 180)
    row["kline15"] = row["kline60"][-15:]
    return row


def _filter_a_share_stocks(pairs):
    stocks = {}
    for code, name in pairs:
        code = str(code or "").strip()
        name = str(name or code).strip()
        if (not re.fullmatch(r"[0-9]{6}", code) or not code.startswith(A_SHARE_PREFIX)
                or name.startswith("PT") or "退" in name or is_st(name)):
            continue
        stocks[code] = dict(code=code, name=name)
    return sorted(stocks.values(), key=lambda x: x["code"])


def fetch_all_a_shares(day):
    """Fetch all non-ST A-share stocks (code, name): Tushare stock_basic -> CNINFO -> local cache."""
    stale_cache = None
    if UNIVERSE_CACHE.exists():
        try:
            cached = json.loads(UNIVERSE_CACHE.read_text(encoding="utf8"))
            cstocks = [s for s in cached.get("stocks", []) if not is_st(s.get("name"))]
            if len(cstocks) >= 4000:
                if cached.get("day") == str(day):
                    return cstocks
                stale_cache = cstocks
        except (ValueError, OSError):
            pass

    _set_progress("正在获取全市场 A 股列表…", 0, 1, 0)
    # 1) Prefer Tushare stock_basic when configured
    if sxfeed.available():
        try:
            df = sxfeed.api("stock_basic", list_status="L")
            if df is not None and not df.empty:
                pairs = [
                    (str(r.get("symbol") or str(r.get("ts_code") or "")[:6]), r.get("name"))
                    for _, r in df.iterrows()
                ]
                result = _filter_a_share_stocks(pairs)
                if len(result) >= 4000:
                    save(UNIVERSE_CACHE, dict(day=str(day), stocks=result))
                    return result
        except Exception:
            pass

    # 2) Fallback to CNINFO with browser headers (avoid 555 anti-bot rejection)
    cninfo_err = None
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": "https://www.cninfo.com.cn/",
    }
    for attempt in range(2):
        try:
            with requests.Session() as s:
                s.trust_env = False
                r = s.get(CNINFO_STOCKS, headers=headers, timeout=12)
                r.raise_for_status()
                rows = r.json().get("stockList") or []
            result = _filter_a_share_stocks((item.get("code"), item.get("zwjc")) for item in rows)
            if len(result) >= 4000:
                save(UNIVERSE_CACHE, dict(day=str(day), stocks=result))
                return result
        except (requests.RequestException, ValueError, KeyError) as exc:
            cninfo_err = exc
            if attempt == 0:
                time.sleep(0.8)

    # 3) Fallback to local Tushare stock_basic cache (.tushare-cache/tushare_funds/stock_basic_.json)
    sb_path = ROOT / ".tushare-cache" / "tushare_funds" / "stock_basic_.json"
    if sb_path.exists():
        try:
            sb = json.loads(sb_path.read_text(encoding="utf8"))
            if isinstance(sb, dict):
                result = _filter_a_share_stocks(
                    (str(k)[:6], v.get("name") if isinstance(v, dict) else v)
                    for k, v in sb.items()
                )
                if len(result) >= 4000:
                    save(UNIVERSE_CACHE, dict(day=str(day), stocks=result))
                    return result
        except (ValueError, OSError):
            pass

    # 4) Final fallback: reuse most recent universe.json cache rather than failing the scan
    if stale_cache:
        return stale_cache
    raise RuntimeError(f"无法获取全市场 A 股列表（巨潮返回：{cninfo_err}）")


def download_two_year(code, day, start, relay):
    """Download 2 years of adjusted daily OHLCV bars for one A-share stock."""
    source = "Tushare MCP" if relay else "腾讯财经"
    if relay:
        exchange = "SH" if code.startswith("6") else "SZ" if code.startswith(("0", "3")) else "BJ"
        params = dict(ts_code=f"{code}.{exchange}", start_date=start.strftime("%Y%m%d"),
                      end_date=day.strftime("%Y%m%d"))
        raw = sxfeed.api("daily", **params).sort_values("trade_date")
        source = raw.attrs.get("provider",source)
        factors = sxfeed.api("adj_factor", **params).set_index("trade_date").adj_factor
        frame = raw.set_index("trade_date")[PRICES].astype(float)
        factor = factors.reindex(frame.index).astype(float)
        if factor.isna().any() or (factor <= 0).any():
            raise ValueError("Missing adjustment factor")
        adjusted = frame.mul(factor / factor.iloc[-1], axis=0)
        adjusted.index = pd.to_datetime(adjusted.index)
        volume = pd.Series(raw["vol"].to_numpy(), index=adjusted.index)
    else:
        adjusted = None
        if not code.startswith(("4", "8", "92")):
            try:
                quotes = tencent_daily(code, adjusted=True, cutoff=day, with_volume=True, count=540).set_index("日期")
                volume = quotes.pop("成交量")
                quotes.columns = PRICES
                quotes = quotes.loc[str(start):str(day)]
                if not quotes.empty and quotes.index[-1].date() == day and (quotes > 0).all().all():
                    adjusted = quotes
            except (requests.RequestException, ValueError, KeyError):
                pass
        if adjusted is None:
            try:
                source = "新浪财经"
                _, adjusted, volume = sina_daily(code, day, start)
            except (requests.RequestException, ValueError, KeyError, TypeError, IndexError):
                source = "牛牛股"
                _, adjusted, volume = niuniugu_daily(code, day, start)
    bars = adjusted.loc[str(start):str(day)].dropna()
    if bars.empty or (bars <= 0).any().any():
        raise ValueError("Missing prices")
    records = [[idx.date().isoformat(), *values] for idx, *values in bars.itertuples(name=None)]
    return dict(
        adjusted=records,
        volume=positive_daily_values(volume.reindex(bars.index)),
        source=source,
        start=str(start),
    )


def _sxdata_valid(day):
    if not sxfeed.available():
        return False
    try:
        cal = sxfeed.api("trade_cal", exchange="SSE",
                         start_date=(day - pd.DateOffset(days=10)).strftime("%Y%m%d"),
                         end_date=day.strftime("%Y%m%d"))
        return not cal.empty
    except Exception:
        return False


def _finalize_candidates(candidates, bars_by_code, day, total, scanned, relay,
                         preloaded_meta=None, existing_pool=None, watch_candidates=None,
                         previous_rows=None):
    """Apply cap, chip and turnover filters and merge watch stocks before risk review."""
    day_str = str(day)
    preloaded_meta = preloaded_meta or {}
    existing_pool = existing_pool or {}
    watch_candidates = watch_candidates or []
    previous_rows = previous_rows or {}
    all_to_check = [*candidates, *watch_candidates]
    if not all_to_check and not existing_pool:
        return [], 0

    # 0. Load hot sectors context + chip distribution (cyq_perf) for hot_sector relaxation & chip_clear
    hot_ctx = {}
    profiles_cache = load_profiles()
    try:
        import sector_screen
        hot_ctx = sector_screen.load_hot_sector_context(day_str)
    except Exception:
        hot_ctx = {}
    cyq_map, cyq_day = {}, ""
    try:
        cyq_map, cyq_day = ts_funds.fetch_cyq_perf(day_str)
    except Exception:
        pass
    if not cyq_map:
        cyq_map, cyq_day = ts_funds.load_cached_cyq_perf()

    # 1. The total cap floor applies even when hot-sector float limits are relaxed.
    _set_progress(f"正在核查 {len(all_to_check)} 只候选股的市值与筹码条件…", total, total, len(candidates))
    missing_caps = [r["code"] for r in all_to_check if r["code"] not in preloaded_meta]
    caps = market_caps(day_str, dict.fromkeys(missing_caps)) if missing_caps else {}
    turnovers = fetch_turnovers([r["code"] for r in all_to_check])
    cap_kept = []
    watch_kept = []
    cap_excluded = 0
    for row in candidates:
        code = row["code"]
        if code in preloaded_meta:
            row["cap"] = preloaded_meta[code].get("cap")
            row["float_cap"] = preloaded_meta[code].get("float_cap")
            row["industry"] = preloaded_meta[code].get("industry", "")
            row["market"] = preloaded_meta[code].get("market", "HK" if _is_hk(code) else "A")
        else:
            info = caps.get(code, {})
            row["cap"] = info.get("cap")
            row["float_cap"] = info.get("float_cap")
            row["market"] = "HK" if _is_hk(code) else "A"
        if code in turnovers:
            row["turnover"] = turnovers[code]
        if hot_ctx and not _is_hk(code):
            sector_screen.tag_hot_sector(row, hot_ctx, profiles_cache)
        if not _is_hk(code):
            ts_funds.apply_chip_metrics(row, cyq_map.get(code), cyq_day)
        if not has_multiple_patterns(row.get("patterns")):
            continue
        apply_selection(row, row.get("date") or day_str)
        if row["pick"] and meets_market_cap(row):
            cap_kept.append(row)
        else:
            cap_excluded += 1
    fresh_codes = {r["code"] for r in cap_kept}
    for row in watch_candidates:
        code = row["code"]
        if code in fresh_codes or code not in existing_pool:
            continue
        if code in preloaded_meta:
            row["cap"] = preloaded_meta[code].get("cap")
            row["float_cap"] = preloaded_meta[code].get("float_cap")
            row["industry"] = preloaded_meta[code].get("industry", "")
            row["market"] = preloaded_meta[code].get("market", "HK" if _is_hk(code) else "A")
        else:
            info = caps.get(code, {})
            row["cap"] = info.get("cap")
            row["float_cap"] = info.get("float_cap")
            row["market"] = "HK" if _is_hk(code) else "A"
        if hot_ctx and not _is_hk(code):
            sector_screen.tag_hot_sector(row, hot_ctx, profiles_cache)
        if not _is_hk(code):
            ts_funds.apply_chip_metrics(row, cyq_map.get(code), cyq_day)
        watch_kept.append(row)

    # 2. Turnover spike exclusion (A-shares only, for candidates with prior_week >= 10%)
    need_turnover = [r for r in cap_kept if not _is_hk(r["code"]) and r.get("prior_week", 0) >= 10 - 1e-10]
    if need_turnover:
        _set_progress(f"正在核查 {len(need_turnover)} 只活跃股换手率…", total, total, len(cap_kept))
        def _run_turnover(row):
            b = bars_by_code.get(row["code"])
            if b:
                check_turnover(row, b, row["code"])
            apply_selection(row, row.get("date") or day_str)
        with ThreadPoolExecutor(6) as pool:
            list(pool.map(_run_turnover, need_turnover))
    turnover_kept = [r for r in cap_kept if r["pick"]]

    # Review the merged pool after outflow screening, including carried rows.
    selected = []
    for row in turnover_kept:
        row["risks"] = []
        apply_selection(row, day_str)
        if row["pick"]:
            code = row["code"]
            if code in existing_pool:
                info = existing_pool[code]
                if pool_broken(info, bars_by_code.get(code, []), row.get("price")):
                    continue
                row["entry_day"] = info.get("entry_day") or day_str
                row["entry_price"] = info.get("entry_price") or row.get("price")
                row["entry_patterns"] = list(dict.fromkeys([*(info.get("entry_patterns") or []), *(row.get("patterns") or [])]))
                _, w_days, w_lim, w_gain = should_retain_watch(row, info, bars_by_code.get(code))
                row["watch_days"] = w_days
                row["watch_limit"] = w_lim
                row["watch_gain"] = w_gain
            else:
                row["entry_day"] = day_str
                row["entry_price"] = row.get("price")
                row["entry_patterns"] = list(row.get("patterns") or [])
                row["watch_days"] = 0
                row["watch_limit"] = watch_pool_limit(row.get("patterns"))
                row["watch_gain"] = 0.0
            row["retained"] = False
            row["watch_only"] = False
            selected.append(row)

    # Retain eligible watch-pool stocks that did not re-trigger today (same exit rules as stock_screen)
    selected_codes = {r["code"] for r in selected}
    reviewed_codes = {r["code"] for r in all_to_check}
    for row in watch_kept:
        code = row["code"]
        if code in selected_codes:
            continue
        info = existing_pool[code]
        if not has_multiple_patterns(row.get("patterns") or info.get("entry_patterns")):
            continue
        row["risks"] = []
        probe = dict(row, patterns=list(info.get("entry_patterns") or ["留池观察"]))
        apply_selection(probe, day_str)
        row["excluded"] = probe.get("excluded", False)
        row["risk_excluded"] = probe.get("risk_excluded", False)
        row["chip_excluded"] = probe.get("chip_excluded", False)
        keep, w_days, w_lim, w_gain = should_retain_watch(row, info, bars_by_code.get(code))
        if not keep or row["excluded"] or pool_broken(info, bars_by_code.get(code, []), row.get("price")):
            continue
        row.update(
            retained=True,
            watch_only=True,
            entry_day=info.get("entry_day") or day_str,
            entry_price=info.get("entry_price") or row.get("price"),
            entry_patterns=list(info.get("entry_patterns") or []),
            watch_days=w_days,
            watch_limit=w_lim,
            watch_gain=w_gain,
        )
        selected.append(row)
        selected_codes.add(code)

    # Suspensions or missing bars are not technical exits: keep previous row marked stale.
    for code in sorted(existing_pool):
        if (code not in reviewed_codes and code not in selected_codes and code in previous_rows
                and eligible_patterns(previous_rows[code])):
            selected.append(dict(previous_rows[code], stale=True, retained=True, watch_only=True))

    # 4. Enrich industry for surviving selected A-share stocks
    need_ind = [r["code"] for r in selected if not r.get("industry") and not _is_hk(r["code"])]
    if need_ind:
        _set_progress(f"正在补齐 {len(selected)} 只入选标的行业分类…", total, total, len(selected))
        industries = public_industries(need_ind)
        for row in selected:
            if not row.get("industry"):
                ind = industries.get(row["code"])
                if not ind or ind == "-":
                    ind = company_industry(row["code"]) or ""
                row["industry"] = ind

    selected.sort(key=lambda r: (
        bool(r.get("watch_only")),
        VOL_PRICE_HEALTHY not in (r.get("patterns") or []),
        not bool(r.get("chip_clear")),
        -len(r.get("patterns") or []),
        r.get("percentile") if r.get("percentile") is not None else 100,
        r["code"],
    ))
    return selected, cap_excluded


def _build_sxdata(day, start):
    """Fast full-market 2-year download using the MCP-first provider grouped by trade_date."""
    _set_progress("正在获取交易日历与全 A 股列表…", 0, 1, 0)
    cal = sxfeed.api("trade_cal", exchange="SSE",
                     start_date=start.strftime("%Y%m%d"),
                     end_date=day.strftime("%Y%m%d"))
    trade_days = sorted(cal[cal["is_open"] == 1]["cal_date"].astype(str).tolist())
    if not trade_days:
        raise ValueError("Empty trade calendar")
    latest_td = trade_days[-1]
    latest_iso = f"{latest_td[:4]}-{latest_td[4:6]}-{latest_td[6:]}"

    basic = sxfeed.api("stock_basic", list_status="L")
    db = sxfeed.api("daily_basic", trade_date=latest_td)
    provider = basic.attrs.get("provider", "Tushare MCP")
    if len(basic)<4000 or len(db)<4000:
        raise ValueError("Incomplete full market data")
    mv_map = {}
    if not db.empty:
        for row in db.itertuples(index=False):
            ts = getattr(row, "ts_code", "")
            tmv = getattr(row, "total_mv", None)
            cmv = getattr(row, "circ_mv", None)
            mv_map[ts] = (
                round(float(tmv) / 1e4, 2) if tmv is not None and pd.notna(tmv) and float(tmv) > 0 else None,
                round(float(cmv) / 1e4, 2) if cmv is not None and pd.notna(cmv) and float(cmv) > 0 else None,
            )

    meta = {}
    meta_by_code = {}
    for row in basic.itertuples(index=False):
        ts = str(getattr(row, "ts_code", ""))
        code = str(getattr(row, "symbol", ts[:6]))
        name = str(getattr(row, "name", code))
        if not re.fullmatch(r"[0-9]{6}", code) or name.startswith("PT") or "退" in name or is_st(name):
            continue
        cap, fcap = mv_map.get(ts, (None, None))
        info = dict(code=code, name=name, industry=str(getattr(row, "industry", "") or ""),
                    cap=cap, float_cap=fcap)
        meta[ts] = info
        meta_by_code[code] = info

    BARS_DIR.mkdir(parents=True, exist_ok=True)
    existing_pool = load_pool()
    candidates = []
    watch_candidates = []
    bars_by_code = {}
    scanned = 0
    total_stocks = len(meta)

    # Fast path: if local BARS_DIR already holds >= 4000 stocks updated through latest_iso,
    # reuse cached 2-year bars directly instead of re-downloading ~485 trading days (avoids rate limits).
    cached_hits = 0
    sample_codes = list(meta_by_code.keys())[:25]
    for scode in sample_codes:
        cp = BARS_DIR / (scode + ".json")
        if cp.exists():
            try:
                cd = json.loads(cp.read_bytes())
                if cd.get("adjusted") and cd["adjusted"][-1][0] == latest_iso:
                    cached_hits += 1
            except (OSError, ValueError):
                pass
    use_cached_bars = len(sample_codes) >= 20 and cached_hits >= int(len(sample_codes) * 0.8)

    if use_cached_bars:
        # Overlay live intraday quotes from Tencent qt.gtimg.cn so 12:00 / 14:00 scans use latest intraday bars
        _set_progress(f"正在拉取全 A 股实时行情（{total_stocks} 只）…", 0, total_stocks, 0)
        live_quotes = fetch_tencent_quotes([_tencent_symbol(c) for c in meta_by_code])
        live_days = [q["day"] for q in live_quotes.values() if q.get("day")]
        scan_iso = max(latest_iso, max(live_days)) if live_days else latest_iso
        for code, info in meta_by_code.items():
            q = live_quotes.get(_tencent_symbol(code))
            if q and q.get("cap"):
                info["cap"] = q["cap"]
                if q.get("float_cap"):
                    info["float_cap"] = q["float_cap"]
        for idx, (ts, info) in enumerate(meta.items(), 1):
            code = info["code"]
            cp = BARS_DIR / (code + ".json")
            if not cp.exists():
                continue
            try:
                cd = json.loads(cp.read_bytes())
            except (OSError, ValueError):
                continue
            bars = cd.get("adjusted") or []
            vol_map = cd.get("volume") or {}
            if not bars:
                continue
            q = live_quotes.get(_tencent_symbol(code))
            if q:
                bars, vol_map = _overlay_live_bar(bars, vol_map, q)
            eval_day = bars[-1][0]
            if eval_day < latest_iso:
                continue
            scanned += 1
            in_pool = code in existing_pool
            hit = evaluate_bars(code, info["name"], bars, vol_map, eval_day, include_watch=in_pool)
            if hit:
                hit["source"] = "腾讯实时+" + (cd.get("source") or provider) if (q and q["day"] >= latest_iso) else (cd.get("source") or provider)
                hit["market"] = "A"
                if hit.get("pick"):
                    candidates.append(hit)
                else:
                    watch_candidates.append(hit)
                bars_by_code[code] = bars
            if idx % 200 == 0 or idx == total_stocks:
                _set_progress(f"实时扫描全 A 股形态 {idx}/{total_stocks}（初筛命中 {len(candidates)} 只）",
                              idx, total_stocks, len(candidates))
    else:
        scan_iso = latest_iso
        total_days = len(trade_days)
        per_stock = {}
        done_days = 0
        counter_lock = Lock()

        def fetch_one_day(td):
            nonlocal done_days
            iso = f"{td[:4]}-{td[4:6]}-{td[6:]}"
            daily = sxfeed.api("daily", trade_date=td)
            adj = sxfeed.api("adj_factor", trade_date=td)
            adj_map = dict(zip(adj["ts_code"], pd.to_numeric(adj["adj_factor"], errors="coerce")))
            rows_out = []
            for r in daily.itertuples(index=False):
                ts = r.ts_code
                if ts not in meta:
                    continue
                fac = adj_map.get(ts)
                if fac is None or not math.isfinite(fac) or fac <= 0:
                    continue
                rows_out.append((ts, iso, float(r.open), float(r.close), float(r.high), float(r.low), float(r.vol), float(fac)))
            with counter_lock:
                for ts, iso_d, o, c, h, l, v, fac in rows_out:
                    per_stock.setdefault(ts, []).append((iso_d, o, c, h, l, v, fac))
                done_days += 1
                _set_progress(f"下载全 A 股 2 年日线 {done_days}/{total_days} 个交易日", done_days, total_days, 0)

        with ThreadPoolExecutor(3) as pool:
            list(pool.map(fetch_one_day, trade_days))

        for idx, (ts, info) in enumerate(meta.items(), 1):
            series = per_stock.get(ts)
            if not series:
                continue
            series.sort(key=lambda x: x[0])
            if series[-1][0] != latest_iso:
                continue
            scanned += 1
            last_fac = series[-1][6]
            bars = []
            vol_map = {}
            for iso_d, o, c, h, l, v, fac in series:
                ratio = fac / last_fac
                bars.append([iso_d, o * ratio, c * ratio, h * ratio, l * ratio])
                if math.isfinite(v) and v > 0:
                    vol_map[iso_d] = v
            save(BARS_DIR / (info["code"] + ".json"),
                 dict(adjusted=bars, volume=vol_map, source=provider, start=str(start)))
            in_pool = info["code"] in existing_pool
            hit = evaluate_bars(info["code"], info["name"], bars, vol_map, latest_iso, include_watch=in_pool)
            if hit:
                hit["source"] = provider
                if hit.get("pick"):
                    candidates.append(hit)
                else:
                    watch_candidates.append(hit)
                bars_by_code[info["code"]] = bars
            if idx % 200 == 0 or idx == total_stocks:
                _set_progress(f"正在匹配全形态条件 {idx}/{total_stocks}（初筛命中 {len(candidates)} 只）",
                              idx, total_stocks, len(candidates))

    # Also scan liquid Hong Kong main-board stocks with live quotes
    hk_cands, hk_watch, hk_bars, hk_meta, hk_total, hk_scanned = _scan_hk_stocks(day, start, existing_pool)
    candidates.extend(hk_cands)
    watch_candidates.extend(hk_watch)
    bars_by_code.update(hk_bars)
    meta_by_code.update(hk_meta)

    previous_rows = {}
    if REPORT.exists():
        try:
            previous_rows = {r["code"]: r for r in json.loads(REPORT.read_text(encoding="utf8")).get("rows", []) if r.get("code")}
        except (ValueError, OSError):
            previous_rows = {}
    selected, cap_ex = _finalize_candidates(
        candidates, bars_by_code, pd.Timestamp(scan_iso).date(), total_stocks + hk_total, scanned + hk_scanned, True,
        meta_by_code, existing_pool=existing_pool, watch_candidates=watch_candidates,
        previous_rows=previous_rows,
    )
    return scan_iso, total_stocks, scanned, selected, cap_ex, True, hk_total, hk_scanned


def build(overwrite=True):
    """Download/update 2-year daily bars for all A-shares and run unified pattern screening."""
    day = latest_trading_day()
    start = (pd.Timestamp(day) - pd.DateOffset(years=2)).date()

    hk_total = 0
    hk_scanned = 0
    if _sxdata_valid(day):
        day_str, total, scanned, selected, cap_ex, relay, hk_total, hk_scanned = _build_sxdata(day, start)
    else:
        relay = False
        _set_progress("正在获取全市场 A 股列表…", 0, 1, 0)
        if overwrite and UNIVERSE_CACHE.exists():
            UNIVERSE_CACHE.unlink(missing_ok=True)
        universe = fetch_all_a_shares(day)
        total = len(universe)
        BARS_DIR.mkdir(parents=True, exist_ok=True)
        existing_pool = load_pool()
        counter_lock = Lock()
        done = 0
        scanned = 0
        candidates = []
        watch_candidates = []
        bars_by_code = {}

        def process(stock):
            nonlocal done, scanned
            code, name = stock["code"], stock["name"]
            path = BARS_DIR / (code + ".json")
            data = None
            if not overwrite and path.exists():
                try:
                    cached = json.loads(path.read_text(encoding="utf8"))
                    if (cached.get("adjusted") and cached["adjusted"][-1][0] == str(day)
                            and cached.get("start") and cached["start"] <= str(start)):
                        data = cached
                except (ValueError, OSError):
                    data = None
            if data is None:
                try:
                    data = download_two_year(code, day, start, False)
                    save(path, data)
                except Exception:
                    data = None
            hit = None
            ok = False
            if data and data.get("adjusted") and data["adjusted"][-1][0] == str(day):
                ok = True
                hit = evaluate_bars(code, name, data["adjusted"], data.get("volume") or {}, str(day),
                                    include_watch=(code in existing_pool))
                if hit:
                    hit["source"] = data.get("source", "腾讯财经")
            with counter_lock:
                done += 1
                if ok:
                    scanned += 1
                if hit:
                    if hit.get("pick"):
                        candidates.append(hit)
                    else:
                        watch_candidates.append(hit)
                    bars_by_code[code] = data["adjusted"]
                if done % 25 == 0 or done == total:
                    _set_progress(
                        f"正在扫描全 A 股近 2 年日线 {done}/{total}（初筛命中 {len(candidates)} 只）",
                        done, total, len(candidates),
                    )

        with ThreadPoolExecutor(12) as pool:
            list(pool.map(process, universe))

        previous_rows = {}
        if REPORT.exists():
            try:
                previous_rows = {r["code"]: r for r in json.loads(REPORT.read_text(encoding="utf8")).get("rows", []) if r.get("code")}
            except (ValueError, OSError):
                previous_rows = {}
        selected, cap_ex = _finalize_candidates(
            candidates, bars_by_code, day, total, scanned, False,
            existing_pool=existing_pool, watch_candidates=watch_candidates,
            previous_rows=previous_rows,
        )
        day_str = str(day)

    if not total or scanned < .9 * total:
        raise ValueError("Incomplete scan, old report retained")
    selected = [row for row in selected if eligible_patterns(row)]
    cap_ex += sum(not meets_market_cap(r) for r in selected)
    selected = [r for r in selected if meets_market_cap(r)]
    report = dict(
        day=day_str,
        universe=total,
        scanned=scanned,
        hk_universe=hk_total,
        hk_scanned=hk_scanned,
        rows=selected,
        retained_count=sum(1 for r in selected if r.get("retained")),
        cap_excluded_count=cap_ex,
        relay=relay,
        provider=selected[0].get("source") if relay else None,
        updated=datetime.now(CHINA_TIME).strftime("%Y-%m-%d %H:%M"),
    )
    _set_progress("正在排除五日资金持续流出的股票…", total, total, len(selected))
    duckhead_metrics.screen_outflows(report, fetch=True)
    _set_progress("正在重新核查候选及留池股的减持、解禁、重大诉讼仲裁及经营情况…", total, total, len(report["rows"]))
    risk_day = max(day, datetime.now(CHINA_TIME).date())
    report["rows"], excluded = tushare_factor_screen.review_candidates(report["rows"], risk_day)
    report.update(risk_excluded=excluded, risk_excluded_count=len(excluded),
                  retained_count=sum(bool(r.get("retained")) for r in report["rows"]))
    save_pool(report["rows"], day_str)
    save(REPORT, report)
    _set_progress("正在补充 A 股估值分位…", total, total, len(report["rows"]))
    try:
        duckhead_metrics.populate(report)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        # Supplementary columns must never invalidate the completed scan.
        pass
    try:
        import selection_backtest
        selection_backtest.archive_selection("duckhead", report)
    except Exception:
        pass
    return report


def refresh():
    global last_attempt, error
    try:
        build(overwrite=True)
        error = ""
    except Exception as exc:
        error = f"扫描未完成：{exc}"
    finally:
        _set_progress("", 0, 0, 0)
        last_attempt = time.time()
        lock.release()


def snapshot(force=False):
    global profile_attempt
    report = json.loads(REPORT.read_text(encoding="utf8")) if REPORT.exists() else {}
    if report.get("rows"):
        report["rows"] = [
            r for r in report["rows"]
            if not is_st(r.get("name"))
            and meets_market_cap(r) and eligible_patterns(r)
        ]
        report["retained_count"] = sum(bool(r.get("retained")) for r in report["rows"])
        for r in report["rows"]:
            if not r.get("kline60") or len(r["kline60"]) < 180:
                fname = ("hk_" + r["code"][:-3] + ".json") if _is_hk(r["code"]) else (r["code"] + ".json")
                p = BARS_DIR / fname
                if p.exists():
                    try:
                        d = json.loads(p.read_bytes())
                        if d.get("adjusted"):
                            r["kline60"] = make_kline(d["adjusted"], d.get("volume") or {}, 180)
                    except (OSError, ValueError):
                        pass
        patch_live_kline60(report["rows"])
        report["rows"] = [r for r in report["rows"] if has_two_week_mid_yang(r)]
        report["retained_count"] = sum(bool(r.get("retained")) for r in report["rows"])
        duckhead_metrics.attach(report)
    codes = dict.fromkeys(r["code"] for r in report.get("rows", []) if not _is_hk(r["code"]))
    profiles = load_profiles()
    if report.get("rows"):
        try:
            import sector_screen
            hot_ctx = sector_screen.load_hot_sector_context(report.get("day", ""))
            for r in report["rows"]:
                if r.get("hot_sector") is None and not _is_hk(r.get("code")):
                    sector_screen.tag_hot_sector(r, hot_ctx, profiles)
        except Exception:
            pass
        for r in report["rows"]:
            _attach_recent_yang(r)
            sc, sd = compute_my_score(r)
            r["score"] = sc
            r["score_detail"] = sd
    report["profiles"] = {c: profiles[c] for c in codes if c in profiles}
    if not profile_lock.locked() and time.time() - profile_attempt > 60:
        pending = [c for c in codes if time.time() - profiles.get(c, {}).get("fetched", 0) > 7 * 86400]
        if pending:
            profile_attempt = time.time()
            Thread(target=update_profiles, args=(pending,), daemon=True).start()
    report["profiling"] = profile_lock.locked()
    if force and lock.acquire(False):
        Thread(target=refresh, daemon=True).start()
    pct = round(100.0 * progress_done / progress_total, 1) if progress_total > 0 else 0.0
    return dict(
        report,
        busy=lock.locked(),
        error=error,
        progress=progress,
        progress_done=progress_done,
        progress_total=progress_total,
        progress_pct=pct,
        progress_hits=progress_hits,
    )


if __name__ == "__main__":
    result = build(overwrite=False)
    print(result["day"], result["scanned"], "/", result["universe"], "selected:", len(result["rows"]),
          "cap_ex:", result["cap_excluded_count"], "risk_ex:", result["risk_excluded_count"])
