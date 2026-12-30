from pathlib import Path
p=Path('stock_view.html')
old=p.read_text(encoding='utf8')
s=old
def sub(a,b):
 global s
 assert a in s,a
 s=s.replace(a,b)
sub('#stocks-view .toolbar{gap:8px}', '''#stocks-view .toolbar{gap:8px;flex-wrap:wrap}
#stocks-view td:nth-child(3){min-width:145px;max-width:205px;font-size:13px}
#stocks-view td:first-child{position:sticky;left:0;background:var(--panel);z-index:1}
#stocks-view th:first-child{position:sticky;left:0;z-index:3;background:#192832}
#stocks-view .fund-pass{color:var(--accent);font-weight:600}
#stocks-view .fund-muted{color:var(--muted)}
#stocks-view .fund-warning{color:#ffbf80}
#stocks-view #flow-key{margin:8px 0 14px;color:var(--muted);font-size:13px}
#stocks-view #flow-key summary{cursor:pointer}''')
sub('min-width:0;font-size:clamp(13px,1.1vw,16px)','min-width:2020px;font-size:14px')
sub(old.splitlines()[58],'''<header><div><h1>钱+体态选妃</h1><p><a href="https://tushare.pro/document/2?doc_id=170" target="_blank" rel="noopener">Tushare MCP</a> · <span id="stock-period">1 日主买前 500</span></p></div>''')
sub('刷新双榜与入选','刷新四榜与入选')
sub('<p id="stock-meta" role="status"></p>','''<p id="stock-meta" role="status"></p>
<details id="flow-key"><summary>查看四榜口径与入选规则 · 资金同向、温和放量、分时重心上移</summary>
<p>主买为小、中、大、特大四档买入金额合计。主力净额为大单和特大单买卖差额，主买净额采用 Tushare 的主动买卖净额。金额单位为亿元，3 日累计按最近三个交易日的可用数据计算。资金背离仅作风险提示，无法单凭这些指标判断交易者身份或意图。</p>
<p>今日主力净额、主买净额、涨幅均须为正。任一周期主买前 500 但主力净流出，或主力净流入而同期股价未涨，均暂不新选。近 3 日日均量、日均成交额均须为此前 5 日的 1.05 至 1.80 倍，至少两天高于此前 5 日均量，且近 3 日每天成交量均低于各自前 5 日均量的 2 倍。</p>
<p>分时重心为腾讯分时数据计算的下午成交均价相对上午的涨幅，缺数据不予确认。四榜按 Tushare 最近完整交易日更新，盘中每小时检查。入选还需命中技术形态并通过排雷，历史留池单独复核。</p></details>''')
sub(old.splitlines()[67]+'\n'+old.splitlines()[68],'''<button data-days="buy1" aria-pressed="true">1 日主买前 500</button>
<button data-days="rows" aria-pressed="false">1 日主力净流入前 500</button>
<button data-days="buy3" aria-pressed="false">3 日主买前 500</button>
<button data-days="rows3" aria-pressed="false">3 日主力净流入前 500</button>''')
sub('<select id="pattern-filter"', '''<select id="flow-filter" aria-label="量价资金筛选"><option value="">全部资金状态</option><option value="pass">量价资金共振</option><option value="div">主买高、主力流出</option><option value="weak">主力流入、价格未涨</option><option value="peak">单日突放量</option><option value="watch">仅留池观察</option></select>
<select id="pattern-filter"''')
sub('每次刷新对 1 日、3 日前 500 名取并集','每次刷新对主买与主力净流入四榜取并集')
sub('且未排雷的标的入池','且量价资金共振、未触发排雷的标的入池')
sub("  const columns = [","""  const tabNames={buy1:'1 日主买',rows:'1 日主力净流入',buy3:'3 日主买',rows3:'3 日主力净流入',selected:'入选'};
  const flowFilter=find('#flow-filter');
  const multiple=v=>v.toFixed(2)+'×';
  const columns = [""")
sub("['industry','行业'],","""['flow_state','资金与量价'],
    ['buy1','1 日主买 / 亿',money],['main1','1 日主力净额 / 亿',money],['active1','1 日主买净额 / 亿',money],
    ['buy3','3 日主买 / 亿',money],['main3','3 日主力净额 / 亿',money],['active3','3 日主买净额 / 亿',money],
    ['flow_ratio','3 日主力净额占流通市值',pct],['ret1','1 日涨幅',pct],['ret3','3 日涨幅',pct],
    ['vol_step','均量比',multiple],['amt_step','均额比',multiple],['peak_vol','单日峰值量比',multiple],['shift','分时重心',pct],['industry','行业'],""")
sub(old.splitlines()[141]+'\n','')
sub("['percentile','三年分位',pct]","['percentile','历史分位',pct]")
sub("days = '1'","days = 'buy1'")
sub("days==='selected'?'入选':days+'日榜'","tabNames[days]")
sub("const filtered = rows.filter(r => (","""const matchFlow=r=>!flowFilter.value || ({pass:r.confirmed,div:r.flow_state?.includes('主买高'),weak:r.flow_state?.includes('价格未涨'),peak:r.peak_vol>=2,watch:r.watch_only})[flowFilter.value];
    const filtered = rows.filter(r => matchFlow(r) && (""")
sub("r.pick && (days==='1'||days==='3')","r.pick && days!=='selected'")
sub("        if (key==='name') {","""        if (key==='flow_state') {
          td.className=r.confirmed?'fund-pass':r.flow_state?.includes('未涨')||r.flow_state?.includes('流出')?'fund-warning':'fund-muted';
          if (r.stale) td.textContent='待复核 · '+r.date;
          if (r.sessions<3) td.append(' · 仅有 '+r.sessions+' 日');
        }
        if (key==='name') {""")
sub('          code.textContent = r.code + suffix;',"""          if (days!=='selected') suffix=' · 第 '+r.rank+' 名';
          code.textContent = r.code + suffix;""")
sub('  patternFilter.onchange=render;', '  flowFilter.onchange=render;\n  patternFilter.onchange=render;')
sub("const next=(days==='selected'?data.selected:days==='1'?data.rows:data.rows3)||[];","const next=data[days]||[];")
sub(s[s.index('    const measure='):s.index('    const sources=')],"""    find('#stock-period').textContent=selected?'四榜合并遴选 · 独立复核留池股':tabNames[days]+'前 500 名';
""")
sub('...(data.rows3||[])','...(data.rows3||[]),...(data.buy1||[]),...(data.buy3||[])')
sub("const source=data.relay?'SXData · Tushare':(sources.join(' / ')||'备用')+'日线（缓存或备用源）';","const source='量价资金共振 '+rows.filter(r=>r.confirmed).length+' 只';")
sub("      days=button.dataset.days;", "      days=button.dataset.days;\n      flowFilter.value='';")
sub('近三个交易日主力净流入金额','近三个交易日主力净额')
p.write_text(s,encoding='utf8')
p=Path('etf_report.html')
h=p.read_text(encoding='utf8')
if old in h:p.write_text(h.replace(old,s),encoding='utf8')
