import numpy as np
import pandas as pd
import pytest

from bot.intraday.backtest import ORB, NoiseArea, GaoMomentum, Costs, Params, run_backtest, noise_sigma, split_days
from bot.intraday.data import regular_session

ZERO = Costs(commission_per_share=0.0, slip_bps=0.0)


def make_day(date, closes, opens=None, highs=None, lows=None, interval=5):
    t0 = pd.Timestamp(f"{date} 09:30", tz="America/New_York")
    idx = pd.date_range(t0, periods=len(closes), freq=f"{interval}min")
    c = np.asarray(closes, float)
    o = np.asarray(opens if opens is not None else np.r_[c[0], c[:-1]], float)
    h = np.asarray(highs if highs is not None else np.maximum(o, c) + 0.05, float)
    l = np.asarray(lows if lows is not None else np.minimum(o, c) - 0.05, float)
    return pd.DataFrame(dict(open=o, high=h, low=l, close=c, volume=1000.0,
                             session=t0.date(), session_close=t0 + pd.Timedelta(minutes=390)), index=idx)


def history(n=16, seed=0, start="2025-01-02"):
    rng = np.random.default_rng(seed)
    days, px = [], 100.0
    for d in pd.bdate_range(start, periods=n):
        c = px + np.cumsum(rng.normal(0, 0.1, 78))
        days.append(make_day(d.date(), c, opens=np.r_[px, c[:-1]]))
        px = c[-1]
    return days, px


def test_orb_long_on_up_first_bar():
    hist, px = history()
    closes = px + np.r_[0.5, np.linspace(0.6, 3, 77)]         # up first bar, steady rise
    bars = pd.concat(hist + [make_day("2025-02-03", closes, opens=np.r_[px, closes[:-1]])])
    eq, tr = run_backtest(bars, ORB(), costs=ZERO)
    t = tr[tr.session == pd.Timestamp("2025-02-03").date()].iloc[0]
    assert t.side == 1 and t.reason == "eod"
    assert t.entry_date == bars.index[-77]                    # open of 2nd bar
    assert t.entry == pytest.approx(closes[0])


def test_stop_pessimistic_and_gap():
    hist, px = history()
    # bar 2 (entry bar) spans both a large up move and a stop-level low: stop must win
    closes = np.r_[px + 0.5, px + 0.5, np.full(76, px + 0.5)]
    opens = np.r_[px, px + 0.5, closes[1:-1]]
    highs = np.maximum(opens, closes) + 0.05; highs[1] = px + 50
    lows = np.minimum(opens, closes) - 0.05; lows[1] = px - 50
    bars = pd.concat(hist + [make_day("2025-02-03", closes, opens, highs, lows)])
    _, tr = run_backtest(bars, ORB(target_r=1.0), costs=ZERO)
    t = tr.iloc[-1]
    assert t.reason == "stop" and t.pnl < 0
    assert t.exit < t.entry
    # gap: open of bar 3 far below stop -> fill at that open (worse than stop)
    lows2 = np.minimum(opens, closes) - 0.05
    opens2 = opens.copy(); opens2[2] = px - 20; lows2[2] = px - 20.1
    bars2 = pd.concat(hist + [make_day("2025-02-03", closes, opens2, np.maximum(opens2, closes) + .05, lows2)])
    t2 = run_backtest(bars2, ORB(), costs=ZERO)[1].iloc[-1]
    assert t2.reason == "stop_gap" and t2.exit == pytest.approx(px - 20)


def test_flat_at_close_every_day():
    hist, _ = history(30)
    bars = pd.concat(hist)
    for strat in (ORB(), NoiseArea(), GaoMomentum()):
        _, tr = run_backtest(bars, strat)
        assert (pd.to_datetime(tr.exit_date).dt.date == tr.session).all()
        last = bars.groupby("session").apply(lambda d: d.index[-1])
        assert (pd.to_datetime(tr.exit_date) <= tr.session.map(last)).all()


def test_no_lookahead_truncation():
    hist, _ = history(40, seed=3)
    bars = pd.concat(hist)
    cut = bars.index[len(bars) * 3 // 4]
    for strat_f in (ORB, NoiseArea, GaoMomentum):
        _, full = run_backtest(bars, strat_f())
        _, trunc = run_backtest(bars[bars.index < cut], strat_f())
        done = full[pd.to_datetime(full.exit_date) < cut - pd.Timedelta(days=1)]
        pd.testing.assert_frame_equal(done.reset_index(drop=True),
                                      trunc.iloc[: len(done)].reset_index(drop=True))


def test_noise_sigma_past_only():
    hist, _ = history(20)
    s1 = noise_sigma(hist[:15], 14)
    mutated = [d.copy() for d in hist]
    mutated[15]["close"] *= 2                                  # change a "future" day
    assert noise_sigma(mutated[:15], 14).equals(s1)
    d = hist[1]
    assert s1.iloc[0] == pytest.approx(np.mean([abs(h["close"].iloc[0] / h["open"].iloc[0] - 1) for h in hist[1:15]]))
    assert noise_sigma(hist[:13], 14) is None


def test_costs_applied():
    hist, _ = history(30)
    bars = pd.concat(hist)
    e0, t0 = run_backtest(bars, GaoMomentum(), costs=ZERO)
    e1, t1 = run_backtest(bars, GaoMomentum(), costs=Costs(0.0035, 1.0))
    assert len(t0) == len(t1) > 0
    assert e1.iloc[-1] < e0.iloc[-1]
    assert (t1.costs > 0).all()


def test_regular_session_half_day():
    idx = pd.date_range("2025-11-28 08:00", "2025-11-28 17:00", freq="5min", tz="America/New_York")
    df = pd.DataFrame(dict(open=1.0, high=1.0, low=1.0, close=1.0, volume=1.0), index=idx)
    out = regular_session(df)
    assert out.index[0].strftime("%H:%M") == "09:30" and out.index[-1].strftime("%H:%M") == "12:55"
    assert split_days(out)[0].session_close.iloc[0].hour == 13
