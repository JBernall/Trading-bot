import numpy as np
import pandas as pd
import pytest

from bot.intraday.analysis import blend, leverage_steps, round_contracts
from bot.intraday.backtest import cost_scenarios
from bot.intraday.costs import contract_cost, contract_notional, cost_bps, futures_costs, micro_costs


def test_contract_cost_and_bps():
    assert contract_cost(1) == pytest.approx(1.12)
    assert contract_cost(2) == pytest.approx(1.62)
    # QQQ 500, K 41 -> notional 41,000 -> 1.12 / 41000 = 0.273 bp
    assert contract_notional(500) == pytest.approx(41_000)
    assert cost_bps(500, 1) == pytest.approx(1.12 / 41_000 * 1e4)


def test_micro_costs_match_bps_in_etf_mode():
    px = 400.0
    c = micro_costs(1)
    per_side_frac = (c.commission_per_share + c.slip(px)) / px
    assert per_side_frac * 1e4 == pytest.approx(cost_bps(px, 1))
    c2 = micro_costs(2)
    assert (c2.commission_per_share + c2.slip(px)) / px * 1e4 == pytest.approx(cost_bps(px, 2))


def test_futures_costs_per_contract():
    k = 41.0
    c = futures_costs(1, k=k)
    # engine slip cost = qty * M * slip(px) with M = 2K -> $0.50 per contract per tick
    assert 2 * k * c.slip(500.0) == pytest.approx(0.50)
    assert c.commission_per_share == pytest.approx(0.62)


def test_existing_scenarios_unchanged():
    s = cost_scenarios()
    assert (s["papel"].commission_per_share, s["papel"].slip_bps, s["papel"].slip_abs) == (0.0035, 0.0, 0.001)
    assert (s["conservador"].commission_per_share, s["conservador"].slip_bps) == (0.0035, 1.0)


def test_round_contracts():
    assert round_contracts(10_000, 41_000) == 0
    assert round_contracts(41_000, 41_000) == 1
    assert round_contracts(100_000, 41_000) == 2
    assert round_contracts(5, 0) == 0


def test_leverage_steps():
    st = leverage_steps(25_000, 50_000, max_lev=4)
    assert st == pytest.approx([0, 2.0, 4.0])
    assert leverage_steps(10_000, 50_000, max_lev=4) == [0]


def test_blend_math():
    idx = pd.date_range("2020-01-01", periods=3)
    a = pd.Series([0.01, np.nan, -0.02], idx)
    b = pd.Series([0.03, 0.01, 0.0], idx)
    r = blend(a, b, 0.7)
    assert r.tolist() == pytest.approx([0.7 * 0.01 + 0.3 * 0.03, 0.3 * 0.01, 0.7 * -0.02])
    assert blend(a, b, 1.0).tolist() == pytest.approx([0.01, 0.0, -0.02])
