"""Rule-based setups used by SetupBot (setup_bot.py) and by their backtests (backtest_setup below).

opt64  : USTEC M15, long only (TradeSmart "Optimization 64 simplified" video):
         Range Filter (200, 4) last signal BUY, RSI(35) > 65, Waddah Attar Explosion (350, 30, 90, 80, 9) light green bar
         above the explosion line and the dead zone, explosion line above the dead zone. Entry next open; stop
         close - 3 x ATR(175), target close + 10.5 x ATR(175); closed after 50 candles if neither is hit.
sr     : XAGUSD M30 with H4 levels (mechanical version of VasilyTrader's silver video): an H4 swing high/low (5 candles each
         side, used only once confirmed) is tested on M30; within 12 candles a close breaks the range of the 20 candles
         before the test -> limit order at the broken range edge (retest) valid 12 candles; stop beyond the extreme of the
         setup + 0.1 ATR(14); target the nearest opposite H4 level, skipped when it is less than 1R away.
Every function only uses closed candles: the setup of candle i uses data up to and including candle i.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass
class Setup:
    dir: int                 # +1 buy, -1 sell
    entry: float | None      # limit price; None = market at the next open
    sl: float
    tp: float
    max_bars: int = 0        # close after this many candles (0 = never)
    expire_bars: int = 0     # a limit not filled within this many candles is cancelled


def _ema(x, n):
    return x.ewm(span=n, adjust=False).mean()


def _rma(x, n):
    return x.ewm(alpha=1 / n, adjust=False).mean()


def true_range(df):
    prev = df["close"].shift()
    return pd.concat([df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()], axis=1).max(axis=1)


# ---- opt64 (USTEC M15, long only) ------------------------------------------------------------------------------------
def range_filter_state(src: pd.Series, per=200, mult=4.0) -> np.ndarray:
    """+1 when the last Range Filter signal was BUY, -1 when SELL, 0 before the first one."""
    rng = (_ema(_ema((src - src.shift()).abs(), per), per * 2 - 1) * mult).to_numpy()
    s = src.to_numpy()
    f = np.empty(len(s)); f[0] = s[0]
    for i in range(1, len(s)):
        p = f[i - 1]
        f[i] = (p if s[i] - rng[i] < p else s[i] - rng[i]) if s[i] > p else (p if s[i] + rng[i] > p else s[i] + rng[i])
    state = np.zeros(len(s)); up = dn = 0; st = 0
    for i in range(1, len(s)):
        up = up + 1 if f[i] > f[i - 1] else 0 if f[i] < f[i - 1] else up
        dn = dn + 1 if f[i] < f[i - 1] else 0 if f[i] > f[i - 1] else dn
        if s[i] > f[i] and up > 0:
            st = 1
        elif s[i] < f[i] and dn > 0:
            st = -1
        state[i] = st
    return state


def rsi(c: pd.Series, n: int) -> pd.Series:
    d = c.diff()
    return 100 - 100 / (1 + _rma(d.clip(lower=0), n) / _rma(-d.clip(upper=0), n))


def opt64_frame(df: pd.DataFrame) -> pd.DataFrame:
    c = df["close"]
    tr = true_range(df)
    macd = _ema(c, 30) - _ema(c, 90)
    t1 = ((macd - macd.shift()) * 350).to_numpy()
    e1 = (2 * 9 * c.rolling(80).std(ddof=0)).to_numpy()
    dz = (_rma(tr, 100) * 3.7).to_numpy()
    up = np.where(t1 >= 0, t1, 0.0)
    prev = np.concatenate([[np.nan], up[:-1]])
    light = (up > 0) & (up < prev)
    sig = (range_filter_state(c) == 1) & (rsi(c, 35).to_numpy() > 65) & light & (up > e1) & (up > dz) & (e1 > dz)
    sig[:300] = False                                         # indicator warm-up
    return pd.DataFrame({"sig": sig, "atr": _rma(tr, 175).to_numpy()}, index=df.index)


def opt64_setup(df: pd.DataFrame, i: int = -1, frame: pd.DataFrame | None = None) -> Setup | None:
    f = frame if frame is not None else opt64_frame(df)
    if not f["sig"].iloc[i]:
        return None
    c, a = float(df["close"].iloc[i]), float(f["atr"].iloc[i])
    return Setup(dir=1, entry=None, sl=c - 3 * a, tp=c + 10.5 * a, max_bars=50)


# ---- sr (XAGUSD M30 + H4 levels) -------------------------------------------------------------------------------------
def h4_levels(h4: pd.DataFrame, k=5):
    """[(time the level becomes known, price)] for swing highs (resistance) and lows (support)."""
    H, L = h4["high"].to_numpy(), h4["low"].to_numpy()
    step = h4.index[1] - h4.index[0] if len(h4) > 1 else pd.Timedelta(hours=4)
    res, sup = [], []
    for i in range(k, len(h4) - k):
        known = h4.index[i + k] + step
        if H[i] == H[i - k:i + k + 1].max():
            res.append((known, H[i]))
        if L[i] == L[i - k:i + k + 1].min():
            sup.append((known, L[i]))
    return res, sup


def sr_setup(m30: pd.DataFrame, h4: pd.DataFrame, i: int = -1, k=5, rng=20, wait=12, levels=None, atr=None) -> Setup | None:
    """Setup whose range break closes on candle i (a test on one of the previous `wait`-1 candles, no earlier break)."""
    n = len(m30); j = i % n
    res, sup = levels if levels is not None else h4_levels(h4, k)
    a = atr if atr is not None else _rma(true_range(m30), 14).to_numpy()
    t = m30.index; H, L, C = (m30[c].to_numpy() for c in ("high", "low", "close"))
    for ti in range(j - 1, max(rng, j - wait), -1):           # nearest test first
        now = t[ti]; tol = 0.3 * a[ti]
        R = [p for c, p in res if c <= now][-60:]; S = [p for c, p in sup if c <= now][-60:]
        for d, lv in ((-1, R), (1, S)):
            hit = [p for p in lv if (abs((H[ti] if d == -1 else L[ti]) - p) <= tol or H[ti] >= p >= L[ti]) and d * (C[ti] - p) >= -tol]
            if not hit:
                continue
            brk = L[ti - rng:ti].min() if d == -1 else H[ti - rng:ti].max()
            closes = C[ti + 1:j + 1]
            through = np.flatnonzero(d * (closes - brk) > 0)
            if len(through) == 0 or through[0] != len(closes) - 1:
                continue                                       # no break yet, or it broke earlier
            ext = H[ti - rng:j + 1].max() if d == -1 else L[ti - rng:j + 1].min()
            stop = ext - d * 0.1 * a[j]
            risk = d * (brk - stop)
            if risk <= 0:
                continue
            tg = [p for p in (S if d == -1 else R) if d * (p - brk) > 0]
            if not tg:
                continue
            tp = max(tg) if d == -1 else min(tg)
            if d * (tp - brk) < risk:
                continue
            return Setup(dir=d, entry=float(brk), sl=float(stop), tp=float(tp), expire_bars=wait)
    return None


# ---- backtest (same execution model as the bot) ----------------------------------------------------------------------
def backtest_setup(df: pd.DataFrame, setup_at, cost=0.0, start=300) -> pd.DataFrame:
    """setup_at(i) -> Setup | None for candle i. Market setups fill at the next open, limits when a later candle touches
    the price (within expire_bars). Stop before target when both are touched in one candle; time exit at the close.
    One position at a time. Returns trades with pnl in price units (after `cost`) and R."""
    O, H, L, C = (df[c].to_numpy() for c in ("open", "high", "low", "close"))
    out, i, n = [], start, len(df)
    while i < n - 1:
        s = setup_at(i)
        if s is None:
            i += 1
            continue
        if s.entry is None:
            e, k0 = O[i + 1], i + 1
            first = k0
        else:
            e = k0 = None
            for m in range(i + 1, min(i + 1 + s.expire_bars, n)):
                if (H[m] >= s.entry) if s.dir == -1 else (L[m] <= s.entry):
                    e, k0 = s.entry, m
                    break
            if e is None:
                i += 1
                continue
            first = k0 + 1
        risk = s.dir * (e - s.sl)
        if risk <= 0:
            i += 1
            continue
        px = m = None
        for m in range(first, n):
            if (L[m] <= s.sl) if s.dir == 1 else (H[m] >= s.sl):
                px = s.sl
                break
            if (H[m] >= s.tp) if s.dir == 1 else (L[m] <= s.tp):
                px = s.tp
                break
            if s.max_bars and m - k0 + 1 >= s.max_bars:
                px = C[m]
                break
        if px is None:
            break
        pnl = s.dir * (px - e) - cost
        out.append({"time": df.index[m], "dir": s.dir, "entry": e, "exit": px, "pnl": pnl, "R": pnl / risk})
        i = m + 1
    return pd.DataFrame(out)
