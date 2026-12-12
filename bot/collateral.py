"""collateral: forward test of the "collateral damage" thesis. When a large, widely followed stock (LEADER) opens with a
big abnormal gap, list its PEERS, what they did, and log everything so outcomes can be scored later.
OBSERVE ONLY: Alpaca market-data GET requests only; it never places, modifies or cancels orders.

  python -m bot.collateral peers | scan [--force] | score | report [--verify]   (see docs/collateral.md)
"""
import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd

from bot import gapwatch as gw
from bot.intraday.data import NY

PARAMS = {
    "dir": "data/collateral", "leader_dollar_vol": 2e8, "leader_price": 10.0, "window": 250, "min_obs": 200,
    "top_n": 10, "min_corr": 0.3, "peer_dollar_vol": 2.5e7, "peer_price": 5.0, "history_days": 400,
    "leader_gap": 0.05, "max_peers_age": 5, "max_headlines": 3, "under": 0.5, "over": 1.5,
    "min_sessions": 20, "entry": "09:35",
}
RULE_VERSION = "1"
DATA = gw.DATA


# ---------------- pure helpers ----------------
def classify(actual, expected):
    """UNDER: wrong sign or |actual| < under*|expected|; OVER: same sign and |actual| > over*|expected|; else IN-LINE."""
    if actual * expected <= 0 or abs(actual) < PARAMS["under"] * abs(expected):
        return "UNDER"
    return "OVER" if abs(actual) > PARAMS["over"] * abs(expected) else "IN-LINE"


def assign_peers(leader_gaps, pairs):
    """{peer: leader}: a peer of several flagged leaders goes to the one with the largest |gap|.
    leader_gaps = {leader: abn_gap}; pairs = iterable of (leader, peer)."""
    out = {}
    for l, p in pairs:
        if l in leader_gaps and (p not in out or abs(leader_gaps[l]) > abs(leader_gaps[out[p]])):
            out[p] = l
    return out


def corr_beta(R, leaders, min_obs):
    """R: DataFrame (dates x symbols) of abnormal returns. Pairwise-complete correlation and beta (peer on leader =
    cov/var(leader)) of every column against each leader. Returns (corr, beta, n) DataFrames (symbols x leaders);
    NaN where fewer than min_obs common observations."""
    Y = R.values
    X = R[leaders].values
    My, Mx = (~np.isnan(Y)).astype(float), (~np.isnan(X)).astype(float)
    Yz, Xz = np.nan_to_num(Y), np.nan_to_num(X)
    n = My.T @ Mx
    sxy, sx, sy = Yz.T @ Xz, My.T @ Xz, Yz.T @ Mx
    sxx, syy = My.T @ Xz ** 2, (Yz ** 2).T @ Mx
    with np.errstate(divide="ignore", invalid="ignore"):
        cov, vx, vy = sxy - sx * sy / n, sxx - sx ** 2 / n, syy - sy ** 2 / n
        corr, beta = cov / np.sqrt(vx * vy), cov / vx
    bad = n < min_obs
    corr[bad] = beta[bad] = np.nan
    mk = lambda a: pd.DataFrame(a, index=R.columns, columns=leaders)
    return mk(corr), mk(beta), mk(n)


def params_hash():
    return hashlib.sha256(json.dumps([PARAMS, RULE_VERSION], sort_keys=True, default=str).encode()).hexdigest()


def sessions_age(d, sess):
    import exchange_calendars as xcals
    d = pd.Timestamp(d)
    return len(xcals.get_calendar("XNYS").sessions_in_range(d + pd.Timedelta(days=1), sess)) if d < sess else 0


# ---------------- ledger (hash chain / triggers / helpers from gapwatch) ----------------
SIG_COLS = ["created_utc", "session_date", "leader", "peer", "leader_gap", "leader_abn_gap", "spy_gap", "leader_prev_close",
            "leader_ref", "peer_prev_close", "peer_ref", "peer_gap", "peer_abn_gap", "corr", "beta", "expected_gap",
            "response_class", "own_headlines", "n_leader_headlines", "leader_headlines_json", "scan_time_utc",
            "info_cutoff_utc", "feed_used", "forced", "replay", "params_hash", "rule_version"]
OUT_COLS = ["signal_id", "signal_hash", "created_utc", "session_date", "leader", "peer", "direction",
            "peer_abn_1030", "peer_abn_1200", "peer_abn_close", "leader_abn_1030", "leader_abn_1200", "leader_abn_close",
            "peer_abn_next", "leader_abn_next"]
