"""Public A-share announcements and major negative risk screening."""
import json
import re
import time
from io import BytesIO
from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent / ".tushare-cache" / "stocks" / "notices"
INDEX = "https://np-anotice-stock.eastmoney.com/api/security/ann"
INDEX_VERSION = 3
WATCH = re.compile(
    "减持|立案|退市|破产|风险警示|行政处罚|调查终结|上市流通|解除限售|解禁|"
    "警示函|责令改正|监管警示|监管谈话|通报批评|公开谴责|纪律处分|"
    "终止协议|终止合作|终止代理|终止经销|终止.*重大资产重组|"
    "司法冻结|轮候冻结|司法拍卖|业绩预亏|预亏|首亏|续亏"
)

REDUCTION_MIN_PCT = 0.5
REDUCTION_HORIZON_DAYS = 30
REDUCTION_PLAN = re.compile(r"减持.*(?:预披露|计划)|拟减持")
REDUCTION_IGNORE = re.compile(r"不减持|届满|完成|结果|终止|中止|进展|实施情况|触及|权益变动|取消|撤销|未实施|回购股份")
REDUCTION_DONE = re.compile(r"减持.*(?:届满|完成|结果|终止|中止|实施完毕)|(?:提前终止|终止|中止).*减持")

UNLOCK_WINDOW_DAYS = 30
UNLOCK_TITLE = re.compile(r"(?:限售|解除限售|解禁|发行.*股份|发行股票|战略配售|网下配售).*上市流通|解除限售.*公告|限售股.*解禁")
UNLOCK_IGNORE = re.compile(r"债券|可转债|基金|ETF|权证|核查意见|法律意见|保荐|独立财务顾问|回购注销|注销")

INVESTIGATION = re.compile(r"立案告知书|立案调查")
INVESTIGATION_DONE = re.compile(r"调查终结|结案|撤案|不予立案|解除立案")
PENALTY = re.compile(r"行政处罚(?:事先)?告知书|行政处罚决定书")
REGULATORY_ACTION = re.compile(r"警示函|责令改正|监管警示|监管谈话|通报批评|公开谴责|纪律处分")
CONTRACT_TERMINATION = re.compile(
    r"终止.*(?:协议|合作|代理|经销|合同|重大资产重组)|解除.*(?:独家|经销|代理|合作).*协议"
)
CONTRACT_IGNORE = re.compile(
    r"减持|回购|激励|持股计划|委托理财|理财|担保|募投|募集资金|租赁|关联交易|"
    r"向特定对象发行|定增|协议转让|协议受让|转让.*股份|受让.*股份|中止"
)
JUDICIAL_FREEZE = re.compile(r"司法冻结|轮候冻结|司法拍卖|强制平仓|违约处置")
JUDICIAL_IGNORE = re.compile(r"解除.*冻结|破产企业财产处置专用账户")
LOSS_WARNING = re.compile(r"业绩预亏|预计亏损|首亏|续亏")
SEVERE_RISK = re.compile(
    r"实施(?:退市|其他)风险警示|可能被终止上市|终止上市|申请破产重整|被申请破产|受理.*破产重整|公司.*破产清算"
)
SEVERE_IGNORE = re.compile(r"撤销.*风险警示|解除.*风险警示|破产企业财产处置专用账户|基金.*清算")

CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6,
          "七": 7, "八": 8, "九": 9, "十": 10, "十五": 15, "二十": 20, "三十": 30}


def _to_int(token):
    if token.isdigit():
        return int(token)
    if token in CN_NUM:
        return CN_NUM[token]
    if token.startswith("十") and len(token) == 2 and token[1] in CN_NUM:
        return 10 + CN_NUM[token[1]]
    return None


def request(url, **params):
    for attempt in range(3):
        try:
            res = requests.get(url, params=params, timeout=(4, 10))
            res.raise_for_status()
            payload = res.json()
            if not payload.get("success") or not payload.get("data"):
                raise ValueError("Announcement data unavailable")
            return payload["data"]
        except (requests.RequestException, ValueError):
            if attempt == 2:
                raise
            time.sleep(1 + attempt)


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
    tmp.replace(path)


