import pandas as p
f='.sx-cache/20261224/'
m=p.read_csv(f+'market_volume.csv',index_col=0)
df=p.read_csv(f+'divergence_events.csv',index_col=0)
x=m.loc[df.index.unique()]
print(x.groupby(x.index>=20260728)['两市成交额亿元'].mean())
a=df.join(m[['状态']])
for k in ['全部','30分钟','60分钟','日线']:
 b=a if k=='全部' else a[(a[k]==1)&(a['量比']<=.8)]
 g=b[b.index<20260728]
 h=b[b.index>=20260728]
 print(k,g['次日涨幅'].mean(),(g.groupby('状态')['次日涨幅'].mean()*h['状态'].value_counts(normalize=True)).sum(),h['次日涨幅'].mean())
