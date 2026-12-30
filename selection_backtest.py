"""5-day forward performance tracker for Tushare因子 (stocks) and 我的因子 (duckhead)."""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import mean, median
from threading import Lock, Thread

import pandas as pd

import sxfeed
from etf_analysis import CHINA_TIME, tencent_daily

ROOT = Path(__file__).resolve().parent
CACHE_ROOT = ROOT / ".tushare-cache"
ARCHIVE_ROOT = CACHE_ROOT / "backtest"
STOCKS_REPORT = CACHE_ROOT / "tushare_factors" / "report.json"
LEGACY_STOCKS_REPORT = CACHE_ROOT / "stocks" / "screen.json"
DUCKHEAD_REPORT = CACHE_ROOT / "duckhead" / "report.json"
PRICE_CACHE = ARCHIVE_ROOT / "prices.json"

SOURCES = (
    ("duckhead", "我的因子（≥70分）"),
)
MIN_BACKTEST_SCORE = 70.0
TRACK_DAYS = 5
COMPARE_HISTORY_DAYS = 15

lock = Lock()
error = ""
progress = ""
last_attempt = 0.0


def _save_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False), encoding="utf8")
    tmp.replace(path)


def _load_json(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return default


def _clean_float(value, digits=2):
    if value is None:
        return None
    try:
        num = float(value)
        if pd.isna(num) or num != num or num in (float("inf"), float("-inf")):
            return None
        return round(num, digits)
    except (TypeError, ValueError):
        return None


def _score_of(row: dict):
    sc = _clean_float(row.get("score"), 1)
    if sc is not None:
        return sc
    try:
        import duckhead_screen
        sc, _ = duckhead_screen.compute_my_score(row)
        return sc
    except Exception:
        return None


def _normalize_row(row: dict) -> dict:
    raw_code = str(row.get("code") or "").strip()
    code = raw_code.zfill(6) if raw_code.isdigit() else raw_code.upper()
    flow = row.get("flow1") if row.get("flow1") is not None else row.get("flow")
    return {
        "code": code,
        "name": str(row.get("name") or code),
        "industry": str(row.get("industry") or ""),
        "entry_price": _clean_float(row.get("price"), 4),
        "cap": _clean_float(row.get("cap"), 2),
        "percentile": _clean_float(row.get("percentile"), 1),
        "patterns": list(row.get("patterns") or row.get("entry_patterns") or []),
        "retained": bool(row.get("retained", False)),
        "watch_only": bool(row.get("watch_only", False)),
        "entry_day": str(row.get("entry_day") or ""),
        "day_ret": _clean_float(row.get("ret1"), 2),
        "periods": list(row.get("periods") or []),
        "flow": _clean_float(flow, 2),
        "bottom_alert": bool(row.get("bottom_alert", False)),
        "score": _score_of(row),
    }


def archive_selection(source: str, report: dict):
    """Save a daily snapshot of selected stocks for 我的因子 (duckhead, score >= 70).

    Historical archives are strictly immutable:
    - Any past trading day's existing non-empty archive is never modified or overwritten.
    - On the same trading day, previously archived stocks are never deleted or mutated
      (append-only merge by code), so stocks eliminated later remain in historical records.
    """
    if source != "duckhead" or not isinstance(report, dict):
        return None
    day = str(report.get("day") or "").strip()
    if len(day) != 10:
        return None
    raw_rows = report.get("rows")
    if not isinstance(raw_rows, list):
        return None
    target = ARCHIVE_ROOT / source / f"{day}.json"
    existing = _load_json(target, {})
    existing_items = existing.get("items") if isinstance(existing.get("items"), list) else []
    today_iso = datetime.now(CHINA_TIME).date().isoformat()
    # Past trading day archives are frozen forever once saved.
    if existing_items and day < today_iso:
        return target

    seen = {item["code"] for item in existing_items if isinstance(item, dict) and item.get("code")}
    items = list(existing_items)
    added = 0
    for row in raw_rows:
        # Only archive 我的因子 stocks with score >= 70.
        item = _normalize_row(row)
        if not item["code"] or item["code"] in seen:
            continue
        if item.get("score") is None or item["score"] < MIN_BACKTEST_SCORE:
            continue
        seen.add(item["code"])
        items.append(item)
        added += 1

    # Do not rewrite an existing file if nothing new was added.
    if existing_items and added == 0:
        return target
    if not items and (report.get("relay") or raw_rows) and target.exists():
        return target
    payload = {
        "source": source,
        "day": day,
        "updated": str(report.get("updated") or datetime.now(CHINA_TIME).strftime("%Y-%m-%d %H:%M")),
        "count": len(items),
        "items": items,
    }
    _save_json(target, payload)
    return target


def sync_latest_reports():
    """Ensure current live report for 我的因子 (>= 70 score) is archived without mutating past history."""
    today_iso = datetime.now(CHINA_TIME).date().isoformat()
    for source, report_path in (("duckhead", DUCKHEAD_REPORT),):
        report = _load_json(report_path, {})
        day = str(report.get("day") or "").strip()
        if len(day) != 10:
            continue
        target = ARCHIVE_ROOT / source / f"{day}.json"
        existing = _load_json(target, {})
        existing_items = existing.get("items") if isinstance(existing.get("items"), list) else []
        # Never touch past trading days that already have an archive.
        if existing_items and day < today_iso:
            continue
        new_updated = str(report.get("updated") or "")
        old_updated = str(existing.get("updated") or "")
        if not existing_items or (new_updated and new_updated > old_updated):
            archive_selection(source, report)


def list_archives(source: str) -> list:
    folder = ARCHIVE_ROOT / source
    if not folder.exists():
        return []
    archives = []
    for path in sorted(folder.glob("????-??-??.json"), reverse=True):
        data = _load_json(path, {})
        if data.get("day") and isinstance(data.get("items"), list):
            archives.append(data)
    return archives


def _load_price_cache() -> dict:
    cache = _load_json(PRICE_CACHE, {})
    if not isinstance(cache, dict):
        cache = {}
    cache.setdefault("bars", {})
    cache.setdefault("updated", "")
    cache.setdefault("latest_day", "")
    return cache


def _sxdata_available() -> bool:
    return sxfeed.available()


def _fetch_prices_sxdata(codes: set, start_day: date, end_day: date, bars: dict):
    """Fetch daily OHLC + adj_factor by trade_date via Tushare MCP (fast batch for all A-shares)."""
    global progress
    cur = start_day
    weekdays = []
    while cur <= end_day:
        if cur.weekday() < 5:
            weekdays.append(cur)
        cur += timedelta(days=1)

    fetched_days = 0
    total_days = len(weekdays)
    for idx, d in enumerate(weekdays, 1):
        d_iso = d.isoformat()
        d_ymd = d.strftime("%Y%m%d")
        progress = f"正在拉取 {d_iso} 全市场行情 ({idx}/{total_days})…"
        try:
            daily_df = sxfeed.api("daily", trade_date=d_ymd)
        except Exception:
            continue
        if daily_df.empty:
            continue
        adj_map = {}
        try:
            adj_df = sxfeed.api("adj_factor", trade_date=d_ymd)
            if not adj_df.empty:
                adj_map = dict(zip(adj_df["ts_code"], pd.to_numeric(adj_df["adj_factor"], errors="coerce")))
        except Exception:
            adj_map = {}

        fetched_days += 1
        for row in daily_df.itertuples(index=False):
            ts_code = str(getattr(row, "ts_code", ""))
            code = ts_code[:6]
            if code not in codes:
                continue
            try:
                o = float(getattr(row, "open"))
                h = float(getattr(row, "high"))
                l = float(getattr(row, "low"))
                c = float(getattr(row, "close"))
            except (TypeError, ValueError):
                continue
            if c <= 0:
                continue
            factor = adj_map.get(ts_code)
            if factor is not None and not pd.isna(factor) and float(factor) > 0:
                f = float(factor)
                o, h, l, c = o * f, h * f, l * f, c * f
            bars.setdefault(code, {})[d_iso] = [round(o, 4), round(h, 4), round(l, 4), round(c, 4)]
    return fetched_days


def _fetch_prices_tencent(codes: list, start_day: date, end_day: date, bars: dict):
    """Fallback per-stock qfq daily fetch via Tencent (supports A-shares and HK stocks)."""
    global progress
    import requests
    session = requests.Session()
    session.trust_env = False
    done = 0
    total = len(codes)
    # Include a few prior days before start_day so day_ret on start_day itself can be computed
    fetch_start_str = (start_day - timedelta(days=10)).isoformat()

    def one(code):
        result = {}
        if str(code).upper().endswith(".HK"):
            sym = "hk" + str(code)[:-3]
            try:
                r = session.get(f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,,,120,qfq", timeout=10)
                r.raise_for_status()
                node = (r.json().get("data") or {}).get(sym) or {}
                for row in (node.get("qfqday") or node.get("day") or []):
                    if len(row) >= 5:
                        d_iso = str(row[0])[:10]
                        if d_iso >= fetch_start_str and d_iso <= end_day.isoformat():
                            o, c, h, l = float(row[1]), float(row[2]), float(row[3]), float(row[4])
                            if c > 0:
                                result[d_iso] = [round(o, 4), round(h, 4), round(l, 4), round(c, 4)]
            except Exception:
                return code, {}
            return code, result
        try:
            frame = tencent_daily(code, adjusted=True, cutoff=end_day)
        except Exception:
            return code, {}
        for row in frame.itertuples(index=False):
            d_iso = row.日期.strftime("%Y-%m-%d")
            if d_iso < fetch_start_str:
                continue
            result[d_iso] = [
                round(float(row.开盘), 4),
                round(float(row.最高), 4),
                round(float(row.最低), 4),
                round(float(row.收盘), 4),
            ]
        return code, result

    with ThreadPoolExecutor(8) as pool:
        for code, series in pool.map(one, codes):
            done += 1
            if done % 20 == 0 or done == total:
                progress = f"正在通过腾讯财经补拉行情 {done}/{total}…"
            if series:
                bars.setdefault(code, {}).update(series)


def refresh_preview(codes, today):
    import requests
    import market_mcp
    session = requests.Session()
    session.trust_env = False
    a_codes = {c for c in codes if len(c) == 6 and c.isdigit()}
    quotes = market_mcp.realtime(a_codes, today) if market_mcp.configured() and a_codes else {}
    remaining = sorted(set(codes) - quotes.keys())
    sym_to_code = {}
    symbols = []
    for c in remaining:
        if str(c).upper().endswith(".HK"):
            sym = "hk" + c[:-3]
        elif len(c) == 6 and c.isdigit():
            sym = ("sh" if c.startswith("6") else "sz" if c.startswith(("0", "3")) else "bj") + c
        else:
            continue
        sym_to_code[sym] = c
        symbols.append(sym)
    def batch(group):
        try:
            response = session.get("https://qt.gtimg.cn/q=" + ",".join(group), timeout=8)
            response.raise_for_status()
            return response.content.decode("gbk", "replace").split(";")
        except requests.RequestException:
            return []
    with ThreadPoolExecutor(6) as pool:
        chunks = pool.map(batch, [symbols[i:i+50] for i in range(0, len(symbols), 50)])
        lines = [line for chunk in chunks for line in chunk if "~" in line and "=" in line]
    today_ymd = today.strftime("%Y%m%d")
    today_slash = today.strftime("%Y/%m/%d")
    for line in lines:
        head, body = line.split("=", 1)
        sym = head.strip()
        if sym.startswith("v_"):
            sym = sym[2:]
        code = sym_to_code.get(sym)
        if not code:
            continue
        f = body.strip().strip('"').split("~")
        if len(f) <= 34:
            continue
        tstr = f[30]
        if not (tstr.startswith(today_ymd) or tstr.startswith(today_slash)):
            continue
        try:
            price, prev, high, low = map(float, (f[3], f[4], f[33], f[34]))
            hhmmss = tstr[11:19].replace(":", "") if "/" in tstr else tstr[8:14]
            if min(price, prev, high, low) > 0:
                quotes[code] = [price, prev, high, low, hhmmss]
        except ValueError:
            continue
    if quotes:
        _save_json(ARCHIVE_ROOT / "preview.json", dict(day=today.isoformat(), quotes=quotes))
    return len(quotes)


def refresh_prices():
    """Update local forward price cache for all archived selections."""
    global error, progress, last_attempt
    try:
        sync_latest_reports()
        all_codes = set()
        min_day = None
        for source, _ in SOURCES:
            for arch in list_archives(source):
                d = date.fromisoformat(arch["day"])
                if min_day is None or d < min_day:
                    min_day = d
                for item in arch["items"]:
                    all_codes.add(item["code"])

        cache = _load_price_cache()
        bars = cache["bars"]
        today = datetime.now(CHINA_TIME).date()
        if today.weekday() < 5 and '09:30' <= datetime.now(CHINA_TIME).strftime('%H:%M') < '15:10':
            progress = '正在拉取首日盘中报价…'
            count = refresh_preview(all_codes, today)
            error = '' if count else '盘中报价获取失败，保留上次结果'
            if count and min_day == previous_weekday(today):
                return

        if all_codes and min_day is not None:
            fetch_from = min_day - timedelta(days=7)
            used_sx = False
            if _sxdata_available():
                try:
                    fetched = _fetch_prices_sxdata(all_codes, fetch_from, today, bars)
                    used_sx = fetched > 0
                except Exception:
                    used_sx = False

            missing_codes = [c for c in sorted(all_codes) if not bars.get(c) or str(c).upper().endswith(".HK")]
            if not used_sx:
                missing_codes = sorted(all_codes)
            if missing_codes:
                _fetch_prices_tencent(missing_codes, fetch_from, today, bars)

        latest_day = ""
        for series in bars.values():
            if series:
                d_max = max(series.keys())
                if d_max > latest_day:
                    latest_day = d_max

        cache["bars"] = bars
        cache["latest_day"] = latest_day
        cache["updated"] = datetime.now(CHINA_TIME).strftime("%Y-%m-%d %H:%M")
        _save_json(PRICE_CACHE, cache)
        error = ""
    except Exception as exc:
        error = f"跟踪行情更新失败：{exc}"
    finally:
        progress = ""
        last_attempt = time.time()
        lock.release()


def _horizon_stats(values: list) -> dict:
    clean = [v for v in values if v is not None]
    if not clean:
        return {"count": 0, "win_rate": None, "avg": None, "median": None}
    wins = sum(1 for v in clean if v > 0)
    return {
        "count": len(clean),
        "win_rate": round(wins / len(clean) * 100.0, 1),
        "avg": round(mean(clean), 2),
        "median": round(median(clean), 2),
    }


def previous_weekday(day):
    day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def _evaluate_source(source: str, label: str, bars: dict, preview=None) -> dict:
    archives = list_archives(source)
    records = []
    batches = []

    # Build lookup of live 我的因子 scores so archives saved before score field existed can be scored accurately
    live_score_by_day = {}
    if source == "duckhead":
        try:
            import duckhead_screen
            rep = _load_json(DUCKHEAD_REPORT, {})
            rep_day = str(rep.get("day") or "")
            hot_ctx = {}
            profiles = duckhead_screen.load_profiles()
            try:
                import sector_screen
                hot_ctx = sector_screen.load_hot_sector_context(rep_day)
            except Exception:
                pass
            for r in rep.get("rows") or []:
                c = str(r.get("code") or "").strip()
                if not c:
                    continue
                if r.get("hot_sector") is None and not c.endswith(".HK") and hot_ctx:
                    sector_screen.tag_hot_sector(r, hot_ctx, profiles)
                sc = r.get("score")
                if sc is None:
                    sc, _ = duckhead_screen.compute_my_score(r)
                live_score_by_day[(rep_day, c)] = sc
        except Exception:
            pass

    for arch in archives:
        day = arch["day"]
        items = arch["items"]
        batch_recs = []
        for item in items:
            code = item["code"]
            if source == "duckhead":
                item_score = _clean_float(item.get("score"), 1)
                if item_score is None:
                    item_score = live_score_by_day.get((day, code))
                if item_score is None:
                    item_score = _score_of(item)
                if item_score is None or item_score < MIN_BACKTEST_SCORE:
                    continue
            else:
                item_score = _clean_float(item.get("score"), 1)
            series = bars.get(code) or {}
            # Use the same price series for T0 and T+1..T+5 so adjustment factors align.
            base_bar = series.get(day)
            base_close = base_bar[3] if base_bar and base_bar[3] > 0 else None
            if base_close is None:
                # Fallback to saved entry_price only if series values are on similar scale.
                ep = item.get("entry_price")
                if ep and ep > 0:
                    base_close = ep

            # Compute daily % change on the archive day itself (T0 day_ret)
            day_ret = item.get("day_ret")
            prior_dates = sorted(d for d in series.keys() if d < day)
            if base_bar and base_bar[3] > 0 and prior_dates:
                prev_bar = series.get(prior_dates[-1])
                if prev_bar and prev_bar[3] > 0:
                    day_ret = round((base_bar[3] / prev_bar[3] - 1.0) * 100.0, 2)
            elif day_ret is None and preview and preview.get("day") == day:
                q_today = (preview.get("quotes") or {}).get(code)
                if q_today and q_today[1] > 0:
                    day_ret = round((q_today[0] / q_today[1] - 1.0) * 100.0, 2)

            future_dates = sorted(d for d in series.keys() if d > day)[:TRACK_DAYS]
            quote_time = None
            if not future_dates and preview and day == preview['base']:
                quote = preview['quotes'].get(code)
                if quote:
                    price, base_close, high, low, quote_time = quote
                    future_dates = [preview['day']]
                    series = {preview['day']: [price, high, low, price]}
            d_rets = [None] * TRACK_DAYS
            max_gain = None
            max_dd = None
            latest_ret = None

            if base_close and base_close > 0 and future_dates:
                highs = []
                lows = []
                for idx, fd in enumerate(future_dates):
                    o, h, l, c = series[fd]
                    if c > 0:
                        ret = round((c / base_close - 1.0) * 100.0, 2)
                        d_rets[idx] = ret
                        latest_ret = ret
                    if h > 0:
                        highs.append((h / base_close - 1.0) * 100.0)
                    if l > 0:
                        lows.append((l / base_close - 1.0) * 100.0)
                if highs:
                    max_gain = round(max(highs), 2)
                if lows:
                    max_dd = round(min(lows), 2)

            rec = {
                "day": day,
                "code": code,
                "name": item["name"],
                "industry": item["industry"],
                "score": item_score,
                "cap": item["cap"],
                "percentile": item["percentile"],
                "patterns": item["patterns"],
                "entry_price": item["entry_price"],
                "entry_day": item.get("entry_day") or day,
                "retained": bool(item.get("retained") or item.get("watch_only")),
                "watch_only": bool(item.get("watch_only")),
                "day_ret": day_ret,
                "flow": item["flow"],
                "bottom_alert": item["bottom_alert"],
                "d1": d_rets[0],
                "quote_time": quote_time,
                "d2": d_rets[1],
                "d3": d_rets[2],
                "d4": d_rets[3],
                "d5": d_rets[4],
                "max_gain": max_gain,
                "max_dd": max_dd,
                "latest_ret": latest_ret,
                "days_tracked": len(future_dates),
            }
            batch_recs.append(rec)
            records.append(rec)

        if not batch_recs:
            continue
        max_tracked = max((r["days_tracked"] for r in batch_recs), default=0)
        batch_horizons = {f"d{k}": _horizon_stats([r[f"d{k}"] for r in batch_recs]) for k in range(1, TRACK_DAYS + 1)}
        day_ret_stats = _horizon_stats([r["day_ret"] for r in batch_recs])
        mg = [r["max_gain"] for r in batch_recs if r["max_gain"] is not None]
        md = [r["max_dd"] for r in batch_recs if r["max_dd"] is not None]
        retained_cnt = sum(1 for r in batch_recs if r["retained"])
        batches.append({
            "day": day,
            "updated": arch.get("updated", ""),
            "count": len(batch_recs),
            "new_count": len(batch_recs) - retained_cnt,
            "retained_count": retained_cnt,
            "tracked_days": max_tracked,
            "day_ret": day_ret_stats,
            "horizons": batch_horizons,
            "max_gain_avg": round(mean(mg), 2) if mg else None,
            "max_dd_avg": round(mean(md), 2) if md else None,
        })

    horizons = {f"d{k}": _horizon_stats([r[f"d{k}"] for r in records]) for k in range(1, TRACK_DAYS + 1)}
    all_mg = [r["max_gain"] for r in records if r["max_gain"] is not None]
    all_md = [r["max_dd"] for r in records if r["max_dd"] is not None]

    # Pattern breakdown
    by_pattern = {}
    for rec in records:
        for pat in rec["patterns"] or ["未标注形态"]:
            by_pattern.setdefault(pat, []).append(rec)
    pattern_stats = []
    for pat, group in by_pattern.items():
        s1 = _horizon_stats([r["d1"] for r in group])
        s3 = _horizon_stats([r["d3"] for r in group])
        s5 = _horizon_stats([r["d5"] for r in group])
        g_mg = [r["max_gain"] for r in group if r["max_gain"] is not None]
        g_md = [r["max_dd"] for r in group if r["max_dd"] is not None]
        pattern_stats.append({
            "pattern": pat,
            "count": len(group),
            "d1": s1,
            "d3": s3,
            "d5": s5,
            "max_gain_avg": round(mean(g_mg), 2) if g_mg else None,
            "max_dd_avg": round(mean(g_md), 2) if g_md else None,
        })
    pattern_stats.sort(key=lambda x: (-x["count"], x["pattern"]))

    return {
        "source": source,
        "label": label,
        "days": [b["day"] for b in batches],
        "batches": batches,
        "summary": {
            "total_days": len(batches),
            "total_picks": len(records),
            "unique_codes": len({r["code"] for r in records}),
            "tracked_picks": sum(1 for r in records if r["days_tracked"] > 0),
            "horizons": horizons,
            "max_gain_avg": round(mean(all_mg), 2) if all_mg else None,
            "max_dd_avg": round(mean(all_md), 2) if all_md else None,
        },
        "patterns": pattern_stats,
        "records": records,
    }


def _needs_auto_refresh(cache: dict) -> bool:
    now = datetime.now(CHINA_TIME)
    today_iso = now.date().isoformat()
    latest_day = cache.get("latest_day") or ""
    # Auto-refresh if cache is empty and we have archived days, or if a newer trading day closed.
    if not latest_day:
        return any(list_archives(src) for src, _ in SOURCES)
    if now.weekday() < 5 and now.strftime("%H:%M") >= "17:00" and latest_day < today_iso:
        return True
    return False


def snapshot(force: bool = False) -> dict:
    """Return full backtest payload for both selection screens (non-blocking)."""
    sync_latest_reports()
    cache = _load_price_cache()
    due = _needs_auto_refresh(cache)
    if (force or (due and time.time() - last_attempt > 120)) and lock.acquire(False):
        Thread(target=refresh_prices, daemon=True).start()

    bars = cache.get("bars") or {}
    preview = _load_json(ARCHIVE_ROOT / 'preview.json', {})
    if preview:
        preview['base'] = previous_weekday(date.fromisoformat(preview['day'])).isoformat()
    empty_horizons = {f"d{k}": _horizon_stats([]) for k in range(1, TRACK_DAYS + 1)}
    stocks_eval = {
        "source": "stocks",
        "label": "Tushare因子",
        "days": [],
        "batches": [],
        "summary": {
            "total_days": 0, "total_picks": 0, "unique_codes": 0, "tracked_picks": 0,
            "horizons": empty_horizons, "max_gain_avg": None, "max_dd_avg": None,
        },
        "patterns": [],
        "records": [],
    }
    duck_eval = _evaluate_source("duckhead", "我的因子（≥70分）", bars, preview)
    compare_days = sorted(set(duck_eval["days"]), reverse=True)[:COMPARE_HISTORY_DAYS]
    return {
        "preview_day": preview.get('day'),
        "compare_days": compare_days,
        "stocks": stocks_eval,
        "duckhead": duck_eval,
        "price_updated": cache.get("updated") or "",
        "latest_price_day": cache.get("latest_day") or "",
        "busy": lock.locked(),
        "error": error,
        "progress": progress,
    }


if __name__ == "__main__":
    sync_latest_reports()
    if lock.acquire(False):
        refresh_prices()
    data = snapshot(force=False)
    for key in ("stocks", "duckhead"):
        s = data[key]["summary"]
        print(key, "days:", s["total_days"], "picks:", s["total_picks"], "tracked:", s["tracked_picks"])
