"""Daily main inflow screens sharing daily stock prices."""
import json
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from itertools import groupby
from pathlib import Path
from threading import Lock, Thread

import pandas as pd
import requests

import sxfeed
import flow_history
import eastmoney_flow
import ths_flow
import stock_risks
from stock_patterns import (
    BOTTOM_START, BOTTOM_VOL_FLAT, BOTTOM_YANG_SHRINK_PULLBACK, CHIP_ACTIVATION_HILL,
    DEEP_DROP_SPACE, HALF_YEAR_WASH_LAUNCH, LOW_TEST_DIGEST, VOL_PRICE_HEALTHY,
    match_patterns, should_retain_watch, watch_pool_limit,
)
from divergence import divergence
from etf_analysis import CHINA_TIME, macd_lines, tencent_daily

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / ".tushare-cache" / "stocks"
REPORT = CACHE / "screen.json"
POOL = CACHE / "pool.json"
PROFILE_CACHE = CACHE / "profiles.json"
profile_lock = Lock()
profile_attempt = 0
RANK_LIMIT = flow_history.RANK_LIMIT
MONTH_GAIN_LIMIT = 20
THREE_DAY_GAIN_LIMIT = 20
MIN_MARKET_CAP = 30
MIN_FLOAT_CAP = 35
MAX_MARKET_CAP = 5000
HOT_THREE_DAY_GAIN_LIMIT = 25
HOT_MONTH_GAIN_LIMIT = 28
HOT_PERCENTILE_LIMIT = 88
HOT_MIN_MARKET_CAP = 20
HOT_MIN_FLOAT_CAP = 20
MIN_PRICE = 5.0
MIN_TURNOVER = 0.5
lock = Lock()
error = ""
last_attempt = 0
prices = ["open", "close", "high", "low"]


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False), encoding="utf8")
    tmp.replace(path)


def ranking(days):
    # Niuniugu caps each response at 100 even for larger pageSize requests.
    rows = []
    day = None
    for offset in range(0, RANK_LIMIT, 100):
        response = requests.post("https://niuniugu.cn/api/stock/flowRank", timeout=15,
                                 json=dict(days=days, pageNum=offset // 100 + 1, pageSize=100,
                                           orderBy="mainMoney", order="desc"))
        response.raise_for_status()
        data = response.json()["data"]
        page_day = date.fromisoformat(data["endDate"])
        if data["actualDays"] != days or (day and day != page_day) or len(data["list"]) != 100:
            raise ValueError("Inconsistent flow ranking pages")
        day = page_day
        rows.extend(data["list"][:RANK_LIMIT-offset])
    if (len({r["stockNo"] for r in rows}) != RANK_LIMIT or
            any(a["mainMoney"] < b["mainMoney"] for a,b in zip(rows, rows[1:])) or
            not all(re.fullmatch(r"[0-9]{6}", r["stockNo"]) for r in rows)):
        raise ValueError("Incomplete flow ranking")
    return day, rows


def public_industries(codes):
    result = {}
    for i in range(0, len(codes), 50):
        ids = [("1." if c.startswith("6") else "0.") + c for c in codes[i:i+50]]
        for attempt in range(3):
            try:
                r = requests.get("https://push2.eastmoney.com/api/qt/ulist.np/get", timeout=8,
                                 params=dict(secids=",".join(ids), fields="f12,f14,f100"))
                result.update({s["f12"]: s.get("f100") for s in r.json()["data"]["diff"]})
                break
            except (requests.RequestException, KeyError, TypeError, ValueError):
                time.sleep(attempt + 1)
    return result


def company_industry(code):
    symbol = ("SH" if code.startswith("6") else "SZ" if code.startswith(("0","3")) else "BJ") + code
    try:
        r = requests.get("https://emweb.securities.eastmoney.com/PC_HSF10/CompanySurvey/PageAjax",
                         params={"code": symbol}, timeout=8)
        return r.json()["jbzl"][0]["EM2016"].split("-")[-1]
    except (requests.RequestException, KeyError, TypeError, ValueError, IndexError, AttributeError):
        return None


def niuniugu_frame(code, day, start):
    response = requests.post("https://niuniugu.cn/api/stock/detail", json={"code": code}, timeout=12)
    response.raise_for_status()
    data = response.json()["data"]
    if data["basic"]["stockNo"] != code:
        raise ValueError("Wrong stock")
    frame = pd.DataFrame(data["kline"]).set_index("tradingDate").sort_index()
    frame.index = pd.to_datetime(frame.index)
    return frame.loc[str(start):str(day)]


def niuniugu_daily(code, day, start):
    frame = niuniugu_frame(code, day, start)
    raw = frame[prices].astype(float)
    # The reported change uses the ex-rights reference close. Chain those
    # reference prices backwards to express historical bars in today's units.
    reference = (raw.close - frame.rangeM.astype(float)).round(2)
    ratio = reference.shift(-1) / raw.close
    ratio.iloc[-1] = 1
    if ratio.isna().any() or (ratio <= 0).any():
        raise ValueError("Missing reference prices")
    return raw, raw.mul(ratio[::-1].cumprod()[::-1], axis=0), frame["tradingV"]


def positive_daily_values(series):
    return {dt.date().isoformat(): float(v) for dt, v in series.dropna().items() if float(v) > 0}


def sina_daily(code, day, start):
    exchange = "sh" if code.startswith("6") else "sz" if code.startswith(("0","3")) else "bj"
    symbol = exchange + code
    resp = requests.get("https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData",
                        params=dict(symbol=symbol, scale=240, ma="no", datalen=800), timeout=10)
    resp.raise_for_status()
    bars = pd.DataFrame(resp.json()).set_index("day").sort_index()
    bars.index = pd.to_datetime(bars.index)
    bars = bars.loc[str(start):str(day)]
    if bars.empty or bars.index[-1].date() != day:
        raise ValueError("Missing Sina daily prices")
    resp = requests.get(f"https://finance.sina.com.cn/realstock/company/{symbol}/qfq.js", timeout=10)
    resp.raise_for_status()
    data, _ = json.JSONDecoder().raw_decode(resp.text.partition("=")[2].lstrip())
    factors = pd.Series({pd.Timestamp(r["d"]): float(r["f"]) for r in data["data"]}).sort_index()
    factors = factors.reindex(bars.index, method="ffill")
    if factors.isna().any() or (factors <= 0).any():
        raise ValueError("Missing Sina factors")
    raw = bars[prices].astype(float)
    return raw, raw.mul(factors.iloc[-1] / factors, axis=0), bars.volume.astype(float) / 100


