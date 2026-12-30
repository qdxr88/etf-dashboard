from pathlib import Path
import json,shutil,re
root=Path('.sx-cache')
bak=root/'before_support_removal'
def update(p,s):
 b=bak/p
 b.parent.mkdir(exist_ok=True,parents=True)
 if not b.exists():shutil.copy2(p,b)
 t=p.with_suffix('.support_tmp')
 t.write_text(s,encoding='utf8')
 t.replace(p)
def save(p,d):update(p,json.dumps(d,ensure_ascii=False))
def load(p):return json.loads(p.read_bytes())
tag='历史支撑位'
def clean(r):
 for key in ('patterns','entry_patterns'):
  if key in r:r[key]=[v for v in r[key] if v!=tag]
 r.pop('support',None)
 r.pop('support_alert',None)
 if r.get('pick') and not r.get('patterns'):r['pick']=False
for src,path,key in [('stocks','stocks/screen.json','selected'),('duckhead','duckhead/report.json','rows')]:
 p=root/path
 d=load(p)
 a=root/'backtest'/src/(d['day']+'.json')
 h=load(a)
 dropped={r['code'] for r in h['items'] if r['patterns']==[tag]}
 assert {r['code'] for r in h['items']}=={r['code'] for r in d[key]}
 old=len(h['items'])
 h['items']=[r for r in h['items'] if r['code'] not in dropped]
 h['count']=len(h['items'])
 for r in h['items']:clean(r)
 lookup={r['code']:r['patterns'] for r in h['items']}
 d[key]=[r for r in d[key] if r['code'] not in dropped]
 for r in d[key]:
  clean(r)
  if r.get('watch_only'):r['entry_patterns']=lookup[r['code']]
 if src=='stocks':
  for group in ('rows','rows2','rows3'):
   for r in d[group]:clean(r)
  d['retained_count']=sum(bool(r.get('retained')) for r in d[key])
 pool=p.parent/'pool.json'
 if pool.exists():
  obj={k:v for k,v in load(pool).items() if k not in dropped}
  for c,r in obj.items():
   clean(r)
   if c in lookup and not r.get('entry_patterns'):r['entry_patterns']=lookup[c]
  save(pool,obj)
 print(src,old,len(dropped),len(d[key]),sum(not v for v in lookup.values()))
 save(a,h)
 save(p,d)
for name,ranges in [('stock_view.html',[(66,69),(95,95),(338,342),(403,404),(406,413)]),('duckhead_view.html',[(70,73),(113,113),(337,344),(357,357)]),('stock_screen.py',[(35,35),(320,345),(382,384),(442,442)])]:
 p=Path(name)
 s=''.join(l for i,l in enumerate(p.read_text(encoding='utf8').splitlines(True),1) if not any(a<=i<=b for a,b in ranges))
 if name=='stock_screen.py':assert 'def signals(' in s
 update(p,s.replace('、历史支撑位',''))
p=Path('test_stock_screen.py')
s=p.read_text(encoding='utf8')
s=s[:s.index('    def test_historical_support_can')]+'''    def test_historical_support_alone_does_not_qualify(self):
        row = screen([120]*110+[100]+[115]*9+[103])
        apply_selection(row, row["date"])
        self.assertFalse(row["patterns"])
        self.assertFalse(row["pick"])

'''+s[s.index('    def test_five_ranking_pages'):]
update(p,s.replace('、历史支撑位','').replace(', "历史支撑位"','').replace('        self.assertFalse(row["support_alert"])\n',''))
p=Path('README.md')
update(p,''.join(l for l in p.read_text(encoding='utf8').splitlines(True) if not l.startswith('**历史支撑位提醒')))
