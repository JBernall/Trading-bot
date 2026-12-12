import json
import sqlite3

import pandas as pd
import pytest

from bot import analyst as an
from bot import collateral as co

D = "2026-12-07"   # Monday: after-hours of this day -> event date 2026-12-08
UTC = lambda hhmm, d=D: pd.Timestamp(f"{d} {hhmm}", tz="America/New_York").tz_convert("UTC")
CLOSE = UTC("16:00")
NOW = UTC("16:40")   # live: with 15 min delay the cutoff is 16:25 NY, bars up to 16:24 are usable


def frame(prices):
    """{hhmm: price} -> 1-min DataFrame (open=close=price)."""
    return pd.DataFrame({k: list(prices.values()) for k in ("open", "high", "low", "close")} | {"volume": 100},
                        index=pd.DatetimeIndex([UTC(h) for h in prices]))


def run(start, n, px):
    h = pd.Timestamp(f"{D} {start}")
    return {f"{(h + pd.Timedelta(minutes=i)):%H:%M}": px for i in range(n)}


def world():
    ref = {"15:59": 100.0}
    return {
        "SPY": frame(ref | run("16:01", 24, 100.0)),
        "L1": frame(ref | run("16:10", 11, 106.0)),            # +6%, 11 bars, last 16:20
        "L2": frame(ref | run("16:20", 4, 107.0)),             # +7% but only 4 bars
        "L3": frame(ref | run("16:10", 8, 103.9)),             # 5+ bars but 3.9%
        "P1": frame(ref | {"16:05": 101.0, "16:22": 90.0}),    # 16:22 is after asof
        "P2": frame(ref),                                      # never traded after the close
        "P4": frame(ref | {"16:15": 99.0}),
    }


def fake_get_bars(w):
    def f(symbols, start, end):
        return {s: w[s][(w[s].index >= start) & (w[s].index < end)] for s in symbols if s in w}
    return f


@pytest.fixture
def env(tmp_path, monkeypatch):
    w = world()
    pe = pd.DataFrame([("L1", "P1", .8, 1, 5e8), ("L1", "P2", .5, 1, 3e7), ("L1", "PX", .3, 1, 3e7),
                       ("L2", "P4", .7, 1, 4e7), ("L3", "P4", .7, 1, 4e7)], columns=["leader", "peer", "corr", "beta", "peer_dollar_vol"])
    pe.to_csv(tmp_path / "peers_2026-12-05.csv", index=False)
    news = {"L1": [{"t": "2026-12-07T21:10:00Z", "headline": "L1 pre-asof"},       # 16:10 NY
                   {"t": "2026-12-07T21:30:00Z", "headline": "L1 after asof"}],    # 16:30 NY
            "P1": [{"t": "2026-12-07T21:12:00Z", "headline": "P1 own"}]}
    monkeypatch.setitem(an.PARAMS, "dir", str(tmp_path))
    monkeypatch.setitem(co.PARAMS, "dir", str(tmp_path))
    monkeypatch.setitem(an.PARAMS, "min_interval", 0)
    monkeypatch.setattr(an, "get_bars", fake_get_bars(w))
    monkeypatch.setattr(an, "get_news", lambda syms, s, e: {k: v for k, v in news.items() if k in syms})
    monkeypatch.setattr(an, "get_quotes", lambda *a: {"P1": (100.9, 101.1)})
    monkeypatch.setattr(an, "get_names", lambda syms: {s: (f"Name {s}", "Sector") for s in syms})
    an._REFS.clear()
    return tmp_path, w, news


