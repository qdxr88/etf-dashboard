from pathlib import Path
def change(a,b):
 global s
 assert a in s,a
 s=s.replace(a,b)
p=Path('stock_screen.py')
s=p.read_text(encoding='utf8')
change('import flow_history','import flow_history\nimport eastmoney_flow')
change('def selected_rows(','''def pool_broken(info, bars, price):
    """Use the current adjusted price scale when the entry session is available."""
    if not price:
        return False
    entry = next((float(b[2]) for b in bars if str(b[0]) == info.get("entry_day")), info.get("entry_price"))
    if entry and price <= .92 * entry:
        return True
    closes = [float(b[2]) for b in bars[-21:]]
    return len(closes) == 21 and all(closes[i] < .97 * sum(closes[i-19:i+1])/20 for i in (19,20))


def selected_rows(''')
change('    # Retain previously picked rows','    # Retain previously picked rows') if False else None
change('    # Retain previously picked stocks within observation window if they haven\'t broken support or triggered exclusions','''    # Review every old holding independently of rank, even if a different pattern triggered.
    for code, info in pool.items():
        if code in selected and pool_broken(info, bars_by_code.get(code, []), selected[code].get("price")):
            del selected[code]''')
change('        if not keep:\n            continue','''        if row["excluded"] or pool_broken(info, bars_by_code.get(code, []), row.get("price")):
            continue''')
change('keep, w_days, w_lim, w_gain = should_retain_watch','_, w_days, w_lim, w_gain = should_retain_watch')
change('"rows", "rows2", "rows3"','"rows", "rows3"')
change('def build():\n    day, daily = ranking(1)','''def flow_lists(pool):
    try:
        day, daily, three, market, quotes = eastmoney_flow.rankings(pool)
        if any(market.get(c, {}).get("mainMoney") is None for c in set(pool) | set(quotes)):
            raise ValueError("Missing three-day flows")
        return day, daily, three, market, quotes, "东方财富"
    except (ValueError, TypeError, KeyError, requests.RequestException):
        flow_history.progress = "东方财富数据不完整，正在读取牛牛股双榜…"
    day, daily = ranking(1)''')
change('    two = flow_history.two_day(day, daily)\n    existing_pool = load_pool()', '''    return day, daily, three_day, flow_history.market(day, 3, three_day), {}, "牛牛股"


def build():
    existing_pool = load_pool()
    flow_history.progress = "正在读取东方财富 1 日和 3 日榜单…"
    day, daily, three_day, market, quotes, flow_source = flow_lists(existing_pool)
    flow_history.progress = flow_source + " · 正在复核双榜及历史入选股…"
    previous = json.loads(REPORT.read_text(encoding="utf8")) if REPORT.exists() else {}
    if str(day) < previous.get("day", ""):
        raise ValueError("Stale rankings")''')
change('daily + two + three_day','daily + three_day')
change('    industries = {}\n    if relay:', '''    industries = {c:q.get("f100") for c,q in quotes.items() if q.get("f100") != "-"}
    if relay and not quotes:''')
change('            industries = dict(zip(basic.symbol, basic.industry.fillna("")))','            industries.update(zip(basic.symbol, basic.industry.fillna("")))')
change('        row["industry"] = industries.get(code)', '''        if quotes and (not data or data.get("adjusted", [[None]])[-1][0] != str(day)):
            try:
                data = download(code, day, start, False)
                save(path, data)
            except (RuntimeError, requests.RequestException, ValueError, KeyError, IndexError, TypeError):
                pass
        row["industry"] = industries.get(code)''')
change('    rows, rows2, rows3 = screen(daily), screen(two), screen(three_day)','    rows, rows3 = screen(daily), screen(three_day)')
change('rows + rows2 + rows3','rows + rows3')
change('    caps = market_caps(str(day), dict.fromkeys(r["code"] for r in all_rows))','''    caps = {}
    for code, q in quotes.items():
        cap, floating = (eastmoney_flow.number(q.get(k)) for k in ("f20","f21"))
        if cap and floating:
            caps[code] = dict(cap=cap/1e8, float_cap=floating/1e8)
    if missing := [c for c in codes if c not in caps]:
        caps.update(market_caps(str(day), missing))''')
change('    risk_map = stock_risks.screen_risks', '    flow_history.progress = "正在复核入选股及风险公告…"\n    risk_map = stock_risks.screen_risks')
change('selected_rows(rows, rows2, rows3, retained_rows','selected_rows(rows, (), rows3, retained_rows')
change('    union = {r["code"]: r for r in all_rows}', '''    # Suspensions and missing responses are not technical exits.
    old = {r["code"]: r for r in previous.get("selected", [])}
    pending = {c for c in existing_pool if metrics[c].get("date") != str(day)
               or not caps.get(c, {}).get("float_cap") or not caps.get(c, {}).get("cap")
               or not metrics[c].get("price") or not metrics[c].get("count", 0) >= 61}
    if pending - old.keys():
        raise ValueError("Incomplete holding review")
    selected = [r for r in selected if r["code"] not in pending]
    selected.extend(dict(old[c], stale=True, retained=True, watch_only=True, periods=[]) for c in sorted(pending))
    union = {r["code"]: r for r in all_rows}''')
change('rows=rows, rows2=rows2, rows3=rows3','rows=rows, flow_source=flow_source, rows3=rows3')
change('publish_screen(report, flow_history.market(day, 3, three_day))','publish_screen(report, market)')
change('            amount = market.get','            if row.get("stale"):\n                continue\n            amount = market.get')
change('        if row.get("date") != day or any','        if row.get("stale"):\n            continue\n        if row.get("date") != day or any')
change('        lock.release()\n\n\ndef refresh_due','        flow_history.progress = ""\n        lock.release()\n\n\ndef refresh_due')
p.write_text(s,encoding='utf8')