INTS = {"own_headlines", "n_leader_headlines", "forced", "replay", "signal_id"}
TEXT = ("_json", "_utc", "date", "leader", "peer", "class", "version", "direction", "hash", "feed_used")


def _cols(cols):
    return ", ".join(c + (" INTEGER" if c in INTS else " TEXT" if c.endswith(TEXT) or c in TEXT else " REAL") for c in cols)


SCHEMA = f"""
CREATE TABLE IF NOT EXISTS signals(id INTEGER PRIMARY KEY, {_cols(SIG_COLS)}, prev_hash TEXT, row_hash TEXT, UNIQUE(session_date, leader, peer));
CREATE TABLE IF NOT EXISTS outcomes(id INTEGER PRIMARY KEY, {_cols(OUT_COLS)}, prev_hash TEXT, row_hash TEXT, UNIQUE(signal_id));
""" + "".join(f"CREATE TRIGGER IF NOT EXISTS {t}_no_{o.lower()} BEFORE {o} ON {t} BEGIN SELECT RAISE(ABORT, 'append-only'); END;"
              for t in ("signals", "outcomes") for o in ("UPDATE", "DELETE"))
TABLES = {"signals": SIG_COLS, "outcomes": OUT_COLS}


def connect(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def append(db, table, content):
    """Same scheme as gapwatch.append (gw.row_hash), over our own tables."""
    last = db.execute(f"SELECT row_hash FROM {table} ORDER BY id DESC LIMIT 1").fetchone()
    prev = last[0] if last else ""
    cols = TABLES[table]
    db.execute(f"INSERT INTO {table}({','.join(cols)},prev_hash,row_hash) VALUES({','.join('?' * len(cols))},?,?)",
               [content[c] for c in cols] + [prev, gw.row_hash(prev, content)])


def verify_chain(db, table):
    prev = ""
    for r in db.execute(f"SELECT * FROM {table} ORDER BY id"):
        if r["prev_hash"] != prev or r["row_hash"] != gw.row_hash(prev, {c: r[c] for c in TABLES[table]}):
            return r["id"]
        prev = r["row_hash"]
    return None


# ---------------- peers ----------------
def cmd_peers(now=None, out_dir=None):
    now = now or pd.Timestamp.now(tz="UTC")
    sess = gw.session_info(now)[0]
    uni = gw.load_universe(sess)
    today = now.tz_convert(NY).normalize()
    syms = sorted(set(uni.index) | {"SPY"})
    daily = gw.fetch_daily(syms, today - pd.Timedelta(days=PARAMS["history_days"]), today.tz_convert("UTC"))
    if "SPY" not in daily:
        raise SystemExit("Sin barras diarias de SPY")
    close = pd.DataFrame({s: df.set_index(pd.to_datetime(df["t"]).dt.tz_convert(NY).dt.date)["c"] for s, df in daily.items()})
    vol = pd.DataFrame({s: df.set_index(pd.to_datetime(df["t"]).dt.tz_convert(NY).dt.date)["v"] for s, df in daily.items()})
    dv = (close * vol).tail(20).median()
    last = close.ffill().iloc[-1]
    R = close.pct_change(fill_method=None).tail(PARAMS["window"])
    R = R.sub(R["SPY"], axis=0).drop(columns="SPY")
    leaders = [s for s in R.columns if dv[s] >= PARAMS["leader_dollar_vol"] and last[s] >= PARAMS["leader_price"]]
    corr, beta, _ = corr_beta(R, leaders, PARAMS["min_obs"])
    ok = (dv >= PARAMS["peer_dollar_vol"]) & (last >= PARAMS["peer_price"])
    rows = []
    for l in leaders:
        c = corr[l].drop(l)
        c = c[ok.reindex(c.index).fillna(False) & (c >= PARAMS["min_corr"])].nlargest(PARAMS["top_n"])
        rows += [{"leader": l, "peer": p, "corr": v, "beta": beta.at[p, l], "peer_dollar_vol": float(dv[p])} for p, v in c.items()]
    p = Path(out_dir or PARAMS["dir"]) / f"peers_{today.date()}.csv"
    p.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows, columns=["leader", "peer", "corr", "beta", "peer_dollar_vol"]).to_csv(p, index=False)
    print(f"lideres: {len(leaders)}; pares: {len(rows)} -> {p}")
    return len(leaders)


