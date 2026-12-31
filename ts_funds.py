"""Tushare MCP daily cash-flow and volume data for the four stock screens."""
import json
from pathlib import Path
from datetime import datetime, timedelta
import requests
from statistics import mean
from concurrent.futures import ThreadPoolExecutor

ROOT=Path(__file__).resolve().parent
CACHE=ROOT/'.tushare-cache'/'tushare_funds'
KEYS=('buy1','main1','buy3','main3')
FIELDS=['ts_code','trade_date','net_mf_amount']+[f'buy_{k}_amount' for k in ('sm','md','lg','elg')]+['sell_lg_amount','sell_elg_amount']


import market_mcp


class Client(market_mcp.Client):
    def get(self,name,fields,day='',force=False,**params):
        path=CACHE/(name+'_'+day+'.json')
        if not force and path.exists():return json.loads(path.read_bytes())
        if day:params['trade_date']=day
        rows=self.records(name,fields=fields,**params)
        if not rows:return {}
        data={r['ts_code'][:6]:r for r in rows if r['ts_code'].endswith(('.SH','.SZ'))}
        if len(data)<4900 or (day and any(r['trade_date']!=day for r in data.values())):
            raise ValueError('Tushare '+name+' 数据不完整')
        CACHE.mkdir(exist_ok=True,parents=True)
        tmp=path.with_suffix('.tmp')
        tmp.write_text(json.dumps(data,ensure_ascii=False),encoding='utf8')
        tmp.replace(path)
        return data


def download(today,force=False):
    client=Client()
    days=[]
    bars=[]
    for i in range(32):
        day=(today-timedelta(days=i))
        if day.weekday()>4:continue
        key=day.strftime('%Y%m%d')
        data=client.get('daily',['ts_code','trade_date','open','high','low','close','pre_close','vol','amount'],key,force and i==0)
        if not data:continue
        days.append(key)
        bars.append(data)
        if len(days)==11:break
    if len(days)<11:raise ValueError('日线不足')
    names=client.get('stock_basic',['ts_code','name','industry'],force=force,list_status='L')
    basic=client.get('daily_basic',['ts_code','trade_date','circ_mv','total_mv','turnover_rate'],days[0],force)
    flows=[client.get('moneyflow',FIELDS,key,force and key==days[0]) for key in days[:3]]
    if not basic or not all(flows):raise ValueError('资金流或市值尚未发布')
    return days,bars,names,basic,flows

def funds(flows):
    result={}
    for code in flows[0]:
        seq=[f[code] for f in flows if code in f]
        def parts(r):
            buy=sum(r['buy_'+k+'_amount'] for k in ('sm','md','lg','elg'))
            main=sum(r['buy_'+k+'_amount']-r['sell_'+k+'_amount'] for k in ('lg','elg'))
            return buy,main,r['net_mf_amount']
        vals=list(map(parts,seq))
        result[code]={'sessions':len(vals)}
        for j,k in enumerate(('buy','main','active')):
            result[code][k+'1']=round(vals[0][j]/10000,6)
            result[code][k+'3']=round(sum(v[j] for v in vals)/10000,6)
    return result


def trend(history):
    if len(history)<8 or not all(b and b.get('vol') and b.get('amount') for b in history[:8]):
        return dict(volume_ok=False,volume_note='量能数据不足')
    v=[b['vol'] for b in history]
    a=[b['amount'] for b in history]
    ratio=mean(v[:3])/mean(v[3:8])
    money=mean(a[:3])/mean(a[3:8])
    peak=max(v[i]/mean(v[i+1:i+6]) for i in range(3))
    ok=1.05<=ratio<=1.8 and 1.05<=money<=1.8 and peak<2 and sum(x>mean(v[3:8]) for x in v[:3])>=2
    return dict(vol_step=ratio,amt_step=money,peak_vol=peak,volume_ok=ok,
                volume_note='温和放量' if ok else '单日突放量' if peak>=2 else '量额未温和放大')


