import sys, pathlib, uuid
sys.path.insert(0,str(pathlib.Path.cwd()))
import etf_dashboard as d
def daily():
    d.failed = True
    temp = d.ROOT / ('.report-' + uuid.uuid4().hex + '.html')
    try:
        d.subprocess.run([sys.executable,'etf_analysis.py','--source','tencent','--no-ai','--html',str(temp)],check=True,timeout=1200)
        temp.replace(d.ROOT / 'etf_report.html')
        d.failed = False
    finally:
        temp.unlink(missing_ok=True)
d.refresh = daily
with d.ThreadingHTTPServer(d.ADDRESS,d.Dashboard) as server:
    server.serve_forever()
