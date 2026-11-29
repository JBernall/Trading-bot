import json
import sqlite3
from datetime import date

import pandas as pd
import pytest

from bot import passive
from bot.contracts import Position
from bot.live import guard, runner
from bot.live.broker import PaperBroker
from bot.live.state import State
from bot.passive import Order, plan_passive

W = {"SPY": 0.6, "IEF": 0.4}
PX = {"SPY": 100.0, "IEF": 100.0}
DATES = pd.bdate_range("2026-01-01", periods=5)


def test_parse_weights(monkeypatch):
    monkeypatch.delenv("PASSIVE_WEIGHTS", raising=False)
    assert passive.parse_weights() == W
    assert passive.parse_weights("spy:1.0") == {"SPY": 1.0}
    with pytest.raises(ValueError):
        passive.parse_weights("SPY:0.8,IEF:0.4")


def test_initial_whole_shares_with_buffer():
    o = plan_passive(PX, {}, 5000, 5000, W, None, date(2026, 3, 2))
    assert o == [Order("IEF", "BUY", 19), Order("SPY", "BUY", 29)]
    assert sum(x.qty * 100 for x in o) <= 5000 * 0.99


def test_no_trade_inside_band():
    pos = {"SPY": 31, "IEF": 18}   # 62% / 36% of 5000 -> drift 4% < 5%
    assert plan_passive(PX, pos, 100, 5000, W, date(2026, 1, 2), date(2026, 6, 1)) == []


def test_rebalance_on_drift_sells_first():
    px = {"SPY": 150.0, "IEF": 100.0}
    pos = {"SPY": 30, "IEF": 20}   # 4500 + 2000 + 100 = 6600; SPY 68% -> drift 8%
    o = plan_passive(px, pos, 100, 6600, W, date(2026, 1, 2), date(2026, 6, 1))
    assert o[0] == Order("SPY", "SELL", 4) and o[1] == Order("IEF", "BUY", 6)


def test_annual_rebalance_in_january():
    px = {"SPY": 10.0, "IEF": 10.0}
    pos = {"SPY": 320, "IEF": 178}   # 64% / 35.6%: inside band
    assert plan_passive(px, pos, 20, 5000, W, date(2025, 3, 1), date(2025, 12, 31)) == []
    o = plan_passive(px, pos, 20, 5000, W, date(2025, 3, 1), date(2026, 1, 2))
    assert o == [Order("SPY", "SELL", 23), Order("IEF", "BUY", 20)]
    assert plan_passive(px, pos, 20, 5000, W, date(2026, 1, 2), date(2026, 1, 5)) == []   # once a year


def test_min_order_skip():
    px = {"SPY": 50.0, "IEF": 50.0}
    pos = {"SPY": 66, "IEF": 32}   # SPY 66% (+6%): trims 7 sh = 350 $; IEF needs +7 sh = 350 $
    o = plan_passive(px, pos, 100, 5000, W, date(2026, 1, 2), date(2026, 6, 1), min_order_usd=400)
    assert o == []


def test_guard_passive_orders():
    eq = 5000
    ok, v = guard.check_passive_orders([Order("SPY", "BUY", 29)], {"SPY": 100.5}, eq, 5000, W, 0.05)
    assert ok and not v   # 58% of equity allowed in passive (25% cap in active)
    ok, v = guard.check_passive_orders([Order("SPY", "BUY", 29)], {"SPY": 100.5}, eq, 1000, W, 0.05)
    assert not ok and "no margin" in v[0]
    ok, v = guard.check_passive_orders([Order("SPY", "BUY", 40)], {"SPY": 100.0}, eq, 5000, W, 0.05)
    assert not ok and "equity" in v[0]


def frame(close=100.0):
    return pd.DataFrame({"open": close, "high": close, "low": close, "close": close, "volume": 1e6}, index=DATES)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BOT_STRATEGY", "passive")
    monkeypatch.delenv("PASSIVE_WEIGHTS", raising=False)
    monkeypatch.setattr(runner.data, "load_prices", lambda tickers, start, *a, **k: {t: frame() for t in tickers})
    monkeypatch.setattr(runner, "_now", lambda: pd.Timestamp("2026-01-07 17:00", tz="America/New_York"))
    return str(tmp_path / "bot.db")


