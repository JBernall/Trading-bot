import pandas as pd
import pytest

from bot.small_account import commission, int_qty, replay_intraday, kill_hits, lite_small


def test_integer_sizing_floor():
    assert int_qty(5000, 1.0, 400) == 12          # 12.5 -> 12
    assert int_qty(5000, 0.05, 400) == 0          # 0.625 -> 0
    assert int_qty(-1, 1.0, 400) == 0
    assert int_qty(4000, 1.0, 400) == 10          # exact boundary


def test_min_commission_per_order():
    assert commission(10, 4000, per_share=0.005, minimum=1.0) == 1.0
    assert commission(1000, 4e5, per_share=0.005, minimum=1.0) == pytest.approx(5.0)
    assert commission(10, 4000, minimum=1.3, pct=0.0005) == pytest.approx(2.0)
    assert commission(0, 0, minimum=1.0) == 0.0


def _trades():
    s = pd.to_datetime(["2020-01-02", "2020-01-03"])
    t = pd.DataFrame(dict(session=s, side=[1, -1], entry=[100.0, 100.0], exit=[110.0, 90.0], w=[1.0, 1.0]))
    return t, pd.DatetimeIndex(s)


def test_compounding_with_frictions():
    t, idx = _trades()
    d = replay_intraday(t, idx, 1000.0, per_share=0.005, minimum=1.0, slip=0.01)
    # day 1: q=10, buy 100.01 sell 109.99 -> 99.8 - 2 = 97.8
    e1 = 1000 + 10 * 9.98 - 2.0
    assert d["equity"].iloc[0] == pytest.approx(e1)
    q2 = int(e1 // 100)                           # 10 -> compounding uses new equity
    e2 = e1 + q2 * (99.99 - 90.01) - 2.0
    assert d["equity"].iloc[1] == pytest.approx(e2)
    assert d["small"].sum() == 0
    tiny = replay_intraday(t, idx, 300.0, per_share=0.005, minimum=1.0)
    assert tiny["small"].sum() == 2               # 3 shares < 5
    assert (tiny["cost"] > 0.006).all()           # $2 min commission on $300 -> > 0.6 %


def test_kill_hits():
    assert kill_hits(pd.Series([100, 80, 74, 90, 110, 82, 70])) == 2


def test_lite_small_floor_and_commission():
    idx = pd.date_range("2020-01-01", periods=5)
    eq = pd.Series(1000.0, index=idx)
    tr = pd.DataFrame(dict(ticker=["XYZ"], entry_date=[idx[1]], entry_price=[100.0], exit_date=[idx[3]],
                           exit_price=[110.0], qty=[2.5], pnl=[0.0], reason=["stop"]))
    out, info = lite_small(eq, tr, minimum=1.3, pct=0.0005)
    assert info["orders"] == 2
    assert out.iloc[0] == 1000 and out.iloc[2] == pytest.approx(1000 - 1.3)
    # 0.5 share removed: -(0.5 * (10 - 0.0005*210)); exit commission 1.3
    assert out.iloc[4] == pytest.approx(1000 - 2.6 - 0.5 * (10 - 0.0005 * 210))
