import sqlite3
from types import SimpleNamespace
import pandas as pd
import pytest
from bot.contracts import DayPlan, Entry, Exit, Position, StopUpdate
from bot.live import guard, runner
from bot.live.broker import IBBroker, PaperBroker
from bot.live.state import State

DATES = pd.bdate_range("2026-01-01", periods=5)


@pytest.fixture(autouse=True)
def _active_strategy(monkeypatch):   # these tests exercise the active path; passive is the default
    monkeypatch.setenv("BOT_STRATEGY", "mark3")


def frame(close=100.0, high=101.0):
    return pd.DataFrame({"open": close, "high": high, "low": close - 1, "close": close, "volume": 1e6}, index=DATES)


def test_check_kill():
    assert guard.check_kill([], 100) is None
    assert guard.check_kill([100, 100], 99) is None
    assert "daily" in guard.check_kill([100], 94)
    assert "drawdown" in guard.check_kill([100, 80, 78], 74.5)


def test_check_orders():
    plan = DayPlan(DATES[-1], "aggressive", entries=[
        Entry("SPY", 10, 100, 95, 110),                    # ok: 1000 <= 2500
        Entry("QQQ", 100, 100, 95, 110),                   # too big
        Entry("XLK", 1, 100, 95, 110, leverage=10),        # equity cap 5
    ] + [Entry(f"T{i}", 1, 10, 9, 11) for i in range(12)], exits=[Exit("GLD", 1, "trend")])
    out, v = guard.check_orders(plan, 10_000)
    assert [e.ticker for e in out.entries][:1] == ["SPY"] and len(out.entries) == 9
    assert len(out.exits) == 1
    assert any("QQQ" in x for x in v) and any("XLK" in x for x in v) and any("orders/day" in x for x in v)


def test_reconcile():
    assert guard.reconcile({"A": 1}, {"A": 1}) == []
    assert guard.reconcile({"A": 1, "B": 2}, {"A": 2, "C": 1}) == ["A: db=1 broker=2", "B: db=2 broker=0", "C: db=0 broker=1"]


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BOT_STRATEGY", "mark3")   # also for modules re-using this fixture
    monkeypatch.setattr(runner.config, "TICKERS", ["SPY", "GLD", "XLK"])
    monkeypatch.setattr(runner.data, "load_prices", lambda tickers, start, *a, **k: {t: frame() for t in tickers})
    monkeypatch.setattr(runner.indicators, "add_indicators", lambda df, p: df)
    monkeypatch.setattr(runner, "_now", lambda: pd.Timestamp("2026-01-07 17:00", tz="America/New_York"))
    plan = DayPlan(DATES[-1], "aggressive", entries=[Entry("SPY", 10, 99.0, 95.0, 110.0)],
                   exits=[Exit("GLD", 5, "trend")], updates=[StopUpdate("XLK", 97.0, 120.0)])
    monkeypatch.setattr(runner.signals, "plan_day", lambda *a: plan)
    db = str(tmp_path / "bot.db")
    st = State(db)
    st.save_positions([Position("GLD", 5, 90, DATES[0], 85, 200), Position("XLK", 3, 90, DATES[0], 85, 200)])
    broker = PaperBroker(cash=9_000, positions={"GLD": 5, "XLK": 3}, prices={"GLD": 100, "XLK": 100})
    return db, broker


def test_runner_end_to_end(setup):
    db, broker = setup
    assert runner.main(["--execute", "--db", db], broker=broker) == 0
    assert ("sell_market", "GLD", 5) in broker.calls
    assert ("set_stop", "XLK", 3, 97.0) in broker.calls
    assert ("buy_limit", "SPY", 10, 99.0) in broker.calls
    con = sqlite3.connect(db)
    pos = dict(con.execute("SELECT ticker, stop FROM positions"))
    assert pos == {"XLK": 97.0, "SPY": 95.0}
    kinds = {r for r in con.execute("SELECT ticker, side, kind FROM orders")}
    assert kinds == {("GLD", "SELL", "MKT"), ("XLK", "SELL", "STP"), ("SPY", "BUY", "LMT")}
    assert {a for (a,) in con.execute("SELECT action FROM decisions")} == {"exit", "update", "entry"}
    assert con.execute("SELECT COUNT(*) FROM equity").fetchone()[0] == 1


