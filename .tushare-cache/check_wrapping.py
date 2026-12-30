from pathlib import Path
import json,subprocess, tempfile, requests
from http.server import HTTPServer,BaseHTTPRequestHandler
from threading import Thread
u='http://127.0.0.1:18751/'
page=requests.get(u).content.decode()
data=requests.get(u+'stocks').json()
assert data['day']=='2026-12-28'
script="""<script>
const timer=setInterval(()=>{
 const p=document.getElementById('stocks-view');
 if(!p.querySelector('tbody tr'))return;
 clearInterval(timer);
 const result=[];
 for(const b of p.querySelectorAll('[data-days]')){
 b.click();
 const cells=[...p.querySelectorAll('tbody td:nth-child(3)')];
 const bad=cells.filter(td=>td.scrollWidth>td.clientWidth+1);
 result.push([b.dataset.days,cells.length,bad.length,cells.filter(td=>td.closest('tr').textContent.match(/601899|600036|000001/)).map(td=>[td.clientWidth,td.scrollWidth,td.clientHeight])]);
 }
 const node=document.createElement('pre');node.id='check';node.textContent=JSON.stringify(result);document.body.replaceChildren(node);
},250)
</script>"""
class H(BaseHTTPRequestHandler):
 def do_GET(self):
  body=page.replace('</body>',script+'</body>') if self.path=='/' else json.dumps(data if self.path=='/stocks' else {})
  self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8' if self.path=='/' else 'application/json'); self.end_headers(); self.wfile.write(body.encode())
srv=HTTPServer(('127.0.0.1',0),H)
Thread(target=srv.serve_forever,daemon=True).start()
with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
 dom=subprocess.run([r'C:\Program Files\Google\Chrome\Application\chrome.exe','--headless','--disable-gpu','--no-first-run','--user-data-dir='+tmp,'--virtual-time-budget=3500','--dump-dom','http://127.0.0.1:'+str(srv.server_port)+'/#stocks'],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=80).stdout.decode('utf8','replace')
 from bs4 import BeautifulSoup
 soup=BeautifulSoup(dom,'html.parser')
 print(soup.select_one('#check'),soup.select_one('#stock-meta'))
