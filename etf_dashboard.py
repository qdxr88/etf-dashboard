"""Local dashboard for the default ETF watchlist."""
import subprocess
import market_mcp
import json
import re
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
daily_mode = "--daily" in sys.argv or not market_mcp.configured()
ARCHIVE = ROOT / ".tushare-cache" / "closing"


def coverage(page):
    """Read trading dates from quote cells, never from the report creation time."""
    html = page.read_text(encoding="utf-8")
    dates = re.findall(r'<td>\d+\.\d+<small>(\d{4}-\d\d-\d\d)', html)
    fields = set()
    for code, attrs in re.findall(r'<tr id="etf-(\d+)"([^>]*)>', html):
        for key in re.findall(r'data-(ratio|voltrend|marginchg|marginratio)="', attrs):
            fields.add((code, key))
    return max(dates, default=""), len(dates), fields


def save_close(page, day):
    stamp, count, fields = coverage(page)
    if stamp != day or not count:
        return
    ARCHIVE.mkdir(parents=True, exist_ok=True)
    target = ARCHIVE / (day + ".html")
    if target.exists():
        _, old_count, old_fields = coverage(target)
        if count < old_count or not old_fields.issubset(fields):
            return
    temp = target.with_suffix(".tmp")
    temp.write_bytes(page.read_bytes())
    temp.replace(target)


def active_page():
    current = ROOT / "etf_report.html"
    latest = max(ARCHIVE.glob("????-??-??.html"), default=None)
    if latest is None or not current.exists():
        return latest or current
    day, count, fields = coverage(current)
    if day < latest.stem:
        return latest
    if day == latest.stem:
        _, saved_count, saved_fields = coverage(latest)
        if count < saved_count or not saved_fields.issubset(fields):
            return latest
    return current


def version_of(page):
    return f"{page.stem}-{page.stat().st_mtime_ns}"


def refresh_window(now):
    return now.weekday() < 5 and "09:15" <= now.strftime("%H:%M") <= "15:05"


def stock_scheduled(now):
    """Auto-refresh Tushare因子 once daily at 15:30 on weekdays."""
    return now.weekday() < 5 and now.strftime("%H:%M") == "15:30"


def duckhead_scheduled(now):
    """Auto-scan 我的因子 (A-shares + HK stocks) once daily at 17:00 on weekdays."""
    return now.weekday() < 5 and now.strftime("%H:%M") == "17:00"


def sector_scheduled(now):
    """Auto-refresh 板块追踪 every 30 minutes during trading sessions on weekdays."""
    return now.weekday() < 5 and (
        (in_trading_session(now) and now.minute in (0, 30))
        or now.strftime("%H:%M") in {"11:30", "15:00"}
    )


def backtest_scheduled(now):
    """Auto-refresh 回测 once daily at 17:00 on weekdays."""
    return now.weekday() < 5 and now.strftime("%H:%M") == "17:00"


def scheduled(now, first=False):
    if not refresh_window(now):
        return False
    if first or now.strftime("%H:%M") in {"09:30", "11:30", "15:00", "15:05"}:
        return True
    return in_trading_session(now) and now.minute in (0, 30)


def refresh(manual=False):
    global failed
    start = datetime.now(CHINA_TIME)
    in_window = refresh_window(start)
    if not manual and not in_window:
        return
    failed = True
    md = ROOT / f".report-{uuid4().hex}.md"
    html = md.with_suffix(".html")
    try:
        source = "mcp" if market_mcp.configured() else "tencent"
        cmd = [sys.executable, "etf_analysis.py", "--source", source, "--no-ai",
               "--output", str(md), "--html", str(html)]
        if in_window:
            cmd.append("--require-current")
        try:
            subprocess.run(cmd, cwd=ROOT, check=True, timeout=1200, stdout=subprocess.DEVNULL)
        except subprocess.CalledProcessError as exc:
            if source == "mcp" and exc.returncode != 2:
                print("首选源刷新失败，自动回退腾讯财经行情", flush=True)
                cmd[3] = "tencent"
                subprocess.run(cmd, cwd=ROOT, check=True, timeout=1200, stdout=subprocess.DEVNULL)
            else:
                raise
        if in_window and datetime.now(CHINA_TIME).date() != start.date():
            return
        new_day, new_count, _ = coverage(html)
        cur = active_page()
        old_day, old_count, _ = coverage(cur) if cur.is_file() else ("", 0, set())
        if not new_day or new_count == 0 or new_day < old_day or (new_day == old_day and new_count < old_count):
            print("新行情不如最近交易日完整，保留最近交易日数据", flush=True)
            failed = False
            return
        if start.hour >= 15 or not in_window:
            save_close(html, new_day)
        for report in (md, html):
            report.replace(ROOT / ("etf_report" + report.suffix))
    except subprocess.CalledProcessError as exc:
        if exc.returncode != 2:
            raise
        print("当日行情未齐，保留上次数据", flush=True)
        return
    finally:
        md.unlink(missing_ok=True)
        html.unlink(missing_ok=True)
    failed = False
    print(datetime.now(CHINA_TIME), "行情已更新", flush=True)


