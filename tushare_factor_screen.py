"""Pure Tushare precomputed factor screener (Tushare因子) powered by stk_factor_pro, moneyflow, and daily_basic."""
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from functools import lru_cache, partial
from pathlib import Path
from threading import Lock, Thread

import requests

import market_mcp
import factor_risks
import ts_funds
from etf_analysis import CHINA_TIME

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / ".tushare-cache" / "tushare_factors"
VAL_CACHE_DIR = CACHE / "val_history"
REPORT = CACHE / "report.json"

_DIRECT = requests.Session()
_DIRECT.trust_env = False

FACTOR_FIELDS = (
    "ts_code,trade_date,open,close,high,low,pct_chg,turnover_rate,volume_ratio,"
    "pe_ttm,pb,ps_ttm,total_mv,circ_mv,"
    "ma_qfq_5,ma_qfq_20,ma_qfq_60,"
    "macd_dif_qfq,macd_dea_qfq,macd_qfq,"
    "kdj_k_qfq,kdj_d_qfq,"
    "rsi_qfq_6,rsi_qfq_12,"
    "boll_upper_qfq,boll_mid_qfq,boll_lower_qfq,"
    "bias1_qfq,bias2_qfq,cci_qfq,downdays,updays,mfi_qfq"
)

lock = Lock()
progress = ""
progress_pct = 0.0
error = ""
last_attempt = 0.0


def _set_progress(text, pct=0.0):
    global progress, progress_pct
    progress = text
    progress_pct = round(float(pct), 1)


def _save(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False), encoding="utf8")
    tmp.replace(path)