def day(monkeypatch, d, close=None):
    """Point the runner at calendar day `d` (17:30 NY) with flat proxy closes up to it."""
    idx = pd.bdate_range("2026-01-01", d)
    px = close or {}
    monkeypatch.setattr(runner.data, "load_prices", lambda tickers, start, *a, **k: {
        t: pd.DataFrame({c: px.get(t, 100.0) for c in ["open", "high", "low", "close", "volume"]}, index=idx)
        for t in tickers})
    monkeypatch.setattr(runner, "_now", lambda: pd.Timestamp(f"{d} 17:30", tz="America/New_York"))


def ex(env, broker):
    return runner.main(["--execute", "--db", env], broker=broker)


def test_runner_passive_end_to_end(env, monkeypatch):
    broker = PaperBroker(cash=5000, prices=PX)
    assert ex(env, broker) == 0
    assert ("buy_limit", "IEF", 19, 100.5) in broker.calls and ("buy_limit", "SPY", 29, 100.5) in broker.calls
    assert not broker.stops and not any(c[0] == "set_stop" for c in broker.calls)
    st = State(env)
    assert st.get_meta("last_rebalance") is None and st.get_meta("passive_pending") == "confirm"
    assert json.loads(st.get_meta("last_run"))["strategy"] == "passive"
    n = len(broker.calls)
    assert ex(env, broker) == 0   # same day: idempotent
    assert len(broker.calls) == n
    day(monkeypatch, "2026-01-08")   # next run: fills confirmed -> adopted, rebalance complete
    assert ex(env, broker) == 0
    st = State(env)
    assert st.get_meta("last_rebalance") == "2026-01-08" and not st.get_meta("passive_pending")
    assert {p.ticker: (p.qty, p.stop) for p in st.load_positions()} == {"IEF": (19, 0), "SPY": (29, 0)}
    ps = json.loads(st.get_meta("passive_state"))
    assert ps["holdings"]["SPY"]["shares"] == 29 and not ps["pending_buys"] and abs(ps["weights"]["SPY"] - .58) < .01


def test_ucits_instrument_shares_no_double_rounding(env):
    """$5k, VUAA ~800, VDTY ~150 (USD): sized once in instrument shares, ~60/40 within one share."""
    broker = PaperBroker(cash=5000, prices={"SPY": 800.0, "IEF": 150.0})
    assert ex(env, broker) == 0
    q = {c[1]: c[2] for c in broker.calls if c[0] == "buy_limit"}
    assert q == {"SPY": 3, "IEF": 13}
    for t, w, p in (("SPY", .6, 800), ("IEF", .4, 150)):
        assert abs(q[t] * p - w * 5000) <= p


class FakeIB:
    """IB that fills every open order at the instrument price when `session()` is called."""

    def __init__(self, cash, inst, pos=None, gbp=0.0):
        self.cash, self.inst, self.pos, self.gbp = cash, inst, dict(pos or {}), gbp
        self.open, self.placed = [], []

    def managedAccounts(self):
        return ["DU1"]

    def accountSummary(self):
        from types import SimpleNamespace as N
        nl = self.cash + self.gbp * 1.25 + sum(q * self.inst[s] for s, q in self.pos.items())
        return [N(tag="NetLiquidation", currency="USD", value=str(nl)),
                N(tag="TotalCashValue", currency="USD", value=str(self.cash + self.gbp * 1.25))]

    def accountValues(self):
        from types import SimpleNamespace as N
        return [N(tag="CashBalance", currency="USD", value=str(self.cash)),
                N(tag="CashBalance", currency="GBP", value=str(self.gbp)),
                N(tag="CashBalance", currency="BASE", value="0")]

    def qualifyContracts(self, *cs):
        for c in cs:
            c.conId = 1

    def reqHistoricalData(self, c, *a, **k):
        from types import SimpleNamespace as N
        return [N(close=1 / 1.25 if c.symbol == "GBP" else self.inst[c.symbol])]

    def reqAllOpenOrders(self):
        return list(self.open)

    def placeOrder(self, c, o):
        from types import SimpleNamespace as N
        self.placed.append((c.symbol, o.action, o.orderType, o.totalQuantity, getattr(o, "lmtPrice", None)))
        self.open.append(N(contract=c, order=o))
        return N(order=o)

    def cancelOrder(self, o):
        self.open = [t for t in self.open if t.order is not o]

    def reqGlobalCancel(self):
        self.open = []

    def positions(self):
        from types import SimpleNamespace as N
        from ib_async import Stock
        return [N(contract=Stock(s, "LSEETF", "USD"), position=q, avgCost=self.inst.get(s, 1.0))
                for s, q in self.pos.items() if q]

    def fills(self):
        return []

    def disconnect(self):
        pass

    def session(self, only=None):
        for t in [t for t in self.open if only is None or t.order.action == only]:
            s, q, sg = t.contract.symbol, t.order.totalQuantity, 1 if t.order.action == "BUY" else -1
            if t.order.orderType == "STP":
                continue
            self.pos[s] = self.pos.get(s, 0) + sg * q
            self.cash -= sg * q * self.inst[s]
            self.open.remove(t)