def monitor():
    first = True
    while True:
        now = datetime.now(CHINA_TIME)
        if scheduled(now, first):
            if busy.acquire(False):
                try:
                    refresh()
                except (OSError, subprocess.SubprocessError) as exc:
                    print("刷新失败，保留原报告", exc, flush=True)
                finally:
                    busy.release()
        if sector_scheduled(now):
            try:
                from sector_screen import snapshot as sector_snapshot
                sector_snapshot(force=True)
                print(now, "已触发板块追踪每 30 分钟定时刷新", flush=True)
            except Exception as exc:
                print("板块定时刷新触发失败", exc, flush=True)
        if stock_scheduled(now):
            try:
                from tushare_factor_screen import snapshot as stock_snapshot
                stock_snapshot(force=True)
                print(now, "已触发 Tushare因子 15:30 定时刷新", flush=True)
            except Exception as exc:
                print("Tushare因子定时刷新触发失败", exc, flush=True)
        if duckhead_scheduled(now):
            try:
                from duckhead_screen import snapshot as duckhead_snapshot
                duckhead_snapshot(force=True)
                print(now, "已触发我的因子 17:00 定时全市场扫描(A+港股)", flush=True)
            except Exception as exc:
                print("我的因子定时扫描触发失败", exc, flush=True)
        if backtest_scheduled(now):
            try:
                from selection_backtest import snapshot as backtest_snapshot
                backtest_snapshot(force=True)
                print(now, "已触发回测 17:00 定时刷新", flush=True)
            except Exception as exc:
                print("回测定刷新触发失败", exc, flush=True)
        first = False
        time.sleep(60 - (time.time() - 20) % 60)


def _dual_selected_codes():
    """Return sorted stock codes currently selected in BOTH Tushare因子 and 我的因子."""
    def _load_codes(path):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return set()
        items = data.get("rows") or data.get("selected") or []
        return {str(r.get("code") or "").strip() for r in items if isinstance(r, dict) and r.get("code")}
    cache = ROOT / ".tushare-cache"
    ts_codes = _load_codes(cache / "tushare_factors" / "report.json")
    my_codes = _load_codes(cache / "duckhead" / "report.json")
    return sorted(ts_codes & my_codes)


def _attach_industry_urls(snap):
    """Attach clickable Eastmoney sector URLs to each row's industry field."""
    try:
        from sector_screen import load_em_bk_map, resolve_sector_link
        em_map = load_em_bk_map(snap.get("day") or "")
        for key in ("rows", "selected"):
            items = snap.get(key)
            if not isinstance(items, list):
                continue
            out = []
            for r in items:
                if isinstance(r, dict) and r.get("industry") and not r.get("industry_url"):
                    nr = dict(r)
                    _, url = resolve_sector_link(nr["industry"], em_map)
                    nr["industry_url"] = url
                    out.append(nr)
                else:
                    out.append(r)
            snap[key] = out
    except Exception:
        pass
    return snap


