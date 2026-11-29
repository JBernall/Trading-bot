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
    monkeypatch.setenv("BOT_PAUSE_FILE", str(tmp_path / "PAUSE"))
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
        {"ts": "2026-11-27T22:00:00", "date": "2026-11-27", "orders": 3, "status": "ok", "mode": "dry-run", "equity": 10500, "strategy": "x"}),))
    con.execute("INSERT INTO positions VALUES('AAPL', 10, 100, '2026-11-01', 90, 120, 0, 1)")
    con.executemany("INSERT INTO equity VALUES(?,?,?)", [("2026-11-26", 10000, 0), ("2026-11-27", 10500, 0)])
    con.execute("INSERT INTO decisions(date,ticker,action,detail) VALUES('2026-11-27','AAPL','buy','signal')")
    con.execute("INSERT INTO events(ts,level,message) VALUES('2026-11-27T22:00','info','run ok')")
    con.commit()
    con.close()
    metrics = {m.label: m.value for m in run().metric}
    assert "Capital" in metrics and "Posiciones abiertas" in metrics
    last = metrics["Última ejecución"]
    assert last.startswith("hace ") and last.endswith(" · 2026-11-27 · 3 órdenes")


def test_kill_badge(env):
    (env / "KILL").write_text("x")
    assert any("Parado" in e.value for e in run().error)


def test_pause_badge(env):
    (env / "PAUSE").write_text("x")
    assert any("Pausado" in e.value for e in run().warning)


def test_pause_kill_and_resume(env):
    at = run()
    at.checkbox(key="ok_pause").check().run()
    at.button(key="pause").click().run()
    assert (env / "PAUSE").exists() and not (env / "KILL").exists()
    at.checkbox(key="ok_kill").check().run()
    at.button(key="kill").click().run()
    assert (env / "KILL").exists()
    at.checkbox(key="ok_resume").check().run()
    at.button(key="resume").click().run()
    assert not (env / "KILL").exists() and not (env / "PAUSE").exists()