def download(code, day, start, relay):
    source = "Tushare MCP" if relay else "腾讯财经"
    if relay:
        exchange = "SH" if code.startswith("6") else "SZ" if code.startswith(("0","3")) else "BJ"
        params = dict(ts_code=f"{code}.{exchange}", start_date=start.strftime("%Y%m%d"),
                      end_date=day.strftime("%Y%m%d"))
        raw = sxfeed.api("daily", **params).sort_values("trade_date")
        source = raw.attrs.get("provider",source)
        factors = sxfeed.api("adj_factor", **params).set_index("trade_date").adj_factor
        frame = raw.set_index("trade_date")[prices].astype(float)
        factor = factors.reindex(frame.index).astype(float)
        if factor.isna().any() or (factor <= 0).any():
            raise ValueError("Missing adjustment factor")
        adjusted = frame.mul(factor / factor.iloc[-1], axis=0)
        frame.index = adjusted.index = pd.to_datetime(frame.index)
        volume = pd.Series(raw["vol"].to_numpy(), index=frame.index)
    else:
        adjusted = None
        if not code.startswith(("4", "8", "92")):
            try:
                quotes = tencent_daily(code, adjusted=True, cutoff=day, with_volume=True, count=800).set_index("日期")
                volume = quotes.pop("成交量")
                quotes.columns = prices
                quotes = quotes.loc[str(start):str(day)]
                if not quotes.empty and quotes.index[-1].date() == day and (quotes > 0).all().all():
                    adjusted = frame = quotes
            except (requests.RequestException, ValueError, KeyError):
                pass
        if adjusted is None:
            try:
                source = "新浪财经"
                frame, adjusted, volume = sina_daily(code, day, start)
            except (requests.RequestException, ValueError, KeyError, TypeError, IndexError):
                source = "牛牛股"
                frame, adjusted, volume = niuniugu_daily(code, day, start)
    bars = adjusted.loc[str(start):str(day)].dropna()
    if bars.empty or (bars <= 0).any().any():
        raise ValueError("Missing prices")
    def records(df):
        return [[idx.date().isoformat(), *values] for idx, *values in df.itertuples(name=None)]
    data = dict(adjusted=records(bars), source=source, volume=positive_daily_values(volume.reindex(bars.index)),
                history_start=str(start))
    if relay or source in ("牛牛股", "新浪财经"):
        data["raw"] = records(frame)
    return data


def latest_ratio(bars, series):
    """Compare the latest session to the preceding five complete sessions."""
    values = [series.get(bar[0]) for bar in bars[-6:]]
    if len(values) != 6 or any(v is None or not math.isfinite(v) or v <= 0 for v in values):
        return None
    return 5 * values[-1] / math.fsum(values[:-1])


def turnover_history(code, bars):
    day = bars[-1][0]
    path = CACHE / day / "turnover" / (code + ".json")
    try:
        if path.exists():
            return json.loads(path.read_bytes())
        frame = niuniugu_frame(code, day, bars[-6][0])
        rates = positive_daily_values(frame["turnoverRate"])
        if latest_ratio(bars, rates) is not None:
            save(path, rates)
        return rates
    except (requests.RequestException, ValueError, TypeError, KeyError, OSError):
        return {}


def macd_contraction(close):
    """Percentage contraction in the current positive daily MACD run."""
    if len(close) < 35:
        return None
    dif, dea = macd_lines(close)
    gap = (dif - dea).tail(10)
    if dea.iloc[-1] <= 0 or not gap.tail(5).gt(0).all():
        return None
    changes = gap.diff().tail(4)
    if changes.iloc[-1] >= 0 or changes.lt(0).sum() < 3:
        return None
    # A new golden cross starts a new run. Ignore peaks before it.
    peak = gap.iloc[-1]
    for value in reversed(gap.to_list()):
        if value <= 0:
            break
        peak = max(peak, value)
    return float(100 * (1 - gap.iloc[-1] / peak))


def overhead_zone(bars, volume):
    """Estimate prior congestion from daily closes, separating the subsequent dip."""
    if len(bars) < 121:
        return None
    history = bars[-121:-21]
    recent = bars[-21:-1]
    previous = recent[-1][2]
    close, high = bars[-1][2:4]
    if high <= previous:
        return None
    trough = min(bar[2] for bar in recent)
    # Assign each session's volume to its adjusted close, not to today's price.
    points = sorted((bar[2], volume.get(bar[0]) or 0) for bar in history)
    if any(not math.isfinite(v) or v <= 0 for _, v in points):
        return None
    total = math.fsum(v for _, v in points)
    best = None
    for i, (lower, _) in enumerate(points):
        if lower <= previous or trough > lower * .90 or high < lower * .97:
            continue
        if i and lower == points[i-1][0]:
            continue
        band = [(p, v) for p, v in points[i:] if p <= lower * 1.12]
        if len(band) < 20 or close > band[-1][0]:
            continue
        share = 100 * math.fsum(v for _, v in band) / total
        if share >= 30 and (best is None or share > best["share"]):
            best = dict(lower=lower, upper=band[-1][0], sessions=len(band), share=share)
    return best