class Dashboard(BaseHTTPRequestHandler):
    def stocks(self, force=False):
        from tushare_factor_screen import snapshot
        snap = _attach_industry_urls(dict(snapshot(force)))
        snap["dual_codes"] = _dual_selected_codes()
        payload = json.dumps(snap, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def duckhead(self, force=False):
        from duckhead_screen import snapshot
        snap = _attach_industry_urls(dict(snapshot(force)))
        snap["dual_codes"] = _dual_selected_codes()
        payload = json.dumps(snap, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def backtest(self, force=False):
        from selection_backtest import snapshot
        payload = json.dumps(snapshot(force), ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def sectors(self, force=False):
        from sector_screen import snapshot
        payload = json.dumps(snapshot(force), ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def sector_leaders(self, code):
        from sector_screen import fetch_sector_leaders
        payload = json.dumps(fetch_sector_leaders(code, 5), ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def sector_surveys(self, force=False, start_month="", end_month=""):
        from sector_screen import fetch_inst_surveys
        payload = json.dumps(
            fetch_inst_surveys(30, force=force, start_month=start_month, end_month=end_month),
            ensure_ascii=False,
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def stock_kline(self, code):
        from sector_screen import fetch_stock_kline180
        payload = json.dumps(fetch_stock_kline180(code), ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def log_request(self, *args):
        if self.path != "/status":
            super().log_request(*args)

    def do_GET(self):
        if self.headers.get("Host") == HOST and self.path == "/stocks":
            return self.stocks()
        if self.headers.get("Host") == HOST and self.path == "/duckhead":
            return self.duckhead()
        if self.headers.get("Host") == HOST and self.path == "/backtest":
            return self.backtest()
        if self.headers.get("Host") == HOST and self.path == "/sectors":
            return self.sectors()
        if self.headers.get("Host") == HOST and self.path.startswith("/sector-surveys"):
            from urllib.parse import parse_qs, urlsplit
            qs = parse_qs(urlsplit(self.path).query)
            return self.sector_surveys(
                force=False,
                start_month=(qs.get("start_month") or [""])[0],
                end_month=(qs.get("end_month") or [""])[0],
            )
        leader_m = re.fullmatch(r"/sector-leaders/([A-Za-z0-9_]+)", self.path)
        if self.headers.get("Host") == HOST and leader_m:
            return self.sector_leaders(leader_m[1])
        kline_m = re.fullmatch(r"/stock-kline/([A-Za-z0-9_.]+)", self.path)
        if self.headers.get("Host") == HOST and kline_m:
            return self.stock_kline(kline_m[1])
        if self.headers.get("Host") == HOST and self.path == "/status":
            self.send_response(200)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            state = "busy" if busy.locked() else "error" if failed else "ok"
            if not refresh_window(datetime.now(CHINA_TIME)):
                state = "closed"
            self.wfile.write(f"{state} {version_of(active_page())}".encode())
            return
        snapshot = re.fullmatch(r"/close/(\d{4}-\d{2}-\d{2})", self.path)
        if self.headers.get("Host") != HOST or (self.path != "/" and not snapshot):
            return self.send_error(404)
        page = ARCHIVE / (snapshot[1] + ".html") if snapshot else active_page()
        if not page.is_file():
            return self.send_error(404)
        version = version_of(page).encode()
        content = page.read_bytes()
        # Keep saved reports responsive and serve the current stock panel.
        content = content.replace(b'main{max-width:1450px;margin:auto;padding:38px clamp(14px,4vw,54px)',
                                  b'main{width:100%;margin:auto;padding:38px clamp(10px,2vw,48px)', 1)
        if not snapshot and b'<div id="stocks-view"' in content and b'<div id="etf-view">' in content:
            from etf_analysis import DASHBOARD, backtest_view, duckhead_view, sector_view, stock_view
            start = content.index(b'<div id="stocks-view"')
            end = content.index(b'<div id="etf-view">', start)
            content = content[:start] + (stock_view() + duckhead_view() + sector_view() + backtest_view()).encode() + content[end:]
            if b'href="#duckhead"' not in content:
                content = content.replace(b'<a href="#stocks">\xe4\xb8\xaa\xe8\x82\xa1</a>',
                                          '<a href="#stocks">Tushare因子</a>\n<a href="#duckhead">我的因子</a>\n<a href="#sectors">板块追踪</a>\n<a href="#backtest">回测</a>'.encode(), 1)
            else:
                content = content.replace('<a href="#stocks">个股</a>'.encode(), '<a href="#stocks">Tushare因子</a>'.encode(), 1)
                content = content.replace('<a href="#stocks">钱+体态选妃</a>'.encode(), '<a href="#stocks">Tushare因子</a>'.encode(), 1)
                content = content.replace('<a href="#duckhead">老鸭头</a>'.encode(), '<a href="#duckhead">我的因子</a>'.encode(), 1)
                content = content.replace('<a href="#duckhead">纯体态选妃</a>'.encode(), '<a href="#duckhead">我的因子</a>'.encode(), 1)
                content = content.replace('<a href="#backtest">选妃回测</a>'.encode(), '<a href="#backtest">回测</a>'.encode(), 1)
                if b'href="#sectors"' not in content:
                    content = content.replace('<a href="#duckhead">我的因子</a>'.encode(),
                                              '<a href="#duckhead">我的因子</a>\n<a href="#sectors">板块追踪</a>'.encode(), 1)
                if b'href="#backtest"' not in content:
                    content = content.replace('<a href="#sectors">板块追踪</a>'.encode(),
                                              '<a href="#sectors">板块追踪</a>\n<a href="#backtest">回测</a>'.encode(), 1)
            new_script = DASHBOARD.split('function showMarket()', 1)[1].split('const query =', 1)[0]
            old_start = content.find(b'function showMarket()')
            old_end = content.find(b'const query =', old_start)
            if old_start != -1 and old_end != -1:
                content = content[:old_start] + ('function showMarket()' + new_script).encode() + content[old_end:]
        if not snapshot and b'id="stocks-view"' not in content:
            # A saved closing report may predate market navigation.
            from etf_analysis import DASHBOARD, backtest_view, duckhead_view, sector_view, stock_view
            nav = DASHBOARD.split('<main>', 1)[1].split('<header>', 1)[0]
            script = DASHBOARD.split('function showMarket()', 1)[1].split('const query =', 1)[0]
            styles = DASHBOARD.split('.market-tabs{', 1)[1].split('header{', 1)[0]
            content = content.replace(b'</style>', ('.market-tabs{' + styles + '</style>').encode(), 1)
            injected = (nav.replace('__STOCK_VIEW__', stock_view())
                        .replace('__DUCKHEAD_VIEW__', duckhead_view())
                        .replace('__SECTOR_VIEW__', sector_view())
                        .replace('__BACKTEST_VIEW__', backtest_view()))
            content = content.replace(b'<main>', b'<main>' + injected.encode(), 1)
            content = content.replace(b'</main>', ('</div></main><script>function showMarket()' +
                                                   script + '</script>').encode(), 1)
        if snapshot:
            content = content.replace(b"if (location.origin ===", b"if (false && location.origin ===")
            content = re.sub(b'<button id="refresh".*?</button>',
                             '<a href="/">返回实时看板</a>'.encode(), content)
            content = content.replace(b'id="refreshStatus">', 'id="refreshStatus">收盘存档 · '.encode())
            content = content.replace(b"refreshButton.onclick =", b"if (refreshButton) refreshButton.onclick =")
        # Keep refresh button clickable even when market is closed (only disable while busy).
        content = content.replace(b"refreshButton.disabled = state === 'busy' || state === 'closed';",
                                  b"refreshButton.disabled = state === 'busy';")
        content = content.replace(b"state === 'error' ?",
                                  "state === 'closed' ? '休市 · 已保留最近交易日数据（可手动刷新）' : state === 'error' ?".encode())
        if daily_mode:
            for label in ("交易时段每分钟更新", "日线缓存 · 手动刷新"):
                content = content.replace(label.encode(), "行情检查 · 交易时段每 15 分钟检查".encode())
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
        if (self.path == "/stocks" and self.headers.get("Host") == HOST
                and self.headers.get("Origin") == URL and self.headers.get("X-ETF-Refresh") == "1"):
            return self.stocks(force=True)
        if (self.path == "/duckhead" and self.headers.get("Host") == HOST
                and self.headers.get("Origin") == URL and self.headers.get("X-ETF-Refresh") == "1"):
            return self.duckhead(force=True)
        if (self.path == "/backtest" and self.headers.get("Host") == HOST
                and self.headers.get("Origin") == URL and self.headers.get("X-ETF-Refresh") == "1"):
            return self.backtest(force=True)
        if (self.path == "/sectors" and self.headers.get("Host") == HOST
                and self.headers.get("Origin") == URL and self.headers.get("X-ETF-Refresh") == "1"):
            return self.sectors(force=True)
        if (self.path.startswith("/sector-surveys") and self.headers.get("Host") == HOST
                and self.headers.get("Origin") == URL and self.headers.get("X-ETF-Refresh") == "1"):
            from urllib.parse import parse_qs, urlsplit
            qs = parse_qs(urlsplit(self.path).query)
            return self.sector_surveys(
                force=True,
                start_month=(qs.get("start_month") or [""])[0],
                end_month=(qs.get("end_month") or [""])[0],
            )
        if not self.allowed() or self.headers.get("X-ETF-Refresh") != "1":
            return self.send_error(403)
        if not busy.acquire(False):
            return self.reply(409)
        try:
            refresh(manual=True)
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
