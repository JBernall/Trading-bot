import json
import sqlite3
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from bot.contracts import SCHEMA

APP = str(Path(__file__).resolve().parents[1] / "bot" / "dashboard.py")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("BOT_DB", str(tmp_path / "bot.db"))
    monkeypatch.setenv("BOT_KILL_FILE", str(tmp_path / "KILL"))
    monkeypatch.setenv("BOT_RESULTS", str(tmp_path / "results"))
    return tmp_path


def run():
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    return at


def test_empty(env):
    run()


def test_with_db(env):
    con = sqlite3.connect(env / "bot.db")
    con.executescript(SCHEMA + "CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);")
    con.execute("INSERT INTO meta VALUES('last_run', ?)", (json.dumps(
        {"ts": "2026-11-27T22:00:00", "status": "ok", "mode": "dry-run", "equity": 10500, "strategy": "x"}),))
    con.execute("INSERT INTO positions VALUES('AAPL', 10, 100, '2026-11-01', 90, 120, 0, 1)")
    con.executemany("INSERT INTO equity VALUES(?,?,?)", [("2026-11-26", 10000, 0), ("2026-11-27", 10500, 0)])
    con.execute("INSERT INTO decisions(date,ticker,action,detail) VALUES('2026-11-27','AAPL','buy','signal')")
    con.execute("INSERT INTO events(ts,level,message) VALUES('2026-11-27T22:00','info','run ok')")
    con.commit()
    con.close()
    labels = [m.label for m in run().metric]
    assert "Capital" in labels and "Posiciones abiertas" in labels


def test_kill_badge(env):
    (env / "KILL").write_text("x")
    assert any("Parado" in e.value for e in run().error)


def test_stop_and_resume(env):
    at = run()
    at.checkbox(key="ok_stop").check().run()
    at.button(key="stop").click().run()
    assert (env / "KILL").exists()
    at.checkbox(key="ok_resume").check().run()
    at.button(key="resume").click().run()
    assert not (env / "KILL").exists()


def test_positions_use_last_prices(tmp_path, monkeypatch):
    import json, sqlite3
    from streamlit.testing.v1 import AppTest
    from bot.contracts import SCHEMA
    db = tmp_path / "bot.db"
    con = sqlite3.connect(db)
    con.executescript(SCHEMA)
    con.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    con.execute("INSERT INTO positions VALUES ('GLD', 10, 100, '2026-11-20', 95, 1e309, 0, 1)")
    con.execute("INSERT INTO meta VALUES ('last_prices', ?)", (json.dumps({"date": "2026-11-27", "prices": {"GLD": 110.0}}),))
    con.commit(); con.close()
    monkeypatch.setenv("BOT_DB", str(db)); monkeypatch.setenv("BOT_KILL_FILE", str(tmp_path / "KILL"))
    monkeypatch.setenv("BOT_RESULTS", str(tmp_path))
    at = AppTest.from_file("bot/dashboard.py", default_timeout=30).run()
    pos = [d.value for d in at.dataframe if "ticker" in d.value.columns][0]
    assert pos["P&L %"].iloc[0] == 10.0
