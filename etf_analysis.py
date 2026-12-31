"""沪深场内 ETF 日线分析，运行 python etf_analysis.py --help 查看选项。"""

import argparse
import asyncio
import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time as clock_time, timedelta, timezone
from html import escape
from pathlib import Path
from statistics import mean
from urllib.parse import urlencode


WATCHLIST = dict(line.split(maxsplit=1) for line in """159797 医疗器械ETF汇添富
159637 新能源车ETF东财
588790 科创AI ETF博时
588080 科创50ETF易方达
588030 科创100ETF博时
159218 卫星ETF招商
512660 军工ETF国泰
159241 航空航天ETF天弘
159869 游戏ETF华夏
512070 证券保险ETF易方达
159530 机器人ETF易方达
515880 通信ETF国泰
159930 能源ETF汇添富
516970 基建ETF广发
159996 家电ETF国泰
159647 中药ETF鹏华
159692 证券ETF东财
562800 稀有金属ETF嘉实
159867 养殖ETF鹏华
515220 煤炭ETF国泰
159870 化工ETF鹏华
512690 酒ETF鹏华
516130 消费龙头ETF华宝
515210 钢铁ETF国泰
159138 工程机械ETF易方达
561360 石油ETF国泰
159326 电网设备ETF华夏
159107 创业板软件ETF富国
588710 科创半导体设备ETF
159811 5G ETF博时
159928 消费ETF汇添富
159707 地产ETF华宝
159698 粮食ETF鹏华
562950 消费电子ETF易方达
562920 信息安全ETF易方达
159052 储能电池ETF嘉实
159123 光伏ETF嘉实
589720 科创创新药ETF国泰
588200 科创芯片ETF嘉实
560710 船舶ETF富国
159562 黄金股ETF华夏
516520 智能驾驶ETF华泰柏瑞
515180 红利ETF易方达
159611 电力ETF广发
588830 科创新能源ETF鹏华
512820 银行ETF汇添富
560210 农牧渔ETF景顺
515400 大数据ETF富国
515980 人工智能ETF华富
516620 影视ETF国泰
513310 中韩半导体ETF华泰柏瑞
515260 电子ETF华宝
159259 成长ETF易方达""".splitlines())

PRODUCT_NAME = "裤子在哪"
MARKET_URL = "https://quote.eastmoney.com/choicezs/47.800005.html"
WINDOWS = (5, 20, 60, 120, 250)
CHINA_TIME = timezone(timedelta(hours=8))
TUSHARE_TOKEN_FILE = Path(__file__).resolve().with_name(".tushare-token")
OPENAI_KEY_FILE = Path(__file__).resolve().with_name(".openai-key")
SOURCE_LABELS = {
    "mcp": "Tushare MCP 优先（前复权，分钟行情按权限回退）",
    "sxdata": "SXData Tushare（前复权，分钟行情）",
    "tencent": "腾讯财经（前复权）",
    "tushare": "Tushare MCP（日线，按腾讯财经前复权口径调整）",
    "sina": "新浪财经（日线，按腾讯财经前复权口径调整）",
    "eastmoney": "东方财富（前复权）",
}


def metrics(frame, cutoff, quote=None):
    import pandas as pd

    if frame.empty:
        raise ValueError("行情源未返回日线")
    data = frame[["日期", "收盘"]].copy()
    data["日期"] = pd.to_datetime(data["日期"], errors="coerce")
    data["收盘"] = pd.to_numeric(data["收盘"], errors="coerce")
    data = data.dropna()
    data = data[data["日期"].dt.date <= cutoff]
    data = data[data["收盘"].between(0, float("inf"), inclusive="neither")]
    data = data.sort_values("日期").drop_duplicates("日期", keep="last")
    now = datetime.now(CHINA_TIME)
    confirmed_day = now.date() - timedelta(days=now.time() < clock_time(15))
    confirmed = data[data["日期"].dt.date <= confirmed_day]
    daily_cross = macd_cross(confirmed.set_index("日期")["收盘"])
    if quote:
        stamp, price = quote
        data = data[data["日期"].dt.date < cutoff]
        today = pd.DataFrame({"日期": [pd.Timestamp(cutoff)], "收盘": [price]})
        data = pd.concat([data, today], ignore_index=True)
    closes = data["收盘"].tolist()
    if not closes:
        raise ValueError("无有效日线")

    close = closes[-1]
    latest = data["日期"].iloc[-1].date()
    result = {
        "行情日期": str(latest),
        "距查询截止日自然日": (cutoff - latest).days,
        "日线条数": len(closes),
        "收盘": close,
        "1日涨跌%": round((close / closes[-2] - 1) * 100, 2) if len(closes) > 1 else None,
        "前20日最低收盘": min(closes[-21:-1]) if len(closes) > 20 else None,
        "前一日MA20": round(mean(closes[-21:-1]), 4) if len(closes) > 20 else None,
        "前一日MA60": round(mean(closes[-61:-1]), 4) if len(closes) > 60 else None,
        "30日区间位置%": close_range_position(closes, 30),
    }
    for days in WINDOWS:
        average = mean(closes[-days:]) if len(closes) >= days else None
        result[f"MA{days}"] = round(average, 4) if average else None
        if days <= 60:
            result[f"{days}日涨跌%"] = (
                round((close / closes[-days - 1] - 1) * 100, 2)
                if len(closes) > days else None
            )
        if days >= 20:
            high = max(closes[-days:])
            result[f"{days}日区间位置%"] = close_range_position(closes, days)
            result[f"{days}日距收盘高点%"] = (
                round((close / high - 1) * 100, 2) if len(closes) >= days else None
            )
    if quote:
        result["盘中报价时间"] = stamp.isoformat(sep=" ", timespec="seconds")
    result.update(momentum(data["收盘"]))
    result["日线MACD交叉"] = daily_cross
    return result


def close_range_position(closes, days):
    if len(closes) < days:
        return None
    prices = closes[-days:]
    low, high = min(prices), max(prices)
    return round((prices[-1] - low) / (high - low) * 100, 2) if high > low else None


def macd_lines(close):
    dif = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    dea = dif.ewm(span=9, adjust=False).mean()
    return dif, dea


def macd_cross(close):
    if len(close) < 35:
        return None
    dif, dea = macd_lines(close)
    previous, current = (dif - dea).iloc[-2:]
    signal = "无交叉"
    if previous <= 0 < current:
        signal = "金叉"
    elif previous >= 0 > current:
        signal = "死叉"
    return close.index[-1].isoformat(sep=" ", timespec="minutes"), signal


def momentum(close):
    dif, dea = macd_lines(close)
    histogram = 2 * (dif - dea)
    rsi = None
    if len(close) >= 15:
        change = close.diff().dropna()
        gains, losses = change.clip(lower=0), -change.clip(upper=0)
        averages = []
        for values in (gains, losses):
            seeded = values.iloc[13:].copy()
            seeded.iloc[0] = values.iloc[:14].mean()
            averages.append(seeded.ewm(alpha=1 / 14, adjust=False).mean().iloc[-1])
        gain, loss = averages
        rsi = float(100 * gain / (gain + loss)) if gain + loss else 50.0
    return {
        "DIF": float(dif.iloc[-1]) if len(close) >= 35 else None,
        "DEA": float(dea.iloc[-1]) if len(close) >= 35 else None,
        "MACD柱": float(histogram.iloc[-1]) if len(close) >= 35 else None,
        "前一日MACD柱": float(histogram.iloc[-2]) if len(close) >= 35 else None,
        "RSI14": rsi,
    }


def fetch_market(cutoff, *, realtime=False):
    import pandas as pd
    import requests

    response = requests.get(
        "https://push2his.eastmoney.com/api/qt/stock/kline/get",
        params={
            "secid": "47.800005", "klt": 101, "fqt": 0, "lmt": 400,
            "end": cutoff.strftime("%Y%m%d"), "fields1": "f1,f2,f3",
            "fields2": "f51,f52,f53",
        },
        timeout=8,
    )
    response.raise_for_status()
    data = response.json().get("data") or {}
    if str(data.get("code")) != "800005":
        raise ValueError("东方财富未返回 800005 行情")
    records = [line.split(",") for line in data.get("klines") or []]
    frame = pd.DataFrame(records, columns=["日期", "开盘", "收盘"])
    quote = None
    if realtime:
        snapshot = requests.get(
            "https://push2.eastmoney.com/api/qt/stock/get",
            params={"secid": "47.800005", "fields": "f43,f57,f124", "fltt": 2},
            timeout=8,
        )
        snapshot.raise_for_status()
        item = snapshot.json().get("data") or {}
        if str(item.get("f57")) != "800005":
            raise ValueError("800005 缺少实时行情")
        stamp = datetime.fromtimestamp(int(item["f124"]), tz=CHINA_TIME)
        quote = valid_quote(stamp, item["f43"], cutoff)
    return metrics(frame, cutoff, quote)


def valid_quote(stamp, raw_price, cutoff):
    price = float(raw_price)
    if stamp.date() != cutoff or stamp > datetime.now(CHINA_TIME) or not 0 < price < float("inf"):
        raise ValueError("缺少当天有效报价")
    return stamp, price


def quote_text(row):
    stamp = row.get("盘中报价时间")
    source = row.get("盘中报价来源")
    label = f" · {source}" if source else ""
    return (f'盘中暂估 · {stamp} · {row["收盘"]:.4f} 元{label}' if stamp
            else f'日线 · {row["行情日期"]} · {row["收盘"]:.4f} 元')


def momentum_text(row):
    parts = []
    if row["MACD柱"] is not None:
        parts.append(f'MACD (12,26,9) DIF {row["DIF"]:+.4f} / DEA {row["DEA"]:+.4f}'
                     f' / 柱 {row["MACD柱"]:+.4f}')
    if row["RSI14"] is not None:
        parts.append(f'RSI(14) {row["RSI14"]:.1f}')
    return " · ".join(parts) or "动量指标样本不足"