def center(points):
    rows=[line.split() for line in points]
    morning=[x for x in rows if '0930'<=x[0]<='1130']
    afternoon=[x for x in rows if '1300'<=x[0]<='1500']
    if len(morning)<90 or len(afternoon)<90 or afternoon[-1][0]<'1455':return None
    mv,ma=map(float,morning[-1][2:4])
    dv,da=map(float,afternoon[-1][2:4])
    if mv<=0 or ma<=0 or dv<=mv or da<=ma:return None
    return round(100*((da-ma)/(dv-mv)/(ma/mv)-1),4)


def minute(code,day):
    path=CACHE/day/(code+'.json')
    if path.exists():return json.loads(path.read_bytes())
    ts_code=code+('.SH' if code.startswith('6') else '.SZ')
    try:
        records=market_mcp.query('rt_min_daily',ts_code=ts_code,freq='1MIN',date_str=day)
        points=[]
        vol=amount=0.
        for row in sorted(records,key=lambda r:str(r.get('time') or r.get('trade_time'))):
            stamp=''.join(c for c in str(row.get('time') or row.get('trade_time')) if c.isdigit())
            if not stamp.startswith(day) or len(stamp)<12:continue
            vol+=float(row['vol'])
            amount+=float(row['amount'])
            points.append(f'{stamp[8:12]} 0 {vol} {amount}')
        value=center(points)
        if value is not None:
            path.parent.mkdir(exist_ok=True,parents=True)
            path.write_text(json.dumps(value))
            return value
    except (RuntimeError,ValueError,KeyError,TypeError):
        pass
    symbol=('sh' if code.startswith('6') else 'sz')+code
    try:
        res=requests.get('https://web.ifzq.gtimg.cn/appstock/app/minute/query',params={'code':symbol},timeout=7)
        data=res.json()['data'][symbol]['data']
        if data['date']!=day:return None
        value=center(data['data'])
        if value is not None:
            path.parent.mkdir(exist_ok=True,parents=True)
            path.write_text(json.dumps(value))
        return value
    except (requests.RequestException,ValueError,KeyError,IndexError,TypeError):
        return None


OVEREXTEND_RET3 = 20.0
OVEREXTEND_WEEK = 20.0
OVEREXTEND_GAIN10 = 28.0
OVEREXTEND_GAIN20 = 20.0
OVEREXTEND_BIAS20 = 18.0


def _is_low_position(r):
    pct = r.get("percentile")
    if pct is None or pct > 35.0 + 1e-10:
        return False
    g20 = r.get("gain20")
    g60 = r.get("gain60")
    return (g20 is None or g20 <= 10.0 + 1e-10) and (g60 is None or g60 <= 15.0 + 1e-10)


