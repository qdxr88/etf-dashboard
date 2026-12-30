from ts_probe import *
root=Path('.sx-cache/tushare_funds')
root.mkdir(exist_ok=True)
def pull(key,name,**args):
 try:
  z=rpc('tools/call',dict(name=name,arguments=args),3)
  text=z['content'][0]['text']
  if not text.startswith('['):print(text.replace(token,'***')[:125]);return
  rows=json.loads(text)
  print(key,len(rows),len(set(r['ts_code'] for r in rows)),str(rows[0])[:210] if rows else '')
  if rows:(root/(key+'.json')).write_text(text,encoding='utf8')
 except Exception as e:print(type(e).__name__)
init()
for d in ['20261228','20261225','20261224']:
 pull(d,'moneyflow',trade_date=d,fields=['trade_date','ts_code','net_mf_amount','buy_lg_amount','sell_lg_amount','buy_elg_amount','sell_elg_amount'])
pull('names','stock_basic',list_status='L',fields=['ts_code','name','industry'])
pull('daily','daily',trade_date='20261228',fields=['ts_code','close','vol','open','high','low','pre_close','trade_date'])
