from ts_probe import *
try:
 init()
 for name in ('moneyflow_ths','moneyflow_dc'):
  z=rpc('tools/call',dict(name=name,arguments=dict(trade_date='20261228',fields=['trade_date','ts_code','name','net_amount','close'])),3)
  print(len(z['content']),str(z['content'][0])[:340].replace(token,'***'))
except Exception as e:print(type(e).__name__)