def assess(r):
    from stock_patterns import DEEP_DROP_SPACE, LOW_TEST_DIGEST
    notes=[]
    over=[]
    low_pos = _is_low_position(r)
    pats = r.get('patterns') or []
    is_low_digest = LOW_TEST_DIGEST in pats
    is_deep_drop = DEEP_DROP_SPACE in pats

    # Check short-term gain overextension (股价涨幅透支拦截)
    ret1=r.get('ret1')
    ret3=r.get('ret3')
    week=r.get('week') if r.get('week') is not None else r.get('ret5')
    gain10=r.get('gain') if r.get('gain') is not None else r.get('ret10')
    gain20=r.get('gain20')
    bias20=r.get('bias20')
    hot_sec = bool(r.get('hot_sector'))
    ret3_lim = 25.0 if hot_sec else OVEREXTEND_RET3
    week_lim = 25.0 if hot_sec else OVEREXTEND_WEEK
    gain20_lim = 28.0 if hot_sec else OVEREXTEND_GAIN20
    if ret3 is not None and ret3>=ret3_lim:
        over.append(f'3日涨{ret3:.1f}%透支')
    if week is not None and week>=week_lim:
        over.append(f'周涨{week:.1f}%透支')
    if gain10 is not None and gain10>=OVEREXTEND_GAIN10:
        over.append(f'两周涨{gain10:.1f}%透支')
    if gain20 is not None and gain20>=gain20_lim - 1e-10:
        over.append(f'月涨{gain20:.1f}%透支')
    if bias20 is not None and bias20>=OVEREXTEND_BIAS20:
        over.append(f'偏离MA20 +{bias20:.1f}%透支')
    if ret1 is not None and week is not None and ret1>=9.5 and week>=12.0 and not over:
        over.append(f'单日急拉+{ret1:.1f}%透支')
    r['overextended']=bool(over)

    # 超跌远离套牢盘博反弹专项放行通道:
    # 连续大跌打出空间（距上方筹码压力位 >= 15%）且当日大资金开始左侧净流入（main1 > 0）
    if is_deep_drop and (r.get('chip_headroom') is None or r.get('chip_headroom') >= 15.0):
        if r['main1']<=0:notes.append('当日主力未净流入')
        if over:notes.extend(over)
        r['flow_state']=' · '.join(notes) or '超跌低吸 · 空间充裕'
        r['confirmed']=not notes
        return

    # 低位放巨量试盘/高开低走消化套牢盘专项放行通道:
    # 允许低位放巨量及高开低走带来的分时重心回落，只要求当日主力与主买双净额为正、当日收涨且未涨幅透支
    if is_low_digest and low_pos:
        if r['main1']<=0 or r['active1']<=0:notes.append('当日双净额未同正')
        if ret1 is None:notes.append('价格待更新')
        elif ret1<=0:notes.append('当日价格未涨')
        if over:notes.extend(over)
        r['flow_state']=' · '.join(notes) or '低位放量消化套牢'
        r['confirmed']=not notes
        return

    for n in ('1','3'):
        if 'buy'+n in r['lists'] and r['main'+n]<0:notes.append(n+'日主买高、主力流出')
        if r['main'+n]>0 and r.get('ret'+n) is not None and r['ret'+n]<=0:
            notes.append(n+'日主力流入、价格未涨')
    if r['main1']<=0 or r['active1']<=0:notes.append('当日双净额未同正')
    if r['main3']<=0 or r['active3']<=0:notes.append('三日双净额未同正')
    if r.get('sessions',3)<3:notes.append('不足三日')
    # 低位允许单日放巨量（不因 peak_vol >= 2 拦截，只要 3 日量额整体放大 >= 1.05）
    low_heavy_ok = (low_pos and r.get('volume_note') == '单日突放量'
                    and (r.get('vol_step') or 0) >= 1.05 and (r.get('amt_step') or 0) >= 1.05)
    if not r['volume_ok'] and not low_heavy_ok:
        notes.append(r['volume_note'])
    if ret1 is None or ret3 is None:notes.append('价格待更新')
    if over:
        notes.extend(over)
    if not notes:
        if r.get('shift') is None:notes.append('分时待确认')
        elif r['shift']<=0:notes.append('分时重心未升')
    r['flow_state']=' · '.join(notes) or ('低位放量共振' if low_heavy_ok else '量价齐升 · 未透支')
    r['confirmed']=not notes


def historical(code,days,bars):
    bases=[CACHE/'history',ROOT/'.tushare-cache/stocks'/datetime.strptime(days[1],'%Y%m%d').date().isoformat()/'tencent',ROOT/'.tushare-cache/duckhead/bars']
    for base in bases:
        path=base/(code+'.json')
        if not path.exists():continue
        obj=json.loads(path.read_bytes())
        series=obj['adjusted']
        volume=obj['volume']
        if not series or series[-1][0].replace('-','')<days[-1]:continue
        for stamp,quotes in reversed(list(zip(days,bars))):
            if stamp<=series[-1][0].replace('-','') or code not in quotes:continue
            b=quotes[code]
            factor=b['pre_close']/series[-1][2]
            if abs(factor-1)>.0001:
                series=[[row[0],*[x*factor for x in row[1:]]] for row in series]
            date=datetime.strptime(stamp,'%Y%m%d').date().isoformat()
            series.append([date,b['open'],b['close'],b['high'],b['low']])
            volume[date]=b['vol']
        if series[-1][0].replace('-','')==days[0]:
            # Cache providers mix shares and lots. Use matching sessions to infer the scale.
            actual={datetime.strptime(d,'%Y%m%d').date().isoformat():b[code]['vol']
                    for d,b in zip(days,bars) if code in b and b[code].get('vol')}
            scales=[volume[k]/v for k,v in actual.items() if volume.get(k)]
            if scales and sum(80<x<120 for x in scales)>len(scales)/2:
                volume={k:v/100 for k,v in volume.items()}
            volume.update(actual)
            return series,volume
    return [],{}