def market_text(market):
    if market is None:
        return "800005 行情暂不可用，市场趋势待确认。"
    ma20 = market["MA20"]
    average = f" · MA20 {ma20:.2f}" if ma20 is not None else ""
    change = market["1日涨跌%"]
    daily_change = f"（{change:+.2f}%）" if change is not None else ""
    realtime = f'{quote_text(market)} · ' if market.get("盘中报价时间") else ""
    return (f'{realtime}{market["行情日期"]} · A股平均股价 {market["收盘"]:.2f} 元'
            f'{daily_change}{average} · {momentum_text(market)}')


def entry_signal(row, market, cutoff):
    if row["MACD柱"] is None or row["RSI14"] is None:
        return "动量指标样本不足"
    if row["MACD柱"] <= 0 or row["MACD柱"] <= row["前一日MACD柱"]:
        return "等待 MACD 正柱走强"
    if not 50 <= row["RSI14"] < 70:
        return "等待 RSI 进入 50 至 70 区间（上限不含）"
    if (market is None or market["行情日期"] != row["行情日期"]
            or market["MA20"] is None or market["距查询截止日自然日"] > 7):
        return "ETF 动量达标，市场同日数据待确认"
    if market["收盘"] < market["MA20"]:
        return "ETF 动量达标，800005 低于 MA20"
    if row.get("盘中报价时间"):
        return "盘中暂估：买点观察条件达标，等待收盘确认"
    if cutoff == datetime.now(CHINA_TIME).date() and datetime.now(CHINA_TIME).hour < 15:
        return "盘中条件暂达标，等待收盘确认"
    return "买点观察：支撑、动量和市场趋势同时达标"


def support_candidates(rows, *, limit=3):
    if not rows:
        return []
    latest = max(row["行情日期"] for row in rows)
    candidates = []
    for row in rows:
        close = row["收盘"]
        if row["行情日期"] != latest or row["距查询截止日自然日"] > 7:
            continue
        if row["60日涨跌%"] is None or (row["1日涨跌%"] or 0) <= 0:
            continue
        if row["20日涨跌%"] <= 0 and row["60日涨跌%"] <= 0:
            continue
        levels = [("前20日最低收盘", row["前20日最低收盘"])]
        for key in ("MA20", "MA60"):
            if row[key] >= row[f"前一日{key}"]:
                levels.append((key, row[f"前一日{key}"]))
        nearby = [(label, price) for label, price in levels if 0 < price <= close <= price * 1.03]
        if not nearby:
            continue
        label, price = max(nearby, key=lambda level: level[1])
        gap = (close / price - 1) * 100
        candidates.append((row, label, price, gap))
    candidates.sort(key=lambda item: (
        -sum(item[0][f"{days}日涨跌%"] > 0 for days in (5, 20, 60)),
        item[3], -item[0]["1日涨跌%"], item[0]["代码"],
    ))
    return candidates[:limit]


def candidate_section(candidates, market, cutoff):
    notes = [
        "",
        "筛选条件：最新行情日收涨，20 日或 60 日涨幅为正，收盘距离支撑价 0% 至 3%。"
        "支撑取前 20 日最低收盘，或当日均线不低于前一日的 20、60 日均线。"
        "按 5、20、60 日上涨周期数、距支撑距离、单日涨幅依次排序，按排名展示。",
        "本筛选尚未回测，无法据此估计未来上涨概率。", "",
    ]
    lines = ["## 支撑位反弹候选", ""]
    if not candidates:
        return lines + ["本次行情没有满足全部条件的 ETF。"] + notes
    lines.extend([
        "| 排名 | ETF | 收盘 | 支撑位 | 高于支撑 | 当日涨跌 | 动量 | 买点观察 |",
        "| ---: | --- | ---: | ---: | ---: | ---: | --- | --- |",
    ])
    for rank, (row, label, price, gap) in enumerate(candidates, start=1):
        lines.append(
            f"| {rank} | {row['清单名称']} `{row['代码']}` | {row['收盘']} | "
            f"{price:.4f}（{label}） | {gap:.2f}% | {row['1日涨跌%']:+.2f}% | "
            f"{quote_text(row)} {momentum_text(row)} | {entry_signal(row, market, cutoff)} |"
        )
    return lines + ["", "后续若收盘跌破对应支撑价，该支撑条件失效。"] + notes


def indicators_section(rows):
    groups = {
        "收盘与涨跌幅": ("行情日期", "收盘", "1日涨跌%", "5日涨跌%", "20日涨跌%", "60日涨跌%"),
        "均线与支撑参考": ("MA5", "MA20", "MA60", "MA120", "MA250",
                          "前20日最低收盘", "前一日MA20", "前一日MA60"),
        "收盘区间位置": tuple(f"{days}日区间位置%" for days in WINDOWS if days >= 20),
        "相对区间最高收盘的跌幅": tuple(f"{days}日距收盘高点%" for days in WINDOWS if days >= 20),
        "行情覆盖": ("行情日期", "日线条数", "距查询截止日自然日"),
    }
    lines = ["", "## 技术指标明细", "",
             "区间位置以窗口内最低收盘为 0%、最高收盘为 100%。— 表示指标不可用。"]
    for label, columns in groups.items():
        lines.extend([
            "", f"### {label}", "",
            "| ETF | " + " | ".join(columns) + " |",
            "| --- |" + " ---: |" * len(columns),
        ])
        for row in rows:
            cells = []
            for key in columns:
                value = row[key]
                if value is None:
                    cells.append("—")
                elif key.endswith("%"):
                    cells.append(f"{value:+.2f}%" if "区间位置" not in key else f"{value:.2f}%")
                else:
                    cells.append(str(value))
            lines.append(f"| {row['清单名称']} `{row['代码']}` | " + " | ".join(cells) + " |")
    return lines


