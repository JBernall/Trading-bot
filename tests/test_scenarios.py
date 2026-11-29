import numpy as np
import pandas as pd

from bot import scenarios as sc


def _eq(mu, sigma, n=1500, seed=1):
    r = np.random.default_rng(seed).normal(mu, sigma, n)
    idx = pd.bdate_range("2015-01-01", periods=n)
    return pd.Series(10000 * np.cumprod(1 + r), index=idx)


def test_lever_one_is_identity():
    e = _eq(0.0004, 0.01)
    pd.testing.assert_series_equal(sc.lever(e, 1), e, check_names=False)


def test_vol_scales_linearly():
    e = _eq(0.0004, 0.01)
    v1 = sc.lever(e, 1).pct_change().std()
    v3 = sc.lever(e, 3, financing=0).pct_change().std()
    assert abs(v3 / v1 - 3) < 0.05


def test_financing_reduces_return():
    e = _eq(0.0004, 0.01)
    assert sc.lever(e, 3, financing=0.07).iloc[-1] < sc.lever(e, 3, financing=0).iloc[-1]


def test_ruin_floors_at_zero():
    idx = pd.bdate_range("2020-01-01", periods=4)
    e = pd.Series([100, 100, 70, 80], index=idx, dtype=float)
    out = sc.lever(e, 5, financing=0)
    assert out.iloc[2] == 0 and out.iloc[3] == 0


def test_target_none_on_negative_drift():
    res = sc.leverage_for_target(_eq(-0.0003, 0.01), 0.5)
    assert res["L"] is None and res["max_cagr"] < 0.5


def test_target_found_on_positive_drift():
    res = sc.leverage_for_target(_eq(0.001, 0.005), 0.5)
    assert res["L"] is not None and 1 < res["L"] < 30


def test_table_and_bootstrap_deterministic():
    e = _eq(0.0004, 0.01)
    t = sc.leverage_table(e, cap=5)
    assert list(t.index) == [1, 2, 3, 5]
    assert sc.bootstrap(e, 2, n=200, seed=7) == sc.bootstrap(e, 2, n=200, seed=7)


def test_financing_only_on_borrowed_amount():
    import numpy as np, pandas as pd
    from bot.scenarios import lever
    eq = pd.Series(100 * np.cumprod(np.full(253, 1.0003)), index=pd.bdate_range("2020-01-01", periods=253))
    # half invested at 2x -> nothing borrowed -> no financing drag vs zero financing
    assert np.isclose(lever(eq, 2, financing=0.07, exposure=0.5).iloc[-1], lever(eq, 2, financing=0.0, exposure=0.5).iloc[-1])
    assert lever(eq, 2, financing=0.07, exposure=1.0).iloc[-1] < lever(eq, 2, financing=0.0, exposure=1.0).iloc[-1]
