import sqlite3

import pandas as pd
import pytest

from bot import gapwatch as gw


def test_gap_arithmetic():
    assert gw.gap(105, 100) == pytest.approx(0.05)
    assert gw.abn_gap(0.05, 0.01) == pytest.approx(0.04)


@pytest.mark.parametrize("llm,heads,sec,mw,arm", [
    (None, [], [], 0, "no_cause"),
    (None, [{"headline": "Shares jump 8% in premarket"}], [], 0, "no_cause"),
    (None, [{"headline": "ACME announces acquisition of Foo"}], [], 0, "cause"),
    (None, [], [{"form": "8-K"}], 0, "cause"),
    (None, [], [], 1, "cause"),
    ({"cause": "company_news", "confidence": 0.7}, [], [], 0, "cause"),
    ({"cause": "sector_or_macro", "confidence": 0.6}, [], [], 0, "cause"),
    ({"cause": "company_news", "confidence": 0.5}, [], [], 0, "no_cause"),
    ({"cause": "unclear", "confidence": 0.9}, [{"headline": "ACME announces deal"}], [], 0, "no_cause"),
    ({"cause": "none", "confidence": 0.9}, [], [], 1, "cause"),
])
def test_arm(llm, heads, sec, mw, arm):
    assert gw.assign_arm(llm, heads, sec, mw) == arm


def test_price_move_filter():
    assert gw.is_price_move("ACME stock gaps up premarket")
    assert gw.is_price_move("Why Is ACME Stock Trading Lower Today?")
    assert gw.is_price_move("Top gainers and losers")
    assert not gw.is_price_move("ACME wins FDA approval for drug")


def test_hash_chain_detects_tamper(tmp_path):
    db = gw.connect(tmp_path / "l.db")
    for i in range(3):
        gw.append(db, "signals", sig(f"S{i}"))
    db.commit()
    assert gw.verify_chain(db, "signals") is None
    db.execute("DROP TRIGGER signals_no_update")
    db.execute("UPDATE signals SET gap=0.5 WHERE id=2")
    assert gw.verify_chain(db, "signals") == 2


def sig(sym, d="2026-03-02", **kw):
    r = {c: None for c in gw.SIG_COLS}
    r.update(created_utc="x", session_date=d, symbol=sym, prev_close=10.0, ref_price=9.0, gap=-0.1,
             median_dollar_vol=1e7, arm="no_cause", n_headlines=0, headlines_json="[]", market_wide=0,
             sec_checked=0, sec_filings_json="[]", params_json="{}", params_hash="h", is_adr=0, forced=0, llm_used=0, llm_error=0,
             rule_version="1", abn_gap=-0.1)
    r.update(kw)
    return r


def patch_scan(monkeypatch):
    uni = pd.DataFrame({"median_dollar_vol": [1e9, 1e7, 1e7, 1e7], "is_adr": [0, 1, 0, 0]},
                       index=pd.Index(["SPY", "AAA", "BBB", "CCC"], name="symbol"))
    monkeypatch.setattr(gw, "load_universe", lambda sess: uni)
    monkeypatch.setattr(gw, "choose_feed", lambda o: "iex")
    monkeypatch.setattr(gw, "fetch_ref_prices", lambda s, o, f: {"SPY": 100.0, "AAA": 90.0, "BBB": 50.5, "CCC": 200.0})
    monkeypatch.setattr(gw, "fetch_prev_close", lambda s, p, o, f: {"SPY": 100.0, "AAA": 100.0, "BBB": 50.0, "CCC": 100.0})
    monkeypatch.setattr(gw, "fetch_news", lambda s, a, b: {"AAA": [{"t": "2026-03-02T14:20:00Z", "source": "x", "headline": "AAA stock falls"},
                                                                   {"t": "2026-03-02T14:36:00Z", "source": "x", "headline": "AAA wins big contract"}]})
    monkeypatch.setattr(gw, "fetch_sec", lambda s, t, c: None)
    monkeypatch.setattr(gw, "ask_llm", lambda *a: None)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


def test_scan_idempotent(tmp_path, monkeypatch):
    patch_scan(monkeypatch)
    now = pd.Timestamp("2026-03-02 14:50", tz="UTC")   # Monday 09:50 NY (winter)
    db = tmp_path / "l.db"
    assert gw.cmd_scan(db, now=now) == 1               # CCC (+100%) is quarantined, BBB gap too small
    assert gw.cmd_scan(db, now=now) == 0               # session already has signals
    c = gw.connect(db)
    r = c.execute("SELECT * FROM signals").fetchall()
    assert len(r) == 1 and r[0]["symbol"] == "AAA" and r[0]["arm"] == "no_cause" and r[0]["n_headlines"] == 1 and r[0]["feed_used"] == "iex" and r[0]["info_cutoff_utc"] == "2026-03-02T14:35:00Z" and gw.verify_chain(c, "signals") is None
    assert r[0]["is_adr"] == 1 and r[0]["forced"] == 0 and r[0]["llm_used"] == 0 and r[0]["params_hash"] == gw.params_hash()
    assert gw.cmd_scan(tmp_path / "m.db", now=pd.Timestamp("2026-03-02 14:40", tz="UTC")) == 0   # before 09:31 + delay
    assert gw.cmd_scan(tmp_path / "m.db", now=pd.Timestamp("2026-03-02 16:00", tz="UTC")) == 0   # 11:00 NY