def intraday_prices(code, cutoff, *, require_cutoff=True, lookback_days=5, limit=320):
    import pandas as pd
    import requests

    symbol = ("sh" if code.startswith("5") else "sz") + code
    response = requests.get(
        "https://ifzq.gtimg.cn/appstock/app/kline/mkline",
        params={"param": f"{symbol},m5,,{limit}"}, timeout=12,
    )
    response.raise_for_status()
    payload = response.json()
    bars = (payload.get("data") or {}).get(symbol, {}).get("m5", [])
    frame = pd.DataFrame([(bar[0], *bar[2:6]) for bar in bars if len(bar) >= 6],
                         columns=["time", "close", "high", "low", "volume"])
    frame["time"] = pd.to_datetime(frame["time"], format="%Y%m%d%H%M", errors="coerce")
    for column in ("close", "high", "low", "volume"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame = frame.dropna(subset=["time", "close", "high", "low"])
    frame = frame.sort_values("time").drop_duplicates("time", keep="last")
    frame = frame[frame["close"].between(0, float("inf"), inclusive="neither")]
    frame["day"] = frame["time"].dt.date
    frame = frame[frame["day"] <= cutoff]
    if lookback_days is None:
        return frame
    days = frame["day"].drop_duplicates().tolist()[-lookback_days:]
    if len(days) < lookback_days or (require_cutoff and days[-1] != cutoff):
        raise ValueError("分钟接口未覆盖截止日及其前四个交易日")
    return frame[frame["day"].isin(days)]


def tencent_daily(code, *, adjusted, cutoff=None, with_volume=False, count=430):
    import pandas as pd
    import requests

    symbol = ("sh" if code.startswith(("5", "6")) else
              "bj" if code.startswith(("4", "8", "92")) else "sz") + code
    end = (cutoff + timedelta(days=1)).isoformat() if cutoff else ""
    response = requests.get(
        "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
        params={"param": f"{symbol},day,,{end},{count},{'qfq' if adjusted else ''}"}, timeout=10,
    )
    response.raise_for_status()
    data = (response.json().get("data") or {}).get(symbol) or {}
    # Tencent returns the ordinary day key for qfq requests when no adjustment applies.
    bars = (data.get("qfqday") if adjusted else None) or data.get("day")
    if not bars:
        raise ValueError("腾讯财经未返回所需日线")
    columns = ["日期", "开盘", "收盘", "最高", "最低"]
    if with_volume:
        columns.append("成交量")
    frame = pd.DataFrame([bar[:len(columns)] for bar in bars], columns=columns)
    frame["日期"] = pd.to_datetime(frame["日期"], errors="coerce")
    for column in columns[1:]:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame.dropna().drop_duplicates("日期", keep="last").sort_values("日期")


def price_adjustments(adjusted, raw):
    qfq = adjusted.set_index("日期")
    original = raw.set_index("日期")
    return qfq["收盘"] - original["收盘"]


def adjust_daily(frame, adjustments, cutoff):
    import pandas as pd

    frame = frame.copy()
    frame["日期"] = pd.to_datetime(frame["日期"], errors="coerce")
    frame = frame[frame["日期"].dt.date <= cutoff].copy()
    offsets = frame["日期"].map(adjustments)
    if offsets.isna().any():
        raise ValueError("部分日线缺少前复权数据")
    frame["收盘"] = pd.to_numeric(frame["收盘"], errors="coerce") + offsets
    return frame


def opening_reversal(bars, daily, cutoff, now):
    session = daily[daily["日期"].dt.date <= cutoff].tail(2)
    if len(session) < 2 or session["日期"].iloc[-1].date() != cutoff:
        return "待当日开盘行情"
    previous = session["收盘"].iloc[0]
    opening = session["开盘"].iloc[-1]
    if not 0 < previous < float("inf") or not 0 < opening < float("inf"):
        return "开盘行情不足"
    today = bars[bars["time"].dt.date == cutoff].tail(3)
    if len(today) < 3 or not today["time"].diff().iloc[1:].eq(timedelta(minutes=5)).all():
        return "待连续 5 分钟行情"
    stamp = today["time"].iloc[-1]
    if cutoff == now.date():
        minute = now.hour * 60 + now.minute
        expected = min(minute, 690) if minute < 785 else min(minute, 900)
        stamp_minute = stamp.hour * 60 + stamp.minute
        if stamp_minute < expected // 5 * 5 - 5:
            return f"分时行情滞后 · {stamp:%H:%M}"
    first, middle, latest = today["close"]
    gap = opening / previous - 1
    move = latest / opening - 1
    threshold = 0.0015
    if gap >= threshold and move <= -threshold and first >= middle >= latest:
        label = "高开低走"
    elif gap <= -threshold and move >= threshold and first <= middle <= latest:
        label = "低开高走"
    else:
        label = "未见反转"
    return f"{label} · {stamp:%H:%M} · 开盘 {gap:+.2%} · 较开盘 {move:+.2%}"


OPENING_REVERSAL_RULE = (
    "开盘相对前一交易日收盘偏离至少 0.15%，最新已收完的 5 分钟线较开盘反向偏离至少 0.15%，"
    "且最近三根连续 5 分钟线的收盘价同向变化时，标记为高开低走或低开高走。"
)


def intraday_analysis(code, cutoff, now, adjustments, daily, bars=None):
    import pandas as pd

    try:
        bar_attrs = dict(bars.attrs) if bars is not None else {}
        if bars is None:
            bars = intraday_prices(code, cutoff, require_cutoff=False, lookback_days=None, limit=720)
        bars = bars[bars["time"] <= now.replace(tzinfo=None)].copy()
        days = bars["time"].dt.normalize()
        offsets = days.map(adjustments)
        # Today's newest minute price is on the current price basis.
        offsets = offsets.mask(offsets.isna() & (days.dt.date == now.date()), 0)
        if offsets.isna().any():
            return (None, None), "分时复权数据不足"
        bars["close"] += offsets
        minutes = bars["time"].dt.hour * 60 + bars["time"].dt.minute
        sessions_mask = ((minutes > 570) & (minutes <= 690)) | ((minutes > 780) & (minutes <= 900))
        bars = bars[sessions_mask & (minutes % 5 == 0)]
        minutes = minutes.loc[bars.index]
        reversal = opening_reversal(bars, daily, cutoff, now)
        sessions = []
        for start, end in ((570, 690), (780, 900)):
            slots = bars.loc[minutes.gt(start) & minutes.le(end) & (minutes % 5 == 0)]
            sessions.append((start, slots.set_index("time")["close"]))
        signals = []
        for period in (30, 60):
            completed = []
            for start, slots in sessions:
                grouped = slots.resample(f"{period}min", closed="right", label="right",
                                         offset=f"{start % period}min")
                completed.append(grouped.last()[grouped.count() == period // 5])
            series = pd.concat(completed).sort_index() if completed else pd.Series(dtype=float)
            if len(series) < 35 and f"m{period}" in bar_attrs:
                fb = bar_attrs[f"m{period}"]
                if isinstance(fb, list):
                    fb = pd.Series([v for _, v in fb], index=pd.to_datetime([t for t, _ in fb]), dtype=float)
                if isinstance(fb, pd.Series) and not fb.empty:
                    fb = fb[fb.index <= now.replace(tzinfo=None)].sort_index()
                    if len(fb) > len(series):
                        series = fb
            signals.append(macd_cross(series))
        return tuple(signals), reversal
    except (ValueError, KeyError, OSError):
        return (None, None), "分时行情暂不可用"


def intraday_report_data(codes, rows, cutoff, now, adjustments, adjusted_daily, frames=None):
    daily = {row["代码"]: row["日线MACD交叉"] for row in rows}
    with ThreadPoolExecutor(max_workers=8) as executor:
        intraday = list(executor.map(
            lambda code: intraday_analysis(code, cutoff, now, adjustments[code], adjusted_daily[code],
                                            frames[code] if frames is not None else None)
            if code in adjustments else ((None, None), "前复权行情暂不可用"), codes,
        ))
    alerts = [(code, (daily.get(code), *signals)) for code, (signals, _) in zip(codes, intraday)]
    reversals = {code: reversal for code, (_, reversal) in zip(codes, intraday)}
    return alerts, reversals


def macd_alert_text(signal, *, daily=False, colored=False):
    if signal is None:
        return "数据不足或暂不可用"
    stamp, direction = signal
    if colored and direction in ("金叉", "死叉"):
        color = "#c81e1e" if direction == "金叉" else "#087443"
        direction = f'<strong style="color:{color}">{direction}</strong>'
    return f"{direction} · {stamp[:10] if daily else stamp}"


def macd_row_class(directions):
    crosses = set(directions) & {"金叉", "死叉"}
    if crosses == {"金叉", "死叉"}:
        return "macd-mixed"
    if crosses == {"金叉"}:
        return "macd-golden"
    if crosses == {"死叉"}:
        return "macd-death"
    return ""


def closing_volume(bars, cutoff, price):
    """Compare complete daily volumes only after the closing price is confirmed."""
    last = bars[-5:]
    if (len(last) != 5 or [b["day"] for b in last] != sorted({b["day"] for b in last})
            or last[-1]["day"] != str(cutoff) or abs(float(last[-1]["close"]) - price) > 0.0001):
        return None
    amounts = [float(b["volume"]) for b in last]
    if not all(0 < n < float("inf") for n in amounts):
        return None
    return (amounts[-1] / mean(amounts[:-1]), "15:00",
            (amounts[-2] / amounts[-3] - 1) * 100, (amounts[-1] / amounts[-2] - 1) * 100)


def volume_snapshot(code, row, cutoff, frame=None):
    value = minute_volume(code, row, cutoff, frame)
    now = datetime.now(CHINA_TIME)
    if value or cutoff > now.date() or (cutoff == now.date() and now.hour < 15):
        return value
    import requests
    try:
        symbol = ("sh" if code.startswith("5") else "sz") + code
        r = requests.get("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData",
                         params=dict(symbol=symbol, scale=240, ma="no", datalen=10), timeout=10)
        r.raise_for_status()
        return closing_volume([b for b in r.json() if b["day"] <= str(cutoff)], cutoff, row["收盘"])
    except (OSError, ValueError, TypeError, KeyError):
        return None


def minute_volume(code, row, cutoff, frame=None):
    """Compare completed five-minute bars with the same slots on the prior four days."""
    try:
        if frame is None:
            frame = intraday_prices(code, cutoff, require_cutoff=False)
        else:
            frame = frame[frame.day.isin(frame.day.unique()[-5:])]
        day = date.fromisoformat(row["行情日期"])
        if day != cutoff:
            return None
        stamp = row.get("盘中报价时间")
        end = (datetime.fromisoformat(stamp).replace(tzinfo=None) if stamp
               else datetime.combine(day, clock_time(15)))
        today = frame.loc[(frame["day"] == day) & (frame["time"] <= end)]
        prior = frame.loc[frame["day"] < day]
        if today.empty or prior["day"].nunique() != 4:
            return None
        slots = today["time"].dt.time.tolist()
        totals = []
        for _, group in prior.groupby("day", sort=True):
            matching = group.loc[group["time"].dt.time <= slots[-1]]
            if matching["time"].dt.time.tolist() != slots:
                return None
            totals.append(matching["volume"].sum(min_count=len(slots)))
        baseline = mean(totals)
        current = today["volume"].sum(min_count=len(slots))
        if not 0 <= current < float("inf") or not 0 < baseline < float("inf"):
            return None
        prior2, prior1 = totals[-2:]
        yesterday = (prior1 / prior2 - 1) * 100 if prior2 > 0 else None
        latest = (current / prior1 - 1) * 100 if prior1 > 0 else None
        return current / baseline, today["time"].iloc[-1].strftime("%H:%M"), yesterday, latest
    except Exception:
        return None


def volume_state(row, volume):
    if volume is None or row["1日涨跌%"] is None:
        return "量价待确认"
    ratio = volume[0]
    activity = "放量" if ratio >= 1.2 else "缩量" if ratio <= 0.8 else "平量"
    change = row["1日涨跌%"]
    direction = "上涨" if change > 0 else "下跌" if change < 0 else "持平"
    return activity + direction


def focus_list(rows, market, cutoff):
    if not rows:
        return []
    latest = max(row["行情日期"] for row in rows)
    current = [row for row in rows if row["行情日期"] == latest
               and row["距查询截止日自然日"] <= 7]
    supports = support_candidates(current, limit=None)
    listed = {row["代码"] for row, *_ in supports}
    focus = []
    for row, label, price, gap in supports:
        status = entry_signal(row, market, cutoff)
        confirmed = "买点观察" in status
        focus.append((row, f"{label}支撑 {price:.4f} 元，距支撑 +{gap:.2f}%。{status}",
                      confirmed))
    focus.sort(key=lambda item: not item[2])

    momentum_watch = []
    for row in current:
        if row["代码"] in listed or row["MACD柱"] is None or row["RSI14"] is None:
            continue
        reasons = []
        if row["MA20"] is not None and row["收盘"] >= row["MA20"]:
            reasons.append("价格不低于 MA20")
        if row["MACD柱"] > 0 and row["MACD柱"] > row["前一日MACD柱"]:
            reasons.append("MACD 正柱扩大")
        if 50 <= row["RSI14"] < 70:
            reasons.append("RSI(14) 处于 50 至 70 区间（上限不含）")
        momentum_watch.append((len(reasons), row, "、".join(reasons) or "三项动量与趋势条件均未达标"))
    momentum_watch.sort(key=lambda item: (-item[0], item[1]["代码"]))
    focus.extend((row, f"{reason}。等待支撑位信号。", False)
                 for _, row, reason in momentum_watch)
    return [(row, reason) for row, reason, _ in focus[:3]]


MACD_SORT_CONTROL = (
    '<label>交叉排序 <select id="macd-sort">'
    '<option value="default">默认顺序</option>'
    '<option value="golden">综合 · 金叉优先</option>'
    '<option value="death">综合 · 死叉优先</option>'
    '<option value="m30-golden">30 分钟 · 金叉优先</option>'
    '<option value="m30-death">30 分钟 · 死叉优先</option>'
    '<option value="m60-golden">60 分钟 · 金叉优先</option>'
    '<option value="m60-death">60 分钟 · 死叉优先</option>'
    '<option value="daily-golden">日线 · 金叉优先</option>'
    '<option value="daily-death">日线 · 死叉优先</option>'
    '</select></label>'
)
MACD_CROSS_HEADERS = ("30 分钟", "60 分钟", "日线")


def _factor_panel(filename):
    # Inline the shared renderer so saved HTML reports also work offline.
    def read(name):
        return Path(__file__).with_name(name).read_text(encoding="utf8")

    prefix = "duck" if filename == "duckhead_view.html" else "fac"
    return (read(filename)
            .replace("<!-- TABLE_FILTERS -->", read("factor_filters.html").replace("__PANEL__", prefix))
            .replace("/* TABLE_STYLE */", read("factor_table.css"))
            .replace("/* TABLE_RENDERER */", read("factor_table.js"))
            .replace("/* INDUSTRY_STYLE */", read("industry_view.css"))
            .replace("/* INDUSTRY_RENDERER */", read("industry_view.js"))
            .replace("/* CHIP_STYLE */", read("chip_view.css"))
            .replace("/* CHIP_RENDERER */", read("chip_view.js")))


def stock_view():
    return _factor_panel("factor_view.html")


def duckhead_view():
    return _factor_panel("duckhead_view.html")


def backtest_view():
    return Path(__file__).with_name("backtest_view.html").read_text(encoding="utf8")


def sector_view():
    return Path(__file__).with_name("sector_view.html").read_text(encoding="utf8")


DASHBOARD = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__PRODUCT__</title>
<style>
:root{color-scheme:dark;--bg:#0b1218;--panel:#131e27;--line:#273640;--text:#edf2f4;--muted:#a6b7c2;--accent:#81dfcf;--up:#ff9694;--down:#81dfad}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.55 "Segoe UI","Microsoft YaHei UI",sans-serif}
main{width:100%;margin:auto;padding:38px clamp(10px,2vw,48px) 64px}
.market-tabs{display:flex;gap:4px;width:fit-content;padding:4px;margin-bottom:24px;background:var(--panel);border:1px solid var(--line);border-radius:10px}
.market-tabs a{padding:6px 26px;border-radius:6px;text-decoration:none;color:var(--muted);font-weight:600}
.market-tabs a:hover{color:var(--text)}
.market-tabs a[aria-current]{background:var(--accent);color:var(--bg)}
header{display:flex;justify-content:space-between;align-items:end;gap:20px;padding:0 0 24px;border-bottom:1px solid var(--line)}
.refreshBar{display:flex;align-items:center;flex-wrap:wrap;gap:12px;margin-top:10px}
#refresh{background:var(--accent);color:var(--bg);border:0;border-radius:8px;padding:9px 16px;font:inherit;font-weight:600;cursor:pointer}
#refresh:disabled{opacity:.65;cursor:wait}
h1,h2,h3,p{margin:0} h1{font-size:clamp(30px,5vw,52px);letter-spacing:-.04em;line-height:1.15} h2{font-size:21px} h3{font-size:16px}
header p,small,.muted{color:var(--muted)} section{margin-top:28px} section>h2{margin-bottom:12px}
a{color:var(--accent);text-underline-offset:4px}
.grid{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:12px}
@media(max-width:1200px){.grid{grid-template-columns:repeat(3,minmax(0,1fr))}}
.tile,.sheet,details{background:var(--panel);border:1px solid var(--line);border-radius:12px}
.tile{padding:16px;min-width:0} .tile h3{margin-bottom:6px} .tile p+p{margin-top:5px}
.focus .tile{border-top:2px solid var(--tone)} .price{font-size:22px;font-variant-numeric:tabular-nums}
.focus h2{color:var(--tone)} .focus .price{display:flex;align-items:center;justify-content:space-between}
th[data-period] button::after{content:" ⇅";color:var(--muted)}
th[data-period][aria-sort=other] button::after{content:attr(data-order);color:var(--accent)}
#study th:not([aria-sort]) button::after{content:" ⇅";color:var(--muted)}
.up{color:var(--up)} .down{color:var(--down)}
.sheet{overflow:hidden}.toolbar{padding:14px 16px;display:flex;align-items:center;flex-wrap:wrap;gap:12px;border-bottom:1px solid var(--line)}
input,select,button{font:inherit;color:inherit;background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:7px 10px}
button{cursor:pointer} :focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.table-wrap{overflow:auto;max-height:70vh} table{width:100%;border-collapse:collapse;min-width:1080px;font-variant-numeric:tabular-nums}
th,td{padding:10px 12px;text-align:left;border-bottom:1px solid var(--line);vertical-align:middle;white-space:nowrap}
thead{position:sticky;top:0;z-index:1;background:#192832} th button{background:transparent;border:0;padding:2px}
th[aria-sort=ascending] button::after{content:" ↑"} th[aria-sort=descending] button::after{content:" ↓"}
th[data-key=reversal] button::after{content:" ⇅";color:var(--muted)}
th[data-key=reversal][aria-sort=descending] button::after{content:" · 低开高走优先";color:var(--accent)}
th[data-key=reversal][aria-sort=ascending] button::after{content:" · 高开低走优先";color:var(--accent)}
th[data-key^=div] button::after{content:" ⇅";color:var(--muted)}
th[data-key^=div][aria-sort=descending] button::after{content:" · 底优先";color:var(--accent)}
th[data-key^=div][aria-sort=ascending] button::after{content:" · 顶优先";color:var(--accent)}
td:first-child{position:sticky;left:0;background:var(--panel);min-width:190px} tr:hover td,tr:target td{background:#1b2d36}
.macd-golden{--macd-row-bg:#f8cccc}
.macd-death{--macd-row-bg:#c9ecd7}
.macd-mixed{--macd-row-bg:#fae6a4}
#etf-rows :is(.macd-golden,.macd-death,.macd-mixed) td{background:var(--macd-row-bg);color:#202a32}
#etf-rows :is(.macd-golden,.macd-death,.macd-mixed){--muted:#43515c;--accent:#0b5464;--up:#9e1f23;--down:#075735}
th:first-child{position:sticky;left:0;background:#192832;z-index:2} small{display:block;font-size:12px}
.rsi{display:flex;align-items:center;gap:7px} meter{width:48px;height:8px}
details{padding:12px 16px;margin-top:16px} details p{margin-top:8px} summary{cursor:pointer}
.model{white-space:pre-wrap} .note{margin-top:12px}
@media(max-width:760px){header{display:block}header p{margin-top:7px}.grid{grid-template-columns:1fr}main{padding-top:22px}}
</style>
</head>
<body>
<main>
<nav class="market-tabs" aria-label="切换市场">
<a href="#etf" aria-current="page">ETF</a>
<a href="#stocks">Tushare因子</a>
<a href="#duckhead">我的因子</a>
<a href="#sectors">板块追踪</a>
<a href="#backtest">回测</a>
</nav>
__STOCK_VIEW__
__DUCKHEAD_VIEW__
__SECTOR_VIEW__
__BACKTEST_VIEW__
<div id="etf-view">
<header><h1>__PRODUCT__</h1><div><p>__DATE__ · __COUNT__ 只取得技术数据</p>
<div class="refreshBar"><button id="refresh" type="button">↻ 刷新行情</button>
<small role="status" id="refreshStatus">报告生成于 __UPDATED__</small></div></div></header>
__FOCUS__
__STUDY__
<section><h2>ETF 技术对比</h2>
<div class="sheet">
<div class="toolbar">
<label>搜索 <input id="query" type="search" placeholder="ETF 名称或代码"></label>
<label>量价 <select id="pattern"><option value="">全部</option>__PATTERNS__</select></label>
__MACD_SORT__
<span class="muted" id="status" aria-live="polite"></span>
</div>
<p class="toolbar">__REVERSAL_SUMMARY__</p>
<div class="table-wrap" tabindex="0" aria-label="ETF 技术对比数据"><table>
<thead><tr>__HEADERS__</tr></thead><tbody id="etf-rows">__ROWS__</tbody>
</table></div>
</div>
<p class="note muted">30 日价位以最近 30 个交易日的前复权收盘价为区间，最低价为 0%，最高价为 100%。价格涨跌相对前一交易日收盘。量比为同一 ETF 的当日累计成交量 ÷ 前四个交易日同期均量，使用腾讯财经已结束的 5 分钟 K 线。≥ 1.20 为放量，≤ 0.80 为缩量。</p>
<details><summary>指标与市场口径</summary>
<p>背离按已收完的 K 线计算。比较相隔 4 至 40 根的相邻同类收盘价拐点，左右各两根确认。价格低点下降而 MACD DIF 抬高为底背离，高点抬高而 DIF 下降为顶背离。确认起保留 5 根，新的信号覆盖旧信号。时间为最近已完成的 K 线。</p>
<p>__REVERSAL_RULE__</p>
<p>ETF 历史价格使用前复权。30 和 60 分钟 MACD 使用腾讯财经同日复权价差调整分时收盘价。RSI 使用 14 日 Wilder 平滑。融资余额为交易所 T+1 日频数据：「融资余额变动」列显示较前一交易日变动%及净增减额；「融资余额 / 占比」列显示融资余额占基金流通规模比（融资余额 ÷ (基金份额 × 当日收盘价)）及总融资余额。</p>
</details>
__MODEL__
</section>
</div>
</main>
<script>
function showMarket() {
  const hash = location.hash;
  const active = hash === '#stocks' ? '#stocks' : hash === '#duckhead' ? '#duckhead' : hash === '#sectors' ? '#sectors' : hash === '#backtest' ? '#backtest' : '#etf';
  document.getElementById('stocks-view').hidden = active !== '#stocks';
  const duck = document.getElementById('duckhead-view');
  if (duck) duck.hidden = active !== '#duckhead';
  const sec = document.getElementById('sectors-view');
  if (sec) sec.hidden = active !== '#sectors';
  const bt = document.getElementById('backtest-view');
  if (bt) bt.hidden = active !== '#backtest';
  document.getElementById('etf-view').hidden = active !== '#etf';
  for (const link of document.querySelectorAll('.market-tabs a')) {
    if (link.hash === active) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
}
window.addEventListener('hashchange', showMarket);
showMarket();
const query = document.querySelector('#query');
const pattern = document.querySelector('#pattern');
const status = document.querySelector('#status');
const body = document.querySelector('#etf-rows');
const rows = [...body.rows];
const initialRows = [...rows];
const macdSort = document.querySelector('#macd-sort');
const headers = [...document.querySelectorAll('th[data-key]')];
const periods = [...document.querySelectorAll('th[data-period]')];
function clearPeriods() {
  for (const col of periods) col.removeAttribute('aria-sort');
}
for (const col of periods) {
  col.querySelector('button').onclick = () => {
    const key = col.dataset.period;
    macdSort.value = key + (macdSort.value === key + '-golden' ? '-death' : '-golden');
    macdSort.dispatchEvent(new Event('change'));
  };
}
function filter() {
  const term = query.value.trim().toLowerCase();
  let visible = 0;
  for (const row of rows) {
    row.hidden = !row.dataset.search.toLowerCase().includes(term)
      || (pattern.value && pattern.value !== row.dataset.pattern);
    if (!row.hidden) visible++;
  }
  status.textContent = '显示 ' + visible + ' / ' + rows.length + ' 只';
}
query.addEventListener('input', filter);
pattern.addEventListener('change', filter);
for (const header of headers) {
  header.querySelector('button').addEventListener('click', () => {
    macdSort.value = 'default';
    clearPeriods();
    const ascending = header.getAttribute('aria-sort') === 'descending';
    for (const other of headers) other.removeAttribute('aria-sort');
    header.setAttribute('aria-sort', ascending ? 'ascending' : 'descending');
    const key = header.dataset.key;
    rows.sort((left, right) => {
      const a = left.dataset[key], b = right.dataset[key];
      if (!a || !b) return Number(!a) - Number(!b);
      return (Number(a) - Number(b)) * (ascending ? 1 : -1);
    });
    for (const row of rows) body.append(row);
  });
}
for (const link of document.querySelectorAll('.focus a')) {
  link.addEventListener('click', () => { query.value = ''; pattern.value = ''; filter(); });
}
filter();
const macdOrder = {
  golden: ['macd-golden', 'macd-mixed', 'macd-death'],
  death: ['macd-death', 'macd-mixed', 'macd-golden'],
};
macdSort.addEventListener('change', () => {
  for (const header of headers) header.removeAttribute('aria-sort');
  const order = macdOrder[macdSort.value];
  const sorted = [...initialRows];
  clearPeriods();
  const [key, target] = macdSort.value.split('-');
  const active = periods.find(col => col.dataset.period === key);
  if (active) {
    active.setAttribute('aria-sort', 'other');
    active.querySelector('button').dataset.order = target === 'golden' ? ' · 金叉优先' : ' · 死叉优先';
    const rank = row => {
      const signal = row.dataset[key];
      return !signal ? 3 : signal === target ? 0 : signal === 'none' ? 2 : 1;
    };
    sorted.sort((a,b) => rank(a) - rank(b));
  } else if (order) {
    const rank = row => {
      const index = order.findIndex(tone => row.classList.contains(tone));
      return index < 0 ? order.length : index;
    };
    sorted.sort((left, right) => rank(left) - rank(right));
  }
  rows.splice(0, rows.length, ...sorted);
  for (const row of rows) body.append(row);
});
const studyTable = document.querySelector('#study table');
if (studyTable) {
  const studyHeaders = [...studyTable.tHead.rows[0].cells];
  const studyBody = studyTable.tBodies[0];
  for (const [index, header] of studyHeaders.entries()) {
    const numeric = index >= 3;
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = header.textContent.trim();
    header.scope = 'col';
    header.replaceChildren(button);
    button.onclick = () => {
      const current = header.getAttribute('aria-sort');
      const ascending = current ? current === 'descending' : !numeric;
      for (const other of studyHeaders) other.removeAttribute('aria-sort');
      header.setAttribute('aria-sort', ascending ? 'ascending' : 'descending');
      const sorted = [...studyBody.rows].sort((left, right) => {
        const a = left.cells[index].textContent.trim();
        const b = right.cells[index].textContent.trim();
        if (!numeric) return a.localeCompare(b, 'zh-CN', {numeric: true}) * (ascending ? 1 : -1);
        const x = Number.parseFloat(a), y = Number.parseFloat(b);
        if (!Number.isFinite(x) || !Number.isFinite(y)) {
          return Number(!Number.isFinite(x)) - Number(!Number.isFinite(y));
        }
        return (x - y) * (ascending ? 1 : -1);
      });
      for (const row of sorted) studyBody.append(row);
    };
  }
}
const refreshButton = document.getElementById('refresh');
const refreshStatus = document.getElementById('refreshStatus');
if (location.origin === 'http://127.0.0.1:18751') {
  const label = refreshStatus.textContent;
  const saved = JSON.parse(sessionStorage.getItem('etfView') || 'null');
  if (saved) {
    sessionStorage.removeItem('etfView');
    query.value = saved.query;
    pattern.value = saved.pattern;
    const col = headers.find(h => h.dataset.key === saved.key);
    if (col) {
      col.querySelector('button').click();
      if (saved.asc) col.querySelector('button').click();
    } else {
      macdSort.value = saved.macd;
      macdSort.dispatchEvent(new Event('change'));
    }
    filter();
    window.scrollTo(0, saved.y);
  }
  window.addEventListener('beforeunload', () => {
    const col = headers.find(h => h.hasAttribute('aria-sort'));
    sessionStorage.setItem('etfView', JSON.stringify({query:query.value, pattern:pattern.value,
      key:col?.dataset.key, asc:col?.getAttribute('aria-sort')==='ascending', macd:macdSort.value,y:scrollY}));
  });
  async function checkReport() {
    try {
      const response = await fetch('/status', {cache:'no-store'});
      if (!response.ok) throw new Error();
      const [state, version] = (await response.text()).split(' ');
      if (version !== '__VERSION__') return location.reload();
      refreshButton.disabled = state === 'busy';
      refreshStatus.textContent = label + ' · ' + (state === 'busy' ? '正在更新…' :
        state === 'error' ? '刷新失败，已保留上次数据' : '交易时段每分钟更新');
    } catch {
      refreshStatus.textContent = label + ' · 已断开，请重新运行 ETF.cmd';
    }
  }
  checkReport();
  setInterval(checkReport, 5000);
}
refreshButton.onclick = async () => {
  refreshButton.disabled = true;
  refreshStatus.textContent = '正在获取行情并计算指标，请稍候…';
  try {
    const response = await fetch('http://127.0.0.1:18751/refresh', {
      method:'POST', headers:{'X-ETF-Refresh':'1'}
    });
    if (response.ok) {
      location.reload();
      return;
    }
    refreshStatus.textContent = response.status === 409 ? '正在刷新，请稍后重试' : '行情更新失败，已保留原报告，请稍后重试';
  } catch {
    refreshStatus.textContent = '请双击同目录的 ETF.cmd 启动看板后再刷新';
  }
  refreshButton.disabled = false;
};
</script>
__CANDLES__
</body></html>
"""


def signed_change(value):
    if value is None:
        return "—"
    tone = "up" if value > 0 else "down" if value < 0 else ""
    return f'<span class="{tone}">{value:+.2f}%</span>'


def macd_dashboard_cells(signals):
    daily, half_hour, hour = signals
    tones = {"金叉": "up", "死叉": "down"}
    return "".join(
        f'<td title="{escape(signal[0])}">'
        f'<span class="{tones.get(signal[1], "")}">{escape(signal[1])}</span></td>'
        if signal else '<td class="muted">暂无数据</td>'
        for signal in (half_hour, hour, daily)
    )


def format_rzye(value, *, signed=False):
    if value is None:
        return "—"
    sign = "+" if signed and value > 0 else "-" if value < 0 else ""
    magnitude = abs(value)
    if magnitude >= 1e8:
        return f"{sign}{magnitude / 1e8:.2f}亿"
    return f"{sign}{magnitude / 1e4:.0f}万"


def margin_dashboard_cells(info):
    if not info:
        empty = '<td class="muted" title="未获取到该基金的融资明细">暂无数据</td>'
        return empty + empty, None, None
    change = info.get("change_pct")
    change_amt = info.get("change_amt")
    rzye = format_rzye(info.get("rzye"))
    ratio = info.get("ratio_pct")
    date_str = info.get("date", "")
    if len(date_str) == 8:
        date_str = f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:]}"
    title = f' title="两融日期 {escape(date_str)}"' if date_str else ""
    amt_sub = f'<small>{escape(format_rzye(change_amt, signed=True))}</small>' if change_amt is not None else ""
    change_cell = f'<td{title}>{signed_change(change)}{amt_sub}</td>'
    ratio_text = f"{ratio:.2f}%" if ratio is not None else "—"
    ratio_cell = f'<td{title}>{ratio_text}<small>总额 {escape(rzye)}</small></td>'
    return change_cell + ratio_cell, change, ratio


def dashboard_row(code, row, volume, signals, reversal, divergences=None, margin=None):
    name = escape(WATCHLIST[code])
    baidu_url = f"https://finance.baidu.com/etf/ab-{code}"
    state = volume_state(row, volume) if row else "量价待确认"
    attrs = {"search": f"{code} {WATCHLIST[code]}", "pattern": state}
    margin_cells, margin_chg, margin_ratio = margin_dashboard_cells(margin)
    if margin_chg is not None:
        attrs["marginchg"] = margin_chg
    if margin_ratio is not None:
        attrs["marginratio"] = margin_ratio
    div_cells = ""
    if divergences is not None:
        for key, (value, stamp) in zip(("div30","div60","divday"), divergences):
            attrs[key] = value
            title, color = {1:("底背离","up"), -1:("顶背离","down"), 0:("无背离","muted"),
                            None:("—","muted")}[value]
            div_cells += f'<td><span class="{color}">{title}</span><small>{escape(stamp)}</small></td>'
    for key, signal in zip(("daily", "m30", "m60"), signals):
        if signal:
            attrs[key] = {"金叉": "golden", "死叉": "death"}.get(signal[1], "none")
    if row:
        price = row["收盘"]
        change = row["1日涨跌%"]
        ma = row["MA20"]
        relative = (price / ma - 1) * 100 if ma else None
        rsi = row["RSI14"]
        ratio, time_label, yesterday, latest = volume or (None, None, None, None)
        position = row.get("30日区间位置%")
        position_cell = f"{position:.2f}%" if position is not None else "—"
        attrs.update(change=change, ratio=ratio, voltrend=latest, rsi=rsi, relative=relative, position=position)
        date_label = row.get("盘中报价时间") or row["行情日期"]
        volume_cell = f'{ratio:.2f}×<small>{time_label} · {state}</small>' if volume else "—"
        trend_cell = (f'今较昨 {signed_change(latest)}<small>昨较前日 {signed_change(yesterday)}</small>'
                      if volume else "—")
        rsi_cell = (f'<div class="rsi">{rsi:.1f}<meter min="0" max="100" low="30" high="70" value="{rsi:.2f}"></meter></div>'
                    if rsi is not None else "—")
        proximity = f'{ma:.4f}<small>{signed_change(relative)} 距 MA20</small>' if ma else "—"
        cells = (f'<td>{price:.4f}<small>{escape(date_label)}</small></td><td>{position_cell}</td>'
                 f'<td>{signed_change(change)}</td>'
                 f'<td>{volume_cell}</td><td>{trend_cell}</td>{margin_cells}{macd_dashboard_cells(signals)}'
                 f'{div_cells}<td>{rsi_cell}</td><td>{proximity}</td>')
    else:
        cells = ('<td colspan="5" class="muted">行情暂不可用</td>'
                 + margin_cells + macd_dashboard_cells(signals) + div_cells + '<td colspan="2" class="muted">—</td>')
    label, _, evidence = reversal.partition(" · ")
    attrs["reversal"] = {"低开高走": 1, "未见反转": 0, "高开低走": -1}.get(label)
    cells += f'<td>{escape(label)}<small>{escape(evidence)}</small></td>'
    data_attributes = " ".join(f'data-{key}="{escape(str(value))}"'
                               for key, value in attrs.items() if value is not None)
    tone = macd_row_class(signal[1] for signal in signals if signal)
    return (f'<tr id="etf-{code}" class="{tone}" {data_attributes}><td><strong>'
            f'<a href="{baidu_url}" target="_blank" rel="noopener">{name}</a></strong>'
            f'<small>{code}</small></td>{cells}</tr>')


def ranking_cards(rows, cutoff, volumes):
    focus = []
    for sign, tone, title in ((1, "up", "涨幅前五"), (-1, "down", "跌幅前五")):
        eligible = [r for r in rows if r["行情日期"] == str(cutoff) and (r["1日涨跌%"] or 0) * sign > 0]
        leaders = sorted(eligible, key=lambda r: -sign * r["1日涨跌%"])[:5]
        focus.append(f'<section class="focus" style="--tone:var(--{tone})"><h2>{title}</h2><div class="grid">')
        for rank, row in enumerate(leaders, 1):
            code = row["代码"]
            timestamp = row.get("盘中报价时间") or row["行情日期"]
            focus.append(
                f'<article class="tile"><h3>{rank}. <a href="#etf-{code}">{escape(row["清单名称"])} · {code}</a></h3>'
                f'<p class="price">{signed_change(row["1日涨跌%"])} <span>{row["收盘"]:.4f} 元</span></p>'
                f'<small>{escape(timestamp)} · {volume_state(row, volumes.get(code))}</small></article>'
            )
        if not leaders:
            focus.append('<p class="muted">暂无符合条件的当日行情</p>')
        focus.append('</div></section>')
    return focus


def write_html_report(path, codes, rows, cutoff, model_lines, market, macd_alerts, reversals, summary, frames=None, daily=None, margins=None, volumes=None):
    by_code = {row["代码"]: row for row in rows}
    if volumes is None:
        with ThreadPoolExecutor(max_workers=8) as executor:
            tasks = {code: executor.submit(volume_snapshot, code, row, cutoff, frames[code] if frames is not None else None) for code, row in by_code.items()}
            volumes = {code: task.result() for code, task in tasks.items()}

    focus = ranking_cards(rows, cutoff, volumes)
    order = codes
    by_signal = dict(macd_alerts)
    divs = {}
    extra = ()
    if frames is not None:
        from divergence import dashboard_signals
        now = datetime.now(CHINA_TIME)
        extra = (("30 分钟背离","div30"),("60 分钟背离","div60"),("日线背离","divday"))
        for code in codes:
            divs[code] = (dashboard_signals(daily[code], frames[code], now)
                          if code in frames else [(None,"数据不足")]*3)
    margins = margins or {}
    table = "".join(dashboard_row(code, by_code.get(code), volumes.get(code),
                                  by_signal.get(code, (None, None, None)), reversals[code], divs.get(code), margins.get(code)) for code in order)
    patterns = sorted({volume_state(row, volumes[code]) for code, row in by_code.items()} | {"量价待确认"})
    fields = (("ETF", None), ("价格 / 行情时间", None), ("30 日价位", "position"), ("涨跌幅", "change"),
              ("同期量比 / 量价", "ratio"), ("3 日同期量能", "voltrend"),
              ("融资余额变动", "marginchg"), ("融资余额 / 占比", "marginratio"),
              *((label, None) for label in MACD_CROSS_HEADERS), *extra, ("RSI(14)", "rsi"),
              ("MA20 / 乖离", "relative"), ("盘中走势", "reversal"))
    periods = dict(zip(MACD_CROSS_HEADERS, ("m30", "m60", "daily")))
    headers = "".join(f'<th scope="col" data-period="{periods[label]}"><button type="button" title="点击切换金叉优先或死叉优先">{label}</button></th>'
                      if label in periods else f'<th scope="col" data-key="{key}"><button type="button">{label}</button></th>'
                      if key else f'<th scope="col">{label}</th>' for label, key in fields)
    model = ('<details><summary>OpenAI 解读</summary><p class="model">'
             + escape("\n".join(model_lines).strip()) + "</p></details>") if model_lines else ""
    document = (DASHBOARD.replace("__PRODUCT__", escape(PRODUCT_NAME))
                .replace("__DATE__", str(cutoff)).replace("__COUNT__", str(len(rows)))
                .replace("__UPDATED__", datetime.now(CHINA_TIME).strftime("%m-%d %H:%M:%S"))
                .replace("__FOCUS__", "".join(focus) or "<p>暂无足够数据。</p>")
                .replace("__MACD_SORT__", MACD_SORT_CONTROL).replace("__HEADERS__", headers)
                .replace("__REVERSAL_SUMMARY__", escape(summary))
                .replace("__REVERSAL_RULE__", escape(OPENING_REVERSAL_RULE))
                .replace("__PATTERNS__", "".join(f"<option>{pattern}</option>" for pattern in patterns))
                .replace("__ROWS__", table).replace("__MODEL__", model))
    path.parent.mkdir(parents=True, exist_ok=True)
    if frames is not None:
        document = document.replace("腾讯财经同日复权价差调整", "复权因子调整")
        import etf_history
        try:
            document = etf_history.enrich(document, cutoff)
        except FileNotFoundError:
            document = document.replace("__STUDY__", "").replace("__CANDLES__", "")
    else:
        document = document.replace("__STUDY__", "").replace("__CANDLES__", "")
    document = (document.replace("__STOCK_VIEW__", stock_view())
                .replace("__DUCKHEAD_VIEW__", duckhead_view())
                .replace("__SECTOR_VIEW__", sector_view())
                .replace("__BACKTEST_VIEW__", backtest_view()))
    path.write_text(document, encoding="utf-8")


def fetch(code, cutoff, source, adjustments):
    import akshare as ak
    import requests

    start = cutoff - timedelta(days=550)
    if source == "sina":
        prefix = "sh" if code.startswith("5") else "sz"
        frame = ak.fund_etf_hist_sina(symbol=prefix + code)
        frame = frame.rename(columns={"date": "日期", "close": "收盘"})
        return metrics(adjust_daily(frame[frame["日期"].astype(str) >= str(start)], adjustments, cutoff),
                       cutoff)

    for attempt in range(2):
        try:
            frame = ak.fund_etf_hist_em(
                symbol=code, period="daily", start_date=start.strftime("%Y%m%d"),
                end_date=cutoff.strftime("%Y%m%d"), adjust="qfq",
            )
            return metrics(frame, cutoff)
        except requests.RequestException:
            if attempt:
                raise
            time.sleep(1)


class TushareInvalidToken(ValueError):
    pass


def tushare_metrics(result, ts_code, cutoff, adjustments, quote=None):
    import pandas as pd

    if result.isError:
        if any(block.type == "text" and "[40101]" in block.text for block in result.content):
            raise TushareInvalidToken("Tushare 拒绝了当前 TUSHARE_TOKEN（40101）。请核对令牌并在当前终端重新设置。")
        raise ValueError("Tushare MCP 拒绝行情查询，请检查令牌权限或请求额度")
    records = []
    for block in result.content:
        if block.type == "text":
            data = json.loads(block.text)
            if not isinstance(data, list):
                raise ValueError("Tushare MCP 返回了非日线数据")
            records.extend(data)
    frame = pd.DataFrame.from_records(records, columns=["ts_code", "trade_date", "close"])
    frame = frame.loc[frame["ts_code"] == ts_code, ["trade_date", "close"]]
    frame["trade_date"] = pd.to_datetime(
        frame["trade_date"].astype(str), format="%Y%m%d", errors="coerce",
    )
    frame = frame.rename(columns={"trade_date": "日期", "close": "收盘"})
    return metrics(adjust_daily(frame, adjustments, cutoff), cutoff, quote)


def etf_ts_code(code):
    return code + (".SH" if code.startswith("5") else ".SZ")


async def fetch_etf_quotes(session, codes, cutoff):
    result = await session.call_tool("rt_etf_min", {
        "ts_code": ",".join(etf_ts_code(code) for code in codes), "freq": "1MIN",
    })
    if result.isError:
        raise ValueError("Tushare 实时分钟查询失败，请检查 ETF分钟RT 权限")
    quotes = {}
    for block in result.content:
        if block.type != "text":
            continue
        for item in json.loads(block.text):
            try:
                stamp = datetime.fromisoformat(str(item["time"]))
                stamp = stamp.astimezone(CHINA_TIME) if stamp.tzinfo else stamp.replace(tzinfo=CHINA_TIME)
                quote = valid_quote(stamp, item["close"], cutoff)
                code = item["ts_code"]
            except (KeyError, TypeError, ValueError):
                continue
            if code not in quotes or stamp > quotes[code][0]:
                quotes[code] = quote
    return quotes


async def fetch_tushare(codes, cutoff, token, adjustments, *, realtime=False, history_cache=None):
    from httpx import AsyncClient
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    # HTTP diagnostics can include the query string, which contains the token.
    logging.getLogger("httpx").disabled = True
    logging.getLogger("mcp.client.streamable_http").disabled = True
    url = "https://api.tushare.pro/mcp/?" + urlencode({"token": token})
    start = cutoff - timedelta(days=550)
    results = {}
    async with AsyncClient(timeout=30, follow_redirects=False) as client:
        async with streamable_http_client(url, http_client=client) as (read, write, _):
            async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=35)) as session:
                await session.initialize()
                history = {}
                for code in codes:
                    print(f"获取 {code} {WATCHLIST[code]}", flush=True)
                    ts_code = etf_ts_code(code)
                    if history_cache is not None and code in history_cache:
                        history[code] = history_cache[code]
                        continue
                    try:
                        result = await session.call_tool("fund_daily", {
                            "ts_code": ts_code,
                            "start_date": start.strftime("%Y%m%d"),
                            "end_date": cutoff.strftime("%Y%m%d"),
                            "fields": ["ts_code", "trade_date", "close"],
                        })
                        if realtime and not result.isError:
                            history[code] = result
                            if history_cache is not None:
                                history_cache[code] = result
                        else:
                            results[code] = tushare_metrics(result, ts_code, cutoff, adjustments[code])
                    except TushareInvalidToken as error:
                        return results, str(error)
                    except Exception as error:
                        results[code] = (
                            str(error) if type(error) is ValueError and
                            str(error).startswith(("Tushare MCP", "行情源", "无有效日线"))
                            else f"Tushare MCP 行情查询失败（{type(error).__name__}）"
                        )
                if realtime and history:
                    try:
                        quotes = await fetch_etf_quotes(session, history, cutoff)
                    except Exception:
                        quotes = {}
                        logging.warning("ETF 实时分钟查询失败，请检查接口连通性和 ETF分钟RT 权限。")
                    missing = [code for code in history if etf_ts_code(code) not in quotes]
                    def fallback(code):
                        try:
                            bars = intraday_prices(code, cutoff)
                            now = datetime.now(CHINA_TIME).replace(tzinfo=None)
                            bar = bars[bars["time"] <= now].iloc[-1]
                            stamp = bar["time"].to_pydatetime().replace(tzinfo=CHINA_TIME)
                            return valid_quote(stamp, bar["close"], cutoff)
                        except Exception:
                            return None

                    with ThreadPoolExecutor(max_workers=6) as executor:
                        fallback_quotes = dict(zip(missing, executor.map(fallback, missing)))
                    for code, result in history.items():
                        ts_code = etf_ts_code(code)
                        quote = quotes.get(ts_code) or fallback_quotes.get(code)
                        if quote is None:
                            results[code] = "当天分时报价暂不可用"
                            continue
                        try:
                            results[code] = tushare_metrics(result, ts_code, cutoff, adjustments[code], quote)
                            results[code]["盘中报价来源"] = ("Tushare 1 分钟" if ts_code in quotes
                                                          else "腾讯财经 5 分钟")
                        except (TypeError, ValueError, KeyError):
                            results[code] = "无法合并日线与实时分钟报价"
    return results, None


def interpret(client, model, rows):
    response = client.responses.create(
        model=model,
        store=False,
        instructions=(
            "用简体中文写场内ETF技术分析。保留每个代码，逐只给出价格位置、短中期走势、"
            "对应指标依据及下一步观察条件。区间位置是近N个交易日收盘价在最低和最高收盘价"
            "之间的位置，0%最低、100%最高。距高点是相对最高收盘价的百分比。"
            "null 表示指标不可用。注意不同ETF的行情日期可能不同，日期有明显滞后时明确提示。"
            "若有候选排名，解释对应的支撑依据、距离和失效条件，不另行排名或推测上涨概率。"
            "只使用所给数据。避免补造行情、估值、新闻、资金流、预测收益或交易建议。"
        ),
        input=json.dumps(rows, ensure_ascii=False, allow_nan=False),
        max_output_tokens=4500,
    )
    if response.status != "completed" or not response.output_text.strip():
        raise RuntimeError(f"模型未返回完整文本（状态：{response.status}）")
    missing = [row["代码"] for row in rows if row["代码"] not in response.output_text]
    if missing:
        raise RuntimeError("模型输出遗漏代码 " + "、".join(missing))
    return response.output_text.strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codes", nargs="+", choices=tuple(WATCHLIST), metavar="代码",
                        help="只分析指定代码，默认分析名单中的全部 ETF")
    parser.add_argument("--as-of", type=date.fromisoformat, metavar="YYYY-MM-DD",
                        help="行情截止日，默认北京时间当天")
    parser.add_argument("--model", default=os.getenv("OPENAI_MODEL", "gpt-5-mini"))
    parser.add_argument("--source", choices=tuple(SOURCE_LABELS),
                        help="ETF 日线均为前复权，已配置令牌时默认 Tushare MCP")
    parser.add_argument("--no-ai", action="store_true", help="只生成指标报告")
    parser.add_argument("--require-current", action="store_true",
                        help="看板刷新时仅接受当日完整行情")
    parser.add_argument("--output", type=Path, default=Path("etf_report.md"))
    parser.add_argument("--html", type=Path, metavar="路径", help="同时生成 ETF 技术对比 HTML 看板")
    parser.add_argument("--realtime", action="store_true",
                        help="用当日最新 1 分钟报价暂估日线指标（需 ETF分钟RT 权限）")
    parser.add_argument("--watch", action="store_true",
                        help="交易时段每分钟更新并提示 MACD 交叉，午休和收盘后补查，Ctrl+C 停止")
    args = parser.parse_args()
    if args.watch:
        args.realtime = True
        args.no_ai = True
    if args.source is None:
        import market_mcp
        args.source = "mcp" if market_mcp.configured() else ("tushare" if args.realtime else "tencent")
    if args.source in ("mcp","sxdata"):
        if args.source == "sxdata" and (args.as_of or args.watch):
            parser.error("SXData 实时模式请通过 ETF.cmd 启动")
        args.realtime = not args.as_of
        if args.source == "sxdata":
            args.no_ai = True
    elif args.realtime and (args.source != "tushare" or args.as_of):
        parser.error("--realtime 需要 Tushare 数据源及默认的当天日期")
    if args.html and args.output.resolve() == args.html.resolve():
        parser.error("--html 和 --output 必须使用不同的文件")
    if args.watch and args.source == "mcp":
        return watch(args, parser)
    if args.watch:
        try:
            import mcp
        except ImportError:
            parser.exit(1, "监控需要 MCP SDK。请先运行 python -m pip install mcp。\n")
        return watch(args, parser)
    return run_report(args, parser)


def in_trading_session(now):
    return now.weekday() < 5 and (
        clock_time(9, 30) <= now.time() < clock_time(11, 30)
        or clock_time(13) <= now.time() < clock_time(15)
    )


def watch(args, parser):
    history_cache = {}
    alerted = set()
    trading_day = None
    was_open = None
    last_check = None
    print("监控已启动。北京时间工作日交易时段每分钟刷新，午休和收盘后补查 MACD，Ctrl+C 停止。",
          flush=True)
    try:
        while True:
            now = datetime.now(CHINA_TIME)
            if now.date() != trading_day:
                trading_day = now.date()
                history_cache.clear()
                alerted.clear()
                last_check = None
            market_open = in_trading_session(now)
            lunch_check = now.weekday() < 5 and now.hour == 11 and 31 <= now.minute < 36
            close_check = now.weekday() < 5 and now.hour == 15 and now.minute < 20
            check = (15, now.minute // 5) if close_check else (11, 31) if lunch_check else None
            if market_open or (check is not None and check != last_check):
                last_check = check
                print(f"\n[{now:%Y-%m-%d %H:%M:%S}] 更新技术机会", flush=True)
                if close_check:
                    closing_args = argparse.Namespace(**vars(args))
                    closing_args.realtime = False
                    run_report(closing_args, parser, alerted=alerted)
                else:
                    run_report(args, parser, history_cache=history_cache, alerted=alerted)
            elif was_open is not False:
                print("当前处于休市时段，等待下一个交易时段。", flush=True)
            was_open = market_open
            time.sleep(60 - time.time() % 60)
    except KeyboardInterrupt:
        print("\n监控已停止。", flush=True)
        return 0


def run_report(args, parser, *, history_cache=None, alerted=None):
    cutoff = args.as_of or datetime.now(CHINA_TIME).date()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    source_label = SOURCE_LABELS[args.source]
    codes = tuple(dict.fromkeys(args.codes or WATCHLIST))

    def load_adjustments(code):
        adjusted = tencent_daily(code, adjusted=True, cutoff=args.as_of)
        raw = tencent_daily(code, adjusted=False, cutoff=args.as_of)
        return adjusted, price_adjustments(adjusted, raw)

    frames = None
    margins = {}
    if args.source in ("mcp","sxdata"):
        import sxfeed
        adjusted_daily, frames, quotes = sxfeed.snapshot(cutoff, codes)
        adjustments = {c: dict.fromkeys(b.time.dt.normalize(), 0.) for c,b in frames.items()}
        try:
            margins = sxfeed.margin_summary(cutoff, codes)
        except Exception as error:
            logging.warning("融资余额获取失败（%s）", type(error).__name__)
    else:
        with ThreadPoolExecutor(max_workers=8) as executor:
            tasks = {code: executor.submit(load_adjustments, code) for code in codes}
            adjusted_daily, adjustments, adjustment_errors = {}, {}, {}
            for code, task in tasks.items():
                try:
                    adjusted_daily[code], adjustments[code] = task.result()
                except (ValueError, KeyError, OSError) as error:
                    adjustment_errors[code] = f"前复权行情暂不可用（{type(error).__name__}）"
    tushare = {}
    if args.source == "tushare":
        try:
            local_token = TUSHARE_TOKEN_FILE.read_text(encoding="utf-8-sig").strip()
        except FileNotFoundError:
            local_token = ""
        except OSError:
            parser.exit(1, "无法读取项目配置 .tushare-token。\n")
        token = local_token or os.getenv("TUSHARE_TOKEN", "").strip()
        if not token:
            parser.error("请在项目 .tushare-token 中配置令牌，或设置 TUSHARE_TOKEN 环境变量")
        try:
            tushare, auth_error = asyncio.run(fetch_tushare(
                tuple(code for code in codes if code in adjustments), cutoff, token, adjustments,
                realtime=args.realtime, history_cache=history_cache,
            ))
            if auth_error:
                parser.exit(1, auth_error + "\n")
        except ImportError:
            parser.exit(1, "请先安装 MCP SDK：python -m pip install mcp==1.30.0\n")
        except Exception as error:
            if args.watch:
                print(f"Tushare MCP 本轮连接失败（{type(error).__name__}），下一轮重试。", flush=True)
                return 1
            parser.exit(1, f"Tushare MCP 连接失败（{type(error).__name__}）。请检查网络和令牌。\n")

    rows, failures = [], []
    for code in codes:
        try:
            if args.source == "tushare":
                if code not in adjustments:
                    raise ValueError(adjustment_errors[code])
                result = tushare[code]
                if isinstance(result, str):
                    raise ValueError(result)
            elif args.source in ("mcp","sxdata"):
                result = metrics(adjusted_daily[code], cutoff, quotes.get(code))
                if args.require_current and code not in quotes and result["行情日期"] != str(cutoff):
                    result["1日涨跌%"] = None
            elif args.source == "tencent":
                if code not in adjusted_daily:
                    raise ValueError(adjustment_errors[code])
                result = metrics(adjusted_daily[code], cutoff)
            else:
                print(f"获取 {code} {WATCHLIST[code]}", flush=True)
                if args.source == "sina" and code not in adjustments:
                    raise ValueError(adjustment_errors[code])
                result = fetch(code, cutoff, args.source, adjustments.get(code))
            rows.append({"代码": code, "清单名称": WATCHLIST[code],
                         "行情口径": source_label, **result})
        except Exception as error:
            failures.append(f"- {code} {WATCHLIST[code]}：{error}")

    if args.require_current and (not rows or failures or any(
            row["行情日期"] != str(cutoff) or row["1日涨跌%"] is None
            for row in rows)):
        print("当日行情尚未齐全，保留上一份报告", flush=True)
        return 2

    if rows and not args.as_of:
        # Use one observed trading date across rankings, volume and intraday signals (incl. holidays/closed hours).
        cutoff = date.fromisoformat(max(row["行情日期"] for row in rows))

    macd_alerts, reversals = intraday_report_data(
        codes, rows, cutoff, datetime.now(CHINA_TIME), adjustments, adjusted_daily, frames,
    )
    reversal_counts = {
        label: sum(value.startswith(label) for value in reversals.values())
        for label in ("高开低走", "低开高走", "未见反转")
    }
    summary = ("自选 ETF · " + " · ".join(f"{label} {count} 只" for label, count in reversal_counts.items())
               + f" · 缺少盘中走势 {len(codes) - sum(reversal_counts.values())} 只")
    if frames is not None:
        covered = {code for code, frame in frames.items()
                   if not frame.empty and (frame["day"] == cutoff).any()}
        missing = "、".join(c for c in codes if c not in covered)
        summary = f"{source_label} · 当日分钟行情 {len(covered)}/{len(codes)}" + (f" · 仅日线 {missing}" if missing else "") + " · " + summary
    print(summary, flush=True)
    if args.watch and args.realtime:
        now = datetime.now(CHINA_TIME)
        fresh_after = (now - timedelta(minutes=3)).isoformat(sep=" ", timespec="seconds")
        stale = [row for row in rows if row.get("盘中报价时间", "") < fresh_after]
        failures.extend(f'- {row["代码"]} {row["清单名称"]} 近 3 分钟无报价' for row in stale)
        rows = [row for row in rows if row.get("盘中报价时间", "") >= fresh_after]
    report = [
        f"# {PRODUCT_NAME} · 场内 ETF 日线报告 · {cutoff}", "",
        f"数据来源 **{source_label}** · 行情成功 **{len(rows)}/{len(codes)} 只**", "",
    ]
    for days in (1, 20):
        returns = [row[f"{days}日涨跌%"] for row in rows if row[f"{days}日涨跌%"] is not None]
        if returns:
            report.append(f"- {'当日' if days == 1 else '近 20 个交易日'}，"
                          f"{sum(r > 0 for r in returns)} 只上涨、{sum(r < 0 for r in returns)} 只下跌、"
                          f"{returns.count(0)} 只持平（共 {len(returns)} 只可比较）。")
    report.append("")
    report.extend(["## 盘中走势", "", summary, "", OPENING_REVERSAL_RULE, "",
                   "| ETF | 盘中判断 |", "| --- | --- |"])
    report.extend(f"| {WATCHLIST[code]} `{code}` | {reversal} |" for code, reversal in reversals.items())
    report.append("")
    report.extend([
        "## MACD 金叉 / 死叉", "",
        "按前复权收盘价计算 MACD (12,26,9)。每个周期检查最新一根已结束 K 线，时间为北京时间。", "",
        ("30 和 60 分钟采用复权因子调整。" if frames is not None else "30 和 60 分钟收盘价采用腾讯财经同日复权价差调整。"), "",
        "| ETF | 日线 | 30 分钟 | 60 分钟 |", "| --- | --- | --- | --- |",
    ])
    for code, signals in macd_alerts:
        cells = [macd_alert_text(signal, daily=index == 0, colored=True)
                 for index, signal in enumerate(signals)]
        report.append(f"| {WATCHLIST[code]} `{code}` | " + " | ".join(cells) + " |")
        for period, signal in zip(("日线", "30 分钟", "60 分钟"), signals):
            if signal is None or signal[1] == "无交叉":
                continue
            stamp, direction = signal
            event = (code, period, stamp)
            if alerted is not None:
                if stamp[:10] != cutoff.isoformat() or event in alerted:
                    continue
                alerted.add(event)
            print(f"MACD 提示 · {code} {WATCHLIST[code]} · {period} {direction} · "
                  f"{stamp[:10] if period == '日线' else stamp}", flush=True)
    report.append("")
    candidates = support_candidates(rows, limit=None if args.watch else 3)
    try:
        market = fetch_market(cutoff, realtime=args.realtime)
    except Exception as error:
        logging.warning("800005 日线获取失败（%s）", type(error).__name__)
        market = None
    if args.watch and args.realtime and market and market.get("盘中报价时间", "") < fresh_after:
        market = None
    report.extend([
        f"## [东方财富 A股平均股价 800005]({MARKET_URL})", "", market_text(market), "",
        "买点观察要求支撑位候选的 MACD 正柱走强、50 ≤ RSI(14) < 70，"
        "且同日 800005 收盘 ≥ MA20。规则尚未回测。", "",
    ])
    report.extend(candidate_section(candidates, market, cutoff))
    if args.realtime:
        picks = {row["代码"] for row, *_ in candidates}
        report.extend(["## 盘中反馈（分钟 K 线收盘价）", "", market_text(market), ""])
        print(market_text(market), flush=True)
        opportunities = 0
        for row in rows:
            signal = (entry_signal(row, market, cutoff) if row["代码"] in picks
                      else "未列入支撑位候选")
            feedback = f'{row["代码"]} {row["清单名称"]} · {quote_text(row)} · {momentum_text(row)} · {signal}'
            if not args.watch or signal.startswith("盘中暂估：买点观察"):
                print(feedback, flush=True)
            if signal.startswith("盘中暂估：买点观察"):
                opportunities += 1
            report.append(f"- {feedback}")
        if args.watch and not opportunities:
            print("本轮暂无可确认的盘中技术机会。", flush=True)
        for failure in failures:
            print(failure, flush=True)
        report.append("")
    if failures:
        report.extend(["", "## 行情获取失败", "", *failures])
    model_failed = False
    model_start = len(report)
    if rows and not args.no_ai:
        report.extend(["", f"## OpenAI 解读（{args.model}）", ""])
        try:
            api_key = OPENAI_KEY_FILE.read_text(encoding="utf-8-sig").strip()
        except FileNotFoundError:
            api_key = ""
        except OSError:
            api_key = ""
            report.append("无法读取项目配置 .openai-key。")
        api_key = api_key or os.getenv("OPENAI_API_KEY", "").strip()
        if not api_key:
            report.append("请配置项目 .openai-key 或 OPENAI_API_KEY，本次只生成技术指标。")
            model_failed = True
        else:
            from openai import OpenAI, OpenAIError

            with OpenAI(api_key=api_key, timeout=90) as client:
                candidate_details = {
                    row["代码"]: {"候选排名": rank, "支撑依据": label,
                                  "支撑价": price, "距支撑%": round(gap, 2)}
                    for rank, (row, label, price, gap) in enumerate(candidates, start=1)
                }
                for start in range(0, len(rows), 8):
                    batch = [
                        {**row, **candidate_details.get(row["代码"], {})}
                        for row in rows[start:start + 8]
                    ]
                    try:
                        report.extend([interpret(client, args.model, batch), ""])
                    except (OpenAIError, RuntimeError) as error:
                        if getattr(error, "code", None) in {"credit_balance_exhausted", "insufficient_quota"}:
                            report.append("OpenAI API 余额或额度不足。请检查 API 项目的账单或额度后重试。")
                            model_failed = True
                            break
                        codes = "、".join(row["代码"] for row in batch)
                        report.extend([f"- {codes}：模型解读失败（{type(error).__name__}）", ""])
                        model_failed = True

    model_lines = report[model_start + 3:] if len(report) > model_start else []
    if rows:
        report.extend(indicators_section(rows))
    args.output.write_text("\n".join(report) + "\n", encoding="utf-8")
    print(f"报告：{args.output.resolve()}。行情成功 {len(rows)} 只，失败 {len(failures)} 只。")
    if args.html:
        if args.source == "tencent" and rows:
            try:
                from public_margin import margin_summary
                margins = margin_summary(cutoff, tuple(WATCHLIST))
            except Exception as error:
                logging.warning("公开融资明细暂不可用（%s）", type(error).__name__)
        write_html_report(args.html, codes, rows, cutoff, model_lines, market, macd_alerts, reversals, summary, frames, adjusted_daily, margins)
        print(f"HTML：{args.html.resolve()}。")
    return 1 if failures or model_failed or (args.realtime and frames is None and market is None) else 0


if __name__ == "__main__":
    raise SystemExit(main())
