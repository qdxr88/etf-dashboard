import pandas as pd
import numpy as np
from pathlib import Path
folder=Path('.tushare-cache/20261224')
df=pd.read_csv(folder/'divergence_events.csv',index_col=0)
rng=np.random.default_rng(2026)
dates=df.index.unique()
idx=((rng.integers(0,len(dates),(4000,70,1))+np.arange(5))%len(dates)).reshape(4000,-1)[:,:len(dates)]
for small in (False,True):
    g=df[df['量比']<=.8] if small else df
    stats={}
    for key in ('30分钟','60分钟','日线'):
        a=g[g[key]==1]
        y=a['次日涨幅']
        totals=pd.DataFrame({'up':(y>0).astype(int),'ret':y,'n':1}).groupby(level=0).sum().reindex(dates,fill_value=0)
        v=totals.to_numpy()[idx].sum(axis=1)
        stats[key]=v[:,:2]/v[:,2,None]*[100,1]
        print(small,key,'interval',np.percentile(stats[key],[2.5,97.5],axis=0).round(3).tolist())
    for k,l in [('30分钟','60分钟'),('30分钟','日线'),('60分钟','日线')]:
        print(k,l,np.percentile(stats[k]-stats[l],[2.5,97.5],axis=0).round(3).tolist())
