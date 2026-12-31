function createChipRenderer(chipPop, hideOtherTips) {
  const money = n => n.toFixed(2);
  function showChipPopover(r, anchor) {
    hideOtherTips();
    const rect = anchor.getBoundingClientRect();
    if (r.winner_rate == null) {
      chipPop.innerHTML = `<div class="cp-head"><b>${r.name} · ${r.code}</b></div><div class="muted">暂无该股的 Tushare 筹码分布记录（可能为次新股或尚未刷新）。</div>`;
    } else {
      const p = r.price || 0;
      const c5 = r.chip_c5, c15 = r.chip_c15, c50 = r.chip_c50, c85 = r.chip_cost85, c95 = r.chip_c95, avg = r.chip_cost;
      const ptsRaw = [[c5, 5], [c15, 15], [c50, 50], [c85, 85], [c95, 95]].filter(([v]) => v != null && v > 0);
      const minCore = Math.min(...ptsRaw.map(x => x[0]), p || Infinity);
      const maxCore = Math.max(...ptsRaw.map(x => x[0]), p || 0);
      const coreSpan = Math.max(maxCore - minCore, (p || 1) * 0.04);
      const yMin = Math.max(0.01, minCore - coreSpan * 0.14);
      const yMax = maxCore + coreSpan * 0.14;
      const ySpan = Math.max(yMax - yMin, 0.01);
      const knots = [[yMin, 0], ...ptsRaw, [yMax, 100]];
      if (p > yMin && p < yMax) knots.push([p, r.winner_rate]);
      knots.sort((a, b) => a[0] - b[0]);
      const mono = [];
      for (const [x, y] of knots) {
        if (mono.length && Math.abs(x - mono[mono.length - 1][0]) < 1e-6) {
          mono[mono.length - 1][1] = Math.max(mono[mono.length - 1][1], y);
        } else {
          mono.push([x, Math.max(mono.length ? mono[mono.length - 1][1] : 0, y)]);
        }
      }
      const cdf = x => {
        if (x <= mono[0][0]) return 0;
        if (x >= mono[mono.length - 1][0]) return 100;
        for (let i = 1; i < mono.length; i++) {
          if (x <= mono[i][0]) {
            const [x0, y0] = mono[i - 1], [x1, y1] = mono[i];
            return y0 + (y1 - y0) * ((x - x0) / Math.max(x1 - x0, 1e-6));
          }
        }
        return 100;
      };
      const W = 328, H = 196, padT = 14, padB = 14, axisX = 54, barMaxW = 186;
      const plotH = H - padT - padB;
      const toY = v => padT + (1 - (v - yMin) / ySpan) * plotH;
      const bins = 28, step = ySpan / bins, rawMass = [];
      for (let i = 0; i < bins; i++) {
        const bLo = yMin + i * step, bHi = bLo + step;
        rawMass.push({ mid: (bLo + bHi) / 2, mass: Math.max(0, cdf(bHi) - cdf(bLo)) });
      }
      const smooth = rawMass.map((b, i) => ({
        mid: b.mid,
        mass: rawMass[Math.max(0, i - 1)].mass * 0.22 + b.mass * 0.56 + rawMass[Math.min(bins - 1, i + 1)].mass * 0.22
      }));
      const maxMass = Math.max(1e-6, ...smooth.map(b => b.mass));
      const barH = Math.max(3, plotH / bins - 1.4);
      let barsSvg = '';
      for (const b of smooth) {
        const bw = Math.max(2, (b.mass / maxMass) * barMaxW);
        const y = toY(b.mid) - barH / 2;
        const isTrapped = b.mid > p;
        barsSvg += `<rect x="${axisX}" y="${y.toFixed(1)}" width="${bw.toFixed(1)}" height="${barH.toFixed(1)}" rx="2" fill="${isTrapped ? '#ff9694' : '#5bd6bf'}" fill-opacity="${isTrapped ? '0.82' : '0.78'}"/>`;
      }
      let ticksSvg = `<line x1="${axisX}" y1="${padT}" x2="${axisX}" y2="${H - padB}" stroke="#2f4552" stroke-width="1"/>`;
      for (let t = 0; t <= 4; t++) {
        const val = yMax - (ySpan * t / 4), ty = toY(val);
        ticksSvg += `<line x1="${axisX - 3}" y1="${ty.toFixed(1)}" x2="${W - 8}" y2="${ty.toFixed(1)}" stroke="#1e313d" stroke-width="0.7" stroke-dasharray="2,3"/>`;
        ticksSvg += `<text x="${axisX - 6}" y="${(ty + 3.5).toFixed(1)}" text-anchor="end" fill="#8fa5b3" font-size="10">${money(val)}</text>`;
      }
      let linesSvg = '';
      const py = toY(p);
      if (avg && avg >= yMin && avg <= yMax) {
        const ay = toY(avg);
        const labelOffset = Math.abs(ay - py) < 13 ? (ay < py ? -8 : 11) : 3.5;
        linesSvg += `<line x1="${axisX}" y1="${ay.toFixed(1)}" x2="${W - 6}" y2="${ay.toFixed(1)}" stroke="#c2dce8" stroke-width="1" stroke-dasharray="4,3"/>`;
        linesSvg += `<text x="${W - 6}" y="${(ay + labelOffset).toFixed(1)}" text-anchor="end" fill="#c2dce8" font-size="10">均成本 ${money(avg)}</text>`;
      }
      linesSvg += `<line x1="${axisX}" y1="${py.toFixed(1)}" x2="${W - 6}" y2="${py.toFixed(1)}" stroke="#ffd166" stroke-width="1.6"/>`;
      linesSvg += `<rect x="${W - 76}" y="${(py - 8).toFixed(1)}" width="70" height="16" rx="4" fill="#2a2414" stroke="#ffd166" stroke-width="1"/>`;
      linesSvg += `<text x="${W - 41}" y="${(py + 3.5).toFixed(1)}" text-anchor="middle" fill="#ffd166" font-size="10" font-weight="600">现价 ${money(p)}</text>`;
      const svg = `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block;margin:4px 0 6px;background:#0d1820;border:1px solid #223542;border-radius:8px">${ticksSvg}${barsSvg}${linesSvg}</svg>`;
      const trapped = r.chip_trapped ?? (100 - r.winner_rate);
      const zl = r.chip_zone_low, zh = r.chip_zone_high;
      let zoneHtml = '<div class="cp-zone"><b style="color:var(--accent)">上方无明显套牢区</b>（获利盘 ' + r.winner_rate.toFixed(1) + '%，上方筹码轻）</div>';
      if (zl && zh) {
        const lp = p > 0 ? ((zl / p - 1) * 100).toFixed(1) : '0.0';
        const hp = p > 0 ? ((zh / p - 1) * 100).toFixed(1) : '0.0';
        const rangeTxt = zl === zh ? `${money(zl)} 元（+${lp}%）` : `${money(zl)} ~ ${money(zh)} 元（+${lp}% ~ +${hp}%）`;
        zoneHtml = `<div class="cp-zone"><b style="color:var(--up)">上方套牢压力区：${rangeTxt}</b><br><span class="muted">红柱=套牢盘 ${trapped.toFixed(1)}% · 青柱=获利盘 ${r.winner_rate.toFixed(1)}% · 距压力 +${r.chip_headroom != null ? r.chip_headroom.toFixed(1) : '0.0'}%</span></div>`;
      }
      chipPop.innerHTML = `
        <div class="cp-head"><b>${r.name} · ${r.code} 筹码分布</b><span class="muted">${r.chip_date || ''}</span></div>
        ${svg}
        ${zoneHtml}
        <div class="cp-grid">
          <div><span>获利盘：</span><b>${r.winner_rate.toFixed(1)}%</b></div>
          <div><span>平均成本：</span><b>${avg != null ? money(avg) + ' 元' : '—'}</b></div>
          <div><span>70%集中区：</span>${c15 != null && c85 != null ? money(c15) + ' ~ ' + money(c85) : '—'}</div>
          <div><span>90%区间：</span>${c5 != null && c95 != null ? money(c5) + ' ~ ' + money(c95) : '—'}</div>
        </div>`;
    }
    chipPop.hidden = false;
    const pw = chipPop.offsetWidth, ph = chipPop.offsetHeight;
    let left = rect.left, top = rect.bottom + 6;
    if (left + pw > window.innerWidth - 12) left = Math.max(12, window.innerWidth - pw - 12);
    if (top + ph > window.innerHeight - 12) top = Math.max(12, rect.top - ph - 6);
    chipPop.style.left = left + 'px';
    chipPop.style.top = top + 'px';
  }

  return function renderChip(td, r) {
    const val = r.winner_rate;
    td.textContent = '';
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'chip-btn' + (r.chip_excluded || r.chip_risk ? ' risk' : (r.chip_clear ? ' good' : ''));
    if (val != null) {
      const trapped = r.chip_trapped ?? (100 - val);
      const zl = r.chip_zone_low, zh = r.chip_zone_high;
      const topTxt = (zl && zh) ? (zl === zh ? '压力 ' + money(zl) : '压力 ' + money(zl) + '–' + money(zh)) : '远离套牢 · 通畅';
      const tag = r.chip_clear ? '远离套牢' : (r.chip_excluded || r.chip_risk ? '靠近套牢' : '套牢 ' + trapped.toFixed(0) + '%');
      const subTxt = (zl && zh) ? tag + ' · 空间 +' + (r.chip_headroom != null ? r.chip_headroom.toFixed(1) : '0.0') + '%' : '获利 ' + val.toFixed(1) + '%';
      btn.innerHTML = `<span>${topTxt}</span><small>${subTxt}</small>`;
    } else if (r.market === 'HK' || String(r.code || '').endsWith('.HK')) {
      btn.innerHTML = '<span>港股</span><small>无筹码数据</small>';
    } else {
      btn.innerHTML = '<span>查看筹码</span><small>待同步</small>';
    }
    td.onpointerenter = () => showChipPopover(r, btn);
    td.onpointerleave = () => { chipPop.hidden = true; };
    btn.onfocus = () => showChipPopover(r, btn);
    btn.onblur = () => { chipPop.hidden = true; };
    td.append(btn);
    btn.setAttribute('aria-describedby', chipPop.id);
    btn.onkeydown = e => { if (e.key === 'Escape') chipPop.hidden = true; };
  };
}
