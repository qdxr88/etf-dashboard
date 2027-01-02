"""Price and volume heuristics evaluated at the last available daily bar."""
import numpy as np
import pandas as pd


def weekly_cross(close):
    weekly = close.resample("W-FRI").last().dropna()
    weekly = weekly[weekly.index <= close.index[-1]]
    if len(weekly) < 61:
        return None
    # Only report a signal on the latest completed weekly bar.
    mean = weekly.rolling(60).mean()
    return bool(weekly.iloc[-2] <= mean.iloc[-2] and weekly.iloc[-1] > mean.iloc[-1])


def bottoms(c, h, l, v):
    """Identify separated swing lows, then test the intervening neckline."""
    hits = []
    pivots = []
    for i in range(max(2, len(l)-65), len(l)-3):
        if l[i] == min(l[i-2:i+3]) and l[i] < l[i-1]:
            if pivots and i-pivots[-1] < 5:
                if l[i] < l[pivots[-1]]:
                    pivots[-1] = i
            else:
                pivots.append(i)
    if len(pivots) < 2:
        return hits
    a, b = pivots[-2:]
    neck = max(h[a+1:b])
    if (abs(l[a]/l[b]-1) <= .03 and neck >= 1.04*max(l[a],l[b])
            and v[b-1:b+2].mean() < v[a-1:a+2].mean()
            and max(c[b:-1]) <= neck < c[-1]):
        hits.append("W底")
    if len(pivots) >= 3:
        left = pivots[-3]
        first = max(h[left+1:a])
        lows = l[[left,a,b]]
        if (max(lows) <= min(lows)*1.03 and min(first,neck) >= max(lows)*1.04
                and max(c[b:-1]) <= max(first,neck) < c[-1]):
            hits.append("三重底")
        x = left+1+np.argmax(h[left+1:a])
        y = a+1+np.argmax(h[a+1:b])
        slope = (neck-first)/(y-x)
        if (l[a] < min(l[left],l[b])*.97 and abs(l[left]/l[b]-1) <= .06
                and min(first,neck) > max(l[left],l[b])
                and v[b-1:b+2].mean() < v[a-1:a+2].mean()
                and np.all(c[b:-1] <= neck+slope*(np.arange(b,len(c)-1)-y))
                and c[-1] > neck+slope*(len(c)-1-y)):
            hits.append("头肩底")
    return hits