def announcements(codes, today, *, fresh=False, hk=False):
    fresh = fresh or hk
    codes = sorted(set(codes))
    if not codes:
        return {}
    start = today - timedelta(days=180)
    path = ROOT / "index.json"
    cached_items = {}
    if not fresh and path.exists():
        try:
            cached = json.loads(path.read_bytes())
            if (cached.get("version") == INDEX_VERSION and cached.get("day") == str(today)
                    and time.time() - path.stat().st_mtime < 3600):
                cached_items = cached.get("items", {})
        except (ValueError, OSError):
            cached_items = {}
    missing = [c for c in codes if c not in cached_items]
    items = {c: cached_items[c] for c in codes if c in cached_items}
    if missing:
        for c in missing:
            items[c] = []
        for offset in range(0, len(missing), 80):
            batch = missing[offset:offset+80]

            def page(n):
                return request(INDEX, sr=-1, page_size=100, page_index=n, ann_type="H" if hk else "A",
                               stock_list=",".join(c.removesuffix(".HK") for c in batch), begin_time=str(start), end_time=str(today))

            first = page(1)
            total = first["total_hits"]
            rows = list(first["list"])
            if total > 100:
                with ThreadPoolExecutor(3) as pool:
                    for result in pool.map(page, range(2, (total+99)//100+1)):
                        rows.extend(result["list"])
            if len(rows) != total or len({r["art_code"] for r in rows}) != total:
                raise ValueError("Incomplete announcement pages")
            for row in rows:
                title = row["title"]
                if hk:
                    title = title.translate(str.maketrans("訴訟減計劃進展累計無關於結達標準", "诉讼减计划进展累计无关于结达标准"))
                if not WATCH.search(title) and not (fresh and re.search(
                        r"强制平仓|违约处置|预计亏损|终止上市|重大合同终止|终止重大合同|解除.*合作协议|"
                        r"诉讼|仲裁|主要银行账户被冻结|控股股东非经营性资金占用|"
                        r"否定意见|无法表示意见|减持进展|(?:季度|半年[度]?|年度)报告$", title)):
                    continue
                for security in row["codes"]:
                    code = security["stock_code"] + (".HK" if hk else "")
                    if code in batch and re.fullmatch(r"AN[0-9]+", row["art_code"]):
                        items[code].append(dict(day=row["notice_date"][:10], title=title, id=row["art_code"]))
        merged = dict(cached_items, **items)
        if not fresh:
            save(path, dict(version=INDEX_VERSION, day=str(today), codes=sorted(merged), items=merged))
    return items


@lru_cache(maxsize=1)
def organisations():
    r = requests.get("https://www.cninfo.com.cn/new/data/szse_stock.json", timeout=12)
    r.raise_for_status()
    return {row["code"]: row["orgId"] for row in r.json()["stockList"]}


def content(code, notice):
    from pypdf import PdfReader
    path = ROOT / (notice["id"] + ".json")
    if path.exists():
        return json.loads(path.read_bytes())
    day = date.fromisoformat(notice["day"])
    orgs = organisations()
    if code not in orgs:
        raise ValueError("Unknown organisation")
    resp = requests.post("https://www.cninfo.com.cn/new/hisAnnouncement/query",
                         data=dict(pageNum=1, pageSize=50, column="szse", tabName="fulltext",
                                   stock=code + "," + orgs[code], isHLtitle="false",
                                   seDate=f"{day - timedelta(days=1)}~{day + timedelta(days=1)}"), timeout=10)
    resp.raise_for_status()
    title = re.sub(r"\W", "", notice["title"].split(":", 1)[-1])
    matches = [a for a in resp.json()["announcements"] or [] if a["secCode"] == code and
               re.sub(r"\W", "", a["announcementTitle"]) == title]
    if len(matches) != 1 or not re.fullmatch(r"finalpage/[\d-]+/\d+\.pdf", matches[0]["adjunctUrl"], re.I):
        raise ValueError("Ambiguous announcement")
    url = "https://static.cninfo.com.cn/" + matches[0]["adjunctUrl"]
    resp = requests.get(url, timeout=12)
    resp.raise_for_status()
    pdf = PdfReader(BytesIO(resp.content))
    text = "".join(p.extract_text() or "" for p in pdf.pages[:6])
    text = re.sub(r"\s+", "", text).replace("％", "%").replace("，", ",")
    if len(text) < 100:
        raise ValueError("Missing PDF text")
    save(path, text)
    return text


def parse_reduction_window(text, notice_day):
    """Extract (start_date, end_date) of a shareholding reduction plan."""
    min_start = notice_day - timedelta(days=5)
    date_pat = r"(20\d{2})[年/-](\d{1,2})[月/-](\d{1,2})日?"
    for match in re.finditer(date_pat + r"起?(?:至|～|~|—|-|到)" + date_pat, text):
        try:
            start = date(int(match[1]), int(match[2]), int(match[3]))
            end = date(int(match[4]), int(match[5]), int(match[6]))
        except ValueError:
            continue
        if min_start <= start <= end and (end - start).days <= 370:
            return start, end
    rel = re.search(
        r"(?:公告|披露)之日起(?:(\d+|[一二两三四五六七八九十]+)个交易日)?后的?(\d+|[一二两三四五六七八九十]+)个月内",
        text,
    )
    if rel:
        delay = _to_int(rel[1]) if rel[1] else 0
        months = _to_int(rel[2])
        if delay is not None and months:
            start = notice_day + timedelta(days=round(delay * 1.45) + (1 if delay else 0))
            end = start + timedelta(days=months * 31)
            return start, end
    return None


def parse_reduction_pct(text):
    """Extract maximum planned reduction percentage of total share capital."""
    # Remove regulatory boilerplate about 90-day limits (e.g. 1% bidding / 2% block trade).
    cleaned = re.sub(r"[^。；]*?(?:任意)?连续90(?:个)?(?:自然)?日[^。；]*[。；]?", "", text)
    patterns = (
        r"(?:计划减持比例|拟减持比例|减持比例)[^\d%]{0,12}(\d+(?:\.\d+)?)%",
        r"(?:拟减持|计划减持|减持(?:本公司|公司)?股份(?:合计)?|合计减持(?:本公司|公司)?股份)[^。；]{0,60}?"
        r"(?:不超过|不高于|比例(?:为)?|总股本(?:比例)?(?:的)?|股份总数(?:的)?)[^\d%]{0,8}(\d+(?:\.\d+)?)%",
        r"(?:不超过|不高于)(?:公司|本公司)?(?:总股本|股份总数)(?:比例)?(?:的)?(\d+(?:\.\d+)?)%",
        r"不超过[\d,.]+万?股[^\d%]{0,20}?(\d+(?:\.\d+)?)%",
    )
    values = []
    for pat in patterns:
        for match in re.finditer(pat, cleaned):
            val = float(match[1])
            if 0 < val <= 50:
                values.append(val)
    return max(values) if values else None


def parse_unlock_date(text, notice_day):
    """Extract the restricted-share unlock listing date."""
    pat = r"(?:上市流通日期?|解除限售日期?|解禁日期?)[^。；\n]{0,20}?(20\d{2})[年/-](\d{1,2})[月/-](\d{1,2})日?"
    for match in re.finditer(pat, text):
        try:
            unlock_day = date(int(match[1]), int(match[2]), int(match[3]))
        except ValueError:
            continue
        if notice_day - timedelta(days=5) <= unlock_day <= notice_day + timedelta(days=30):
            return unlock_day
    return None


def parse_unlock_pct(text):
    """Extract unlocked shares as a percentage of total share capital."""
    patterns = (
        r"本次(?:申请)?(?:解除限售|上市流通|解禁)[^。；]{0,80}?占(?:公司|本公司)?(?:总股本|股份总数)(?:比例)?(?:的|为)?[^\d%]{0,6}(\d+(?:\.\d+)?)%",
        r"(?:解除限售|上市流通)(?:股份)?(?:数量|总数)[^。；]{0,60}?占(?:公司|本公司)?(?:总股本|股份总数)(?:比例)?(?:的|为)?[^\d%]{0,6}(\d+(?:\.\d+)?)%",
        r"本次(?:解除限售|上市流通|解禁)[^。；]{0,60}?比例(?:为|约)?[^\d%]{0,6}(\d+(?:\.\d+)?)%",
    )
    values = []
    for pat in patterns:
        for match in re.finditer(pat, text):
            val = float(match[1])
            if 0 < val <= 100:
                values.append(val)
    return max(values) if values else None


def evaluate_stock(code, name, notices, today, fetch_content=content, *, min_reduction=REDUCTION_MIN_PCT,
                   all_plans=False):
    """Return a list of active major negative risk dicts for one stock."""
    risks = []
    if name and "ST" in name.upper():
        risks.append(dict(kind="风险警示", day=str(today), detail="ST / *ST 风险警示标的"))

    ordered = sorted(notices, key=lambda n: n["day"], reverse=True)

    # 1. Active CSRC investigation (not yet concluded)
    done_inv_days = [n["day"] for n in ordered if INVESTIGATION_DONE.search(n["title"])]
    latest_inv_done = max(done_inv_days, default="")
    for n in ordered:
        if INVESTIGATION.search(n["title"]) and not INVESTIGATION_DONE.search(n["title"]):
            if n["day"] > latest_inv_done:
                risks.append(dict(kind="立案调查", day=n["day"], title=n["title"],
                                  detail=f"{n['day']} 证监会立案调查"))
                break

    # 2. Recent administrative penalty or regulatory sanction (within 180 days)
    penalty_cutoff = str(today - timedelta(days=90))
    for n in ordered:
        if n["day"] >= penalty_cutoff and PENALTY.search(n["title"]):
            risks.append(dict(kind="行政处罚", day=n["day"], title=n["title"],
                              detail=f"{n['day']} 收到行政处罚告知/决定"))
            break

    reg_cutoff = str(today - timedelta(days=180))
    for n in ordered:
        if n["day"] >= reg_cutoff and REGULATORY_ACTION.search(n["title"]):
            short = n["title"].split(":", 1)[-1]
            risks.append(dict(kind="监管警示", day=n["day"], title=n["title"],
                              detail=f"{n['day']} {short}"))
            break

    # 3. Delisting / risk warning / bankruptcy restructuring
    for n in ordered:
        title = n["title"]
        if SEVERE_RISK.search(title) and not SEVERE_IGNORE.search(title):
            short = title.split(":", 1)[-1]
            risks.append(dict(kind="重大风险", day=n["day"], title=title,
                              detail=f"{n['day']} {short}"))
            break

    # 3b. Major contract/cooperation/offering termination (within 90 days)
    term_cutoff = str(today - timedelta(days=90))
    for n in ordered:
        if n["day"] < term_cutoff:
            break
        title = n["title"]
        if CONTRACT_TERMINATION.search(title) and not CONTRACT_IGNORE.search(title):
            short = title.split(":", 1)[-1]
            risks.append(dict(kind="重大终止", day=n["day"], title=title,
                              detail=f"{n['day']} {short}"))
            break

    # 3c. Judicial share freeze / auction (within 120 days)
    freeze_cutoff = str(today - timedelta(days=120))
    for n in ordered:
        if n["day"] < freeze_cutoff:
            break
        title = n["title"]
        if JUDICIAL_FREEZE.search(title) and not JUDICIAL_IGNORE.search(title):
            short = title.split(":", 1)[-1]
            risks.append(dict(kind="司法冻结", day=n["day"], title=title,
                              detail=f"{n['day']} {short}"))
            break

    # 3d. Earnings loss warning notice (within 120 days)
    loss_cutoff = str(today - timedelta(days=120))
    for n in ordered:
        if n["day"] < loss_cutoff:
            break
        title = n["title"]
        if LOSS_WARNING.search(title):
            short = title.split(":", 1)[-1]
            risks.append(dict(kind="业绩预亏", day=n["day"], title=title,
                              detail=f"{n['day']} {short}"))
            break

    # 4. Shareholding reduction: exclude within +/-30 days of reduction window [start, end] or notice/result date
    past_window = today - timedelta(days=REDUCTION_HORIZON_DAYS)
    horizon = today + timedelta(days=REDUCTION_HORIZON_DAYS)
    red_cancel_re = re.compile(r"提前终止|终止.*减持|中止.*减持|减持.*(?:终止|中止)|取消|撤销|未实施")
    terminated_days = [n["day"] for n in ordered if red_cancel_re.search(n["title"]) and "减持" in n["title"]]
    latest_terminated = max(terminated_days, default="")
    done_red_days = [n["day"] for n in ordered if REDUCTION_DONE.search(n["title"])]
    latest_red_done = max(done_red_days, default="")
    # If a reduction completed/result notice was issued within the past 30 days (not terminated/cancelled), exclude it
    recent_done = [
        n for n in ordered
        if REDUCTION_DONE.search(n["title"])
        and not red_cancel_re.search(n["title"])
        and 0 <= (today - date.fromisoformat(n["day"])).days <= REDUCTION_HORIZON_DAYS
    ]
    for n in ordered:
        title = n["title"]
        if not REDUCTION_PLAN.search(title) or REDUCTION_IGNORE.search(title):
            continue
        if n["day"] <= latest_terminated:
            continue
        if n["day"] <= latest_red_done and (all_plans or latest_red_done < str(past_window)):
            continue
        notice_day = date.fromisoformat(n["day"])
        recent_notice = 0 <= (today - notice_day).days <= REDUCTION_HORIZON_DAYS
        window = None
        pct = None
        try:
            text = fetch_content(code, n)
            window = parse_reduction_window(text, notice_day)
            pct = parse_reduction_pct(text)
        except Exception:
            pass
        if window:
            start, end = window
            if end >= past_window and start <= horizon:
                if pct is not None and pct < min_reduction - 1e-10:
                    continue
                pct_val = pct or 0.0
                pct_txt = f" {pct_val:g}%" if pct_val > 0 else ""
                risks.append(dict(
                    kind="大规模减持" if pct_val >= REDUCTION_MIN_PCT else "减持公告",
                    day=n["day"],
                    title=title,
                    pct=pct,
                    start=str(start),
                    end=str(end),
                    detail=f"减持计划{pct_txt}（{start} 至 {end}）",
                ))
                if not all_plans:
                    break
        elif recent_notice:
            short = title.split(":", 1)[-1]
            pct_txt = f"（计划减持 {pct:g}%）" if pct is not None else ""
            risks.append(dict(
                kind="减持公告",
                day=n["day"],
                title=title,
                pct=pct,
                detail=f"{n['day']} {short}{pct_txt}",
            ))
            if not all_plans:
                break
    if recent_done and not any(r["kind"] in ("减持公告", "大规模减持") for r in risks):
        n = recent_done[0]
        short = n["title"].split(":", 1)[-1]
        risks.append(dict(
            kind="减持公告",
            day=n["day"],
            title=n["title"],
            detail=f"{n['day']} {short}",
        ))

    # 5. Restricted-share unlock: within +/-30 days of unlock listing date or unlock notice date
    unlock_notice_cutoff = str(today - timedelta(days=UNLOCK_WINDOW_DAYS + 35))
    for n in ordered:
        if n["day"] < unlock_notice_cutoff:
            break
        title = n["title"]
        if not UNLOCK_TITLE.search(title) or UNLOCK_IGNORE.search(title):
            continue
        notice_day = date.fromisoformat(n["day"])
        unlock_day = None
        pct = None
        try:
            text = fetch_content(code, n)
            unlock_day = parse_unlock_date(text, notice_day)
            pct = parse_unlock_pct(text)
        except Exception:
            pass
        near_notice = abs((today - notice_day).days) <= UNLOCK_WINDOW_DAYS
        near_unlock = unlock_day is not None and abs((today - unlock_day).days) <= UNLOCK_WINDOW_DAYS
        if near_unlock or (near_notice and (not all_plans or unlock_day is None)):
            detail = f"解禁公告 {notice_day}"
            if unlock_day:
                detail += f" / 上市流通 {unlock_day}"
            if pct is not None:
                detail += f"（占总股本 {pct:g}%）"
            risks.append(dict(
                kind="限售股解禁",
                day=str(unlock_day or notice_day),
                notice_day=str(notice_day),
                date_verified=unlock_day is not None,
                title=title,
                pct=pct,
                detail=detail,
            ))
            if not all_plans:
                break

    return risks


_DIRECT = requests.Session()
_DIRECT.trust_env = False


def _ts_pro_records(api_name, params, fields=""):
    """Call Tushare Pro HTTP API directly using .tushare-token."""
    try:
        import market_mcp
        token = market_mcp.read_token()
    except Exception:
        token = ""
    if not token:
        return []
    for attempt in range(2):
        try:
            r = _DIRECT.post(
                "https://api.tushare.pro",
                timeout=(5, 18),
                json=dict(api_name=api_name, token=token, params=params, fields=fields),
            )
            r.raise_for_status()
            payload = r.json()
            if payload.get("code") != 0:
                return []
            data = payload.get("data") or {}
            cols = data.get("fields") or []
            return [dict(zip(cols, row)) for row in (data.get("items") or [])]
        except (requests.RequestException, ValueError, TypeError):
            if attempt == 1:
                return []
            time.sleep(1)
    return []


def _fmt_ymd(s):
    s = str(s or "").strip()
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if len(s) == 8 and s.isdigit() else s


def tushare_reductions(today, *, fetch=None, min_reduction=REDUCTION_MIN_PCT):
    """Fetch reductions within +/-30 days. Custom queries bypass the shared cache."""
    shared = fetch is None and min_reduction == REDUCTION_MIN_PCT
    cache_path = ROOT / f"ts_reductions_{today.strftime('%Y%m%d')}.json"
    if shared and cache_path.exists() and time.time() - cache_path.stat().st_mtime < 3 * 3600:
        try:
            cached = json.loads(cache_path.read_bytes())
            if isinstance(cached, dict) and cached.get("_with_dates_v2"):
                return {k: v for k, v in cached.items() if k != "_with_dates_v2"}
        except (OSError, ValueError):
            pass
    # Look back 90 days on ann_date so reductions whose begin_date..close_date overlap [today-30d, today+30d] are caught
    past_window = today - timedelta(days=REDUCTION_HORIZON_DAYS)
    horizon = today + timedelta(days=REDUCTION_HORIZON_DAYS)
    start = (today - timedelta(days=90)).strftime("%Y%m%d")
    end = today.strftime("%Y%m%d")
    rows = []
    for offset in range(0, 30000, 3000):
        batch = (fetch or _ts_pro_records)(
            "stk_holdertrade",
            dict(start_date=start, end_date=end, trade_type="DE", limit=3000, offset=offset),
            fields="ts_code,ann_date,holder_name,in_de,change_ratio,change_vol,begin_date,close_date",
        )
        rows.extend(batch)
        if len(batch) < 3000:
            break
    grouped = {}
    for r in rows:
        if r.get("in_de") not in (None, "DE"):
            continue
        if not min_reduction and not (float(r.get("change_vol") or 0) or float(r.get("change_ratio") or 0)):
            continue
        ts_code = str(r.get("ts_code") or "")
        if not ts_code or len(ts_code) < 6:
            continue
        code = ts_code[:6]
        ann_day = _fmt_ymd(r.get("ann_date"))
        bday = _fmt_ymd(r.get("begin_date"))
        cday = _fmt_ymd(r.get("close_date"))
        in_window = False
        try:
            if ann_day and len(ann_day) == 10 and past_window <= date.fromisoformat(ann_day) <= horizon:
                in_window = True
            bd = date.fromisoformat(bday) if (bday and len(bday) == 10) else None
            cd = date.fromisoformat(cday) if (cday and len(cday) == 10) else None
            if bd and cd and cd >= past_window and bd <= horizon:
                in_window = True
            elif bd and past_window <= bd <= horizon:
                in_window = True
            elif cd and past_window <= cd <= horizon:
                in_window = True
        except ValueError:
            pass
        if not in_window:
            continue
        ratio = float(r.get("change_ratio") or 0)
        holder = str(r.get("holder_name") or "").strip()
        ref_day = cday or bday or ann_day
        span_txt = f"{bday}至{cday}" if (bday and cday and bday != cday) else (cday or bday or ann_day)
        entry = grouped.setdefault(code, dict(total_ratio=0.0, max_ratio=0.0, ref_day=ref_day, span=span_txt, holder=holder))
        entry["total_ratio"] += ratio
        if ratio >= entry["max_ratio"]:
            entry["max_ratio"] = ratio
            if holder:
                entry["holder"] = holder
            if ref_day >= entry["ref_day"]:
                entry["ref_day"] = ref_day
                entry["span"] = span_txt

    by_code = {}
    for code, info in grouped.items():
        total_ratio = round(info["total_ratio"], 4 if shared else 10)
        if total_ratio < min_reduction - 1e-10:
            continue
        detail = f"Tushare 减持 {info['span']}"
        if info["holder"]:
            detail += f"（{info['holder']} · 合计减持 {total_ratio:g}%）"
        else:
            detail += f"（合计减持 {total_ratio:g}%）"
        by_code[code] = dict(kind="减持公告", day=info["ref_day"], pct=total_ratio, detail=detail, source="Tushare")
    if shared and by_code:
        save(cache_path, dict(_with_dates_v2=True, **by_code))
    return by_code


def tushare_unlocks(today, *, fetch=None, all_dates=False):
    """Fetch A-share restricted-share unlocks (share_float) within +/- 30 days of float_date."""
    cache_path = ROOT / f"ts_unlocks_{today.strftime('%Y%m%d')}.json"
    if not all_dates and fetch is None and cache_path.exists() and time.time() - cache_path.stat().st_mtime < 6 * 3600:
        try:
            cached = json.loads(cache_path.read_bytes())
            if isinstance(cached, dict) and cached.get("_by_float_date"):
                return {k: v for k, v in cached.items() if k != "_by_float_date"}
        except (OSError, ValueError):
            pass
    # Tushare share_float start_date/end_date filters by ann_date (missing IPO locks announced 1-3y ago),
    # so query directly by float_date across [today - 30d, today + 30d].
    dates = [
        (today + timedelta(days=d)).strftime("%Y%m%d")
        for d in range(-UNLOCK_WINDOW_DAYS, UNLOCK_WINDOW_DAYS + 1)
    ]

    def _fetch_one(fd):
        return (fetch or _ts_pro_records)(
            "share_float",
            dict(float_date=fd, limit=5000),
            fields="ts_code,ann_date,float_date,float_ratio,share_type",
        )

    rows = []
    with ThreadPoolExecutor(4) as pool:
        for batch in pool.map(_fetch_one, dates):
            rows.extend(batch)

    # Aggregate total unlock ratio per (code, float_date)
    grouped = {}
    for r in rows:
        ts_code = str(r.get("ts_code") or "")
        if not ts_code or len(ts_code) < 6:
            continue
        code = ts_code[:6]
        fday = _fmt_ymd(r.get("float_date"))
        if not fday or len(fday) != 10:
            continue
        try:
            dist = abs((date.fromisoformat(fday) - today).days)
        except ValueError:
            continue
        if dist > UNLOCK_WINDOW_DAYS:
            continue
        ratio = float(r.get("float_ratio") or 0)
        stype = str(r.get("share_type") or "").strip()
        entry = grouped.setdefault((code, fday), dict(dist=dist, ratio=0.0, types=[]))
        entry["ratio"] += ratio
        if stype and stype not in entry["types"]:
            entry["types"].append(stype)

    by_code = {}
    for (code, fday), info in grouped.items():
        dist = info["dist"]
        ratio = round(info["ratio"], 10 if all_dates else 2) if info["ratio"] > 0 else None
        prev = by_code.get(code)
        if not all_dates and prev and prev["_dist"] <= dist and (prev.get("pct") or 0) >= (ratio or 0):
            continue
        detail = f"Tushare 解禁日 {fday}"
        parts = []
        if ratio:
            parts.append(f"占总股本 {ratio:g}%")
        if info["types"]:
            parts.append("、".join(info["types"][:2]))
        if parts:
            detail += f"（{' · '.join(parts)}）"
        event = dict(kind="限售股解禁", day=fday, pct=ratio, detail=detail, source="Tushare")
        if all_dates:
            by_code.setdefault(code, []).append(event)
        else:
            by_code[code] = dict(event, _dist=dist)
    if all_dates:
        return by_code
    cleaned = {k: {fk: fv for fk, fv in v.items() if fk != "_dist"} for k, v in by_code.items()}
    if fetch is None and cleaned:
        save(cache_path, dict(_by_float_date=True, **cleaned))
    return cleaned


def _lrb_fx_fv(row):
    """Extract (fair_value_change_yi, fx_loss_yi) from an Eastmoney LRB row."""
    if not row:
        return None, None
    fv_raw = row.get("FAIRVALUE_CHANGE_INCOME")
    fv = float(fv_raw) / 1e8 if fv_raw is not None else None
    fx = None
    fe = row.get("FINANCE_EXPENSE")
    ie = row.get("FE_INTEREST_EXPENSE")
    ii = row.get("FE_INTEREST_INCOME")
    if fe is not None and (ie is not None or ii is not None):
        # 财务费用 = 利息费用 - 利息收入 + 汇兑净损失 + 其他；正值代表净汇兑/其他财务损失
        fx = (float(fe) - (float(ie or 0.0) - float(ii or 0.0))) / 1e8
    elif row.get("EXCHANGE_INCOME") is not None:
        # 金融类报表直接披露汇兑收益（负值代表汇兑损失）
        fx = -float(row["EXCHANGE_INCOME"]) / 1e8
    return fv, fx


def _eastmoney_lrb_map(sym, dates):
    """Fetch Eastmoney F10 income statement rows for given YYYY-MM-DD report dates."""
    dates = [d for d in dates if d]
    if not dates:
        return {}
    try:
        r = requests.get(
            "https://emweb.securities.eastmoney.com/PC_HSF10/NewFinanceAnalysis/lrbAjaxNew",
            params={
                "companyType": 4,
                "reportDateType": 0,
                "reportType": 1,
                "dates": ",".join(dates),
                "code": sym,
            },
            timeout=(4, 8),
        )
        r.raise_for_status()
        rows = r.json().get("data") or []
    except (requests.RequestException, ValueError, TypeError):
        return {}
    out = {}
    for row in rows:
        d = str(row.get("REPORT_DATE") or "")[:10]
        if d:
            out[d] = row
    return out


def _eastmoney_earnings_one(code):
    """Fetch latest cumulative & single-quarter net profit / YoY from Eastmoney F10,
    and when flagged, fetch income statement to forgive FX exchange loss & fair-value loss."""
    sym = ("SH" if code.startswith("6") else "SZ" if code.startswith(("0", "3")) else "BJ") + code
    try:
        r = requests.get(
            "https://emweb.securities.eastmoney.com/PC_HSF10/NewFinanceAnalysis/ZYZBAjaxNew",
            params={"type": 0, "code": sym},
            timeout=(4, 8),
        )
        r.raise_for_status()
        rows = r.json().get("data") or []
    except (requests.RequestException, ValueError, TypeError):
        return None
    if not rows:
        return None
    latest = rows[0]
    period = str(latest.get("REPORT_DATE_NAME") or "")
    cur_date = str(latest.get("REPORT_DATE") or "")[:10]
    net = latest.get("PARENTNETPROFIT")
    yoy = latest.get("PARENTNETPROFITTZ")
    # Compute latest single-quarter profit & YoY when possible (Q2/Q3/Q4)
    q_net = None
    q_yoy = None
    ly_net = None
    ly_q_net = None
    prev_date = ly_cur_date = ly_prev_date = ""
    by_name = {str(x.get("REPORT_DATE_NAME") or ""): x for x in rows}
    m = re.match(r"(20\d{2})(一季报|中报|三季报|年报)", period)
    if m and net is not None:
        yr, tag = int(m[1]), m[2]
        ly_cur = by_name.get(f"{yr - 1}{tag}")
        if ly_cur and ly_cur.get("PARENTNETPROFIT") is not None:
            ly_net = float(ly_cur["PARENTNETPROFIT"]) / 1e8
            ly_cur_date = str(ly_cur.get("REPORT_DATE") or "")[:10]
        prev_tag = {"中报": "一季报", "三季报": "中报", "年报": "三季报"}.get(tag)
        if prev_tag:
            prev_row = by_name.get(f"{yr}{prev_tag}")
            if prev_row and prev_row.get("PARENTNETPROFIT") is not None:
                prev_date = str(prev_row.get("REPORT_DATE") or "")[:10]
                q_net = float(net) - float(prev_row["PARENTNETPROFIT"])
                ly_prev = by_name.get(f"{yr - 1}{prev_tag}")
                if ly_cur and ly_prev and ly_cur.get("PARENTNETPROFIT") is not None and ly_prev.get("PARENTNETPROFIT") is not None:
                    ly_prev_date = str(ly_prev.get("REPORT_DATE") or "")[:10]
                    ly_q = float(ly_cur["PARENTNETPROFIT"]) - float(ly_prev["PARENTNETPROFIT"])
                    ly_q_net = ly_q / 1e8
                    if ly_q > 0:
                        q_yoy = round((q_net / ly_q - 1.0) * 100.0, 2)
    info = dict(
        period=period,
        net=round(float(net) / 1e8, 2) if net is not None else None,
        yoy=round(float(yoy), 2) if yoy is not None else None,
        q_net=round(q_net / 1e8, 2) if q_net is not None else None,
        q_yoy=q_yoy,
    )
    # Only query income statement (lrbAjaxNew) when raw earnings would trigger a risk.
    if evaluate_earnings(info) is not None and cur_date:
        lrb = _eastmoney_lrb_map(sym, [cur_date, prev_date, ly_cur_date, ly_prev_date])
        if cur_date in lrb:
            tax_keep = 0.85  # 保守按 15% 所得税率折算税后影响
            fv_cur, fx_cur = _lrb_fx_fv(lrb.get(cur_date))
            fv_ly, fx_ly = _lrb_fx_fv(lrb.get(ly_cur_date))
            pardon_cur = max(0.0, -(fv_cur or 0.0)) + max(0.0, fx_cur or 0.0)
            pardon_ly = max(0.0, -(fv_ly or 0.0)) + max(0.0, fx_ly or 0.0)
            if info["net"] is not None and pardon_cur > 0.05:
                adj_net = round(info["net"] + pardon_cur * tax_keep, 2)
                info["adj_net"] = adj_net
                info["fx_loss"] = round(max(0.0, fx_cur or 0.0), 2)
                info["fv_loss"] = round(max(0.0, -(fv_cur or 0.0)), 2)
                if ly_net is not None:
                    adj_ly = ly_net + pardon_ly * tax_keep
                    if adj_ly > 0:
                        info["adj_yoy"] = round((adj_net / adj_ly - 1.0) * 100.0, 2)
            if info["q_net"] is not None and prev_date in lrb:
                fv_prev, fx_prev = _lrb_fx_fv(lrb.get(prev_date))
                q_fv = (fv_cur - fv_prev) if (fv_cur is not None and fv_prev is not None) else None
                q_fx = (fx_cur - fx_prev) if (fx_cur is not None and fx_prev is not None) else None
                q_pardon = max(0.0, -(q_fv or 0.0)) + max(0.0, q_fx or 0.0)
                if q_pardon > 0.05:
                    adj_q_net = round(info["q_net"] + q_pardon * tax_keep, 2)
                    info["adj_q_net"] = adj_q_net
                    info["q_fx_loss"] = round(max(0.0, q_fx or 0.0), 2)
                    info["q_fv_loss"] = round(max(0.0, -(q_fv or 0.0)), 2)
                    if ly_q_net is not None:
                        fv_ly_p, fx_ly_p = _lrb_fx_fv(lrb.get(ly_prev_date))
                        ly_q_fv = (fv_ly - fv_ly_p) if (fv_ly is not None and fv_ly_p is not None) else None
                        ly_q_fx = (fx_ly - fx_ly_p) if (fx_ly is not None and fx_ly_p is not None) else None
                        ly_q_pardon = max(0.0, -(ly_q_fv or 0.0)) + max(0.0, ly_q_fx or 0.0)
                        adj_ly_q = ly_q_net + ly_q_pardon * tax_keep
                        if adj_ly_q > 0:
                            info["adj_q_yoy"] = round((adj_q_net / adj_ly_q - 1.0) * 100.0, 2)
    return info


def evaluate_earnings(info):
    """Return an earnings risk dict if latest financial report shows loss or steep profit drop.
    Losses/drops caused by FX exchange loss or fair-value change loss are forgiven."""
    if not info:
        return None
    period = info.get("period") or "最新财报"
    net = info.get("adj_net") if info.get("adj_net") is not None else info.get("net")
    yoy = info.get("adj_yoy") if info.get("adj_yoy") is not None else info.get("yoy")
    q_net = info.get("adj_q_net") if info.get("adj_q_net") is not None else info.get("q_net")
    q_yoy = info.get("adj_q_yoy") if info.get("adj_q_yoy") is not None else info.get("q_yoy")
    if net is not None and net < 0:
        detail = f"{period}归母净利亏损 {net:+.2f} 亿" + (f"（同比 {yoy:+.1f}%）" if yoy is not None else "")
        return dict(kind="业绩亏损", day=period, detail=detail, source="财报")
    if q_net is not None and q_net < 0:
        detail = f"{period}单季归母净利亏损 {q_net:+.2f} 亿" + (f"（单季同比 {q_yoy:+.1f}%）" if q_yoy is not None else "")
        return dict(kind="业绩转亏", day=period, detail=detail, source="财报")
    if yoy is not None and yoy <= -35.0:
        detail = f"{period}归母净利同比下滑 {yoy:.1f}%"
        return dict(kind="业绩大降", day=period, detail=detail, source="财报")
    if q_yoy is not None and q_yoy <= -40.0:
        detail = f"{period}单季归母净利同比下滑 {q_yoy:.1f}%"
        return dict(kind="单季业绩大降", day=period, detail=detail, source="财报")
    return None


def fetch_earnings_risks(codes, today):
    """Fetch & cache latest financial risk flags for candidate codes (Tushare / Eastmoney F10)."""
    codes = sorted(set(codes))
    if not codes:
        return {}
    cache_path = ROOT / f"fina_v2_{today.strftime('%Y%m%d')}.json"
    cached = {}
    if cache_path.exists():
        try:
            cached = json.loads(cache_path.read_bytes())
        except (OSError, ValueError):
            cached = {}
    missing = [c for c in codes if c not in cached]
    if missing:
        with ThreadPoolExecutor(6) as pool:
            for code, info in zip(missing, pool.map(_eastmoney_earnings_one, missing)):
                if info is not None:
                    cached[code] = info
        save(cache_path, cached)
    result = {}
    for code in codes:
        risk = evaluate_earnings(cached.get(code))
        if risk:
            result[code] = risk
    return result


def tushare_pledges(codes, today):
    """Check high share-pledge ratio (>= 30% of total shares) via Tushare pledge_stat when available."""
    if not codes:
        return {}
    cache_path = ROOT / f"ts_pledge_{today.strftime('%Y%m%d')}.json"
    cached = {}
    if cache_path.exists() and time.time() - cache_path.stat().st_mtime < 6 * 3600:
        try:
            cached = json.loads(cache_path.read_bytes())
        except (OSError, ValueError):
            cached = {}
    missing = [c for c in sorted(set(codes)) if c not in cached]
    if missing:
        for code in missing:
            ts_code = code + (".SH" if code.startswith("6") else ".SZ" if code.startswith(("0", "3")) else ".BJ")
            rows = _ts_pro_records("pledge_stat", dict(ts_code=ts_code), fields="ts_code,end_date,pledge_ratio")
            if rows:
                ratio = rows[0].get("pledge_ratio")
                end_d = _fmt_ymd(rows[0].get("end_date"))
                cached[code] = dict(ratio=ratio, day=end_d)
            else:
                # If Tushare token is invalid/unavailable, stop probing immediately.
                break
        if cached:
            save(cache_path, cached)
    out = {}
    for code in codes:
        info = cached.get(code)
        if info and info.get("ratio") is not None and float(info["ratio"]) >= 30.0:
            ratio = float(info["ratio"])
            out[code] = dict(kind="高质押风险", day=info.get("day") or str(today),
                             detail=f"Tushare 累计质押比例 {ratio:.1f}%（≥ 30%）", source="Tushare")
    return out


def _is_unprofitable_star(name):
    """STAR-market -U / -UW biotech/tech stocks are exempted from earnings-loss exclusion."""
    return str(name or "").upper().endswith(("-U", "-UW"))


WEEKLY_RISK_CACHE = ROOT / "weekly_risks_cache.json"
WEEKLY_RISK_TTL = 7 * 86400


def _load_weekly_risks():
    if WEEKLY_RISK_CACHE.exists():
        try:
            data = json.loads(WEEKLY_RISK_CACHE.read_bytes())
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
    return {}


HK_LIST_DATE_CACHE = ROOT / "hk_list_dates.json"


def _parse_iso_day(val):
    s = str(val or "").strip()
    if not s:
        return None
    if len(s) == 8 and s.isdigit():
        s = f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    else:
        s = s.split(" ")[0].replace("/", "-")
        parts = s.split("-")
        if len(parts) == 3 and all(p.isdigit() for p in parts):
            s = f"{int(parts[0]):04d}-{int(parts[1]):02d}-{int(parts[2]):02d}"
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def hk_unlock_date(list_day):
    """HK IPO lock-up unlock date is 1 year after listing date."""
    d = list_day if isinstance(list_day, date) else _parse_iso_day(list_day)
    if d is None:
        return None
    try:
        return d.replace(year=d.year + 1)
    except ValueError:
        # Handle Feb 29 listing dates
        return date(d.year + 1, 2, 28)


def _fetch_hk_list_date_one(code):
    """Fetch HK stock listing date (YYYY-MM-DD) from Eastmoney HK F10 CompanyProfile."""
    c5 = str(code or "").replace(".HK", "").strip().zfill(5)
    try:
        r = _DIRECT.get(
            "https://emweb.securities.eastmoney.com/PC_HKF10/CompanyProfile/PageAjax",
            params=dict(code=c5),
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=8,
        )
        r.raise_for_status()
        ssrq = (r.json().get("zqzl") or {}).get("ssrq")
        d = _parse_iso_day(ssrq)
        return str(d) if d else ""
    except (requests.RequestException, ValueError, TypeError):
        return ""


def screen_hk_risks(hk_stocks, today, list_dates=None, bars_by_code=None):
    """Screen HK stocks for 1-year IPO lock-up unlock within +/- UNLOCK_WINDOW_DAYS (30 days)."""
    if not hk_stocks:
        return {}
    list_dates = list_dates or {}
    bars_by_code = bars_by_code or {}
    cached = {}
    if HK_LIST_DATE_CACHE.exists():
        try:
            raw = json.loads(HK_LIST_DATE_CACHE.read_bytes())
            if isinstance(raw, dict):
                cached = raw
        except (OSError, ValueError):
            cached = {}

    missing = []
    for code in hk_stocks:
        if list_dates.get(code) or cached.get(code):
            continue
        bars = bars_by_code.get(code) or []
        if bars and len(bars) < 420:
            # Recent IPO within 2-year download window: first bar date is exact listing date
            continue
        missing.append(code)
    if missing:
        with ThreadPoolExecutor(6) as pool:
            for code, ld in zip(missing, pool.map(_fetch_hk_list_date_one, missing)):
                if ld:
                    cached[code] = ld
        if cached:
            save(HK_LIST_DATE_CACHE, cached)

    out = {}
    for code, name in hk_stocks.items():
        risks = []
        ld_raw = list_dates.get(code) or cached.get(code)
        if not ld_raw:
            bars = bars_by_code.get(code) or []
            if bars and len(bars) < 420:
                ld_raw = str(bars[0][0])
        ld = _parse_iso_day(ld_raw)
        if ld:
            uday = hk_unlock_date(ld)
            if uday and abs((today - uday).days) <= UNLOCK_WINDOW_DAYS:
                risks.append(dict(
                    kind="港股周年解禁",
                    day=str(uday),
                    detail=f"港股上市满一年解禁 {uday}（上市日 {ld}）",
                    source="港股上市日",
                ))
        out[code] = risks
    return out


def screen_risks(stocks, today, fallback=None, hk_list_dates=None, hk_bars=None):
    """Evaluate major negative risks for a dict of {code: name} (A-shares + HK stocks) with a 7-day cache."""
    if not stocks:
        return {}
    hk_stocks = {c: n for c, n in stocks.items() if str(c).upper().endswith(".HK")}
    a_stocks = {c: n for c, n in stocks.items() if c not in hk_stocks}
    results = {}
    if hk_stocks:
        results.update(screen_hk_risks(hk_stocks, today, list_dates=hk_list_dates, bars_by_code=hk_bars))
    if not a_stocks:
        return results
    stocks = a_stocks
    now_ts = time.time()
    weekly = _load_weekly_risks()

    ts_red = {}
    ts_unlock = {}
    try:
        ts_red = tushare_reductions(today)
    except Exception:
        ts_red = {}
    try:
        ts_unlock = tushare_unlocks(today)
    except Exception:
        ts_unlock = {}

    def _merge_market_risks(code, name, base_risks):
        # Earnings loss/drop is no longer a hard exclusion across both screens (keep ST, CSRC, penalties, reductions, unlocks, pledges)
        risks = [
            r for r in base_risks
            if r.get("kind") not in {"业绩亏损", "业绩转亏", "业绩大降", "单季业绩大降", "业绩预亏"}
        ]
        kinds = {r.get("kind") for r in risks}
        if code in ts_red and "减持公告" not in kinds and "大规模减持" not in kinds:
            risks.append(ts_red[code])
        if code in ts_unlock and "限售股解禁" not in kinds:
            risks.append(ts_unlock[code])
        return risks

    stale = {}
    for code, name in stocks.items():
        entry = weekly.get(code)
        if (isinstance(entry, dict)
                and entry.get("name") == name
                and now_ts - float(entry.get("ts") or 0) < WEEKLY_RISK_TTL
                and isinstance(entry.get("risks"), list)):
            results[code] = _merge_market_risks(code, name, entry["risks"])
        else:
            stale[code] = name

    if not stale:
        return results

    ts_pledge = {}
    try:
        ts_pledge = tushare_pledges(list(stale), today)
    except Exception:
        ts_pledge = {}
    ann_ok = True
    try:
        by_code = announcements(list(stale), today)
    except Exception:
        ann_ok = False
        if fallback is not None:
            for code, name in stale.items():
                base = list(fallback.get(code, []))
                kinds = {r.get("kind") for r in base}
                if code in ts_pledge and "高质押风险" not in kinds:
                    base.append(ts_pledge[code])
                results[code] = _merge_market_risks(code, name, base)
            return results
        by_code = {code: [] for code in stale}

    def check(item):
        code, name = item
        risks = evaluate_stock(code, name, by_code.get(code, []), today)
        kinds = {r.get("kind") for r in risks}
        if code in ts_pledge and "高质押风险" not in kinds:
            risks.append(ts_pledge[code])
        return code, name, risks

    with ThreadPoolExecutor(6) as pool:
        checked = list(pool.map(check, stale.items()))

    cache_dirty = False
    for code, name, base_risks in checked:
        results[code] = _merge_market_risks(code, name, base_risks)
        if ann_ok:
            weekly[code] = dict(ts=now_ts, name=name, risks=base_risks)
            cache_dirty = True
    if cache_dirty:
        save(WEEKLY_RISK_CACHE, weekly)
    return results

