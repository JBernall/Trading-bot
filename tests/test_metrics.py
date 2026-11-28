import numpy as np
import pandas as pd

from bot.contracts import TRADE_COLS
from bot.metrics import compute_stats


def _idx(n):
    return pd.bdate_range("2020-01-01", periods=n)


def test_doubling_cagr():
    eq = pd.Series(np.geomspace(100, 200, 253), index=_idx(253))
    s = compute_stats(eq, pd.DataFrame(columns=TRADE_COLS))
    assert abs(s["cagr"] - 1) < 1e-9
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