def prepare(dataset,pool):
    days,bars,names,basic,flows=dataset
    values=funds(flows)
    lists={k:sorted(values,key=lambda c:(-values[c][k],c))[:500] for k in KEYS}
    codes=set(pool).union(*lists.values())
    rows={}
    for code in sorted(codes):
        if code not in values or code not in names:continue
        mv=basic.get(code,{})
        h=[b.get(code) for b in bars]
        row=dict(code=code,name=names[code]['name'],industry=names[code]['industry'] or '',
                 cap=(mv.get('total_mv') or 0)/10000 or None,float_cap=(mv.get('circ_mv') or 0)/10000 or None,
                 lists=[k for k,group in lists.items() if code in group],**values[code],**trend(h))
        for n in (1,3,5,10):
            if all(h[:n]):row['ret'+str(n)]=100*(h[0]['close']/h[n-1]['pre_close']-1)
        if row['float_cap'] and row['float_cap']>0:
            row['flow_ratio1']=round(100*row['main1']/row['float_cap'],4)
            row['buy_ratio1']=round(100*row['buy1']/row['float_cap'],4)
        assess(row)
        rows[code]=row
    return lists,rows

CYQ_FIELDS = "ts_code,trade_date,his_low,his_high,cost_5pct,cost_15pct,cost_50pct,cost_85pct,cost_95pct,weight_avg,winner_rate"
_DIRECT = requests.Session()
_DIRECT.trust_env = False


def load_cyq_perf(days, force=False):
    """Fetch full-market chip distribution (cyq_perf) for the latest available trade date."""
    token = market_mcp.read_token()
    if not token:
        return {}, ""
    for d in days[:5]:
        path = CACHE / f"cyq_perf_{d}.json"
        if not force and path.exists():
            try:
                cached = json.loads(path.read_bytes())
                if cached:
                    return cached, d
            except (OSError, ValueError):
                pass
        try:
            res = _DIRECT.post(
                "https://api.tushare.pro",
                timeout=(5, 20),
                json=dict(api_name="cyq_perf", token=token, params=dict(trade_date=d), fields=CYQ_FIELDS),
            )
            res.raise_for_status()
            payload = res.json()
            if payload.get("code") != 0:
                continue
            data = payload.get("data") or {}
            cols = data.get("fields") or []
            items = data.get("items") or []
            if len(items) < 1000:
                continue
            by_code = {}
            for row in items:
                rec = dict(zip(cols, row))
                ts_code = str(rec.get("ts_code") or "")
                if ts_code.endswith((".SH", ".SZ", ".BJ")):
                    by_code[ts_code[:6]] = rec
            if by_code:
                CACHE.mkdir(exist_ok=True, parents=True)
                tmp = path.with_suffix(".tmp")
                tmp.write_text(json.dumps(by_code, ensure_ascii=False), encoding="utf8")
                tmp.replace(path)
                return by_code, d
        except (requests.RequestException, ValueError, TypeError):
            continue
    return {}, ""


def load_cached_cyq_perf():
    """Fast local-only read of the newest cached cyq_perf_YYYYMMDD.json."""
    if not CACHE.exists():
        return {}, ""
    files = sorted(CACHE.glob("cyq_perf_????????.json"), reverse=True)
    for path in files:
        try:
            data = json.loads(path.read_bytes())
            if data:
                return data, path.stem.split("_")[-1]
        except (OSError, ValueError):
            continue
    return {}, ""