def consolidation(c, h, l, v, boosted):
    hits = []
    for n in (10, 15, 20, 30):
        if len(c) < n+1:
            continue
        hi, lo = h[-n-1:-1], l[-n-1:-1]
        top = np.array([max(x) for x in np.array_split(hi,3)])
        base = np.array([min(x) for x in np.array_split(lo,3)])
        up, down = top[-1]/top[0]-1, base[-1]/base[0]-1
        width = top-base
        if (boosted and c[-1] > max(top) and max(top)/min(base) <= 1.15
                and max(top)/min(top) <= 1.025 and max(base)/min(base) <= 1.025):
            hits.append("箱体突破")
        if (width[-1] < .75*width[0] and c[-1] > max(hi[-(n//3):])
                and c[-1] > c[-2] and width[1] < width[0] and width[-1] < width[1]):
            if abs(up) <= .015 and down > .02 and min(np.diff(base)) > 0:
                hits.append("上升三角形")
            elif up < -.02 and abs(down) <= .015 and max(np.diff(top)) < 0:
                hits.append("下降三角形突破")
            elif up < -.015 and down > .015:
                hits.append("对称三角形")
            elif up > .015 and down > up:
                hits.append("上升楔形突破")
            if boosted and v[-n//3:-1].mean() < v[-n-1:-n//2].mean():
                hits.append("VCP波动收敛")
        if (boosted and n <= 15 and len(c) >= n+6 and c[-n-1] >= c[-n-6]*1.08
                and -.10 < up < -.01 and down < 0 and abs(up-down)<.03
                and v[-n:-1].mean() < v[-n-6:-n].mean()
                and c[-1] > max(hi[-4:])):
            hits.append("牛旗突破")
    return hits


def cup(c,h,l,v):
    for handle in range(4, 16):
        rim = len(c)-handle-1
        if rim < 20 or c[-1] <= max(h[rim:-1]) or h[rim] != max(h[rim:-1]):
            continue
        if not .90 <= min(l[rim+1:-1])/h[rim] <= .95:
            continue
        start = max(0,rim-90)
        left = start + np.argmax(h[start:rim-15])
        bottom = left + np.argmin(l[left:rim])
        if (left+6 <= bottom <= rim-6 and .67 <= l[bottom]/h[left] <= .90
                and .94 <= h[rim]/h[left] <= 1.05
                and min(l[rim+1:-1]) > (l[bottom]+h[left])/2
                and v[bottom-2:bottom+3].mean() < v[left:left+5].mean()):
            return True
    return False


BOTTOM_START = "横盘挖坑首阳"
SHRINK_HARAMI = "低位缩量孕线"
SHRINK_HOLD = "放量后缩量不破低"
N_TWO_LEGS = "N字前两笔"
N_CONFIRM = "N字止跌确认"
VOL_PRICE_HEALTHY = "量价齐升(未透支)"
LOW_TEST_DIGEST = "低位试盘消化"
DEEP_DROP_SPACE = "超跌远离套牢"
CHANNEL_PULLBACK = "上升通道回踩"
BOTTOM_VOL_FLAT = "底部倍量横盘"
INTRADAY_HEALTHY_PULLBACK = "盘中健康回踩"
SPECIAL_LOW = "底部特殊数字"
MID_YANG_FLAT_ATTACK = "中阳横盘放量上攻"
PIVOT_LOW_BUY = "中枢下沿止跌"
TRENDLINE_SUPPORT = "趋势线回踩"
HALF_YEAR_WASH_LAUNCH = "半年洗盘准备启动"
BOTTOM_YANG_SHRINK_PULLBACK = "底部大阳缩量回调"
CHIP_ACTIVATION_HILL = "激活筹码的小山"
N_WATCH_PATTERNS = {
    N_TWO_LEGS, N_CONFIRM, LOW_TEST_DIGEST, DEEP_DROP_SPACE, CHANNEL_PULLBACK, BOTTOM_VOL_FLAT,
    SPECIAL_LOW, MID_YANG_FLAT_ATTACK, PIVOT_LOW_BUY, TRENDLINE_SUPPORT, HALF_YEAR_WASH_LAUNCH,
    BOTTOM_YANG_SHRINK_PULLBACK, CHIP_ACTIVATION_HILL,
    "N字起步", "N字涨停", "涨停回马枪", SHRINK_HOLD, "缩量回踩", "老鸭头",
}
DEFAULT_WATCH_DAYS = 3
N_WATCH_DAYS = 3
WATCH_STOP_LOSS = -8.0
WATCH_TAKE_PROFIT = 20.0


def _kdj_latest(c, h, l, n=9):
    """Compute latest (K, D, J) using standard (9, 3, 3) KDJ recursion."""
    if len(c) < n:
        return None, None, None
    k_val, d_val = 50.0, 50.0
    start = max(n - 1, len(c) - 60)
    for i in range(start, len(c)):
        low_n = float(np.min(l[i - n + 1:i + 1]))
        high_n = float(np.max(h[i - n + 1:i + 1]))
        rsv = 50.0 if high_n <= low_n else (float(c[i]) - low_n) / (high_n - low_n) * 100.0
        k_val = (2.0 * k_val + rsv) / 3.0
        d_val = (2.0 * d_val + k_val) / 3.0
    j_val = 3.0 * k_val - 2.0 * d_val
    return k_val, d_val, j_val


def n_first_two_legs(o, c, h, l, v, m20, code):
    """Detect N-shape first two legs (大涨启动 + 缩量回调不破关键支撑) and optional stop-fall confirmation."""
    n = len(c)
    if n < 22 or not np.all(np.isfinite(v[-21:]) & (v[-21:] > 0)):
        return False, False
    limit = 0.30 if code.startswith(("4", "8", "92")) else 0.20 if code.startswith(("30", "68")) else 0.10
    avg20_v = float(v[-21:-1].mean())
    vol_5_recent = float(v[-5:].mean())
    vol_5_prior = float(v[-10:-5].mean()) if n >= 10 else vol_5_recent
    m6_last = float(c[-6:].mean())
    m20_last = float(m20[-1]) if np.isfinite(m20[-1]) else None

    # Auxiliary stop-fall / oversold confirmation signals on the latest bar
    k_val, _, j_val = _kdj_latest(c, h, l, 9)
    kdj_ok = (j_val is not None) and (j_val < 0 or (j_val < 10 and k_val < 20))
    rng = float(h[-1] - l[-1])
    body = abs(float(c[-1] - o[-1]))
    lower_shadow = min(float(o[-1]), float(c[-1])) - float(l[-1])
    doji_ok = rng > 0 and body <= rng * 0.25 and body <= float(o[-1]) * 0.015
    hammer_ok = rng > 0 and lower_shadow >= 2.0 * max(body, float(o[-1]) * 0.003) and lower_shadow >= rng * 0.45
    bias6 = (float(c[-1]) / m6_last - 1.0) * 100.0 if m6_last > 0 else 0.0
    bias20 = (float(c[-1]) / m20_last - 1.0) * 100.0 if (m20_last and m20_last > 0) else 0.0
    bias_ok = (bias6 < -5.0) or (bias20 < -5.0)
    aux_confirmed = bool(kdj_ok or doji_ok or hammer_ok or bias_ok)

    # Scan surge day k occurring 1..14 trading days ago
    for d in range(1, 15):
        k = n - 1 - d
        if k < 6:
            break
        prev_c = float(c[k - 1])
        if prev_c <= 0:
            continue
        is_limit_up = abs(float(c[k]) - prev_c * (1.0 + limit)) <= 0.006 and float(c[k]) >= float(h[k]) - 1e-6
        surge_price = (float(c[k]) > float(o[k]) and float(c[k]) >= prev_c * 1.05 - 1e-10) or is_limit_up
        if not surge_price:
            continue
        prior5_v = float(v[k - 5:k].mean())
        surge_vol = (float(v[k]) >= 2.0 * float(v[k - 1]) - 1e-10) or (prior5_v > 0 and float(v[k]) >= 1.5 * prior5_v - 1e-10)
        if not surge_vol:
            continue

        # 缩量程度: latest <= 50% of surge vol (<=70% on day 1) OR <= 80% of 20d avg vol, and pullback avg <= 75% of surge vol
        pull_v = v[k + 1:]
        v_cap = 0.70 if d == 1 else 0.50
        shrink_level = (float(v[-1]) <= v_cap * float(v[k]) + 1e-10) or (avg20_v > 0 and float(v[-1]) <= 0.80 * avg20_v + 1e-10)
        if not shrink_level or float(pull_v.mean()) > 0.75 * float(v[k]) + 1e-10:
            continue

        # 缩量形态: clearly shrinking on short pullback OR low-volume plateau / shrinking trend on longer pullback
        if d == 1:
            shrink_trend = bool(float(v[-1]) < float(v[k]))
        elif d <= 3:
            shrink_trend = bool(
                (np.all(np.diff(v[k:]) <= 0) and float(v[-1]) < float(v[k]))
                or (float(v[-1]) <= 0.55 * float(v[k]) + 1e-10 and float(pull_v.mean()) <= 0.65 * float(v[k]) + 1e-10)
            )
        else:
            shrink_trend = bool(
                (float(v[-1]) <= float(v[-2]) and float(v[-1]) < float(v[k + 1]))
                or (vol_5_recent < vol_5_prior)
                or (float(v[-1]) <= 0.55 * float(v[k]) + 1e-10 and float(pull_v.mean()) <= 0.65 * float(v[k]) + 1e-10)
            )
        if not shrink_trend:
            continue

        # 回调幅度: pullback 0.5%..15% below peak close since surge day
        peak_c = float(np.max(c[k:-1])) if d >= 2 else float(c[k])
        if peak_c <= 0:
            continue
        drawdown = (float(c[-1]) / peak_c - 1.0) * 100.0
        min_dd = -0.5 if d == 1 else -1.0
        if not (-15.0 - 1e-9 <= drawdown <= min_dd + 1e-9):
            continue

        # 支撑锚定: hold surge midpoint, surge open, or MA20 without breaking surge low by >2%
        min_pull_c = float(np.min(c[k + 1:]))
        min_pull_l = float(np.min(l[k + 1:]))
        if min_pull_l < float(l[k]) * 0.98 - 1e-10:
            continue
        mid_body = (float(o[k]) + float(c[k])) / 2.0
        hold_mid = min_pull_c >= mid_body * 0.995 - 1e-10
        hold_open = min_pull_c >= float(o[k]) * 0.99 - 1e-10
        hold_ma20 = (m20_last is not None and float(c[-1]) >= m20_last * 0.985 - 1e-10
                     and min_pull_l <= m20_last * 1.03 + 1e-10)
        if not (hold_mid or hold_open or hold_ma20):
            continue

        return True, aux_confirmed
    return False, False


def low_test_digest(df, o, c, h, l, v):
    """Low-position heavy-volume upper-shadow test or gap-up pullback digesting trapped chips."""
    n = len(c)
    if n < 61 or not np.all(np.isfinite(v[-6:]) & (v[-6:] > 0)):
        return False
    # 1. Confirm low historical position (<= 35% percentile over up to 3 years) & no prior run-up
    cutoff = (pd.Timestamp(df.day.iloc[-1]) - pd.DateOffset(years=3)).date().isoformat()
    recent = c[df.day.to_numpy() >= cutoff]
    if len(recent) < 60:
        recent = c
    percentile = 100.0 * float((recent <= c[-1]).mean())
    gain20 = (float(c[-1]) / float(c[-21]) - 1.0) * 100.0 if float(c[-21]) > 0 else 0.0
    gain60 = (float(c[-1]) / float(c[-61]) - 1.0) * 100.0 if float(c[-61]) > 0 else 0.0
    if percentile > 35.0 + 1e-10 or gain20 > 10.0 + 1e-10 or gain60 > 15.0 + 1e-10:
        return False

    # 2. Volume >= 1.0x prior 5-day average absorbing overhead supply
    prior5_v = float(v[-6:-1].mean())
    if prior5_v <= 0 or float(v[-1]) < 1.0 * prior5_v - 1e-10:
        return False

    prev_c = float(c[-2])
    op, cl, hi, lo = float(o[-1]), float(c[-1]), float(h[-1]), float(l[-1])
    if prev_c <= 0 or hi <= lo:
        return False

    # 3A. Long upper shadow testing overhead supply & holding near/above prior close
    top = max(op, cl)
    shadow = hi - top
    long_shadow_test = (
        hi >= prev_c * 1.04 - 1e-10
        and shadow >= max(0.025 * top, 0.30 * (hi - lo)) - 1e-10
        and cl >= prev_c * 0.99 - 1e-10
    )

    # 3B. Gap-up pullback (高开低走消化套牢盘) closing above prior close with lower-end support
    gap_digest = (
        op >= prev_c * 1.02 - 1e-10
        and hi >= prev_c * 1.04 - 1e-10
        and cl < op
        and cl >= prev_c * 1.005 - 1e-10
        and cl > lo
    )
    return bool(long_shadow_test or gap_digest)


def deep_drop_space(df, o, c, h, l, v, m20):
    """Sharp/sustained pullback creating wide rebound room below overhead trapped chips."""
    n = len(c)
    if n < 61 or not np.all(np.isfinite(v[-6:]) & (v[-6:] > 0)):
        return False
    m20_last = float(m20[-1]) if np.isfinite(m20[-1]) else 0.0
    if m20_last <= 0 or float(c[-2]) <= 0:
        return False
    cl = float(c[-1])
    # 1. Not at historical top (<= 55% percentile over up to 3 years)
    cutoff = (pd.Timestamp(df.day.iloc[-1]) - pd.DateOffset(years=3)).date().isoformat()
    recent = c[df.day.to_numpy() >= cutoff]
    if len(recent) < 60:
        recent = c
    if 100.0 * float((recent <= cl).mean()) > 55.0 + 1e-10:
        return False
    # 2. Meaningful multi-day/medium-term decline + stretched below MA20 (BIAS20 <= -7%)
    gain10 = (cl / float(c[-11]) - 1.0) * 100.0 if float(c[-11]) > 0 else 0.0
    gain20 = (cl / float(c[-21]) - 1.0) * 100.0 if float(c[-21]) > 0 else 0.0
    gain60 = (cl / float(c[-61]) - 1.0) * 100.0 if float(c[-61]) > 0 else 0.0
    high60 = float(np.max(h[-60:]))
    dd60 = (cl / high60 - 1.0) * 100.0 if high60 > 0 else 0.0
    bias20 = (cl / m20_last - 1.0) * 100.0
    if not ((gain10 <= -10.0 + 1e-10 or gain20 <= -12.0 + 1e-10)
            and (gain60 <= -15.0 + 1e-10 or dd60 <= -18.0 + 1e-10)
            and bias20 <= -7.0 + 1e-10):
        return False
    # 3. Selling pressure easing (not a panic high-volume crash): day drop > -6% and vol <= 1.2x prior 5d avg
    ret1 = (cl / float(c[-2]) - 1.0) * 100.0
    prior5_v = float(v[-6:-1].mean())
    if ret1 <= -6.0 or prior5_v <= 0 or float(v[-1]) > 1.20 * prior5_v + 1e-10:
        return False
    return True


def channel_pullback(df, o, c, h, l, v):
    """Orderly rising channel / flag pullback to lower support on shrinking volume."""
    n = len(c)
    if n < 30 or not np.all(np.isfinite(v[-25:]) & (v[-25:] > 0)):
        return False
    cl = float(c[-1])
    # 1. Not at historical top (<= 55% percentile over up to 3 years)
    cutoff = (pd.Timestamp(df.day.iloc[-1]) - pd.DateOffset(years=3)).date().isoformat()
    recent = c[df.day.to_numpy() >= cutoff]
    if len(recent) < 60:
        recent = c
    if 100.0 * float((recent <= cl).mean()) > 55.0 + 1e-10:
        return False
    # 2. Rising channel over the prior 24 sessions: higher highs & higher lows in a contained band
    hi1, lo1 = float(np.max(h[-25:-13])), float(np.min(l[-25:-13]))
    hi2, lo2 = float(np.max(h[-13:-1])), float(np.min(l[-13:-1]))
    if lo1 <= 0 or lo2 <= 0 or hi1 <= 0:
        return False
    if hi2 < hi1 * 1.03 - 1e-10 or lo2 < lo1 * 1.02 - 1e-10:
        return False
    if float(np.max(h[-25:])) / float(np.min(l[-25:])) > 1.38 + 1e-10:
        return False
    # 3. Pullback from recent 10-session peak (2..9 days ago) of 4%..16%
    rel_peak = int(np.argmax(h[-10:-1]))
    peak_idx = n - 10 + rel_peak
    if (n - 1 - peak_idx) < 2:
        return False
    peak_hi = float(h[peak_idx])
    if peak_hi <= 0 or not (0.84 * peak_hi - 1e-10 <= cl <= 0.96 * peak_hi + 1e-10):
        return False
    # 4. Touching rising lower channel support without breaking prior swing low
    lo_now = float(l[-1])
    if lo_now < lo1 * 1.02 - 1e-10 or lo_now < lo2 * 0.98 - 1e-10 or lo_now > lo2 * 1.05 + 1e-10:
        return False
    # 5. Shrinking volume compared with peak area and recent 5-day average
    peak_vol = float(v[max(0, peak_idx - 1):min(n - 1, peak_idx + 2)].mean())
    prior5_v = float(v[-6:-1].mean())
    if peak_vol <= 0 or prior5_v <= 0:
        return False
    if float(v[-1]) > 0.75 * peak_vol + 1e-10 or float(v[-1]) > 1.05 * prior5_v + 1e-10:
        return False
    return True


def bottom_vol_flat(df, o, c, h, l, v):
    """Bottom double-volume surge followed by ~1 week (3-8d) of tight sideways consolidation without overextension."""
    n = len(c)
    if n < 61 or not np.all(np.isfinite(v[-15:]) & (v[-15:] > 0)):
        return False
    cl = float(c[-1])
    # 1. Low historical position (<= 35% over up to 3 years) and price not overextended
    cutoff = (pd.Timestamp(df.day.iloc[-1]) - pd.DateOffset(years=3)).date().isoformat()
    recent = c[df.day.to_numpy() >= cutoff]
    if len(recent) < 60:
        recent = c
    if 100.0 * float((recent <= cl).mean()) > 35.0 + 1e-10:
        return False
    gain20 = (cl / float(c[-21]) - 1.0) * 100.0 if float(c[-21]) > 0 else 0.0
    gain60 = (cl / float(c[-61]) - 1.0) * 100.0 if float(c[-61]) > 0 else 0.0
    if gain20 > 12.0 + 1e-10 or gain60 > 15.0 + 1e-10:
        return False
    # 2. Double-volume ignition day k occurring 3..8 trading days ago, followed by tight sideways hold
    for d in range(3, 9):
        k = n - 1 - d
        if k < 6:
            break
        prior5_v = float(v[k - 5:k].mean())
        if prior5_v <= 0 or float(v[k]) < 2.0 * prior5_v - 1e-10:
            continue
        prev_c = float(c[k - 1])
        if prev_c <= 0:
            continue
        if not (float(c[k]) > float(o[k]) or float(h[k]) >= prev_c * 1.04 - 1e-10):
            continue
        after_c, after_h, after_l = c[k + 1:], h[k + 1:], l[k + 1:]
        if float(after_c.min()) <= 0 or float(after_l.min()) <= 0:
            continue
        if float(after_c.max()) / float(after_c.min()) > 1.10 + 1e-10:
            continue
        if float(after_h.max()) / float(after_l.min()) > 1.15 + 1e-10:
            continue
        if float(after_l.min()) < float(l[k]) * 0.97 - 1e-10 or cl < float(l[k]) * 0.98 - 1e-10:
            continue
        if cl > float(h[k]) * 1.03 + 1e-10:
            continue
        return True
    return False


def bottom_yang_shrink_pullback(df, o, c, h, l, v, code):
    """Recent bottom big bullish candle (大阳放量启动) followed by 1..14d continuous shrinking
    pullback whose closes never break below the big yang candle's open price (like 卫宁健康 N-shape pullback)."""
    n = len(c)
    if n < 61 or not np.all(np.isfinite(v[-21:]) & (v[-21:] > 0)):
        return False
    cl = float(c[-1])
    if cl <= 0:
        return False
    # Confirm bottom / low historical area (<= 45% over up to 3 years) and not overextended
    cutoff = (pd.Timestamp(df.day.iloc[-1]) - pd.DateOffset(years=3)).date().isoformat()
    recent = c[df.day.to_numpy() >= cutoff]
    if len(recent) < 60:
        recent = c
    if 100.0 * float((recent <= cl).mean()) > 45.0 + 1e-10:
        return False
    gain20 = (cl / float(c[-21]) - 1.0) * 100.0 if float(c[-21]) > 0 else 0.0
    gain60 = (cl / float(c[-61]) - 1.0) * 100.0 if float(c[-61]) > 0 else 0.0
    if gain20 > 15.0 + 1e-10 or gain60 > 20.0 + 1e-10:
        return False

    limit = 0.30 if code.startswith(("4", "8", "92")) else 0.20 if code.startswith(("30", "68")) else 0.10
    for d in range(1, 15):
        k = n - 1 - d
        if k < 6:
            break
        prev_c = float(c[k - 1])
        prior5_v = float(v[k - 5:k].mean())
        if prev_c <= 0 or prior5_v <= 0 or float(o[k]) <= 0:
            continue
        is_limit_up = abs(float(c[k]) - prev_c * (1.0 + limit)) <= 0.006 and float(c[k]) >= float(h[k]) - 1e-6
        big_yang = (
            (float(c[k]) > float(o[k]) and (float(c[k]) >= prev_c * 1.05 - 1e-10 or float(c[k]) >= float(o[k]) * 1.045 - 1e-10))
            or is_limit_up
        )
        if not big_yang:
            continue
        if not (float(v[k]) >= 1.5 * prior5_v - 1e-10 or float(v[k]) >= 2.0 * float(v[k - 1]) - 1e-10):
            continue
        # Pullback phase: shrinking volume & never closes below the big yang's open price
        pull_c = c[k + 1:]
        pull_l = l[k + 1:]
        pull_v = v[k + 1:]
        if float(pull_c.min()) < float(o[k]) - 1e-10:
            continue
        if float(pull_l.min()) < float(l[k]) * 0.98 - 1e-10:
            continue
        # Must actually be in pullback below the surge close (or post-surge peak), not chased higher
        peak_c = float(np.max(c[k:-1])) if d >= 2 else float(c[k])
        if cl >= peak_c - 1e-10 or cl > float(h[k]) * 1.02 + 1e-10:
            continue
        v_cap = 0.70 if d == 1 else 0.55
        if float(v[-1]) > v_cap * float(v[k]) + 1e-10 or float(pull_v.mean()) > 0.70 * float(v[k]) + 1e-10:
            continue
        if float(pull_v.max()) > float(v[k]) * 0.95 + 1e-10:
            continue
        return True
    return False


def chip_activation_hill(df, o, c, h, l, v):
    """激活筹码的小山: quiet low-position base -> short steep huge-volume spike (>=+28% in <=16d,
    volume burst >=3.5x pre-hill avg) activating dead bottom chips -> rapid shrinking-volume
    retracement (>=58% of hill gain, 3d vol <=50% of peak vol) back to low right foot (<=38%
    historical percentile) with stabilization/early turn (like 芒果超媒 2026-09-16 & 吉大正元 2026-11-27)."""
    n = len(c)
    if n < 90 or not np.all(np.isfinite(v[-80:]) & (v[-80:] > 0)):
        return False
    cl = float(c[-1])
    if cl <= 0 or float(c[-2]) <= 0:
        return False
    # 1. Currently in a low historical area (<= 38% over up to 3 years)
    cutoff = (pd.Timestamp(df.day.iloc[-1]) - pd.DateOffset(years=3)).date().isoformat()
    recent = c[df.day.to_numpy() >= cutoff]
    if len(recent) < 60:
        recent = c
    if 100.0 * float((recent <= cl).mean()) > 38.0 + 1e-10:
        return False

    # 2. Right-foot stabilization or early turn (not free-falling)
    ret1 = (cl / float(c[-2]) - 1.0) * 100.0
    if not (cl >= float(o[-1]) * 0.992 - 1e-10 and ret1 >= -1.5 - 1e-10):
        return False

    # 3. Prominent hill peak occurring 5..35 trading days ago
    win_start = max(40, n - 36)
    win_end = n - 5
    if win_end <= win_start:
        return False
    peak_idx = win_start + int(np.argmax(h[win_start:win_end]))
    peak_high = float(h[peak_idx])
    if peak_high <= 0:
        return False

    # 4. Left-foot launch base 3..16 trading days before peak, with sharp >= +28% surge
    base_search_start = max(30, peak_idx - 16)
    base_search_end = max(base_search_start + 1, peak_idx - 2)
    base_idx = base_search_start + int(np.argmin(l[base_search_start:base_search_end]))
    base_low = float(l[base_idx])
    if base_low <= 0 or (peak_high / base_low - 1.0) * 100.0 < 28.0 - 1e-10:
        return False

    # Quiet low-position base prior to the hill (35 sessions before launch)
    pre_start = max(0, base_idx - 35)
    pre_end = max(pre_start + 15, base_idx)
    pre_c, pre_h, pre_v = c[pre_start:pre_end], h[pre_start:pre_end], v[pre_start:pre_end]
    if len(pre_c) < 15 or float(pre_h.max()) > peak_high * 0.85 + 1e-10:
        return False
    if 100.0 * float((recent <= float(np.median(pre_c))).mean()) > 38.0 + 1e-10:
        return False

    # 5. Huge chip-activating volume burst during the hill vs quiet pre-hill base
    pre_v_avg = float(pre_v.mean())
    hill_v = v[base_idx:min(n - 2, peak_idx + 4)]
    if pre_v_avg <= 0 or len(hill_v) < 3:
        return False
    peak_v_max = float(hill_v.max())
    peak_v_top3 = float(np.sort(hill_v)[-min(3, len(hill_v)):].mean())
    if peak_v_max < 3.5 * pre_v_avg - 1e-10 or peak_v_top3 < 2.6 * pre_v_avg - 1e-10:
        return False

    # 6. Sharp retracement back to right foot on strongly shrinking volume
    retrace = (peak_high - cl) / (peak_high - base_low)
    if not (0.58 - 1e-10 <= retrace <= 1.25 + 1e-10):
        return False
    if cl > peak_high * 0.80 + 1e-10 or cl < base_low * 0.82 - 1e-10:
        return False
    if float(v[-3:].mean()) > 0.50 * peak_v_top3 + 1e-10:
        return False
    if n >= 4 and (cl / float(c[-4]) - 1.0) * 100.0 >= 15.0 - 1e-10:
        return False
    return True


def intraday_healthy_pullback(df, o, c, h, l, v):
    """Post-breakout 1-3d intraday dip touching support with lower-shadow recovery on lighter volume."""
    n = len(c)
    if n < 25 or not np.all(np.isfinite(v[-10:]) & (v[-10:] > 0)):
        return False
    cl, op, lo, prev_c = float(c[-1]), float(o[-1]), float(l[-1]), float(c[-2])
    if prev_c <= 0 or cl <= 0 or op <= 0:
        return False
    # 1. Not at historical top & 20-day gain not overextended
    cutoff = (pd.Timestamp(df.day.iloc[-1]) - pd.DateOffset(years=3)).date().isoformat()
    recent = c[df.day.to_numpy() >= cutoff]
    if len(recent) < 60:
        recent = c
    if 100.0 * float((recent <= cl).mean()) > 65.0 + 1e-10:
        return False
    gain20 = (cl / float(c[-21]) - 1.0) * 100.0 if float(c[-21]) > 0 else 0.0
    if gain20 >= 20.0 - 1e-10:
        return False
    # 2. Today dipped >= 3% below prior close intraday, recovered to close >= open & >= 99% prev_c,
    #    with lower shadow >= 2% and lighter volume than yesterday
    lower_shadow = min(op, cl) - lo
    if not (lo <= prev_c * 0.97 + 1e-10 and cl >= op - 1e-10 and cl >= prev_c * 0.99 - 1e-10
            and lower_shadow >= 0.02 * cl - 1e-10 and float(v[-1]) < float(v[-2])):
        return False
    # 3. Preceded by a volume breakout (+5% or limit-up with >= 1.5x prior 5d avg vol) 1..3 sessions ago
    for d in (1, 2, 3):
        k = n - 1 - d
        if k < 6:
            break
        prior5_v = float(v[k - 5:k].mean())
        if (float(c[k - 1]) > 0 and float(c[k]) >= float(c[k - 1]) * 1.05 - 1e-10
                and prior5_v > 0 and float(v[k]) >= 1.5 * prior5_v - 1e-10
                and lo >= float(l[k]) * 0.97 - 1e-10):
            return True
    return False


def is_special_price(price):
    """Detect notable special-number prices (e.g. 222.00, 11.11, 18.88, 12.12, 12.21, 12.34, 100.00)."""
    if price is None or not np.isfinite(price) or price <= 0:
        return False
    cents = int(round(float(price) * 100))
    if cents < 100:
        return False
    digits = str(cents)
    yuan, fen = cents // 100, cents % 100
    yuan_str = str(yuan)
    if fen == 0 and len(yuan_str) >= 2 and len(set(yuan_str)) == 1:
        return True  # e.g. 11.00, 22.00, 88.00, 222.00
    if len(digits) >= 3 and len(set(digits)) == 1:
        return True  # e.g. 1.11, 8.88, 11.11, 22.22
    if len(digits) >= 4 and len(set(digits[-3:])) == 1 and digits[-1] != "0":
        return True  # e.g. 18.88, 26.66, 19.99
    if len(digits) >= 4 and len(digits) % 2 == 0 and digits[:len(digits) // 2] * 2 == digits:
        return True  # e.g. 12.12, 25.25
    if len(digits) >= 4 and digits == digits[::-1]:
        return True  # e.g. 12.21, 15.51, 10.01
    if len(digits) >= 4:
        diffs = [int(digits[i + 1]) - int(digits[i]) for i in range(len(digits) - 1)]
        if all(d == 1 for d in diffs) or all(d == -1 for d in diffs):
            return True  # e.g. 12.34, 23.45, 43.21
    if cents >= 1000 and cents % 1000 == 0:
        return True  # e.g. 10.00, 20.00, 50.00, 100.00
    return False


def special_bottom_number(df, o, c, h, l):
    """Recent 60-session swing bottom landing on a special number with stabilization."""
    n = len(c)
    if n < 20:
        return False
    cl = float(c[-1])
    if cl <= 0:
        return False
    lookback = min(n, 60)
    window_l = l[-lookback:]
    rel_idx = int(np.argmin(window_l))
    trough_idx = n - lookback + rel_idx
    age = n - 1 - trough_idx
    if age > 10:
        return False
    trough = float(l[trough_idx])
    if not is_special_price(trough):
        return False
    # Must be a real swing bottom (>= 12% below 60-day high) and not at 80% historical top
    high_win = float(np.max(h[-lookback:]))
    if high_win <= 0 or trough > high_win * 0.88 + 1e-10:
        return False
    cutoff = (pd.Timestamp(df.day.iloc[-1]) - pd.DateOffset(years=3)).date().isoformat()
    recent = c[df.day.to_numpy() >= cutoff]
    if len(recent) < 60:
        recent = c
    if 100.0 * float((recent <= cl).mean()) >= 80.0 - 1e-10:
        return False
    if cl < trough - 1e-10 or cl > trough * 1.20 + 1e-10:
        return False
    if not (cl >= float(o[-1]) - 1e-10 and cl >= float(c[-2]) * 0.99 - 1e-10):
        return False
    return True


def mid_yang_flat_attack(df, o, c, h, l, v):
    """Medium/large bullish ignition -> 6-22d tight shrinking consolidation -> gradual volume-expanding breakout."""
    n = len(c)
    if n < 25 or not np.all(np.isfinite(v[-25:]) & (v[-25:] > 0)):
        return False
    cl = float(c[-1])
    if cl <= 0 or not (cl > float(c[-2]) and cl >= float(o[-1]) - 1e-10):
        return False
    cutoff = (pd.Timestamp(df.day.iloc[-1]) - pd.DateOffset(years=3)).date().isoformat()
    recent = c[df.day.to_numpy() >= cutoff]
    if len(recent) < 60:
        recent = c
    if 100.0 * float((recent <= cl).mean()) >= 80.0 - 1e-10:
        return False
    gain20 = (cl / float(c[-21]) - 1.0) * 100.0 if float(c[-21]) > 0 else 0.0
    if gain20 >= 20.0 - 1e-10:
        return False
    # Scan for bullish ignition bar k occurring 8..25 sessions ago, followed by flat box and 1-3d volume attack
    for d in range(8, min(26, n - 5)):
        k = n - 1 - d
        if k < 6:
            break
        prev_c = float(c[k - 1])
        prior5_v = float(v[k - 5:k].mean())
        if prev_c <= 0 or prior5_v <= 0:
            continue
        if not (float(c[k]) > float(o[k]) and float(c[k]) >= prev_c * 1.04 - 1e-10
                and float(v[k]) >= 1.3 * prior5_v - 1e-10):
            continue
        if float(np.min(l[k + 1:])) < float(l[k]) * 0.96 - 1e-10:
            continue
        for a in (1, 2, 3):
            flat_end = n - a
            if flat_end - (k + 1) < 6:
                continue
            flat_c = c[k + 1:flat_end]
            flat_v = v[k + 1:flat_end]
            if float(flat_c.min()) <= 0:
                continue
            if float(flat_c.max()) / float(flat_c.min()) > 1.18 + 1e-10:
                continue
            if float(flat_v.min()) > 0.65 * float(v[k]) + 1e-10:
                continue
            late_flat_v = float(flat_v[-min(5, len(flat_v)):].mean())
            attack_v = float(v[flat_end:].mean())
            if late_flat_v <= 0:
                continue
            if (cl >= float(flat_c.max()) * 0.98 - 1e-10
                    and attack_v >= 1.30 * late_flat_v - 1e-10
                    and float(v[-1]) >= 1.25 * late_flat_v - 1e-10):
                return True
    return False


def pivot_low_buy(df, o, c, h, l, v):
    """Multi-week horizontal trading center (缠论中枢) with bullish stabilization at the lower edge."""
    n = len(c)
    if n < 45:
        return False
    cl = float(c[-1])
    if cl <= 0 or not (cl > float(c[-2]) and cl >= float(o[-1]) - 1e-10):
        return False
    cutoff = (pd.Timestamp(df.day.iloc[-1]) - pd.DateOffset(years=3)).date().isoformat()
    recent = c[df.day.to_numpy() >= cutoff]
    if len(recent) < 60:
        recent = c
    if 100.0 * float((recent <= cl).mean()) > 55.0 + 1e-10:
        return False
    for win in (60, 45):
        if n < win:
            continue
        wc, wh, wl = c[-win:], h[-win:], l[-win:]
        hi, lo = float(wh.max()), float(wl.min())
        if lo <= 0 or hi <= lo:
            continue
        # Box amplitude between 12% and 35% (real tradable center, neither dead flat nor runaway trend)
        if not (1.12 - 1e-10 <= hi / lo <= 1.35 + 1e-10):
            continue
        # 3 equal sub-segments must share a real overlapping center [ZD, ZG] with horizontal mean
        segs_c = np.array_split(wc, 3)
        segs_h = np.array_split(wh, 3)
        segs_l = np.array_split(wl, 3)
        zg = min(float(s.max()) for s in segs_h)
        zd = max(float(s.min()) for s in segs_l)
        if zd <= 0 or zg / zd < 1.03 - 1e-10:
            continue
        if abs(float(segs_c[2].mean()) / float(segs_c[0].mean()) - 1.0) > 0.10 + 1e-10:
            continue
        # Price currently stabilizing in the bottom 30% of the center box without breaking the floor
        pos = (cl - lo) / (hi - lo)
        q25 = float(np.percentile(wc, 25))
        if pos <= 0.30 + 1e-10 and cl <= q25 * 1.01 + 1e-10 and float(l[-1]) >= lo * 0.99 - 1e-10:
            return True
    return False


def trendline_support(df, o, c, h, l):
    """Multi-swing rising/flat support trendline (>=3 aligned swing lows) with current pullback touch."""
    n = len(c)
    if n < 80:
        return False
    cl, lo_now = float(c[-1]), float(l[-1])
    if cl <= 0 or lo_now <= 0:
        return False
    cutoff = (pd.Timestamp(df.day.iloc[-1]) - pd.DateOffset(years=3)).date().isoformat()
    recent = c[df.day.to_numpy() >= cutoff]
    if len(recent) < 60:
        recent = c
    if 100.0 * float((recent <= cl).mean()) > 65.0 + 1e-10:
        return False
    # Identify separated swing lows over up to 240 sessions (min over +-5 bars, >=10 bars apart)
    start_scan = max(5, n - 240)
    pivots = []
    for i in range(start_scan, n - 5):
        if l[i] <= float(np.min(l[i - 5:i + 6])) + 1e-10:
            if pivots and i - pivots[-1] < 10:
                if l[i] < l[pivots[-1]]:
                    pivots[-1] = i
            else:
                pivots.append(i)
    if len(pivots) < 3:
        return False
    idx_all = np.arange(n, dtype=float)
    for ii in range(len(pivots)):
        a = pivots[ii]
        la = float(l[a])
        if la <= 0:
            continue
        for jj in range(ii + 1, len(pivots)):
            b = pivots[jj]
            if b - a < 30:
                continue
            lb = float(l[b])
            if lb < la - 1e-10 or lb > la * 1.60 + 1e-10:
                continue
            slope = (lb - la) / float(b - a)
            y_now = la + slope * float(n - 1 - a)
            if y_now <= 0:
                continue
            # Current bar must be touching/holding right near the trendline after pulling back from >= +6% above
            if not (0.975 * y_now - 1e-10 <= lo_now <= 1.030 * y_now + 1e-10
                    and 0.985 * y_now - 1e-10 <= cl <= 1.060 * y_now + 1e-10):
                continue
            if float(np.max(h[max(a, n - 30):n - 1])) < y_now * 1.06 - 1e-10:
                continue
            # Require at least 3 distinct historical pivot touches within +/-2.5% spanning >= 45 sessions
            touches = [p for p in pivots if 0.975 <= float(l[p]) / (la + slope * float(p - a)) <= 1.025]
            if len(touches) < 3 or (touches[-1] - touches[0]) < 45:
                continue
            # Closes from anchor a onward must not have meaningfully broken below the trendline
            line_vals = la + slope * (idx_all[a:] - float(a))
            if float(np.min(c[a:] / line_vals)) < 0.965 - 1e-10:
                continue
            return True
    return False


# 40-point Min-Max normalized 1-year (240d) & 6-month (120d) reference curves
# derived from 三六零 (601360) pre-launch (2026-12-18) / launch (2026-12-22) plus
# wavy-flat consolidation variants ("波浪式下降" & "波浪式横盘后下探挖坑启动").
_WASH_X40 = np.linspace(0.0, 1.0, 40)


def _wash_z(arr):
    s = float(arr.std())
    return (arr - float(arr.mean())) / s if s > 1e-12 else np.zeros_like(arr)


_WASH_1Y_TEMPLATES = [
    _wash_z(np.array(t, dtype=float))
    for t in (
        # 601360 1Y pre-launch (2026-12-18)
        [0.5233, 0.6334, 1.0, 0.8128, 0.8314, 0.7338, 0.9112, 0.6457, 0.8749, 0.6107,
         0.5561, 0.5818, 0.6036, 0.6141, 0.7154, 0.6078, 0.5541, 0.4516, 0.2741, 0.3454,
         0.2247, 0.2275, 0.2091, 0.2034, 0.3921, 0.3608, 0.2278, 0.3118, 0.2601, 0.2346,
         0.2676, 0.273, 0.1734, 0.1327, 0.161, 0.0876, 0.0, 0.1161, 0.1628, 0.0899],
        # 601360 1Y launch (2026-12-22)
        [0.5053, 0.6243, 1.0, 0.795, 0.7831, 0.9072, 0.8007, 0.6636, 0.756, 0.556,
         0.54, 0.5638, 0.5975, 0.5706, 0.6534, 0.5732, 0.4809, 0.3943, 0.3352, 0.2726,
         0.2327, 0.2716, 0.2702, 0.2453, 0.4142, 0.3511, 0.2137, 0.3021, 0.2406, 0.2376,
         0.3027, 0.2561, 0.1711, 0.1056, 0.1555, 0.0894, 0.0, 0.196, 0.1563, 0.3198],
        # 1Y halving -> wavy-flat consolidation -> pit drop -> launch
        [0.70, 0.88, 1.00, 0.86, 0.74, 0.64, 0.55, 0.48, 0.42, 0.38,
         0.32, 0.36, 0.42, 0.35, 0.28, 0.34, 0.40, 0.36, 0.29, 0.33,
         0.39, 0.34, 0.28, 0.35, 0.41, 0.36, 0.29, 0.34, 0.38, 0.32,
         0.26, 0.20, 0.14, 0.08, 0.02, 0.00, 0.12, 0.18, 0.16, 0.28],
    )
]

_WASH_6M_TEMPLATES = [
    _wash_z(np.array(t, dtype=float))
    for t in (
        # 601360 6M wavy-declining pre-launch (2026-12-18)
        [0.436, 0.5872, 0.4573, 0.6094, 0.602, 0.5069, 0.6721, 0.5184, 0.6753, 1.0,
         0.94, 0.8732, 0.7693, 0.5652, 0.5135, 0.77, 0.6245, 0.6518, 0.5495, 0.5699,
         0.6805, 0.6649, 0.649, 0.677, 0.484, 0.4359, 0.5143, 0.3103, 0.2548, 0.3916,
         0.3594, 0.2131, 0.1168, 0.0, 0.0028, 0.3001, 0.3481, 0.4085, 0.2649, 0.2265],
        # 601360 6M wavy-declining launch (2026-12-22)
        [0.5764, 0.5811, 0.5718, 0.6548, 0.6825, 0.7026, 0.5014, 0.6189, 0.9317, 1.0,
         0.9466, 0.861, 0.6246, 0.542, 0.7534, 0.721, 0.6881, 0.5899, 0.6783, 0.6069,
         0.7303, 0.7618, 0.7569, 0.6244, 0.4459, 0.4533, 0.4613, 0.2815, 0.4374, 0.3975,
         0.3435, 0.2271, 0.1057, 0.0, 0.2485, 0.4868, 0.4652, 0.3919, 0.4133, 0.7989],
        # 6M wavy-flat consolidation -> pit drop -> pre-launch
        [0.62, 0.72, 0.82, 0.74, 0.60, 0.56, 0.68, 0.80, 0.92, 0.84,
         0.68, 0.58, 0.64, 0.78, 0.88, 0.76, 0.62, 0.55, 0.66, 0.82,
         0.90, 0.78, 0.64, 0.58, 0.70, 0.76, 0.62, 0.48, 0.36, 0.26,
         0.16, 0.08, 0.02, 0.00, 0.12, 0.28, 0.36, 0.32, 0.26, 0.30],
        # 6M wavy-flat consolidation -> pit drop -> launch
        [0.62, 0.72, 0.82, 0.74, 0.60, 0.56, 0.68, 0.80, 0.92, 0.84,
         0.68, 0.58, 0.64, 0.78, 0.88, 0.76, 0.62, 0.55, 0.66, 0.82,
         0.90, 0.78, 0.64, 0.58, 0.70, 0.76, 0.62, 0.48, 0.36, 0.26,
         0.16, 0.08, 0.02, 0.00, 0.20, 0.40, 0.44, 0.38, 0.46, 0.78],
    )
]


def _wash_corr_max(arr, templates):
    y = np.interp(_WASH_X40, np.linspace(0.0, 1.0, len(arr)), arr)
    zy = _wash_z(y)
    return max(float(np.dot(zy, zt) / 40.0) for zt in templates)


def half_year_wash_launch(o, c, h, l, v, m20):
    """半年洗盘准备启动: 1-year halving (>=44% drawdown) -> ~6-month wavy consolidation
    (declining or horizontal) -> recent pit undercut -> bottom volume yang bar ->
    ready-to-launch / early main-rally zone, paired with 1Y (240d) & 6M (120d) curves."""
    n = len(c)
    if n < 180:
        return False
    w1y = min(240, n)
    if not np.all(np.isfinite(v[-w1y:]) & (v[-w1y:] > 0)):
        return False
    # 1. 1-year high (>=55 bars ago) and recent pit low (within last 40 bars) showing halving
    start_1y = n - w1y
    hi_idx = start_1y + int(np.argmax(h[start_1y:]))
    if n - 1 - hi_idx < 55:
        return False
    high_1y = float(h[hi_idx])
    pit_start = max(hi_idx + 45, n - 40)
    if pit_start >= n - 2:
        return False
    pit_idx = pit_start + int(np.argmin(l[pit_start:n - 1]))
    low_pit = float(l[pit_idx])
    if high_1y <= 0 or low_pit <= 0 or low_pit > high_1y * 0.56 + 1e-10:
        return False
    # 2. Half-year wavy consolidation prior to the pit with contracted volume
    wash_start = max(hi_idx + 15, pit_idx - 135)
    wash_end = pit_idx - 10
    if wash_end - wash_start < 45:
        return False
    wash_c = c[wash_start:wash_end]
    wash_v = v[wash_start:wash_end]
    if float(wash_c.mean()) > high_1y * 0.80 + 1e-10:
        return False
    sm = np.convolve(wash_c, np.ones(5) / 5.0, mode="valid")
    waves, direction, anchor = 0, 0, float(sm[0])
    for val in sm[1:]:
        vf = float(val)
        if direction >= 0:
            if vf > anchor:
                anchor = vf
            elif vf <= anchor * 0.94:
                waves += 1
                direction = -1
                anchor = vf
        else:
            if vf < anchor:
                anchor = vf
            elif vf >= anchor * 1.06:
                waves += 1
                direction = 1
                anchor = vf
    if waves < 3:
        return False
    peak_v = float(v[max(0, hi_idx - 8):min(n, hi_idx + 9)].mean())
    if peak_v > 0 and float(wash_v.mean()) > peak_v * 0.80 + 1e-10:
        return False
    # 3. Clear pit undercut below consolidation and current price in early launch zone
    if (low_pit > float(np.median(wash_c)) * 0.90 + 1e-10
            or low_pit > float(np.percentile(wash_c, 25)) * 0.95 + 1e-10):
        return False
    cl = float(c[-1])
    if not (low_pit * 1.04 - 1e-10 <= cl <= low_pit * 1.40 + 1e-10 and cl <= high_1y * 0.70 + 1e-10):
        return False
    if np.isfinite(m20[-1]) and cl < float(m20[-1]) * 0.97 - 1e-10:
        return False
    # 4. At least one bottom volume-expanding bullish bar since the pit
    has_vol_yang = False
    for k in range(max(6, pit_idx), n):
        prev_c = float(c[k - 1])
        prior5_v = float(v[k - 5:k].mean())
        if prev_c > 0 and prior5_v > 0:
            if (float(c[k]) > float(o[k])
                    and (float(c[k]) / prev_c - 1.0 >= 0.035 - 1e-10
                         or (float(c[k]) - float(o[k])) / float(o[k]) >= 0.03 - 1e-10)
                    and float(v[k]) >= 1.8 * prior5_v - 1e-10):
                has_vol_yang = True
                break
    if not has_vol_yang:
        return False
    # 5. 1-year & 6-month normalized curve template pairing
    corr_1y = _wash_corr_max(c[start_1y:], _WASH_1Y_TEMPLATES)
    corr_6m = _wash_corr_max(c[n - 120:], _WASH_6M_TEMPLATES)
    return bool(corr_1y >= 0.78 - 1e-10 and corr_6m >= 0.72 - 1e-10)


def healthy_volume_price(o, c, h, l, v, m5, m10, m20):
    """Volume-price rising together with moderate volume expansion and non-overextended gains."""
    n = len(c)
    if n < 21 or not np.all(np.isfinite(v[-10:]) & (v[-10:] > 0)):
        return False
    if not (np.isfinite(m5[-1]) and np.isfinite(m10[-1]) and np.isfinite(m20[-1]) and m20[-1] > 0):
        return False
    # 1. Price rising steadily & above moving averages
    ret3 = (float(c[-1]) / float(c[-4]) - 1.0) * 100.0 if float(c[-4]) > 0 else 0.0
    if not (1.5 <= ret3 < 20.0):
        return False
    if not (float(c[-1]) > float(c[-2]) and float(c[-1]) >= float(o[-1]) * 0.995):
        return False
    if not (float(c[-1]) > float(m5[-1]) >= float(m10[-1]) * 0.995 and float(c[-1]) > float(m20[-1])):
        return False
    # 2. Gains not overextended (5d < 15%, 10d < 22%, 20d < 20%, BIAS20 <= 12%)
    ret5 = (float(c[-1]) / float(c[-6]) - 1.0) * 100.0 if float(c[-6]) > 0 else 0.0
    ret10 = (float(c[-1]) / float(c[-11]) - 1.0) * 100.0 if float(c[-11]) > 0 else 0.0
    ret20 = (float(c[-1]) / float(c[-21]) - 1.0) * 100.0 if float(c[-21]) > 0 else 0.0
    bias20 = (float(c[-1]) / float(m20[-1]) - 1.0) * 100.0
    if ret5 >= 15.0 or ret10 >= 22.0 or ret20 >= 20.0 or bias20 > 12.0:
        return False
    # 3. Moderate sustained volume expansion (not a 1-day blow-off spike) + up-day vol > down-day vol
    prior5_v = float(v[-8:-3].mean())
    recent3_v = float(v[-3:].mean())
    prev5_v = float(v[-6:-1].mean())
    if prior5_v <= 0 or prev5_v <= 0:
        return False
    vol_step = recent3_v / prior5_v
    day_ratio = float(v[-1]) / prev5_v
    if not (1.10 <= vol_step <= 2.20 and 0.95 <= day_ratio <= 2.60):
        return False
    chg = np.diff(c[-10:])
    vols = v[-9:]
    up_v = vols[chg > 0]
    dn_v = vols[chg < 0]
    if len(up_v) == 0:
        return False
    if len(dn_v) > 0 and float(up_v.mean()) <= float(dn_v.mean()):
        return False
    return True


def watch_pool_limit(patterns) -> int:
    """Selected stocks stay in watch pool for up to 3 trading days before exit on lost conditions."""
    return DEFAULT_WATCH_DAYS


def should_retain_watch(row: dict, entry_info: dict, bars: list) -> tuple:
    """Evaluate whether a previously selected stock stays in the observation pool.

    Returns (keep: bool, watch_days: int, watch_limit: int, watch_gain: float | None).
    """
    entry_day = str(entry_info.get("entry_day") or "")
    entry_price = entry_info.get("entry_price")
    entry_patterns = list(entry_info.get("entry_patterns") or [])
    watch_limit = watch_pool_limit(entry_patterns)

    price = row.get("price")
    watch_gain = None
    if price and entry_price and entry_price > 0:
        watch_gain = round((float(price) / float(entry_price) - 1.0) * 100.0, 2)

    # Count trading sessions strictly after entry_day (0 on entry_day itself)
    watch_days = sum(1 for b in (bars or []) if str(b[0]) > entry_day) if entry_day else 0

    # 1. Any risk/technical exclusion immediately removes it from watch pool
    if row.get("excluded"):
        return False, watch_days, watch_limit, watch_gain
    # 2. If it freshly triggers any pattern today (and isn't excluded), keep it
    if row.get("pick"):
        return True, watch_days, max(watch_limit, watch_pool_limit(row.get("patterns"))), watch_gain
    # 3. Stop-loss exit: drop > 8% below entry price
    if watch_gain is not None and watch_gain <= WATCH_STOP_LOSS:
        return False, watch_days, watch_limit, watch_gain
    # 4. Take-profit exit: already rallied >= +20% without a new setup
    if watch_gain is not None and watch_gain >= WATCH_TAKE_PROFIT:
        return False, watch_days, watch_limit, watch_gain
    # 5. Break below MA20 by >3% while down >5% from entry
    if bars and len(bars) >= 20 and price and watch_gain is not None and watch_gain <= -5.0:
        ma20 = sum(float(b[2]) for b in bars[-20:]) / 20.0
        if float(price) < ma20 * 0.97:
            return False, watch_days, watch_limit, watch_gain
    # 6. Time-window exit: exceeded max observation trading days
    if watch_days > watch_limit:
        return False, watch_days, watch_limit, watch_gain
    return True, watch_days, watch_limit, watch_gain


def shrink_hold(o, c, l, v):
    """Volume-surge advance followed by 2-3 days of steadily shrinking volume without a lower low."""
    if len(c) < 16 or not np.all(np.isfinite(v[-9:]) & (v[-9:] > 0)):
        return False
    for d in (2, 3):
        k = len(c) - 1 - d
        if k < 10:
            continue
        if not (c[k] > o[k] and c[k] >= c[k-1] * 1.03 - 1e-10
                and v[k] >= 1.8 * v[k-5:k].mean() - 1e-10):
            continue
        if not (np.all(np.diff(v[k:]) < 0) and v[-1] <= 0.70 * v[k] + 1e-10):
            continue
        if (min(l[k+1:]) >= min(l[k-10:k+1]) - 1e-10
                and min(l[k+1:]) >= l[k] * 0.975 - 1e-10
                and c[-1] >= l[k] * 0.98 - 1e-10
                and (d == 2 or l[-1] >= min(l[k+1:-1]) - 1e-10)):
            return True
    return False


def shrink_harami(df, o, c, h, l, v):
    """Low-position bearish inside bar on shrinking volume without breaking the prior low."""
    if len(c) < 21 or not np.all(np.isfinite(v[-6:]) & (v[-6:] > 0)):
        return False
    body = c - o
    if body[-2] / o[-2] > -0.02 + 1e-10 or body[-1] >= 0:
        return False
    if abs(body[-1]) > abs(body[-2]) * 0.65 + 1e-10:
        return False
    if not (l[-1] >= l[-2] - 1e-10 and h[-1] <= h[-2] + 1e-10
            and c[-1] >= c[-2] - 1e-10 and o[-1] <= o[-2] + 1e-10):
        return False
    if not (v[-1] < v[-2] and v[-1] <= 0.85 * v[-6:-1].mean() + 1e-10):
        return False
    if c[-1] > min(c[-20:]) * 1.15 + 1e-10:
        return False
    cutoff = (pd.Timestamp(df.day.iloc[-1]) - pd.DateOffset(years=3)).date().isoformat()
    recent = c[df.day.to_numpy() >= cutoff]
    return float((recent <= c[-1]).mean()) <= 0.50 + 1e-10


def bottom_start(o, c, l, v):
    """First strong rebound after a dip below a long trading range."""
    if len(c) < 76 or c[-1] < o[-1]*1.03 or c[-1] <= c[-2]:
        return False
    if not np.all(np.isfinite(v[-6:]) & (v[-6:] > 0)) or v[-1] < 1.3*v[-6:-1].mean():
        return False
    # Keep the 60-session base separate from the dip and the signal candle.
    base = c[-76:-16]
    floor = base.min()
    if base.max() > floor*1.20 or abs(base[-10:].mean()/base[:10].mean()-1) > .08:
        return False
    if c[-2] > floor*.95 or o[-1] > l[-16:].min()*1.05:
        return False
    # A later candle cannot substitute for a first rebound that lacked volume.
    dip = np.flatnonzero(c[-16:-1] <= floor*.95)[0] + len(c) - 16
    return not np.any((c[dip:-1] >= o[dip:-1]*1.03) & (c[dip:-1] > c[dip-1:-2]))


def old_duck_head(o, c, h, l, v, m5, m10, m60):
    """Old Duck Head (老鸭头): past 15d 1-3d >=10% volume surge, gentle shrinking pullback
    holding above the surge base, followed by 3-6d narrow low-volume consolidation near/above MA60."""
    n = len(c)
    if n < 60 or not np.all(np.isfinite(v[-25:]) & (v[-25:] > 0)):
        return False
    if not (np.isfinite(m60[-1]) and np.isfinite(m60[-10])
            and m60[-1] >= m60[-10] * 0.985
            and c[-1] >= m60[-1] * 0.97):
        return False
    for peak_age in range(4, 15):
        peak = n - 1 - peak_age
        if peak < 15:
            break
        after_c, after_l, after_v = c[peak + 1:], l[peak + 1:], v[peak + 1:]
        if after_c.min() > c[peak] * 0.97 or c[-1] > h[peak] * 1.01:
            continue
        if (np.diff(c[peak:]) / c[peak:-1]).min() <= -0.07:
            continue
        flat_len = None
        for fl in range(min(6, peak_age), 2, -1):
            if (c[-fl:].max() / c[-fl:].min() - 1 <= 0.045
                    and h[-fl:].max() / l[-fl:].min() - 1 <= 0.085):
                flat_len = fl
                break
        if not flat_len:
            continue
        for span in (1, 2, 3):
            start_idx = peak - span + 1
            if start_idx < 6:
                continue
            ref_close = c[start_idx - 1]
            if c[peak] < ref_close * 1.10 - 1e-10:
                continue
            surge_vol = v[start_idx:peak + 1].mean()
            if surge_vol < v[start_idx - 5:start_idx].mean() * 1.25:
                continue
            if after_v.mean() > surge_vol * 0.75 or v[-flat_len:].mean() > surge_vol * 0.70:
                continue
            base_low = min(l[start_idx], ref_close)
            if after_l.min() < base_low * 0.985 or after_c.min() < base_low:
                continue
            if max(m5[peak], m10[peak]) > m60[peak]:
                return True
    return False


def match_patterns(df, volume, code):
    close = pd.Series(df.close.to_numpy(), index=pd.to_datetime(df.day))
    weekly = weekly_cross(close)
    hits = ["周线突破60周均线"] if weekly else []
    if len(df) < 3:
        return hits, weekly
    o,c,h,l = (df[k].to_numpy(dtype=float) for k in ("open","close","high","low"))
    v = df.day.map(volume).to_numpy(dtype=float)
    if bottom_start(o, c, l, v):
        hits.append(BOTTOM_START)
    if shrink_harami(df, o, c, h, l, v):
        hits.append(SHRINK_HARAMI)
    if shrink_hold(o, c, l, v):
        hits.append(SHRINK_HOLD)
    if low_test_digest(df, o, c, h, l, v):
        hits.append(LOW_TEST_DIGEST)
    if channel_pullback(df, o, c, h, l, v):
        hits.append(CHANNEL_PULLBACK)
    if bottom_vol_flat(df, o, c, h, l, v):
        hits.append(BOTTOM_VOL_FLAT)
    if bottom_yang_shrink_pullback(df, o, c, h, l, v, code):
        hits.append(BOTTOM_YANG_SHRINK_PULLBACK)
    if chip_activation_hill(df, o, c, h, l, v):
        hits.append(CHIP_ACTIVATION_HILL)
    if intraday_healthy_pullback(df, o, c, h, l, v):
        hits.append(INTRADAY_HEALTHY_PULLBACK)
    if special_bottom_number(df, o, c, h, l):
        hits.append(SPECIAL_LOW)
    if mid_yang_flat_attack(df, o, c, h, l, v):
        hits.append(MID_YANG_FLAT_ATTACK)
    if pivot_low_buy(df, o, c, h, l, v):
        hits.append(PIVOT_LOW_BUY)
    if trendline_support(df, o, c, h, l):
        hits.append(TRENDLINE_SUPPORT)
    body = c-o
    size = body/o
    rising = c[-1] > c[-2]
    boosted = len(v)>=6 and v[-1] >= 1.5*v[-6:-1].mean()
    if (size[-2] <= -.01 and size[-1] >= .02 and o[-1] <= c[-2]
            and c[-1] >= o[-2] and body[-1] > -body[-2]):
        hits.append("阳包阴")
    if (np.all(body[-3:]>0) and np.all(np.diff(c[-3:])>0)
            and np.all(np.diff(body[-3:])>0) and np.all(h[-3:]-c[-3:] <= body[-3:]*.5)):
        hits.append("红三兵")
    if len(c)>=8:
        falling = c[-3] < c[-8]
        if (falling and size[-3] <= -.03 and abs(size[-2]) <= .015 and size[-1]>=.03
                and c[-1] >= (o[-3]+c[-3])/2 and max(o[-2],c[-2]) <= c[-3]*1.01):
            hits.append("启明星")
        if falling and body[-1]>0:
            for i in (-2,-3):
                if (size[i]<=-.03 and o[-1]>c[-2] and o[-1]<o[i]
                        and c[-1]>=c[i]-body[i]*2/3 and (i==-2 or abs(size[-2])<=.015)):
                    hits.append("旭日东升")
                    break
        if (size[-3]>0 and -.02<=size[-2]<0 and size[-1]>=.03 and c[-1]>max(h[-3:-1])
                and v[-3]>v[-8:-3].mean() and v[-1]>v[-6:-1].mean() and v[-2]<min(v[-3],v[-1])):
            hits.append("多方炮")
        if (falling and size[-3]<=-.03 and abs(body[-2])<=abs(body[-3])*.5
                and l[-2]>=l[-3] and h[-2]<=h[-3] and body[-1]>0 and rising
                and c[-3]<=min(c[-min(20,len(c)):-2])*1.03):
            hits.append("低位孕线")
        if np.all(np.diff(c[-4:])>0) and np.all(np.diff(v[-4:])>0) and c[-1] >= c[-4] * 1.03:
            hits.append("量价齐升")
        for n in range(5,min(10,len(c))+1):
            if (np.all((size[-n:]>0)&(size[-n:]<=.03)) and c[-1]>c[-n]
                    and 1.05*v[-n:-n+2].mean() <= v[-2:].mean() <= 2*v[-n:-n+2].mean()):
                hits.append("温和放量小阳线堆")
                break
    if len(c)>=11:
        j = np.argmin(c[-10:])+len(c)-10
        if (len(c)-5<=j<len(c)-1 and c[j]<=.92*max(c[j-5:j])
                and c[-1]>=1.06*c[j] and rising and np.all(np.diff(c[j:])>0)):
            hits.append("V形反转")
        if (c[-4] >= c[-10]*1.06 and .90*c[-4] <= c[-1]<c[-4]
                and c[-2]<c[-4] and v[-3:].mean()<.75*v[-8:-3].mean() and body[-1]>0):
            hits.append("缩量回踩")
    if len(c)>=21:
        platform = max(h[-21:-1])/min(l[-21:-1]) <= 1.15
        breakout = c[-1]>max(h[-21:-1])
        if platform and breakout and v[-1]>=2*v[-6:-1].mean():
            hits.append("倍量突破平台")
        if (boosted and rising and body[-1]>0 and np.isfinite(v[-21:]).all()
                and np.argmin(v[-21:-1])>=15 and min(l[-6:-1])<=min(l[-21:-1])*1.02):
            hits.append("地量见地价后放量")
        limit = .3 if code.startswith(("4","8","92")) else .2 if code.startswith(("30","68")) else .1
        capped = (abs(c[1:]-c[:-1]*(1+limit))<=.006) & (c[1:]==h[1:])
        if capped[-1] and not capped[-2] and breakout:
            hits.append("涨停板突破")
        for i in range(-4,-16,-1):
            peak = c[i]
            trough = min(c[i+1:-1])
            if (peak>=min(c[i-5:i])*1.06 and peak==max(c[i:-1])
                    and .85*peak<=trough<=.97*peak and c[-1]>peak):
                hits.append("N字起步")
                if capped[i] and capped[-1]:
                    hits.append("N字涨停")
                break
        if capped[-1] and any(capped[-10:-2]) and c[-2]<max(c[-10:-2])*.97:
            hits.append("涨停回马枪")
        hits.extend(consolidation(c,h,l,v,boosted))
        if boosted:
            hits.extend(bottoms(c,h,l,v))
            if cup(c,h,l,v):
                hits.append("杯柄突破")
            if len(c)>=41:
                arc = np.array([a.mean() for a in np.split(c[-41:-1],5)])
                if (arc[0]>arc[1]>arc[2]<arc[3]<arc[4] and arc[2]<.94*arc[0]
                        and arc[4]>arc[2]*1.04 and c[-1]>max(h[-11:-1])):
                    hits.append("圆弧底")
        m5,m10,m20,m60 = [close.rolling(n).mean().to_numpy() for n in (5,10,20,60)]
        if deep_drop_space(df, o, c, h, l, v, m20):
            hits.append(DEEP_DROP_SPACE)
        if half_year_wash_launch(o, c, h, l, v, m20):
            hits.append(HALF_YEAR_WASH_LAUNCH)
        if healthy_volume_price(o, c, h, l, v, m5, m10, m20):
            hits.append(VOL_PRICE_HEALTHY)
        n_hit, n_confirm = n_first_two_legs(o, c, h, l, v, m20, code)
        if n_hit:
            hits.append(N_TWO_LEGS)
            if n_confirm:
                hits.append(N_CONFIRM)
        cross = (m5[1:]>m10[1:]) & (m5[:-1]<=m10[:-1])
        if cross[-1] and rising and c[-1] >= o[-1] and m10[-1] >= m10[-5] * .99:
            hits.append("金叉起步")
        if rising and size[-1] >= .02 and o[-1]<min(m5[-1],m10[-1],m20[-1]) and c[-1]>max(m5[-1],m10[-1],m20[-1]):
            hits.append("一阳穿三线")
        if len(c)>=35 and platform and breakout and any(cross[-5:]) and m5[-1]>m10[-1]:
            dif = close.ewm(span=12,adjust=False).mean()-close.ewm(span=26,adjust=False).mean()
            delta = (dif-dif.ewm(span=9,adjust=False).mean()).to_numpy()
            if delta[-1]>0 and min(delta[-6:-1])<=0:
                hits.append("金叉共振")
        if len(c)>=64:
            bull = (m5>m10)&(m10>m20)&(m20>m60)
            if (bull[-1] and all(m[-1]>m[-4] for m in (m5,m10,m20,m60))
                    and m5[-1]-m60[-1]>m5[-4]-m60[-4]):
                start = np.flatnonzero(~bull)[-1]+1
                for n,ma in ((10,m10),(20,m20)):
                    if (start<len(c)-2 and np.all(l[start:-1]>ma[start:-1]*1.01)
                            and .98*ma[-1]<=l[-1]<=1.01*ma[-1] and c[-1]>=ma[-1]):
                        hits.append(f"首次回踩{n}日线")
            if (old_duck_head(o, c, h, l, v, m5, m10, m60)
                    or (cross[-1] and m20[-1]>m60[-1] and m60[-1]>m60[-5]
                        and any(bull[-21:-5]) and min(l[-6:])>m60[-1]
                        and v[-6:-1].mean()<v[-11:-6].mean())):
                hits.append("老鸭头")
    return list(dict.fromkeys(hits)), weekly

