import numpy as np
import pandas as pd
from bot.config import Params
from bot.contracts import Position
from bot.signals import plan_day

P = Params(ema_slow=5, trend_window=2, rsi_window=2, exit_trend_window=2, corr_window=5)


def frame(n=12, seed=0, **over):
    """Synthetic uptrend frame that passes every entry rule; override columns via kwargs."""
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2024-01-01", periods=n)
    close = 100 * np.cumprod(1 + 0.002 + 0.005 * rng.standard_normal(n))
    df = pd.DataFrame({"open": close, "high": close * 1.01, "low": close * 0.99, "close": close,
                       "volume": 1e7}, index=idx)
    df["ema_fast"], df["ema_mid"], df["ema_slow"] = close * 0.99, close * 0.97, close * 0.95
    df["ema_fast_slope"], df["ema_mid_slope"] = 0.1, 0.1
    df["adx"], df["plus_di"], df["minus_di"] = 35.0, 30.0, 10.0
    df["cmf"], df["rsi"] = 0.2, 60.0
    df["atr_pct"] = 0.01
    df["atr"] = close * 0.01
    df["hl_avg"] = close * 0.02
    df["adtv"] = 1e9
    df["ret"] = df.close.pct_change()
    for k, v in over.items():
        df[k] = v
    return df


def test_entry_levels_and_risk_cap():
    p = Params(**{**P.__dict__, "max_per_asset": 1.0})
    f = frame()
    d = f.index[-1]
    plan = plan_day({"GLD": f}, d, [], 10_000, 10_000, p)
    (e,) = plan.entries
    c = f.close.iloc[-1]
    assert np.isclose(e.limit_price, c - 0.3 * c * 0.02)            # ADX 35 -> k_strong
    assert np.isclose(e.stop, e.limit_price * (1 - 1.5 * 0.01))
    assert np.isclose(e.take_profit, e.limit_price * (1 + 2.0 * 0.01))
    assert (e.limit_price - e.stop) * e.qty <= 0.01 * 10_000 + 1e-9
    assert np.isclose(e.ck, 0.33 + 0.22 + 0.33)


def test_vetoes_recorded():
    frames = {"GLD": frame(rsi=80.0), "XLK": frame(adtv=1.0), "XLE": frame().iloc[-3:], "XLF": frame(cmf=0.0)}
    plan = plan_day(frames, frames["GLD"].index[-1], [], 10_000, 10_000, P)
    assert plan.vetoes == {"GLD": "rsi", "XLK": "adtv", "XLE": "history", "XLF": "trend"}
    assert plan.entries == []


def test_emergency_exit():
    spy = frame(seed=1)
    spy.loc[spy.index[-1], "ret"] = -0.04
    frames = {"SPY": spy, "GLD": frame()}
    d = spy.index[-1]
    pos = [Position("GLD", 5, 100, spy.index[0], 90, 120)]
    plan = plan_day(frames, d, pos, 10_000, 9_500, P)
    assert [(x.ticker, x.qty, x.reason) for x in plan.exits] == [("GLD", 5, "emergency")]
    assert plan.entries == []


def test_trailing_update_never_lowers_stop():
    f = frame()
    pos = [Position("GLD", 5, 100, f.index[0], 1e6, 120, tp1_done=True)]
    plan = plan_day({"GLD": f}, f.index[-1], pos, 10_000, 9_500, P)
    (u,) = plan.updates
    assert u.stop == 1e6 and np.isclose(u.take_profit, f.close.iloc[-1] * 1.02)


def test_no_lookahead():
    frames = {t: frame(n=40, seed=i, adx=20 + 15 * np.random.default_rng(i).random(40))
              for i, t in enumerate(["GLD", "XLK", "SPY", "TLT"])}
    pos = [Position("TLT", 3, 100, frames["TLT"].index[0], 90, 120)]
    for d in frames["GLD"].index[10::7]:
        cut = {t: f.loc[:d] for t, f in frames.items()}
        assert plan_day(frames, d, pos, 10_000, 9_000, P) == plan_day(cut, d, pos, 10_000, 9_000, P)


def test_same_day_candidates_corr_checked_against_each_other():
    f = frame(n=12, seed=3)
    p = Params(**{**P.__dict__, "max_per_asset": 0.05})
    plan = plan_day({"GLD": f, "XLK": f.copy()}, f.index[-1], [], 10_000, 10_000, p)
    assert [e.ticker for e in plan.entries] == ["GLD"] and plan.vetoes == {"XLK": "corr_asset"}


def test_emergency_uses_last_benchmark_bar_on_weekend():
    spy = frame(seed=1)
    spy.loc[spy.index[-1], "ret"] = -0.04                      # Friday crash
    sat = spy.index[-1] + pd.Timedelta(days=1)
    btc = frame(n=13, seed=2)
    btc.index = list(spy.index) + [sat]
    pos = [Position("BTC-USD", 1, 100, spy.index[0], 90, 120)]
    plan = plan_day({"SPY": spy, "BTC-USD": btc}, sat, pos, 10_000, 9_900, P)
    assert [x.reason for x in plan.exits] == ["emergency"]


def _held(f, stop, tp=1e9):
    return Position("AAA", 10, 100.0, f.index[-3], stop, tp, False, 1.0)


def test_trail_from_entry_raises_never_lowers():
    import dataclasses
    from bot.config import LITE
    f = frame()
    q = dataclasses.replace(P, trail_from_entry=True, trail_k=3.0)
    expected = f.close.iloc[-1] * (1 - 3.0 * 0.01)
    up = plan_day({"AAA": f}, f.index[-1], [_held(f, 50.0)], 1e5, 1e5, q).updates
    assert len(up) == 1 and abs(up[0].stop - expected) < 1e-9 and up[0].take_profit == 1e9
    assert plan_day({"AAA": f}, f.index[-1], [_held(f, 1e6)], 1e5, 1e5, q).updates[0].stop == 1e6
    assert not plan_day({"AAA": f}, f.index[-1], [_held(f, 50.0)], 1e5, 1e5, P).updates   # Mark 3 unchanged
    same_day = Position("AAA", 10, 100.0, f.index[-1], 50.0, 1e9, False, 1.0)
    assert not plan_day({"AAA": f}, f.index[-1], [same_day], 1e5, 1e5, q).updates
    assert LITE.trail_from_entry


def test_lite_no_inverted_trend_exit():
    import dataclasses
    from bot.config import LITE
    q = dataclasses.replace(LITE, ema_slow=5, trend_window=2, exit_trend_window=2, corr_window=5)
    f = frame(cmf=0.3)  # bullish EMAs, positive CMF
    assert not plan_day({"AAA": f}, f.index[-1], [_held(f, 50.0)], 1e5, 1e5, q).exits
    # bearish EMAs/slopes with positive CMF: trend exit still fires (CMF leg skipped, not inverted)
    b = frame(cmf=0.3, ema_fast_slope=-0.1, ema_mid_slope=-0.1)
    b["ema_fast"] = b.close * 0.95
    assert [e.reason for e in plan_day({"AAA": b}, b.index[-1], [_held(b, 50.0)], 1e5, 1e5, q).exits] == ["trend"]
    # entry: negative CMF and high RSI are not vetoes under LITE
    e = frame(cmf=-0.5, rsi=90.0)
    assert "AAA" not in plan_day({"AAA": e}, e.index[-1], [], 1e5, 1e5, q).vetoes
