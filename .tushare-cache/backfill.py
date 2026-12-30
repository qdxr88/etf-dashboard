import sys, re, json
from pathlib import Path
sys.path.insert(0,str(Path.cwd()))
import etf_analysis as e
import pandas as pd
day=e.date(2026,12,25)
p=Path('.sx-cache/20261225')
old=(p/'close/etf_report.html').read_text(encoding='utf8')
m=json.loads((p/'public_margin.json').read_text())
rows=[];alerts=[];volumes={};rev={}
summary='12 月 25 日收盘 · 53 只量能齐全 · 融资数据截至 12 月 24 日，44 只有记录，9 只暂无披露'
lines=['# ETF 收盘行情 · 2026-12-25','',summary,'','|代码|名称|收盘|涨跌幅|量比|量价|今较昨|昨较前日|融资变动|净增减（元）|融资余额（元）|融资占比|','|---|---|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|']
for c,body in re.findall(r'<tr id="etf-(\d+)"(.*?)</tr>',old,re.S):
 attrs=dict(re.findall(r'data-(\w+)="([^"]+)"',body))
 price=float(re.search(r'<td>([\d.]+)<small>2026-12-25',body)[1])
 row={'代码':c,'清单名称':e.WATCHLIST[c],'收盘':price,'行情日期':str(day),'1日涨跌%':float(attrs['change']),'RSI14':float(attrs['rsi']),'30日区间位置%':float(attrs['position']),'MA20':price/(1+float(attrs['relative'])/100)}
 rows.append(row)
 half,hour,daily=re.findall(r'<td title="(2026-[^"]+)"><span class="[^"]*">([^<]+)</span>',body)
 alerts.append((c,(daily,half,hour)))
 bars=json.loads((p/(c+'.json')).read_bytes())
 frame=pd.read_csv(p/(c+'.csv'),parse_dates=['time'])
 frame['day']=frame.time.dt.date
 total=frame.groupby('day').volume.sum()
 assert all(abs(total[e.date.fromisoformat(b['day'])]*100/float(b['volume'])-1)<.001 for b in bars[-5:])
 volumes[c]=e.closing_volume(bars,day,price)
 ratio,stamp,y,t=volumes[c]
 data=pd.DataFrame(bars).rename(columns={'day':'日期','open':'开盘','close':'收盘'})
 data['日期']=pd.to_datetime(data['日期'])
 for col in ['开盘','收盘']:data[col]=data[col].astype(float)
 rev[c]=e.opening_reversal(frame,data,day,e.datetime.now(e.CHINA_TIME))
 margin=m.get(c)
 ext='{change_pct:+.2f}%|{change_amt:,}|{rzye:,}|{ratio_pct:.2f}%'.format_map(margin) if margin else '暂无披露|—|—|—'
 lines.append(f"|{c}|{e.WATCHLIST[c]}|{price:.4f}|{row['1日涨跌%']:+.2f}%|{ratio:.2f}×|{e.volume_state(row,volumes[c])}|{t:+.2f}%|{y:+.2f}%|{ext}|")
assert len(rows)==len(volumes)==53 and len(m)==44
out=p/'supplemented'
out.mkdir(exist_ok=True)
page=out/'etf_report.html'
e.write_html_report(page,tuple(volumes),rows,day,[],None,alerts,rev,summary,margins=m,volumes=volumes)
s=page.read_text(encoding='utf8').replace('暂无数据</td>', '暂无披露</td>').replace('2026-12-25 · 53 只取得技术数据','2026-12-25 收盘 · 53 只 ETF').replace('量比为当日','量比为当日')
s=s.replace('使用腾讯财经已结束的 5 分钟 K 线','收盘量取自新浪日线，已与腾讯 5 分钟成交量复核').replace('融资余额为交易所 T+1 日频数据','融资余额来自东方财富，份额来自沪深交易所，按同日收盘价计算').replace('etfView','etfDailyView')
assert [s.count('data-'+k+'=') for k in ('ratio','voltrend','marginchg','marginratio')]==[53,53,44,44]
for k in ('change','position','rsi','daily','m30','m60'):
 assert re.findall('data-'+k+'="([^"]+)"',s)==re.findall('data-'+k+'="([^"]+)"',old),k
page.write_text(s,encoding='utf8')
(out/'etf_report.md').write_text('\n'.join(lines),encoding='utf8')
print(lines[5],lines[7],s.count('暂无披露'),s.count('待当日开盘行情'))