def ibroker(ib):
    from bot.live.broker import IBBroker
    b = object.__new__(IBBroker)
    b.ib, b._contracts, b.ref_prices, b._fx = ib, {}, {}, {}
    return b


@pytest.fixture
def ucits(env, monkeypatch):
    monkeypatch.setenv("IB_UNIVERSE", "ucits")
    return env


def test_ucits_ib_end_to_end_two_phase(ucits, monkeypatch):
    """Fake IB, UCITS: initial buy in VUAA/VDTY shares; unfilled buys cancelled and re-planned; DB adopts holdings;
    drift -> sells only, buys next run; last_rebalance only after fills are confirmed."""
    ib = FakeIB(5000.0, {"VUAA": 800.0, "VDTY": 150.0})
    day(monkeypatch, "2026-03-02", {"SPY": 700.0, "IEF": 95.0})
    assert ex(ucits, ibroker(ib)) == 0
    assert sorted(ib.placed) == [("VDTY", "BUY", "LMT", 13, 150.75), ("VUAA", "BUY", "LMT", 3, 804.0)]
    # nothing filled: next run cancels stale buys and re-sends the same plan
    day(monkeypatch, "2026-03-03", {"SPY": 700.0, "IEF": 95.0})
    assert ex(ucits, ibroker(ib)) == 0
    assert len(ib.open) == 2 and len(ib.placed) == 4
    ib.session()
    day(monkeypatch, "2026-03-04", {"SPY": 700.0, "IEF": 95.0})
    assert ex(ucits, ibroker(ib)) == 0
    st = State(ucits)
    assert st.get_meta("last_rebalance") == "2026-03-04" and len(ib.placed) == 4
    assert {p.ticker: p.qty for p in st.load_positions()} == {"SPY": 3, "IEF": 13}
    ps = json.loads(st.get_meta("passive_state"))
    assert ps["holdings"]["VUAA"] == {"proxy": "SPY", "shares": 3, "value_usd": 2400.0}
    # VUAA rallies -> drift: only the sell goes out this run
    ib.inst["VUAA"] = 2000.0
    day(monkeypatch, "2026-06-01", {"SPY": 700.0, "IEF": 95.0})
    assert ex(ucits, ibroker(ib)) == 0
    assert [x[:2] for x in ib.placed[4:]] == [("VUAA", "SELL")]
    assert State(ucits).get_meta("passive_pending") == "buys"
    ib.session()
    day(monkeypatch, "2026-06-02", {"SPY": 700.0, "IEF": 95.0})
    assert ex(ucits, ibroker(ib)) == 0
    assert [x[:2] for x in ib.placed[5:]] == [("VDTY", "BUY")]
    assert State(ucits).get_meta("last_rebalance") == "2026-03-04"   # not until the buy is confirmed
    ib.session()
    day(monkeypatch, "2026-06-03", {"SPY": 700.0, "IEF": 95.0})
    assert ex(ucits, ibroker(ib)) == 0
    assert State(ucits).get_meta("last_rebalance") == "2026-06-03"


def test_db_mismatch_adopts_broker_no_exit3(env):
    State(env).save_positions([Position("SPY", 99, 100, DATES[0], 0.0, 0.0)])
    broker = PaperBroker(cash=200, positions={"SPY": 30, "IEF": 20}, prices=PX)
    assert ex(env, broker) == 0
    assert {p.ticker: p.qty for p in State(env).load_positions()} == {"SPY": 30, "IEF": 20}


