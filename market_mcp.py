"""Shared Tushare MCP transport. No credentials in URLs printed to callers."""
import os
import json
import time
import threading
from pathlib import Path
import requests

ROOT=Path(__file__).resolve().parent
_local=threading.local()
_retry_at={}
_lock=threading.Lock()


def read_token():
    try:
        value=(ROOT/'.tushare-token').read_text(encoding='utf-8-sig').strip()
    except OSError:
        value=''
    return value or os.environ.get('TUSHARE_TOKEN','').strip()


def configured():
    return bool(read_token())


class Client:
    def __init__(self):
        self.token=read_token()
        if not self.token:
            raise RuntimeError('未配置 Tushare MCP')
        self.s=requests.Session()
        self.s.headers['Accept']='application/json, text/event-stream'
        self.seq=0
        data=self.rpc('initialize',dict(protocolVersion='2025-03-26',capabilities={},clientInfo=dict(name='local-dashboard',version='1.0')))
        self.s.headers['MCP-Protocol-Version']=data['protocolVersion']
        self.rpc('notifications/initialized',{},True)

    def rpc(self,method,params,notify=False):
        self.seq+=1
        body=dict(jsonrpc='2.0',method=method,params=params)
        if not notify:body['id']=self.seq
        try:
            res=self.s.post('https://api.tushare.pro/mcp/',params={'token':self.token},json=body,
                            timeout=25,allow_redirects=False)
            if res.status_code not in (200,202):raise ValueError()
            if 'Mcp-Session-Id' in res.headers:self.s.headers['Mcp-Session-Id']=res.headers['Mcp-Session-Id']
            if notify:return
            text=res.content.decode()
            if 'text/event-stream' in res.headers.get('content-type',''):
                text=next(x[5:] for x in text.splitlines() if x.startswith('data:'))
            return json.loads(text)['result']
        except Exception:
            raise RuntimeError('Tushare MCP 连接失败') from None


    def records(self,name,**params):
        result=self.rpc('tools/call',dict(name=name,arguments=params))
        text=result['content'][0]['text']
        if not text.lstrip().startswith('['):
            if '40203' in text:
                with _lock:
                    _retry_at[name]=time.monotonic()+3600
            raise ValueError('Tushare '+name+' 暂不可用')
        return json.loads(text)


def query(name,**params):
    with _lock:
        if _retry_at.get(name,0)>time.monotonic():
            raise RuntimeError('Tushare '+name+' 暂不可用')
    try:
        if not getattr(_local,'client',None):
            _local.client=Client()
        return _local.client.records(name,**params)
    except (RuntimeError,ValueError,KeyError,TypeError,IndexError,OSError):
        _local.client=None
        raise RuntimeError('Tushare '+name+' 暂不可用') from None


def realtime(codes,day):
    """Return same-session OHLC snapshots for the backtest, keyed by stock code."""
    result={}
    codes=sorted(codes)
    for start in range(0,len(codes),50):
        batch=codes[start:start+50]
        symbols=[c+('.SH' if c.startswith('6') else '.SZ' if c.startswith(('0','3')) else '.BJ') for c in batch]
        try:
            records=query('rt_k',ts_code=','.join(symbols),fields=['ts_code','trade_time','close','pre_close','high','low'])
        except RuntimeError:
            break
        for raw in records:
            r={k.lower():v for k,v in raw.items()}
            stamp=''.join(x for x in str(r.get('trade_time') or r.get('time')) if x.isdigit())
            code=str(r.get('ts_code',''))[:6]
            if code not in batch or len(stamp)<14 or stamp[:8]!=day.strftime('%Y%m%d'):
                continue
            try:
                values=[float(r[k]) for k in ('close','pre_close','high','low')]
                if min(values)>0:result[code]=values+[stamp[8:14]]
            except (KeyError,TypeError,ValueError):
                continue
    return result
