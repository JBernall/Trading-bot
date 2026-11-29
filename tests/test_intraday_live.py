"""bot.intraday.live without IB/network: fake broker + fake clock."""
import json
import numpy as np
import pandas as pd
import pytest

from bot.intraday import live
from bot.intraday.backtest import Costs, NoiseArea, Params, run_backtest
from bot.live.state import State

ZERO = Costs(commission_per_share=0.0, slip_bps=0.0)
DAY = "2025-02-03"   # Monday, regular session


def make_day(date, closes, opens):
    t0 = pd.Timestamp(f"{date} 09:30", tz="America/New_York")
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


def trend_day(px, slope=4.0):
    c = px + np.r_[0.2, np.linspace(0.3, slope, 77)]
    return make_day(DAY, c, np.r_[px, c[:-1]])


class FakeBroker:
    def __init__(self, cash=100_000.0, pos=0, accounts=("DU123",), price=100.0):
        self.cash, self.pos, self.price, self.accts = cash, pos, price, list(accounts)
        self.orders, self.stops, self.cancels, self.fill_at = [], [], 0, None

    def accounts(self): return self.accts
    def equity(self): return self.cash + self.pos * live.MULT * self.price
    def position(self): return self.pos

    def market(self, qty):
        px = self.fill_at or self.price
        self.orders.append((qty, px))
        self.cash -= qty * live.MULT * px
        self.pos += qty
        return px, 0.62 * abs(qty)

    def set_stop(self, pos, price): self.stops.append((pos, price))
    def cancel_stops(self): self.cancels += 1
    def disconnect(self): pass


