import sxfeed as s
folder=s.CACHE/'20261224'
def fetch(c):
    path=folder/f'{c}-m30.json'
    if path.exists():return
    try:
        d=s.api('stk_mins',ts_code=s.e.etf_ts_code(c),freq='30min',start_date='20250523',end_date='20261224')
        if not d.empty:d.to_json(path,orient='split')
        else:print(c,'empty')
    except RuntimeError:print(c,'failed')
with s.ThreadPoolExecutor(5) as pool:list(pool.map(fetch,s.e.WATCHLIST))