def test_scan_refusals(tmp_path, monkeypatch):
    with pytest.raises(SystemExit):   # --force never overrides a non-session day (Saturday)
        gw.cmd_scan(tmp_path / "a.db", force=True, now=pd.Timestamp("2026-02-28 15:00", tz="UTC"))
    monkeypatch.setitem(gw.PARAMS, "dir", str(tmp_path))
    pd.DataFrame({"symbol": ["SPY"], "median_dollar_vol": [1e9], "is_adr": [0]}).to_csv(tmp_path / "universe_2026-02-01.csv", index=False)
    with pytest.raises(SystemExit, match="antiguo"):
        gw.cmd_scan(tmp_path / "b.db", now=pd.Timestamp("2026-03-02 14:50", tz="UTC"))


def test_fade_sign():
    assert gw.fade_ret(100, 98, +0.05) == pytest.approx(0.02)    # gap up, price falls: short wins
    assert gw.fade_ret(100, 102, +0.05) == pytest.approx(-0.02)
    assert gw.fade_ret(100, 102, -0.05) == pytest.approx(0.02)   # gap down, price rises: long wins
    assert gw.fade_ret(100, 98, -0.05) == pytest.approx(-0.02)


def test_dst():
    assert gw.ny_utc("2026-01-15", "09:30") == pd.Timestamp("2026-01-15 14:30", tz="UTC")
    assert gw.ny_utc("2026-07-15", "09:30") == pd.Timestamp("2026-07-15 13:30", tz="UTC")
    s, op, _, _ = gw.session_info(pd.Timestamp("2026-07-15 13:31", tz="UTC"))
    assert op == pd.Timestamp("2026-07-15 13:30", tz="UTC")


def minutes(d, rows):
    idx = [gw.ny_utc(d, t) for t in rows]
    return pd.DataFrame([{"open": o, "high": h, "low": l} for o, h, l in rows.values()], index=pd.DatetimeIndex(idx))


def test_score_one():
    d = "2026-03-02"
    stock = minutes(d, {"09:31": (110, 111, 109), "09:35": (110, 112, 108), "10:30": (104, 105, 103),
                        "12:00": (100, 101, 99), "15:55": (108, 109, 107)})
    spy = minutes(d, {"09:31": (100, 100, 100), "09:35": (100, 100, 100), "10:30": (101, 101, 101),
                      "12:00": (100, 100, 100), "15:55": (100, 100, 100)})
    o = gw.score_one({"id": 1, "session_date": d, "gap": 0.1, "abn_gap": 0.1}, stock, spy)
    assert o["direction"] == "up"
    assert o["fade_0935_1030"] == pytest.approx(1 - 104 / 110)       # short gains when price falls
    assert o["abn_0935_1030"] == pytest.approx((1 - 104 / 110) + 0.01)  # SPY +1% hurts a short, abnormal is better
    assert o["fade_0935_1555"] == pytest.approx(1 - 108 / 110)
    assert o["mae"] == pytest.approx(-(112 / 110 - 1)) and o["mfe"] == pytest.approx(1 - 99 / 110)
    o = gw.score_one({"id": 2, "session_date": d, "gap": -0.1, "abn_gap": -0.1}, stock, spy)
    assert o["fade_0935_1030"] == pytest.approx(104 / 110 - 1)       # long loses when price falls


def test_direction_follows_abnormal_gap():
    d = "2026-03-02"
    stock = minutes(d, {"09:31": (100, 100, 100), "09:35": (100, 100, 100), "10:30": (98, 98, 98),
                        "12:00": (98, 98, 98), "15:55": (98, 98, 98)})
    o = gw.score_one({"id": 1, "session_date": d, "gap": 0.02, "abn_gap": -0.03}, stock, stock)   # raw up, abnormal down
    assert o["direction"] == "down" and o["fade_0935_1030"] == pytest.approx(-0.02)   # long loses


