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

import stock_risks
import sxfeed
import ts_funds
from etf_analysis import CHINA_TIME, tencent_daily
from stock_patterns import VOL_PRICE_HEALTHY, should_retain_watch, watch_pool_limit
from stock_screen import (
    apply_selection,
    check_turnover,
    company_industry,
    load_profiles,
    market_caps,
    niuniugu_daily,
    pool_broken,
    positive_daily_values,
    profile_lock,
    public_industries,
    signals,
    sina_daily,
    update_profiles,
)

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / ".sx-cache" / "duckhead"
BARS_DIR = CACHE / "bars"
UNIVERSE_CACHE = CACHE / "universe.json"
REPORT = CACHE / "report.json"
POOL = CACHE / "pool.json"

PRICES = ["open", "close", "high", "low"]
CNINFO_STOCKS = "https://www.cninfo.com.cn/new/data/szse_stock.json"
A_SHARE_PREFIX = ("60", "68", "00", "30", "43", "83", "87", "92")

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
                return data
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
                if r.get("code")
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


def evaluate_bars(code, name, bars, volume, day_str, *, include_watch=False):
    """Run unified pattern matching & technical exclusion rules on one stock's daily bars."""
    if is_st(name) or not bars or bars[-1][0] != day_str:
        return None
    row = dict(code=code, name=name)
    row.update(signals(bars, volume, code))
    apply_selection(row, day_str)
    if not row["pick"] and not include_watch:
        return None
    row["kline60"] = make_kline(bars, volume, 60)
    row["kline15"] = row["kline60"][-15:]
    return row


def detect_duckhead(bars, volume):
    """Check if bars match the unified 老鸭头 pattern and return summary + kline60/kline15."""
    if not bars or len(bars) < 60:
        return None
    row = signals(bars, volume, "000001")
    if "老鸭头" not in row["patterns"]:
        return None
    row["kline60"] = make_kline(bars, volume, 60)
    row["kline15"] = row["kline60"][-15:]
    return row


