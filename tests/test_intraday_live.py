"""bot.intraday.live without IB/network: fake IB (timeouts, PendingCancel, partial fills, disconnects) + fake clock."""
import json
import signal
import numpy as np
import pandas as pd
import pytest

from bot.intraday import live
from bot.intraday.backtest import Costs, NoiseArea, Params, run_backtest
from bot.live.state import State

ZERO = Costs(commission_per_share=0.0, slip_bps=0.0)
DAY = "2025-02-03"   # Monday, regular session
ET = "America/New_York"


def make_day(date, closes, opens):
    t0 = pd.Timestamp(f"{date} 09:30", tz=ET)
    idx = pd.date_range(t0, periods=len(closes), freq="5min")
    c, o = np.asarray(closes, float), np.asarray(opens, float)
    return pd.DataFrame(dict(open=o, high=np.maximum(o, c) + 0.05, low=np.minimum(o, c) - 0.05, close=c,
                             volume=1000.0, session=t0.date(), session_open=t0,
                             session_close=t0 + pd.Timedelta(minutes=390)), index=idx)


def history(n=16, seed=0):
    rng = np.random.default_rng(seed)
    days, px = [], 100.0
    for d in pd.bdate_range("2025-01-06", periods=n + 3):
        if live.session_times(d) is None or len(days) == n:
            continue
        c = px + np.cumsum(rng.normal(0, 0.1, 78))
        days.append(make_day(d.date(), c, np.r_[px, c[:-1]]))
        px = c[-1]
    return days, px


def trend_day(px, slope=4.0, date=DAY):
    c = px + np.r_[0.2, np.linspace(0.3, slope, 77)]
    return make_day(date, c, np.r_[px, c[:-1]])


class Order:
    def __init__(self, qty, kind, key, price=None):
        self.qty, self.kind, self.key, self.price = qty, kind, key, price
        self.st, self.filled, self.px, self.comm, self.cancel_polls = "Submitted", 0, None, None, 0


class FakeBroker:
    """Fake IB. mode: "fill" | "never" (stays Submitted) | ("partial", n). cancel_delay = status polls spent in
    PendingCancel (None = never confirmed). comm_ok=False -> no commission report. stop_fills_on_cancel -> the stop
    fills instead of cancelling. Stops trigger on bar ranges via tick(bar)."""
    key = 111
    mult = live.MULT

    def __init__(self, cash=100_000.0, pos=0, accounts=("DU123",), price=100.0, comm=0.62):
        self.cash, self.price, self.accts, self.comm = cash, price, list(accounts), comm
        self.pos = {self.key: pos} if pos else {}
        self.orders, self.all, self.fill_at, self.now = [], [], None, None
        self.mode, self.cancel_delay, self.comm_ok, self.stop_fills_on_cancel = "fill", 0, True, False
        self.is_connected, self.reconnect_ok, self.port_ = True, True, 4004
        self.on_market = None

    def _fill(self, o, q, px):
        o.filled += q
        o.px = px
        o.comm = self.comm * abs(o.filled) if self.comm_ok else None
        self.cash -= q * self.mult * px
        self.pos[o.key] = self.pos.get(o.key, 0) + q
        if not self.pos[o.key]:
            del self.pos[o.key]
        self.orders.append((q, px, self.now, o.kind))
        if o.filled == o.qty:
            o.st = "Filled"

    def tick(self, bar):
        for o in self.all:
            if o.kind == "STP" and o.st == "Submitted":
                if (o.qty < 0 and bar.low <= o.price) or (o.qty > 0 and bar.high >= o.price):
                    self._fill(o, o.qty, o.price)

    def accounts(self): return self.accts
    def port(self): return self.port_
    def equity(self): return self.cash + sum(self.pos.values()) * self.mult * self.price
    def positions(self): return dict(self.pos)
    def pnl(self): return None
    def sleep(self, s): pass
    def connected(self): return self.is_connected

    def reconnect(self):
        self.is_connected = self.reconnect_ok
        return self.is_connected

    def open_orders(self):
        return [(o, o.kind == "STP") for o in self.all if o.st not in live.DONE]

    def market(self, qty, key=None):
        o = Order(qty, "MKT", key if key is not None else self.key)
        self.all.append(o)
        if self.on_market:
            self.on_market(o)
        px = self.fill_at or self.price
        if self.mode == "fill":
            self._fill(o, qty, px)
        elif isinstance(self.mode, tuple):
            self._fill(o, int(np.sign(qty)) * self.mode[1], px)
        return o

    def stop(self, pos, price):
        o = Order(-pos, "STP", self.key, price)
        self.all.append(o)
        return o

    def cancel(self, o):
        if o.st in live.DONE:
            return
        if o.kind == "STP" and self.stop_fills_on_cancel:
            self._fill(o, o.qty, o.price)
            return
        o.st, o.cancel_polls = "PendingCancel", self.cancel_delay

    def status(self, o):
        if o.st == "PendingCancel" and o.cancel_polls is not None:
            if o.cancel_polls <= 0:
                o.st = "Cancelled"
            o.cancel_polls -= 1
        return o.st

    def filled(self, o): return o.filled
    def avg_price(self, o): return o.px
    def commission(self, o): return o.comm
    def disconnect(self): pass

    @property
    def stops(self):
        return [o for o in self.all if o.kind == "STP"]

    @property
    def p(self):
        return self.pos.get(self.key, 0)

    @property
    def mkt(self):
        return [o for o in self.orders if o[3] == "MKT"]


