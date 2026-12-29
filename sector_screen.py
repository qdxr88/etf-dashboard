"""Full A-share sector tracker (板块追踪) with isolated 1-year daily cache and unified pattern strategy."""
import json
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from threading import Lock, Thread

import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

from etf_analysis import CHINA_TIME
from stock_patterns import VOL_PRICE_HEALTHY, should_retain_watch, watch_pool_limit
from stock_screen import (
    apply_selection,
    make_kline60,
    pool_broken,
    signals,
)

ROOT = Path(__file__).resolve().parent
CACHE_DIR = ROOT / ".sx-cache" / "sectors"
BARS_DIR = CACHE_DIR / "bars"
VAL_DIR = CACHE_DIR / "valuations"
CONCEPT_VAL_HIST = CACHE_DIR / "concept_val_history.json"
UNIVERSE_CACHE = CACHE_DIR / "universe.json"
REPORT = CACHE_DIR / "report.json"
POOL = CACHE_DIR / "pool.json"
BAR_LIMIT_2Y = 520

_HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Connection": "close",
}


def _http_get(url, params=None, timeout=10):
    with requests.Session() as s:
        s.trust_env = False
        r = s.get(url, params=params, headers=_HEADERS, timeout=timeout)
        r.raise_for_status()
        return r

lock = Lock()
error = ""
last_attempt = 0.0
progress = dict(active=False, stage="", done=0, total=0, found=0, percent=0)

# Meta / statistical boards that are not real industry or thematic concept sectors
_NOISE_PATTERNS = re.compile(
    r"昨日|连板|涨停|触板|打二板|ST股|风险警示|退市|次新|破净|破发|百元股|低价股|高价股|"
    r"亏损股|微盘股|大盘股|中盘股|小盘股|MSCI|富时|标普|融资融券|转融券|沪股通|深股通|"
    r"含H股|含B股|AH股|AB股|HS300|上证180|上证380|上证50|深成500|中证500|央视50|"
    r"证金|汇金|社保持股|QFII|基金重仓|机构重仓|预盈|预亏|送转|股权转让|茅指数|宁组合|"
    r"昨日首板|今日破板|近期新高|近期新低|参股新三板|举牌|增持|回购|股权激励"
)


def _set_progress(stage="", done=0, total=0, found=0, active=True):
    pct = int(round(100 * done / total)) if total else 0
    progress.update(active=active, stage=stage, done=done, total=total, found=found, percent=min(100, pct))


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False), encoding="utf8")
    tmp.replace(path)


def is_noise_sector(name):
    return bool(_NOISE_PATTERNS.search(str(name or "")))


def _safe_float(val):
    if val is None or val == "" or val == "-":
        return None
    try:
        v = float(val)
        return v if math.isfinite(v) else None
    except (ValueError, TypeError):
        return None


def fetch_sector_universe(today_str, force=False):
    """Fetch all A-share industry (一级/二级行业) and concept (概念) sectors from Tencent Finance."""
    if not force and UNIVERSE_CACHE.exists():
        try:
            cached = json.loads(UNIVERSE_CACHE.read_text(encoding="utf8"))
            if cached.get("day") == today_str and len(cached.get("sectors", [])) >= 300:
                return cached["sectors"]
        except (OSError, ValueError):
            pass

    _set_progress("正在获取全市场行业与概念板块列表…", 0, 3, 0)
    sectors = {}
    board_groups = (("行业", "hy", "一级行业"), ("行业", "hy2", "二级行业"), ("概念", "gn", ""))
    for idx, (board_type, bt, sw_level) in enumerate(board_groups, 1):
        offset = 0
        page_size = 200
        while True:
            rows = []
            total = 0
            for attempt in range(3):
                try:
                    r = _http_get(
                        "https://proxy.finance.qq.com/cgi/cgi-bin/rank/pt/getRank",
                        params=dict(
                            board_type=bt,
                            sort_type="priceRatio",
                            direct="down",
                            offset=offset,
                            count=page_size,
                        ),
                        timeout=10,
                    )
                    data = r.json().get("data") or {}
                    rows = data.get("rank_list") or []
                    total = int(data.get("total") or 0)
                    break
                except (requests.RequestException, ValueError, TypeError):
                    if attempt == 2:
                        rows, total = [], 0
                        break
                    time.sleep(0.4 * (attempt + 1))
            if not rows:
                break
            for item in rows:
                code = str(item.get("code") or "").strip()
                name = str(item.get("name") or "").strip()
                if not code or not name or is_noise_sector(name) or code in sectors:
                    continue
                up_count = down_count = None
                zgb = str(item.get("zgb") or "")
                if "/" in zgb:
                    parts = zgb.split("/")
                    try:
                        u, tot = int(parts[0]), int(parts[1])
                        up_count, down_count = u, max(0, tot - u)
                    except ValueError:
                        pass
                lzg = item.get("lzg") or {}
                leader = str(lzg.get("name") or "").strip() if isinstance(lzg, dict) else ""
                sectors[code] = dict(
                    code=code,
                    name=name,
                    board_type=board_type,
                    sw_level=sw_level,
                    price=_safe_float(item.get("zxj")),
                    chg1=_safe_float(item.get("zdf")),
                    turnover=_safe_float(item.get("hsl")),
                    up_count=up_count,
                    down_count=down_count,
                    leader=leader,
                )
            offset += len(rows)
            if offset >= total or len(rows) < page_size:
                break
        _set_progress(f"已获取{board_type}板块列表（累计 {len(sectors)} 个）…", idx, 3, 0)

    result = sorted(sectors.values(), key=lambda x: (0 if x["board_type"] == "行业" else 1, x["code"]))
    if len(result) < 100:
        raise ValueError(f"板块列表获取不完整（仅 {len(result)} 个）")
    save(UNIVERSE_CACHE, dict(day=today_str, sectors=result))
    return result