def fetch_all_a_shares(day):
    """Fetch all non-ST A-share stocks (code, name) in a single request from CNINFO."""
    if UNIVERSE_CACHE.exists():
        try:
            cached = json.loads(UNIVERSE_CACHE.read_text(encoding="utf8"))
            if cached.get("day") == str(day) and len(cached.get("stocks", [])) >= 4000:
                return [s for s in cached["stocks"] if not is_st(s.get("name"))]
        except (ValueError, OSError):
            pass

    _set_progress("正在获取全市场 A 股列表…", 0, 1, 0)
    for attempt in range(3):
        try:
            r = requests.get(CNINFO_STOCKS, timeout=15)
            r.raise_for_status()
            rows = r.json().get("stockList") or []
            break
        except (requests.RequestException, ValueError, KeyError):
            if attempt == 2:
                raise
            time.sleep(1 + attempt)

    stocks = {}
    for item in rows:
        code = str(item.get("code", ""))
        name = str(item.get("zwjc") or code)
        if (not re.fullmatch(r"[0-9]{6}", code) or not code.startswith(A_SHARE_PREFIX)
                or name.startswith("PT") or "退" in name or is_st(name)):
            continue
        stocks[code] = dict(code=code, name=name)
    result = sorted(stocks.values(), key=lambda x: x["code"])
    if len(result) < 4000:
        raise ValueError(f"Incomplete A-share universe: {len(result)}")
    save(UNIVERSE_CACHE, dict(day=str(day), stocks=result))
    return result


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
    """Apply unified cap, chip, turnover, major-risk filters and merge retained watch-pool stocks."""
    day_str = str(day)
    preloaded_meta = preloaded_meta or {}
    existing_pool = existing_pool or {}
    watch_candidates = watch_candidates or []
    previous_rows = previous_rows or {}
    all_to_check = [*candidates, *watch_candidates]
    if not all_to_check and not existing_pool:
        return [], 0, 0

    # 0. Load chip distribution (cyq_perf) for chip_clear & chip_excluded
    cyq_map, cyq_day = {}, ""
    try:
        cyq_map, cyq_day = ts_funds.fetch_cyq_perf(day_str)
    except Exception:
        pass
    if not cyq_map:
        cyq_map, cyq_day = ts_funds.load_cached_cyq_perf()

    # 1. Market cap, float cap, and chip filter (50B <= float_cap, 50B <= cap < 3000B, no heavy trapped chips)
    _set_progress(f"正在核查 {len(all_to_check)} 只候选股的市值与筹码条件…", total, total, len(candidates))
    missing_caps = [r["code"] for r in all_to_check if r["code"] not in preloaded_meta]
    caps = market_caps(day_str, dict.fromkeys(missing_caps)) if missing_caps else {}
    cap_kept = []
    watch_kept = []
    cap_excluded = 0
    for row in candidates:
        code = row["code"]
        if code in preloaded_meta:
            row["cap"] = preloaded_meta[code].get("cap")
            row["float_cap"] = preloaded_meta[code].get("float_cap")
            row["industry"] = preloaded_meta[code].get("industry", "")
        else:
            info = caps.get(code, {})
            row["cap"] = info.get("cap")
            row["float_cap"] = info.get("float_cap")
        ts_funds.apply_chip_metrics(row, cyq_map.get(code), cyq_day)
        apply_selection(row, day_str)
        if row["pick"]:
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
        else:
            info = caps.get(code, {})
            row["cap"] = info.get("cap")
            row["float_cap"] = info.get("float_cap")
        ts_funds.apply_chip_metrics(row, cyq_map.get(code), cyq_day)
        watch_kept.append(row)

    # 2. Turnover spike exclusion (only for candidates with prior_week >= 10%)
    need_turnover = [r for r in cap_kept if r.get("prior_week", 0) >= 10 - 1e-10]
    if need_turnover:
        _set_progress(f"正在核查 {len(need_turnover)} 只活跃股换手率…", total, total, len(cap_kept))
        def _run_turnover(row):
            b = bars_by_code.get(row["code"])
            if b:
                check_turnover(row, b, row["code"])
            apply_selection(row, day_str)
        with ThreadPoolExecutor(6) as pool:
            list(pool.map(_run_turnover, need_turnover))
    turnover_kept = [r for r in cap_kept if r["pick"]]

    # 3. Major negative risks exclusion (reductions, unlocks, CSRC investigations, penalties, ST)
    risk_excluded = 0
    risk_targets = {r["code"]: r["name"] for r in [*turnover_kept, *watch_kept]}
    if risk_targets:
        _set_progress(f"正在核查 {len(risk_targets)} 只候选及留池股重大利空公告…", total, total, len(turnover_kept))
        risk_day = max(day, datetime.now(CHINA_TIME).date())
        risk_map = stock_risks.screen_risks(risk_targets, risk_day)
    else:
        risk_map = {}

    selected = []
    for row in turnover_kept:
        row["risks"] = risk_map.get(row["code"], [])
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
        else:
            risk_excluded += 1

    # Retain eligible watch-pool stocks that did not re-trigger today (same exit rules as stock_screen)
    selected_codes = {r["code"] for r in selected}
    reviewed_codes = {r["code"] for r in all_to_check}
    for row in watch_kept:
        code = row["code"]
        if code in selected_codes:
            continue
        info = existing_pool[code]
        row["risks"] = risk_map.get(code, [])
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
        if code not in reviewed_codes and code not in selected_codes and code in previous_rows:
            selected.append(dict(previous_rows[code], stale=True, retained=True, watch_only=True))

    # 4. Enrich industry for surviving selected stocks
    need_ind = [r["code"] for r in selected if not r.get("industry")]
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
    return selected, cap_excluded, risk_excluded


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

    with ThreadPoolExecutor(6) as pool:
        list(pool.map(fetch_one_day, trade_days))

    BARS_DIR.mkdir(parents=True, exist_ok=True)
    existing_pool = load_pool()
    candidates = []
    watch_candidates = []
    bars_by_code = {}
    scanned = 0
    total_stocks = len(meta)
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

    previous_rows = {}
    if REPORT.exists():
        try:
            previous_rows = {r["code"]: r for r in json.loads(REPORT.read_text(encoding="utf8")).get("rows", []) if r.get("code")}
        except (ValueError, OSError):
            previous_rows = {}
    selected, cap_ex, risk_ex = _finalize_candidates(
        candidates, bars_by_code, pd.Timestamp(latest_iso).date(), total_stocks, scanned, True,
        meta_by_code, existing_pool=existing_pool, watch_candidates=watch_candidates,
        previous_rows=previous_rows,
    )
    return latest_iso, total_stocks, scanned, selected, cap_ex, risk_ex, True


def build(overwrite=True):
    """Download/update 2-year daily bars for all A-shares and run unified pattern screening."""
    day = latest_trading_day()
    start = (pd.Timestamp(day) - pd.DateOffset(years=2)).date()

    if _sxdata_valid(day):
        day_str, total, scanned, selected, cap_ex, risk_ex, relay = _build_sxdata(day, start)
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
        selected, cap_ex, risk_ex = _finalize_candidates(
            candidates, bars_by_code, day, total, scanned, False,
            existing_pool=existing_pool, watch_candidates=watch_candidates,
            previous_rows=previous_rows,
        )
        day_str = str(day)

    if not total or scanned<.9*total or not selected:
        raise ValueError("Incomplete scan, old report retained")
    save_pool(selected, day_str)
    report = dict(
        day=day_str,
        universe=total,
        scanned=scanned,
        rows=selected,
        retained_count=sum(1 for r in selected if r.get("retained")),
        cap_excluded_count=cap_ex,
        risk_excluded_count=risk_ex,
        relay=relay,
        provider=selected[0].get("source") if relay else None,
        updated=datetime.now(CHINA_TIME).strftime("%Y-%m-%d %H:%M"),
    )
    save(REPORT, report)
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
        report["rows"] = [r for r in report["rows"] if not is_st(r.get("name"))]
        for r in report["rows"]:
            if not r.get("kline60"):
                p = BARS_DIR / (r["code"] + ".json")
                if p.exists():
                    try:
                        d = json.loads(p.read_bytes())
                        if d.get("adjusted"):
                            r["kline60"] = make_kline(d["adjusted"], d.get("volume") or {}, 60)
                    except (OSError, ValueError):
                        pass
    codes = dict.fromkeys(r["code"] for r in report.get("rows", []))
    profiles = load_profiles()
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
