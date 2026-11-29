import pandas as pd

from bot import ai
from bot.contracts import Position
from bot.live import guard
from tests.test_live import setup  # noqa: F401  (fixture)


def _frames(**closes):
    idx = pd.bdate_range("2026-01-01", periods=80)
    return {t: pd.DataFrame({"close": [c] * 80, "atr_pct": [0.02] * 80, "ema_slow": [c * 0.9] * 80}, index=idx)
            for t, c in closes.items()}


def _out(*ds):
    return ai.Decisions(market_view="x", decisions=[
        ai.Decision(ticker=t, action=a, conviction=c, stop_pct=s, thesis="because") for t, a, c, s in ds])


def test_model_cannot_exceed_risk_limits():
    """Absurd model output (conviction 99, 0.01 % stop) still yields a guard-clean, leverage-capped plan."""
    fr, eq = _frames(SPY=100.0, GLD=50.0, USO=20.0), 5_000.0
    plan = ai.to_plan(_out(("SPY", "buy", 99, 0.0001), ("GLD", "buy", 1, 0.0001), ("USO", "buy", 1, 0.0001),
                           ("NOPE", "buy", 1, 0.05)), fr, [], eq, fr["SPY"].index[-1])
    assert plan.entries and all(e.leverage <= 2 for e in plan.entries)
    assert sum(e.qty * e.limit_price for e in plan.entries) <= 2 * eq + 1e-6     # gross exposure cap
    for e in plan.entries:
        assert 0.02 - 1e-9 <= 1 - e.stop / e.limit_price <= 0.08 + 1e-9         # stop within 1..4 ATR
        assert e.qty * e.limit_price * (1 - e.stop / e.limit_price) <= 0.01 * eq + 1e-6   # <=1 % equity at risk
    checked, violations = guard.check_orders(plan, eq)
    assert not violations and len(checked.entries) == len(plan.entries)


def test_low_conviction_held_and_position_limit_are_vetoed(monkeypatch):
    monkeypatch.setenv("AI_MAX_POSITIONS", "1")
    fr = _frames(SPY=100.0, GLD=50.0, USO=20.0)
    pos = [Position("USO", 10, 20.0, fr["USO"].index[-5], 18.0, float("inf"))]
    plan = ai.to_plan(_out(("SPY", "buy", 0.3, 0.03), ("GLD", "buy", 0.9, 0.03), ("USO", "buy", 0.9, 0.03)),
                      fr, pos, 5_000.0, fr["SPY"].index[-1])
    assert not plan.entries and set(plan.vetoes) == {"SPY", "GLD", "USO"}


def test_close_and_stop_only_ratchets_up():
    fr = _frames(SPY=100.0, GLD=50.0)
    pos = [Position("SPY", 5, 90.0, fr["SPY"].index[-5], 95.0, float("inf")),
           Position("GLD", 5, 45.0, fr["GLD"].index[-5], 49.9, float("inf"))]
    plan = ai.to_plan(_out(("SPY", "hold", 0.5, 0.03), ("GLD", "hold", 0.5, 0.03)), fr, pos, 5_000.0,
                      fr["SPY"].index[-1])
    assert [(u.ticker, u.stop) for u in plan.updates] == [("SPY", 97.0)]         # GLD 48.5 < 49.9: not lowered
    plan = ai.to_plan(_out(("SPY", "close", 0.9, 0)), fr, pos, 5_000.0, fr["SPY"].index[-1])
    assert [(e.ticker, e.qty) for e in plan.exits] == [("SPY", 5)]


def test_api_failure_gives_empty_plan():
    import anthropic

    class Boom:
        class beta:
            class messages:
                @staticmethod
                def parse(**kw):
                    raise anthropic.APIConnectionError(request=None)

    fr = _frames(SPY=100.0)
    plan, audit = ai.plan_day(fr, fr["SPY"].index[-1], [], 5_000.0, 5_000.0, client=Boom, news={})
    assert plan.mode == "ai-failed" and not (plan.entries or plan.exits or plan.updates) and "error" in audit


