import dataclasses

import pandas as pd

from bot import backtest, config, validation
from bot.config import LITE
from bot.contracts import TRADE_COLS, Position, Result
from bot.signals import plan_day
from tests.test_signals import frame
from tests.test_validation import _frames


def test_lite_inf_take_profit_and_no_ck():
    p = dataclasses.replace(LITE, ema_slow=5, trend_window=2, corr_window=5)
    f = frame(atr_pct=0.0)   # inf * 0 must not give nan
    weak = frame(seed=1, adx=20.0, atr_pct=0.05)   # fa=fv=0 -> Ck 0.33 when use_ck
    plan = plan_day({"GLD": f, "XLK": weak}, f.index[-1], [], 10_000, 10_000, p)
    assert {e.ticker for e in plan.entries} == {"GLD", "XLK"}
    assert all(e.take_profit == float("inf") and e.ck == 1.0 for e in plan.entries)
    q = dataclasses.replace(p, use_ck=True)
    (e,) = plan_day({"XLK": weak}, f.index[-1], [], 10_000, 10_000, q).entries
    assert abs(e.ck - 0.33) < 1e-9


def test_state_roundtrips_inf_take_profit(tmp_path):
    from bot.live.state import State
    s = State(str(tmp_path / "b.db"))
    s.save_positions([Position("GLD", 1.0, 100.0, pd.Timestamp("2024-01-02"), 90.0, float("inf"), False, 1.0)])
    assert s.load_positions()[0].take_profit == float("inf")


def test_ib_universe_excludes_unsupported():
    t = validation.ib_tickers()
    assert not {"BTC-USD", "ETH-USD", "UNG", "DBA"} & set(t) and "SPY" in t


def test_benchmarks_charge_turnover_costs(monkeypatch):
    free = validation.benchmarks(_frames(), "2012-01-01", None, 1000)
    monkeypatch.setitem(config.COST_PER_SIDE, "default", 0.01)
    paid = validation.benchmarks(_frames(), "2012-01-01", None, 1000)
    assert paid["tsmom"].iloc[-1] < free["tsmom"].iloc[-1]


def test_sensitivity_pairs_and_recomputes_periods(monkeypatch):
    seen = []
    eq = pd.Series([1.0, 1.0], index=pd.bdate_range("2020-01-01", periods=2))
    monkeypatch.setattr(backtest, "run_backtest",
                        lambda fr, q, s, e: seen.append((fr, q)) or Result(eq, pd.DataFrame(columns=TRADE_COLS)))
    validation.sensitivity({}, LITE, ["stop_k", "ema_slow"], raw=_frames(1), pairs={"stop_k": ["trail_k"]})
    assert [q.trail_k / q.stop_k for _, q in seen[1:3]] == [1.0, 1.0]
    fr, q = seen[3]
    assert q.ema_slow == round(LITE.ema_slow * 0.8) and "ema_slow" in fr["UP"]


def test_mark3_oos_row(tmp_path):
    f = tmp_path / "r.md"
    f.write_text("```\n  cagr sharpe\noos_strategy 0.1 0.5\n```\n")
    assert validation.mark3_oos_row(str(f)).endswith("oos_strategy 0.1 0.5")
    assert validation.mark3_oos_row(str(tmp_path / "none.md")) is None