def fetch_sector_kline(code, limit=BAR_LIMIT_2Y):
    """Fetch past ~2 years (520 trading days) of daily OHLCV bars for one Tencent sector code."""
    for attempt in range(3):
        try:
            r = _http_get(
                "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newkline/newkline",
                params=dict(param=f"{code},day,,,{limit}"),
                timeout=8,
            )
            node = (r.json().get("data") or {}).get(code) or {}
            klines = node.get("day") or node.get("qfqday") or []
            bars = []
            volume = {}
            turnover = {}
            for row in klines:
                if not isinstance(row, list) or len(row) < 6:
                    continue
                d = str(row[0])
                o, c, h, l, v = float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])
                if o <= 0 or c <= 0 or h <= 0 or l <= 0:
                    continue
                bars.append([d, o, c, h, l])
                volume[d] = v
                if len(row) >= 8:
                    tv = _safe_float(row[7])
                    if tv is not None:
                        turnover[d] = tv
            if bars:
                return dict(adjusted=bars, volume=volume, turnover=turnover)
            return None
        except (requests.RequestException, ValueError, TypeError):
            if attempt == 2:
                return None
            time.sleep(0.35 * (attempt + 1))
    return None


def _latest_sector_day():
    """Probe Shenwan Computer sector (pt01801750) to get the latest available trading day."""
    data = fetch_sector_kline("pt01801750", limit=5)
    if data and data.get("adjusted"):
        return str(data["adjusted"][-1][0])
    return datetime.now(CHINA_TIME).date().isoformat()