# ---------------- triggers ----------------
def test_detect_five_bars_and_threshold():
    w = world()
    refs = {"SPY": 100.0, "L1": 100.0, "L2": 100.0, "L3": 100.0}
    t = an.detect_triggers(w, refs, UTC("16:25"), CLOSE + an.MIN, ["L1", "L2", "L3"])
    assert [x["leader"] for x in t] == ["L1"]   # L2: 4 bars; L3: 3.9% abnormal
    assert t[0]["asof"] == UTC("16:20") and t[0]["abn"] == pytest.approx(0.06) and t[0]["n_bars"] == 11
    w["SPY"] = frame({"15:59": 100.0} | run("16:01", 24, 102.0))   # SPY +2%: L1 abnormal 4.0% still triggers, L3 -0.1% no
    assert [x["leader"] for x in an.detect_triggers(w, refs | {"SPY": 100.0}, UTC("16:25"), CLOSE + an.MIN, ["L1", "L3"])] == ["L1"]
    w["SPY"] = frame({"15:59": 100.0} | run("16:01", 24, 103.0))   # SPY +3%: L1 abnormal 3% -> no trigger
    assert an.detect_triggers(w, refs, UTC("16:25"), CLOSE + an.MIN, ["L1"]) == []


def test_detect_ignores_regular_session_bars_and_downs():
    w = world()
    w["L1"] = frame({"15:50": 80.0} | run("16:10", 6, 94.0) | {"15:59": 100.0})   # regular-hours bar must not count
    t = an.detect_triggers(w, {"SPY": 100.0, "L1": 100.0}, UTC("16:25"), CLOSE + an.MIN, ["L1"])
    assert t[0]["abn"] == pytest.approx(-0.06) and t[0]["n_bars"] == 6


def test_run_pass_once_per_night(env):
    tmp, w, _ = env
    assert an.run_pass(tmp / "l.db", NOW, "file") == 1
    assert an.run_pass(tmp / "l.db", NOW, "file") == 0   # same leader, same night: nothing new
    db = an.connect(tmp / "l.db")
    rows = db.execute("SELECT * FROM signals ORDER BY id").fetchall()
    assert len(rows) == 2 and {r["candidate"] for r in rows} == {"P1", "P2"}   # PX (corr 0.3) is not a candidate
    r = {x["candidate"]: x for x in rows}
    assert all(x["event_date"] == "2026-12-08" and x["action"] == "pending" and x["baseline"] == 1 and x["replay"] == 0 for x in rows)
    assert r["P1"]["cand_move_pct"] == pytest.approx(1.0) and r["P1"]["cand_bid"] == 100.9 and r["P2"]["cand_price"] is None
    assert r["P1"]["asof_utc"] == "2026-12-07T21:20:00Z" and r["P1"]["data_delay_min"] == 15 and r["P1"]["leader_dir"] == 1
    assert (tmp / "pending" / "2026-12-08_L1.json").exists() and (tmp / "pending" / "2026-12-08_L1.txt").exists()
    assert an.verify_chain(db, "signals") is None


def test_window():
    assert an.window(UTC("16:01")) is None and an.window(UTC("16:02"))["kind"] == "AH"
    assert an.window(UTC("20:00")) is None and an.window(UTC("03:59")) is None
    pm = an.window(UTC("08:00", "2026-12-08"))
    assert pm["kind"] == "PM" and pm["event_date"] == "2026-12-08" and pm["close"] == CLOSE
    assert an.window(UTC("09:25", "2026-12-08")) is None and an.window(UTC("18:00", "2026-12-05")) is None   # Saturday
    fri = an.window(UTC("17:00", "2026-12-04"))
    assert fri["event_date"] == "2026-12-07"   # Friday night -> Monday