def test_refusal_or_truncation_gives_empty_plan():
    class Resp:
        model, stop_reason, parsed_output = "m", "refusal", None

        class usage:
            input_tokens = output_tokens = 1

    class C:
        class beta:
            class messages:
                parse = staticmethod(lambda **kw: Resp)

    fr = _frames(SPY=100.0)
    plan, audit = ai.plan_day(fr, fr["SPY"].index[-1], [], 5_000.0, 5_000.0, client=C, news={})
    assert plan.mode == "ai-failed" and "refusal" in audit["error"]


def test_runner_ai_end_to_end(setup, monkeypatch):
    """--strategy ai: model decisions go through the same guard/broker path; audit lands in meta.ai_last."""
    import json
    import sqlite3
    from bot.live import runner
    db, broker = setup
    monkeypatch.setattr(runner.data, "load_prices", lambda tickers, start, *a, **k: {
        t: pd.DataFrame({"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1e6, "atr_pct": 0.02},
                        index=pd.bdate_range("2026-01-01", periods=5)) for t in tickers})
    monkeypatch.setattr(ai, "fetch_news", lambda frames: {})
    monkeypatch.setattr(ai, "ask", lambda snap, client=None: (
        _out(("SPY", "buy", 0.8, 0.03), ("GLD", "close", 0.9, 0)), {"model": "fake", "decisions": []}))
    assert runner.main(["--execute", "--db", db, "--strategy", "ai"], broker=broker) == 0
    assert ("sell_market", "GLD", 5) in broker.calls
    buys = [c for c in broker.calls if c[0] == "buy_limit"]
    assert len(buys) == 1 and buys[0][1] == "SPY" and buys[0][2] * buys[0][3] <= 2 * 9_800
    assert json.loads(sqlite3.connect(db).execute("SELECT value FROM meta WHERE key='ai_last'").fetchone()[0])["model"] == "fake"


def test_runner_ai_multi_day_lifecycle(setup, monkeypatch):
    """Day 1 buy -> day 2 fill adopted + stop ratcheted -> day 3 AI closes. Same DB and broker throughout."""
    import sqlite3
    from bot.live import runner
    db, broker = setup
    broker.prices["SPY"] = 100.0   # fake broker marks SPY at the frame close
    monkeypatch.setattr(ai, "fetch_news", lambda frames: {})
    script = {"2026-01-05": [("SPY", "buy", 0.8, 0.03)], "2026-01-06": [("SPY", "hold", 0.6, 0.01)],
              "2026-01-07": [("SPY", "close", 0.9, 0)]}
    seen = []

    def fake_ask(snap, client=None):
        day = sorted(script)[len(seen)]
        seen.append(set(snap["assets"]))
        return _out(*script[day]), {"model": "fake"}

    monkeypatch.setattr(ai, "ask", fake_ask)
    for day in script:
        monkeypatch.setattr(runner, "_now", lambda d=day: pd.Timestamp(d + " 17:00", tz="America/New_York"))
        assert runner.main(["--execute", "--db", db, "--strategy", "ai"], broker=broker) == 0, day
        if day == "2026-01-05":
            qty, stop0 = broker.pos["SPY"], broker.stops["SPY"][1]
            assert qty > 0 and stop0 < 100
        if day == "2026-01-06":
            assert broker.stops["SPY"][1] > stop0                 # trailing stop moved up
    assert not broker.positions().get("SPY") and "SPY" not in broker.stops
    con = sqlite3.connect(db)
    assert "SPY" not in dict(con.execute("SELECT ticker, qty FROM positions"))
    assert {"entry", "update", "exit"} <= {a for (a,) in con.execute("SELECT action FROM decisions WHERE ticker='SPY'")}


def test_runner_ai_only_sees_tradable_ucits(setup, monkeypatch):
    from bot.live import runner
    db, broker = setup
    monkeypatch.setenv("IB_UNIVERSE", "ucits")
    monkeypatch.setattr(runner.config, "TICKERS", ["SPY", "GLD", "XLK", "BTC-USD", "UNG"])
    monkeypatch.setattr(ai, "fetch_news", lambda frames: {})
    seen = {}
    monkeypatch.setattr(ai, "ask", lambda snap, client=None: (seen.update(snap["assets"]) or _out(), {"model": "fake"}))
    assert runner.main(["--dry-run", "--db", db, "--strategy", "ai"], broker=broker) == 0
    assert set(seen) == {"SPY", "GLD", "XLK"}
