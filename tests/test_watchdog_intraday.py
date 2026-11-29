import json

import pandas as pd
import pytest

from bot.live import watchdog
from bot.live.state import State

AFTER = pd.Timestamp("2026-11-27 16:20", tz="America/New_York")  # Friday, NYSE (half-day) session


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("INTRADAY_ENABLED", "yes")
    return str(tmp_path / "bot.db")


def put(db, hb=None, costs=None):
    st = State(db)
    if hb:
        st.set_meta("last_run_intraday", json.dumps({"status": "ok", "message": "", **hb}))
    if costs:
        st.set_meta("intraday_costs", json.dumps(costs))


def test_missing_run(db):
    assert "no intraday run" in watchdog.check_intraday(db, AFTER)


def test_stale_run(db):
    put(db, {"date": "2026-11-26"})
    assert "not today" in watchdog.check_intraday(db, AFTER)


def test_error_status(db):
    put(db, {"date": "2026-11-27", "status": "error", "message": "boom"})
    assert "error: boom" in watchdog.check_intraday(db, AFTER)


def test_healthy_and_before_cutoff(db):
    put(db, {"date": "2026-11-27", "status": "nothing"}, [{"date": "2026-11-27", "bp": 0.3, "n": 2}])
    assert watchdog.check_intraday(db, AFTER) is None
    assert watchdog.check_intraday(db + "x", AFTER.replace(hour=15)) is None


def test_weekend_no_heartbeat_needed(db):
    assert watchdog.check_intraday(db, pd.Timestamp("2026-11-28 17:00", tz="America/New_York")) is None


def test_high_cost(db):
    put(db, {"date": "2026-11-27"}, [{"date": "2026-11-27", "bp": 0.8, "n": 3}])
    assert "avg cost 0.80" in watchdog.check_intraday(db, AFTER)


def test_disabled_silent(db, monkeypatch):
    monkeypatch.setenv("INTRADAY_ENABLED", "no")
    assert watchdog.check_intraday(db, AFTER) is None


def test_main_alerts(db, monkeypatch):
    sent = []
    monkeypatch.setattr(watchdog, "notify", sent.append)
    monkeypatch.setattr(watchdog, "check_intraday", lambda d: "x")
    assert watchdog.main(["--db", db, "--intraday"]) == 1 and sent == ["WATCHDOG: x"]
