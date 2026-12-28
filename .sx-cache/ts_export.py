import json,csv,io
from pathlib import Path
from decimal import Decimal
root=Path('.sx-cache/tushare_funds')
def read(k):
 return {r['ts_code']:r for r in json.loads((root/(k+'.json')).read_bytes(),parse_float=Decimal)}
names=read('names')
days=['20261228','20261225','20261224']
data=[read(d) for d in days]
for d,m in zip(days,data):assert all(r['trade_date']==d for r in m.values())
codes=[c for c in data[0] if c.endswith(('.SZ','.SH'))]
def amount(r,main):
 if not main:return r['net_mf_amount']
 return r['buy_lg_amount']+r['buy_elg_amount']-r['sell_lg_amount']-r['sell_elg_amount']
tables=[]
for main in (False,True):
 a={}
 for c in codes:
  v=[amount(m[c],main) for m in data if c in m]
  a[c]=[v[0],sum(v),len(v)]
 sets=[]
 for i in (0,1):
  period=[1,3][i]
  order=sorted(codes,key=lambda c:(-a[c][i],c))[:500]
  assert len(set(order))==500
  sets.append(set(order))
  rows=[[j,c,names[c]['name'],names[c]['industry'] or '',float(a[c][0]/10000),float(a[c][1]/10000),a[c][2]] for j,c in enumerate(order,1)]
  label=('大单及特大单净流入' if main else '资金净流入')+str(period)+'日'
  print(label,rows[0],rows[-1][4+i])
  file='Tushare_20261228_'+('large' if main else 'net')+'_'+str(period)+'d.csv'
  with open(file,'w',encoding='utf-8-sig',newline='') as f:
   w=csv.writer(f);w.writerow(['排名','证券代码','简称','行业','12月28日'+label[:-2]+'（亿元）','12月24日至28日'+label[:-2]+'（亿元）','区间有效天数']);w.writerows(rows)
  tables.append([label,rows,file])
 print('overlap',len(sets[0]&sets[1]))
html="""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>沪深资金流向 · 2026-12-28</title>
<style>body{background:#0c161d;color:#deedf2;font:15px/1.6 system-ui;margin:3% auto;width:94%;max-width:1150px}button,input,a{border:1px solid #38515b;border-radius:6px;padding:9px;background:#172832;color:#e3f5ff;cursor:pointer;font:inherit;margin:4px;text-decoration:none}button.on{color:#112328;background:#64dbc8}p,small{color:#9cb2be}section{max-height:66vh;overflow:auto;margin-top:12px}table{border-collapse:collapse;width:100%;white-space:nowrap}th,td{padding:9px;text-align:right;border-bottom:1px solid #263640;font-variant-numeric:tabular-nums}th{position:sticky;top:0;background:#1b303a}td:nth-child(3),td:nth-child(4){text-align:left}tr:hover{background:#213742}b{color:#61d9c7}</style>
<h1>沪深资金流向 · 前 500</h1><p>Tushare MCP　2026 年 12 月 28 日收盘　｜　近 3 个交易日为 12 月 24、25、28 日　｜　单位为亿元</p>
<nav></nav><input id=q placeholder="搜索代码、名称或行业"><a id=save download>下载当前榜单 CSV</a> <b id=count></b>
<section><table><thead><tr><th>排名<th>代码<th>名称<th>行业<th>1 日净额<th>3 日净额<th>有效天数</tr></thead><tbody></tbody></table></section>
<small>资金净流入使用 net_mf_amount。大单及特大单净流入为两类买入额减卖出额。区间按可用交易日求和，688815.SH 仅有 2 天记录。数据来源为 Tushare moneyflow，未应用技术形态筛选。</small>
<script>const lists=DATA;let index=0;const q=document.querySelector('#q');function render(){const [label,rows,file]=lists[index];document.querySelector('#save').href=file;document.querySelectorAll('button').forEach((b,i)=>b.classList.toggle('on',i===index));let body=document.querySelector('tbody');body.replaceChildren();for(let row of rows){if(!row.slice(1,4).join(' ').toLowerCase().includes(q.value.trim().toLowerCase()))continue;let tr=body.insertRow();row.forEach((v,i)=>{let td=tr.insertCell();td.textContent=i===4||i===5?v.toFixed(4):v;if(i===4+index%2)td.style.color='#ff998d'})}document.querySelector('#count').textContent=body.rows.length+' / 500'}lists.forEach(([label],i)=>{let btn=document.createElement('button');btn.textContent=label;btn.onclick=()=>{index=i;document.querySelector('section').scrollTop=0;render()};document.querySelector('nav').append(btn)});q.oninput=render;render()</script>"""
Path('Tushare_20261228.html').write_text(html.replace('DATA',json.dumps(tables,ensure_ascii=False).replace('<',r'\u003c')),encoding='utf8')
