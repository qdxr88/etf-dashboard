"""MACD DIF divergence on confirmed closing-price pivots."""
import numpy as np
import pandas as pd


def divergence(close):
    """Return +1 bottom, -1 top, 0 none. Only use pivots confirmed two bars later."""
    dif = close.ewm(span=12,adjust=False).mean()-close.ewm(span=26,adjust=False).mean()
    values = close.to_numpy()
    line = dif.to_numpy()
    last = {1:None, -1:None}
    result = np.zeros(len(close), dtype=int)
    for i in range(2,len(close)-2):
        for side in (1,-1):
            price = values[i]*side
            if not (price < side*values[i-1] and price < side*values[i-2]
                    and price <= side*values[i+1] and price <= side*values[i+2]):
                continue
            prev = last[side]
            last[side] = i
            if (prev is not None and prev >= 34 and 4 <= i-prev <= 40
                    and price < side*values[prev] and line[i]*side > line[prev]*side):
                result[i+2:i+7] = side
    out = pd.Series(result,index=close.index,dtype=float)
    out.iloc[:40] = np.nan
    return out


def dashboard_signals(daily, frame, now):
    cutoff = now.replace(tzinfo=None)
    d = daily.set_index("日期")["收盘"].sort_index()
    d = d[d.index + pd.Timedelta(hours=15) <= cutoff]
    data = frame[frame.time <= cutoff].sort_values("time")
    t = data.time.dt.hour*60+data.time.dt.minute
    elapsed = t-570-(t>780)*90
    def complete(period):
        keys = [(data.time.dt.normalize()), (elapsed-1)//period]
        bars = data.groupby(keys).close.agg(["last","count"])
        completed = bars[bars["count"]==period//5]["last"]
        index = completed.index
        slot = (index.get_level_values(1)+1)*period
        completed.index = index.get_level_values(0)+pd.to_timedelta(570+slot+90*(slot>120),unit="min")
        return completed
    signals = []
    for period, prices in ((30, complete(30)), (60, complete(60)), (0, d)):
        if period and len(prices) < 41 and f"m{period}" in frame.attrs:
            raw_fb = frame.attrs[f"m{period}"]
            fb = pd.Series([v for _, v in raw_fb], index=pd.DatetimeIndex([t for t, _ in raw_fb])).sort_index()
            fb = fb[fb.index <= cutoff]
            if len(fb) > len(prices):
                prices = fb
        if len(prices) < 41:
            signals.append((None, "数据不足"))
        else:
            signals.append((int(divergence(prices).iloc[-1]), prices.index[-1].strftime("%m-%d %H:%M" if period else "%Y-%m-%d")))
    return signals
