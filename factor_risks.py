"""Post-selection checks for both factor pools."""
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import stock_risks as sr

REDUCTION_LIMIT = 0.5
UNLOCK_LIMIT = 0.1


def classify_unlocks(announced, recorded):
    """Use the summed float ratio per listing date, without adding duplicate notices."""
    events = {r["day"]: r for r in recorded}
    for event in announced:
        if not event.get("date_verified", True):
            continue
        day = event["day"]
        if day not in events or events[day].get("pct") is None:
            events[day] = event
    risks, tips = [], [r["detail"] + "（解禁日未确认）" for r in announced if not r.get("date_verified", True)]
    for event in events.values():
        pct = event.get("pct")
        if pct is None:
            tips.append(event["detail"] + "（比例未确认）")
        elif pct < UNLOCK_LIMIT:
            tips.append(event["detail"])
        else:
            risks.append(event)
    return risks, tips


def classify_reductions(announced, recorded):
    """Compare plan ceilings and aggregate transactions without double counting."""
    events = list(announced)
    if recorded:
        events.append(recorded)
    known = [r for r in events if r.get("pct") is not None]
    if not known:
        return None, [r["detail"] + "（比例未确认）" for r in events]
    largest = max(known, key=lambda r: r["pct"])
    if largest["pct"] >= REDUCTION_LIMIT:
        return largest, []
    return None, list(dict.fromkeys(r["detail"] for r in known))


# Require a disclosed operating cause. A falling price, loss or sales decline alone
# cannot distinguish a cyclical trough from a company-specific problem.
OPERATING = re.compile(
    r"(?:丢失|失去|流失)(?:主要|核心|重要|大)客户|(?:主要|核心|重要|大)客户(?:流失|终止合作|取消订单)"
    r"|(?:公司|核心产品|主要产品|主营产品)?市场份额(?:持续|大幅|明显)?(?:下滑|下降|萎缩)"
    r"|核心订单流失|主要客户取消订单|违规停产|内部控制失效|(?:主营业务|主业)竞争力(?:下降|减弱)"
    r"|(?:公司|内部|生产|经营|成本)管理不善|成本控制失效|经营管理(?:出现)?重大问题"
    r"|产品质量(?:事故|问题|缺陷)|(?:公司|主要工厂|主要生产线)因(?:违规|安全事故|环保处罚).{0,10}停产"
    r"|(?:公司|本公司)(?:的)?(?:核心|主营|主要)业务(?:持续|严重|大幅)?(?:萎缩|恶化|停滞)"
)
EXTERNAL = re.compile(
    r"周期|景气|行业下行|行业低迷|行业需求|市场需求|供需|原材料价格|大宗商品|产品价格"
    r"|汇兑|汇率|公允价值|非经常性损益|投资收益|上年同期.{0,10}(?:转让|处置|出售)"
)
LITIGATION = re.compile(r"重大(?:民事|商事|合同纠纷)?(?:诉讼|仲裁)|累计.{0,8}(?:诉讼|仲裁).{0,10}达到披露标准")
OTHER = re.compile(r"主要银行账户被冻结|控股股东非经营性资金占用|否定意见|无法表示意见|重大合同终止")
RESOLVED = re.compile(r"撤诉|撤销|解除|结案|胜诉|消除|不存在|已归还|已清偿|进展|影响已消除")


def operating_evidence(text):
    text = re.sub(r"\s+", "", text or "")
    for sentence in re.split(r"[。；;]", text):
        if not OPERATING.search(sentence) or EXTERNAL.search(sentence):
            continue
        if re.search(r"未发生|不存在|并非|并未|未出现|未流失|未因|没有|避免|若|可能|风险|假如|未导致|无重大影响", sentence):
            continue
        if re.search(r"主要(?:是由于|系|由于|原因|因|受)|导致|造成|致使|受.+影响", sentence):
            return sentence[:200]
    return ""


def latest(rows, asof, key="ann_date"):
    return max((r for r in rows if r.get(key) and r[key] <= asof),
               key=lambda r: (r.get("end_date") or "", r[key]), default={})


def earnings(row, notices, asof, fetch, notes):
    params = dict(ts_code=row["ts_code"], end_date=asof, limit=8)
    info = latest(fetch("fina_indicator", params,
                        fields="ann_date,end_date,netprofit_yoy,q_netprofit_yoy,dt_netprofit_yoy"), asof)
    period = info.get("end_date")
    total, quarter = info.get("netprofit_yoy"), info.get("q_netprofit_yoy")
    if not period or (total is None and quarter is None):
        notes.append("缺少归母净利润同比数据")
        return
    if (total is None or total > -35) and (quarter is None or quarter > -40):
        return
    label = f"{sr._fmt_ymd(period)} 归母净利" + (
        f"累计同比 {total:+.1f}%" if total is not None and total <= -35 else f"单季同比 {quarter:+.1f}%")
    # Match the actual report period. Never reuse another quarter's forecast.
    suffix = {"0331": "第?一季度", "0630": "半年度", "0930": "第?三季度", "1231": "年度"}.get(period[4:])
    reports = [n for n in notices if suffix and re.search(
        period[:4] + r"年?" + suffix + r"报告$", n["title"])]
    sources = []
    read_report = False
    for notice in sorted(reports, key=lambda n: n["day"], reverse=True)[:1]:
        try:
            text = sr.content(row["code"], notice)
            read_report = True
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            continue
        for match in re.finditer(r"归属(?:于)?(?:上市公司|母公司)股东的净利润|归母净利润|净利润同比", text):
            sentence = text[match.start():match.start()+220].split("。")[0]
            if re.search(r"下降|减少|下滑|亏损|变动原因|主要系|主要由于|主要是由于|主要受", sentence):
                sources.append((notice["title"], sentence))
    # A cumulative forecast alone does not explain an isolated quarterly drop.
    if total is not None and total <= -35 and not sources:
        forecasts = fetch("forecast", dict(ts_code=row["ts_code"], period=period),
                          fields="ann_date,end_date,change_reason")
        forecast = latest([f for f in forecasts if f.get("end_date") == period], asof)
        if forecast.get("change_reason"):
            sources.append(("同报告期业绩预告", forecast["change_reason"]))
    for source, text in sources:
        evidence = operating_evidence(text)
        if evidence:
            return dict(kind="自身经营恶化", day=sr._fmt_ymd(period), source=source,
                        detail=f"{label}。{source}披露：{evidence}")
    adjusted = info.get("dt_netprofit_yoy")
    if adjusted is not None:
        label += f"，累计扣非同比 {adjusted:+.1f}%"
    if not sources and not read_report:
        notes.append(label + "，未获取可核对的同期说明")
    else:
        notes.append(label + "，未确认由自身经营问题导致")


