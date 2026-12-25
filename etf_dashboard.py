"""Local dashboard for the default ETF watchlist."""
import subprocess
import sys
import webbrowser
import time
from etf_analysis import CHINA_TIME, PRODUCT_NAME, datetime, in_trading_session
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4
from threading import Lock, Thread

ROOT = Path(__file__).resolve().parent
ADDRESS = ("127.0.0.1", 18751)
HOST = "%s:%d" % ADDRESS
URL = "http://" + HOST
busy = Lock()
failed = False


def refresh():
    global failed
    failed = True
    md = ROOT / f".report-{uuid4().hex}.md"
    html = md.with_suffix(".html")
    try:
        subprocess.run([sys.executable, "etf_analysis.py", "--source", "sxdata", "--no-ai",
                        "--output", str(md), "--html", str(html)],
                       cwd=ROOT, check=True, timeout=1200, stdout=subprocess.DEVNULL)
        for report in (md, html):
            report.replace(ROOT / ("etf_report" + report.suffix))
    finally:
        md.unlink(missing_ok=True)
        html.unlink(missing_ok=True)
    failed = False
    print(datetime.now(CHINA_TIME), "行情已更新", flush=True)


def monitor():
    first = True
    while True:
        now = datetime.now(CHINA_TIME)
        if first or in_trading_session(now) or (
                now.weekday() < 5 and now.strftime("%H:%M") in {"09:15","11:30","11:31","15:00","15:01","15:05"}):
            if busy.acquire(False):
                try:
                    refresh()
                except (OSError, subprocess.SubprocessError) as exc:
                    print("刷新失败，保留原报告", exc, flush=True)
                finally:
                    busy.release()
        first = False
        time.sleep(60 - (time.time() - 20) % 60)


class Dashboard(BaseHTTPRequestHandler):
    def log_request(self, *args):
        if self.path != "/status":
            super().log_request(*args)

    def do_GET(self):
        if self.headers.get("Host") == HOST and self.path == "/status":
            self.send_response(200)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            state = "busy" if busy.locked() else "error" if failed else "ok"
            self.wfile.write(f"{state} {(ROOT / 'etf_report.html').stat().st_mtime_ns}".encode())
            return
        if self.headers.get("Host") != HOST or self.path != "/":
            return self.send_error(404)
        page = ROOT / "etf_report.html"
        version = str(page.stat().st_mtime_ns).encode()
        content = page.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(content.replace(b"__VERSION__", version))

    def allowed(self):
        return (self.headers.get("Host") == HOST and self.path == "/refresh"
                and self.headers.get("Origin") in (URL, "null"))

    def reply(self, status):
        self.send_response(status)
        self.send_header("Access-Control-Allow-Origin", self.headers["Origin"])
        self.send_header("Access-Control-Allow-Methods", "POST")
        self.send_header("Access-Control-Allow-Headers", "X-ETF-Refresh")
        self.end_headers()

    def do_OPTIONS(self):
        if not self.allowed():
            return self.send_error(403)
        self.reply(204)

    def do_POST(self):
        if not self.allowed() or self.headers.get("X-ETF-Refresh") != "1":
            return self.send_error(403)
        if not busy.acquire(False):
            return self.reply(409)
        try:
            refresh()
        except (OSError, subprocess.SubprocessError) as error:
            print(error, flush=True)
            return self.reply(502)
        finally:
            busy.release()
        self.reply(204)


if __name__ == "__main__":
    try:
        server = ThreadingHTTPServer(ADDRESS, Dashboard)
    except OSError as error:
        if error.winerror != 10048:
            raise
        print(f"{PRODUCT_NAME}已启动", URL)
        webbrowser.open(URL)
    else:
        with server:
            Thread(target=monitor, daemon=True).start()
            print(f"{PRODUCT_NAME} · 请保持此窗口运行，按 Ctrl+C 停止刷新服务", URL)
            if "--no-browser" not in sys.argv:
                webbrowser.open(URL)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
