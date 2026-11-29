"""Ops safety: NYSE calendar, refusals with heartbeat, PAUSE, healthcheck, watchdog."""
import json
import sqlite3
import pandas as pd
import pytest
from bot.live import runner, watchdog
from bot.live.state import State
from test_live import setup, ex, last_run  # noqa: F401  (fixture re-export)


def ny(s):
    return pd.Timestamp(s, tz="America/New_York")


def test_nyse_holidays():
    assert not runner.is_session("2026-04-03")                       # Good Friday: NYSE closed
    assert runner.expected_session(ny("2026-04-03 17:00")) is None
    assert runner.next_session("2026-04-02") == pd.Timestamp("2026-04-06")
    assert runner.is_session("2026-10-12")                           # Columbus Day: NYSE open
    assert runner.expected_session(ny("2026-10-12 17:00")) == pd.Timestamp("2026-10-12")
    assert runner.next_session("2026-10-09") == pd.Timestamp("2026-10-12")
    assert runner.last_completed_session(ny("2026-04-04 12:00")) == pd.Timestamp("2026-04-02")
    assert runner.last_completed_session(ny("2026-10-13 10:00")) == pd.Timestamp("2026-10-12")


@pytest.fixture
def notes(monkeypatch):
    out = []
    monkeypatch.setattr(runner, "notify", out.append)
    monkeypatch.setattr(watchdog, "notify", out.append)
    return out


@pytest.mark.parametrize("env,argv", [
    ({"BOT_MODE": "live"}, []),
    ({"BOT_STRATEGY": "nope"}, []),
    ({}, ["--bogus"]),
    ({"BOT_MODE": "execute", "IB_PORT": "4003"}, []),                          # live port, not allowed
    ({"BOT_MODE": "execute", "TRADING_MODE": "live", "IB_PORT": "4004"}, []),  # live gateway, paper port
])
def test_refusals_write_heartbeat_and_notify(setup, monkeypatch, notes, env, argv):
    db, broker = setup
    monkeypatch.setenv("BOT_DB", db)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert runner.main(argv, broker=broker) == 4
    assert broker.calls == []
    hb = last_run(db)
    assert hb["status"] == "error" and hb["message"].startswith("refused") and notes and "STOP" in notes[0]


def test_allow_live_env(setup, monkeypatch, notes):
    db, broker = setup
    monkeypatch.setenv("IB_PORT", "4003")
    monkeypatch.setenv("TRADING_MODE", "live")
    monkeypatch.setenv("BOT_ALLOW_LIVE", "yes")
    broker.accts = ["U1234567"]
    assert ex(db, broker) == 0 and last_run(db)["status"] == "ok"


def test_pause_skips_entries_keeps_exits(setup, monkeypatch, tmp_path):
    db, broker = setup
    monkeypatch.setenv("BOT_PAUSE_FILE", str(tmp_path / "PAUSE"))
    (tmp_path / "PAUSE").write_text("")
    assert ex(db, broker) == 0
    assert not any(c[0] == "buy_limit" for c in broker.calls)
    assert ("sell_market", "GLD", 5) in broker.calls and ("set_stop", "XLK", 3, 97.0) in broker.calls
    assert "PAUSED" in last_run(db)["message"] and broker.positions()   # not flattened


def test_healthcheck_ping(setup, monkeypatch):
    db, broker = setup
    hits = []
    monkeypatch.setenv("HEALTHCHECK_URL", "https://hc.example/ping")

    def fake(url, timeout):
        hits.append(url)
        raise OSError("down")   # must not break the run
    monkeypatch.setattr(runner.urllib.request, "urlopen", fake)
    assert ex(db, broker) == 0 and hits == ["https://hc.example/ping"]
    broker.pos["XLK"] = 99
    State(db).set_meta("last_processed", "")
    assert ex(db, broker) == 3 and len(hits) == 1   # no ping on failure


def _hb(db, date, status="ok"):
    State(db).set_meta("last_run", json.dumps({"date": date, "status": status}))


def test_watchdog(tmp_path, monkeypatch, notes):
    db = str(tmp_path / "bot.db")
    tue = ny("2026-04-07 18:30")
    assert "no run" in watchdog.check(db, tue)
    _hb(db, "2026-04-07")
    assert watchdog.check(db, tue) is None
    _hb(db, "2026-04-06")
    assert "older" in watchdog.check(db, tue)
    _hb(db, "2026-04-07", "stale")
    assert "stale" in watchdog.check(db, tue)
    _hb(db, "2026-04-02")
    assert watchdog.check(db, ny("2026-04-03 18:30")) is None     # Good Friday: Thursday's run is enough
    monkeypatch.setattr(watchdog, "_now", lambda: tue)
    assert watchdog.main(["--db", db]) == 1 and "WATCHDOG" in notes[-1]
    _hb(db, "2026-04-07")
    assert watchdog.main(["--db", db]) == 0
    assert sqlite3.connect(db).execute("SELECT COUNT(*) FROM meta").fetchone()[0] == 1