def special_high_retests(bars):
    """Group consecutive visits to the top 2% of the 20-session high."""
    if len(bars) < 20:
        return None
    highs = [int((Decimal(str(bar[3])) * 100).to_integral_value(rounding=ROUND_HALF_UP))
             for bar in bars[-20:]]
    peak = max(highs)
    digits = str(peak)
    if peak % 100 == 0:
        kind = "整元价"
    elif digits[:len(digits)//2] * 2 == digits:
        kind = "重复数字"
    elif digits == digits[::-1]:
        kind = "对称数字"
    else:
        return None
    visits = [max(group) / 100 for near, group in
              groupby(highs, key=lambda high: high * 100 >= peak * 98) if near]
    if len(visits) >= 3:
        return dict(kind=kind, peak=peak / 100, highs=visits)
    return None


def recent_double_top(bars):
    """Flag a recent second peak after a pullback, before a neckline break is required."""
    # Ten leading sessions, up to 40 between peaks, and up to five for confirmation.
    window = bars[-56:]
    highs = [bar[3] for bar in window]
    end = len(window) - 1
    for age in range(1, 6):
        right = end - age
        if right < 15:  # Need ten sessions before peak one and five between peaks.
            break
        second = highs[right]
        if second < max(highs[right-2:right]) or max(highs[right+1:]) >= second:
            continue
        for distance in range(5, 41):
            left = right - distance
            if left < 10:
                break
            first = highs[left]
            lower, upper = sorted((first, second))
            if lower < .97 * upper or window[-1][2] > .98 * lower:
                continue
            if first < max(highs[left-10:left+3]) or max(highs[left+1:right]) > upper:
                continue
            # Ignore the candles immediately beside either peak when measuring the valley.
            valley = min(bar[4] for bar in window[left+2:right-1])
            if valley <= .92 * lower:
                return dict(first=first, second=second, valley=valley,
                            first_day=window[left][0], second_day=window[right][0])
    return None



def signals(bars, volume, code):
    df = pd.DataFrame(bars, columns=["day", *prices])
    close = df.close
    price = float(close.iloc[-1])
    result = dict(price=price, count=len(df), date=df.day.iloc[-1], volume_ratio=latest_ratio(bars, volume),
                  opening=df.open.iloc[-1], high=df.high.iloc[-1], low=df.low.iloc[-1])
    result["special_high"] = special_high_retests(bars)
    result["double_top"] = recent_double_top(bars)
    if (result["volume_ratio"] or 0) >= 3:
        result["overhead_zone"] = overhead_zone(bars, volume)
    if len(df) >= 4:
        result["ret3"] = 100 * (price / close.iloc[-4] - 1)
    if len(df) >= 6:
        result["week"] = 100 * (price / close.iloc[-6] - 1)
    if len(df) >= 7:
        result["prior_week"] = 100 * (close.iloc[-2] / close.iloc[-7] - 1)
    if len(df) >= 11:
        result["gain"] = 100 * (price / close.iloc[-11] - 1)
    if len(df) >= 21:
        result["gain20"] = 100 * (price / close.iloc[-21] - 1)
        ma20 = float(close.tail(20).mean())
        if ma20 > 0:
            result["bias20"] = round(100 * (price / ma20 - 1), 2)
        result["macd_contraction"] = macd_contraction(close)
    if len(df) >= 22:
        # The run-up must precede the candle, even when it closes lower.
        result["prior_gain20"] = 100 * (close.iloc[-2] / close.iloc[-22] - 1)
        result["high20"] = float(df.high.tail(20).max())
    if (close.tail(11).pct_change() > .05 + 1e-10).any():
        result["hot"] = True
    elif len(df) >= 11:
        result["hot"] = False
    if len(df) >= 2:
        sub_df = df.tail(16)
        best_yang, best_day = None, ""
        c_arr = sub_df.close.to_numpy(dtype=float)
        o_arr = sub_df.open.to_numpy(dtype=float)
        d_arr = sub_df.day.to_numpy()
        for idx in range(1, len(c_arr)):
            if c_arr[idx - 1] > 0 and c_arr[idx] >= o_arr[idx]:
                g = (c_arr[idx] / c_arr[idx - 1] - 1.0) * 100.0
                if best_yang is None or g > best_yang:
                    best_yang = g
                    best_day = str(d_arr[idx])
        result["recent_yang_pct"] = round(best_yang, 2) if best_yang is not None else 0.0
        result["recent_yang_day"] = best_day
    if len(df) >= 41:
        result["bottom"] = bool(divergence(close).iloc[-1] == 1)
    if len(df) >= 61:
        result["gain60"] = 100 * (price / close.iloc[-61] - 1)
        result["high60"] = float(df.high.tail(60).max())
        cutoff = (pd.Timestamp(result["date"]) - pd.DateOffset(years=3)).date().isoformat()
        result["percentile"] = 100 * float((close[df.day >= cutoff] <= price).mean())
    result["patterns"], result["weekly"] = match_patterns(df, volume, code)
    return result


def check_turnover(row, bars, code):
    # Only fetch turnover for candidates with a run-up before today's session.
    if row.get("patterns") and row.get("prior_week", 0) >= 10 - 1e-10:
        rates = turnover_history(code, bars)
        row["turnover"] = rates.get(row["date"])
        row["turnover_ratio"] = latest_ratio(bars, rates)


def high_upper_shadow(row):
    if row.get("prior_gain20", 0) < 30 - 1e-10:
        return False
    high, low = row["high"], row["low"]
    top = max(row["opening"], row["price"])
    body = abs(row["opening"] - row["price"])
    shadow = high - top
    # Use the full candle range as well as the body so tiny dojis don't qualify.
    return bool(high >= .97 * row["high20"] - 1e-10 and
                shadow >= max(.04 * top, 2 * body, .5 * (high - low)) - 1e-10)


def is_low_position(row):
    """True when stock is explicitly in a low historical zone without prior run-up."""
    pct = row.get("percentile")
    if pct is None or pct > 35 + 1e-10:
        return False
    g20 = row.get("gain20")
    g60 = row.get("gain60")
    return (g20 is None or g20 <= 10 + 1e-10) and (g60 is None or g60 <= 15 + 1e-10)


def heavy_vol_shadow(row):
    """Huge volume (>= 3x 5-day average) with a prominent upper shadow at mid/high positions.
    Exempts low-position stocks where heavy volume + upper shadow releases trapped-chip pressure."""
    if is_low_position(row):
        return False
    if (row.get("volume_ratio") or 0) < 3 - 1e-10:
        return False
    high, low, opening, price = row.get("high"), row.get("low"), row.get("opening"), row.get("price")
    if None in (high, low, opening, price) or high <= low:
        return False
    top = max(opening, price)
    body = abs(opening - price)
    shadow = high - top
    return bool(shadow >= max(.025 * top, body, .45 * (high - low)) - 1e-10)


def apply_selection(row, day):
    if row.get("date") != day:
        row["patterns"] = []
    # A 20% move can evaluate to 19.999999999999996 with floating-point prices.
    row["volume_excluded"] = bool(row["patterns"] and row.get("gain", 0) >= 20 - 1e-10
                                  and (row.get("volume_ratio") or 0) >= 3)
    row["turnover_excluded"] = bool(row["patterns"] and row.get("prior_week", 0) >= 10 - 1e-10
                                    and (row.get("turnover_ratio") or 0) >= 2 - 1e-10)
    row["macd_excluded"] = bool(row["patterns"] and row.get("gain20", 0) >= 30 - 1e-10
                                and (row.get("macd_contraction") or 0) >= 50 - 1e-10)
    row["shadow_excluded"] = bool(row["patterns"] and high_upper_shadow(row))
    row["vol_shadow_excluded"] = bool(row["patterns"] and heavy_vol_shadow(row))
    hot_sec = bool(row.get("hot_sector"))
    ret3_lim = HOT_THREE_DAY_GAIN_LIMIT if hot_sec else THREE_DAY_GAIN_LIMIT
    month_lim = HOT_MONTH_GAIN_LIMIT if hot_sec else MONTH_GAIN_LIMIT
    pct_lim = HOT_PERCENTILE_LIMIT if hot_sec else 80
    min_cap = HOT_MIN_MARKET_CAP if hot_sec else MIN_MARKET_CAP
    min_fcap = HOT_MIN_FLOAT_CAP if hot_sec else MIN_FLOAT_CAP
    row["surge3_excluded"] = bool(row["patterns"] and (row.get("ret3") or 0) >= ret3_lim - 1e-10)
    row["month_excluded"] = bool(row["patterns"] and row.get("gain20", 0) >= month_lim - 1e-10)
    low_digest = is_low_position(row) and (
        LOW_TEST_DIGEST in row["patterns"]
        or BOTTOM_VOL_FLAT in row["patterns"]
        or BOTTOM_YANG_SHRINK_PULLBACK in row["patterns"]
        or HALF_YEAR_WASH_LAUNCH in row["patterns"]
        or CHIP_ACTIVATION_HILL in row["patterns"]
    )
    row["overhead_excluded"] = bool(row["patterns"] and not low_digest and row.get("overhead_zone")
                                    and (row.get("volume_ratio") or 0) >= 3)
    row["special_high_excluded"] = bool(row["patterns"] and row.get("special_high"))
    row["double_top_excluded"] = bool(row["patterns"] and not low_digest and row.get("double_top"))
    row["extended_excluded"] = bool(row["patterns"] and row.get("gain60", 0) >= 50 - 1e-10
                                    and row["price"] >= .90 * row["high60"])
    row["percentile_excluded"] = bool(row["patterns"] and row.get("percentile", 0) >= pct_lim)
    row["chip_excluded"] = False
    row["float_cap_excluded"] = bool(row["patterns"] and row.get("float_cap") is not None
                                     and row["float_cap"] < min_fcap - 1e-10)
    row["cap_excluded"] = bool(row["patterns"] and row.get("cap") is not None
                               and (row["cap"] < min_cap - 1e-10
                                    or row["cap"] >= MAX_MARKET_CAP - 1e-10))
    row["price_excluded"] = bool(row["patterns"] and row.get("price") is not None
                                 and row["price"] < MIN_PRICE - 1e-10)
    row["low_turnover_excluded"] = bool(row["patterns"] and row.get("turnover") is not None
                                        and row["turnover"] < MIN_TURNOVER - 1e-10)
    row["st_excluded"] = bool(row["patterns"] and "ST" in str(row.get("name", "")).upper())
    row["risk_excluded"] = bool(row["patterns"] and (row.get("risks") or row["st_excluded"]))
    row["excluded"] = (row["volume_excluded"] or row["turnover_excluded"]
                       or row["macd_excluded"] or row["shadow_excluded"] or row["vol_shadow_excluded"]
                       or row["surge3_excluded"] or row["month_excluded"] or row["overhead_excluded"]
                       or row["special_high_excluded"] or row["double_top_excluded"]
                       or row["extended_excluded"] or row["percentile_excluded"]
                       or row["chip_excluded"] or row["float_cap_excluded"]
                       or row["cap_excluded"] or row["price_excluded"]
                       or row["low_turnover_excluded"] or row["risk_excluded"])
    row["pick"] = bool(row["patterns"]) and not row["excluded"]
    row["bottom_alert"] = row["pick"] and BOTTOM_START in row["patterns"]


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
                for r in report.get("selected", [])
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


def pool_broken(info, bars, price):
    """Use the current adjusted price scale when the entry session is available."""
    if not price:
        return False
    entry = next((float(b[2]) for b in bars if str(b[0]) == info.get("entry_day")), info.get("entry_price"))
    if entry and price <= .92 * entry:
        return True
    closes = [float(b[2]) for b in bars[-21:]]
    return (len(closes) == 21 and str(bars[-2][0]) > (info.get("entry_day") or "")
            and all(closes[i] < .97 * sum(closes[i-19:i+1])/20 for i in (19,20)))


def selected_rows(daily, two, three=(), retained=(), pool=None, day=None, bars_by_code=None):
    pool = pool or {}
    bars_by_code = bars_by_code or {}
    selected = {}
    all_by_code = {}
    for period, rows in [(1, daily), (2, two), (3, three)]:
        for row in rows:
            all_by_code.setdefault(row["code"], row)
            if not row["pick"]:
                continue
            item = selected.setdefault(row["code"], dict(row, periods=[], retained=False, watch_only=False))
            item["periods"].append(period)
            item[f"flow{period}"] = row["flow"]
            item["rank"] = min(item["rank"], row["rank"])
    for row in retained:
        all_by_code.setdefault(row["code"], row)
        if not row["pick"] or row["code"] in selected:
            continue
        selected[row["code"]] = dict(row, periods=[], retained=True, watch_only=False)

    # Enrich freshly picked rows with entry metadata
    for code, item in selected.items():
        if code in pool:
            info = pool[code]
            item["entry_day"] = info.get("entry_day") or day or item.get("date")
            item["entry_price"] = info.get("entry_price") or item.get("price")
            item["entry_patterns"] = list(dict.fromkeys([*(info.get("entry_patterns") or []), *(item.get("patterns") or [])]))
            item["watch_limit"] = max(int(info.get("watch_limit") or watch_pool_limit(item["entry_patterns"])),
                                      watch_pool_limit(item.get("patterns")))
            _, w_days, w_lim, w_gain = should_retain_watch(item, info, bars_by_code.get(code))
            item["watch_days"] = w_days
            item["watch_limit"] = w_lim
            item["watch_gain"] = w_gain
        else:
            item["entry_day"] = day or item.get("date")
            item["entry_price"] = item.get("price")
            item["entry_patterns"] = list(item.get("patterns") or [])
            item["watch_days"] = 0
            item["watch_limit"] = watch_pool_limit(item.get("patterns"))
            item["watch_gain"] = 0.0

    # Review every old holding independently of rank, even if a different pattern triggered.
    for code, info in pool.items():
        if code in selected and pool_broken(info, bars_by_code.get(code, []), selected[code].get("price")):
            del selected[code]
    for code, info in pool.items():
        if code in selected or code not in all_by_code:
            continue
        row = dict(all_by_code[code])
        probe = dict(row, patterns=list(info.get("entry_patterns") or ["留池观察"]))
        if day:
            apply_selection(probe, day)
        row["excluded"] = probe.get("excluded", False)
        row["risk_excluded"] = probe.get("risk_excluded", False)
        keep, w_days, w_lim, w_gain = should_retain_watch(row, info, bars_by_code.get(code))
        if not keep or row["excluded"] or pool_broken(info, bars_by_code.get(code, []), row.get("price")):
            continue
        row.update(
            periods=[],
            retained=True,
            watch_only=True,
            entry_day=info.get("entry_day") or day or row.get("date"),
            entry_price=info.get("entry_price") or row.get("price"),
            entry_patterns=list(info.get("entry_patterns") or []),
            watch_days=w_days,
            watch_limit=w_lim,
            watch_gain=w_gain,
        )
        selected[code] = row

    return sorted(
        selected.values(),
        key=lambda r: (
            bool(r.get("watch_only")),
            VOL_PRICE_HEALTHY not in (r.get("patterns") or []),
            not bool(r.get("chip_clear")),
            -len(r.get("patterns") or []),
            bool(r.get("retained")),
            r["rank"],
        ),
    )


def company_profile(code):
    market = "SH" if code.startswith("6") else "SZ" if code.startswith(("0", "3")) else "BJ"
    try:
        response = requests.get("https://emweb.securities.eastmoney.com/PC_HSF10/CoreConception/PageAjax",
                                params={"code": market + code}, timeout=6)
        response.raise_for_status()
        data = response.json()
        boards = [b["BOARD_NAME"] for b in data["ssbk"] if b["SECURITY_CODE"] == code and b.get("BOARD_NAME")]
        if not boards:
            return None
        business = next((p["KEYWORD"] for p in data.get("hxtc") or []
                         if p.get("MAINPOINT") == 3 and p.get("KEYWORD")), "")
        return dict(business=business, boards=boards, fetched=time.time())
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
        return None


def load_profiles():
    return json.loads(PROFILE_CACHE.read_text(encoding="utf8")) if PROFILE_CACHE.exists() else {}


def update_profiles(codes):
    with profile_lock:
        profiles = load_profiles()
        with ThreadPoolExecutor(5) as pool:
            for i, (code, profile) in enumerate(zip(codes, pool.map(company_profile, codes)), 1):
                if profile:
                    profiles[code] = profile
                if i % 40 == 0:
                    save(PROFILE_CACHE, profiles)
        save(PROFILE_CACHE, profiles)


def market_caps(day, codes):
    """Tencent quote field 44 is circulating cap, field 45 is total cap (100 million CNY)."""
    symbols = [("sh" if c.startswith("6") else "sz" if c.startswith(("0", "3")) else "bj") + c
               for c in codes if re.fullmatch(r"[0-9]{6}", c)]
    result = {}
    for i in range(0, len(symbols), 60):
        try:
            response = requests.get("https://qt.gtimg.cn/q=" + ",".join(symbols[i:i+60]), timeout=6)
            response.raise_for_status()
        except requests.RequestException:
            continue
        for line in response.content.decode("gbk", errors="replace").split(";"):
            fields = line.split("~")
            if len(fields) <= 45 or fields[30][:8] != day.replace("-", "") or fields[2] not in codes:
                continue
            item = {}
            for key, idx in (("float_cap", 44), ("cap", 45), ("turnover", 38)):
                try:
                    value = float(fields[idx])
                except ValueError:
                    continue
                if math.isfinite(value) and value > 0:
                    item[key] = value
            if item:
                result[fields[2]] = item
    return result


def fetch_turnovers(codes):
    """Batch-fetch latest daily turnover rate (%) for A-share and HK stocks via Tencent quote."""
    sym_to_code = {}
    syms = []
    for code in dict.fromkeys(c for c in codes if c):
        sym = _qt_symbol(code)
        if sym:
            sym_to_code[sym] = code
            syms.append(sym)
    if not syms:
        return {}

    def _chunk(batch):
        out = {}
        try:
            r = requests.get("https://qt.gtimg.cn/q=" + ",".join(batch), timeout=6)
            r.raise_for_status()
            for line in r.text.splitlines():
                m = re.match(r'^v_([a-z0-9]+)="(.*)";?$', line.strip())
                if not m:
                    continue
                sym, payload = m.group(1), m.group(2)
                code = sym_to_code.get(sym)
                if not code:
                    continue
                parts = payload.split("~")
                if len(parts) <= 45:
                    continue
                try:
                    t = float(parts[38]) if parts[38] else 0.0
                except ValueError:
                    t = 0.0
                if code.endswith(".HK") and t <= 0:
                    # HK Tencent quote omits field 38; compute turnover = amount / (float_cap * 1e8) * 100
                    try:
                        amt = float(parts[37] or 0)
                        fcap = float(parts[44] or 0)
                        if amt > 0 and fcap > 0:
                            t = amt / (fcap * 1e8) * 100.0
                    except ValueError:
                        t = 0.0
                if math.isfinite(t) and t >= 0:
                    out[code] = round(t, 3)
        except Exception:
            pass
        return out

    chunks = [syms[i:i + 60] for i in range(0, len(syms), 60)]
    if len(chunks) == 1:
        return _chunk(chunks[0])
    result = {}
    with ThreadPoolExecutor(min(6, len(chunks))) as pool:
        for part in pool.map(_chunk, chunks):
            result.update(part)
    return result


def add_market_caps(report):
    rows = [row for key in ("rows", "rows3", "selected") for row in report[key]]
    caps = market_caps(report["day"], dict.fromkeys(r["code"] for r in rows))
    for row in rows:
        info = caps.get(row["code"], {})
        row["cap"] = info.get("cap")
        row["float_cap"] = info.get("float_cap")


def publish_screen(report, market):
    """Publish only usable snapshots. Keep the preceding version for recovery."""
    day = report["day"]
    groups = [report[k] for k in ("rows", "rows3", "buy1", "buy3") if k in report]
    if (any(len(group) != RANK_LIMIT for group in groups)
            or not report["universe"] or report["scanned"] < .95 * report["universe"]
            or not report["selected"]):
        raise ValueError("Incomplete screen")
    previous = json.loads(REPORT.read_text(encoding="utf8")) if REPORT.exists() else {}
    if previous.get("day", "") > day:
        raise ValueError("Older market date")
    for group in [*groups, report["selected"]]:
        for row in group:
            if row.get("stale"):
                continue
            amount = market.get(row["code"], {}).get("mainMoney")
            cap = row.get("float_cap")
            row["flow3"] = amount / 1e8 if amount is not None else None
            row["flow_ratio"] = 100 * row["flow3"] / cap if amount is not None and cap and cap > 0 else None
    for row in report["selected"]:
        if row.get("stale"):
            continue
        if row.get("date") != day or any(row.get(k) is None for k in
                ("cap", "float_cap", "flow_ratio", "price", "week", "gain", "gain20", "percentile")):
            raise ValueError("Missing selected stock data")
    if previous:
        stamp = previous.get("updated", "prior").replace(":", "").replace(" ", "_")
        backup = CACHE / "history" / (stamp + ".json")
        if not backup.exists():
            save(backup, previous)
    save(REPORT, report)
    save_pool(report["selected"], day)


def flow_lists(pool):
    try:
        return (*ths_flow.rankings(pool), "同花顺")
    except (ValueError, TypeError, KeyError, IndexError, requests.RequestException):
        flow_history.progress = "同花顺双榜未通过校验，正在读取东方财富…"

    try:
        day, daily, three, market, quotes = eastmoney_flow.rankings(pool)
        if any(market.get(c, {}).get("mainMoney") is None for c in set(pool) | set(quotes)):
            raise ValueError("Missing three-day flows")
        return day, daily, three, market, quotes, "东方财富"
    except (ValueError, TypeError, KeyError, requests.RequestException):
        flow_history.progress = "东方财富数据不完整，正在读取牛牛股双榜…"
    day, daily = ranking(1)
    end, three_day = ranking(3)
    if day != end:
        raise ValueError("Ranking dates differ")
    return day, daily, three_day, flow_history.market(day, 3, three_day), {}, "牛牛股"


def build():
    import ts_funds, sys
    return ts_funds.build(sys.modules[__name__])


def build_legacy():
    existing_pool = load_pool()
    flow_history.set_progress("正在读取同花顺 1 日和 3 日榜单…", 10)
    day, daily, three_day, market, quotes, flow_source = flow_lists(existing_pool)
    flow_history.set_progress(flow_source + " · 正在复核双榜及历史入选股…", 25)
    previous = json.loads(REPORT.read_text(encoding="utf8")) if REPORT.exists() else {}
    if str(day) < previous.get("day", ""):
        raise ValueError("Stale rankings")
    ranked_codes = dict.fromkeys(s["stockNo"] for s in daily + three_day)
    retained_codes = [c for c in existing_pool if c not in ranked_codes]
    codes = dict.fromkeys([*ranked_codes, *retained_codes])
    start = (pd.Timestamp(day) - pd.DateOffset(years=3)).date()
    relay = sxfeed.available()
    folder = CACHE / str(day) / ("eastmoney" if quotes else "sxdata" if relay else "tencent")
    last_day = previous.get("day", "")
    history_dirs = [CACHE / last_day / name for name in ("eastmoney", "tencent", "sxdata")]
    if str(day) == last_day:
        history_dirs = [folder] + history_dirs
    today = datetime.now(CHINA_TIME).date()
    industries = {c:q.get("f100") for c,q in quotes.items() if q.get("f100") != "-"}
    for key in ("rows", "rows3", "selected"):
        for old_row in previous.get(key, []):
            if not industries.get(old_row["code"]):
                industries[old_row["code"]] = old_row.get("industry")
    if relay and not quotes and any(not industries.get(c) for c in codes):
        try:
            basic = sxfeed.api("stock_basic", list_status="L")
            industries.update(zip(basic.symbol, basic.industry.fillna("")))
        except (RuntimeError, AttributeError):
            pass

    industries.update(public_industries([code for code in codes if not industries.get(code)
                                         and not (folder / (code + ".json")).exists()]))

    bars_by_code = {}

    def one(code):
        row = {}
        path = folder / (code + ".json")
        data = json.loads(path.read_text(encoding="utf8")) if path.exists() else {}
        if not data:
            for directory in history_dirs:
                cached = directory / path.name
                if cached.exists():
                    data = json.loads(cached.read_text(encoding="utf8"))
                    break
        row["industry"] = industries.get(code) or data.get("industry") or company_industry(code)
        original = data.copy()
        updated = eastmoney_flow.update_bar(data, quotes.get(code), day, start)
        if updated:
            data = updated
        try:
            if ((not updated and day == today) or not data.get("adjusted") or data["adjusted"][-1][0] != str(day)
                    or data.get("history_start") != str(start)
                    or (not relay and data.get("source") == "牛牛股")):
                try:
                    data = download(code, day, start, relay and not quotes)
                    data = eastmoney_flow.update_bar(data, quotes.get(code), day, start) or data
                except (RuntimeError, requests.RequestException, ValueError, KeyError, IndexError, TypeError):
                    if day == today or not data.get("adjusted"):
                        raise
            if not data.get("volume"):
                try:
                    if relay:
                        data = download(code, day, start, relay)
                    else:
                        data["volume"] = positive_daily_values(niuniugu_frame(code, day, start)["tradingV"])
                        data["volume_source"] = "牛牛股"
                except (RuntimeError, requests.RequestException, ValueError, KeyError, TypeError):
                    data["volume"] = {}
            data["industry"] = row["industry"]
            if data != original:
                save(path, data)
        except (RuntimeError, requests.RequestException, ValueError, KeyError, IndexError, TypeError):
            return row
        bars_by_code[code] = data["adjusted"]
        row.update(signals(data["adjusted"], data["volume"], code))
        if row["date"] == str(day):
            check_turnover(row, data["adjusted"], code)
        row["source"] = data.get("source", "SXData" if relay else "腾讯财经")
        return row

    done_codes = 0
    total_codes = max(len(codes), 1)
    done_lock = Lock()

    def one_tracked(code):
        nonlocal done_codes
        res = one(code)
        with done_lock:
            done_codes += 1
            if done_codes % 20 == 0 or done_codes == total_codes:
                flow_history.set_progress(
                    f"{flow_source} · 复核日线与技术形态 {done_codes}/{total_codes}…",
                    25 + 55 * done_codes / total_codes,
                )
        return res

    with ThreadPoolExecutor(5) as pool:
        metrics = dict(zip(codes, pool.map(one_tracked, codes)))

    def screen(stocks):
        rows = []
        for rank, stock in enumerate(stocks, 1):
            code = stock["stockNo"]
            row = dict(rank=rank, code=code, name=stock["stockName"],
                       flow=stock["mainMoney"]/1e8, price=stock.get("lastClose"))
            row.update(metrics[code])
            apply_selection(row, str(day))
            rows.append(row)
        return rows

    rows, rows3 = screen(daily), screen(three_day)
    retained_rows = []
    for code in retained_codes:
        info = existing_pool[code]
        row = dict(rank=RANK_LIMIT + 1, code=code, name=info.get("name", code), flow=None, price=None)
        row.update(metrics[code])
        apply_selection(row, str(day))
        retained_rows.append(row)

    all_rows = rows + rows3 + retained_rows
    caps = {}
    if str(day) == last_day and day < today:
        for group in ("rows", "rows3", "selected"):
            for old_row in previous.get(group, []):
                if old_row.get("cap") and old_row.get("float_cap") and old_row.get("date") == last_day:
                    caps[old_row["code"]] = dict(cap=old_row["cap"], float_cap=old_row["float_cap"])
    for code, q in quotes.items():
        cap, floating = (eastmoney_flow.number(q.get(k)) for k in ("f20","f21"))
        if cap and floating:
            caps[code] = dict(cap=cap/1e8, float_cap=floating/1e8)
    if missing := [c for c in codes if c not in caps]:
        caps.update(market_caps(str(day), missing))
    for row in all_rows:
        info = caps.get(row["code"], {})
        row["cap"] = info.get("cap")
        row["float_cap"] = info.get("float_cap")
        apply_selection(row, str(day))

    candidates = {r["code"]: r["name"] for r in all_rows if r["pick"] or r["code"] in existing_pool}
    risk_day = max(day, datetime.now(CHINA_TIME).date())
    flow_history.set_progress("正在复核入选股及风险公告…", 88)
    prior_risks = {r["code"]: r["risks"] for key in ("rows","rows3","selected")
                   for r in previous.get(key, []) if r.get("risks")}
    risk_map = stock_risks.screen_risks(candidates, risk_day, fallback=prior_risks)
    for row in all_rows:
        row["risks"] = risk_map.get(row["code"], prior_risks.get(row["code"], []))
        apply_selection(row, str(day))

    selected = selected_rows(rows, (), rows3, retained_rows, pool=existing_pool, day=str(day), bars_by_code=bars_by_code)
    # Suspensions and missing responses are not technical exits.
    old = {r["code"]: r for r in previous.get("selected", [])}
    pending = {c for c in existing_pool if metrics[c].get("date") != str(day)
               or not caps.get(c, {}).get("float_cap") or not caps.get(c, {}).get("cap")
               or not metrics[c].get("price") or metrics[c].get("count", 0) < 61
               or market.get(c, {}).get("mainMoney") is None}
    if pending - old.keys():
        raise ValueError("Incomplete holding review")
    selected = [r for r in selected if r["code"] not in pending]
    selected.extend(dict(old[c], stale=True, retained=True, watch_only=True, periods=[]) for c in sorted(pending))
    union = {r["code"]: r for r in all_rows}
    scanned = [r for r in union.values() if r.get("date") == str(day)]
    report = dict(day=str(day), rows=rows, flow_source=flow_source, rows3=rows3, relay=relay,
                  selected=selected, scanned=len(scanned), universe=len(union),
                  retained_count=sum(1 for r in selected if r.get("retained")),
                  risk_excluded_count=len({r["code"] for r in union.values() if r.get("risk_excluded")}),
                  weekly_count=sum(r.get("weekly") is not None for r in scanned),
                  updated=datetime.now(CHINA_TIME).strftime("%Y-%m-%d %H:%M"))
    publish_screen(report, market)
    try:
        import selection_backtest
        selection_backtest.archive_selection("stocks", report)
    except Exception:
        pass
    return report


def refresh():
    global last_attempt, error
    last_attempt = time.time()
    try:
        build()
        error = ""
    except Exception:
        error = "Tushare 四榜未完整更新，已保留上次数据。"
    finally:
        flow_history.set_progress("", 0.0)
        lock.release()


def refresh_due(report, now):
    if now.weekday() >= 5 or now.strftime("%H:%M") < "14:00":
        return False
    slot = now.strftime("%Y-%m-%d") + " 14:00"
    return max(report.get("updated") or "", report.get("restored_at") or "") < slot


def make_kline60(bars, volume=None, count=180):
    volume = volume or {}
    out = []
    for b in bars[-count:]:
        vol = b[5] if len(b) > 5 else volume.get(b[0], 0)
        out.append([
            str(b[0]), round(float(b[1]), 2), round(float(b[2]), 2),
            round(float(b[3]), 2), round(float(b[4]), 2), round(float(vol or 0), 1),
        ])
    return out


_LIVE_BAR_CACHE = {}  # code -> (ts, [day, o, c, h, l, vol])
_LIVE_BAR_TTL = 60.0


def _qt_symbol(code):
    c = str(code or "").strip()
    if c.endswith(".HK"):
        return "hk" + c[:-3].zfill(5)
    if c.startswith("6"):
        return "sh" + c
    if c.startswith(("0", "3")):
        return "sz" + c
    if c.startswith(("4", "8", "92")):
        return "bj" + c
    return ""


def _fetch_live_bars(codes):
    """Batch-fetch latest daily/intraday OHLCV bar from Tencent qt.gtimg.cn (60s in-memory TTL)."""
    now = time.time()
    out = {}
    missing = []
    for code in dict.fromkeys(c for c in codes if c):
        cached = _LIVE_BAR_CACHE.get(code)
        if cached and now - cached[0] < _LIVE_BAR_TTL:
            if cached[1]:
                out[code] = cached[1]
        else:
            missing.append(code)
    if not missing:
        return out
    sym_to_code = {}
    syms = []
    for code in missing:
        sym = _qt_symbol(code)
        if sym:
            sym_to_code[sym] = code
            syms.append(sym)

    def _fetch_chunk(chunk):
        res = {}
        try:
            r = requests.get("https://qt.gtimg.cn/q=" + ",".join(chunk), timeout=5)
            r.raise_for_status()
            for line in r.text.splitlines():
                m = re.match(r'^v_([a-z0-9]+)="(.*)";?$', line.strip())
                if not m:
                    continue
                sym, payload = m.group(1), m.group(2)
                code = sym_to_code.get(sym)
                if not code:
                    continue
                parts = payload.split("~")
                if len(parts) < 37:
                    continue
                try:
                    close = float(parts[3])
                    opening = float(parts[5])
                    high = float(parts[33])
                    low = float(parts[34])
                    vol = float(parts[36] or parts[6] or 0)
                except (ValueError, TypeError):
                    continue
                if close <= 0 or opening <= 0 or high <= 0 or low <= 0:
                    continue
                ts_raw = parts[30].strip()
                if len(ts_raw) >= 10 and "/" in ts_raw:
                    day_str = ts_raw[:10].replace("/", "-")
                elif len(ts_raw) >= 8 and ts_raw[:8].isdigit():
                    day_str = f"{ts_raw[:4]}-{ts_raw[4:6]}-{ts_raw[6:8]}"
                else:
                    continue
                # STAR board (688xxx) quotes volume in shares; cached daily bars use lots (手)
                if code.startswith("688"):
                    vol = vol / 100.0
                res[code] = [
                    day_str, round(opening, 2), round(close, 2),
                    round(high, 2), round(low, 2), round(vol, 1),
                ]
        except Exception:
            pass
        return res

    chunks = [syms[i:i + 60] for i in range(0, len(syms), 60)]
    if len(chunks) == 1:
        fetched = _fetch_chunk(chunks[0])
    else:
        fetched = {}
        with ThreadPoolExecutor(min(6, len(chunks))) as pool:
            for part in pool.map(_fetch_chunk, chunks):
                fetched.update(part)
    ts_done = time.time()
    for code in missing:
        bar = fetched.get(code)
        _LIVE_BAR_CACHE[code] = (ts_done, bar)
        if bar:
            out[code] = bar
    return out


def patch_live_kline60(rows):
    """Append or update today's live/latest daily bar onto every row's kline60."""
    if not rows:
        return
    codes = [r.get("code") for r in rows if r.get("code") and r.get("kline60")]
    if not codes:
        return
    live = _fetch_live_bars(codes)
    if not live:
        return
    for r in rows:
        code = r.get("code")
        bar = live.get(code)
        kl = r.get("kline60")
        if not bar or not kl:
            continue
        last_day = str(kl[-1][0])
        if bar[0] > last_day:
            r["kline60"] = (kl + [bar])[-180:]
        elif bar[0] == last_day:
            r["kline60"] = kl[:-1] + [bar]


def _attach_kline60(selected, day_str=""):
    """Ensure every selected stock has its latest 60-day K-line bars for hover chart."""
    if not selected:
        return
    ts_hist = ROOT / ".tushare-cache" / "tushare_funds" / "history"
    duck_bars = ROOT / ".tushare-cache" / "duckhead" / "bars"
    stock_dirs = [p for p in (CACHE / day_str / "tencent", CACHE / day_str / "sxdata") if p.exists()] if day_str else []
    for row in selected:
        code = row.get("code")
        if not code:
            continue
        best = row.get("kline60") if (row.get("kline60") and len(row["kline60"]) >= 2) else None
        best_day = str(best[-1][0]) if best else ""
        candidates = [ts_hist / f"{code}.json"] + [folder / f"{code}.json" for folder in (*stock_dirs, duck_bars)]
        for fp in candidates:
            if not fp.exists():
                continue
            try:
                raw = json.loads(fp.read_bytes())
                kl = None
                if isinstance(raw, list) and raw:
                    kl = make_kline60(raw)
                elif isinstance(raw, dict) and raw.get("adjusted"):
                    kl = make_kline60(raw["adjusted"], raw.get("volume"))
                if kl and str(kl[-1][0]) > best_day:
                    best = kl
                    best_day = str(kl[-1][0])
            except (OSError, ValueError, TypeError):
                pass
        if best:
            row["kline60"] = best
    patch_live_kline60(selected)


def snapshot(force=False):
    global profile_attempt
    report = json.loads(REPORT.read_text(encoding="utf8")) if REPORT.exists() else {}
    if report.get("selected"):
        _attach_kline60(report["selected"], report.get("day", ""))
    # Hydrate cached Tushare cyq_perf onto selected rows if report predates chip integration
    if report.get("selected") and any(r.get("winner_rate") is None for r in report["selected"]):
        try:
            import ts_funds
            cyq_map, cyq_day = ts_funds.load_cached_cyq_perf()
            if cyq_map:
                for r in report["selected"]:
                    if r.get("winner_rate") is None and r.get("code") in cyq_map:
                        ts_funds.apply_chip_metrics(r, cyq_map[r["code"]], cyq_day)
        except Exception:
            pass
    report.pop("rows2", None)
    profiles = load_profiles()
    if report.get("selected"):
        try:
            import sector_screen
            hot_ctx = sector_screen.load_hot_sector_context(report.get("day", ""))
            for r in report["selected"]:
                if r.get("hot_sector") is None:
                    sector_screen.tag_hot_sector(r, hot_ctx, profiles)
        except Exception:
            pass
    for row in report.get("selected", []):
        row["periods"] = [n for n in row.get("periods", []) if n in (1, 3)]
    codes = dict.fromkeys(r["code"] for key in ("rows", "rows3", "buy1", "buy3", "selected") for r in report.get(key, []))
    report["profiles"] = {c: profiles[c] for c in codes if c in profiles}
    if not profile_lock.locked() and time.time() - profile_attempt > 60:
        pending = [c for c in codes if time.time() - profiles.get(c, {}).get("fetched", 0) > 7 * 86400]
        if pending:
            profile_attempt = time.time()
            Thread(target=update_profiles, args=(pending,), daemon=True).start()
    report["profiling"] = profile_lock.locked()
    outdated = (not report or any(len(report.get(key, [])) != RANK_LIMIT for key in ("rows", "rows3")))
    now = datetime.now(CHINA_TIME)
    due = refresh_due(report, now)
    attempted = datetime.fromtimestamp(last_attempt, CHINA_TIME).strftime("%Y-%m-%d %H:%M")
    slot_due = due and refresh_due({"updated": attempted}, now)
    if (force or slot_due or (outdated and time.time() - last_attempt >= 3600)) and lock.acquire(False):
        Thread(target=refresh, daemon=True).start()
    return dict(report, busy=lock.locked(), error=error, progress=flow_history.progress,
                progress_pct=round(flow_history.progress_pct, 1))


if __name__ == "__main__":
    result = build()
    print(result["day"], result["relay"], sum("count" in r for r in result["rows"]))

