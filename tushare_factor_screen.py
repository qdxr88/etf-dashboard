"""Pure Tushare precomputed factor screener (Tushare因子) powered by stk_factor_pro, moneyflow, and daily_basic."""
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from threading import Lock, Thread

import requests

import market_mcp
import stock_risks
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
    "bias1_qfq,bias2_qfq,cci_qfq,downdays,updays"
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


def _ts_records(api_name, params, fields=""):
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
                return []
            data = payload.get("data") or {}
            cols = data.get("fields") or []
            return [dict(zip(cols, row)) for row in (data.get("items") or [])]
        except (requests.RequestException, ValueError, TypeError):
            if attempt == 1:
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


def _fetch_latest_factors(today: date):
    """Fetch full-market stk_factor_pro for the most recent available trading date."""
    for delta in range(0, 10):
        td = (today - timedelta(days=delta)).strftime("%Y%m%d")
        batch0 = _ts_records("stk_factor_pro", dict(trade_date=td, limit=3000, offset=0), fields=FACTOR_FIELDS)
        if len(batch0) >= 2000:
            rows = list(batch0)
            if len(batch0) >= 3000:
                batch1 = _ts_records("stk_factor_pro", dict(trade_date=td, limit=3000, offset=3000), fields=FACTOR_FIELDS)
                rows.extend(batch1)
            day_iso = f"{td[:4]}-{td[4:6]}-{td[6:8]}"
            return day_iso, td, rows
    raise RuntimeError("无法获取 Tushare stk_factor_pro 数据")


def _fetch_moneyflow_3d(latest_td: str):
    """Fetch 3 most recent trading days of Tushare moneyflow for 1-day and 3-day net inflow (亿元)."""
    end_d = datetime.strptime(latest_td, "%Y%m%d").date()
    day_maps = []
    for delta in range(0, 12):
        td = (end_d - timedelta(days=delta)).strftime("%Y%m%d")
        rows = []
        for off in (0, 3000):
            batch = _ts_records(
                "moneyflow",
                dict(trade_date=td, limit=3000, offset=off),
                fields="ts_code,net_mf_amount",
            )
            rows.extend(batch)
            if len(batch) < 3000:
                break
        if len(rows) >= 2000:
            mp = {}
            for r in rows:
                ts = str(r.get("ts_code") or "")
                val = _f(r.get("net_mf_amount"))
                if len(ts) >= 6 and val is not None:
                    # Tushare net_mf_amount is in 万元 -> convert to 亿元 (/ 1e4)
                    mp[ts[:6]] = val / 1e4
            day_maps.append(mp)
            if len(day_maps) >= 3:
                break
    flow1 = day_maps[0] if day_maps else {}
    flow3 = {}
    all_codes = set().union(*day_maps) if day_maps else set()
    for c in all_codes:
        vals = [m[c] for m in day_maps if c in m]
        if vals:
            flow3[c] = sum(vals)
    return flow1, flow3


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


def _evaluate_factor_combos(item, flow1, flow3):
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

    metrics = dict(
        kdj_j=round(kdj_j, 1) if kdj_j is not None else None,
        rsi6=round(rsi6, 1) if rsi6 is not None else None,
        rsi12=round(rsi12, 1) if rsi12 is not None else None,
        boll_width=boll_width,
        bias20=round(bias20, 1) if bias20 is not None else None,
        downdays=downdays,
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


def build(force=False):
    """Run full-market pure Tushare factor screen (stk_factor_pro + moneyflow + 2y valuation percentiles)."""
    now = datetime.now(CHINA_TIME)
    today = now.date()
    _set_progress("正在拉取 Tushare 全市场量化因子（stk_factor_pro）…", 10)
    day_iso, latest_td, factor_rows = _fetch_latest_factors(today)
    basic = _load_stock_basic()

    _set_progress(f"正在拉取 {day_iso} 及近 3 日主力资金流（moneyflow）…", 30)
    flow1_map, flow3_map = _fetch_moneyflow_3d(latest_td)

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
        combos, metrics = _evaluate_factor_combos(item, f1, f3)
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

    # Major risk screening (ST / CSRC / reductions >=0.5% / unlocks / pledges, 7-day cached!)
    _set_progress(f"正在复核 {len(candidates)} 只因子候选标的重大利空…", 62)
    risk_targets = {r["code"]: r["name"] for r in candidates}
    risk_map = stock_risks.screen_risks(risk_targets, max(today, datetime.strptime(latest_td, "%Y%m%d").date())) if risk_targets else {}
    safe_rows = []
    risk_excluded = 0
    for r in candidates:
        r["risks"] = risk_map.get(r["code"], [])
        if r["risks"]:
            risk_excluded += 1
            continue
        safe_rows.append(r)

    # Compute 2-year PE/PS/PB historical percentiles for surviving picks (7-day cached per stock)
    _set_progress(f"正在计算 {len(safe_rows)} 只标的近 2 年 PE/PS/PB 历史分位…", 78)
    def _enrich_val(r):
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
        risk_excluded_count=risk_excluded,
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


def snapshot(force=False):
    report = _load(REPORT, {})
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