def load_peers(sess, directory=None):
    files = sorted(Path(directory or PARAMS["dir"]).glob("peers_*.csv"))
    if not files:
        raise SystemExit("No hay fichero de peers: ejecuta `python -m bot.collateral peers`")
    age = sessions_age(files[-1].stem[len("peers_"):], sess)
    if age > PARAMS["max_peers_age"]:
        raise SystemExit(f"{files[-1].name} demasiado antiguo ({age} sesiones > {PARAMS['max_peers_age']}): ejecuta `peers`")
    return pd.read_csv(files[-1])


# ---------------- scan ----------------
def replay_now(date):
    """Replay: a real past session treated as today (09:50 NY of that date); anything else is refused."""
    import exchange_calendars as xcals
    d = pd.Timestamp(date)
    if not xcals.get_calendar("XNYS").is_session(d):
        raise SystemExit(f"--date {date}: no es una sesion de mercado")
    return gw.ny_utc(str(d.date()), "09:50")


def cmd_scan(db_path, force=False, now=None, peers_dir=None, replay=None):
    real = pd.Timestamp.now(tz="UTC")
    now = replay_now(replay) if replay else now or real
    sess, op, prev_close_t, in_window = gw.session_info(now)
    if replay:
        in_window = True   # replay ignores the time-of-day window
    elif force and now.tz_convert(NY).date() != sess.date():
        raise SystemExit("--force solo anula la ventana horaria; hoy no es sesion de mercado")
    if not in_window and not force:
        print(f"Fuera de ventana: solo se registran senales en dias de mercado entre 09:31 + {gw.PARAMS['data_delay_min']} min "
              f"y {gw.PARAMS['scan_end']} NY (ahora {now.tz_convert(NY):%Y-%m-%d %H:%M} NY). Usa --force para probar.")
        return 0
    sd = str(sess.date())
    db = connect(db_path)
    if db.execute("SELECT 1 FROM signals WHERE session_date=?", (sd,)).fetchone():
        print(f"sesion {sd}: ya hay senales; no se escribe nada")
        return 0
    pe = load_peers(sess, peers_dir)
    syms = sorted(set(pe["leader"]) | set(pe["peer"]) | {"SPY"})
    feed = gw.choose_feed(op)
    if feed != gw.PARAMS["feed"]:
        print(f"AVISO: feed {gw.PARAMS['feed']} rechazado por recencia; usando {feed}")
    ref = gw.fetch_ref_prices(syms, op, feed)
    pc = gw.fetch_prev_close(syms, str(prev_close_t.tz_convert(NY).date()), op, feed)
    cutoff = gw.ny_utc(sd, PARAMS["entry"])
    g = {s: gw.gap(ref[s], pc[s]) for s in syms if s in ref and s in pc and abs(gw.gap(ref[s], pc[s])) <= gw.PARAMS["max_gap"]}
    if "SPY" not in g:
        raise SystemExit("Sin precio de referencia de SPY")
    spy = g["SPY"]
    lg = {l: gw.abn_gap(g[l], spy) for l in set(pe["leader"]) if l in g}
    lg = {l: v for l, v in lg.items() if abs(v) >= PARAMS["leader_gap"]}
    pe = pe[pe["leader"].isin(lg) & pe["peer"].isin(g)]
    owner = assign_peers(lg, zip(pe["leader"], pe["peer"]))
    pe = pe[[owner.get(p) == l for l, p in zip(pe["leader"], pe["peer"])]]
    news = gw.fetch_news(sorted(set(pe["peer"]) | set(lg)), prev_close_t, cutoff) if lg else {}
    news = {s: gw.before(v, "t", cutoff) for s, v in news.items()}
    ts = (real if replay else now).strftime("%Y-%m-%dT%H:%M:%SZ")
    n = 0
    for l in sorted(lg, key=lambda x: -abs(lg[x])):
        heads = news.get(l, [])[:PARAMS["max_headlines"]]
        sub = pe[pe["leader"] == l]
        rows = []
        for r in sub.itertuples():
            pa, exp = gw.abn_gap(g[r.peer], spy), r.beta * lg[l]
            rows.append({"created_utc": ts, "session_date": sd, "leader": l, "peer": r.peer, "leader_gap": g[l],
                         "leader_abn_gap": lg[l], "spy_gap": spy, "leader_prev_close": float(pc[l]), "leader_ref": float(ref[l]),
                         "peer_prev_close": float(pc[r.peer]), "peer_ref": float(ref[r.peer]), "peer_gap": g[r.peer],
                         "peer_abn_gap": pa, "corr": float(r.corr), "beta": float(r.beta), "expected_gap": exp,
                         "response_class": classify(pa, exp), "own_headlines": len(news.get(r.peer, [])),
                         "n_leader_headlines": len(news.get(l, [])), "leader_headlines_json": json.dumps(heads),
                         "scan_time_utc": ts, "info_cutoff_utc": cutoff.strftime("%Y-%m-%dT%H:%M:%SZ"), "feed_used": feed,
                         "forced": int(force), "replay": int(bool(replay)), "params_hash": params_hash(), "rule_version": RULE_VERSION})
        for row in rows:
            append(db, "signals", row)
            n += 1
        print_leader(l, g[l], lg[l], heads, rows)
    db.commit()
    print(f"sesion {sd} (feed {feed}): {len(lg)} lideres, {n} filas nuevas. Instrumento de medida, no consejo; no opera.")
    return n