# ---------------- situation: no look-ahead ----------------
def test_situation_contains_nothing_after_asof(env):
    _, w, news = env
    trig = {"leader": "L1", "asof": UTC("16:20"), "leader_move": 0.06, "spy_move": 0.0, "abn": 0.06}
    cands = pd.DataFrame([("P1", .8, 5e8), ("P2", .5, 3e7)], columns=["peer", "corr", "peer_dollar_vol"])
    crefs = {"P1": 100.0}
    sit, ctx = an.build_situation("2026-12-08", "AH", trig, cands, {"P1": w["P1"], "P2": w["P2"]}, crefs, news,
                                  {"L1": ("Leader", "S"), "P1": ("p", "s")}, CLOSE)
    assert [h["headline"] for h in sit["leader_headlines"]] == ["L1 pre-asof"] and sit["has_headlines"]
    c = {x["symbol"]: x for x in sit["candidates"]}
    assert c["P1"]["move_pct"] == pytest.approx(1.0)               # 16:05 price, not the 90.0 at 16:22
    assert c["P1"]["minutes_since_last_trade"] == 15 and c["P1"]["n_headlines"] == 1
    assert c["P2"]["move_pct"] is None and c["P2"]["minutes_since_last_trade"] is None
    assert c["P1"]["relation"] == "high correlation" and c["P2"]["relation"] == "moderate correlation"
    assert sit["session"] == "after-hours" and sit["T_new_york"] == "16:20" and sit["leader_move_pct"] == 6.0
    assert set(sit) == {"task_id", "leader", "name", "sector", "session", "T_new_york", "leader_move_pct", "spy_move_pct",
                        "has_headlines", "leader_headlines", "candidates"}
    assert ctx["P1"]["price"] == 101.0


# ---------------- verdict parsing ----------------
def test_parse_verdicts():
    good = '{"thesis": "supplier read-through", "verdicts": [{"symbol": "A", "action": "with", "expected_bps": 40, "confidence": 0.7}, ' \
           '{"symbol": "B", "action": "against", "expected_bps": -20, "confidence": 3}]}'
    th, v = an.parse_verdicts("Sure!\n" + good + "\nbye", ["A", "B", "C"])
    assert th == "supplier read-through"
    assert v[0] == {"symbol": "A", "action": "with", "expected_bps": 40.0, "confidence": 0.7}
    assert v[1]["action"] == "against" and v[1]["confidence"] == 1.0          # clamped
    assert v[2] == {"symbol": "C", "action": "skip", "expected_bps": 0.0, "confidence": 0.0}   # missing -> skip
    th, v = an.parse_verdicts("not json at all", ["A", "B"])
    assert th == "" and [x["action"] for x in v] == ["error", "error"]
    assert [x["action"] for x in an.parse_verdicts('{"verdicts": "oops"}', ["A"])[1]] == ["error"]
    assert an.parse_verdicts('{"verdicts": [{"symbol": "A", "action": "buy"}]}', ["A"])[1][0]["action"] == "skip"


def test_ollama_backend_logs_verdicts_and_errors(env, monkeypatch):
    tmp, _, _ = env
    reply = {"response": json.dumps({"thesis": "t", "verdicts": [{"symbol": "P1", "action": "with", "expected_bps": 30, "confidence": .6}]})}
    monkeypatch.setattr(an, "_post", lambda *a, **k: reply)
    an.run_pass(tmp / "o.db", NOW, "ollama")
    rows = {r["candidate"]: r for r in an.connect(tmp / "o.db").execute("SELECT * FROM signals")}
    assert rows["P1"]["action"] == "with" and rows["P2"]["action"] == "skip" and rows["P1"]["model"] == an.PARAMS["ollama_model"]
    assert rows["P1"]["prompt_hash"] and rows["P1"]["thesis"] == "t"
    monkeypatch.setattr(an, "_post", lambda *a, **k: {"response": "garbage"})
    an.run_pass(tmp / "e.db", NOW, "ollama")
    assert {r["action"] for r in an.connect(tmp / "e.db").execute("SELECT * FROM signals")} == {"error"}


# ---------------- ingest ----------------
def pending(env):
    tmp, _, _ = env
    an.run_pass(tmp / "l.db", NOW, "file")
    sit = json.loads((tmp / "pending" / "2026-12-08_L1.json").read_text())
    h = an.situation_hash(sit)
    v = {"event_date": "2026-12-08", "leader": "L1", "situation_hash": h, "thesis": "x", "model": "me",
         "verdicts": [{"symbol": "P1", "action": "with", "expected_bps": 50, "confidence": .5}]}
    f = tmp / "v.json"
    f.write_text(json.dumps(v))
    return tmp, f, v