def review(candidates, today, fetch):
    asof = today.strftime("%Y%m%d")
    codes = [r["code"] for r in candidates]
    unavailable = []
    def query(label, fn):
        try:
            return fn()
        except (OSError, ValueError, TypeError, KeyError, RuntimeError):
            unavailable.append(label + "未核实")
            return {}

    reductions = query("减持记录", lambda: sr.tushare_reductions(today, fetch=fetch, min_reduction=0))
    unlocks = query("解禁记录", lambda: sr.tushare_unlocks(today, fetch=fetch, all_dates=True))
    hk_map = {r["code"]: r.get("name", r["code"]) for r in candidates if str(r.get("code", "")).endswith(".HK")}
    hk_list_dates = {r["code"]: r["list_date"] for r in candidates if r.get("list_date") and str(r.get("code", "")).endswith(".HK")}
    hk_unlocks = query("港股周年解禁", lambda: sr.screen_hk_risks(hk_map, today, list_dates=hk_list_dates)) if hk_map else {}
    announcements = {}
    missing = set()
    for hk in (False, True):
        group = [c for c in codes if c.endswith(".HK") == hk]
        for i in range(0, len(group), 80):
            batch = group[i:i+80]
            try:
                result = sr.announcements(batch, today, fresh=True, **({"hk": True} if hk else {}))
                announcements.update(result)
                missing.update(set(batch) - result.keys())
            except (OSError, ValueError, TypeError, KeyError, RuntimeError):
                missing.update(batch)

    def check(row):
        code = row["code"]
        hk = code.endswith(".HK")
        notes = ["港股仅核查公告，减持、解禁、质押比例及归母变动原因待核对"] if hk else list(unavailable)
        if code in missing:
            notes.append("公司公告未核实")
        notices = [n for n in announcements.get(code, []) if n["day"] <= str(today)]
        risks, plans, listings = [], [], []
        for risk in sr.evaluate_stock(code, row["name"], notices, today, sr.content, min_reduction=0, all_plans=True):
            if risk["kind"] in {"减持公告", "大规模减持"}:
                plans.append(risk)
            elif risk["kind"] == "限售股解禁":
                listings.append(risk)
            elif risk["kind"] != "业绩预亏":
                risks.append(risk)
        reduction, tips = classify_reductions(plans, reductions.get(code))
        if reduction:
            risks.append(reduction)
        unlock_risks, unlock_tips = classify_unlocks(listings, unlocks.get(code, []))
        risks.extend(unlock_risks)
        for notice in notices:
            title = notice["title"]
            if notice["day"] < str(today - timedelta(days=90)):
                continue
            if LITIGATION.search(title) and not re.search(r"(?:不存在|没有|无|未涉及|不涉及|尚未达到).{0,4}重大|未达到披露标准", title):
                risks.append(dict(kind="重大诉讼或仲裁", day=notice["day"], detail=notice["day"] + " " + title))
                continue
            if RESOLVED.search(title):
                continue
            if OTHER.search(title):
                if re.search(r"被告|被申请人|本公司被诉|主要银行账户被冻结|被出具.*(?:否定|无法表示)意见|重大合同终止", title):
                    risks.append(dict(kind="重大公告", day=notice["day"], detail=notice["day"] + " " + title))
                else:
                    notes.append(notice["day"] + " " + title)
        if hk:
            risks.extend(hk_unlocks.get(code, []))
            return code, (risks, notes, tips, unlock_tips)
        try:
            pledge = latest(fetch("pledge_stat", dict(ts_code=row["ts_code"], limit=4),
                                  fields="end_date,pledge_ratio"), asof, "end_date")
            ratio = pledge.get("pledge_ratio")
            if ratio is None:
                notes.append("暂无质押比例")
            elif ratio >= 30:
                day = sr._fmt_ymd(pledge["end_date"])
                risks.append(dict(kind="高质押风险", day=day, detail=f"{day} 累计质押占总股本 {ratio:.2f}%"))
        except (RuntimeError, ValueError, TypeError, OSError, KeyError):
            notes.append("质押比例未核实")
        if not risks:
            try:
                risk = earnings(row, notices, asof, fetch, notes)
                if risk:
                    risks.append(risk)
            except (RuntimeError, ValueError, TypeError, OSError, KeyError):
                notes.append("业绩变动原因未核实")
        return code, (risks, notes, tips, unlock_tips)

    with ThreadPoolExecutor(5) as pool:
        return dict(pool.map(check, candidates))
