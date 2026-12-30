import json,requests,subprocess,concurrent.futures as cf,sys
from pathlib import Path
sys.stdout.reconfigure(encoding="utf8")
root=Path('.sx-cache/backtest')
read=lambda p:json.loads(p.read_bytes())
s=json.loads(subprocess.check_output(['git','-c','safe.directory=C:/Users/dxr/Codex','show','fc482bb:.sx-cache/stocks/screen.json']))
d=read(root/'duckhead/2026-12-25.json')['items']
codes=lambda a:{i['code'] for i in a}
print(len(codes(s['selected'])^codes(read(root.parent/'stocks/screen.json')['selected'])),s['day'],flush=True)
allc=sorted(codes(s['selected'])|codes(d))
def get(cs):
 u='https://qt.gtimg.cn/q='+','.join(('sh' if c.startswith('6') else 'sz' if c.startswith(('0','3')) else 'bj')+c for c in cs)
 for _ in range(3):
  try:
   a=[x.split('~') for x in requests.get(u,timeout=8).content.decode('gbk','replace').split(';')]
   return {f[2]:f for f in a if len(f)>45 and f[30].startswith('20261228') and float(f[3])>0 and float(f[4])>0}
  except Exception:pass
 return {}
q={}
with cf.ThreadPoolExecutor(6) as ex:
 for z in ex.map(get,[allc[i:i+50] for i in range(0,len(allc),50)]):q.update(z)
for c in set(allc)-q.keys():
 if len(q)<600:break
 q.update(get([c]))
print(len(q),len(allc),sorted(set(allc)-q.keys())[:10])
(root/'intraday28.json').write_text(json.dumps(q))
(root/'original25.json').write_text(json.dumps(s))