def test_weekend_run_uses_last_session(env, monkeypatch):
    day(monkeypatch, "2026-03-07")   # Saturday
    broker = PaperBroker(cash=5000, prices=PX)
    assert ex(env, broker) == 0
    assert any(c[0] == "buy_limit" for c in broker.calls)
    assert State(env).get_meta("last_processed") == "2026-03-06"


def test_other_tickers_refused_or_liquidated(env, monkeypatch):
    broker = PaperBroker(cash=1000, positions={"SPY": 20, "XLK": 10}, prices={**PX, "XLK": 50.0})
    assert ex(env, broker) == 1
    assert json.loads(State(env).get_meta("last_run"))["status"] == "error"
    assert not any(c[0] in ("buy_limit", "sell_market") for c in broker.calls)
    monkeypatch.setenv("PASSIVE_LIQUIDATE_OTHERS", "yes")
    broker.stops["XLK"] = (10, 45.0)
    assert ex(env, broker) == 0
    assert ("sell_market", "XLK", 10) in broker.calls and not any(c[0] == "buy_limit" for c in broker.calls)
    assert "XLK" not in broker.stops
    day(monkeypatch, "2026-01-08")
    assert ex(env, broker) == 0
    assert any(c[0] == "buy_limit" for c in broker.calls)


def test_leftover_stops_on_passive_tickers_cancelled(env):
    broker = PaperBroker(cash=200, positions={"SPY": 30, "IEF": 20}, prices=PX)
    broker.stops["SPY"] = (30, 90.0)
    assert ex(env, broker) == 0
    assert ("cancel_all", "SPY") in broker.calls and not broker.stops


def test_usd_cash_short_gbp_alert(ucits, monkeypatch, capsys):
    ib = FakeIB(0.0, {"VUAA": 800.0, "VDTY": 150.0}, gbp=4000.0)
    day(monkeypatch, "2026-03-02")
    assert ex(ucits, ibroker(ib)) == 0
    assert ib.placed == [] and "convierte GBP" in capsys.readouterr().out


def test_annual_rebalance_any_month_first_run(env, monkeypatch):
    st = State(env)
    st.set_meta("last_rebalance", "2025-03-01")
    broker = PaperBroker(cash=20, positions={"SPY": 32, "IEF": 18}, prices=PX)   # 64/36: inside band
    day(monkeypatch, "2026-03-02")
    assert ex(env, broker) == 0
    assert ("sell_market", "SPY", 3) in broker.calls


def test_passive_no_drawdown_kill_but_kill_file(env, tmp_path):
    st = State(env)
    st.log_equity(DATES[0], 10_000, 0)   # -50% vs peak: would kill in active mode
    st.save_positions([Position("SPY", 30, 100, DATES[0], 0.0, 0.0), Position("IEF", 20, 100, DATES[0], 0.0, 0.0)])
    broker = PaperBroker(cash=0, positions={"SPY": 30, "IEF": 20}, prices=PX)
    assert runner.main(["--execute", "--db", env], broker=broker) == 0
    assert not any(c[0] == "sell_market" for c in broker.calls)
    (tmp_path / "KILL").write_text("manual")
    State(env).set_meta("last_processed", "")
    assert runner.main(["--execute", "--db", env], broker=broker) == 2
    assert ("sell_market", "SPY", 30) in broker.calls


def test_5k_with_real_vuaa_vdty_prices_is_close_to_60_40():
    """yfinance 2026-11-28: VUAA ~$141.06, VDTY ~$20.82 (USD). Whole shares keep a $5k 60/40 within 3 pp."""
    from datetime import date
    from bot.passive import plan_passive
    px = {"SPY": 141.06, "IEF": 20.82}   # instrument prices keyed by proxy, as the runner passes them
    orders = plan_passive(px, {}, 5000.0, 5000.0, {"SPY": 0.6, "IEF": 0.4}, None, date(2026, 12, 1))
    qty = {o.ticker: o.qty for o in orders if o.side == "BUY"}
    value = {t: qty[t] * px[t] for t in qty}
    assert abs(value["SPY"] / 5000 - 0.6) < 0.03 and abs(value["IEF"] / 5000 - 0.4) < 0.03
    assert sum(value.values()) <= 5000 * 0.99 + 1e-9   # cash buffer for commissions respected
