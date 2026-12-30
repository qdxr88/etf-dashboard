import stock_screen as s,json
read=lambda p:json.loads(p.read_bytes())
d=read(s.CACHE.parent/'backtest/original25.json')
keep={x['code'] for x in read(s.REPORT)['selected']}
assert len(keep)==63 and d['day']=='2026-12-25'
d['selected']=[r for r in d['selected'] if r['code'] in keep]
assert len(d['selected'])==63
for key in ['selected','rows','rows2','rows3']:
 for r in d[key]:
  for field in ('patterns','entry_patterns'):
   if field in r:r[field]=[v for v in r[field] if v!='历史支撑位']
  r.pop('support',None)
  r.pop('support_alert',None)
  if not r['patterns']:r['pick']=False
d['restored_at']=s.datetime.now(s.CHINA_TIME).strftime('%Y-%m-%d %H:%M')
d['retained_count']=sum(bool(r.get('retained')) for r in d['selected'])
m=read(s.CACHE/'flow'/d['day']/'market-3.json')
s.publish_screen(d,m)
for k in ('rows','rows2','rows3','selected'):
 print(k,len(d[k]),sum(x['flow_ratio']!=None for x in d[k]))
for invalid in (dict(d,scanned=0),dict(d,selected=[]),dict(d,day='2026-12-24')):
 try:s.publish_screen(invalid,m)
 except ValueError:continue
 raise AssertionError
assert read(s.REPORT)==d