def test_ingest_ok_appends_new_rows(env):
    tmp, f, _ = pending(env)
    ok, msg = an.cmd_ingest(f, tmp / "l.db", now=UTC("22:00"))
    assert ok, msg
    db = an.connect(tmp / "l.db")
    rows = db.execute("SELECT * FROM signals WHERE stage='ingest'").fetchall()
    assert {r["candidate"]: r["action"] for r in rows} == {"P1": "with", "P2": "skip"} and rows[0]["model"] == "me"
    assert db.execute("SELECT COUNT(*) FROM signals WHERE stage='judge' AND action='pending'").fetchone()[0] == 2   # untouched
    assert an.verify_chain(db, "signals") is None
    assert not an.cmd_ingest(f, tmp / "l.db", now=UTC("22:01"))[0]   # second ingest refused


def test_ingest_rejects_mismatched_hash(env):
    tmp, f, v = pending(env)
    f.write_text(json.dumps(v | {"situation_hash": "0" * 64}))
    ok, msg = an.cmd_ingest(f, tmp / "l.db", now=UTC("22:00"))
    assert not ok and "hash" in msg
    assert an.connect(tmp / "l.db").execute("SELECT COUNT(*) FROM signals WHERE stage='ingest'").fetchone()[0] == 0


def test_ingest_rejects_late_file(env):
    tmp, f, _ = pending(env)
    ok, msg = an.cmd_ingest(f, tmp / "l.db", now=UTC("09:25", "2026-12-08"))
    assert not ok and "tardio" in msg
    assert an.cmd_ingest(f, tmp / "l.db", now=UTC("09:24", "2026-12-08"))[0]


# ---------------- score ----------------
@pytest.mark.parametrize("d,exp", [(1, -200.0), (-1, 200.0)])
def test_score_sign_up_and_down_leaders(d, exp):
    ev = "2026-12-08"
    op = UTC("09:30", ev)
    cb = pd.DataFrame({"open": [100.0, 98.0], "close": [100.0, 98.0]}, index=pd.DatetimeIndex([UTC("16:30"), op]))
    sb = pd.DataFrame({"open": [100.0, 100.0], "close": [100.0, 100.0]}, index=pd.DatetimeIndex([UTC("16:30"), op]))
    row = {"id": 1, "row_hash": "h", "event_date": ev, "leader": "L", "candidate": "C", "stage": "judge", "leader_dir": d,
           "asof_utc": "2026-12-07T21:20:00Z"}   # 16:20 NY -> entry = first bar >= 16:22 = 16:30
    o = an.score_one(row, cb, sb, op)
    assert o["status"] == "ok" and o["raw_bps"] == pytest.approx(-200.0) and o["signed_abn_bps"] == pytest.approx(exp)
    assert o["signed_raw_bps"] == pytest.approx(exp) and o["entry_px"] == 100.0 and o["exit_px"] == 98.0
    sb2 = sb.assign(open=[100.0, 101.0], close=[100.0, 101.0])   # SPY +1% over the same bars: abnormal = raw - spy
    o2 = an.score_one(row, cb, sb2, op)
    assert o2["abn_bps"] == pytest.approx(-300.0) and o2["signed_abn_bps"] == pytest.approx(-300.0 * d)


def test_score_missing_data_writes_nothing_and_nofill():
    op = UTC("09:30", "2026-12-08")
    row = {"id": 1, "row_hash": "h", "event_date": "x", "leader": "L", "candidate": "C", "stage": "judge", "leader_dir": 1,
           "asof_utc": "2026-12-07T21:20:00Z"}
    sb = pd.DataFrame({"open": [100.0], "close": [100.0]}, index=pd.DatetimeIndex([op]))
    assert an.score_one(row, pd.DataFrame(columns=["open", "close"]), sb, op) is None      # no bar at the open
    cb = pd.DataFrame({"open": [100.0], "close": [100.0]}, index=pd.DatetimeIndex([UTC("16:10")]))   # only before asof+2
    assert an.score_one(row, cb, sb, op) is None
    cb = pd.DataFrame({"open": [100.0], "close": [100.0]}, index=pd.DatetimeIndex([op + 3 * an.MIN]))   # first bar 09:33, exit window ok
    assert an.score_one(row, cb, sb, op)["status"] == "ok"