SENT = []


@pytest.fixture
def env(tmp_path, monkeypatch):
    for k in ("BOT_ALLOW_LIVE", "TRADING_MODE", "INTRADAY_ALLOW_LIVE", "INTRADAY_LEVERAGE", "INTRADAY_MAX_COST_BP",
              "INTRADAY_MAX_SHARES"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("INTRADAY_INSTRUMENT", "MNQ")      # legacy tests drive the MNQ mode; CFD tests override
    monkeypatch.setenv("BOT_KILL_FILE", str(tmp_path / "KILL"))
    monkeypatch.setenv("BOT_PAUSE_FILE", str(tmp_path / "PAUSE"))
    monkeypatch.setenv("BOT_DB", str(tmp_path / "bot.db"))
    SENT.clear()
    monkeypatch.setattr(live, "notify", SENT.append)
    return tmp_path


def simulate(trader, fake, day, stop_after=None):
    """Drive run_session over `day` with a fake clock; fills at the open of the bar after the decision."""
    o, c = live.session_times(day.index[0].date())
    clock = {"t": o}
    ticked = set()

    def feed():
        done = day[day.index + pd.Timedelta(minutes=5) <= clock["t"]]
        fake.now = clock["t"]
        if len(done):
            fake.price = float(done["close"].iloc[-1])
            nxt = day[day.index >= clock["t"]]
            fake.fill_at = float(nxt["open"].iloc[0]) if len(nxt) else fake.price
        return day

    def sleep(_):
        # the bar that starts now runs; server-side stops see its range
        bar = day[day.index == clock["t"]]
        if len(bar) and clock["t"] not in ticked:
            ticked.add(clock["t"])
            fake.tick(bar.iloc[0])
        clock["t"] += pd.Timedelta(minutes=5)
        if stop_after and clock["t"] >= stop_after[0]:
            stop_after[1]()

    def now():
        fake.now = clock["t"]
        return clock["t"]
    live.run_session(trader, feed, now, sleep, o, c)


def new_trader(env, fake, max_c=10_000, cap=1, inst=live.MNQ_FUT):
    return live.Trader(fake, State(str(env / "bot.db")), leverage_cap=cap, max_contracts=max_c, inst=inst)


class FakeCFD(FakeBroker):
    """Fake IB trading the QQQ CFD: $1 per point per share, commission max($1, $0.005/share) per order."""
    key = 777
    mult = 1.0

    def _fill(self, o, q, px):
        super()._fill(o, q, px)
        o.comm = live.cfd_commission(o.filled) if self.comm_ok else None


# ------------------------------------------------------------------------- parity / pure helpers
@pytest.mark.parametrize("inst", [live.MNQ_FUT, live.QQQ_CFD], ids=["MNQ", "QQQ_CFD"])
def test_parity_with_backtest_multiday(env, inst):
    """Live decisions over a multi-day series = run_backtest trades (count, sides, entry and exit bars)."""
    hist, px = history(seed=1)
    rng = np.random.default_rng(7)
    days, d_px = [], px
    for i, date in enumerate(pd.bdate_range("2025-02-03", periods=8)):
        if i % 3 == 0:
            d = trend_day(d_px, slope=3.0 * (1 if i % 2 == 0 else -1), date=date.date())
        elif i % 3 == 1:     # up then reversal down: trail exit and possibly a reversal
            c = d_px + np.r_[np.linspace(0.2, 2.5, 30), np.linspace(2.4, -3.0, 48)]
            d = make_day(date.date(), c, np.r_[d_px, c[:-1]])
        else:
            c = d_px + np.cumsum(rng.normal(0, 0.15, 78))
            d = make_day(date.date(), c, np.r_[d_px, c[:-1]])
        days.append(d)
        d_px = float(d["close"].iloc[-1])
    _, tr = run_backtest(pd.concat(hist + days), NoiseArea(),
                         Params(leverage_cap=1, multiplier=inst.mult, integer=True, initial_equity=1e6), ZERO)
    fake = (FakeBroker if inst is live.MNQ_FUT else FakeCFD)(cash=1e6, comm=0.0)
    fake.comm_ok = inst is live.MNQ_FUT                  # CFD: commission ledger would shift equity/sizing
    live_trades = []
    for k, day in enumerate(days):
        t = new_trader(env, fake, max_c=10**6, inst=inst)
        assert t.start(hist + days[:k], *live.session_times(day.index[0].date())) is None
        n0 = len(fake.orders)
        simulate(t, fake, day)
        assert t.hb["status"] == "ok" and fake.p == 0
        pos, cur = 0, None
        for q, px_, when, kind in fake.orders[n0:]:
            assert kind == "MKT"                       # the disaster stop never fires on these days
            if pos == 0:
                cur = dict(side=int(np.sign(q)), entry_date=when)
            pos += q
            if pos == 0:
                cur["exit_date"] = when
                live_trades.append(cur)
    bt = tr[tr.session.isin([d["session"].iloc[0] for d in days])]
    assert len(bt) >= 4
    assert len(live_trades) == len(bt)
    assert [x["side"] for x in live_trades] == list(bt.side)
    assert [x["entry_date"] for x in live_trades] == list(bt.entry_date)
    assert [x["exit_date"] for x in live_trades] == list(bt.exit_date)


def test_disaster_stop_level(env):
    assert live.disaster_stop(1, 20_000, 1, 3_000, 20_010) == 18_500
    assert live.disaster_stop(-1, 20_000, 2, 3_000, 19_990) == 20_750
    assert live.disaster_stop(1, 20_000, 1, -5, 19_000) == 18_999.75      # clamped below market
    hist, px = history()
    fake = FakeBroker(cash=1e6)
    t = new_trader(env, fake)
    t.start(hist, *live.session_times(DAY))
    simulate(t, fake, trend_day(px))
    stp = fake.stops[0]
    entry_q = fake.mkt[0][0]
    # stop is wide: ~3 % of equity away, GTC handle cancelled at the end
    assert stp.qty == -entry_q and stp.st == "Cancelled"
    assert (fake.mkt[0][1] - stp.price) * entry_q * live.MULT == pytest.approx(0.03 * 1e6, abs=2 * live.TICK * entry_q * live.MULT)


def test_to_days_filters_session_and_adds_columns():
    hist, _ = history(2)
    bars = pd.concat(hist)[["open", "high", "low", "close", "volume"]]
    extra = bars.iloc[[-1]].set_axis([bars.index[-1] + pd.Timedelta(minutes=10)])
    days = live.to_days(pd.concat([bars, extra]).tz_convert("UTC"))
    assert len(days) == 2 and len(days[-1]) == 78


def test_target_contracts_and_front_month():
    assert live.target_contracts(50_000, 1, 20_000, 1) == 1
    assert live.target_contracts(39_999, 1, 20_000, 5) == 0
    assert live.target_contracts(200_000, 1, 20_000, 3) == 3
    assert live.ROLL_DAYS == 8
    assert live.front_month(["20250321", "20250620"], "2025-03-14") == "20250620"
    assert live.front_month(["20250321", "20250620"], "2025-03-13") == "20250321"


def test_half_day_close():
    assert live.session_times("2025-11-28")[1].hour == 13


# ------------------------------------------------------------------------- opt-in / start-up
def test_live_opt_in_is_separate(env, monkeypatch):
    assert live.allowed_accounts(["DU1"], 4004)
    assert not live.allowed_accounts(["U9"], 4003)
    monkeypatch.setenv("TRADING_MODE", "live")
    monkeypatch.setenv("BOT_ALLOW_LIVE", "yes")          # the daily bot's flag is NOT enough
    assert not live.allowed_accounts(["U9"], 4003)
    monkeypatch.setenv("INTRADAY_ALLOW_LIVE", "yes")
    assert live.allowed_accounts(["U9"], 4003)
    assert not live.allowed_accounts(["U9"], 4004)       # paper port
    hist, _ = history()
    fake = FakeBroker(accounts=["U9"])
    assert new_trader(env, fake).start(hist, *live.session_times(DAY)).startswith("refused")


def test_start_cancels_orders_and_flattens_all_contracts(env):
    hist, _ = history()
    fake = FakeBroker(pos=2)
    fake.pos[222] = -1                                   # old contract
    old_stop = fake.stop(2, 90.0)                        # flat book but leftover working orders
    t = new_trader(env, fake)
    assert t.start(hist, *live.session_times(DAY)) is None
    assert fake.positions() == {} and old_stop.st == "Cancelled"
    assert sorted(q for q, *_ in fake.mkt) == [-2, 1]
    assert any("222" in m for m in SENT)


def test_insufficient_capital_and_missing_data(env):
    hist, _ = history()
    fake = FakeBroker(cash=100.0)
    assert "capital insuficiente" in new_trader(env, fake).start(hist, *live.session_times(DAY))
    assert new_trader(env, FakeBroker()).start([], *live.session_times(DAY)).startswith("error")
    assert new_trader(env, FakeBroker()).start(hist[:5], *live.session_times(DAY)).startswith("error")


def run_main(env, monkeypatch, broker, hist_days, day, start="09:25", sleep_min=1, after_sleep=None):
    clock = {"t": pd.Timestamp(f"{DAY} {start}", tz=ET)}
    full = pd.concat(hist_days + ([day] if day is not None else []))[["open", "high", "low", "close", "volume"]] \
        if hist_days else pd.DataFrame(columns=["open", "high", "low", "close", "volume"],
                                       index=pd.DatetimeIndex([], tz=ET))

    def frame():
        done = full[full.index + pd.Timedelta(minutes=5) <= clock["t"]]
        if len(done):
            broker.price = float(done["close"].iloc[-1])
        broker.now = clock["t"]
        return full
    broker.history_and_stream = frame
    broker.frame = frame
    monkeypatch.setenv("INTRADAY_ENABLED", "yes")
    monkeypatch.setenv("INTRADAY_MAX_CONTRACTS", "10000")

    def sleep(_):
        clock["t"] += pd.Timedelta(minutes=sleep_min)
        if after_sleep:
            after_sleep(clock["t"])
    def now():
        broker.now = clock["t"]
        return clock["t"]
    rc = live.main([], broker=broker, now_fn=now, sleep_fn=sleep)
    return rc, json.loads(State(str(env / "bot.db")).get_meta("last_run_intraday"))


def test_empty_market_data_is_error(env, monkeypatch):
    rc, hb = run_main(env, monkeypatch, FakeBroker(), [], None)
    assert rc == 1 and hb["status"] == "error"
    assert any("STOP" in m for m in SENT)


def test_flatten_at_1555_and_heartbeat(env, monkeypatch):
    hist, px = history()
    b = FakeBroker(cash=1e6)
    rc, hb = run_main(env, monkeypatch, b, hist, trend_day(px))
    assert rc == 0 and b.p == 0 and b.mkt[-1][2] == pd.Timestamp(f"{DAY} 15:55", tz=ET)
    assert hb["status"] == "ok" and hb["trades"] == 2 and hb["contracts"] == 0
    assert json.loads(State(str(env / "bot.db")).get_meta("intraday_costs"))[0]["n"] == 2
    assert all(o.st in live.DONE for o in b.all)          # disaster stop cancelled at flatten


def test_disabled_and_non_session(env, monkeypatch):
    monkeypatch.delenv("INTRADAY_ENABLED", raising=False)
    assert live.main([], broker=FakeBroker()) == 0
    st = State(str(env / "bot.db"))
    assert json.loads(st.get_meta("last_run_intraday"))["status"] == "disabled"
    monkeypatch.setenv("INTRADAY_ENABLED", "yes")
    sat = pd.Timestamp("2025-02-01 09:25", tz=ET)
    assert live.main([], broker=FakeBroker(), now_fn=lambda: sat) == 0
    assert json.loads(st.get_meta("last_run_intraday"))["status"] == "nothing"


# ------------------------------------------------------------------------- EOD flatten (CRITICAL 1)
def test_eod_flatten_retries_after_timeout(env):
    hist, px = history()
    fake = FakeBroker(cash=1e6)
    t = new_trader(env, fake, max_c=1)
    t.start(hist, *live.session_times(DAY))
    n = {"k": 0}

    def on_market(o):        # first exit attempt never fills
        n["k"] += 1
        fake.mode = "never" if n["k"] == 2 else "fill"
    fake.on_market = on_market
    simulate(t, fake, trend_day(px))
    assert fake.p == 0 and t.hb["contracts"] == 0
    assert [q for q, *_ in fake.mkt] == [1, -1]
    assert sum(1 for o in fake.all if o.kind == "MKT") == 3          # entry, timed-out exit, retry


def test_eod_not_flat_keeps_stop_and_reports_error(env):
    hist, px = history()
    fake = FakeBroker(cash=1e6)
    t = new_trader(env, fake, max_c=1)
    t.start(hist, *live.session_times(DAY))
    fake.on_market = lambda o: setattr(fake, "mode", "never" if fake.p else "fill")
    simulate(t, fake, trend_day(px))
    assert fake.p == 1
    assert t.hb["status"] == "error" and t.hb["contracts"] == 1
    working = [o for o, s in fake.open_orders() if s]
    assert len(working) == 1 and working[0].qty == -1                # protective stop still there
    assert sum(1 for o in fake.all if o.kind == "MKT") == 1 + live.EXIT_ATTEMPTS
    assert any("NOT FLAT" in m for m in SENT)


# ------------------------------------------------------------------------- timed-out orders (CRITICAL 3)
def test_timeout_cancel_unconfirmed_blocks_new_orders(env):
    fake = FakeBroker(cash=1e6, price=100.0)
    t = new_trader(env, fake, max_c=5)
    t.day, t.sod, t.last_close = pd.Timestamp(DAY).date(), 1e6, 100.0
    fake.mode, fake.cancel_delay = "never", None                    # PendingCancel forever
    assert t.market(1, 100.0, "entry") == 0
    assert t.hb["status"] == "error"
    fake.mode = "fill"
    assert t.market(1, 100.0, "entry") == 0                          # refused: an order is still working
    assert sum(1 for o in fake.all if o.kind == "MKT") == 1


def test_pending_cancel_then_confirmed_allows_next(env):
    fake = FakeBroker(cash=1e6)
    t = new_trader(env, fake, max_c=5)
    t.day, t.sod, t.last_close = pd.Timestamp(DAY).date(), 1e6, 100.0
    fake.mode, fake.cancel_delay = "never", 3
    assert t.market(1, 100.0, "entry") == 0
    assert fake.all[0].st == "Cancelled"
    fake.mode = "fill"
    assert t.market(1, 100.0, "entry") == 1


def test_partial_fill_counts_and_max_contracts(env):
    fake = FakeBroker(cash=1e6)
    t = new_trader(env, fake, max_c=3)
    t.day, t.sod, t.last_close = pd.Timestamp(DAY).date(), 1e6, 100.0
    fake.mode = ("partial", 1)
    assert t.market(3, 100.0, "entry") == 1 and fake.p == 1
    fake.mode = "fill"
    assert t.market(3, 100.0, "entry") == 0                          # 1 + 3 > 3: refused
    assert t.market(2, 100.0, "entry") == 2 and fake.p == 3


# ------------------------------------------------------------------------- cancel race (HIGH 6)
def test_stop_fills_during_cancel_no_exit_sent(env):
    fake = FakeBroker(cash=1e6)
    t = new_trader(env, fake, max_c=1)
    t.day, t.sod, t.last_close = pd.Timestamp(DAY).date(), 1e6, 100.0
    t.market(1, 100.0, "entry")
    t.place_stop(1, 100.0)
    fake.stop_fills_on_cancel = True
    assert t.flatten("trail")
    assert fake.p == 0 and len(fake.mkt) == 1                        # only the entry; the stop closed it
    assert t.halted


def test_exit_waits_for_stop_cancel_confirmation(env):
    fake = FakeBroker(cash=1e6)
    t = new_trader(env, fake, max_c=1)
    t.day, t.sod, t.last_close = pd.Timestamp(DAY).date(), 1e6, 100.0
    t.market(1, 100.0, "entry")
    t.place_stop(1, 100.0)
    fake.cancel_delay = None                                         # stop stuck in PendingCancel
    assert not t.flatten("trail")
    assert len(fake.mkt) == 1 and fake.p == 1                        # no exit sent -> no double sell
    assert t.hb["status"] == "error"


# ------------------------------------------------------------------------- bot death (CRITICAL 2)
def test_flatten_only_job(env, monkeypatch):
    monkeypatch.setenv("INTRADAY_ENABLED", "yes")
    fake = FakeBroker(pos=1)
    fake.pos[222] = 2
    stp = fake.stop(1, 90.0)
    at = pd.Timestamp(f"{DAY} 15:57", tz=ET)
    assert live.main(["--flatten-only"], broker=fake, now_fn=lambda: at) == 0
    assert fake.positions() == {} and stp.st == "Cancelled"
    hb = json.loads(State(str(env / "bot.db")).get_meta("last_run_intraday_flat"))
    assert hb["status"] == "ok" and "found" in hb["message"]
    assert SENT
    # 12:57 on a regular day: outside the window, nothing touched
    fake2 = FakeBroker(pos=1)
    early = pd.Timestamp(f"{DAY} 12:57", tz=ET)
    assert live.main(["--flatten-only"], broker=fake2, now_fn=lambda: early) == 0
    assert fake2.p == 1
    # 12:57 on a half-day: inside the window
    half = pd.Timestamp("2025-11-28 12:57", tz=ET)
    assert live.main(["--flatten-only"], broker=fake2, now_fn=lambda: half) == 0
    assert fake2.p == 0


def test_sigterm_flattens(env, monkeypatch):
    hist, px = history()
    b = FakeBroker(cash=1e6)

    def boom(t):
        if t >= pd.Timestamp(f"{DAY} 11:00", tz=ET) and b.p:
            raise live.Terminated("signal 15")
    rc, hb = run_main(env, monkeypatch, b, hist, trend_day(px), after_sleep=boom)
    assert rc == 1 and hb["status"] == "error" and b.p == 0
    assert all(o.st in live.DONE for o in b.all)
    assert signal.getsignal(signal.SIGTERM) is not live._on_signal   # handler restored


def test_disconnect_reconnect_then_flatten(env):
    hist, px = history()
    fake = FakeBroker(cash=1e6)
    t = new_trader(env, fake)
    t.start(hist, *live.session_times(DAY))
    simulate(t, fake, trend_day(px),
             stop_after=(pd.Timestamp(f"{DAY} 11:00", tz=ET), lambda: setattr(fake, "is_connected", False)))
    assert t.done and fake.p == 0 and t.hb["status"] == "error"
    assert fake.mkt[-1][2] == pd.Timestamp(f"{DAY} 11:00", tz=ET)


def test_disconnect_no_reconnect_leaves_gtc_stop(env):
    hist, px = history()
    fake = FakeBroker(cash=1e6)
    fake.reconnect_ok = False
    t = new_trader(env, fake)
    t.start(hist, *live.session_times(DAY))
    simulate(t, fake, trend_day(px),
             stop_after=(pd.Timestamp(f"{DAY} 11:00", tz=ET), lambda: setattr(fake, "is_connected", False)))
    assert t.done and t.hb["status"] == "error" and fake.p > 0
    assert [o for o, s in fake.open_orders() if s]                    # GTC disaster stop protects
    assert any("could not reconnect" in m for m in SENT)


# ------------------------------------------------------------------------- kill / pause / loss limit
def test_kill_flattens_and_stops(env):
    hist, px = history()
    fake = FakeBroker(cash=1e6)
    t = new_trader(env, fake)
    t.start(hist, *live.session_times(DAY))
    simulate(t, fake, trend_day(px),
             stop_after=(pd.Timestamp(f"{DAY} 11:00", tz=ET), lambda: (env / "KILL").write_text("x")))
    assert t.hb["status"] == "kill" and fake.p == 0 and len(fake.mkt) == 2


def test_pause_blocks_entries(env):
    hist, px = history()
    (env / "PAUSE").write_text("x")
    fake = FakeBroker(cash=1e6)
    t = new_trader(env, fake)
    t.start(hist, *live.session_times(DAY))
    simulate(t, fake, trend_day(px))
    assert fake.orders == []


def test_daily_loss_limit_uses_mnq_pnl_only(env):
    hist, px = history()
    fake = FakeBroker(cash=1e6)
    t = new_trader(env, fake)
    t.start(hist, *live.session_times(DAY))
    # an ETF loss elsewhere in the account (equity drop) must NOT trigger the MNQ loss limit
    simulate(t, fake, trend_day(px), stop_after=(pd.Timestamp(f"{DAY} 12:00", tz=ET),
                                                 lambda: setattr(fake, "cash", fake.cash - 0) or None))
    assert not t.halted
    fake2 = FakeBroker(cash=1e6)
    t2 = new_trader(env, fake2)
    t2.start(hist, *live.session_times(DAY))
    hit = {"done": False}

    def etf_loss():
        if not hit["done"]:
            fake2.cash -= 0.05 * 1e6
            hit["done"] = True
    simulate(t2, fake2, trend_day(px), stop_after=(pd.Timestamp(f"{DAY} 12:00", tz=ET), etf_loss))
    assert not t2.halted
    # a real MNQ loss does
    t3 = new_trader(env, FakeBroker(cash=1e6))
    t3.day, t3.sod, t3.last_close = pd.Timestamp(DAY).date(), 1e6, 100.0
    t3.market(1000, 100.0, "entry")
    assert t3.day_pnl(84.0) <= -0.03 * 1e6


# ------------------------------------------------------------------------- costs (MEDIUM 12)
def test_cost_bp_and_alert(env):
    assert live.cost_bp(1, 20_000, 20_001, 0.0, 1) == pytest.approx(0.5)
    st = State(str(env / "bot.db"))
    st.set_meta("intraday_costs", json.dumps([{"date": f"d{i}", "bp": 0.9, "n": 2} for i in range(25)]))
    t = live.Trader(FakeBroker(), st)
    t.day = pd.Timestamp(DAY).date()
    assert t.record_costs() == pytest.approx(0.9)
    assert any("COST ALERT" in m for m in SENT)


def test_missing_commission_is_unknown_not_zero(env):
    fake = FakeBroker(cash=1e6)
    fake.comm_ok = False
    t = new_trader(env, fake)
    t.day, t.sod, t.last_close = pd.Timestamp(DAY).date(), 1e6, 100.0
    assert t.market(1, 100.0, "entry") == 1
    assert t.costs == [] and t.unknown_costs == 1
    t.record_costs()
    assert State(str(env / "bot.db")).get_meta("intraday_costs") is None


# ------------------------------------------------------------------------- QQQ CFD mode ($5k account)
def test_cfd_sizing_whole_shares():
    m = live.QQQ_CFD.mult
    assert live.target_contracts(5_000, 1, 500, 1000, m) == 10
    assert live.target_contracts(5_000, 2, 500, 1000, m) == 20
    assert live.target_contracts(5_000, 1, 501, 1000, m) == 9          # floor, whole shares
    assert live.target_contracts(400, 1, 500, 1000, m) == 0            # < 1 share -> skip
    assert live.DEFAULT_INSTRUMENT == "QQQ_CFD"


def test_cfd_leverage_cap_refused(env, monkeypatch):
    assert live.check_leverage(live.QQQ_CFD, 5) is None
    assert "hard cap" in live.check_leverage(live.QQQ_CFD, 5.5)
    assert live.check_leverage(live.QQQ_CFD, 0) is not None
    monkeypatch.setenv("INTRADAY_INSTRUMENT", "QQQ_CFD")
    monkeypatch.setenv("INTRADAY_LEVERAGE", "6")
    hist, _ = history()
    b = FakeCFD(cash=5_000.0)
    rc, hb = run_main(env, monkeypatch, b, hist, trend_day(100.0))
    assert rc == 4 and "hard cap" in hb["message"] and not b.all
    monkeypatch.setenv("INTRADAY_INSTRUMENT", "XYZ")
    monkeypatch.setenv("INTRADAY_LEVERAGE", "1")
    rc, hb = run_main(env, monkeypatch, FakeCFD(), hist, trend_day(100.0))
    assert rc == 4 and "INTRADAY_INSTRUMENT" in hb["message"]


def test_cfd_commission_minimum_and_cost_bp(env):
    assert live.cfd_commission(10) == 1.0                # $0.05 -> $1 minimum
    assert live.cfd_commission(200) == 1.0
    assert live.cfd_commission(300) == pytest.approx(1.5)
    # 20 shares @ $500 = $10k notional: $1 commission ~ 1 bp, plus 1 bp adverse slippage
    assert live.cost_bp(1, 500.0, 500.05, 1.0, 20, live.QQQ_CFD.mult) == pytest.approx(2.0, abs=1e-3)
    fake = FakeCFD(cash=5_000.0, price=500.0)
    t = new_trader(env, fake, max_c=1000, cap=2, inst=live.QQQ_CFD)
    t.day, t.sod, t.last_close = pd.Timestamp(DAY).date(), 5_000.0, 500.0
    assert t.market(20, 500.0, "entry") == 20
    assert t.costs == [pytest.approx(1.0)] and t.cash == pytest.approx(-20 * 500.0 - 1.0)
    assert t.max_cost_bp == 2.5
    t.st.set_meta("intraday_costs", json.dumps([{"date": f"d{i}", "bp": 2.1, "n": 2} for i in range(25)]))
    SENT.clear()
    t.record_costs()
    assert not any("COST ALERT" in m for m in SENT)       # ~2.1 bp ($1 min at 1x, no slip) < 2.5 default
    t.max_cost_bp = 2.0
    t.record_costs()
    assert any("COST ALERT" in m for m in SENT)


def test_cfd_disaster_stop_cent_ticks(env):
    hist, px = history()
    fake = FakeCFD(cash=5_000.0, price=px)
    t = new_trader(env, fake, max_c=1000, inst=live.QQQ_CFD)
    assert t.start(hist, *live.session_times(DAY)) is None
    t.market(40, px, "entry")
    t.place_stop(fake.p, px)
    stp = fake.stops[-1]
    assert stp.qty == -40 and round(stp.price, 2) == stp.price
    assert (px - stp.price) * 40 == pytest.approx(0.03 * 5_000.0 - 1.0, abs=40 * 0.01 + 0.01)


def test_cfd_main_session_and_flatten(env, monkeypatch):
    monkeypatch.setenv("INTRADAY_INSTRUMENT", "QQQ_CFD")
    hist, px = history()
    b = FakeCFD(cash=5_000.0, price=px)
    rc, hb = run_main(env, monkeypatch, b, hist, trend_day(px, slope=4.0), sleep_min=5)
    assert rc == 0 and hb["status"] == "ok" and b.p == 0
    assert b.mkt and all(abs(q) <= 2 * 5_000 // 94 for q, *_ in b.mkt)   # default 2x: whole shares, flat at close
    assert max(abs(q) for q, *_ in b.mkt) > 5_000 // 94
    assert all(o.key == FakeCFD.key for o in b.all)


def test_flatten_only_cancels_cfd_orders(env, monkeypatch):
    monkeypatch.setenv("INTRADAY_ENABLED", "yes")
    monkeypatch.setenv("INTRADAY_INSTRUMENT", "QQQ_CFD")
    fake = FakeCFD(pos=12)
    stp = fake.stop(12, 90.0)
    at = pd.Timestamp(f"{DAY} 15:57", tz=ET)
    assert live.main(["--flatten-only"], broker=fake, now_fn=lambda: at) == 0
    assert fake.positions() == {} and stp.st == "Cancelled"
    hb = json.loads(State(str(env / "bot.db")).get_meta("last_run_intraday_flat"))
    assert "QQQ_CFD" in hb["message"]


# --- IB adapter with a fake ib_async: data from the Stock, orders to the CFD, filtering by CFD conId
class _Ev:
    def __iadd__(self, f):
        return self


class _C:
    def __init__(self, secType, conId, symbol="QQQ"):
        self.secType, self.symbol, self.conId, self.exchange = secType, symbol, conId, ""


class FakeIB:
    def __init__(self):
        self.errorEvent, self.disconnectedEvent = _Ev(), _Ev()
        self.hist_contract, self.placed, self.positions_, self.open_ = None, [], [], []

    def qualifyContracts(self, c):
        c.conId = {"CFD": 777, "STK": 320227571}[c.secType]
        return [c]

    def reqPnLSingle(self, *a): return None
    def reqPositions(self): return self.positions_
    def reqAllOpenOrders(self): return self.open_

    def reqHistoricalData(self, c, *a, **k):
        self.hist_contract = c
        return []

    def placeOrder(self, c, o):
        self.placed.append((c, o))
        return (c, o)


class FakeBase:
    def __init__(self, client_id=None):
        self.ib = FakeIB()

    def accounts(self): return ["DU1"]


def test_adapter_cfd_data_from_stock_orders_to_cfd(monkeypatch):
    from types import SimpleNamespace as NS
    from bot.live import broker as bmod
    monkeypatch.setattr(bmod, "IBBroker", FakeBase)
    monkeypatch.setattr(bmod, "ib_port", lambda: 4004)
    a = live.IBRunner(live.QQQ_CFD)
    assert a.key == 777 and a.contract.secType == "CFD"
    a.history_and_stream()
    assert a.ib.hist_contract.secType == "STK" and a.ib.hist_contract.symbol == "QQQ"
    a.market(10)
    a.stop(10, 95.5)
    assert [c.secType for c, _ in a.ib.placed] == ["CFD", "CFD"]
    a.ib.positions_ = [NS(contract=_C("CFD", 777), position=10), NS(contract=_C("STK", 320227571), position=5),
                       NS(contract=_C("CFD", 9), position=3)]
    assert a.positions() == {777: 10}                     # only the traded CFD conId
    order = lambda c, typ: NS(contract=c, order=NS(orderType=typ), orderStatus=NS(status="Submitted"))
    a.ib.open_ = [order(_C("CFD", 777), "STP"), order(_C("STK", 320227571), "MKT")]
    assert [s for _, s in a.open_orders()] == [True]
    # the flatten-only job (front=False) still qualifies the CFD to filter by conId, but requests no data
    f = live.IBRunner(live.QQQ_CFD, client_id=3, front=False)
    assert f.key == 777 and f.data_contract is None



# ------------------------------------------------------------------------- review round: CFD hardening
class ForeignCancelBroker(FakeCFD):
    """IB semantics for a non-placing client: cancel() of the runner's orders is never confirmed;
    global_cancel() cancels everything (any client)."""
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.cancel_delay, self.global_cancels = None, 0

    def global_cancel(self):
        self.global_cancels += 1
        for o in self.all:
            if o.st not in live.DONE:
                o.st = "Cancelled"


def _refuse_runner(fake):
    def connect(cid):
        if cid == 2:
            raise ConnectionError("clientId 2 already in use?")
        return fake
    return connect


def _flat_job(env, monkeypatch, connect, at="15:57", day=DAY):
    monkeypatch.setenv("INTRADAY_ENABLED", "yes")
    monkeypatch.setenv("INTRADAY_INSTRUMENT", "QQQ_CFD")
    clock = {"t": pd.Timestamp(f"{day} {at}", tz=ET)}
    sleeps = []

    def sleep(s):
        sleeps.append(s)
        clock["t"] += pd.Timedelta(seconds=s)
    rc = live.flatten_only(now_fn=lambda: clock["t"], connect=connect, sleep_fn=sleep)
    hb = json.loads(State(str(env / "bot.db")).get_meta("last_run_intraday_flat"))
    return rc, hb, sleeps, clock["t"]


def test_flatten_only_uses_runner_client_id_after_runner_leaves(env, monkeypatch):
    fake = FakeCFD(pos=12)
    stp = fake.stop(12, 90.0)
    ids = []

    def connect(cid):
        ids.append(cid)
        if len(ids) <= 3:
            raise ConnectionError("clientId 2 already in use?")
        return fake
    rc, hb, sleeps, _ = _flat_job(env, monkeypatch, connect)
    assert ids == [2, 2, 2, 2] and sleeps == [15, 15, 15]
    assert rc == 0 and fake.p == 0 and stp.st == "Cancelled" and hb["status"] == "ok"


def test_flatten_only_fallback_global_cancel_at_deadline(env, monkeypatch):
    fake = ForeignCancelBroker(pos=12)
    stp = fake.stop(12, 90.0)
    rc, hb, sleeps, end = _flat_job(env, monkeypatch, _refuse_runner(fake))
    assert end >= pd.Timestamp(f"{DAY} 15:59", tz=ET) and set(sleeps) == {15}
    assert fake.global_cancels == 1 and stp.st == "Cancelled" and fake.p == 0
    assert rc == 1 and hb["status"] == "error" and "reqGlobalCancel" in hb["message"]
    assert any("CRITICAL" in m and "daily bot" in m for m in SENT)
    # half-day: deadline 12:59
    fake2 = ForeignCancelBroker(pos=3)
    rc, _, _, end = _flat_job(env, monkeypatch, _refuse_runner(fake2), at="12:56", day="2025-11-28")
    assert pd.Timestamp("2025-11-28 12:59", tz=ET) <= end < pd.Timestamp("2025-11-28 13:00", tz=ET)
    assert fake2.p == 0 and fake2.global_cancels == 1


def test_flatten_only_no_close_while_stop_still_working(env, monkeypatch):
    fake = ForeignCancelBroker(pos=12)
    stp = fake.stop(12, 90.0)
    fake.global_cancel = lambda: None                 # global cancel not effective
    rc, hb, *_ = _flat_job(env, monkeypatch, _refuse_runner(fake))
    assert rc == 1 and fake.p == 12 and not fake.mkt and stp.st == "Submitted"
    assert "reverse position" in hb["message"]


def _cfd_trader(env):
    hist, px = history()
    fake = FakeCFD(cash=5_000.0, price=px)
    t = new_trader(env, fake, max_c=1000, inst=live.QQQ_CFD)
    assert t.start(hist, *live.session_times(DAY)) is None
    return t, fake, px


def test_rejected_disaster_stop_flattens_immediately(env):
    t, fake, px = _cfd_trader(env)

    def stop(pos, price):
        o = Order(-pos, "STP", fake.key, price)
        o.st = "Inactive"
        fake.all.append(o)
        return o
    fake.stop = stop
    fake.reject_reason = lambda h: "201 Order rejected"
    t.market(40, px, "entry")
    assert not t.place_stop(fake.p, px)
    assert fake.p == 0 and t.halted and t.hb["status"] == "error"
    assert any("CRITICAL" in m and "NOT working" in m and "201" in m for m in SENT)


def test_stop_without_working_order_flattens(env):
    t, fake, px = _cfd_trader(env)
    fake.open_orders = lambda: []                    # IB lost/never acknowledged the stop
    t.market(40, px, "entry")
    assert not t.place_stop(fake.p, px)
    assert fake.p == 0 and t.hb["status"] == "error"


def test_accepted_stop_is_ok(env):
    t, fake, px = _cfd_trader(env)
    t.market(40, px, "entry")
    assert t.place_stop(fake.p, px) and fake.p == 40 and t.hb["status"] == "ok"


def test_rejected_short_blocks_direction_alerts_once(env):
    t, fake, px = _cfd_trader(env)
    orig = fake.market

    def market(qty, key=None):
        if qty < 0 and fake.p == 0:                 # short CFD rejected: ib_async marks it Cancelled, 0 filled
            o = Order(qty, "MKT", fake.key)
            o.st = "Cancelled"
            fake.all.append(o)
            return o
        return orig(qty, key)
    fake.market = market
    fake.reject_reason = lambda h: "201 short not allowed"
    assert t.market(-10, px, "entry") == 0 and t.market(-10, px, "entry") == 0
    rej = [o for o in fake.all if o.kind == "MKT" and o.st == "Cancelled"]
    assert len(rej) == 1 and t.blocked == {-1}
    assert sum("REJECTED" in m for m in SENT) == 1 and "short not allowed" in t.hb["message"]
    assert t.market(10, px, "entry") == 10          # the other direction still works
    assert t.market(-10, px, "exit") == -10         # closing a long is never blocked


def test_cfd_defaults_leverage_and_cost_alert():
    assert live.QQQ_CFD.default_leverage == 2 and live.MNQ_FUT.default_leverage == 1
    assert live.QQQ_CFD.cost_alert_bp == 2.5 and live.MNQ_FUT.cost_alert_bp == 0.6


def test_commission_currency_converted_or_unknown():
    from types import SimpleNamespace as NS
    a = live.IBRunner.__new__(live.IBRunner)
    a.base = NS(fx=lambda c: {"GBP": 0.8}.get(c))   # 0.8 GBP per USD
    rep = lambda ccy: NS(fills=[NS(commissionReport=NS(execId="e1", commission=0.8, currency=ccy))])
    assert a.commission(rep("USD")) == pytest.approx(0.8)
    assert a.commission(rep("")) == pytest.approx(0.8)
    assert a.commission(rep("GBP")) == pytest.approx(1.0)
    assert a.commission(rep("CHF")) is None          # no rate -> unknown, excluded from the cost average
