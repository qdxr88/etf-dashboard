function createStockCharts(find, indTip, industrySelector) {
  const colors = ['#73dfc9', '#73aaff', '#b49af7', '#ffbc77', '#ef899d', '#c2da78', '#718699'];

  function industryText(label, members, data) {
    const segments = new Map(), themes = new Map(), examples = [];
    let covered = 0;
    for (const row of members) {
      const profile = data.profiles?.[row.code];
      if (!profile) continue;
      covered++;
      const segment = profile.boards?.[2];
      if (segment && !segment.endsWith('板块') && segment !== label)
        segments.set(segment, (segments.get(segment) || 0) + 1);
      if (profile.business && examples.length < 2)
        examples.push(row.name + ' · ' + profile.business);
      for (const tag of new Set(profile.boards)) {
        const relevant = label.includes('电池') ? /固态电池|钠离子电池|锂电池|储能|燃料电池|快充|电解液|磷酸铁锂/ :
          /芯片|半导体|光刻|先进封装|存储|机器人|自动驾驶|无人驾驶|智能座舱|车联网|汽车电子|一体化压铸|网络安全|人工智能|大模型|云计算|工业软件|数据要素|信创|稀土|永磁|钨|锂矿|光伏|风电|储能|固态电池|创新药|医疗器械|生物医药|量子科技|算力|通信|卫星|低空经济/;
        if (tag === label || tag === segment || !relevant.test(tag)) continue;
        if (!themes.has(tag)) themes.set(tag, []);
        themes.get(tag).push(row.name);
      }
    }
    if (!covered) return members.map(r => r.name).join('\u3001');
    const lines = [];
    lines.push(members.map(r => r.name).join('\u3001'));
    const parts = [...segments].sort((a, b) => b[1] - a[1]).slice(0, 4);
    if (parts.length) lines.push('细分行业　' + parts.map(([name, n]) => name + ' ' + n + ' 只').join('、'));
    const tags = [...themes].sort((a, b) => b[1].length - a[1].length);
    for (const [name, names] of tags.slice(0, 3))
      lines.push(name.replace(/概念$/, '') + '概念　' + names.length + ' 只（' + names.slice(0, 2).join('、') + (names.length > 2 ? '等' : '') + '）');
    if (examples.length) lines.push('业务示例\n' + examples.join('\n'));
    if (covered < members.length) lines.push('已取得 ' + covered + ' 只的公司资料');
    return lines.join('\n') || '暂无更细的分类。';
  }

  function showIndTip(group, total, x, y) {
    const [label, count, description] = group;
    const title = document.createElement('b'), note = document.createElement('small');
    title.textContent = label + ' · ' + count + ' 只 · ' + (100 * count / total).toFixed(1) + '%';
    note.textContent = '东方财富 · 概念可重叠，关联概念不代表已量产或形成收入。';
    indTip.replaceChildren(title, description, note);
    indTip.hidden = false;
    indTip.style.left = Math.max(10, x + indTip.offsetWidth + 24 < innerWidth ? x + 14 : x - indTip.offsetWidth - 14) + 'px';
    indTip.style.top = Math.max(10, Math.min(y + 12, innerHeight - indTip.offsetHeight - 10)) + 'px';
  }

  function drawPie(selector, groups, total) {
    const ring = document.createElement('div'), legend = document.createElement('div');
    ring.className = 'stock-ring';
    legend.className = 'stock-legend';
    const center = document.createElement('strong'), unit = document.createElement('small');
    center.textContent = total;
    unit.textContent = total ? '只股票' : '暂无数据';
    center.append(unit);
    ring.append(center);
    let sum = 0;
    const stops = [];
    for (const [index, [label, count, detail]] of groups.entries()) {
      const color = label === '未知' ? '#495665' : colors[index];
      const start = sum;
      sum += count;
      if (count) stops.push(color + ' ' + (100 * start / total) + '% ' + (100 * sum / total) + '%');
      const line = document.createElement('div'), amount = document.createElement('b'), share = document.createElement('span');
      line.style.setProperty('--color', color);
      line.textContent = label;
      amount.textContent = count;
      share.textContent = total ? (100 * count / total).toFixed(1) + '%' : '—';
      if (detail) {
        line.tabIndex = 0;
        line.onpointerenter = e => showIndTip(groups[index], total, e.clientX, e.clientY);
        line.onfocus = () => { const box = line.getBoundingClientRect(); showIndTip(groups[index], total, box.left, box.bottom); };
        line.onpointerleave = line.onblur = () => { indTip.hidden = true; };
      }
      line.append(amount, share);
      legend.append(line);
    }
    if (stops.length === 1) ring.style.background = stops[0].split(' ')[0];
    else if (total) ring.style.background = 'conic-gradient(' + stops.join(',') + ')';
    else legend.textContent = '没有符合条件的股票';
    if (selector === industrySelector && total) {
      ring.onpointerleave = () => { indTip.hidden = true; };
      ring.onpointermove = ring.onpointerdown = e => {
        const box = ring.getBoundingClientRect();
        const x = (e.clientX - box.left) / box.width - .5, y = (e.clientY - box.top) / box.height - .5;
        const radius = Math.hypot(x, y);
        if (radius < .345 || radius > .5) { indTip.hidden = true; return; }
        let offset = ((Math.atan2(x, -y) / (2 * Math.PI) + 1) % 1) * total;
        const group = groups.find(([, n]) => (offset -= n) < 0);
        if (group) showIndTip(group, total, e.clientX, e.clientY);
      };
    }
    find(selector).replaceChildren(ring, legend);
  }

  return function drawCharts(list, data) {
    indTip.hidden = true;
    const industries = new Map();
    let missingIndustry = 0;
    for (const row of list) {
      const name = row.industry?.trim();
      if (!name || name === '-' || name === '未知') missingIndustry++;
      else industries.set(name, (industries.get(name) || 0) + 1);
    }
    const sorted = [...industries].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], 'zh-CN'));
    const top = sorted.slice(0, 6), rest = sorted.slice(6);
    for (const group of top)
      group.push(industryText(group[0], list.filter(r => r.industry?.trim() === group[0]), data));
    if (rest.length) top.push(['其他行业', rest.reduce((n, item) => n + item[1], 0),
      '共 ' + rest.length + ' 个行业，按只数列出前 10 项。\n' + rest.slice(0, 10).map(([name, n]) => name + ' ' + n + ' 只').join('、')]);
    if (missingIndustry) top.push(['未知', missingIndustry, '暂缺行业分类。']);
    drawPie(industrySelector, top, list.length);
  };
}
