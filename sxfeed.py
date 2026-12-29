import time
import json
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import requests
import pandas as pd
import etf_analysis as e
import market_mcp

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / ".sx-cache"
_DIRECT = requests.Session()
_DIRECT.trust_env = False


_relay_disabled_until=0.


def available():
    path=ROOT/'.sxdata-token'
    return market_mcp.configured() or (path.exists() and path.stat().st_size>0)


def api(name, **params):
    """Read from official MCP first, retaining the original relay as fallback."""
    if market_mcp.configured():
        endpoint=name
        args=dict(params)
        if name=='stk_mins' and str(params.get('ts_code','')).startswith(('5','15','16','18')):
            endpoint='etf_mins'
        if name in ('stk_mins','etf_mins'):
            for key,hour in [('start_date','09:00:00'),('end_date','15:00:00')]:
                val=str(args.get(key,''))
                if len(val)==8 and val.isdigit():
                    args[key]=f'{val[:4]}-{val[4:6]}-{val[6:]} {hour}'
        try:
            data=pd.DataFrame(market_mcp.query(endpoint,**args))
            if not data.empty:
                if 'trade_date' in data and params.get('trade_date'):
                    if not data.trade_date.astype(str).eq(str(params['trade_date'])).all():
                        raise ValueError('Unexpected session')
                if 'ts_code' in data and params.get('ts_code'):
                    allowed=str(params['ts_code']).split(',')
                    data=data[data.ts_code.isin(allowed)]
                if not data.empty:
                    data.attrs['provider']='Tushare MCP'
                    return data
        except (RuntimeError,ValueError,KeyError,TypeError):
            pass
    if not (ROOT/'.sxdata-token').exists() or time.monotonic()<_relay_disabled_until:
        raise RuntimeError(name+' unavailable')
    return _relay_api(name,**params)


def _relay_api(name, **params):
    global _relay_disabled_until
    token = (ROOT / ".sxdata-token").read_text(encoding="utf-8-sig").strip()
    for attempt in range(3):
        try:
            r = _DIRECT.post("https://tus.sxdata.top/tu_share/", timeout=(5, 14),
                             allow_redirects=False, json=dict(api_name=name, token=token,
                                                            params=params, fields=""))
            r.raise_for_status()
            result = r.json()
            if result["code"] == -1 and "token" in str(result.get("msg","")).lower():
                _relay_disabled_until=time.monotonic()+1800
                raise RuntimeError(name+" unavailable")
            if result["code"] != 0:
                raise ValueError(str(result["code"]))
            data = result["data"]
            df=pd.DataFrame(data["items"], columns=data["fields"])
            df.attrs['provider']='SXData'
            return df
        except (requests.RequestException, ValueError, KeyError, TypeError):
            if attempt == 2:
                raise RuntimeError(name + " unavailable") from None
            time.sleep(2 ** attempt)


