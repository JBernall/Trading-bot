import numpy as np
import pandas as pd

from bot.contracts import TRADE_COLS
from bot.metrics import compute_stats


def _idx(n):
    return pd.bdate_range("2020-01-01", periods=n)


def test_doubling_cagr():
    eq = pd.Series(np.geomspace(100, 200, 366), index=pd.date_range("2021-01-01", periods=366))
    s = compute_stats(eq, pd.DataFrame(columns=TRADE_COLS))
    assert abs(s["cagr"] - 1) < 0.01        # calendar years, ~1y span
    assert s["max_dd"] == 0 and s["n_trades"] == 0 and s["exposure"] == 0


def test_max_dd_and_trades():
    eq = pd.Series([100, 120, 90, 110, 130.0], index=_idx(5))
    d = eq.index
    tr = pd.DataFrame([["A", d[1], 1, d[2], 2, 1, 10.0, "x"], ["B", d[3], 1, d[3], 1, 1, -5.0, "x"]],
                      columns=TRADE_COLS)
    s = compute_stats(eq, tr)
    assert abs(s["max_dd"] + 0.25) < 1e-12
    assert s["n_trades"] == 2 and s["win_rate"] == 0.5
    assert s["avg_win"] == 10 and s["avg_loss"] == -5
    assert abs(s["exposure"] - 0.6) < 1e-12


def test_flat_and_empty():
    s = compute_stats(pd.Series([100.0] * 10, index=_idx(10)), pd.DataFrame(columns=TRADE_COLS))
    assert s["sharpe"] == 0 and s["vol"] == 0 and s["cagr"] == 0
    assert compute_stats(pd.Series(dtype=float), None)["n_trades"] == 0


def test_calendar_annualisation_with_weekends():
    idx = pd.date_range("2020-01-01", periods=731)              # 7-day calendar, 2 years
    eq = pd.Series(np.geomspace(100, 400, 731), index=idx)
    eq.attrs["gross_exposure"] = pd.Series(0.5, index=idx)
    s = compute_stats(eq, None)
    assert abs(s["cagr"] - 1) < 0.01                            # not ~ (1+x)^(252/730)
    assert s["gross_exposure"] == 0.5
