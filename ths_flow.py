"""同花顺个股资金流。按代码稳定分页，按净额排序，不使用默认的涨跌幅排行。"""
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import requests
from bs4 import BeautifulSoup

URL = "https://data.10jqka.com.cn/funds/ggzjl/"


def yuan(value):
    match = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)(亿|万)?元?", value.strip().replace(",", ""))
    if not match:
        raise ValueError("Invalid flow amount")
    return float(match[1]) * {None: 1, "万": 1e4, "亿": 1e8}[match[2]]


def parse_page(html, days, page):
    soup = BeautifulSoup(html, "html.parser")
    nav = soup.select_one(".page_info")
    current, total = map(int, nav.get_text(strip=True).split("/")) if nav else (0,0)
    if current != page or not page <= total <= 200:
        raise ValueError("Invalid pagination")
    table = soup.select_one("table")
    if not table:
        raise ValueError("No funds table")
    names = [h.get_text(strip=True).split("(")[0].split("（")[0] for h in table.select("th")]
    columns = ("股票代码", "股票简称", "最新价", "净额" if days == 1 else "资金流入净额")
    indices = [names.index(name) for name in columns]
    rows = []
    for tr in table.select("tr"):
        cells = [td.get_text(strip=True) for td in tr.select("td")]
        if not cells:
            continue
        code, name, price, money = (cells[i] for i in indices)
        if not re.fullmatch(r"[0-9]{6}", code):
            raise ValueError("Invalid code")
        if money in ("--","-","") or price in ("--","-",""):
            continue
        rows.append(dict(stockNo=code, stockName=name, lastClose=float(price), mainMoney=yuan(money)))
    return total, rows


def fetch(days, page):
    board = "board/3/" if days == 3 else ""
    url = URL + board + f"field/code/order/desc/page/{page}/ajax/1/free/1/"
    res = requests.get(url, headers={"Referer": URL, "User-Agent":"Mozilla/5.0",
                                    "X-Requested-With":"XMLHttpRequest"}, timeout=(4, 9))
    res.raise_for_status()
    try:
        html = res.content.decode("utf8")
    except UnicodeDecodeError:
        html = res.content.decode("gb18030", errors="replace")
    return parse_page(html, days, page)


def collect(days):
    count, rows = fetch(days, 1)
    with ThreadPoolExecutor(3) as workers:
        for start in range(2, count+1, 3):
            for n, chunk in workers.map(lambda i: fetch(days,i), range(start,min(count+1,start+3))):
                if n != count or not chunk:
                    raise ValueError("Incomplete funds page")
                rows.extend(chunk)
    if len(rows)<500 or len({r["stockNo"] for r in rows}) != len(rows):
        raise ValueError("Incomplete funds list")
    return sorted(rows, key=lambda r: (-r["mainMoney"], r["stockNo"]))


def quote_day(rows):
    # The public HTML does not reliably include a session date. Cross-check traded prices.
    sample = {r["stockNo"]:r["lastClose"] for r in rows[:20]}
    symbols = [("sh" if c.startswith("6") else "sz" if c.startswith(("0","3")) else "bj")+c for c in sample]
    res = requests.get("https://qt.gtimg.cn/q="+",".join(symbols),timeout=8)
    res.raise_for_status()
    dates = []
    for line in res.content.decode("gbk","replace").split(";"):
        f = line.split("~")
        if len(f)>30 and f[2] in sample and abs(float(f[3])-sample[f[2]]) <= max(.01,sample[f[2]]*.003):
            dates.append(datetime.strptime(f[30][:8],"%Y%m%d").date())
    if len(dates)<15 or len(set(dates))!=1:
        raise ValueError("Unconfirmed THS trading date")
    return dates[0]


def rankings(pool):
    daily = collect(1)[:500]
    three = collect(3)
    day = quote_day(daily)
    if quote_day(three) != day:
        raise ValueError("Inconsistent THS dates")
    market = {r["stockNo"]: r for r in three}
    if any(r["stockNo"] not in market for r in daily):
        raise ValueError("Incomplete three-day coverage")
    return day, daily, three[:500], market, {}
