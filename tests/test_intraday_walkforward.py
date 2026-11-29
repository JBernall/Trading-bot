import numpy as np
import pandas as pd

from bot.intraday.walkforward import windows, select, stitch, stats


def test_windows():
    w = windows(range(2016, 2027))
    assert w[0] == ((2016, 2017, 2018), 2019)
    assert w[-1] == ((2023, 2024, 2025), 2026)
    assert len(w) == 8
    assert windows([2016, 2017, 2019, 2020]) == []          # gap -> no full train window


def _series(vals_by_year):
    idx, v = [], []
    for y, vals in vals_by_year.items():
        idx += list(pd.bdate_range(f"{y}-01-02", periods=len(vals)))
        v += list(vals)
    return pd.Series(v, index=pd.DatetimeIndex(idx))


def test_select_ignores_future():
    rng = np.random.default_rng(0)
    noise = lambda: rng.normal(0, 0.01, 100)
    a = _series({2016: noise() + 0.005, 2017: noise() + 0.005, 2018: noise() + 0.005, 2019: noise() - 0.05})
    b = _series({2016: noise(), 2017: noise(), 2018: noise(), 2019: noise() + 0.05})
    assert select({"a": a, "b": b}, (2016, 2017, 2018)) == "a"
    b2 = b.copy()
    b2[b2.index.year == 2019] += 1.0                         # only test-year data changes
    assert select({"a": a, "b": b2}, (2016, 2017, 2018)) == "a"


def test_stitch():
    a = _series({2019: [0.01] * 5, 2020: [0.02] * 5})
    b = _series({2019: [-0.01] * 5, 2020: [-0.02] * 5})
    s = stitch({"a": a, "b": b}, {2019: "a", 2020: "b"})
    assert list(s.values) == [0.01] * 5 + [-0.02] * 5
    assert s.index.is_monotonic_increasing
    st = stats(pd.DataFrame(dict(ret=s, trades=1.0, cost=0.0)))
    assert st["n_pos"] == 1 and st["n_years"] == 2