def test_runner_tp1(setup, monkeypatch):
    db, broker = setup
    monkeypatch.setattr(runner.data, "load_prices", lambda tickers, start, *a, **k:
                        {t: frame(high=250.0 if t == "XLK" else 101.0) for t in tickers})
    monkeypatch.setattr(runner.signals, "plan_day", lambda *a: DayPlan(DATES[-1], "aggressive"))
    assert runner.main(["--execute", "--db", db], broker=broker) == 0
    assert ("sell_market", "XLK", 1) in broker.calls and ("set_stop", "XLK", 2, 90) in broker.calls
    row = sqlite3.connect(db).execute("SELECT qty, stop, tp1_done FROM positions WHERE ticker='XLK'").fetchone()
    assert row == (2, 90.0, 1)


def test_runner_reconcile_mismatch_stops(setup):
    db, broker = setup
    broker.pos["XLK"] = 4
    assert runner.main(["--execute", "--db", db], broker=broker) == 3
    assert not any(c[0] in ("buy_limit", "sell_market") for c in broker.calls)


def test_kill_file(setup, tmp_path):
    db, broker = setup
    (tmp_path / "KILL").write_text("")
    assert runner.main(["--execute", "--db", db], broker=broker) == 2
    assert broker.positions() == {}


def test_dry_run_does_not_persist(setup):
    db, _ = setup
    assert runner.main(["--db", db]) == 0
    con = sqlite3.connect(db)
    assert dict(con.execute("SELECT ticker, qty FROM positions")) == {"GLD": 5, "XLK": 3}
    assert con.execute("SELECT COUNT(*) FROM equity").fetchone()[0] == 0
    assert [k for (k,) in con.execute("SELECT key FROM meta")] == ["last_prices", "last_run"]   # status only
    assert con.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] > 0


def test_refuse_execute_on_live_port(monkeypatch, setup):
    db, broker = setup
    monkeypatch.setenv("IB_PORT", "4001")
    assert runner.main(["--execute", "--db", db], broker=broker) == 4
    assert broker.calls == []


def ex(db, broker):
    return runner.main(["--execute", "--db", db], broker=broker)


def test_stale_data_aborts(setup, monkeypatch):
    db, broker = setup
    monkeypatch.setattr(runner, "_now", lambda: pd.Timestamp("2026-01-08 17:00", tz="America/New_York"))
    assert ex(db, broker) == 5 and broker.calls == []


def test_crypto_weekend_bars_ignored(setup, monkeypatch):
    db, broker = setup
    btc = pd.DataFrame({c: 1.0 for c in ["open", "high", "low", "close", "volume"]},
                       index=pd.date_range("2026-01-01", "2026-01-08"))
    monkeypatch.setattr(runner.config, "TICKERS", ["SPY", "GLD", "XLK", "BTC-USD"])
    monkeypatch.setattr(runner.data, "load_prices", lambda tickers, start, *a, **k:
                        {t: btc if t == "BTC-USD" else frame() for t in tickers})
    monkeypatch.setattr(runner, "_now", lambda: pd.Timestamp("2026-01-08 17:00", tz="America/New_York"))
    assert ex(db, broker) == 5   # BTC's Jan 8 bar must not mask stale stock data


def test_force_refresh_and_weekend(setup, monkeypatch):
    db, broker = setup
    seen = {}
    monkeypatch.setattr(runner.data, "load_prices",
                        lambda tickers, start, *a, **k: seen.update(k) or {t: frame() for t in tickers})
    monkeypatch.setattr(runner, "_now", lambda: pd.Timestamp("2026-01-10 17:00", tz="America/New_York"))  # Saturday
    assert ex(db, broker) == 0 and broker.calls == [] and seen.get("force_refresh") is True