def _load(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return default


def _f(val):
    if val is None:
        return None
    try:
        v = float(val)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _ts_records(api_name, params, fields="", *, strict=False):
    token = market_mcp.read_token()
    if not token:
        raise RuntimeError("未配置 .tushare-token")
    for attempt in range(2):
        try:
            r = _DIRECT.post(
                "https://api.tushare.pro",
                json=dict(api_name=api_name, token=token, params=params, fields=fields),
                timeout=20,
            )
            r.raise_for_status()
            payload = r.json()
            if payload.get("code") != 0:
                if strict:
                    raise RuntimeError(f"{api_name} 查询失败")
                return []
            data = payload.get("data") or {}
            cols = data.get("fields") or []
            return [dict(zip(cols, row)) for row in (data.get("items") or [])]
        except (requests.RequestException, ValueError, TypeError):
            if attempt == 1:
                if strict:
                    raise RuntimeError(f"{api_name} 查询失败") from None
                return []
            time.sleep(0.6)
    return []


def _load_stock_basic():
    sb_path = ROOT / ".tushare-cache" / "tushare_funds" / "stock_basic_.json"
    cached = _load(sb_path, {})
    if isinstance(cached, dict) and len(cached) >= 4000:
        return {
            str(k)[:6]: dict(
                name=str(v.get("name") or k),
                industry=str(v.get("industry") or ""),
                ts_code=str(v.get("ts_code") or ""),
            )
            for k, v in cached.items()
            if isinstance(v, dict)
        }
    rows = _ts_records("stock_basic", dict(list_status="L"), fields="ts_code,symbol,name,industry")
    out = {}
    for r in rows:
        ts = str(r.get("ts_code") or "")
        code = str(r.get("symbol") or ts[:6])
        if len(code) == 6:
            out[code] = dict(name=str(r.get("name") or code), industry=str(r.get("industry") or ""), ts_code=ts)
    return out


def _market_day(api, td, fields):
    # Different pages can arrive in different stock order. Prefer one request,
    # and ensure each symbol contributes at most once to the candidate pool.
    by_symbol = {}
    for offset in (0, 6000):
        rows = _ts_records(api, dict(trade_date=td, limit=6000, offset=offset), fields=fields)
        by_symbol.update((r["ts_code"], r) for r in rows if r.get("ts_code"))
        if len(rows) < 6000:
            break
    return list(by_symbol.values())


def _fetch_latest_factors(today: date):
    """Fetch full-market stk_factor_pro for the most recent available trading date."""
    for delta in range(0, 10):
        td = (today - timedelta(days=delta)).strftime("%Y%m%d")
        rows = _market_day("stk_factor_pro", td, FACTOR_FIELDS)
        if len(rows) >= 2000:
            day_iso = f"{td[:4]}-{td[4:6]}-{td[6:8]}"
            return day_iso, td, rows
    raise RuntimeError("无法获取 Tushare stk_factor_pro 数据")


def _flow_detail(row):
    """Amounts in 万元 and volumes in 手. A missing side is not zero."""
    def net(field):
        buy, sell = (_f(row.get(side + "_" + field)) for side in ("buy", "sell"))
        return round(buy - sell, 2) if buy is not None and sell is not None else None

    return dict(large=net("lg_amount"), extra=net("elg_amount"),
                large_vol=net("lg_vol"), net_vol=_f(row.get("net_mf_vol")))


def _fetch_moneyflow_5d(latest_td: str):
    """Fetch 5 most recent trading days of Tushare moneyflow for 1d/3d/5d net inflow & large-order accumulation (亿元)."""
    end_d = datetime.strptime(latest_td, "%Y%m%d").date()
    day_maps = []
    flow_dates = []
    details = {}
    lg_maps = []
    for delta in range(0, 16):
        td = (end_d - timedelta(days=delta)).strftime("%Y%m%d")
        rows = _market_day("moneyflow", td,
                           "ts_code,net_mf_amount,buy_lg_amount,sell_lg_amount,buy_elg_amount,sell_elg_amount,"
                           "net_mf_vol,buy_lg_vol,sell_lg_vol")
        if len(rows) >= 2000:
            mp = {}
            lmp = {}
            for r in rows:
                ts = str(r.get("ts_code") or "")
                if len(ts) < 6:
                    continue
                code = ts[:6]
                details[td, code] = _flow_detail(r)
                val = _f(r.get("net_mf_amount"))
                if val is not None:
                    # Tushare amounts are in 万元 -> convert to 亿元 (/ 1e4)
                    mp[code] = val / 1e4
                blg = _f(r.get("buy_lg_amount")) or 0.0
                slg = _f(r.get("sell_lg_amount")) or 0.0
                belg = _f(r.get("buy_elg_amount")) or 0.0
                selg = _f(r.get("sell_elg_amount")) or 0.0
                if any(r.get(k) is not None for k in ("buy_lg_amount", "buy_elg_amount")):
                    lmp[code] = (blg + belg - slg - selg) / 1e4
            day_maps.append(mp)
            flow_dates.append(td)
            lg_maps.append(lmp)
            if len(day_maps) >= 5:
                break
    flow1 = day_maps[0] if day_maps else {}
    flow3 = {}
    flow5_stats = {}
    all_codes = set().union(*day_maps) if day_maps else set()
    for c in all_codes:
        vals3 = [m[c] for m in day_maps[:3] if c in m]
        if vals3:
            flow3[c] = sum(vals3)
        vals5 = [m[c] for m in day_maps if c in m]
        lg5 = [m[c] for m in lg_maps if c in m]
        if vals5:
            flow5_stats[c] = dict(
                flow_days=[(td, mp.get(c), details.get((td, c)))
                           for td, mp in zip(reversed(flow_dates), reversed(day_maps))],
                flow5=sum(vals5),
                pos_days=sum(1 for v in vals5 if v > 0),
                lg_flow5=sum(lg5) if lg5 else None,
            )
    return flow1, flow3, flow5_stats


def _fetch_vol_trend_10d(latest_td: str):
    """Fetch recent 10 trading days of full-market daily OHLCV to detect slow steady volume expansion (cached daily)."""
    cpath = CACHE / f"vol_trend_{latest_td}.json"
    cached = _load(cpath, None)
    if isinstance(cached, dict) and len(cached) >= 2000:
        return cached
    end_d = datetime.strptime(latest_td, "%Y%m%d").date()
    days_series = []  # newest first -> will reverse
    for delta in range(0, 22):
        td = (end_d - timedelta(days=delta)).strftime("%Y%m%d")
        rows = _market_day("daily", td, "ts_code,close,vol,pct_chg")
        if len(rows) >= 2000:
            mp = {}
            for r in rows:
                ts = str(r.get("ts_code") or "")
                c = _f(r.get("close"))
                v = _f(r.get("vol"))
                chg = _f(r.get("pct_chg"))
                if len(ts) >= 6 and c and c > 0 and v is not None and v > 0:
                    mp[ts[:6]] = (c, v, chg or 0.0)
            days_series.append(mp)
            if len(days_series) >= 10:
                break
    days_series.reverse()  # oldest -> newest
    if len(days_series) < 8:
        return {}
    all_codes = set(days_series[-1].keys())
    out = {}
    for code in all_codes:
        seq = [m[code] for m in days_series if code in m]
        if len(seq) < 8:
            continue
        prior = seq[:-4][-5:]
        recent = seq[-4:]
        prior_v = sum(x[1] for x in prior) / len(prior)
        recent_v = sum(x[1] for x in recent) / len(recent)
        if prior_v <= 0:
            continue
        vol_step = recent_v / prior_v
        max_vr_4d = max(x[1] for x in recent) / prior_v
        ret10 = (seq[-1][0] / seq[0][0] - 1.0) * 100.0 if seq[0][0] > 0 else None
        up_vs = [x[1] for x in seq if x[2] > 0]
        dn_vs = [x[1] for x in seq if x[2] < 0]
        if up_vs and dn_vs:
            up_dn_ratio = (sum(up_vs) / len(up_vs)) / (sum(dn_vs) / len(dn_vs))
        elif up_vs:
            up_dn_ratio = 1.5
        else:
            up_dn_ratio = 0.0
        out[code] = dict(
            vol_step=round(vol_step, 2),
            max_vr_4d=round(max_vr_4d, 2),
            ret10=round(ret10, 2) if ret10 is not None else None,
            up_dn_ratio=round(up_dn_ratio, 2),
        )
    if len(out) >= 2000:
        _save(cpath, out)
    return out


def _price_metrics(ts_code, end_td):
    """Use the same adjusted closes for two-year rank and trailing month return."""
    end = datetime.strptime(end_td, "%Y%m%d").date()
    try:
        start = end.replace(year=end.year - 2)
    except ValueError:  # February 29
        start = end.replace(year=end.year - 2, day=28)
    start_td = start.strftime("%Y%m%d")
    records = _ts_records(
        "stk_factor_pro", dict(ts_code=ts_code, start_date=start_td, end_date=end_td, limit=600),
        fields="trade_date,close_hfq",
    )
    closes = {r["trade_date"]: price for r in records
              if start_td <= r.get("trade_date", "") <= end_td
              and (price := _f(r.get("close_hfq"))) is not None and price > 0}
    if end_td not in closes or len(closes) < 2:
        return None, None
    current = closes[end_td]
    rank = round(100 * sum(v <= current for v in closes.values()) / len(closes), 1)
    prev = end.replace(day=1) - timedelta(days=1)
    cutoff = prev.replace(day=min(end.day, prev.day)).strftime("%Y%m%d")
    base = max((day for day in closes if day <= cutoff), default=None)
    return rank, round(100 * (current / closes[base] - 1), 2) if base else None


def _val_percentile_one(code: str, ts_code: str, end_td: str, cur_pe, cur_ps, cur_pb):
    """Compute 2-year historical PE_TTM / PS_TTM / PB percentiles via daily_basic (7-day cache)."""
    VAL_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cpath = VAL_CACHE_DIR / f"{code}.json"
    hist = None
    if cpath.exists() and time.time() - cpath.stat().st_mtime < 7 * 86400:
        hist = _load(cpath, None)
    if not isinstance(hist, dict):
        end_d = datetime.strptime(end_td, "%Y%m%d").date()
        start_td = (end_d - timedelta(days=730)).strftime("%Y%m%d")
        recs = _ts_records(
            "daily_basic",
            dict(ts_code=ts_code, start_date=start_td, end_date=end_td, limit=600),
            fields="pe_ttm,ps_ttm,pb",
        )
        pe_vals = sorted(v for v in (_f(r.get("pe_ttm")) for r in recs) if v is not None and v > 0)
        ps_vals = sorted(v for v in (_f(r.get("ps_ttm")) for r in recs) if v is not None and v > 0)
        pb_vals = sorted(v for v in (_f(r.get("pb")) for r in recs) if v is not None and v > 0)
        hist = dict(pe=pe_vals, ps=ps_vals, pb=pb_vals)
        if pe_vals or ps_vals or pb_vals:
            _save(cpath, hist)

    def _pct(arr, cur):
        if not arr or cur is None or cur <= 0:
            return None
        cnt = sum(1 for x in arr if x <= cur)
        return round(100.0 * cnt / len(arr), 1)

    return _pct(hist.get("pe"), cur_pe), _pct(hist.get("ps"), cur_ps), _pct(hist.get("pb"), cur_pb)


def _evaluate_factor_combos(item, flow1, flow3, flow5_info=None, vol_trend=None):
    """Evaluate pure Tushare factor combinations on one stock's stk_factor_pro row."""
    close = _f(item.get("close")) or 0.0
    pct_chg = _f(item.get("pct_chg")) or 0.0
    vr = _f(item.get("volume_ratio")) or 0.0
    pe = _f(item.get("pe_ttm"))
    pb = _f(item.get("pb"))
    ma5 = _f(item.get("ma_qfq_5")) or 0.0
    ma20 = _f(item.get("ma_qfq_20")) or 0.0
    ma60 = _f(item.get("ma_qfq_60")) or 0.0
    dif = _f(item.get("macd_dif_qfq"))
    dea = _f(item.get("macd_dea_qfq"))
    macd = _f(item.get("macd_qfq"))
    kdj_k = _f(item.get("kdj_k_qfq"))
    kdj_d = _f(item.get("kdj_d_qfq"))
    kdj_j = (3.0 * kdj_k - 2.0 * kdj_d) if (kdj_k is not None and kdj_d is not None) else None
    rsi6 = _f(item.get("rsi_qfq_6"))
    rsi12 = _f(item.get("rsi_qfq_12"))
    bu = _f(item.get("boll_upper_qfq")) or 0.0
    bm = _f(item.get("boll_mid_qfq")) or 0.0
    bl = _f(item.get("boll_lower_qfq")) or 0.0
    bias20 = _f(item.get("bias2_qfq"))
    cci = _f(item.get("cci_qfq"))
    downdays = int(_f(item.get("downdays")) or 0)

    boll_width = round((bu - bl) / bm * 100.0, 1) if (bm > 0 and bu > bl) else None
    combos = []

    # 1. 布林收口变盘: volatility squeeze + volume expansion above BOLL mid + MACD red bar + positive 3d flow
    if (boll_width is not None and boll_width <= 11.0
            and close > bm and (macd or 0) > 0
            and 1.15 <= vr <= 3.0 and 0.5 <= pct_chg <= 7.0
            and ((flow1 or 0) > 0 or (flow3 or 0) > 0)):
        combos.append("布林收口变盘")

    # 2. 超卖九转拐头: genuine deep oversold (downdays>=5 or extreme RSI6+KDJ-J) + BIAS20 & CCI extreme + stabilization/inflow
    oversold = (downdays >= 5) or (rsi6 is not None and rsi6 < 22.0 and kdj_j is not None and kdj_j < 5.0)
    deep_bias = (bias20 is not None and bias20 <= -8.0) and (cci is not None and cci <= -120.0)
    if oversold and deep_bias and (pct_chg >= 0.0 or (flow1 or 0) > 0.05) and vr <= 1.35:
        combos.append("超卖九转拐头")

    # 3. MACD低位金叉: DIF > DEA near/below zero axis, KDJ not overbought, above MA20, with volume & capital support
    if (dif is not None and dea is not None and macd is not None and close > 0
            and dif > dea and macd > 0
            and -0.035 <= dif / close <= 0.015
            and (kdj_j is None or 20.0 <= kdj_j <= 82.0)
            and ma20 > 0 and close > ma20 and 0.5 <= pct_chg <= 7.5
            and vr >= 1.1 and ((flow1 or 0) > 0 or (flow3 or 0) > 0)):
        combos.append("MACD低位金叉")

    # 4. 低估值资金共振: reasonable PE & PB + both 1d & 3d net inflow positive + healthy RSI12
    if (pe is not None and 0 < pe <= 35.0
            and pb is not None and 0 < pb <= 3.5
            and (flow1 or 0) > 0.05 and (flow3 or 0) > 0.1
            and vr >= 1.1 and rsi12 is not None and 40.0 <= rsi12 <= 72.0):
        combos.append("低估值资金共振")

    # 5. 多头趋势加速: MA5 > MA20 > MA60 + MACD red + strong non-overbought RSI6 + capital inflow
    if (ma5 > ma20 > ma60 > 0 and close > ma5
            and (macd or 0) > 0
            and rsi6 is not None and 50.0 <= rsi6 <= 78.0
            and ((flow1 or 0) > 0.1 or (flow3 or 0) > 0.2)
            and 1.0 <= vr <= 2.8 and 0.5 <= pct_chg <= 7.5):
        combos.append("多头趋势加速")

    # 6. 底部吸筹缓放量: bottom consolidation + steady 4d/5d volume expansion (no blow-off spike) + 5d capital accumulation
    mfi = _f(item.get("mfi_qfq"))
    vt = vol_trend or {}
    f5 = flow5_info or {}
    vol_step = vt.get("vol_step")
    max_vr_4d = vt.get("max_vr_4d")
    ret10 = vt.get("ret10")
    up_dn = vt.get("up_dn_ratio")
    flow5 = f5.get("flow5")
    lg_flow5 = f5.get("lg_flow5")
    pos_days = f5.get("pos_days") or 0
    at_bottom = (
        bias20 is not None and -5.0 <= bias20 <= 8.0
        and (ma60 <= 0 or close <= ma60 * 1.12)
        and (boll_width is None or boll_width <= 16.0)
        and (ret10 is None or -2.0 <= ret10 <= 12.0)
        and -1.5 <= pct_chg <= 6.5
    )
    slow_vol = (
        vol_step is not None and 1.20 <= vol_step <= 2.35
        and (max_vr_4d is None or max_vr_4d <= 3.2)
        and 0.95 <= vr <= 2.6
        and (up_dn is None or up_dn >= 1.05)
    )
    accum_flow = (
        ((flow5 is not None and flow5 > 0.05) or (lg_flow5 is not None and lg_flow5 > 0.05))
        and (pos_days >= 3 or ((flow3 or 0) > 0.05 and (flow1 or 0) > 0))
        and (mfi is None or 35.0 <= mfi <= 78.0)
    )
    if at_bottom and slow_vol and accum_flow:
        combos.append("底部吸筹缓放量")

    metrics = dict(
        kdj_j=round(kdj_j, 1) if kdj_j is not None else None,
        rsi6=round(rsi6, 1) if rsi6 is not None else None,
        rsi12=round(rsi12, 1) if rsi12 is not None else None,
        boll_width=boll_width,
        bias20=round(bias20, 1) if bias20 is not None else None,
        downdays=downdays,
        vol_step=vol_step,
        mfi=round(mfi, 1) if mfi is not None else None,
    )
    return combos, metrics


def _compute_factor_score(row):
    """Composite 0-100 multi-factor score: factor combos + valuation percentiles + capital flow + momentum."""
    score = 30.0
    score += min(24.0, len(row.get("patterns") or []) * 10.0)
    # Valuation percentile reward (lower 2-year percentile = higher margin of safety)
    val_pcts = [v for v in (row.get("pe_pct"), row.get("pb_pct"), row.get("ps_pct")) if v is not None]
    if val_pcts:
        avg_vp = sum(val_pcts) / len(val_pcts)
        score += max(0.0, (100.0 - avg_vp) * 0.22)  # up to +22 pts
    # Capital flow reward (1d & 3d net inflow)
    f1 = row.get("flow1") or 0.0
    f3 = row.get("flow3") or 0.0
    if f1 > 0:
        score += min(10.0, 3.0 + f1 * 2.5)
    if f3 > 0:
        score += min(10.0, 3.0 + f3 * 1.5)
    # Volatility / volume balance
    vr = row.get("volume_ratio") or 0.0
    if 1.1 <= vr <= 2.5:
        score += 4.0
    return round(min(100.0, max(0.0, score)), 1)


def _attach_chips(rows, latest_td):
    # Keep chip signals informational and independent of the pattern filters.
    chips, day = ts_funds.load_cyq_perf([latest_td])
    for row in rows:
        metrics = {"price": row["price"]}
        ts_funds.apply_chip_metrics(metrics, chips.get(row["code"]), day)
        row.update(metrics)


def review_candidates(candidates, today):
    for row in candidates:
        code = row["code"]
        if not code.endswith(".HK"):
            suffix = ".SH" if code.startswith("6") else ".SZ" if code.startswith(("0", "3")) else ".BJ"
            row.setdefault("ts_code", code + suffix)
    risk_map = factor_risks.review(candidates, today, partial(_ts_records, strict=True)) if candidates else {}
    safe_rows = []
    excluded = []
    for r in candidates:
        r["risks"], r["review_notes"], r["reduction_tips"], r["unlock_tips"] = risk_map[r["code"]]
        if r["risks"]:
            excluded.append(dict(code=r["code"], name=r["name"], risks=r["risks"],
                                 reduction_tips=r["reduction_tips"], unlock_tips=r["unlock_tips"]))
            continue
        safe_rows.append(r)
    return safe_rows, excluded


def build(force=False):
    """Run full-market pure Tushare factor screen (stk_factor_pro + moneyflow + 2y valuation percentiles)."""
    now = datetime.now(CHINA_TIME)
    today = now.date()
    _set_progress("正在拉取 Tushare 全市场量化因子（stk_factor_pro）…", 10)
    day_iso, latest_td, factor_rows = _fetch_latest_factors(today)
    basic = _load_stock_basic()

    _set_progress(f"正在拉取 {day_iso} 及近 5 日主力资金流（moneyflow）…", 26)
    flow1_map, flow3_map, flow5_map = _fetch_moneyflow_5d(latest_td)

    _set_progress(f"正在拉取近 10 日量能堆量序列（daily）…", 38)
    vol_trend_map = _fetch_vol_trend_10d(latest_td)

    _set_progress(f"正在按纯 Tushare 因子组合初筛 {len(factor_rows)} 只标的…", 48)
    candidates = []
    for item in factor_rows:
        ts = str(item.get("ts_code") or "")
        if len(ts) < 6:
            continue
        code = ts[:6]
        info = basic.get(code)
        if not info:
            continue
        name = info["name"]
        if "ST" in name.upper() or "退" in name or name.startswith("PT"):
            continue
        close = _f(item.get("close")) or 0.0
        turnover = _f(item.get("turnover_rate")) or 0.0
        tmv = (_f(item.get("total_mv")) or 0.0) / 1e4
        cmv = (_f(item.get("circ_mv")) or 0.0) / 1e4
        # Basic tradability & cap baseline (aligned with global 5 CNY / 0.5% turnover / 30B-5000B cap)
        if close < 5.0 or turnover < 0.5 or tmv < 30.0 or tmv >= 5000.0 or cmv < 35.0:
            continue
        f1 = round(flow1_map[code], 2) if code in flow1_map else None
        f3 = round(flow3_map[code], 2) if code in flow3_map else None
        combos, metrics = _evaluate_factor_combos(item, f1, f3, flow5_map.get(code), vol_trend_map.get(code))
        if not combos:
            continue
        candidates.append(dict(
            code=code,
            ts_code=ts,
            name=name,
            industry=info.get("industry") or "—",
            date=day_iso,
            price=round(close, 2),
            ret1=round(_f(item.get("pct_chg")) or 0.0, 2),
            turnover=round(turnover, 2),
            volume_ratio=round(_f(item.get("volume_ratio")) or 0.0, 2),
            cap=round(tmv, 2),
            float_cap=round(cmv, 2),
            pe=round(_f(item.get("pe_ttm")), 2) if _f(item.get("pe_ttm")) is not None else None,
            ps=round(_f(item.get("ps_ttm")), 2) if _f(item.get("ps_ttm")) is not None else None,
            pb=round(_f(item.get("pb")), 2) if _f(item.get("pb")) is not None else None,
            flow1=f1,
            flow3=f3,
            flow_days=flow5_map.get(code, {}).get("flow_days", []),
            flow=f1,
            patterns=combos,
            pick=True,
            retained=False,
            watch_only=False,
            entry_day=day_iso,
            **metrics,
        ))

    # Keep top 120 highest-conviction candidates before risk & 2y valuation enrichment so runtime stays fast (~15s)
    candidates.sort(key=lambda r: (
        -len(r.get("patterns") or []),
        -(r.get("flow1") if r.get("flow1") is not None else -999.0),
        -(r.get("flow3") if r.get("flow3") is not None else -999.0),
        r["code"],
    ))
    candidates = candidates[:120]

    _set_progress(f"正在复核 {len(candidates)} 只候选股的减持、解禁、质押、公告及经营情况…", 62)
    safe_rows, excluded = review_candidates(candidates, today)

    # Compute 2-year PE/PS/PB historical percentiles for surviving picks (7-day cached per stock)
    _set_progress(f"正在计算 {len(safe_rows)} 只标的近 2 年股价及估值分位…", 78)
    def _enrich_val(r):
        r["price_pct"], r["ret1m"] = _price_metrics(r["ts_code"], latest_td)
        pe_p, ps_p, pb_p = _val_percentile_one(r["code"], r["ts_code"], latest_td, r["pe"], r["ps"], r["pb"])
        r["pe_pct"] = pe_p
        r["ps_pct"] = ps_p
        r["pb_pct"] = pb_p
        # Bonus 6th factor combo: 低分位逆向布局 (2-year valuation bottom <= 25% + 3d net inflow >= 0.3亿)
        valid_vp = [v for v in (pe_p, ps_p, pb_p) if v is not None]
        if valid_vp and min(valid_vp) <= 25.0 and (r.get("flow3") or 0) >= 0.3 and (r.get("rsi12") or 50) <= 65.0:
            if "低分位逆向布局" not in r["patterns"]:
                r["patterns"].append("低分位逆向布局")
        r["factor_score"] = _compute_factor_score(r)
        return r

    with ThreadPoolExecutor(5) as pool:
        selected = list(pool.map(_enrich_val, safe_rows))
    _set_progress("正在核对同日筹码分布…", 95)
    _attach_chips(selected, latest_td)

    selected.sort(key=lambda r: (
        -len(r.get("patterns") or []),
        -(r.get("factor_score") or 0.0),
        -(r.get("flow1") if r.get("flow1") is not None else -999.0),
        r["code"],
    ))

    report = dict(
        day=day_iso,
        universe=len(factor_rows),
        scanned=len(factor_rows),
        selected=selected,
        risk_excluded_count=len(excluded),
        risk_excluded=excluded,
        source="Tushare stk_factor_pro + moneyflow + daily_basic",
        updated=now.strftime("%Y-%m-%d %H:%M"),
    )
    _save(REPORT, report)
    try:
        import selection_backtest
        selection_backtest.archive_selection("stocks", report)
    except Exception:
        pass
    _set_progress("", 100.0)
    return report


def refresh():
    global last_attempt, error
    last_attempt = time.time()
    try:
        build(force=True)
        error = ""
    except Exception as exc:
        error = f"Tushare因子刷新失败：{exc}"
    finally:
        _set_progress("", 0.0)
        lock.release()


@lru_cache(maxsize=1)
def _cached_flow_days(day):
    """Recover daily net flows for reports saved before the chart was added."""
    folder = CACHE.parent / "tushare_funds"
    dates = sorted(p.stem[-8:] for p in folder.glob("daily_????????.json") if p.stem[-8:] <= day)
    history = []
    for td in dates[-5:]:
        records = _load(folder / f"moneyflow_{td}.json", {})
        amounts = {code: v / 1e4 for code, row in records.items()
                   if (v := _f(row.get("net_mf_amount"))) is not None}
        history.append((td, amounts))
    return history


def snapshot(force=False):
    report = _load(REPORT, {})
    profiles = _load(CACHE.parent / "stocks" / "profiles.json", {})
    report["profiles"] = {r["code"]: profiles[r["code"]] for r in report.get("selected", [])
                          if r["code"] in profiles}
    if report.get("selected") and "flow_days" not in report["selected"][0]:
        history = _cached_flow_days(report["day"].replace("-", ""))
        for row in report["selected"]:
            row["flow_days"] = [(td, amounts.get(row["code"])) for td, amounts in history]
    if force and lock.acquire(False):
        Thread(target=refresh, daemon=True).start()
    return dict(
        report,
        busy=lock.locked(),
        error=error,
        progress=progress,
        progress_pct=progress_pct,
    )


if __name__ == "__main__":
    rep = build(force=True)
    print(f"Done: day={rep['day']} universe={rep['universe']} selected={len(rep['selected'])} risk_ex={rep['risk_excluded_count']}")
    for r in rep["selected"][:8]:
        print(" ", r["code"], r["name"], r["industry"], "score=", r["factor_score"], "combos=", r["patterns"],
              "f1=", r["flow1"], "f3=", r["flow3"], "pe%=", r["pe_pct"], "ps%=", r["ps_pct"], "pb%=", r["pb_pct"])
