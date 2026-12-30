"""Build a two-session ranking from Niuniugu's daily main net flows."""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent / ".tushare-cache" / "stocks" / "flow"
progress = ""
progress_pct = 0.0
RANK_LIMIT = 500


def set_progress(text, pct=None):
    global progress, progress_pct
    progress = text
    if pct is not None:
        progress_pct = max(0.0, min(100.0, float(pct)))


def post(endpoint, params):
    for attempt in range(3):
        try:
            response = requests.post("https://niuniugu.cn/api/stock/" + endpoint,
                                     json=params, timeout=12)
            if response.status_code in (403,429):
                raise RuntimeError("Market data temporarily unavailable")
            response.raise_for_status()
            data = response.json()
            if data["code"] != 200:
                raise RuntimeError("Market data unavailable")
            return data["data"]
        except (requests.RequestException, KeyError, ValueError):
            if attempt == 2:
                raise
            time.sleep(1 + attempt)


def save(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf8")
    tmp.replace(path)


def market(day, days, latest=None):
    path = ROOT / str(day) / f"market-{days}.json"
    if path.exists():
        cached = json.loads(path.read_text(encoding="utf8"))
        if latest is None or all(cached.get(r["stockNo"], {}).get("mainMoney") == r["mainMoney"]
                                 for r in latest):
            return cached
    rows = {}
    page = 1
    while True:
        data = post("flowRank", dict(days=days, pageNum=page, pageSize=100,
                                    orderBy="mainMoney", order="desc"))
        if data["actualDays"] != days or data["endDate"] != str(day) or not data["list"]:
            raise ValueError("Inconsistent market dates")
        for r in data["list"]:
            if len(r["stockNo"]) != 6 or not r["stockNo"].isascii() or not r["stockNo"].isdigit():
                raise ValueError("Invalid stock code")
            rows[r["stockNo"]] = r
        if page*100 >= data["total"]:
            break
        page += 1
    if len(rows) != data["total"]:
        raise ValueError("Incomplete market")
    save(path, rows)
    return rows


def previous_flows(day, previous):
    global progress
    path = ROOT / str(previous) / "market-1.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf8"))
    # Initial backfill only. Future sessions reuse the saved whole-market daily list.
    universe = market(day, 3)
    path = ROOT / str(previous) / "recovered.json"
    recovered = json.loads(path.read_text(encoding="utf8")) if path.exists() else {}
    missing = [c for c in universe if c not in recovered]

    def read(code):
        try:
            data = post("detail", {"code": code})
            if data["basic"]["stockNo"] != code or not data["flow"]:
                return None
            flows = {f["tradingDate"]:f["mainMoney"] for f in data["flow"]}
            if not flows or any(v is None for v in flows.values()):
                return None
            return flows.get(str(previous), 0)
        except (requests.RequestException, KeyError, TypeError, ValueError):
            return None

    with ThreadPoolExecutor(4) as pool:
        for index in range(0,len(missing),40):
            batch = missing[index:index+40]
            for code, value in zip(batch,pool.map(read,batch)):
                if value is not None:
                    recovered[code] = value
            save(path,recovered)
            progress = f"正在补齐前一交易日资金流 {len(recovered)}/{len(universe)}"
            if index%400==0:
                print(progress,flush=True)
    if not recovered.keys() >= universe.keys():
        raise ValueError("Incomplete previous session")
    return {code:dict(stock,mainMoney=recovered[code]) for code,stock in universe.items()}


def two_day(day, daily):
    global progress
    progress = "正在核对两日全市场资金流"
    try:
        today = market(day, 1, daily)
        calendar = ROOT / str(day) / "previous.json"
        if not calendar.exists():
            sessions = post("flowRank",dict(days=3,pageNum=1,pageSize=100,orderBy="mainMoney",order="desc"))
            if sessions["endDate"] != str(day):
                raise ValueError("Inconsistent market dates")
            first = sessions["startDate"]
            for code in list(today)[:10]:
                flow = post("detail",{"code":code})["flow"]
                between = [x["tradingDate"] for x in flow if first<x["tradingDate"]<str(day)]
                if len(between)==1:
                    save(calendar, between[0])
                    break
            else:
                raise ValueError("Previous date unavailable")
        previous = date.fromisoformat(json.loads(calendar.read_text(encoding="utf8")))
        yesterday = previous_flows(day,previous)
        result = []
        for code in today.keys() | yesterday.keys():
            row = (today.get(code) or yesterday[code]).copy()
            row["mainMoney"] = sum(m.get(code,{}).get("mainMoney",0) for m in (today,yesterday))
            result.append(row)
        return sorted(result,key=lambda r:(-r["mainMoney"],r["stockNo"]))[:RANK_LIMIT]
    finally:
        progress = ""