def test_expected_session_and_fill_day():
    def ny(s):
        return pd.Timestamp(s, tz="America/New_York")
    assert runner.expected_session(ny("2026-01-07 17:00")) == pd.Timestamp("2026-01-07")
    assert runner.expected_session(ny("2026-01-07 10:00")) == pd.Timestamp("2026-01-06")
    assert runner.expected_session(ny("2026-01-01 17:00")) is None             # New Year holiday
    assert runner.next_session("2026-07-02") == pd.Timestamp("2026-07-06")   # Jul 3 observed


def test_idempotent_rerun(setup):
    db, broker = setup
    assert ex(db, broker) == 0
    n = len(broker.calls)
    assert ex(db, broker) == 0 and len(broker.calls) == n


def test_skip_entry_if_open_buy(setup):
    db, broker = setup
    broker.open_buys.add("SPY")
    assert ex(db, broker) == 0
    assert not any(c[0] == "buy_limit" for c in broker.calls)


def test_whole_share_entry(setup, monkeypatch):
    db, broker = setup
    monkeypatch.setattr(runner.signals, "plan_day", lambda *a: DayPlan(DATES[-1], "aggressive", entries=[
        Entry("SPY", 10.7, 99.0, 95.0, 110.0), Entry("XLF", 0.4, 99.0, 95.0, 110.0)]))
    assert ex(db, broker) == 0
    assert [c for c in broker.calls if c[0] == "buy_limit"] == [("buy_limit", "SPY", 10, 99.0)]


def test_tp1_skipped_when_exiting(setup, monkeypatch):
    db, broker = setup
    monkeypatch.setattr(runner.data, "load_prices", lambda tickers, start, *a, **k:
                        {t: frame(high=250.0) for t in tickers})
    assert ex(db, broker) == 0
    assert [c for c in broker.calls if c[:2] == ("sell_market", "GLD")] == [("sell_market", "GLD", 5)]


def test_stop_fill_logged_not_mismatch(setup):
    db, broker = setup
    broker.pos["XLK"], broker.fills = 0, {"XLK": 3}
    assert ex(db, broker) == 0
    con = sqlite3.connect(db)
    assert "XLK" not in dict(con.execute("SELECT ticker, qty FROM positions"))
    assert ("XLK", "exit") in set(con.execute("SELECT ticker, action FROM decisions"))


def test_kill_checked_before_reconcile_and_sticky(setup, tmp_path):
    db, broker = setup
    broker.pos["XLK"] = 4                          # mismatch would return 3
    State(db).log_equity(DATES[0], 100_000, 0)     # huge drop -> kill
    assert ex(db, broker) == 2
    assert (tmp_path / "KILL").exists() and broker.positions() == {}


def test_refuse_non_du_account(setup):
    db, broker = setup
    broker.accts = ["U1234567"]
    assert ex(db, broker) == 4 and broker.calls == []


def test_pending_open_order_cancelled_then_dropped(setup, monkeypatch):
    db, broker = setup
    st = State(db)
    st.save_positions(st.load_positions() + [Position("SPY", 10, 99, DATES[-1], 95, 110)])
    broker.open_buys.add("SPY")
    monkeypatch.setattr(runner.signals, "plan_day", lambda *a: DayPlan(DATES[-1], "aggressive"))
    assert ex(db, broker) == 0
    assert ("cancel_all", "SPY") in broker.calls
    assert ("SPY", "unfilled") in set(sqlite3.connect(db).execute("SELECT ticker, action FROM decisions"))


def test_partial_fill_adopted(setup, monkeypatch):
    db, broker = setup
    monkeypatch.setattr(runner.signals, "plan_day", lambda *a: DayPlan(DATES[-1], "aggressive"))
    st = State(db)
    st.save_positions(st.load_positions() + [Position("SPY", 10, 99, DATES[-1], 95, 110)])
    broker.pos["SPY"], broker.costs["SPY"] = 4, 98.5
    assert ex(db, broker) == 0
    assert ("set_stop", "SPY", 4, 95) in broker.calls
    row = sqlite3.connect(db).execute("SELECT qty, entry_price FROM positions WHERE ticker='SPY'").fetchone()
    assert row == (4, 98.5)