def test_score_tolerance_half_day_and_empty(tmp_path, monkeypatch):
    d = "2026-03-02"
    stock = minutes(d, {"09:31": (110, 111, 109), "09:37": (110, 112, 108), "10:32": (104, 105, 103),
                        "12:00": (100, 101, 99), "15:57": (108, 109, 107), "15:50": (90, 90, 90)})
    spy = minutes(d, {"09:35": (100, 100, 100), "10:30": (100, 100, 100), "12:00": (100, 100, 100), "15:55": (100, 100, 100)})
    sg = {"id": 1, "session_date": d, "gap": 0.1, "abn_gap": 0.1}
    o = gw.score_one(sg, stock, spy)                     # 09:35 missing -> 09:37; 10:30 -> 10:32; 15:55 -> 15:57
    assert o["entry_0935"] == 110 and o["fade_0935_1030"] == pytest.approx(1 - 104 / 110) and o["fade_0935_1555"] == pytest.approx(1 - 108 / 110)
    o = gw.score_one(sg, stock, spy, close=gw.ny_utc(d, "16:00") - pd.Timedelta(minutes=10))   # exit = close - 5 = 15:45 -> first bar 15:50
    assert o["fade_0935_1555"] == pytest.approx(1 - 90 / 110)
    assert gw.score_one(sg, stock.iloc[:1], spy)["fade_0935_1030"] is None   # nothing within 5 min
    db = tmp_path / "s.db"
    c = gw.connect(db)
    gw.append(c, "signals", sig("AAA", d))
    c.commit()
    now = pd.Timestamp("2026-03-03 00:00", tz="UTC")
    monkeypatch.setattr(gw, "fetch_spread_bps", lambda s, dd: None)
    monkeypatch.setattr(gw, "fetch_minutes", lambda s, dd: pd.DataFrame(columns=["open", "high", "low"]))
    assert gw.cmd_score(db, now=now) == 0 and c.execute("SELECT count(*) FROM outcomes").fetchone()[0] == 0
    monkeypatch.setattr(gw, "fetch_minutes", lambda s, dd: stock)
    assert gw.cmd_score(db, now=now) == 1
    assert c.execute("SELECT signal_hash FROM outcomes").fetchone()[0] == c.execute("SELECT row_hash FROM signals").fetchone()[0]


def test_ledger_append_only(tmp_path):
    c = gw.connect(tmp_path / "l.db")
    gw.append(c, "signals", sig("AAA"))
    gw.append(c, "outcomes", {k: None for k in gw.OUT_COLS})
    for q in ("UPDATE signals SET gap=1", "DELETE FROM signals", "UPDATE outcomes SET mae=1", "DELETE FROM outcomes"):
        with pytest.raises(sqlite3.DatabaseError):
            c.execute(q)


def frame(days, fn):
    rows = []
    for i, d in enumerate(days):
        for arm, gross in fn(i):
            rows.append({"id": len(rows), "session_date": d, "symbol": "X", "arm": arm, "gap": -0.1, "median_dollar_vol": 1e7,
                         "params_hash": "h", "is_adr": 0, "forced": 0, "direction": "down", "gross": gross, "spread_bps": 0.0})
    return pd.DataFrame(rows)


def test_cluster_t_hand_calc(monkeypatch):
    monkeypatch.setitem(gw.PARAMS, "min_cluster_sessions", 2)
    a = pd.DataFrame({"session_date": ["d1", "d1", "d2", "d3"], "net": [0.01, 0.03, 0.04, 0.0]})   # day means .02 .04 0 -> t = sqrt(3)
    assert gw.cluster_t(a, "net") == pytest.approx(3 ** 0.5)
    b = pd.DataFrame({"session_date": ["d1", "d2", "d3"], "net": [0.01] * 3})                       # diffs .01 .03 -.01 -> t = sqrt(3)/2
    assert gw.diff_t(a, b, "net") == pytest.approx(3 ** 0.5 / 2)


def test_verdict_withheld_then_frozen(monkeypatch):
    monkeypatch.setitem(gw.PARAMS, "min_no_cause", 2)
    days = list(pd.bdate_range("2026-01-05", periods=61).strftime("%Y-%m-%d"))
    good = lambda i: [("no_cause", 0.01 + 0.001 * (i % 3)), ("cause", 0.0)]
    verdict = lambda f: [ln for ln in _report(monkeypatch, f).splitlines() if ln.startswith("VEREDICTO")]
    assert "insufficient evidence" in verdict(frame(days[:59], good))[0]
    v60 = verdict(frame(days[:60], good))
    assert v60 == ["VEREDICTO PRE-REGISTRADO: CUMPLIDOS"]
    bad_last = lambda i: good(i) if i < 60 else [("no_cause", -0.5), ("cause", 0.5)]
    assert verdict(frame(days, bad_last)) == v60                       # session 61 cannot change it
    mixed = frame(days[:60], good)
    mixed.loc[0, "params_hash"] = "other"
    assert "RECHAZADO" in verdict(mixed)[0]


def _report(monkeypatch, df):
    monkeypatch.setattr(gw, "load_joined", lambda db: df)
    return gw.build_report(None)


def test_empty_report(tmp_path, monkeypatch):
    monkeypatch.setitem(gw.PARAMS, "report", str(tmp_path / "r.md"))
    gw.cmd_report(tmp_path / "e.db", verify=True)
    assert "keep collecting" in gw.build_report(gw.connect(tmp_path / "e.db"))


def test_info_cutoff():
    cut = gw.ny_utc("2026-03-02", "09:35")
    items = [{"t": "2026-03-02T14:35:00Z"}, {"t": "2026-03-02T14:35:01Z"}, {"t": "2026-03-02T14:00:00Z"}]
    assert [i["t"] for i in gw.before(items, "t", cut)] == ["2026-03-02T14:35:00Z", "2026-03-02T14:00:00Z"]