def print_leader(l, g_raw, g_abn, heads, rows):
    print(f"\n=== LIDER {l}: gap {g_raw:+.2%} (anormal {g_abn:+.2%}) ===")
    for h in heads:
        print(f"  titular {h['t'][11:16]}Z: {h['headline']}")
    if not heads:
        print("  sin titulares hasta 09:35 NY")
    print(f"  {'peer':<7}{'gap anorm.':>11}{'esperado':>10}{'diferencia':>11}{'titulares':>10}  clase")
    for r in sorted(rows, key=lambda r: -abs(r["expected_gap"] - r["peer_abn_gap"])):
        print(f"  {r['peer']:<7}{r['peer_abn_gap']:>+11.2%}{r['expected_gap']:>+10.2%}"
              f"{r['expected_gap'] - r['peer_abn_gap']:>+11.2%}{r['own_headlines']:>10}  {r['response_class']}")


# ---------------- score ----------------
def abn_ret(bars, spy, t0, t1, sgn):
    """sgn * (stock return - SPY return) between the first bars at/after t0 and t1 (within tolerance); None if missing."""
    e, x, se, sx = gw.at(bars, t0), gw.at(bars, t1), gw.at(spy, t0), gw.at(spy, t1)
    if None in (e, x, se, sx):
        return None
    return sgn * ((x / e - 1) - (sx / se - 1))


def score_one(sig, peer, leader, spy, close, nxt):
    """Outcome dict. Signed in the leader's abnormal gap direction (positive = continued the leader's way).
    nxt = {"peer": (close, next_close), "leader": (...), "spy": (...)} from daily bars."""
    d, sgn = sig["session_date"], 1 if sig["leader_abn_gap"] > 0 else -1
    t0 = gw.ny_utc(d, PARAMS["entry"])
    ts = {"1030": gw.ny_utc(d, "10:30"), "1200": gw.ny_utc(d, "12:00"), "close": close - pd.Timedelta(minutes=5)}
    out = {"signal_id": sig["id"], "direction": "up" if sgn > 0 else "down"}
    for k, t in ts.items():
        out[f"peer_abn_{k}"] = abn_ret(peer, spy, t0, t, sgn)
        out[f"leader_abn_{k}"] = abn_ret(leader, spy, t0, t, sgn)
    for who in ("peer", "leader"):
        out[f"{who}_abn_next"] = sgn * ((nxt[who][1] / nxt[who][0] - 1) - (nxt["spy"][1] / nxt["spy"][0] - 1))
    return out


def fetch_next_closes(symbols, date, next_date):
    """{symbol: (close on date, close on next_date)} from daily bars; symbols lacking either are omitted."""
    d = gw.fetch_daily(symbols, gw.ny_utc(date, "00:00"), gw.ny_utc(next_date, "23:59"))
    out = {}
    for s, df in d.items():
        c = df.set_index(pd.to_datetime(df["t"]).dt.tz_convert(NY).dt.date.astype(str))["c"]
        if date in c.index and next_date in c.index:
            out[s] = (float(c[date]), float(c[next_date]))
    return out