def test_disconnect_in_finally(setup, monkeypatch):
    db, broker = setup
    hits = []
    broker.disconnect = lambda: hits.append(1)
    monkeypatch.setattr(runner.signals, "plan_day", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        ex(db, broker)
    assert hits == [1]


class FakeIB:
    def __init__(self, trades=(), summary=()):
        self.trades, self.summary, self.placed, self.cancelled = list(trades), list(summary), [], []

    def reqAllOpenOrders(self):
        return self.trades

    def placeOrder(self, c, o):
        self.placed.append((c, o))
        return SimpleNamespace(order=o)

    def cancelOrder(self, o):
        self.cancelled.append(o)

    def accountSummary(self):
        return self.summary

    def qualifyContracts(self, *c):
        return []


def ibb(ib):
    b = object.__new__(IBBroker)
    b.ib, b._contracts, b.ref_prices, b._fx = ib, {}, {}, {}
    return b


def test_ib_set_stop_modifies_in_place():
    from ib_async import Stock, StopOrder
    c = Stock("XLK", "SMART", "USD", conId=1)
    o = StopOrder("SELL", 3, 90.0, tif="GTC")
    ib = FakeIB([SimpleNamespace(contract=c, order=o)])
    b = ibb(ib)
    b._contracts["XLK"] = c
    b.set_stop("XLK", 2, 95.0)
    assert ib.cancelled == [] and ib.placed[0][1] is o and o.auxPrice == 95.0 and o.totalQuantity == 2


def test_ib_unqualified_contract_skipped():
    b = ibb(FakeIB())
    assert b._contract("NOPE") is None and "NOPE" not in b._contracts


def test_ib_base_currency_netliq():
    def v(cur, val):
        return SimpleNamespace(tag="NetLiquidation", currency=cur, value=val)
    assert ibb(FakeIB(summary=[v("EUR", "9000"), v("BASE", "9100")])).equity() == 9100
    assert ibb(FakeIB(summary=[v("EUR", "9000")])).equity() == 9000


class UcitsIB(FakeIB):
    def __init__(self, bars=(), positions=()):
        super().__init__()
        self.bars, self.pos = list(bars), list(positions)

    def qualifyContracts(self, *cs):
        for c in cs:
            c.conId = 7

    def reqHistoricalData(self, *a, **k):
        return self.bars

    def positions(self):
        return self.pos


def test_ucits_buy_maps_and_scales(monkeypatch):
    monkeypatch.setenv("IB_UNIVERSE", "ucits")
    ib = UcitsIB(bars=[SimpleNamespace(close=50.0)])   # SGLN 50 vs GLD 200 -> ratio 0.25
    b = ibb(ib)
    b.ref_prices = {"GLD": 200.0}
    b.buy_limit("GLD", 10, 200.0, stop=180.0)
    (c, parent), (_, child) = ib.placed
    assert c.symbol == "SGLN" and c.exchange == "LSEETF"
    assert parent.lmtPrice == 50.0 and parent.totalQuantity == 40 and child.auxPrice == 45.0


def test_ucits_positions_are_proxy_tickers(monkeypatch):
    monkeypatch.setenv("IB_UNIVERSE", "ucits")
    from ib_async import Stock
    ib = UcitsIB(bars=[SimpleNamespace(close=50.0)],
                 positions=[SimpleNamespace(contract=Stock("SGLN", "LSEETF", "USD"), position=40, avgCost=50.0)])
    b = ibb(ib)
    b.ref_prices = {"GLD": 200.0}
    assert b.positions() == {"GLD": 10} and b.avg_costs() == {"GLD": 200.0}


def test_ucits_no_price_never_sends(monkeypatch):
    monkeypatch.setenv("IB_UNIVERSE", "ucits")
    ib = UcitsIB(bars=[])
    b = ibb(ib)
    b.ref_prices = {"GLD": 200.0}
    assert b.buy_limit("GLD", 10, 200.0, stop=180.0) is None and b.set_stop("GLD", 10, 180.0) is None
    assert ib.placed == []


def test_ucits_crypto_and_ung_skipped(monkeypatch):
    monkeypatch.setenv("IB_UNIVERSE", "ucits")
    ib = UcitsIB(bars=[SimpleNamespace(close=1.0)])
    b = ibb(ib)
    b.ref_prices = {"BTC-USD": 1.0, "UNG": 1.0}
    assert b.buy_limit("BTC-USD", 1, 1.0) is None and b.sell_market("UNG", 1) is None and ib.placed == []


@pytest.mark.parametrize("flag", ["lite", "mark3", None])
def test_runner_strategy_flag(setup, monkeypatch, flag):
    from bot.config import LITE, Params
    db, broker = setup
    seen = []
    orig = runner.signals.plan_day
    monkeypatch.setattr(runner.signals, "plan_day", lambda *a: (seen.append(a[-1]), orig(*a))[1])
    runner.main(["--dry-run", "--db", db] + (["--strategy", flag] if flag else []), broker=broker)
    assert seen == [LITE if flag == "lite" else Params()]


def last_run(db):
    import json
    return json.loads(sqlite3.connect(db).execute("SELECT value FROM meta WHERE key='last_run'").fetchone()[0])


def test_env_defaults(setup, monkeypatch, tmp_path):
    db, broker = setup
    monkeypatch.setenv("BOT_DB", db)
    monkeypatch.setenv("BOT_STRATEGY", "lite")
    monkeypatch.setenv("BOT_MODE", "execute")
    monkeypatch.setenv("BOT_CACHE_DIR", "/x/cache")
    seen = {}
    monkeypatch.setattr(runner.data, "load_prices", lambda t, s, *a, **k: (seen.update(k), {x: frame() for x in t})[1])
    assert runner.main([], broker=broker) == 0
    hb = last_run(db)
    assert hb["mode"] == "execute" and hb["strategy"] == "lite" and hb["status"] == "ok" and hb["orders"] == 3
    assert seen["cache_dir"] == "/x/cache"
    assert runner.main(["--dry-run", "--strategy", "mark3"], broker=broker) == 0   # flags win
    assert last_run(db)["mode"] == "dry-run" and last_run(db)["strategy"] == "mark3"


def test_kill_file_env(setup, monkeypatch, tmp_path):
    db, broker = setup
    k = tmp_path / "sub" / "STOP"
    k.parent.mkdir()
    k.write_text("")
    monkeypatch.setenv("BOT_KILL_FILE", str(k))
    assert ex(db, broker) == 2 and last_run(db)["status"] == "kill"


def test_heartbeat_statuses(setup, monkeypatch):
    db, broker = setup
    broker.pos["XLK"] = 4
    assert ex(db, broker) == 3 and last_run(db)["status"] == "mismatch"
    broker.pos["XLK"] = 3
    orig = runner.signals.plan_day
    monkeypatch.setattr(runner.signals, "plan_day", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        ex(db, broker)
    hb = last_run(db)
    assert hb["status"] == "error" and "ZeroDivision" in hb["message"] and hb["date"]
    monkeypatch.setattr(runner.signals, "plan_day", orig)
    monkeypatch.setenv("IB_PORT", "4004")   # gnzsnz paper port
    assert ex(db, broker) == 0 and last_run(db)["status"] == "ok" and last_run(db)["equity"] > 0
    assert ex(db, broker) == 0 and last_run(db)["status"] == "nothing"
    monkeypatch.setenv("IB_PORT", "4003")
    assert ex(db, broker) == 4 and last_run(db)["status"] == "error"


def test_heartbeat_stale_and_weekend(setup, monkeypatch):
    db, broker = setup
    monkeypatch.setattr(runner, "_now", lambda: pd.Timestamp("2026-01-09 17:00", tz="America/New_York"))
    assert ex(db, broker) == 5 and last_run(db)["status"] == "stale"
    monkeypatch.setattr(runner, "_now", lambda: pd.Timestamp("2026-01-10 17:00", tz="America/New_York"))
    assert ex(db, broker) == 0 and last_run(db)["status"] == "nothing"


def test_equity_converted_to_usd(setup, monkeypatch):
    db, broker = setup
    broker.usd_rate = lambda: 1.25   # GBP base
    seen = []
    monkeypatch.setattr(runner.signals, "plan_day", lambda f, d, pos, eq, cash, p: seen.append((eq, cash)) or DayPlan(d, "x"))
    assert ex(db, broker) == 0
    assert seen == [(broker.equity() * 1.25, 9_000 * 1.25)]


def test_connect_retries_then_errors(monkeypatch):
    import ib_async
    from bot.live import broker as bm
    calls = []

    class BadIB:
        def connect(self, *a, **k):
            calls.append(1)
            raise ConnectionRefusedError

    monkeypatch.setattr(ib_async, "IB", BadIB)
    monkeypatch.setattr(bm.time, "sleep", lambda s: None)
    monkeypatch.setenv("IB_CONNECT_RETRIES", "3")
    with pytest.raises(ConnectionError):
        IBBroker()
    assert len(calls) == 3


class FxIB(UcitsIB):
    """bars per contract: Forex pairs by pair(), else instrument bars."""
    def __init__(self, inst, fx, summary=()):
        super().__init__(bars=inst)
        self.fx, self.summary = fx, list(summary)

    def reqHistoricalData(self, c, *a, **k):
        if c.secType == "CASH":
            r = self.fx.get(c.pair())
            return [SimpleNamespace(close=r)] if r else []
        return self.bars


def test_ucits_gbx_fx_sizing(monkeypatch):
    monkeypatch.setenv("IB_UNIVERSE", "ucits")
    monkeypatch.setitem(runner.contract_params.__globals__["UCITS_MAP"], "GLD",
                        {"symbol": "SGLN", "exchange": "LSEETF", "currency": "GBX"})
    # SGLN 4000p, GLD $200, GBPUSD 1.25: $2000 notional = 1600 GBP = 160000p -> 40 shares; prices scale by 20
    ib = FxIB([SimpleNamespace(close=4000.0)], {"GBPUSD": 1.25})
    b = ibb(ib)
    b._fx, b.ref_prices = {}, {"GLD": 200.0}
    b.buy_limit("GLD", 10, 200.0, stop=180.0)
    (c, parent), (_, child) = ib.placed
    assert c.currency == "GBP" and parent.totalQuantity == 40 and parent.lmtPrice == 4000.0 and child.auxPrice == 3600.0


def test_ucits_eur_no_fx_skips(monkeypatch):
    monkeypatch.setenv("IB_UNIVERSE", "ucits")
    ib = FxIB([SimpleNamespace(close=50.0)], {})
    b = ibb(ib)
    b._fx, b.ref_prices = {}, {"EZU": 50.0}
    assert b.buy_limit("EZU", 10, 50.0) is None and ib.placed == []


def test_usd_rate_from_base():
    nl = SimpleNamespace(tag="NetLiquidation", currency="GBP", value="8000")
    b = ibb(FxIB([], {"GBPUSD": 1.25}, summary=[nl]))
    b._fx = {}
    assert b.equity() == 8000 and b.usd_rate() == pytest.approx(1.25)
    b = ibb(FxIB([], {}, summary=[nl]))
    b._fx = {}
    with pytest.raises(RuntimeError):
        b.usd_rate()


def test_last_prices_written_dry_run(setup):
    import json
    db, _ = setup
    assert runner.main(["--db", db]) == 0
    lp = json.loads(sqlite3.connect(db).execute("SELECT value FROM meta WHERE key='last_prices'").fetchone()[0])
    assert lp == {"date": str(DATES[-1].date()), "prices": {"SPY": 100.0, "GLD": 100.0, "XLK": 100.0}}