def apply_chip_metrics(row, cyq, cyq_day=""):
    """Compute trapped-chip ratio, overhead resistance zone, headroom, and chip_risk from cyq_perf."""
    if not cyq:
        return
    price = row.get("price")
    winner = cyq.get("winner_rate")
    weight_avg = cyq.get("weight_avg")
    cost_5 = cyq.get("cost_5pct")
    cost_15 = cyq.get("cost_15pct")
    cost_50 = cyq.get("cost_50pct")
    cost_85 = cyq.get("cost_85pct")
    cost_95 = cyq.get("cost_95pct")
    his_low = cyq.get("his_low")
    his_high = cyq.get("his_high")
    if price is None or price <= 0 or winner is None:
        return
    trapped = round(max(0.0, 100.0 - float(winner)), 2)
    row["winner_rate"] = round(float(winner), 2)
    row["chip_trapped"] = trapped
    row["chip_cost"] = round(float(weight_avg), 2) if weight_avg else None
    row["chip_c5"] = round(float(cost_5), 2) if cost_5 else None
    row["chip_c15"] = round(float(cost_15), 2) if cost_15 else None
    row["chip_c50"] = round(float(cost_50), 2) if cost_50 else None
    row["chip_cost85"] = round(float(cost_85), 2) if cost_85 else None
    row["chip_c95"] = round(float(cost_95), 2) if cost_95 else None
    row["chip_his_low"] = round(float(his_low), 2) if his_low else None
    row["chip_his_high"] = round(float(his_high), 2) if his_high else None
    row["chip_date"] = f"{cyq_day[:4]}-{cyq_day[4:6]}-{cyq_day[6:8]}" if len(cyq_day) == 8 else cyq_day

    # Nearest meaningful overhead chip resistance above current price
    resistance = None
    res_label = ""
    if weight_avg and float(weight_avg) > price:
        resistance = float(weight_avg)
        res_label = "均成本"
    elif cost_85 and float(cost_85) > price:
        resistance = float(cost_85)
        res_label = "85%筹码上沿"
    elif cost_50 and float(cost_50) > price:
        resistance = float(cost_50)
        res_label = "50%筹码中位"
    elif cost_95 and float(cost_95) > price:
        resistance = float(cost_95)
        res_label = "95%筹码上沿"

    # Overhead trapped-chip zone [zone_low, zone_high] using real chip quantiles (never multi-year his_high)
    above = [float(x) for x in (weight_avg, cost_50, cost_85, cost_95) if x and float(x) > price]
    if trapped >= 5.0 and above:
        zone_low = min(above)
        zone_high = max(above)
        row["chip_zone_low"] = round(zone_low, 2)
        row["chip_zone_high"] = round(zone_high, 2)
    else:
        row["chip_zone_low"] = None
        row["chip_zone_high"] = None

    headroom = round((resistance / price - 1.0) * 100.0, 2) if resistance else None
    row["chip_resistance"] = round(resistance, 2) if resistance else None
    row["chip_headroom"] = headroom

    # 远离套牢盘判定与硬排除:
    # 1) 排除：存在套牢盘 (>= 15%) 且距上方压力位空间 <= 10%
    #    特例：低位放量试盘/高开低走消化套牢盘（低位试盘消化）正在主动消化上方套牢区，只要距压力位 > 3% 则放行观察
    # 2) 「超跌远离套牢」形态必须经筹码验证确有 >= 15% 反弹空间（且上方存在套牢盘 winner_rate <= 35%），否则撤销该形态
    # 3) 优选（chip_clear = 远离套牢盘）：套牢盘 < 15%（上方无压或距 95% 上沿 >= 8%），或距上方套牢压力位空间 > 10%
    from stock_patterns import BOTTOM_VOL_FLAT, CHANNEL_PULLBACK, DEEP_DROP_SPACE, LOW_TEST_DIGEST, PIVOT_LOW_BUY, TRENDLINE_SUPPORT
    pats = row.get("patterns") or []
    if DEEP_DROP_SPACE in pats:
        if headroom is None or headroom < 15.0 - 1e-10 or row["winner_rate"] > 35.0 + 1e-10:
            row["patterns"] = [p for p in pats if p != DEEP_DROP_SPACE]
            pats = row["patterns"]
    hot_sec = bool(row.get("hot_sector"))
    low_digest_exempt = ((LOW_TEST_DIGEST in pats or BOTTOM_VOL_FLAT in pats) and _is_low_position(row))
    low_channel_exempt = ((CHANNEL_PULLBACK in pats and _is_low_position(row)) or PIVOT_LOW_BUY in pats or TRENDLINE_SUPPORT in pats)
    if hot_sec and low_channel_exempt:
        low_digest_exempt = True
    min_room = 0.0 if low_digest_exempt else (5.0 if (low_channel_exempt or hot_sec) else 10.0)
    near_trap = (not low_digest_exempt) and trapped >= 15.0 and headroom is not None and headroom <= min_room
    if near_trap:
        row["chip_risk"] = dict(
            trapped=trapped,
            winner_rate=row["winner_rate"],
            resistance=row["chip_resistance"],
            res_label=res_label,
            headroom=headroom,
            limit=min_room,
            date=row["chip_date"],
        )
        row["chip_clear"] = False
    else:
        row["chip_risk"] = None
        row["chip_clear"] = bool(
            (trapped < 15.0 and (headroom is None or headroom >= 8.0))
            or (headroom is not None and headroom > 10.0)
        )


