import sxfeed as s
from divergence import divergence
import pandas as pd
import numpy as np

folder=s.CACHE/'20261224'
daily={c:s.read(folder,c,'fund_daily').set_index('trade_date').sort_index() for c in s.e.WATCHLIST}
calendar=sorted(set().union(*(set(d.index) for d in daily.values())))
nextday=dict(zip(calendar,calendar[1:]))
samples=[]
for c,d in daily.items():
    if not (folder/f'{c}-m30.json').exists():continue
    f=s.read(folder,c,'fund_adj').set_index('trade_date').adj_factor.sort_index()
    p=d.close*f.reindex(d.index)/f.iloc[-1]
    x=pd.DataFrame({'代码':c,'日线':divergence(p),'量比':d.vol/d.vol.shift().rolling(4).mean(),'次日涨幅':100*(p.shift(-1)/p-1)})
    b=s.read(folder,c,'m30').drop_duplicates('trade_time').sort_values('trade_time')
    b['date']=b.trade_time.str[:10].str.replace('-','',regex=False)
    b['slot']=b.trade_time.str[11:16].map({v:i for i,v in enumerate(['10:00','10:30','11:00','11:30','13:30','14:00','14:30','15:00'])})
    b['price']=b.close*b.date.map(f)/f.iloc[-1]
    b=b.dropna(subset=['slot','price'])
    complete=b.groupby('date').slot.nunique()==8
    for period in (30,60):
        size=period//30
        g=b.groupby(['date',b.slot//size]).price.agg(['last','count'])
        prices=g.loc[g['count']==size,'last']
        z=divergence(prices)
        x[str(period)+'分钟']=z.xs(8//size-1,level=1)
    valid=(d.index.to_series().shift(-1)==d.index.map(nextday))&complete.reindex(d.index,fill_value=False)
    samples.append(x.loc[valid].dropna())
df=pd.concat(samples).sort_index()
dates=df.index.unique()
print('coverage',df['代码'].nunique(),len(df),len(dates),dates[0],dates[-1])
df['同日差']=df['次日涨幅']-df.groupby(level=0)['次日涨幅'].transform('mean')
out=[]
for title,part in [('全部',df),('前段',df[df.index<'20260728']),('后100日',df[df.index>='20260728'])]:
    for small in [False,True]:
        base=part[part['量比']<=.8] if small else part
        for level in ['基准','30分钟','60分钟','日线']:
            g=base if level=='基准' else base[base[level]==1]
            y=g['次日涨幅']
            out.append([title,'缩量' if small else '不限',level,len(g),g.index.nunique(),(y>0).sum(),100*(y>0).mean(),y.mean(),y.median(),g['同日差'].mean()])
table=pd.DataFrame(out,columns=['时段','量能','底背离周期','次数','交易日数','上涨次数','上涨率%','平均涨幅%','中位数%','同日差百分点']).round(3)
print(table.to_string(index=False))
if df['代码'].nunique()==51:
    table.to_csv(folder/'divergence_periods.csv',index=False,encoding='utf-8-sig')
    df.to_csv(folder/'divergence_events.csv',encoding='utf-8-sig')