def cmd_score(db_path, now=None, date=None):
    import exchange_calendars as xcals
    gw.load_env()
    now = now or pd.Timestamp.now(tz="UTC")
    cal, db, n = xcals.get_calendar("XNYS"), connect(db_path), 0
    if date:
        replay_now(date)   # must be a real session
    todo = db.execute("SELECT * FROM signals WHERE id NOT IN (SELECT signal_id FROM outcomes) AND (? IS NULL OR session_date=?) "
                      "ORDER BY id", (date, date)).fetchall()
    cache = {}
    for sig in todo:
        d = sig["session_date"]
        close = cal.session_close(pd.Timestamp(d))
        nd = cal.next_session(pd.Timestamp(d))
        if close > now or cal.session_close(nd) > now:   # also needs the next close: no partial outcomes
            continue
        nds = str(nd.date())
        mins = lambda s: cache.setdefault((s, d), gw.fetch_minutes(s, d))
        if d not in cache:
            cache[d] = fetch_next_closes(sorted({r["peer"] for r in todo if r["session_date"] == d} |
                                                {r["leader"] for r in todo if r["session_date"] == d} | {"SPY"}), d, nds)
        daily = cache[d]
        pb, lb, sb = mins(sig["peer"]), mins(sig["leader"]), mins("SPY")
        if pb.empty or lb.empty or sb.empty or not {sig["peer"], sig["leader"], "SPY"} <= set(daily):
            continue   # no data: write nothing, rescore later
        out = score_one(dict(sig), pb, lb, sb, close, {"peer": daily[sig["peer"]], "leader": daily[sig["leader"]], "spy": daily["SPY"]})
        out.update(created_utc=now.strftime("%Y-%m-%dT%H:%M:%SZ"), session_date=d, leader=sig["leader"], peer=sig["peer"],
                   signal_hash=sig["row_hash"])
        append(db, "outcomes", {c: out.get(c) for c in OUT_COLS})
        n += 1
    db.commit()
    print(f"{n} resultados nuevos")
    return n


# ---------------- report ----------------
def build_report(db, include_replay=False):
    df = pd.read_sql("SELECT s.session_date, s.leader, s.peer, s.response_class, s.own_headlines, s.forced, o.direction, "
                     "o.peer_abn_close FROM signals s LEFT JOIN outcomes o ON o.signal_id=s.id "
                     "WHERE s.replay=0 OR ?=1", db, params=(int(include_replay),))
    sc = df[(df["own_headlines"] == 0) & (df["forced"] == 0)].dropna(subset=["peer_abn_close"])
    L = ["# collateral: informe", "",
         "Retorno BRUTO, SIN COSTES: peer anormal (vs SPY) de 09:35 a cierre-5min, con signo en la direccion del gap del lider "
         "(positivo = el peer siguio al lider). Excluye peers con titulares propios y filas forzadas.",
         "No hay veredicto: la tesis aun no tiene regla pre-registrada. Solo estadistica descriptiva.", "",
         f"Filas totales: {len(df)} | puntuadas y elegibles: {len(sc)}", ""]
    L += ["| lider | clase | n | sesiones | media (bruto, sin costes) | t por dia |", "|---|---|---|---|---|---|"]
    for (dr, cl), g in sc.groupby(["direction", "response_class"]):
        ns = g["session_date"].nunique()
        if ns < PARAMS["min_sessions"]:
            L.append(f"| {dr} | {cl} | {len(g)} | {ns} | muestra insuficiente | - |")
        else:
            m = g.groupby("session_date")["peer_abn_close"].mean()
            L.append(f"| {dr} | {cl} | {len(g)} | {ns} | {g['peer_abn_close'].mean():+.3%} | {gw.tstat(m):.2f} |")
    return "\n".join(L) + "\n"


def cmd_report(db_path, verify=False, include_replay=False):
    db = connect(db_path)
    bad = {t: b for t in TABLES if (b := verify_chain(db, t)) is not None}
    if bad:
        print("CADENA ROTA (sin estadisticas): " + ", ".join(f"{t} id={b}" for t, b in bad.items()))
        return 1
    print(build_report(db, include_replay) + "\ncadenas: OK")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m bot.collateral", description="Observa dano colateral. Nunca opera.")
    ap.add_argument("cmd", choices=["peers", "scan", "score", "report"])
    ap.add_argument("--db", default=None, help="por defecto data/collateral/ledger.db (replay.db con --date)")
    ap.add_argument("--date", help="scan/score: repetir una sesion pasada YYYY-MM-DD (filas replay=1; BD replay.db)")
    ap.add_argument("--include-replay", action="store_true", help="report: incluir filas de replay")
    ap.add_argument("--force", action="store_true", help="scan: ignorar ventana horaria (no anula dia sin sesion)")
    ap.add_argument("--verify", action="store_true", help="report: las cadenas se verifican siempre")
    a = ap.parse_args(argv)
    a.db = a.db or f"{PARAMS['dir']}/{'replay' if a.date else 'ledger'}.db"
    if a.cmd == "peers":
        cmd_peers()
    elif a.cmd == "scan":
        cmd_scan(a.db, a.force, replay=a.date)
    elif a.cmd == "score":
        cmd_score(a.db, date=a.date)
    else:
        raise SystemExit(cmd_report(a.db, a.verify, a.include_replay))


if __name__ == "__main__":
    main()
