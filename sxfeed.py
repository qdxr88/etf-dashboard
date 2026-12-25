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


def margin_summary(day, codes=None):
    folder = CACHE / day.strftime("%Y%m%d")
    folder.mkdir(parents=True, exist_ok=True)
    cache = folder / "margin_summary.json"
    if cache.exists():
        try:
            cached = json.loads(cache.read_text(encoding="utf-8"))
            if cached and any("change_amt" in v for v in cached.values()):
                return cached
        except (OSError, ValueError):
            pass
    codes = list(codes or e.WATCHLIST)
    cutoff_str = day.strftime("%Y%m%d")
    dates = set()
    close_by_code = {}
    for code in codes:
        try:
            frame = read(folder, code, "fund_daily")
        except FileNotFoundError:
            continue
        frame = frame[frame["trade_date"] <= cutoff_str].sort_values("trade_date")
        if frame.empty:
            continue
        dates.update(frame["trade_date"].tail(8).tolist())
        close_by_code[code] = dict(zip(frame["trade_date"], pd.to_numeric(frame["close"], errors="coerce")))
    candidates = sorted(dates, reverse=True)
    if not candidates:
        candidates = [(day - timedelta(days=i)).strftime("%Y%m%d") for i in range(1, 10)]
    margin_days = []
    for trade_date in candidates[:8]:
        try:
            df = api("margin_detail", trade_date=trade_date)
        except RuntimeError:
            continue
        if not df.empty:
            margin_days.append((trade_date, df))
            if len(margin_days) == 2:
                break
    if not margin_days:
        return {}
    latest_date, latest_df = margin_days[0]
    latest_map = dict(zip(latest_df["ts_code"], pd.to_numeric(latest_df["rzye"], errors="coerce")))
    prev_map = {}
    if len(margin_days) > 1:
        _, prev_df = margin_days[1]
        prev_map = dict(zip(prev_df["ts_code"], pd.to_numeric(prev_df["rzye"], errors="coerce")))
    share_map = {}
    for share_date in [d for d, _ in margin_days]:
        try:
            sdf = api("fund_share", trade_date=share_date)
        except RuntimeError:
            continue
        if not sdf.empty:
            share_map = dict(zip(sdf["ts_code"], pd.to_numeric(sdf["fd_share"], errors="coerce")))
            break
    summary = {}
    for code in codes:
        ts_code = e.etf_ts_code(code)
        rzye = latest_map.get(ts_code)
        if rzye is None or pd.isna(rzye) or rzye <= 0:
            continue
        prev = prev_map.get(ts_code)
        has_prev = prev is not None and not pd.isna(prev) and prev > 0
        change_amt = (float(rzye) - float(prev)) if has_prev else None
        change_pct = (change_amt / float(prev) * 100) if has_prev else None
        fd_share = share_map.get(ts_code)
        closes = close_by_code.get(code, {})
        close = closes.get(latest_date)
        if (close is None or pd.isna(close)) and closes:
            prior_dates = [d for d in closes if d <= latest_date]
            if prior_dates:
                close = closes[max(prior_dates)]
        ratio_pct = None
        if fd_share is not None and not pd.isna(fd_share) and fd_share > 0 and close is not None and not pd.isna(close) and close > 0:
            scale = float(fd_share) * 10000.0 * float(close)
            if scale > 0:
                ratio_pct = float(rzye) / scale * 100.0
        summary[code] = {
            "date": latest_date,
            "rzye": float(rzye),
            "change_amt": round(change_amt, 2) if change_amt is not None else None,
            "change_pct": round(float(change_pct), 2) if change_pct is not None else None,
            "ratio_pct": round(float(ratio_pct), 2) if ratio_pct is not None else None,
        }
    if summary:
        tmp = cache.with_suffix(".tmp")
        tmp.write_text(json.dumps(summary, ensure_ascii=False), encoding="utf-8")
        tmp.replace(cache)
    return summary


def _tencent_intraday(code, day, now):
    symbol = ("sh" if code.startswith("5") else "sz") + code
    r = requests.get(
        "https://ifzq.gtimg.cn/appstock/app/kline/mkline",
        params={"param": f"{symbol},m5,,60"}, timeout=(5, 10),
    )
    r.raise_for_status()
    raw = (r.json().get("data") or {}).get(symbol, {}).get("m5", [])
    frame = pd.DataFrame([(row[0], row[1], row[2], row[5]) for row in raw if len(row) >= 6],
                         columns=["time", "open", "close", "vol"])
    if frame.empty:
        return frame
    frame["time"] = pd.to_datetime(frame["time"], format="%Y%m%d%H%M", errors="coerce")
    for col in ("open", "close", "vol"):
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
    frame = frame.dropna().sort_values("time").drop_duplicates("time", keep="last")
    frame = frame[(frame.time.dt.date == day) & (frame.close > 0)]
    frame["vol"] = frame["vol"] * 100.0  # 腾讯分钟成交量单位为手，换算为股与 stk_mins 对齐
    return frame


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
        else:
            try:
                fallback = _tencent_intraday(code, day, now)
            except Exception:
                fallback = pd.DataFrame()
            if not fallback.empty:
                last = fallback.iloc[-1]
                stamp = min(last.time.to_pydatetime(), now)
                quotes[code] = (stamp, float(last.close))
                d = d[d.日期.dt.date < day].copy()
                d.loc[len(d)+10000] = [pd.Timestamp(day), float(fallback.iloc[0].open), float(last.close)]
                current = fallback[fallback.time <= now][["time", "close", "vol"]]
                if not current.empty:
                    b = pd.concat([b[b.time < pd.Timestamp(day)], current], ignore_index=True)
        daily[code] = d
        b = b.sort_values("time").rename(columns={"vol":"volume"})
        b["day"] = b.time.dt.date
        bars[code] = b
    if not quotes and e.in_trading_session(datetime.now(e.CHINA_TIME)):
        raise RuntimeError("无盘中数据")
    return daily, bars, quotes
