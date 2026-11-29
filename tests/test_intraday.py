import numpy as np
import pandas as pd
import pytest

from bot.intraday.backtest import ORB, NoiseArea, GaoMomentum, Costs, Params, run_backtest, noise_sigma, split_days
from bot.intraday.data import regular_session, load_csv

ZERO = Costs(commission_per_share=0.0, slip_bps=0.0)


def make_day(date, closes, opens=None, highs=None, lows=None, interval=5):
    t0 = pd.Timestamp(f"{date} 09:30", tz="America/New_York")
    idx = pd.date_range(t0, periods=len(closes), freq=f"{interval}min")
    c = np.asarray(closes, float)
    o = np.asarray(opens if opens is not None else np.r_[c[0], c[:-1]], float)
    h = np.asarray(highs if highs is not None else np.maximum(o, c) + 0.05, float)
    l = np.asarray(lows if lows is not None else np.minimum(o, c) - 0.05, float)
    return pd.DataFrame(dict(open=o, high=h, low=l, close=c, volume=1000.0,
                             session=t0.date(), session_open=t0, session_close=t0 + pd.Timedelta(minutes=390)), index=idx)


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


def test_orb_1min_uses_5min_range():
    hist, px = history()
    # 1-min day: first bar down, but 09:30-09:35 range closes up -> long, entry at 09:35 open
    c = np.r_[px - 0.2, px - 0.1, px + 0.1, px + 0.2, px + 0.3, np.linspace(px + 0.35, px + 2, 385)]
    day = make_day("2025-02-03", c, opens=np.r_[px, c[:-1]], interval=1)
    eq, tr = run_backtest(pd.concat(hist + [day]), ORB(interval_min=1, stop_mode="bar_extreme", target_r=10),
                          costs=ZERO)
    t = tr.iloc[-1]
    assert t.side == 1
    assert t.entry_date.strftime("%H:%M") == "09:35"
    assert t.risk == pytest.approx(t.qty * (t.entry - day["low"].iloc[:5].min()))   # R from actual fill


def test_csv_mixed_offsets(tmp_path):
    p = tmp_path / "x.csv"
    p.write_text("datetime,open,high,low,close,volume\n2024-03-08 09:30:00-05:00,1,1,1,1,1\n"
                 "2024-03-11 09:30:00-04:00,1,1,1,1,1\n")
    out = regular_session(load_csv(p))
    assert list(out.index.strftime("%m-%d %H:%M")) == ["03-08 09:30", "03-11 09:30"]


def test_csv_naive_utc_with_tz(tmp_path):
    p = tmp_path / "x.csv"
    p.write_text("datetime,open,high,low,close,volume\n2024-06-03 13:30:00,1,1,1,1,1\n"
                 "2024-06-03 19:55:00,1,1,1,1,1\n")
    out = regular_session(load_csv(p, tz="UTC"))
    assert list(out.index.strftime("%H:%M")) == ["09:30", "15:55"]
    assert len(regular_session(load_csv(p))) == 1          # naive read as NY: 19:55 is after close


def test_shorts_symmetric():
    hist, px = history()
    up = px + np.r_[0.5, np.linspace(0.6, 3, 77)]
    dn = 2 * px - up
    _, tu = run_backtest(pd.concat(hist + [make_day("2025-02-03", up, opens=np.r_[px, up[:-1]])]),
                         GaoMomentum(), costs=ZERO)
    _, td = run_backtest(pd.concat(hist + [make_day("2025-02-03", dn, opens=np.r_[px, dn[:-1]])]),
                         GaoMomentum(), costs=ZERO)
    a, b = tu.iloc[-1], td.iloc[-1]
    assert a.side == 1 and b.side == -1
    assert a.gross / a.qty == pytest.approx(b.gross / b.qty) and a.gross > 0


def test_daily_loss_limit():
    hist, px = history()
    c = np.r_[px + 0.5, np.linspace(px + 0.4, px * 0.9, 77)]             # long, then -10 % drift
    day = make_day("2025-02-03", c, opens=np.r_[px, c[:-1]])
    eq, tr = run_backtest(pd.concat(hist + [day]), ORB(risk_frac=1.0, stop_frac=100.0), Params(leverage_cap=1.0), ZERO)
    t = tr.iloc[-1]
    assert t.reason == "loss_limit"
    assert eq.iloc[-1] / eq.iloc[-2] - 1 > -0.04                          # stopped near -3 %, not -10 %


def test_missing_open_bar_skips_day():
    hist, px = history()
    c = px + np.r_[0.5, np.linspace(0.6, 3, 77)]
    day = make_day("2025-02-03", c, opens=np.r_[px, c[:-1]]).iloc[1:]   # 09:30 bar missing
    for strat in (ORB(), NoiseArea(), GaoMomentum()):
        eq, tr = run_backtest(pd.concat(hist + [day]), strat, costs=ZERO)
        assert eq.attrs["skipped"] == 1
        assert not (tr.session == day.session.iloc[0]).any() if len(tr) else True


def test_noise_reverses_same_check():
    nz = NoiseArea()
    nz.sigma, nz.lev, nz.prev_close = pd.Series(0.01, index=range(400)), 1.0, 100.0
    nz.day_open = pd.Timestamp("2025-02-03 09:30", tz="America/New_York")
    bars = make_day("2025-02-03", np.r_[np.full(5, 100.0), 98.0])        # bar ending 10:00, below lower band
    assert nz.on_bar(bars, dict(side=1, entry=100.0)) == dict(side=-1, lev=1.0, reason="trail")
