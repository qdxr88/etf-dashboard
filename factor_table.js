  function showFlow(r, bar) {
    hideTip();
    const [date, value, detail] = r.flow_days[bar.dataset.day];
    const line = (label, n, unit = '万元') => {
      const decimals = unit === '手' ? 0 : 2;
      const text = n == null ? '—' : n.toLocaleString('zh-CN', {
        signDisplay: 'exceptZero', minimumFractionDigits: decimals, maximumFractionDigits: decimals
      }) + ' ' + unit;
      const cls = n > 0 ? 'fac-pos' : n < 0 ? 'fac-neg' : 'muted';
      return `<div>${label}<span class="${cls}">${text}</span></div>`;
    };
    flowTip.innerHTML = `<div><b></b>${date.slice(0,4)}-${date.slice(4,6)}-${date.slice(6)}</div>` +
      line('资金净流入', value == null ? null : value * 10000) +
      line('净买入量', detail?.net_vol, '手') +
      line('大单净流入', detail?.large) +
      line('大单净买入量', detail?.large_vol, '手') +
      line('特大单净流入', detail?.extra);
    flowTip.querySelector('b').textContent = r.name;
    flowTip.hidden = false;
    const box = bar.closest('.fac-bars').getBoundingClientRect();
    const w = flowTip.offsetWidth, h = flowTip.offsetHeight;
    const x = box.left >= w + 22 ? box.left - w - 12 : box.right + 12;
    flowTip.style.left = Math.max(8, Math.min(x, innerWidth - w - 8)) + 'px';
    flowTip.style.top = Math.max(8, Math.min(box.top + box.height / 2 - h / 2, innerHeight - h - 8)) + 'px';
  }
  const flowBars = (days = []) => {
    if (!days.length) return '—';
    const peak = Math.max(...days.map(([, v]) => Math.abs(v)));
    const bars = Array(5 - days.length).fill('<i title="暂无数据"></i>');
    for (const [index, [date, v]] of days.entries()) {
      const cls = v > 0 ? 'fac-pos' : v < 0 ? 'fac-neg' : 'muted';
      const h = v ? Math.max(2, Math.round(19 * Math.abs(v) / peak)) : v === 0 ? 3 : 0;
      const amount = v == null ? '暂无数据' : v === 0 ? '净额为零' :
        (v > 0 ? '净流入 ' : '净流出 ') + (Math.abs(v) * 10000).toFixed(2) + ' 万元';
      bars.push(`<i class="${cls}" style="--height:${h}px" data-day="${index}" tabindex="0" aria-describedby="${flowTip.id}" aria-label="${date.slice(4,6)}-${date.slice(6)} ${amount}"></i>`);
    }
    return `<span class="fac-bars">${bars.join('')}</span>`;
  };
  const fmtChange = value => {
    const cls = value > 0 ? 'fac-pos' : value < 0 ? 'fac-neg' : 'muted';
    const text = value == null ? '—' : (value > 0 ? '+' : '') + value.toFixed(2) + '%';
    return `<span class="${cls}">${text}</span>`;
  };
  const fmtPct = pct => {
    if (pct == null) return '<span class="muted">—</span>';
    const cls = pct <= 30 ? 'fac-low' : pct >= 80 ? 'fac-high' : '';
    return `<span class="${cls}">${pct.toFixed(1)}%</span>`;
  };
  const fmtValPct = (val, pct) => {
    const vTxt = val != null ? val.toFixed(1) : '—';
    if (pct == null) return `${vTxt}<span class="fac-sub">分位 —</span>`;
    return `${fmtPct(pct)}<span class="fac-sub">当前 ${vTxt}</span>`;
  };

  function flowTotals(days = []) {
    // Sum in units of 100 yuan so opposite flows cancel exactly.
    const amounts = days.map(([, v]) => Number.isFinite(v) ? Math.round(v * 1e6) : null);
    const sum = values => values.reduce((total, v) => total + v, 0);
    const last3 = amounts.slice(-3);
    const full = days.length === 5 && amounts.every(Number.isFinite);
    const large = days.map(([, , d]) => Number.isFinite(d?.large) && Number.isFinite(d?.extra)
      ? Math.round(d.large * 100) + Math.round(d.extra * 100) : null);
    return {
      flow5: full ? sum(amounts) / 1e6 : null,
      large5: large.length === 5 && large.every(Number.isFinite) && sum(large) > 0,
      most: full && amounts.filter(v => v > 0).length >= 3,
      streak: last3.length === 3 && last3.every(v => v > 0),
      turn: amounts.at(-2) < 0 && amounts.at(-1) > 0,
      f1: amounts.at(-1) > 0,
      f3: last3.length === 3 && last3.every(Number.isFinite) && sum(last3) > 0
    };
  }

  function filterFlows(candidates, key) {
    const matches = {
      '': () => true,
      in5: r => r.flow5 > 0,
      out5: r => r.flow5 < 0,
      large5: r => r.flows.large5,
      most: r => r.flows.most,
      streak: r => r.flows.streak,
      turn: r => r.flows.turn,
      f1: r => r.flows.f1,
      f3: r => r.flows.f3,
      both: r => r.flows.f1 && r.flows.f3
    };
    for (const option of flowFilter.options) {
      const label = option.dataset.label ||= option.textContent;
      option.textContent = `${label}（${candidates.filter(matches[option.value]).length}）`;
    }
    return candidates.filter(matches[key]);
  }

  function matchCap(r, key) {
    if (!key) return true;
    const cap = r.cap;
    if (cap == null || !Number.isFinite(cap)) return false;
    if (key === 'lt100') return cap < 100;
    if (key === '100_300') return cap >= 100 && cap <= 300;
    if (key === '300_500') return cap > 300 && cap <= 500;
    if (key === '500_1000') return cap > 500 && cap <= 1000;
    if (key === 'ge1000') return cap >= 1000;
    if (key === 'le300') return cap <= 300;
    if (key === 'le500') return cap <= 500;
    return true;
  }

  function filterCaps(candidates, key) {
    for (const option of capFilter.options) {
      const label = option.dataset.label ||= option.textContent;
      option.textContent = `${label}（${candidates.filter(r => matchCap(r, option.value)).length}）`;
    }
    return candidates.filter(r => matchCap(r, key));
  }

  function bindFlowBars(tr, r) {
      for (const bar of tr.querySelectorAll('.fac-bars [data-day]')) {
        bar.onpointerenter = bar.onfocus = () => showFlow(r, bar);
        bar.onpointerleave = bar.onblur = () => { flowTip.hidden = true; };
        bar.onkeydown = e => { if (e.key === 'Escape') flowTip.hidden = true; };
      }
  }

  function renderRiskReview(data, rows, review) {
    const excluded = data.risk_excluded || [];
    const reminders = r => [...(r.reduction_tips || []), ...(r.unlock_tips || [])];
    const pending = new Map();
    for (const r of rows) {
      const reasons = [...(r.review_notes || []), ...reminders(r)];
      if (!reasons.length) continue;
      if (!pending.has(r.code)) pending.set(r.code, {row: r, reasons: new Set()});
      for (const reason of reasons) pending.get(r.code).reasons.add(reason);
    }
    review.hidden = !data.risk_excluded;
    review.querySelector('summary').textContent =
      `利空复核 · 候选 ${rows.length + excluded.length} 只 · 剔除 ${excluded.length} 只 · 保留待核对 ${pending.size} 只`;
    const reviewLine = (r, label, reasons) => {
      const p = document.createElement('p');
      p.textContent = `${label}　${r.name}（${r.code}）　${reasons.join(' / ')}`;
      return p;
    };
    review.querySelector('div').replaceChildren(
      ...excluded.map(r => reviewLine(r, '剔除', [
        ...r.risks.map(x => x.kind + ' · ' + x.detail),
        ...reminders(r).map(text => '仅供参考 · ' + text)
      ])),
      ...Array.from(pending.values(), ({row, reasons}) => reviewLine(row, '保留待核对', [...reasons]))
    );
  }
