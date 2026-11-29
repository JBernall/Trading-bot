import numpy as np
import pandas as pd

from bot import trend_v2 as tv


def _px(n=600, drift=0.5, seed=0, cols=("ES=F", "GC=F")):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2010-01-01", periods=n)
    return pd.DataFrame({c: 1000 + np.cumsum(drift + rng.normal(0, 5, n)) for c in cols}, index=idx)


def test_ewmac_sign():
    up = _px(drift=2)
    dn = _px(drift=-2)
    dP, _ = tv.clean_diffs(up)
    assert (tv.forecast(up, dP).iloc[-100:] > 0).all().all()
    dP, _ = tv.clean_diffs(dn)
    f = tv.forecast(dn, dP)
    assert (f.iloc[-100:] < 0).all().all() and f.abs().max().max() <= 2
    assert not (tv.forecast(dn, dP, long_only=True) < 0).any().any()


def test_vol_target_scaling():
    px = _px()
    fc = pd.DataFrame(1.0, px.index, px.columns)
    a = tv.simulate(px, 1e7, vol_target=0.1, fc=fc, integer=False)
    b = tv.simulate(px, 1e7, vol_target=0.2, fc=fc, integer=False)
    ratio = (b["ideal"] / a["ideal"]).iloc[-1]
    assert np.allclose(ratio, 2.0)


def test_integer_and_buffer():
    ideal = np.array([[2.2], [2.4], [2.6], [3.4], [3.5], [0.2]])
    width = np.full_like(ideal, 0.3)
    h = tv.buffered_integer(ideal, width)
    assert np.all(h == np.round(h))
    assert list(h[:, 0]) == [2, 2, 3, 3, 3, 0]   # 2.4 within 0.5 of 2 -> hold; 3.4 within 0.5 of 3
    hf = tv.buffered_integer(ideal, width, integer=False)
    assert hf[1, 0] == 2.2 and hf[3, 0] == 3.4   # fractional: only buffer applies


def test_roll_gap_filter():
    px = _px(drift=0)
    px.iloc[300, 0] += 500   # fake roll jump
    dP, gap = tv.clean_diffs(px)
    assert gap.iloc[300, 0] and dP.iloc[300, 0] == 0
    assert gap.sum().sum() <= 3


def test_no_lookahead():
    px = _px(n=500)
    base = tv.simulate(px, 1e6, idm_s=pd.Series(1.0, px.index))
    t = 400
    px2 = px.copy()
    px2.iloc[t + 1:] *= 1.3     # change the future only
    alt = tv.simulate(px2, 1e6, idm_s=pd.Series(1.0, px.index))
    pd.testing.assert_frame_equal(base["contracts"].iloc[:t + 1], alt["contracts"].iloc[:t + 1])
    # pnl at t+1 uses position at t
    dP, _ = tv.clean_diffs(px)
    exp = base["contracts"].iloc[t] * dP.iloc[t + 1] * pd.Series({"ES=F": 5, "GC=F": 10})
    assert np.allclose(base["pnl_i"].iloc[t + 1], exp)
