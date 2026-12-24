import sxfeed as s
import pandas as pd
folder=s.CACHE/'20261224'
p=folder/'market_early.csv'
if not p.exists():
    s.api('daily_info',start_date='20250523',end_date='20250805').to_csv(p,index=False,encoding='utf-8-sig')
raw=pd.concat([pd.read_csv(p),pd.read_csv(folder/'market_daily_info.csv')]).drop_duplicates(['trade_date','ts_code'])
a=raw.pivot(index='trade_date',columns='ts_code',values='amount')
print(a[['SH_MARKET','SZ_MARKET']].describe())
print((a.SH_MARKET-a.SH_A-a.SH_STAR-a.SH_B).describe(),(a.SZ_MARKET-a.SZ_MAIN-a.SZ_GEM).describe())
m=a[['SH_MARKET','SZ_MARKET']].copy()
m['两市成交额亿元']=m.SH_MARKET+m.SZ_MARKET
v=m['两市成交额亿元']
m['前20日均额']=v.shift(1).rolling(20).mean()
m['量比']=v/m['前20日均额']
m['状态']=pd.cut(m['量比'],[0,.8,1.2,float('inf')],labels=['缩量','平量','放量'])
df=pd.read_csv(folder/'divergence_events.csv',index_col=0)
print(m.tail(3),df.columns)
assert df.index.isin(m['量比'].dropna().index).all()
m.to_csv(folder/'market_volume.csv',encoding='utf-8-sig')
df=df.join(m[['状态']])
out=[]
for reg,g in df.groupby('状态',observed=True):
 for key in ['基准','30分钟','60分钟','日线']:
    q=g if key=='基准' else g[(g[key]==1)&(g['量比']<=.8)]
    y=q['次日涨幅']
    out.append([reg,key,len(y),q.index.nunique(),(y>0).mean()*100,y.mean()])
r=pd.DataFrame(out,columns=['大盘','ETF缩量+底背离','样本','天数','上涨率%','次日均值%'])
print(r.round(3).to_string(index=False))
r.to_csv(folder/'market_regimes.csv',index=False,encoding='utf-8-sig')
print(m.loc[df.index.unique()].groupby(lambda t:t>=20260728)['状态'].value_counts())
