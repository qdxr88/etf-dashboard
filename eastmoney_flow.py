"""Eastmoney main net inflow rankings and same-date quote snapshots."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import math
import time
import requests

PAGE = "https://data.eastmoney.com/zjlx/detail.html"
MARKET = "m:0+t:6+f:!2,m:0+t:13+f:!2,m:0+t:80+f:!2,m:1+t:2+f:!2,m:1+t:23+f:!2"
FIELDS = "f12,f14,f2,f62,f267,f20,f21,f297,f15,f16,f17,f18,f5,f100,f124"


def number(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError):
        return None


def fetch(endpoint, **params):
    for attempt in range(2):
        try:
            res = requests.get("https://push2.eastmoney.com/api/qt/" + endpoint,
                               params=dict(fields=FIELDS, fltt=2, invt=2, ut="8dec03ba335b81bf4ebdf7b29ec27d15", **params),
                               headers={"Referer": PAGE, "User-Agent": "Mozilla/5.0"}, timeout=6)
            res.raise_for_status()
            rows = res.json()["data"]["diff"]
            if rows:
                return list(rows.values()) if isinstance(rows, dict) else rows
        except (requests.RequestException, KeyError, ValueError, TypeError):
            pass
        time.sleep(.4 * (attempt+1))
    raise ValueError("Eastmoney quote request failed")


def rankings(pool):
    def page(job):
        field, pn = job
        return fetch("clist/get", pn=pn, pz=100, po=1, fs=MARKET, fid=field)
    quotes = {}
    lists = []
    with ThreadPoolExecutor(4) as workers:
        jobs = [(f, i) for f in ("f62","f267") for i in range(1,6)]
        # Avoid queueing nine more requests if the provider is offline.
        pages = [page(jobs[0]), *workers.map(page, jobs[1:])]
        for offset, field in ((0,"f62"), (5,"f267")):
            group = {}
            for rows in pages[offset:offset+5]:
                for r in rows:
                    code = r["f12"]
                    amount = number(r.get(field))
                    if len(code)==6 and code.isdigit() and amount is not None:
                        group[code] = dict(stockNo=code, stockName=r["f14"], mainMoney=amount,
                                           lastClose=number(r.get("f2")))
                        quotes[code] = r
            if len(group) != 500:
                raise ValueError("Incomplete Eastmoney ranking")
            lists.append(sorted(group.values(), key=lambda r:-r["mainMoney"]))
        days = {str(r["f297"]) for r in quotes.values()}
        if len(days) != 1:
            raise ValueError("Inconsistent ranking dates")
        day = datetime.strptime(days.pop(), "%Y%m%d").date()
        missing = sorted(set(pool)-quotes.keys())
        for i in range(0, len(missing), 60):
            ids = ",".join(("1." if c.startswith("6") else "0.") + c for c in missing[i:i+60])
            for r in fetch("ulist.np/get", secids=ids):
                if str(r.get("f297")) == day.strftime("%Y%m%d"):
                    quotes[r["f12"]] = r
    market = {c:dict(mainMoney=number(r.get("f267"))) for c,r in quotes.items()}
    return day, *lists, market, quotes


def update_bar(history, quote, day, start):
    """Replace the intraday candle, never append the same session twice."""
    if not quote or not history.get("volume"):
        return None
    values = [number(quote.get(k)) for k in ("f17","f2","f15","f16","f5","f18")]
    if any(x is None or x <= 0 for x in values):
        return None
    opening, close, high, low, volume, prev = values
    if not (low <= min(opening,close) <= max(opening,close) <= high):
        return None
    bars = [b for b in history.get("adjusted", []) if str(start) <= b[0] < str(day)]
    if not bars:
        return None
    prior = datetime.strptime(bars[-1][0], "%Y-%m-%d").date()
    if (day-prior).days != (3 if day.weekday()==0 else 1) or abs(bars[-1][2]-prev) > .011:
        # Gaps and corporate actions require a fresh adjusted series.
        return None
    return dict(adjusted=bars+[[str(day), opening, close, high, low]],
                volume={**history["volume"],str(day):volume}, history_start=str(start),
                industry=history.get("industry"), source="东方财富 + 复权日线")

