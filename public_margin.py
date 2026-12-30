"""Match public ETF financing balances with exchange shares on the disclosure date."""
from datetime import timedelta
from io import BytesIO
import json
import logging
from pathlib import Path

import pandas as pd
import requests


def get(url, params, referer=None):
    r = requests.get(url, params=params, headers={"Referer": referer} if referer else {}, timeout=12)
    r.raise_for_status()
    return r.content


def load_shares(day, exchange, content=None):
    if exchange == "sh":
        data = content or get("https://query.sse.com.cn/commonQuery.do", {
            "isPagination": "true", "pageHelp.pageSize": 10000, "pageHelp.pageNo": 1,
            "pageHelp.beginPage": 1, "pageHelp.cacheSize": 1, "pageHelp.endPage": 1,
            "sqlId": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L", "STAT_DATE": day,
        }, "https://www.sse.com.cn/")
        return {r["SEC_CODE"]: float(r["TOT_VOL"].replace(",", "")) * 10000
                for r in json.loads(data)["result"] if r["STAT_DATE"] == day and r["TOT_VOL"]}
    data = content or get("https://www.szse.cn/api/report/ShowReport", dict(
        SHOWTYPE="xlsx", CATALOGID="scsj_fund_jjgm", TABKEY="tab1",
        txtStart=day, txtEnd=day, jjlb="ETF"),
        "https://www.szse.cn/market/fund/volume/etf/index.html")
    df = pd.read_excel(BytesIO(data), engine="openpyxl")
    return {str(code): float(size) for stamp, code, size in
            df[["日期", "基金代码", "基金规模(份)"]].dropna().values
            if str(stamp)[:10] == day}


def summarize(records, shares):
    days = sorted({r["DATE"][:10] for r in records}, reverse=True)
    if not days:
        return {}
    previous = {r["SCODE"]: r["RZYE"] for r in records if r["DATE"][:10] in days[1:2]}
    result = {}
    for r in records:
        code, balance = r["SCODE"], r["RZYE"]
        if r["DATE"][:10] != days[0] or balance is None:
            continue
        prior = previous.get(code)
        scale = shares.get(code, 0) * (r["SPJ"] or 0)
        result[code] = dict(date=days[0], rzye=balance,
                            change_amt=balance-prior if prior is not None else None,
                            change_pct=(balance/prior-1)*100 if prior else None,
                            ratio_pct=balance/scale*100 if scale > 0 else None)
    return result


def margin_summary(day, codes):
    folder = Path(__file__).resolve().parent / ".tushare-cache" / day.strftime("%Y%m%d")
    folder.mkdir(parents=True, exist_ok=True)
    cache = folder / "public_margin.json"
    old = json.loads(cache.read_text(encoding="utf8")) if cache.exists() else {}
    if old and all(v["ratio_pct"] is not None for v in old.values()):
        return old
    selected = ",".join(f'"{c}"' for c in codes)
    start = day - timedelta(days=14)
    data = get("https://datacenter-web.eastmoney.com/api/data/v1/get", dict(
        reportName="RPTA_WEB_RZRQ_GGMX", columns="DATE,SCODE,RZYE,SPJ,RZJME",
        filter=f"(SCODE in ({selected}))(DATE>='{start}')(DATE<='{day}')", pageSize=2000))
    records = (json.loads(data).get("result") or {}).get("data") or []
    if not records:
        return old
    latest = max(r["DATE"][:10] for r in records)
    shares = {}
    for exchange in ("sh", "sz"):
        try:
            shares.update(load_shares(latest, exchange))
        except Exception as exc:
            logging.warning("基金份额获取失败 %s %s", exchange, type(exc).__name__)
    result = summarize(records, shares)
    for code, item in old.items():
        if code not in result or (result[code]["date"] == item["date"] and result[code]["ratio_pct"] is None):
            result[code] = item
    tmp = cache.with_suffix(".tmp")
    tmp.write_text(json.dumps(result), encoding="utf8")
    tmp.replace(cache)
    return result