def history(day,codes=None):
    folder = CACHE / day.strftime("%Y%m%d")
    folder.mkdir(parents=True, exist_ok=True)
    def download(job):
        code, name = job
        file = folder / f"{code}-{name}.json"
        mins = name == "stk_mins"
        if file.exists():
            if mins or day != datetime.now(e.CHINA_TIME).date() or datetime.now(e.CHINA_TIME).hour < 15:
                return
            previous=read(folder,code,name)
            if not previous.empty and str(previous.trade_date.max())>=day.strftime('%Y%m%d'):
                return
        params = dict(ts_code=e.etf_ts_code(code),
                      start_date=(day - timedelta(days=85 if mins else 580)).strftime("%Y%m%d"),
                      end_date=day.strftime("%Y%m%d"))
        if mins:
            params["freq"] = "5min"
        try:
            frame = api(name, **params)
            if frame.empty or (not mins and file.exists() and str(frame.trade_date.max()) < str(previous.trade_date.max())):
                raise RuntimeError()
            tmp = file.with_suffix(".tmp")
            frame.to_json(tmp, orient="split")
            tmp.replace(file)
        except RuntimeError:
            print("missing", code, name, flush=True)
    with ThreadPoolExecutor(5) as pool:
        list(pool.map(download, [(c,n) for n in ("fund_daily","fund_adj","stk_mins") for c in (codes or e.WATCHLIST)]))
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
            if cached and (not codes or set(codes)<=set(cached)) and any("change_amt" in v for v in cached.values()):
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
        keep = {}
        if cache.exists():
            try:
                keep=json.loads(cache.read_bytes())
            except (ValueError,OSError):
                pass
        tmp.write_text(json.dumps({**keep, **summary}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(cache)
    return summary


def _tencent_mkline(code, freq, count, day):
    symbol = ("sh" if code.startswith("5") else "sz") + code
    r = _DIRECT.get(
        "https://ifzq.gtimg.cn/appstock/app/kline/mkline",
        params={"param": f"{symbol},{freq},,{count}"}, timeout=(5, 10),
    )
    r.raise_for_status()
    raw = (r.json().get("data") or {}).get(symbol, {}).get(freq, [])
    frame = pd.DataFrame([(row[0], row[1], row[2], row[5]) for row in raw if len(row) >= 6],
                         columns=["time", "open", "close", "vol"])
    if frame.empty:
        return frame
    frame["time"] = pd.to_datetime(frame["time"], format="%Y%m%d%H%M", errors="coerce")
    for col in ("open", "close", "vol"):
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
    frame = frame.dropna().sort_values("time").drop_duplicates("time", keep="last")
    frame = frame[(frame.time.dt.date <= day) & (frame.close > 0)]
    frame["vol"] = frame["vol"] * 100.0  # 腾讯分钟成交量单位为手，换算为股与 stk_mins 对齐
    return frame


def _tencent_intraday(code, day, now):
    m5 = _tencent_mkline(code, "m5", 320, day)
    m30 = _tencent_mkline(code, "m30", 320, day)
    m60 = _tencent_mkline(code, "m60", 320, day)
    return m5, m30, m60


def snapshot(day,codes=None):
    codes = list(codes or e.WATCHLIST)
    folder = history(day,codes)
    def fetch(batch):
        try:
            return api("rt_etf_min", ts_code=",".join(map(e.etf_ts_code,batch)), freq="1MIN")
        except RuntimeError:
            return pd.DataFrame()
    with ThreadPoolExecutor(3) as pool:
        parts = [df for df in pool.map(fetch, [codes[i:i+18] for i in range(0,len(codes),18)]) if not df.empty]
    minutes = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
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
    covered_ts = set(minutes["ts_code"].unique()) if not minutes.empty else set()
    missing_codes = [c for c in codes if e.etf_ts_code(c) not in covered_ts]
    fallbacks = {}
    if missing_codes:
        def fetch_fb(code):
            try:
                return code, _tencent_intraday(code, day, now)
            except Exception:
                return code, (pd.DataFrame(), pd.DataFrame(), pd.DataFrame())
        with ThreadPoolExecutor(8) as pool:
            fallbacks = dict(pool.map(fetch_fb, missing_codes))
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
            b = pd.DataFrame({"time":pd.Series(dtype="datetime64[ns]"),
                              "close":pd.Series(dtype=float),"vol":pd.Series(dtype=float)})
        final_daily = (not d.empty and d.日期.iloc[-1].date() == day and
                       (day < now.date() or now.hour >= 15))
        m = minutes[minutes.ts_code == e.etf_ts_code(code)] if not minutes.empty else minutes
        if not m.empty:
            last = m.iloc[-1]
            if not final_daily:
                quotes[code] = (last.time.to_pydatetime(), float(last.close))
                d = d[d.日期.dt.date < day].copy()
                d.loc[len(d)+10000] = [pd.Timestamp(day),m.iloc[0].open,last.close]
            grouped = m.set_index("time").resample("5min",closed="right",label="right")
            current = grouped.agg({"close":"last","vol":"sum"})[grouped.size()==5].reset_index()
            b = pd.concat([b[b.time < pd.Timestamp(day)],current],ignore_index=True)
        else:
            fb_m5, fb_m30, fb_m60 = fallbacks.get(code, (pd.DataFrame(), pd.DataFrame(), pd.DataFrame()))
            if not fb_m5.empty:
                today_m5 = fb_m5[fb_m5.time.dt.date == day]
                if not today_m5.empty:
                    last = today_m5.iloc[-1]
                    stamp = min(last.time.to_pydatetime(), now)
                    if not final_daily:
                        quotes[code] = (stamp, float(last.close))
                        d = d[d.日期.dt.date < day].copy()
                        d.loc[len(d)+10000] = [pd.Timestamp(day), float(today_m5.iloc[0].open), float(last.close)]
                # Keep full ~7-day m5 history when stk_mins is unavailable so volume ratio & 3d trend work
                fb_valid = fb_m5[fb_m5.time <= now][["time", "close", "vol"]].copy()
                if not fb_valid.empty:
                    fac = fb_valid.time.dt.strftime("%Y%m%d").map(f).ffill().bfill()
                    if fac.notna().all() and f.iloc[-1] > 0:
                        fb_valid["close"] = fb_valid["close"] * fac / f.iloc[-1]
                    if b.empty:
                        b = fb_valid
                    else:
                        b = pd.concat([b[b.time < pd.Timestamp(day)], fb_valid[fb_valid.time.dt.date == day]], ignore_index=True)
            for label, fb_df in (("m30", fb_m30), ("m60", fb_m60)):
                if not fb_df.empty:
                    sub = fb_df[fb_df.time <= now].copy()
                    if not sub.empty:
                        fac = sub.time.dt.strftime("%Y%m%d").map(f).ffill().bfill()
                        if fac.notna().all() and f.iloc[-1] > 0:
                            sub["close"] = sub["close"] * fac / f.iloc[-1]
                        b.attrs[label] = list(zip(sub["time"].tolist(), sub["close"].astype(float).tolist()))
        daily[code] = d
        attrs = dict(b.attrs)
        b = b.sort_values("time").rename(columns={"vol":"volume"})
        b["day"] = b.time.dt.date
        b.attrs.update(attrs)
        bars[code] = b
    if not quotes and e.in_trading_session(datetime.now(e.CHINA_TIME)):
        raise RuntimeError("无盘中数据")
    return daily, bars, quotes
