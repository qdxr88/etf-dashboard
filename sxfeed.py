import time
import json
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import requests
import pandas as pd
import etf_analysis as e

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / ".sx-cache"


def api(name, **params):
    token = (ROOT / ".sxdata-token").read_text(encoding="utf-8-sig").strip()
    for attempt in range(3):
        try:
            r = requests.post("https://tus.sxdata.top/tu_share/", timeout=(5, 14),
                              allow_redirects=False, json=dict(api_name=name, token=token,
                                                             params=params, fields=""))
            r.raise_for_status()
            result = r.json()
            if result["code"] != 0:
                raise ValueError(str(result["code"]))
            data = result["data"]
            return pd.DataFrame(data["items"], columns=data["fields"])
        except (requests.RequestException, ValueError, KeyError, TypeError):
            if attempt == 2:
                raise RuntimeError(name + " unavailable") from None
            time.sleep(2 ** attempt)


def history(day):
    folder = CACHE / day.strftime("%Y%m%d")
    folder.mkdir(parents=True, exist_ok=True)
    def download(job):
        code, name = job
        file = folder / f"{code}-{name}.json"
        if file.exists():
            return
        mins = name == "stk_mins"
        params = dict(ts_code=e.etf_ts_code(code),
                      start_date=(day - timedelta(days=85 if mins else 580)).strftime("%Y%m%d"),
                      end_date=day.strftime("%Y%m%d"))
        if mins:
            params["freq"] = "5min"
        try:
            frame = api(name, **params)
            if frame.empty:
                raise RuntimeError()
            tmp = file.with_suffix(".tmp")
            frame.to_json(tmp, orient="split")
            tmp.replace(file)
        except RuntimeError:
            print("missing", code, name, flush=True)
    with ThreadPoolExecutor(5) as pool:
        list(pool.map(download, [(c,n) for n in ("fund_daily","fund_adj","stk_mins") for c in e.WATCHLIST]))
    return folder

def read(folder, code, name):
    return pd.DataFrame(**json.loads((folder / f"{code}-{name}.json").read_text()))


def snapshot(day):
    folder = history(day)
    codes = list(e.WATCHLIST)
    def fetch(batch):
        return api("rt_etf_min", ts_code=",".join(map(e.etf_ts_code,batch)), freq="1MIN")
    with ThreadPoolExecutor(3) as pool:
        minutes = pd.concat(pool.map(fetch, [codes[i:i+18] for i in range(0,len(codes),18)]))
    now = datetime.now(e.CHINA_TIME).replace(tzinfo=None)
    quotes, daily, bars = {}, {}, {}
    if not minutes.empty:
        minutes["time"] = pd.to_datetime(minutes["time"])
        minutes = minutes[(minutes.time.dt.date == day) & (minutes.time <= now) & (minutes.close > 0)]
        minutes = minutes.sort_values("time").drop_duplicates(["ts_code","time"])
        # Keep each observed minute and any later revisions without truncating earlier quotes.
        archive = folder / "minutes.csv"
        if archive.exists():
            prior = pd.read_csv(archive, parse_dates=["time"]).drop_duplicates(["ts_code","time"], keep="last")
            new = minutes.merge(prior, how="left", indicator=True)
            minutes_to_save = new.loc[new["_merge"]=="left_only",minutes.columns]
        else:
            minutes_to_save = minutes
        if not minutes_to_save.empty:
            minutes_to_save.to_csv(archive,mode="a",index=False,header=not archive.exists())
    for code in codes:
        try:
            d = read(folder,code,"fund_daily").sort_values("trade_date")
            f = read(folder,code,"fund_adj").set_index("trade_date").adj_factor.sort_index()
            d["日期"] = pd.to_datetime(d.trade_date,format="%Y%m%d")
            d["收盘"] = d.close * d.trade_date.map(f) / f.iloc[-1]
            d["开盘"] = d.open
            d = d[["日期","开盘","收盘"]].dropna()
        except FileNotFoundError:
            continue
        try:
            b = read(folder,code,"stk_mins")
            b["time"] = pd.to_datetime(b.trade_time)
            b["close"] *= b.time.dt.strftime("%Y%m%d").map(f) / f.iloc[-1]
            b = b[["time","close","vol"]].dropna()
        except FileNotFoundError:
            b = pd.DataFrame(columns=["time","close","vol"])
        m = minutes[minutes.ts_code == e.etf_ts_code(code)] if not minutes.empty else minutes
        if not m.empty:
            last = m.iloc[-1]
            quotes[code] = (last.time.to_pydatetime(), float(last.close))
            d = d[d.日期.dt.date < day].copy()
            d.loc[len(d)+10000] = [pd.Timestamp(day),m.iloc[0].open,last.close]
            grouped = m.set_index("time").resample("5min",closed="right",label="right")
            current = grouped.agg({"close":"last","vol":"sum"})[grouped.size()==5].reset_index()
            b = pd.concat([b[b.time < pd.Timestamp(day)],current],ignore_index=True)
        daily[code] = d
        b = b.sort_values("time").rename(columns={"vol":"volume"})
        b["day"] = b.time.dt.date
        bars[code] = b
    if not quotes and e.in_trading_session(datetime.now(e.CHINA_TIME)):
        raise RuntimeError("无盘中数据")
    return daily, bars, quotes
