import sqlite3

import numpy as np
import pandas as pd
import pytest

from bot import collateral as c


@pytest.mark.parametrize("actual,expected,cls", [
    (0.02, 0.04, "IN-LINE"), (0.01, 0.04, "UNDER"), (0.0199, 0.04, "UNDER"), (0.06, 0.04, "IN-LINE"),
    (0.07, 0.04, "OVER"), (-0.01, 0.04, "UNDER"), (-0.09, 0.04, "UNDER"),   # wrong sign is UNDER even when large
    (-0.02, -0.04, "IN-LINE"), (-0.07, -0.04, "OVER"), (0.01, -0.04, "UNDER"), (0.0, 0.04, "UNDER"),
])
def test_classify(actual, expected, cls):
    assert c.classify(actual, expected) == cls


def test_peer_goes_to_largest_gap_leader():
    gaps = {"A": -0.06, "B": 0.09, "C": 0.05}
    owner = c.assign_peers(gaps, [("A", "X"), ("B", "X"), ("C", "X"), ("A", "Y"), ("Z", "Q")])
    assert owner == {"X": "B", "Y": "A"}


def test_corr_beta_hand_computed():
    R = pd.DataFrame({"L": [1., 2, 3, 4], "P": [2., 4, 6, 8], "N": [1., 3, 2, 4], "S": [1., np.nan, 3, 4]})
    corr, beta, n = c.corr_beta(R, ["L"], min_obs=3)
    assert corr.at["P", "L"] == pytest.approx(1.0) and beta.at["P", "L"] == pytest.approx(2.0)
    # N vs L: sum of deviation products 4, sum of squares 5 and 5 -> corr = beta = 0.8
    assert corr.at["N", "L"] == pytest.approx(0.8) and beta.at["N", "L"] == pytest.approx(0.8)
    assert n.at["S", "L"] == 3 and corr.at["S", "L"] == pytest.approx(1.0)   # pairwise-complete, S=L where present
    assert np.isnan(c.corr_beta(R, ["L"], min_obs=4)[0].at["S", "L"])


NOW_SAT = pd.Timestamp("2026-12-05 16:00", tz="UTC")
NOW_EARLY = pd.Timestamp("2026-12-07 14:00", tz="UTC")   # Monday 09:00 NY, before 09:46


def test_scan_refuses_non_session_even_forced(tmp_path):
    with pytest.raises(SystemExit):
        c.cmd_scan(tmp_path / "l.db", force=True, now=NOW_SAT, peers_dir=tmp_path)
    with pytest.raises(SystemExit):   # also without --force a non-session day writes nothing
        c.cmd_scan(tmp_path / "l.db", force=True, now=NOW_SAT)


def test_scan_outside_window_writes_nothing(tmp_path):
    assert c.cmd_scan(tmp_path / "l.db", force=False, now=NOW_EARLY, peers_dir=tmp_path) == 0
    db = c.connect(tmp_path / "l.db")
    assert db.execute("SELECT COUNT(*) FROM signals").fetchone()[0] == 0


def bars(prices_by_hhmm, date="2026-12-07"):
    idx = [pd.Timestamp(f"{date} {h}", tz="America/New_York").tz_convert("UTC") for h in prices_by_hhmm]
    return pd.DataFrame({"open": list(prices_by_hhmm.values())}, index=idx)


@pytest.mark.parametrize("gapv,sgn", [(-0.06, -1), (0.06, 1)])
def test_score_sign(gapv, sgn):
    # peer falls 2% from 09:35 to every exit while SPY is flat: continued the leader's way only for a down leader
    t = {"09:35": 100., "10:30": 98., "12:00": 98., "15:55": 98.}
    flat = {k: 100. for k in t}
    sig = {"id": 1, "session_date": "2026-12-07", "leader_abn_gap": gapv}
    close = pd.Timestamp("2026-12-07 16:00", tz="America/New_York").tz_convert("UTC")
    nxt = {"peer": (100., 98.), "leader": (100., 100.), "spy": (100., 100.)}
    out = c.score_one(sig, bars(t), bars(flat), bars(flat), close, nxt)
    exp = -0.02 if sgn == 1 else 0.02
    assert out["peer_abn_close"] == pytest.approx(exp) and out["peer_abn_1030"] == pytest.approx(exp)
    assert out["peer_abn_next"] == pytest.approx(exp) and out["leader_abn_close"] == pytest.approx(0.0)
    assert out["direction"] == ("up" if sgn == 1 else "down")


def test_ledger_append_only_and_chain(tmp_path):
    db = c.connect(tmp_path / "l.db")
    row = {k: None for k in c.SIG_COLS} | {"session_date": "2026-12-07", "leader": "A", "peer": "B"}
    c.append(db, "signals", row)
    c.append(db, "signals", row | {"peer": "C"})
    db.commit()
    assert c.verify_chain(db, "signals") is None
    with pytest.raises(sqlite3.DatabaseError):
        db.execute("UPDATE signals SET peer='Z'")
    with pytest.raises(sqlite3.DatabaseError):
        db.execute("DELETE FROM signals")
    assert c.cmd_report(tmp_path / "l.db") == 0


def test_replay_rows_flagged_and_excluded_from_report(tmp_path):
    with pytest.raises(SystemExit):   # a Saturday is not a session
        c.cmd_scan(tmp_path / "r.db", replay="2026-12-05", peers_dir=tmp_path)
    assert c.replay_now("2026-12-04") == pd.Timestamp("2026-12-04 14:50", tz="UTC")
    db = c.connect(tmp_path / "r.db")
    for i, rp in enumerate((0, 1)):
        row = {k: 0 for k in c.SIG_COLS}
        row.update(session_date=f"2026-12-0{i + 1}", leader="L", peer="P", response_class="UNDER", replay=rp)
        c.append(db, "signals", row)
    assert [r[0] for r in db.execute("SELECT replay FROM signals ORDER BY id")] == [0, 1]
    assert "Filas totales: 1 " in c.build_report(db)
    assert "Filas totales: 2 " in c.build_report(db, include_replay=True)
