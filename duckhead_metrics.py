"""Five-day outflow screening and display metrics for the pattern screener."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from functools import lru_cache
import time

import tushare_factor_screen as factors

CACHE = factors.CACHE.parent / "duckhead" / "display"


@lru_cache(maxsize=1500)
def price_changes(code, trade_day):
    filename = "hk_" + code[:-3] if code.endswith(".HK") else code
    history = factors._load(CACHE.parent / "bars" / (filename + ".json"), {})
    day = date.fromisoformat(trade_day)
    start = str(day - timedelta(days=730))
    bars = [bar for bar in history.get("adjusted", []) if start <= bar[0] <= trade_day and bar[2]]
    if len(bars) < 2 or bars[-1][0] != trade_day:
        return {}
    prev = day.replace(day=1) - timedelta(days=1)
    cutoff = str(prev.replace(day=min(day.day, prev.day)))
    base = next((b[2] for b in reversed(bars) if b[0] <= cutoff), None)
    close = bars[-1][2]
    return dict(price_pct=round(100 * sum(b[2] <= close for b in bars) / len(bars), 1),
                ret1=round(100 * (close / bars[-2][2] - 1), 2),
                ret1m=round(100 * (close / base - 1), 2) if base else None)


def valuation(ts_code, td):
    end = date.fromisoformat(td[:4] + "-" + td[4:6] + "-" + td[6:])
    start = (end - timedelta(days=730)).strftime("%Y%m%d")
    rows = factors._ts_records("daily_basic", dict(ts_code=ts_code, start_date=start, end_date=td, limit=600),
                               fields="trade_date,pe_ttm,ps_ttm,pb")
    latest = next((r for r in rows if r["trade_date"] == td), None)
    if not latest:
        return {}
    result = {}
    for key, field in (("pe", "pe_ttm"), ("ps", "ps_ttm"), ("pb", "pb")):
        current = factors._f(latest.get(field))
        vals = [v for r in rows if (v := factors._f(r.get(field))) is not None and v > 0]
        result[key] = current
        result[key + "_pct"] = (round(100 * sum(v <= current for v in vals) / len(vals), 1)
                                if vals and current is not None and current > 0 else None)
    return result


def persistent_outflow(days, td):
    """Evaluate complete observations ending on the report date."""
    if not days or len(days) != 5 or days[-1][0] != td:
        return False
    if len({day[0] for day in days}) != 5 or any(day[1] is None for day in days):
        return False
    # Match the chart's 100-yuan precision, including exact cancellation.
    values = [round(day[1] * 1_000_000) for day in days]
    return sum(values) < 0 and (sum(v < 0 for v in values) >= 4 or all(v < 0 for v in values[-3:]))


def screen_outflows(report, *, fetch=False):
    td = report["day"].replace("-", "")
    path = CACHE / (td + ".json")
    cache = factors._load(path, {})
    codes = {r["code"] for r in report["rows"] if r["code"].isdigit() and r["date"] == report["day"]}
    if fetch and any(len(cache.get(c, {}).get("flow_days", [])) != 5 for c in codes):
        flows = factors._fetch_moneyflow_5d(td)[2]
        for code in codes:
            days = flows.get(code, {}).get("flow_days", [])
            if days and days[-1][0] == td:
                cache.setdefault(code, {})["flow_days"] = days
        factors._save(path, cache)
    excluded = {code for code in codes if persistent_outflow(cache.get(code, {}).get("flow_days"), td)}
    report["rows"] = [r for r in report["rows"] if r["code"] not in excluded]
    report["outflow_excluded_count"] = report.get("outflow_excluded_count", 0) + len(excluded)
    report["retained_count"] = sum(bool(r.get("retained")) for r in report["rows"])
    return cache


def populate(report):
    td = report["day"].replace("-", "")
    path = CACHE / (td + ".json")
    cache = factors._load(path, {})
    codes = {r["code"] for r in report["rows"] if r["code"].isdigit() and r["date"] == report["day"]}
    missing = sorted(c for c in codes if "pe_pct" not in cache.get(c, {}))

    def fetch(code):
        suffix = ".SH" if code.startswith("6") else ".SZ" if code.startswith(("0", "3")) else ".BJ"
        return code, valuation(code + suffix, td)

    with ThreadPoolExecutor(4) as pool:
        for i in range(0, len(missing), 40):
            started = time.monotonic()
            results = list(pool.map(fetch, missing[i:i+40]))
            for code, values in results:
                cache.setdefault(code, {}).update(values)
            factors._save(path, cache)
            if not any(v for _, v in results):
                break
            if i + 40 < len(missing):
                time.sleep(max(0, 5.2 - (time.monotonic() - started)))
    factors._save(path, cache)


def attach(report):
    cached = screen_outflows(report)
    for row in report["rows"]:
        row.update(price_changes(row["code"], row["date"]))
        if row["date"] == report["day"]:
            row.update(cached.get(row["code"], {}))
