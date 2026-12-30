from pathlib import Path
p=Path('stock_view.html')
s=p.read_text(encoding='utf8').replace('#stock-total{','#stocks-view .matches{white-space:normal;min-width:10em;max-width:24em;line-height:1.7}\n#stock-total{')
s=s.replace('1 日</span>主力净流入前 200 名','1 日主力净流入前 200 名</span>')
s=s.replace('<button data-days="3"', '<button data-days="2" aria-pressed="false">2 日前 200</button>\n<button data-days="3"')
s=s.replace('<button data-group="pick" aria-pressed="false">缩量企稳入选</button>', '''<button data-days="selected" aria-pressed="false">入选</button>
<select id="pattern-filter" aria-label="按命中形态筛选"><option value="">全部形态</option></select>''')
s=s.replace('名称、代码或行业','名称、代码、行业或形态')
s=s[:s.index('<details>')]+'''<details><summary>形态筛选规则与数据说明</summary>
<p>每次刷新对 1 日和 2 日前 200 名取并集，按代码去重。最新日线命中任一形态即入选，同一标的列出所有命中项。3 日榜单独展示。2 日榜按牛牛股最近两个交易日主力净流入之和排序。入选表的金额只展示进入对应前 200 名的榜单，未上榜显示 —。</p>
<p>以下是对示意图的量化近似。放量默认取成交量达到此前 5 日均量的 1.5 倍，倍量取 2 倍。大阳或大阴按实体相对开盘价至少 3% 计算。只比较量价，不判断基本面、消息面或资金意图。</p>
<p><b>趋势</b>　均线多头排列要求 5、10、20、60 日均线依次降低且同时上行发散。首次回踩按多头排列后低点进入 10 或 20 日线附近并收复判断。金叉起步看 5 日线上穿 10 日线且收涨，金叉共振另需近 5 日内 MACD 金叉和当日突破 20 日平台。周线突破按最近两个已收完的周五周线收盘从下方上穿 60 周均线，少于 61 周跳过此项。</p>
<p><b>反转</b>　W 底、三重底要求相邻低点相差不超过 3%，头肩底要求头部低于两肩至少 3%，均需放量突破颈线。圆弧底比较 40 日分段均价，V 形反转要求急跌至少 8% 后在 4 日内连续回升至少 6%。</p>
<p><b>整理突破</b>　检查杯柄、牛旗、箱体、三角形、上升楔形、VCP 波动收敛和倍量突破平台。杯深 10%–33%，柄部回撤 5%–10%。箱体和三角形按 10、15、20、30 日区间分段比较高低点。</p>
<p><b>量价与均线</b>　检查地量见地价后放量、5–10 根温和放量小阳线、量价齐升、缩量回踩、老鸭头、一阳穿三线、N 字起步、N 字涨停、涨停回马枪和涨停板突破。涨停按板块常规幅度及收盘封板近似识别，特殊交易日可能有偏差。</p>
<p><b>短线组合</b>　检查旭日东升、多方炮、红三兵、启明星、阳包阴及阳线确认的低位孕线。底背离、一年分位、两周内单日涨超 5% 仅供对照，不影响入选。一周和两周按 5 和 10 个交易日计算。数据不足跳过对应形态，缺少当日日线不入选。技术形态不保证后续涨幅。</p>
</details>
''' + s[s.index('<script>'):]
s=s.replace("const groups = [...panel.querySelectorAll('[data-group]')];","const patternFilter = find('#pattern-filter');")
s=s.replace("['name','股票'],['flow','净流入 / 亿',money],['industry','行业'],","""['name','股票'],['patterns','命中形态',v=>v.join(' · ')||'—'],['industry','行业'],
    ['flow','净流入 / 亿',money],['flow1','1 日净流入 / 亿',money],['flow2','2 日净流入 / 亿',money],""")
s=s.replace("['percentile','一年分位',pct],['pick','筛选',b=>b?'入选':'—'],","['percentile','一年分位',pct],").replace("['stable','缩量企稳',yes],","").replace("group = 'all', ","")
s=s.replace('function render() {','function render() {')
a=s.index('    groups.forEach')
b=s.index('    headers.forEach',a)
s=s[:a]+"""    const visible = key => days==='selected'?key!=='flow':!['flow1','flow2'].includes(key);
"""+s[b:]
s=s.replace('      if (columns[i]', '      th.hidden=!visible(columns[i][0]);\n      if (columns[i]')
s=s.replace("(group==='all'||r[group])","(!patternFilter.value||r.patterns.includes(patternFilter.value))").replace("r.code,r.industry]","r.code,r.industry,...r.patterns]")
s=s.replace('const x=a[sort], y=b[sort];',"""if (sort==='patterns') return direction*(a.patterns.length-b.patterns.length)||a.rank-b.rank;
      const x=a[sort], y=b[sort];""")
s=s.replace("if (r.pick) tr.className='selected';","if (r.pick && days!=='selected') tr.className='selected';")
s=s.replace('        const td = tr.insertCell()', '        if (!visible(key)) continue;\n        const td = tr.insertCell()')
s=s.replace("code.textContent = r.code;","code.textContent = r.code+(r.periods?' · '+r.periods.join(' / ')+' 日':'');")
s=s.replace("if ((key==='pick'||key==='stable'||key==='bottom') && value) td.className='good';","""if (key==='patterns') td.className='matches'+(value.length?' good':'');
        if (key==='bottom' && value) td.className='good';""")
s=s[:s.index('  for (const button of groups)')]+"""  patternFilter.onchange=render;
"""+s[s.index('  search.oninput'):]
s=s.replace("const next=(days==='1'?data.rows:data.rows3)||[];","""const next=(days==='selected'?data.selected:days==='1'?data.rows:data['rows'+days])||[];
    const selected=days==='selected';
    find('[data-days="selected"]').textContent='入选 '+(data.selected||[]).length;""")
s=s.replace('      rows=next;','''      rows=next;
      const chosen=patternFilter.value;
      const names=[...new Set(rows.flatMap(r=>r.patterns))].sort((a,b)=>a.localeCompare(b,'zh-CN'));
      patternFilter.replaceChildren(new Option('全部形态',''), ...names.map(name=>new Option(name,name)));
      if (!reset && names.includes(chosen)) patternFilter.value=chosen;''')
s=s.replace("find('#stock-period').textContent=days+' 日';","""find('#stock-period').textContent=selected?'1 日和 2 日榜合并去重 · 形态入选':days+' 日主力净流入前 200 名';""")
a=s.index('    meta.textContent=(data.day')
b=s.index('  }\n  for (const button of periods)',a)
s=s[:a]+"""    const coverage=selected?'已扫描 '+data.scanned+'/'+data.universe+' 只 · 入选 '+rows.length+' 只':source+' · 当日日线 '+count+'/'+rows.length;
    meta.textContent=(data.day?data.day+' · '+coverage+' · 更新于 '+data.updated+'  ':'')+
      (data.busy?(data.progress||'正在更新榜单并匹配形态…'):data.error||(data.day?'':'正在加载榜单与日线…'));
"""+s[b:]
s=s.replace("      group='all';\n      sort='flow';","      sort=days==='selected'?'patterns':'flow';")
s=s.replace("    if (!rows.length) meta.textContent", "    if (force) meta.textContent='正在更新榜单并匹配形态…';\n    else if (!rows.length) meta.textContent")
s=s.replace('      data=await res.json();','      data=await res.json();\n      if (!data.selected) data.rows=data.rows3=[];')
p.write_bytes(s.encode())

