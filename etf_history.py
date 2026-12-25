"""Completed sessions only. Raw prices for charts, adjusted prices for returns."""
import json
from pathlib import Path
import pandas as pd
import sxfeed as feed
import etf_analysis as e

FULL_SAMPLE_NOTE = ('全样本包含回测区间内所有有次日收盘结果的 ETF × 交易日记录。'
                    '交叉列的全部表示汇总时不限 MACD 信号，量能列可再按成交量分组。')


def crosses(close):
    dif, dea = e.macd_lines(close)
    delta = dif - dea
    signal = pd.Series('无交叉', index=close.index)
    signal[(delta.shift() <= 0) & (delta > 0)] = '金叉'
    signal[(delta.shift() >= 0) & (delta < 0)] = '死叉'
    signal.iloc[:34] = '不足'
    return signal


def instrument(folder, code, days):
    d = feed.read(folder, code, 'fund_daily').set_index('trade_date').sort_index()
    f = feed.read(folder, code, 'fund_adj').set_index('trade_date').adj_factor.sort_index()
    d = d.loc[:days[-1]].copy()
    adj = f.reindex(d.index) / f.loc[days[-1]]
    close = d.close * adj
    d['日线'] = crosses(close)
    b = feed.read(folder, code, 'stk_mins')
    if (folder / f'{code}-early.json').exists():
        b = pd.concat([b, feed.read(folder, code, 'early')])
    b = b.drop_duplicates('trade_time').sort_values('trade_time')
    b['date'] = b.trade_time.str[:10].str.replace('-', '', regex=False)
    b = b[b.date <= days[-1]].copy()
    b['price'] = b.close * b.date.map(f) / f.loc[days[-1]]
    clock = pd.to_datetime(b.trade_time)
    minute = clock.dt.hour * 60 + clock.dt.minute
    elapsed = minute - 570 - (minute > 780) * 90
    for period in (30,60):
        # Only the final completed bar at 15:00, matching the live table.
        bars = b.groupby(['date',(elapsed-1)//period]).price.agg(['last','count'])
        bars = bars[bars['count'] == period//5]
        sig = crosses(bars['last'])
        d[f'{period}分钟'] = sig[sig.index.get_level_values(1)==240//period-1].droplevel(1)
    d['量比'] = d.vol / d.vol.shift().rolling(4).mean()
    d['量能'] = d['量比'].map(lambda x:'放量' if x>=1.2 else '缩量' if x<=0.8 else '平量')
    d['名称'] = e.WATCHLIST[code]
    d = d.reindex(days)
    for key, field in [('次日开盘','open'),('次日最高','high'),('次日最低','low'),('次日收盘','close')]:
        d[key+'%'] = ((d[field]*adj.reindex(days)).shift(-1)/close.reindex(days)-1)*100
    return d.reset_index(names='日期')


def build(folder):
    all_days = set()
    for c in e.WATCHLIST:
        all_days.update(feed.read(folder,c,'fund_daily').trade_date)
    days = sorted(x for x in all_days if x < folder.name)[-30:]
    df = pd.concat([instrument(folder,c,days) for c in e.WATCHLIST], ignore_index=True)
    df = df.rename(columns={'ts_code':'代码','open':'开盘','high':'最高','low':'最低','close':'收盘','vol':'成交量(手)'})
    valid = (df['最低']>0)&(df['最低']<=df[['开盘','收盘']].min(axis=1))&(df['最高']>=df[['开盘','收盘']].max(axis=1))
    df = df[valid].copy()
    df.to_csv(folder/'ohlc30.csv',index=False,encoding='utf-8-sig',float_format='%.6f')
    events = df.dropna(subset=['次日收盘%'])
    stats = []
    def add(period,signal,volume,part):
        n = len(part)
        if not n:
            return
        stats.append([period,signal,volume,n,part['日期'].nunique(),(part['次日收盘%']>0).mean()*100,
                      *[part['次日'+x+'%'].mean() for x in ('开盘','最高','最低','收盘')],part['次日收盘%'].median()])
    def groups(period,signal,part):
        add(period,signal,'全部',part)
        for label in ('放量','平量','缩量'):
            add(period,signal,label,part[part['量能']==label])
    groups('全样本','全部',events)
    for period in ('日线','30分钟','60分钟'):
        for signal in ('金叉','死叉','无交叉'):
            groups(period,signal,events[events[period]==signal])
    result = pd.DataFrame(stats,columns=['周期','交叉','量能','样本数','信号日数','上涨率%','平均开盘%','平均最高%','平均最低%','平均收盘%','收盘中位数%'])
    result.to_csv(folder/'backtest.csv',index=False,encoding='utf-8-sig',float_format='%.4f')
    headline = f'{days[0]} — {days[-1]} · {len(df)} 条日线 · {len(events)} 个次日样本'
    note = ('按收盘时最新一根完整 K 线判断 MACD（12、26、9）交叉。量比为当日总成交量除以前四个交易日均量，'
            '≥1.2 为放量，≤0.8 为缩量。次日开、高、低、收均相对信号日收盘计算，按复权因子调整。'
            '末日无次日结果，不计入统计。每只 ETF 每日等权，同日样本可能相关，结果仅描述历史表现，不代表可交易收益。')
    table = result.to_html(index=False,border=0,float_format=lambda x:f'{x:.2f}%')
    panel = f'<details id="study"><summary>次日回测 · {headline}</summary><p>{note}</p><div class="table-wrap">{table}</div></details>'
    (folder/'study.html').write_text(panel,encoding='utf8')
    return panel


def enrich(document,day):
    folder = feed.CACHE / day.strftime('%Y%m%d')
    study = folder/'study.html'
    if not study.exists():
        build(folder)
    df = pd.read_csv(folder/'ohlc30.csv',dtype={'日期':str})
    records = {key[:6]:part.tail(10)[['日期','开盘','最高','最低','收盘']].values.tolist()
               for key,part in df.groupby('代码')}
    widget = Path(__file__).with_name('candles.html').read_text(encoding='utf-8-sig')
    panel = study.read_text(encoding='utf8').replace('<p>', f'<p>{FULL_SAMPLE_NOTE}', 1)
    return document.replace('__STUDY__',panel).replace(
        '__CANDLES__',widget.replace('__DATA__',json.dumps(records,allow_nan=False)))


if __name__ == '__main__':
    build(feed.CACHE / e.datetime.now(e.CHINA_TIME).strftime('%Y%m%d'))