# ---------------- ledger / report ----------------
def sig(ev, leader, cand, act, session="after-hours", stage="judge", replay=0, forced=0):
    return {c: None for c in an.SIG_COLS} | {"event_date": ev, "leader": leader, "candidate": cand, "action": act, "stage": stage,
            "session": session, "replay": replay, "forced": forced, "baseline": 1, "leader_dir": 1, "asof_utc": "x"}


def put(db, row, v, status="ok"):
    an.append(db, "signals", row)
    sid = db.execute("SELECT MAX(id) FROM signals").fetchone()[0]
    an.append(db, "outcomes", {"signal_id": sid, "event_date": row["event_date"], "leader": row["leader"], "candidate": row["candidate"],
                               "stage": row["stage"], "status": status, "signed_abn_bps": v})


def test_ledger_update_delete_raise(tmp_path):
    db = an.connect(tmp_path / "l.db")
    put(db, sig("2026-12-08", "L", "C", "with"), 10.0)
    for sql in ("UPDATE signals SET action='skip'", "DELETE FROM signals", "UPDATE outcomes SET signed_abn_bps=1",
                "DELETE FROM outcomes"):
        with pytest.raises(sqlite3.DatabaseError):
            db.execute(sql)
    assert an.verify_chain(db, "signals") is None and an.verify_chain(db, "outcomes") is None


def test_night_t_hand_computed():
    df = pd.DataFrame({"event_date": ["a", "a", "b", "c", "c"], "v": [10., 30., 20., 25., 35.]})
    # night means 20, 20, 30: mean 23.33, sd 5.7735 -> t = 23.33 / (5.7735 / sqrt(3)) = 7.0
    assert an.night_t(df, "v") == pytest.approx(7.0)
    assert an.tstat([10, 20, 30]) == pytest.approx(3.4641, abs=1e-3)
    d = pd.DataFrame({"event_date": ["a", "a", "b", "b"], "leader": ["L"] * 4, "act": ["with", "skip", "with", "skip"],
                      "v": [30., 10., 50., 10.]})
    n, m, t = an.paired_diff(d)
    assert n == 2 and m == pytest.approx(30.0) and t == pytest.approx(30 / (14.1421 / 2 ** .5), abs=1e-3)   # diffs 20, 40


def test_report_excludes_replay_and_checks_chain(tmp_path, capsys):
    p = tmp_path / "r.db"
    db = an.connect(p)
    put(db, sig("2026-12-08", "L", "A", "with"), 100.0)
    put(db, sig("2026-12-08", "L", "B", "skip"), 20.0)
    put(db, sig("2026-12-08", "L", "A", "with", replay=1, stage="ingest"), -999.0)
    put(db, sig("2026-12-09", "M", "A", "with", forced=1), -999.0)
    db.commit()
    txt = an.build_report(db)
    assert "-999" not in txt and "Noches: 1" in txt and "muestra insuficiente" in txt and an.CRITERION in txt
    assert "no evaluable todavia" in txt and "bruto, sin costes ni horquilla" in txt
    assert "+100.0" in txt and "+80.0" in txt   # with mean 100; with - skip = 80
    assert "-632.7" in an.build_report(db, include_replay=True)   # (100 - 999 - 999) / 3
    assert an.cmd_report(p) == 0
    db.execute("DROP TRIGGER signals_no_update")
    db.execute("UPDATE signals SET leader='Z' WHERE id=1")
    db.commit()
    assert an.cmd_report(p) == 1 and "CADENA ROTA" in capsys.readouterr().out
