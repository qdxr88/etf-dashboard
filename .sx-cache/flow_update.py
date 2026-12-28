from pathlib import Path
def edit(name, changes):
 p=Path(name)
 s=p.read_text(encoding='utf8')
 for a,b in changes:
  assert a in s,a
  s=s.replace(a,b)
 p.write_text(s,encoding='utf8')
p=Path('stock_screen.py')
s=p.read_text(encoding='utf8')
edit(p,[('def build():','''def publish_screen(report, market):
    """Publish only usable snapshots. Keep the preceding version for recovery."""
    day = report["day"]
    groups = [report[k] for k in ("rows", "rows2", "rows3")]
    if (any(len(group) != RANK_LIMIT for group in groups)
            or not report["universe"] or report["scanned"] < .95 * report["universe"]
            or not report["selected"]):
        raise ValueError("Incomplete screen")
    previous = json.loads(REPORT.read_text(encoding="utf8")) if REPORT.exists() else {}
    if previous.get("day", "") > day:
        raise ValueError("Older market date")
    for group in [*groups, report["selected"]]:
        for row in group:
            amount = market.get(row["code"], {}).get("mainMoney")
            cap = row.get("float_cap")
            row["flow3"] = amount / 1e8 if amount is not None else None
            row["flow_ratio"] = 100 * row["flow3"] / cap if amount is not None and cap and cap > 0 else None
    for row in report["selected"]:
        if row.get("date") != day or any(row.get(k) is None for k in
                ("cap", "float_cap", "flow_ratio", "price", "week", "gain", "gain20", "percentile")):
            raise ValueError("Missing selected stock data")
    if previous:
        stamp = previous.get("updated", "prior").replace(":", "").replace(" ", "_")
        backup = CACHE / "history" / (stamp + ".json")
        if not backup.exists():
            save(backup, previous)
    save(REPORT, report)
    save_pool(report["selected"], day)


def build():'''),('    save_pool(selected, str(day))\n',''),('    save(REPORT, report)\n    try:', '    publish_screen(report, flow_history.market(day, 3, three_day))\n    try:'),('更新未完成，请检查榜单或行情连接。','新数据不完整或行情连接失败，已保留上次数据。'),(s[s.index('    """True on a weekday'):s.index('def snapshot(force=False)')],'''    if now.weekday() >= 5 or now.strftime("%H:%M") < "09:30":
        return False
    hour = min(15, now.hour - int(now.minute < 30))
    slot = now.strftime("%Y-%m-%d") + f" {hour:02d}:30"
    return max(report.get("updated") or "", report.get("restored_at") or "") < slot


'''),('time.time() - last_attempt > 60','time.time() - last_attempt >= 3600')])
edit('etf_dashboard.py',[('Refresh stock screen twice per trading day: 12:00 (midday) and 15:30 (post-close).','Refresh hourly from 09:30 through 15:30 on weekdays.'),('now.strftime("%H:%M") in {"12:00", "15:30"}','9 <= now.hour <= 15 and now.minute == 30'),('stock_snapshot(force=True)','stock_snapshot()'),('个股半日定时刷新','个股每小时刷新检查')])
v=Path('stock_view.html')
old=v.read_text(encoding='utf8')
edit(v,[(old.splitlines()[141],"    ['flow3','3 日主力净流入 / 亿',money],['flow_ratio','占流通市值 / %',pct],"),("sort = 'flow'","sort = 'rank'"),("?'patterns':'flow'","?'patterns':'rank'"),("direction = -1, timer","direction = 1, timer"),("      direction=-1;\n      search.value","      direction=days==='selected'?-1:1;\n      search.value"),("    const visible = key => days==='selected'?key!=='flow':!['flow1','flow2','flow3'].includes(key);\n",""),("      th.hidden=!visible(columns[i][0]);\n",""),("        if (!visible(key)) continue;\n",""),("    button.textContent = label;","    button.textContent = label;\n    if (key==='flow_ratio') button.title='近三个交易日主力净流入金额 ÷ 流通市值 × 100%';"),("      data=await res.json();\n      if (!data.selected) data={busy:data.busy,progress:data.progress,error:data.error};","      const incoming=await res.json();\n      if (data.selected?.length && !incoming.selected?.length) throw Error();\n      data=incoming;"),("+' · 更新于 '+data.updated","+' · 每小时刷新 · 更新于 '+data.updated"),("未配置中转令牌","缓存或备用源")])
p=Path('etf_report.html')
if old in p.read_text(encoding='utf8'):edit(p,[(old,v.read_text(encoding='utf8'))])
edit('test_stock_screen.py',[('test_stock_half_day_schedule','test_stock_hourly_schedule'),('stock_scheduled(mon(12, 0))','stock_scheduled(mon(12, 30))'),('assertFalse(etf_dashboard.stock_scheduled(mon(10, 30)))','assertTrue(etf_dashboard.stock_scheduled(mon(10, 30)))'),('mon(11, 59)','mon(10, 29)'),('mon(15, 29)','mon(12, 29)')])
edit('README.md',[('交易日 12:00 与 15:30 亦会自动触发半日定时刷新','工作日 09:30 至 15:30 每小时自动检查刷新，数据不完整时保留上次结果')])
