from pathlib import Path
import pandas as pd
import numpy as np
import sxfeed as s
from divergence import divergence


def run(folder):
    samples=[]
    calendar=sorted(set().union(*(set(s.read(folder,c,"fund_daily").trade_date) for c in s.e.WATCHLIST)))
    next_day=dict(zip(calendar,calendar[1:]))
    for c in s.e.WATCHLIST:
        d=s.read(folder,c,"fund_daily").set_index("trade_date").sort_index()
        f=s.read(folder,c,"fund_adj").set_index("trade_date").adj_factor
        close=d.close*f.reindex(d.index)/f.sort_index().iloc[-1]
        ma5=close.rolling(5).mean()
        ma20=close.rolling(20).mean()
        vol=d.vol/d.vol.shift().rolling(4).mean()
        bottom=divergence(close)==1
        x=pd.DataFrame({
            "全部":True,
            "站上MA5":(close>ma5)&(close.shift()<=ma5.shift()),
            "MA5上穿MA20":(ma5>ma20)&(ma5.shift()<=ma20.shift()),
            "多头排列":(close>ma5)&(ma5>ma20),
            "低于MA20超5%":close<ma20*.95,
            "缩量":vol<=.8,
            "放量":vol>=1.2,
            "放量站上MA5":(vol>=1.2)&(close>ma5)&(close.shift()<=ma5.shift()),
            "缩量回调":(vol<=.8)&(close<close.shift())&(close>ma20),
            "日线底背离":bottom,
            "底背离且缩量":bottom&(vol<=.8),
            "底背离且高于MA5":bottom&(close>ma5),
            "底背离且低于MA5":bottom&(close<ma5),
            "日线顶背离":divergence(close)==-1,
            "次日%":(close.shift(-1)/close-1)*100,
            "代码":c})
        valid=d.index.to_series().shift(-1)==d.index.map(next_day)
        samples.append(x.iloc[40:].loc[valid.iloc[40:]])
    df=pd.concat(samples).dropna().sort_index()
    dates=df.index.unique()
    split=dates[-100]
    df["同期差"]=df["次日%"]-df.groupby(level=0)["次日%"].transform("mean")
    print(dates[0],split,dates[-1],len(dates),len(df))
    results=[]
    rng=np.random.default_rng(51)
    blocks=(rng.integers(0,100,(5000,20,1))+np.arange(5))%100
    for key in df.columns[:-3]:
        out=[key]
        for part in [df[df.index<split],df[df.index>=split]]:
            g=part[part[key]]
            y=g["次日%"]
            spread=g.groupby(level=0)["同期差"].mean()
            out.extend([len(g),len(spread),y.mean(),(y>0).mean()*100,spread.mean()])
        grouped=g.groupby(level=0)["次日%"].agg(["sum","count"]).reindex(dates[-100:],fill_value=0)
        resampled=grouped.to_numpy()[blocks].sum(axis=(1,2))
        out.extend(np.percentile(resampled[:,0]/resampled[:,1],[2.5,97.5]))
        results.append(out)
    columns=["条件"]+[p+k for p in ["前段","后100日"] for k in ["样本","信号日","次日均值%","上涨率%","同日平均差(百分点)"]]
    table=pd.DataFrame(results,columns=columns+["后段均值区间下界%","后段均值区间上界%"]).round(3)
    table.to_csv(folder/"rules.csv",index=False,encoding="utf-8-sig")
    print(table.to_string(index=False))
if __name__=="__main__":
    run(s.CACHE/"20261224")
