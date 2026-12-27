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
                hits.append("均线多头排列")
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

