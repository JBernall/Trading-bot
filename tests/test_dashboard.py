import json
import sqlite3
from pathlib import Path

import pandas as pd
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


# ---------------- Intradía (MNQ) ----------------
def _db(env, hb=None, costs=None, orders=False):
    con = sqlite3.connect(env / "bot.db")
    con.executescript(SCHEMA + "CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);")
    if hb is not None:
        con.execute("INSERT INTO meta VALUES('last_run_intraday', ?)", (json.dumps(
            {"ts": "2026-11-27T21:00:00+00:00", "date": "2026-11-27", "trades": 0, "pnl": 0.0, "contracts": 0,
             "message": "", **hb}),))
    if costs is not None:
        con.execute("INSERT INTO meta VALUES('intraday_costs', ?)", (json.dumps(costs),))
    if orders:
        for side, px, exp in (("BUY", 21000.5, 21000.0), ("SELL", 21010.0, 21010.25)):
            con.execute("INSERT INTO orders(ts,ticker,side,qty,kind,price,status) VALUES('2026-11-27T15:00',"
                        "'MNQ',?,1,'MKT',?,'filled')", (side, px))
            con.execute("INSERT INTO decisions(date,ticker,action,detail) VALUES('2026-11-27','MNQ','entry',?)",
                        (f"{side} 1 expected={exp:.2f} fill={px:.2f} comm=0.62 cost=0.40bp",))
    con.commit()
    con.close()


def texts(at):
    return " ".join(e.value for kind in (at.success, at.info, at.warning, at.error) for e in kind)


def test_intraday_empty(env):
    at = run()
    assert any(h.value == "Intradía (MNQ)" for h in at.header)
    assert "Sin ejecuciones intradía" in texts(at)
    assert "ambas" in " ".join(c.value for c in at.sidebar.caption)


@pytest.mark.parametrize("hb,want", [
    ({"status": "ok", "trades": 2}, "🟢 Operó"),
    ({"status": "ok"}, "🟡 Sin señal"),
    ({"status": "nothing", "message": "not a NYSE session"}, "🟡 Sin señal"),
    ({"status": "disabled"}, "⚪ Desactivado"),
    ({"status": "error", "message": "connect failed"}, "⚠️ Error"),
    ({"status": "nothing", "message": "capital insuficiente (equity 500)"}, "💤 Capital insuficiente"),
])
def test_intraday_badges(env, hb, want):
    _db(env, hb)
    assert want in texts(run())


def test_intraday_populated(env):
    _db(env, {"status": "ok", "trades": 2, "pnl": 19.0, "contracts": 1},
        [{"date": "2026-11-27", "bp": 0.4, "n": 2}], orders=True)
    at = run()
    m = {x.label: x.value for x in at.metric}
    assert m["P&L intradía (última sesión)"] == "+19 $" and m["Contratos"] == "1"
    assert any("Coste medio" in e.value for e in at.success)
    v = at.dataframe[-1].value
    df = getattr(v, "data", v)
    assert {"esperado", "ejecutado", "coste_bp"} <= set(df.columns) and len(df) == 2


def test_intraday_cost_over_limit(env):
    _db(env, {"status": "ok"}, [{"date": "2026-11-27", "bp": 0.9, "n": 4}])
    assert any("Coste medio" in e.value for e in run().error)


def test_passive_view(env, monkeypatch):
    monkeypatch.delenv("PASSIVE_WEIGHTS", raising=False)
    con = sqlite3.connect(env / "bot.db")
    con.executescript(SCHEMA + "CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);")
    now = pd.Timestamp.now().isoformat(timespec="seconds")
    con.execute("INSERT INTO meta VALUES('last_run', ?)", (json.dumps(
        {"ts": now, "date": now[:10], "orders": 0, "status": "ok", "mode": "execute", "equity": 5000,
         "strategy": "passive"}),))
    con.execute("INSERT INTO positions VALUES('SPY', 3, 100, '2026-11-01', 0, 0, 0, 1)")
    con.execute("INSERT INTO equity VALUES('2026-11-27', 5000, 0)")
    con.execute("INSERT INTO meta VALUES('passive_state', ?)", (json.dumps(
        {"date": "2026-11-27", "equity_usd": 5000, "cash_usd": 2600, "pending_buys": True, "drift": 0.4,
         "holdings": {"VUAA": {"proxy": "SPY", "shares": 3, "value_usd": 2400.0},
                      "VDTY": {"proxy": "IEF", "shares": 0, "value_usd": 0.0}},
         "targets": {"VUAA": 0.6, "VDTY": 0.4}, "weights": {"VUAA": 0.48, "VDTY": 0.0}}),))
    con.commit()
    con.close()
    at = run()
    assert any("Pasiva" in e.value for e in at.success)
    assert any(h.value.startswith("Cartera pasiva") for h in at.subheader)
    assert not any("límite" in m.label for m in at.metric)
    df = at.dataframe[0].value
    df = getattr(df, "data", df)
    assert {"objetivo %", "actual %", "desvío %"} <= set(df.columns)
    assert list(df.instrumento) == ["VUAA", "VDTY"] and list(df["actual %"]) == [48.0, 0.0]