def load_pool():
    if POOL.exists():
        try:
            data = json.loads(POOL.read_text(encoding="utf8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
    if REPORT.exists():
        try:
            rep = json.loads(REPORT.read_text(encoding="utf8"))
            day = rep.get("day", "")
            return {
                r["code"]: dict(
                    code=r["code"],
                    name=r.get("name", r["code"]),
                    entry_day=r.get("entry_day") or day,
                    entry_price=r.get("entry_price") or r.get("price"),
                    entry_patterns=list(r.get("entry_patterns") or r.get("patterns") or []),
                    watch_limit=3,
                )
                for r in rep.get("rows", []) if r.get("code")
            }
        except (OSError, ValueError):
            pass
    return {}


def save_pool(rows, day):
    pool = {
        r["code"]: dict(
            code=r["code"],
            name=r.get("name", r["code"]),
            entry_day=r.get("entry_day") or day,
            entry_price=r.get("entry_price") or r.get("price"),
            entry_patterns=list(r.get("entry_patterns") or r.get("patterns") or []),
            watch_limit=int(r.get("watch_limit") or watch_pool_limit(r.get("patterns"))),
        )
        for r in rows if r.get("code")
    }
    save(POOL, pool)


def evaluate_sector(meta, bar_data, day_str):
    """Run unified stock pattern & technical exclusion strategy on a single sector's 1-year bars."""
    bars = bar_data.get("adjusted") or []
    volume = bar_data.get("volume") or {}
    if len(bars) < 25:
        return None
    code = meta["code"]
    row = signals(bars, volume, code)
    row["code"] = code
    row["name"] = meta["name"]
    row["board_type"] = meta.get("board_type", "行业")
    row["leader"] = meta.get("leader", "")
    row["up_count"] = meta.get("up_count")
    row["down_count"] = meta.get("down_count")
    # Latest 1-day & 3-day percentage change
    if len(bars) >= 2 and bars[-2][2] > 0:
        row["ret1"] = round((bars[-1][2] / bars[-2][2] - 1.0) * 100.0, 2)
    else:
        row["ret1"] = meta.get("chg1")
    if len(bars) >= 4 and bars[-4][2] > 0:
        row["ret3"] = round((bars[-1][2] / bars[-4][2] - 1.0) * 100.0, 2)
    else:
        row["ret3"] = None
    # Daily turnover rate from kline or snapshot
    tv_map = bar_data.get("turnover") or {}
    last_d = str(bars[-1][0])
    row["turnover"] = tv_map.get(last_d) if tv_map.get(last_d) is not None else meta.get("turnover")
    # Apply unified technical exclusion rules (3d/20d >= 20%, 1y percentile >= 80%, double top,
    # heavy-vol upper shadow, overhead zone, MACD warning, low turnover < 0.5%, etc.)
    apply_selection(row, row.get("date") or day_str)
    row["kline60"] = make_kline60(bars, volume)
    return row


def _calc_percentile(values, current):
    """Return percentile (0-100) of current within historical series."""
    if current is None or not values:
        return None
    if current > 0:
        valid = [v for v in values if v is not None and v > 0]
    else:
        valid = [v for v in values if v is not None]
    if len(valid) < 5:
        return None
    le = sum(1 for v in valid if v <= current + 1e-12)
    return round(100.0 * le / len(valid), 1)


def _fetch_sw_valuation_one(code, day_str, sw_level=""):
    """Fetch 2-year daily PE/PB history for a Shenwan industry sector (pt01XXXXXX -> XXXXXX)."""
    if not str(code).startswith("pt01") or len(str(code)) != 10:
        return None
    sw_code = str(code)[4:]
    VAL_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = VAL_DIR / f"{sw_code}.json"
    rows = None
    if cache_path.exists():
        try:
            cached = json.loads(cache_path.read_bytes())
            if cached.get("day") == day_str and cached.get("rows"):
                rows = cached["rows"]
        except (OSError, ValueError):
            pass
    if rows is None:
        end_dt = datetime.strptime(day_str, "%Y-%m-%d").date()
        start_str = (end_dt - timedelta(days=735)).isoformat()
        levels = [sw_level] if sw_level in ("一级行业", "二级行业") else (
            ["一级行业", "二级行业"] if sw_code.endswith("0") else ["二级行业", "一级行业"]
        )
        for lvl in levels:
            for attempt in range(2):
                try:
                    with requests.Session() as s:
                        s.trust_env = False
                        r = s.get(
                            "https://www.swsresearch.com/institute-sw/api/index_analysis/index_analysis_report/",
                            params=dict(
                                page=1, page_size=600, index_type=lvl,
                                start_date=start_str, end_date=day_str, type="DAY", swindexcode=sw_code,
                            ),
                            headers=_HEADERS,
                            timeout=12,
                            verify=False,
                        )
                        r.raise_for_status()
                        items = (r.json().get("data") or {}).get("results") or []
                        if items:
                            rows = [
                                dict(
                                    d=str(it.get("bargaindate") or "")[:10],
                                    pe=_safe_float(it.get("pe")),
                                    pb=_safe_float(it.get("pb")),
                                    dp=_safe_float(it.get("dp")),
                                )
                                for it in items
                            ]
                            save(cache_path, dict(day=day_str, level=lvl, rows=rows))
                            break
                except (requests.RequestException, ValueError, TypeError):
                    if attempt == 0:
                        time.sleep(0.4)
            if rows:
                break
    if not rows:
        return None
    rows_sorted = sorted(rows, key=lambda x: x["d"])
    latest = rows_sorted[-1]
    pes = [x["pe"] for x in rows_sorted if x.get("pe") is not None]
    pbs = [x["pb"] for x in rows_sorted if x.get("pb") is not None]
    return dict(
        pe=latest.get("pe"),
        pe_pct=_calc_percentile(pes, latest.get("pe")),
        pb=latest.get("pb"),
        pb_pct=_calc_percentile(pbs, latest.get("pb")),
        dp=latest.get("dp"),
        val_days=len(rows_sorted),
        val_source="申万2年",
    )


def fetch_qt_valuations(codes):
    """Batch-fetch latest PE (field 39) & PB (field 46) for Tencent sector codes."""
    codes = list(dict.fromkeys(c for c in codes if c))
    if not codes:
        return {}
    out = {}
    for i in range(0, len(codes), 60):
        batch = codes[i:i + 60]
        try:
            r = _http_get("https://qt.gtimg.cn/q=" + ",".join(batch), timeout=8)
            for line in r.text.splitlines():
                m = re.match(r'^v_([A-Za-z0-9_]+)="(.*)";?$', line.strip())
                if not m:
                    continue
                code, payload = m.group(1), m.group(2)
                parts = payload.split("~")
                if len(parts) <= 46:
                    continue
                pe = _safe_float(parts[39])
                pb = _safe_float(parts[46])
                if pe is not None or pb is not None:
                    out[code] = dict(pe=pe, pb=pb)
        except (requests.RequestException, ValueError, TypeError):
            continue
    return out


def attach_valuations(selected, universe_by_code, day_str):
    """Attach 2-year PE/PB percentiles for Shenwan industries and latest PE/PB (+ daily archive) for concepts."""
    if not selected:
        return
    ind_rows = [r for r in selected if r.get("board_type") == "行业" and str(r.get("code", "")).startswith("pt01")]
    if ind_rows:
        _set_progress(f"正在拉取 {len(ind_rows)} 个入选行业板块近 2 年 PE/PB 历史分位…", 0, len(ind_rows), len(selected))

        def _one(r):
            sw_lvl = (universe_by_code.get(r["code"]) or {}).get("sw_level", "")
            return r["code"], _fetch_sw_valuation_one(r["code"], day_str, sw_lvl)

        sw_map = {}
        with ThreadPoolExecutor(6) as pool:
            for idx, (code, val) in enumerate(pool.map(_one, ind_rows), 1):
                if val:
                    sw_map[code] = val
                if idx % 10 == 0 or idx == len(ind_rows):
                    _set_progress(f"已获取行业 PE/PB 历史分位（{idx}/{len(ind_rows)}）…", idx, len(ind_rows), len(selected))
        for r in ind_rows:
            val = sw_map.get(r["code"])
            if val:
                r.update(val)

    # Batch-fetch latest PE/PB from Tencent for all remaining sectors (concepts + any fallback industry)
    need_qt = [r["code"] for r in selected if r.get("pe") is None and r.get("pb") is None]
    qt_map = fetch_qt_valuations(need_qt)
    # Archive daily concept PE/PB so concept percentiles accumulate automatically over time
    hist = {}
    if CONCEPT_VAL_HIST.exists():
        try:
            hist = json.loads(CONCEPT_VAL_HIST.read_text(encoding="utf8"))
        except (OSError, ValueError):
            hist = {}
    changed = False
    for r in selected:
        code = r["code"]
        if r.get("pe") is not None or r.get("pb") is not None:
            continue
        q = qt_map.get(code)
        if not q:
            continue
        r["pe"] = q.get("pe")
        r["pb"] = q.get("pb")
        r["val_source"] = "腾讯最新"
        rec = hist.setdefault(code, {})
        if rec.get(day_str) != [q.get("pe"), q.get("pb")]:
            rec[day_str] = [q.get("pe"), q.get("pb")]
            changed = True
        if len(rec) >= 5:
            pes = [v[0] for v in rec.values() if v[0] is not None]
            pbs = [v[1] for v in rec.values() if v[1] is not None]
            r["pe_pct"] = _calc_percentile(pes, q.get("pe"))
            r["pb_pct"] = _calc_percentile(pbs, q.get("pb"))
            r["val_days"] = len(rec)
    if changed:
        save(CONCEPT_VAL_HIST, hist)


def run_scan(force_bars=False):
    """Fetch 2-year daily bars for all sectors and screen them using the unified stock strategy."""
    global error, last_attempt
    BARS_DIR.mkdir(parents=True, exist_ok=True)
    day_str = _latest_sector_day()
    universe = fetch_sector_universe(day_str, force=force_bars)
    universe_by_code = {s["code"]: s for s in universe}
    existing_pool = load_pool()
    previous_rows = {}
    if REPORT.exists():
        try:
            prev = json.loads(REPORT.read_text(encoding="utf8"))
            previous_rows = {r["code"]: r for r in prev.get("rows", []) if r.get("code")}
        except (OSError, ValueError):
            pass

    total = len(universe)
    done = 0
    found = 0
    candidates = []
    watch_candidates = []
    bars_by_code = {}
    scanned = 0
    prog_lock = Lock()

    def _process_one(meta):
        nonlocal done, found, scanned
        code = meta["code"]
        cache_path = BARS_DIR / f"{code}.json"
        bar_data = None
        if not force_bars and cache_path.exists():
            try:
                cached = json.loads(cache_path.read_bytes())
                adj = cached.get("adjusted") or []
                # Auto-upgrade old 1-year caches (~260 bars) to 2-year (~520 bars)
                if adj and str(adj[-1][0]) >= day_str and (len(adj) >= 400 or cached.get("limit") == BAR_LIMIT_2Y):
                    bar_data = cached
            except (OSError, ValueError):
                pass
        if bar_data is None:
            bar_data = fetch_sector_kline(code, limit=BAR_LIMIT_2Y)
            if bar_data:
                bar_data["limit"] = BAR_LIMIT_2Y
                save(cache_path, bar_data)
        row = evaluate_sector(meta, bar_data, day_str) if bar_data else None
        with prog_lock:
            done += 1
            if bar_data:
                scanned += 1
            if row:
                if row.get("pick"):
                    candidates.append(row)
                    bars_by_code[code] = bar_data["adjusted"]
                    found += 1
                elif code in existing_pool:
                    watch_candidates.append(row)
                    bars_by_code[code] = bar_data["adjusted"]
            if done % 15 == 0 or done == total:
                _set_progress(
                    f"正在下载并筛选全市场板块近 2 年日线（{done}/{total}，已命中 {found}）…",
                    done, total, found,
                )

    _set_progress(f"开始拉取 {total} 个板块近 2 年日线并执行策略筛选…", 0, total, 0)
    with ThreadPoolExecutor(10) as pool:
        list(pool.map(_process_one, universe))

    # Merge fresh picks with 3-day watch pool retention
    selected = []
    selected_codes = set()
    for row in candidates:
        code = row["code"]
        if code in existing_pool:
            info = existing_pool[code]
            if pool_broken(info, bars_by_code.get(code, []), row.get("price")):
                continue
            row["entry_day"] = info.get("entry_day") or day_str
            row["entry_price"] = info.get("entry_price") or row.get("price")
            row["entry_patterns"] = list(dict.fromkeys([*(info.get("entry_patterns") or []), *(row.get("patterns") or [])]))
            _, w_days, w_lim, w_gain = should_retain_watch(row, info, bars_by_code.get(code))
            row["watch_days"] = w_days
            row["watch_limit"] = w_lim
            row["watch_gain"] = w_gain
        else:
            row["entry_day"] = day_str
            row["entry_price"] = row.get("price")
            row["entry_patterns"] = list(row.get("patterns") or [])
            row["watch_days"] = 0
            row["watch_limit"] = watch_pool_limit(row.get("patterns"))
            row["watch_gain"] = 0.0
        row["retained"] = False
        row["watch_only"] = False
        selected.append(row)
        selected_codes.add(code)

    for row in watch_candidates:
        code = row["code"]
        if code in selected_codes or code not in existing_pool:
            continue
        info = existing_pool[code]
        probe = dict(row, patterns=list(info.get("entry_patterns") or ["留池观察"]))
        apply_selection(probe, row.get("date") or day_str)
        row["excluded"] = probe.get("excluded", False)
        keep, w_days, w_lim, w_gain = should_retain_watch(row, info, bars_by_code.get(code))
        if not keep or row["excluded"] or pool_broken(info, bars_by_code.get(code, []), row.get("price")):
            continue
        row.update(
            retained=True,
            watch_only=True,
            entry_day=info.get("entry_day") or day_str,
            entry_price=info.get("entry_price") or row.get("price"),
            entry_patterns=list(info.get("entry_patterns") or []),
            watch_days=w_days,
            watch_limit=w_lim,
            watch_gain=w_gain,
        )
        selected.append(row)
        selected_codes.add(code)

    # Attach 2-year PE/PB percentiles (Shenwan industries) & latest PE/PB (concepts)
    attach_valuations(selected, universe_by_code, day_str)

    # Sort: fresh picks first, healthy volume-price first, more patterns first, lower 2-year percentile first
    selected.sort(
        key=lambda r: (
            bool(r.get("watch_only")),
            VOL_PRICE_HEALTHY not in (r.get("patterns") or []),
            -len(r.get("patterns") or []),
            r.get("percentile") if r.get("percentile") is not None else 100.0,
            -(r.get("ret1") if r.get("ret1") is not None else -999.0),
        )
    )

    save_pool(selected, day_str)
    report = dict(
        day=day_str,
        universe=total,
        scanned=scanned,
        industry_count=sum(1 for s in universe if s["board_type"] == "行业"),
        concept_count=sum(1 for s in universe if s["board_type"] == "概念"),
        retained_count=sum(1 for r in selected if r.get("watch_only")),
        rows=selected,
        updated=datetime.now(CHINA_TIME).strftime("%Y-%m-%d %H:%M"),
        source="腾讯财经板块日线(近2年) + 申万PE/PB历史分位",
    )
    save(REPORT, report)
    error = ""
    return report


def _run_background(force_bars=False):
    global error, last_attempt
    try:
        run_scan(force_bars=force_bars)
    except Exception as exc:
        error = f"板块追踪扫描失败：{exc}"
        print(error, flush=True)
    finally:
        _set_progress("", 0, 0, 0, active=False)
        last_attempt = time.time()
        lock.release()


_LEADERS_CACHE = {}  # code -> (ts, payload)
_LEADERS_TTL = 300.0


def fetch_sector_leaders(code, count=5):
    """Fetch top-N leading constituent stocks for a Tencent sector code (5-min in-memory cache)."""
    code = str(code or "").strip()
    if not code:
        return dict(code="", total=0, leaders=[])
    now = time.time()
    cached = _LEADERS_CACHE.get(code)
    if cached and now - cached[0] < _LEADERS_TTL:
        return cached[1]
    leaders = []
    total = 0
    for attempt in range(2):
        try:
            r = _http_get(
                "https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList",
                params=dict(
                    _appver="11.17.0",
                    board_code=code,
                    sort_type="priceRatio",
                    direct="down",
                    offset=0,
                    count=count,
                ),
                timeout=6,
            )
            data = r.json().get("data") or {}
            total = int(data.get("total") or 0)
            for it in (data.get("rank_list") or [])[:count]:
                raw_code = str(it.get("code") or "")
                pure_code = raw_code[2:] if raw_code[:2] in ("sh", "sz", "bj") else raw_code
                leaders.append(dict(
                    code=pure_code,
                    name=str(it.get("name") or pure_code),
                    price=_safe_float(it.get("zxj")),
                    chg=_safe_float(it.get("zdf")),
                    turnover=_safe_float(it.get("hsl")),
                ))
            break
        except (requests.RequestException, ValueError, TypeError):
            if attempt == 0:
                time.sleep(0.25)
    payload = dict(code=code, total=total, leaders=leaders)
    _LEADERS_CACHE[code] = (time.time(), payload)
    return payload


def snapshot(force=False):
    report = json.loads(REPORT.read_text(encoding="utf8")) if REPORT.exists() else {}
    for r in report.get("rows") or []:
        if not r.get("kline60") or len(r["kline60"]) < 180:
            p = BARS_DIR / f"{r.get('code', '')}.json"
            if p.exists():
                try:
                    d = json.loads(p.read_bytes())
                    if d.get("adjusted"):
                        r["kline60"] = make_kline60(d["adjusted"], d.get("volume") or {})
                except (OSError, ValueError):
                    pass
    if force and lock.acquire(False):
        _set_progress("正在启动全市场板块近 2 年数据扫描…", 0, 1, 0, active=True)
        Thread(target=_run_background, kwargs=dict(force_bars=True), daemon=True).start()
    report["updating"] = lock.locked()
    report["error"] = error
    report["progress"] = dict(progress)
    return report


if __name__ == "__main__":
    rep = run_scan(force_bars=False)
    print(f"Done: day={rep['day']} universe={rep['universe']} scanned={rep['scanned']} selected={len(rep['rows'])}")
