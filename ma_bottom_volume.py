import sxfeed as s
import pandas as pd
from divergence import divergence
folder=s.CACHE/'20261224'
daily={c:s.read(folder,c,'fund_daily').set_index('trade_date').sort_index() for c in s.e.WATCHLIST}
calendar=sorted(set.union(*(set(d.index) for d in daily.values())))
nextday=dict(zip(calendar,calendar[1:]))
rows=[]
for c,d in daily.items():
    f=s.read(folder,c,'fund_adj').set_index('trade_date').adj_factor.sort_index()
    p=d.close*f.reindex(d.index)/f.iloc[-1]
    small=d.vol<=.8*d.vol.shift().rolling(4).mean()
    bottom=divergence(p)==1
    flags={'全部':p>0,'缩量':small,'底背离':bottom,'缩量+底背离':small&bottom}
    for n in (5,10,20,30,60,120,250):
        ma=p.rolling(n).mean()
        flags[f'高于MA{n}']=small&bottom&(p>ma)
        flags[f'突破MA{n}']=flags[f'高于MA{n}']&(p.shift()<=ma.shift())
    x=pd.DataFrame(flags)
    x['收益']=(p.shift(-1)/p-1)*100
    valid=p.index.to_series().shift(-1)==p.index.map(nextday)
    rows.append(x.loc[valid & (p.index>=p.index[40])])
a=pd.concat(rows).sort_index()
split=a.index.unique()[-100]
out=[]
for k in a.columns[:-1]:
    line=[k]
    for b in [a[a.index<split],a[a.index>=split],a]:
        y=b.loc[b[k],'收益']
        line.extend([len(y),y.index.nunique(),(y>0).sum(),(y>0).mean()*100,y.mean()])
    out.append(line)
res=pd.DataFrame(out,columns=['条件']+[t+v for t in ['前段','后100日','全部'] for v in ['次数','日期数','上涨次数','上涨率%','均涨幅%']]).round(3)
res.to_csv(folder/'ma_bottom_volume.csv',encoding='utf-8-sig',index=False)
print(res.to_string(index=False,header=False))