def turnover_windows(days,latest):
    client=Client()
    windows=[latest]
    for key in days[1:6]:
        windows.append(client.get('daily_basic',['ts_code','trade_date','circ_mv','total_mv','turnover_rate'],key))
    return windows


def build(screen,force=True,base_pool=None):
    import flow_history
    now=datetime.now(screen.CHINA_TIME)
    flow_history.set_progress('Tushare MCP · 核对资金流、日线和流通市值…', 10)
    previous=json.loads(screen.REPORT.read_bytes()) if screen.REPORT.exists() else {}
    dataset=download(now.date(),force)
    days,bars,names,basic,flows=dataset
    day=datetime.strptime(days[0],'%Y%m%d').date().isoformat()
    if day<previous.get('day',''):raise ValueError('行情滞后')
    turns=turnover_windows(days,basic)
    pool=screen.load_pool() if base_pool is None else base_pool
    lists,rows=prepare(dataset,pool)
    old={r['code']:r for r in previous.get('selected',[])}
    ranking={k:{c:i for i,c in enumerate(group,1)} for k,group in lists.items()}
    pending=set(pool)-rows.keys()
    history={}
    needed=[c for c,r in rows.items() if r['flow_state']=='分时待确认']
    flow_history.set_progress(f'核对 {len(needed)} 只候选股的分时成交重心…', 20)
    with ThreadPoolExecutor(5) as workers:
        for code,value in zip(needed,workers.map(lambda c:minute(c,days[0]),needed)):
            rows[code]['shift']=value
            assess(rows[code])
    total_rows = max(len(rows), 1)
    for i,(code,r) in enumerate(rows.items()):
        if i%30==0:flow_history.set_progress(f'复核技术形态及量能 {i}/{len(rows)}…', 25 + 50 * i / total_rows)
        r.update(rank=min([ranking[k][code] for k in r['lists']] or [501]),flow=r['main1'],
                 flow1=r['main1'],flow3=r['main3'],source='Tushare MCP',patterns=[])
        series,vols=historical(code,days,bars)
        if not series and code in bars[0]:
            try:
                end=datetime.strptime(day,'%Y-%m-%d').date()
                try:
                    raw=screen.download(code,end,end-timedelta(days=1096),True)
                except (ValueError,KeyError,RuntimeError,requests.RequestException):
                    raw=screen.download(code,end,end-timedelta(days=1096),False)
                if raw['adjusted'][-1][0]==day:series,vols=raw['adjusted'],raw['volume']
            except Exception:pass
        if series:
            history[code]=series
            screen.save(CACHE/'history'/(code+'.json'),dict(adjusted=series,volume=vols))
            r.update(screen.signals(series,vols,code))
            if r['patterns']:
                rates=[x.get(code,{}).get('turnover_rate') for x in turns]
                if rates and rates[0] is not None:
                    r['turnover']=rates[0]
                if r.get('prior_week',0)>=10-1e-10:
                    r['turnover_ratio']=rates[0]/mean(rates[1:]) if all(rates) else None
        if not series or not r['float_cap'] or not r['cap'] or len(series)<61:
            if code in pool:pending.add(code)
            r['confirmed']=False
            r['flow_state']='日线或市值待补齐'
        screen.apply_selection(r,day)
    flow_history.set_progress('核对热门板块与 Tushare 筹码分布（cyq_perf）…', 80)
    hot_ctx = {}
    profiles = screen.load_profiles()
    try:
        import sector_screen
        hot_ctx = sector_screen.load_hot_sector_context(day)
    except Exception:
        hot_ctx = {}
    cyq_map,cyq_day=load_cyq_perf(days,force=False)
    for c,r in rows.items():
        if hot_ctx:
            sector_screen.tag_hot_sector(r, hot_ctx, profiles)
        apply_chip_metrics(r,cyq_map.get(c),cyq_day)
        if r.get('flow_state') != '日线或市值待补齐':
            assess(r)
        screen.apply_selection(r,day)
    # 低位放巨量豁免后可能产生新增「分时待确认」候选，补拉其分时成交重心
    needed2=[c for c,r in rows.items() if r.get('flow_state')=='分时待确认']
    if needed2:
        flow_history.set_progress(f'补核 {len(needed2)} 只低位放量股分时成交重心…', 85)
        with ThreadPoolExecutor(5) as workers:
            for code,value in zip(needed2,workers.map(lambda c:minute(c,days[0]),needed2)):
                rows[code]['shift']=value
                assess(rows[code])
                screen.apply_selection(rows[code],day)
    prior={r['code']:r['risks'] for k in ('rows','rows3','buy1','buy3','selected')
           for r in previous.get(k,[]) if r.get('risks')}
    candidates={c:r['name'] for c,r in rows.items() if (r['pick'] and r['confirmed']) or c in pool}
    flow_history.set_progress('复核风险公告（Tushare 减持/解禁 + 公告）及历史入选股…', 90)
    risks=screen.stock_risks.screen_risks(candidates,now.date(),fallback=prior)
    for c,r in rows.items():
        r['risks']=risks.get(c,prior.get(c,[]))
        screen.apply_selection(r,day)
        r['pick']=r['pick'] and r['confirmed']
    def group(keys,n):
        return [dict(r,flow=r['main'+n]) for r in rows.values() if set(keys).intersection(r['lists'])]
    retained=[r for r in rows.values() if not r['lists']]
    picks=screen.selected_rows(group(('buy1','main1'),'1'),[],group(('buy3','main3'),'3'),
                               retained,pool=pool,day=day,bars_by_code=history)
    if pending-old.keys():raise ValueError('历史入选股缺失')
    picks=[r for r in picks if r['code'] not in pending]
    picks.extend(dict(old[c],stale=True,watch_only=True,retained=True,periods=[]) for c in sorted(pending))
    for r in picks:
        if not r.get('stale'):r['flow1']=r['main1']
    tabs={k:[dict(rows[c],rank=i) for i,c in enumerate(lists[k],1)] for k in KEYS}
    report=dict(day=day,rows=tabs.pop('main1'),rows3=tabs.pop('main3'),**tabs,
                flow_source='Tushare MCP',selected=picks,scanned=len(history),universe=len(rows),
                retained_count=sum(bool(r.get('retained')) for r in picks),
                chip_excluded_count=sum(bool(r.get('chip_excluded')) for r in rows.values()),
                overextended_count=sum(bool(r.get('overextended')) for r in rows.values()),
                risk_excluded_count=sum(bool(r.get('risk_excluded')) for r in rows.values()),
                weekly_count=sum(r.get('weekly') is not None for r in rows.values()),
                cyq_day=cyq_day,
                updated=datetime.now(screen.CHINA_TIME).strftime('%Y-%m-%d %H:%M'))
    screen.publish_screen(report,{c:dict(mainMoney=r['main3']*1e8) for c,r in rows.items()})
    import selection_backtest
    selection_backtest.archive_selection('stocks',report)
    return report
