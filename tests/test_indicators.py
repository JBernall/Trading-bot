import numpy as np
import pandas as pd
from bot.config import Params
from bot.contracts import IND_COLS
from bot.indicators import add_indicators


def _frame(close, seed=0):
    rng = np.random.default_rng(seed)
    close = np.asarray(close, float)
    idx = pd.bdate_range("2020-01-01", periods=len(close))
    s = close * 0.01
    return pd.DataFrame({"open": close - s * 0.2, "high": close + s * 0.5, "low": close - s,
                         "close": close, "volume": rng.integers(100_000, 1_000_000, len(close)).astype(float)}, index=idx)


def _random(n=300, seed=1):
    rng = np.random.default_rng(seed)
    df = _frame(100 * np.exp(np.cumsum(rng.normal(0, 0.02, n))), seed)
    df["high"] = df[["open", "close"]].max(axis=1) * (1 + rng.uniform(0, 0.02, n))
    df["low"] = df[["open", "close"]].min(axis=1) * (1 - rng.uniform(0, 0.02, n))
    return df


def test_uptrend():
    out = add_indicators(_frame(np.linspace(100, 200, 300)), Params())
    assert set(IND_COLS) <= set(out.columns)
    last = out.iloc[-1]
    assert last.adx > 40 and last.plus_di > last.minus_di and last.rsi > 70
    assert last.ema_fast > last.ema_mid > last.ema_slow
    assert last.ema_fast_slope > 0 and last.cmf > 0


def test_causality():
    df, p, t = _random(), Params(), 200
    full = add_indicators(df, p)
    altered = df.copy()
    altered.iloc[t + 1:] *= 3
    pd.testing.assert_frame_equal(full.iloc[: t + 1], add_indicators(df.iloc[: t + 1], p))
    pd.testing.assert_frame_equal(full.iloc[: t + 1], add_indicators(altered, p).iloc[: t + 1])


def test_bounds():
    df = _random()
    df.iloc[50, :4] = 100.0  # high == low bar
    out = add_indicators(df, Params()).dropna()
    assert out.cmf.between(-1, 1).all()
    assert (out.atr_pct > 0).all() and (out.atr_pct < 0.5).all()
    assert out.rsi.between(0, 100).all() and out.adx.between(0, 100).all()
