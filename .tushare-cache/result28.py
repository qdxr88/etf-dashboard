import sys,json,html
from pathlib import Path
sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0,str(Path.cwd()))
import selection_backtest as b
r=b.ARCHIVE_ROOT
q=json.loads((r/'intraday28.json').read_bytes())
t=sorted(f[30][8:] for f in q.values())
print(t[:3],t[-3:])
b.ARCHIVE_ROOT=r/'preview28'
b.archive_selection('stocks',json.loads((r/'original25.json').read_bytes()))
b._save_json(b.ARCHIVE_ROOT/'duckhead/2026-12-25.json',json.loads((r/'duckhead/2026-12-25.json').read_bytes()))
bars={c:{'2026-12-25':[float(f[4])]*4,'2026-12-28':[float(f[i]) for i in (5,33,34,3)]} for c,f in q.items()}
def tm(x):return x[:2]+':'+x[2:4]+':'+x[4:6]
out=['''<!doctype html><meta charset=utf-8><title>选妃回测 · 首日盘中</title><style>body{font:16px/1.7 system-ui;margin:4% auto;width:94%;max-width:1100px;color:#19344b}table{border-collapse:collapse;width:100%;margin-bottom:30px}td,th{padding:6px;text-align:right;border-bottom:1px solid #dae3eb}td:first-child,th:first-child{text-align:left}th{background:#183a53;color:white;position:sticky;top:0}tr:hover{background:#e7f3ff}summary{cursor:pointer;color:#126499}h2{margin-top:40px}</style><h1>选妃回测 · 首日盘中</h1>''',f'2026-12-25 入选 → 12-28 腾讯行情 {tm(t[0])} 至 {tm(t[-1])}（北京时间）<p>按最新价相对行情昨收等权计算，上涨率为收益大于零的比例。两页重合 90 只，合计 723 只。多形态分别计入各组。钱+体态使用 GitHub fc482bb 原始入选标签，已核对午间观察名单。单日盘中样本，非收盘结果。</p>']
def pct(v):return f'<td style="color:{("#bc382e" if v>0 else "#08785f" if v<0 else "inherit")}">{v:+.2f}%</td>'
details=[]
for k,l in b.SOURCES:
 a=b._evaluate_source(k,l,bars)
 rows=a['records']
 z=a['summary']['horizons']['d1']
 print(l,z,len(a['patterns']),sum(x['d1']>0 for x in rows))
 out.append(f'<h2>{l}</h2><table><tr><th>形态<th>样本<th>均值<th>中位数<th>上涨率</tr>')
 for p in [{'pattern':'全部','d1':z}]+sorted(a['patterns'],key=lambda x:-x['d1']['avg']):
  v=p['d1'];n=p['pattern']
  print(n,v['count'],v['avg'],v['win_rate'])
  out.append(f"<tr><td>{html.escape(n)}<td>{v['count']}"+pct(v['avg'])+pct(v['median'])+f"<td>{v['win_rate']}%</tr>")
 out.append('</table>')
 details.append(f'<details><summary>{l} · 逐股明细</summary><table><tr><th>代码<th>名称<th>昨收<th>最新<th>首日<th>时间<th>形态</tr>')
 for x in sorted(rows,key=lambda x:-x['d1']):
  c=x['code'];f=q[c]
  details.append(f"<tr><td>{c}<td>{html.escape(x['name'])}<td>{f[4]}<td>{f[3]}"+pct(x['d1'])+f"<td>{tm(f[30][8:])}<td>{html.escape('、'.join(x['patterns']))}</tr>")
 details.append('</table></details>')
Path('selection_d1_20261228.html').write_text(''.join(out+details),encoding='utf8')
