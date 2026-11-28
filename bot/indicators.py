"""Owner: branch data-indicators."""
import numpy as np
import pandas as pd
from bot.config import Params


def _wilder(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(alpha=1 / n, adjust=False).mean()


def add_indicators(df: pd.DataFrame, p: Params) -> pd.DataFrame:
    """Return copy of df with contracts.IND_COLS added. No look-ahead: row t uses rows <= t only."""
    d = df.copy()
    h, l, c, v = d["high"], d["low"], d["close"], d["volume"]
    for name, n in (("ema_fast", p.ema_fast), ("ema_mid", p.ema_mid), ("ema_slow", p.ema_slow)):
        d[name] = c.ewm(span=n, adjust=False).mean()
    d["ema_fast_slope"] = d["ema_fast"].diff()
    d["ema_mid_slope"] = d["ema_mid"].diff()

    prev_c = c.shift(1)
    tr = pd.concat([h - l, (h - prev_c).abs(), (l - prev_c).abs()], axis=1).max(axis=1)
    up, dn = h.diff(), -l.diff()
    plus_dm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=d.index)
    minus_dm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=d.index)
    atr_adx = _wilder(tr, p.adx_period)
    d["plus_di"] = 100 * _wilder(plus_dm, p.adx_period) / atr_adx
    d["minus_di"] = 100 * _wilder(minus_dm, p.adx_period) / atr_adx
    di_sum = (d["plus_di"] + d["minus_di"]).replace(0, np.nan)
    dx = (100 * (d["plus_di"] - d["minus_di"]).abs() / di_sum).fillna(0)
    d["adx"] = _wilder(dx, p.adx_period)

    rng = h - l
    mfm = (((c - l) - (h - c)) / rng.where(rng != 0)).fillna(0)  # high == low -> MFM 0
    d["cmf"] = (mfm * v).rolling(p.cmf_period).sum() / v.rolling(p.cmf_period).sum()

    delta = c.diff()
    gain = _wilder(delta.clip(lower=0), p.rsi_period)
    loss = _wilder(-delta.clip(upper=0), p.rsi_period)
    d["rsi"] = (100 - 100 / (1 + gain / loss)).where(loss != 0, 100.0)

    d["atr"] = _wilder(tr, p.atr_period)
    d["atr_pct"] = d["atr"] / c
    d["hl_avg"] = rng.rolling(p.hl_window).mean()
    d["adtv"] = (c * v).rolling(p.adtv_window).mean()
    d["ret"] = c.pct_change()
    return d
