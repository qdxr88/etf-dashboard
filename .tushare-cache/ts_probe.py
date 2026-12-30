import json,requests,sys
from pathlib import Path
token=Path('.tushare-token').read_text(encoding='utf-8-sig').strip()
url='https://api.tushare.pro/mcp/'
s=requests.Session()
s.headers.update({'Accept':'application/json, text/event-stream'})
def rpc(method,params={},i=1):
 payload=dict(jsonrpc='2.0',method=method,params=params)
 if i:payload['id']=i
 r=s.post(url,params={'token':token},json=payload,timeout=25,allow_redirects=False)
 print(method,r.status_code,len(r.content),flush=True)
 if 'Mcp-Session-Id' in r.headers:s.headers['Mcp-Session-Id']=r.headers['Mcp-Session-Id']
 if not i:return
 if r.status_code!=200:sys.exit()
 body=r.content.decode()
 if 'text/event-stream' in r.headers.get('content-type',''):body=next(x[5:] for x in body.splitlines() if x.startswith('data:'))
 obj=json.loads(body)
 if 'error' in obj:print(str(obj['error']).replace(token,'***')[:180]);sys.exit()
 return obj['result']
def init():
 z=rpc('initialize',dict(protocolVersion='2025-03-26',capabilities={},clientInfo=dict(name='local-dashboard',version='1.0')))
 s.headers['MCP-Protocol-Version']=z['protocolVersion']
 rpc('notifications/initialized',i=None)
if __name__=='__main__':
 try:
  init()
  z=rpc('tools/list',i=2)
  print(len(z['tools']),[t['name'] for t in z['tools'] if 'moneyflow' in t['name']],z['tools'][0]['name'])
  for t in z['tools']:
   if t['name'].endswith(('moneyflow_dc','moneyflow_ths')):print(str(t['inputSchema'])[:430])
 except Exception as e:print(type(e).__name__)