@pytest.fixture
def env(tmp_path, monkeypatch):
    for k in ("BOT_ALLOW_LIVE", "TRADING_MODE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("BOT_KILL_FILE", str(tmp_path / "KILL"))
    monkeypatch.setenv("BOT_PAUSE_FILE", str(tmp_path / "PAUSE"))
    monkeypatch.setenv("BOT_DB", str(tmp_path / "bot.db"))
    return tmp_path


def simulate(trader, fake, day, stop_after=None):
    """Drive run_session over `day` with a fake clock; fills at the open of the bar after the decision."""
    o, c = live.session_times(day.index[0].date())
    hist_end = day.index[0]
    clock = {"t": o}
    feed_df = day

    def feed():
        done = feed_df[feed_df.index + pd.Timedelta(minutes=5) <= clock["t"]]
        if len(done):
            fake.price = float(done["close"].iloc[-1])
            nxt = feed_df[feed_df.index >= clock["t"]]
            fake.fill_at = float(nxt["open"].iloc[0]) if len(nxt) else None
        return feed_df

    def sleep(_):
        clock["t"] += pd.Timedelta(minutes=5)
        if stop_after and clock["t"] >= stop_after[0]:
            stop_after[1]()

    live.run_session(trader, feed, lambda: clock["t"], sleep, o, c)
    return hist_end


def test_parity_with_backtest(env):
    hist, px = history()
    day = trend_day(px)
    _, tr = run_backtest(pd.concat(hist + [day]), NoiseArea(),
                         Params(leverage_cap=1, multiplier=2, integer=True, initial_equity=1e6), ZERO)
    bt = tr[tr.session == day["session"].iloc[0]]
    fake = FakeBroker(cash=1e6)
    t = live.Trader(fake, State(str(env / "bot.db")), leverage_cap=1, max_contracts=10_000)
    assert t.start(hist, *live.session_times(DAY)) is None
    simulate(t, fake, day)
    assert len(bt) == 1 and bt.iloc[0].side == 1
    entry_qty, entry_px = fake.orders[0]
    assert np.sign(entry_qty) == bt.iloc[0].side
    assert entry_px == pytest.approx(bt.iloc[0].entry)            # same bar (next open after the same check)
    assert entry_qty == pytest.approx(bt.iloc[0].qty, rel=0.01)   # live sizes on decision close, bt on fill
    assert fake.pos == 0 and fake.orders[-1][0] == -entry_qty      # flat at close
    # protective stop = backtest trailing level max(upper, VWAP)
    strat = NoiseArea()
    strat.start_day(hist, *live.session_times(DAY))
    assert fake.stops and all(p > 0 for p, _ in fake.stops)
    bars = day.iloc[:6]
    up, lo = strat.bands(bars)
    tp = (bars.high + bars.low + bars.close) / 3
    exp = max(up, float((tp * bars.volume).sum() / bars.volume.sum()))
    assert live.trail_level(strat, bars, 1) == pytest.approx(np.floor(exp / 0.25) * 0.25)


def test_to_days_filters_session_and_adds_columns():
    hist, _ = history(2)
    bars = pd.concat(hist)[["open", "high", "low", "close", "volume"]]
    extra = bars.iloc[[-1]].set_axis([bars.index[-1] + pd.Timedelta(minutes=10)])   # 16:00 bar: outside RTH
    days = live.to_days(pd.concat([bars, extra]).tz_convert("UTC"))
    assert len(days) == 2 and len(days[-1]) == 78
    assert days[0]["session_open"].iloc[0] == hist[0]["session_open"].iloc[0]


def test_target_contracts_and_front_month():
    assert live.target_contracts(50_000, 1, 20_000, 1) == 1
    assert live.target_contracts(39_999, 1, 20_000, 5) == 0
    assert live.target_contracts(200_000, 1, 20_000, 5) == 5
    assert live.target_contracts(200_000, 1, 20_000, 3) == 3
    assert live.front_month(["20250321", "20250620"], "2025-03-17") == "20250620"
    assert live.front_month(["20250321", "20250620"], "2025-03-10") == "20250321"


def test_insufficient_capital(env):
    hist, _ = history()
    fake = FakeBroker(cash=100.0)
    t = live.Trader(fake, State(str(env / "bot.db")))
    assert "capital insuficiente" in t.start(hist, *live.session_times(DAY))
    assert fake.orders == []


def test_refuses_non_du(env, monkeypatch):
    hist, _ = history()
    fake = FakeBroker(accounts=["U999"])
    t = live.Trader(fake, State(str(env / "bot.db")))
    assert t.start(hist, *live.session_times(DAY)).startswith("refused")
    monkeypatch.setenv("TRADING_MODE", "live")
    monkeypatch.setenv("BOT_ALLOW_LIVE", "yes")
    assert live.allowed_accounts(["U999"])


def test_position_at_start_is_flattened(env):
    hist, _ = history()
    fake = FakeBroker(pos=2)
    t = live.Trader(fake, State(str(env / "bot.db")))
    t.start(hist, *live.session_times(DAY))
    assert fake.pos == 0 and fake.orders[0][0] == -2


def test_flatten_at_1555_and_heartbeat(env, monkeypatch):
    hist, px = history()
    day = trend_day(px)
    fake = FakeBroker(cash=1e6)
    times = []
    clock = {"t": pd.Timestamp(f"{DAY} 09:25", tz="America/New_York")}
    full = pd.concat(hist + [day])[["open", "high", "low", "close", "volume"]]

    class B(FakeBroker):
        def history_and_stream(self): return self.frame()
        def frame(self):
            done = full[full.index + pd.Timedelta(minutes=5) <= clock["t"]]
            self.price = float(done["close"].iloc[-1])
            return full

        def market(self, qty):
            times.append(clock["t"])
            return super().market(qty)

    b = B(cash=1e6)
    monkeypatch.setenv("INTRADAY_ENABLED", "yes")
    monkeypatch.setenv("INTRADAY_MAX_CONTRACTS", "10000")

    def sleep(_): clock["t"] += pd.Timedelta(minutes=1)
    assert live.main(broker=b, now_fn=lambda: clock["t"], sleep_fn=sleep) == 0
    assert b.pos == 0 and times[-1] == pd.Timestamp(f"{DAY} 15:55", tz="America/New_York")
    hb = json.loads(State(str(env / "bot.db")).get_meta("last_run_intraday"))
    assert hb["status"] == "ok" and hb["trades"] == 2 and hb["contracts"] == 0
    assert json.loads(State(str(env / "bot.db")).get_meta("intraday_costs"))[0]["n"] == 2


def test_disabled_and_non_session(env, monkeypatch):
    monkeypatch.delenv("INTRADAY_ENABLED", raising=False)
    assert live.main(broker=FakeBroker()) == 0
    st = State(str(env / "bot.db"))
    assert json.loads(st.get_meta("last_run_intraday"))["status"] == "disabled"
    monkeypatch.setenv("INTRADAY_ENABLED", "yes")
    sat = pd.Timestamp("2025-02-01 09:25", tz="America/New_York")
    assert live.main(broker=FakeBroker(), now_fn=lambda: sat) == 0
    assert json.loads(st.get_meta("last_run_intraday"))["status"] == "nothing"


def test_half_day_close():
    o, c = live.session_times("2025-11-28")
    assert c.hour == 13


def test_kill_flattens_and_stops(env):
    hist, px = history()
    day = trend_day(px)
    fake = FakeBroker(cash=1e6)
    t = live.Trader(fake, State(str(env / "bot.db")), max_contracts=10_000)
    t.start(hist, *live.session_times(DAY))
    kill_at = pd.Timestamp(f"{DAY} 11:00", tz="America/New_York")
    simulate(t, fake, day, stop_after=(kill_at, lambda: (env / "KILL").write_text("x")))
    assert t.hb["status"] == "kill" and fake.pos == 0
    assert len(fake.orders) == 2          # entry then kill flatten, no eod order


def test_pause_blocks_entries(env):
    hist, px = history()
    (env / "PAUSE").write_text("x")
    fake = FakeBroker(cash=1e6)
    t = live.Trader(fake, State(str(env / "bot.db")), max_contracts=10_000)
    t.start(hist, *live.session_times(DAY))
    simulate(t, fake, trend_day(px))
    assert fake.orders == []


def test_daily_loss_limit(env):
    hist, px = history()
    day = trend_day(px, slope=4.0)
    fake = FakeBroker(cash=1e6)
    t = live.Trader(fake, State(str(env / "bot.db")), max_contracts=10_000)
    t.start(hist, *live.session_times(DAY))
    crash = pd.Timestamp(f"{DAY} 12:00", tz="America/New_York")

    def crash_fn():
        fake.cash -= 0.05 * 1e6          # mark-to-market loss of 5 %
    simulate(t, fake, day, stop_after=(crash, crash_fn))
    assert t.halted and fake.pos == 0
    assert len(fake.orders) == 2


def test_cost_bp_and_alert(env, monkeypatch):
    sent = []
    monkeypatch.setattr(live, "notify", sent.append)
    assert live.cost_bp(1, 20_000, 20_001, 0.0, 1) == pytest.approx(0.5)
    assert live.cost_bp(-1, 20_000, 20_001, 0.0, 1) == pytest.approx(-0.5)
    st = State(str(env / "bot.db"))
    st.set_meta("intraday_costs", json.dumps([{"date": f"d{i}", "bp": 0.9, "n": 2} for i in range(25)]))
    t = live.Trader(FakeBroker(), st)
    t.day = pd.Timestamp(DAY).date()
    assert t.record_costs() == pytest.approx(0.9)
    assert any("COST ALERT" in m for m in sent)
