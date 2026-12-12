"""gapwatch: forward test of "overnight gaps without a news cause revert intraday; gaps with a cause do not".
OBSERVE ONLY: records signals and scores them afterwards. It never places orders (no trading endpoint is used;
the only non-data call is the read-only GET /v2/assets listing).

  python -m bot.gapwatch universe | scan [--force] | score | report [--verify]   (see docs/gapwatch.md)
"""
import argparse
import hashlib
import json
import os
import re
import sqlite3
import urllib.parse
import urllib.request
from pathlib import Path

import pandas as pd

from bot.intraday.data import NY
from bot.intraday.download import _get_json, alpaca_bars

PARAMS = {
    "dir": "data/gapwatch", "report": "results/gapwatch_report.md",
    "min_dollar_vol": 5e6, "min_price": 5.0, "min_gap": 0.04, "market_wide": 0.01,
    "feed": "sip", "data_delay_min": 15, "scan_end": "11:00", "entry": "09:35", "chunk": 100,
    "llm_model": "claude-haiku-5-5", "llm_min_conf": 0.6, "cik_map": "data/gapwatch/cik_map.json",
    "assets_url": "https://paper-api.alpaca.markets/v2/assets",   # read-only listing, no orders
    "cost_bps": [(2e7, 40), (1e8, 20), (float("inf"), 10)],        # fallback round-trip cost by median $vol
    "min_sessions": 60, "min_no_cause": 300, "min_t": 2.0, "min_cluster_sessions": 20,
    "max_gap": 0.40, "max_universe_age": 5, "news_chunk": 50, "tol_min": 5, "llm_timeout": 30,
    "sec_forms": ("8-K", "6-K", "10-Q", "10-K", "SC TO-T", "SC TO-I", "425"),   # (+ /A amendments) count as cause
    "exclude_names": ("ETF", "ETN", "Trust", "Fund", "ProShares", "Direxion", "2X", "3X", "Leveraged", "Inverse",
                      "Warrant", "Unit", "Right"),   # whole-word, case-insensitive match on the asset name
}
RULE_VERSION = "1"
DATA = "https://data.alpaca.markets"
EXITS = {"1030": "10:30", "1200": "12:00", "1555": "15:55"}
MOVE_RE = re.compile(r"\b(shares?|stocks?)\b.*\b(gap(s|ped|ping)?|jump(s|ed)?|surg(e|es|ed)|soar(s|ed)?|plung(e|es|ed)|"
                     r"tumbl(e|es|ed)|slid(e|es)|sink(s)?|rall(y|ies|ied)|climb(s|ed)?|drop(s|ped)?|fall(s)?|fell|"
                     r"higher|lower|up|down)\b|\bgap (up|down)\b|\b(top )?(gainers|losers)\b|\bpre-?market movers\b|"
                     r"\bstocks? (moving|making)\b|\btrading (higher|lower)\b|\bwhy is\b.*\bstock\b", re.I)


# ---------------- pure helpers ----------------
def gap(ref, prev):
    return ref / prev - 1


def abn_gap(g, spy_g):
    return g - spy_g


def is_price_move(headline: str) -> bool:
    return bool(MOVE_RE.search(headline or ""))


def assign_arm(llm, headlines, sec_filings, market_wide) -> str:
    """'cause' if market-wide day, an SEC filing, an LLM verdict of company/sector news (conf>=min), or (no LLM
    verdict only) any headline that is not a pure price-move description. Else 'no_cause'."""
    if market_wide or sec_filings:
        return "cause"
    if llm:
        ok = llm.get("cause") in ("company_news", "sector_or_macro") and float(llm.get("confidence", 0)) >= PARAMS["llm_min_conf"]
        return "cause" if ok else "no_cause"
    return "cause" if any(not is_price_move(h.get("headline", "")) for h in headlines) else "no_cause"


def fade_ret(entry, exit_, g):
    """Return of trading AGAINST the gap (reversion positive): gap up -> short, gap down -> long."""
    return -(1 if g > 0 else -1) * (exit_ / entry - 1)


def ny_utc(date, hhmm) -> pd.Timestamp:
    return pd.Timestamp(f"{date} {hhmm}", tz=NY).tz_convert("UTC")


def params_hash() -> str:
    p = {k: v for k, v in PARAMS.items() if k not in ("dir", "report")}
    return hashlib.sha256(json.dumps([p, RULE_VERSION], sort_keys=True, default=str).encode()).hexdigest()


def session_info(now: pd.Timestamp):
    """(session_label, open_utc, prev_close_utc, trading day and now in [09:31 + data delay, scan_end) NY)."""
    import exchange_calendars as xcals
    cal = xcals.get_calendar("XNYS")
    today = pd.Timestamp(now.tz_convert(NY).date())
    trading = cal.is_session(today)
    sess = today if trading else cal.date_to_session(today, direction="previous")
    op = cal.session_open(sess)
    prev = cal.session_close(cal.previous_session(sess))
    lo = op + pd.Timedelta(minutes=1 + PARAMS["data_delay_min"])
    return sess, op, prev, trading and lo <= now < ny_utc(sess.date(), PARAMS["scan_end"])


# ---------------- ledger ----------------
SIG_COLS = ["created_utc", "session_date", "symbol", "prev_close", "ref_price", "gap", "abn_gap", "median_dollar_vol",
            "arm", "scan_time_utc", "info_cutoff_utc", "feed_used", "n_headlines", "headlines_json", "market_wide", "sec_checked", "sec_filings_json", "llm_json",
            "llm_used", "llm_error", "is_adr", "forced", "params_json", "params_hash", "rule_version"]
OUT_COLS = ["signal_id", "signal_hash", "created_utc", "session_date", "symbol", "direction", "entry_0931", "entry_0935",
            "fade_0931_1030", "fade_0931_1200", "fade_0931_1555", "fade_0935_1030", "fade_0935_1200",
            "fade_0935_1555", "abn_0935_1030", "abn_0935_1200", "abn_0935_1555", "mae", "mfe", "spread_bps"]
INTS = {"n_headlines", "market_wide", "sec_checked", "llm_used", "llm_error", "is_adr", "forced", "signal_id"}


def _cols(cols):
    return ", ".join(c + (" INTEGER" if c in INTS else " TEXT" if c.endswith(
        ("_json", "_utc", "date", "symbol", "arm", "version", "direction", "hash", "feed_used")) else " REAL") for c in cols)


SCHEMA = f"""
CREATE TABLE IF NOT EXISTS signals(id INTEGER PRIMARY KEY, {_cols(SIG_COLS)}, prev_hash TEXT, row_hash TEXT, UNIQUE(session_date, symbol));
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


def row_hash(prev, content: dict) -> str:
    return hashlib.sha256((prev + json.dumps(content, sort_keys=True, separators=(",", ":"), default=str)).encode()).hexdigest()


def append(db, table, content: dict):
    last = db.execute(f"SELECT row_hash FROM {table} ORDER BY id DESC LIMIT 1").fetchone()
    prev = last[0] if last else ""
    cols = TABLES[table]
    db.execute(f"INSERT INTO {table}({','.join(cols)},prev_hash,row_hash) VALUES({','.join('?' * len(cols))},?,?)",
               [content[c] for c in cols] + [prev, row_hash(prev, content)])


def verify_chain(db, table):
    """First broken row id, or None."""
    prev = ""
    for r in db.execute(f"SELECT * FROM {table} ORDER BY id"):
        if r["prev_hash"] != prev or r["row_hash"] != row_hash(prev, {c: r[c] for c in TABLES[table]}):
            return r["id"]
        prev = r["row_hash"]
    return None


# ---------------- Alpaca fetch layer ----------------
def load_env():
    p = Path(".env.alpaca")
    if p.exists():
        for line in p.read_text().splitlines():
            k, _, v = line.strip().partition("=")
            if k in ("ALPACA_API_KEY_ID", "ALPACA_API_SECRET_KEY") and k not in os.environ:
                os.environ[k] = v.strip().strip("'\"")


def api(url, params=None):
    load_env()
    key, sec = os.environ.get("ALPACA_API_KEY_ID"), os.environ.get("ALPACA_API_SECRET_KEY")
    if not key or not sec:
        raise SystemExit("Faltan ALPACA_API_KEY_ID / ALPACA_API_SECRET_KEY (entorno o .env.alpaca)")
    q = ("?" + urllib.parse.urlencode(params)) if params else ""
    return _get_json(url + q, {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": sec}, urllib.request.urlopen)


def rfc(ts):
    return ts.tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ")


def paged(url, params, key):
    out, token = {}, None
    while True:
        d = api(url, dict(params, **({"page_token": token} if token else {})))
        for s, rows in (d.get(key) or {}).items():
            out.setdefault(s, []).extend(rows)
        token = d.get("next_page_token")
        if not token:
            return out


def chunks(xs, n):
    for i in range(0, len(xs), n):
        yield xs[i:i + n]


def fetch_assets():
    """{symbol: is_adr} of tradable common-stock-like assets (ETFs/ETNs/leveraged/warrants/units/rights dropped)."""
    bad = re.compile(r"\b(" + "|".join(PARAMS["exclude_names"]) + r")s?\b", re.I)
    rows = api(PARAMS["assets_url"], {"status": "active", "asset_class": "us_equity"})
    return {a["symbol"]: bool(re.search(r"\bADRs?\b|American Depositary", a.get("name") or "", re.I)) for a in sorted(
        rows, key=lambda a: a["symbol"]) if a.get("tradable") and a.get("exchange") in ("NYSE", "NASDAQ", "AMEX")
        and a["symbol"].isalpha() and a["symbol"].isupper() and not bad.search(a.get("name") or "")}


def fetch_daily(symbols, start, end):
    """{symbol: DataFrame(close, volume)} of daily bars in [start, end)."""
    out = {}
    for ch in chunks(symbols, 200):
        d = paged(f"{DATA}/v2/stocks/bars", {"symbols": ",".join(ch), "timeframe": "1Day", "start": rfc(start),
                  "end": rfc(end), "limit": 10000, "feed": PARAMS["feed"], "adjustment": "all"}, "bars")
        out.update({s: pd.DataFrame(r) for s, r in d.items()})
    return out


def choose_feed(open_utc):
    """Probe once; fall back from sip to iex ONLY on Alpaca's recent-SIP refusal. Used for every request of the run."""
    q = {"symbols": "SPY", "timeframe": "1Min", "start": rfc(open_utc), "end": rfc(open_utc + pd.Timedelta(minutes=2)),
         "limit": 10, "adjustment": "all", "feed": PARAMS["feed"]}
    try:
        paged(f"{DATA}/v2/stocks/bars", q, "bars")
    except RuntimeError as e:
        if PARAMS["feed"] == "sip" and "403" in str(e) and "recent" in str(e).lower():
            return "iex"
        raise
    return PARAMS["feed"]


def fetch_ref_prices(symbols, open_utc, feed):
    """{symbol: open of the 09:30 1-min bar}."""
    ref = {}
    for ch in chunks(symbols, PARAMS["chunk"]):
        bars = paged(f"{DATA}/v2/stocks/bars", {"symbols": ",".join(ch), "timeframe": "1Min", "start": rfc(open_utc),
                     "end": rfc(open_utc + pd.Timedelta(minutes=2)), "limit": 10000, "adjustment": "all", "feed": feed}, "bars")
        for s_, rows in bars.items():
            first = [r for r in rows if pd.Timestamp(r["t"]) == open_utc]
            if first:
                ref[s_] = first[0]["o"]
    return ref


def fetch_prev_close(symbols, prev_date, open_utc, feed):
    """{symbol: close of the previous session's daily bar}, fetched now with the same adjustment/feed as the ref bar."""
    out = {}
    for ch in chunks(symbols, PARAMS["chunk"]):
        bars = paged(f"{DATA}/v2/stocks/bars", {"symbols": ",".join(ch), "timeframe": "1Day", "start": rfc(ny_utc(prev_date, "00:00")),
                     "end": rfc(open_utc), "limit": 10000, "adjustment": "all", "feed": feed}, "bars")
        out.update({s_: rows[-1]["c"] for s_, rows in bars.items() if rows})
    return out


def before(items, key, cutoff):
    """No look-ahead: keep items whose timestamp field `key` is <= cutoff."""
    return [i for i in items if pd.Timestamp(i[key]) <= cutoff]


def fetch_news(symbols, start, end):  # end = info cutoff; {symbol: [articles]}, one article counts for each listed symbol
    out = {}
    for ch in chunks(symbols, PARAMS["news_chunk"]):
        token = None
        while True:
            d = api(f"{DATA}/v1beta1/news", dict({"symbols": ",".join(ch), "start": rfc(start), "end": rfc(end), "limit": 50,
                    "sort": "desc"}, **({"page_token": token} if token else {})))
            for n in d.get("news", []):
                for s_ in set(n.get("symbols") or []) & set(ch):
                    out.setdefault(s_, []).append({"t": n["created_at"], "source": n.get("source"), "headline": n["headline"]})
            token = d.get("next_page_token")
            if not token:
                break
    return out


def fetch_sec(symbol, since, ciks):
    """Filings of the allowed forms accepted since `since` (caller drops those after the cutoff); None if not checkable."""
    ua, cik = os.environ.get("SEC_USER_AGENT"), ciks.get(symbol)
    if not ua or not cik:
        return None
    url = f"https://data.sec.gov/submissions/CIK{int(cik):010d}.json"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": ua}), timeout=30) as r:
            rec = json.loads(r.read().decode())["filings"]["recent"]
    except Exception as e:
        if not getattr(fetch_sec, "warned", False):
            print(f"AVISO: SEC no disponible ({type(e).__name__}); filings no comprobados")
            fetch_sec.warned = True
        return None
    return [{"form": f, "accepted": a, "accession": n} for f, a, n in
            zip(rec["form"], rec["acceptanceDateTime"], rec["accessionNumber"])
            if f.removesuffix("/A") in PARAMS["sec_forms"] and pd.Timestamp(a) >= since]


def ask_llm(symbol, gap_, headlines):
    """One strict-JSON verdict from the headlines only. Raises on any failure (caller records llm_error)."""
    import anthropic
    text = "\n".join(f"- {h['t']} {h['headline']}" for h in headlines)
    prompt = (f"{symbol} opened {gap_:+.1%} vs the previous close. Using ONLY these headlines (no browsing), "
              f"decide what caused the gap. Ignore headlines that merely describe the price move itself (e.g. "
              f"'shares jump', 'stock gaps up', movers lists). If the headlines do not clearly explain it, answer "
              f"\"unclear\" rather than guess.\n{text}\n\nAnswer with JSON only: "
              '{"cause": "none"|"company_news"|"sector_or_macro"|"unclear", "confidence": 0-1, '
              '"evidence": "<=20 words"}')
    r = anthropic.Anthropic(timeout=PARAMS["llm_timeout"]).messages.create(
        model=PARAMS["llm_model"], max_tokens=200, temperature=0, messages=[{"role": "user", "content": prompt}])
    d = json.loads(re.search(r"\{.*\}", r.content[0].text, re.S).group(0))
    assert d["cause"] in ("none", "company_news", "sector_or_macro", "unclear")
    return {"cause": d["cause"], "confidence": float(d["confidence"]), "evidence": str(d.get("evidence", ""))[:200]}


# ---------------- commands ----------------
def cmd_universe(now=None):
    now = now or pd.Timestamp.now(tz="UTC")
    today = now.tz_convert(NY).normalize()
    assets = fetch_assets()
    syms = sorted(set(assets) | {"SPY"})
    daily = fetch_daily(syms, today - pd.Timedelta(days=50), today)   # only bars before today
    rows = []
    for s, df in daily.items():
        df = df.tail(30)
        if len(df) < 21:
            continue
        dv = float((df["c"] * df["v"]).iloc[-21:-1].median())   # prior 20 days (excl. last)
        if s == "SPY" or (dv >= PARAMS["min_dollar_vol"] and df["c"].iloc[-1] >= PARAMS["min_price"]):
            rows.append({"symbol": s, "median_dollar_vol": dv, "is_adr": int(assets.get(s, False))})
    p = Path(PARAMS["dir"]) / f"universe_{today.date()}.csv"
    p.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(p, index=False)
    print(f"universo: {len(rows)} simbolos -> {p}")


def load_universe(sess):
    """Symbol list + liquidity only; refuses a file older than max_universe_age sessions."""
    import exchange_calendars as xcals
    files = sorted(Path(PARAMS["dir"]).glob("universe_*.csv"))
    if not files:
        raise SystemExit("No hay universo: ejecuta `python -m bot.gapwatch universe`")
    d = pd.Timestamp(files[-1].stem[len("universe_"):])
    age = len(xcals.get_calendar("XNYS").sessions_in_range(d + pd.Timedelta(days=1), sess)) if d < sess else 0
    if age > PARAMS["max_universe_age"]:
        raise SystemExit(f"Universo {files[-1].name} demasiado antiguo ({age} sesiones > {PARAMS['max_universe_age']}): ejecuta `universe`")
    return pd.read_csv(files[-1]).set_index("symbol")


def cmd_scan(db_path, force=False, now=None):
    now = now or pd.Timestamp.now(tz="UTC")
    sess, op, prev_close_t, in_window = session_info(now)
    if force and now.tz_convert(NY).date() != sess.date():
        raise SystemExit("--force solo anula la ventana horaria; hoy no es sesion de mercado")
    if not in_window and not force:
        print(f"Fuera de ventana: solo se registran senales en dias de mercado entre 09:31 + {PARAMS['data_delay_min']} min "
              f"y {PARAMS['scan_end']} NY (ahora {now.tz_convert(NY):%Y-%m-%d %H:%M} NY). Usa --force para probar.")
        return 0
    sd = str(sess.date())
    db = connect(db_path)
    if db.execute("SELECT 1 FROM signals WHERE session_date=?", (sd,)).fetchone():
        print(f"sesion {sd}: ya hay senales; no se escribe nada")
        return 0
    uni = load_universe(sess)
    syms = list(uni.index)
    feed = choose_feed(op)
    if feed != PARAMS["feed"]:
        print(f"AVISO: feed {PARAMS['feed']} rechazado por recencia; usando {feed}")
    ref = fetch_ref_prices(syms, op, feed)
    pc = fetch_prev_close(syms, str(prev_close_t.tz_convert(NY).date()), op, feed)
    cutoff = ny_utc(sd, PARAMS["entry"])
    g = {s: gap(ref[s], pc[s]) for s in syms if s in ref and s in pc}
    bad = sorted(s for s, v in g.items() if abs(v) > PARAMS["max_gap"])
    print(f"cuarentena: {len(bad)} simbolos con |gap| > {PARAMS['max_gap']:.0%}: {bad}")
    for s in bad:
        del g[s]
    if "SPY" not in g:
        raise SystemExit("Sin precio de referencia de SPY")
    med = float(pd.Series(g).median())
    mw = int(abs(med) > PARAMS["market_wide"])
    cands = [s for s, v in g.items() if s != "SPY" and abs(abn_gap(v, g["SPY"])) >= PARAMS["min_gap"]]
    allnews = fetch_news(cands, prev_close_t, cutoff) if cands else {}
    mp = Path(PARAMS["cik_map"])
    ciks = json.loads(mp.read_text()) if mp.exists() else {}
    n = 0
    for s in cands:
        gv = g[s]
        ab = abn_gap(gv, g["SPY"])
        news = before(allnews.get(s, []), "t", cutoff)[:10]
        sec = fetch_sec(s, prev_close_t, ciks)
        sec = before(sec, "accepted", cutoff) if sec is not None else None
        llm, err = None, 0
        if news and os.environ.get("ANTHROPIC_API_KEY"):
            try:
                llm = ask_llm(s, gv, news)
            except Exception:
                err = 1
        arm = assign_arm(llm, news, sec, mw)
        append(db, "signals", {
            "created_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "session_date": sd, "symbol": s,
            "prev_close": float(pc[s]), "ref_price": float(ref[s]), "gap": gv, "abn_gap": ab,
            "median_dollar_vol": float(uni.at[s, "median_dollar_vol"]), "arm": arm, "scan_time_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "info_cutoff_utc": cutoff.strftime("%Y-%m-%dT%H:%M:%SZ"), "feed_used": feed, "n_headlines": len(news),
            "headlines_json": json.dumps(news), "market_wide": mw, "sec_checked": int(sec is not None),
            "sec_filings_json": json.dumps(sec or []), "llm_json": json.dumps(llm) if llm else None,
            "llm_used": int(llm is not None), "llm_error": err, "is_adr": int(uni.at[s, "is_adr"]), "forced": int(force),
            "params_json": json.dumps({k: PARAMS[k] for k in ("min_gap", "min_dollar_vol", "llm_model", "llm_min_conf", "data_delay_min")}),
            "params_hash": params_hash(), "rule_version": RULE_VERSION})
        n += 1
    db.commit()
    head = db.execute("SELECT row_hash FROM signals ORDER BY id DESC LIMIT 1").fetchone()
    print(f"sesion {sd} (feed {feed}): mediana gap universo {med:+.2%} (market_wide={mw}); {n} senales nuevas; "
          f"cabeza de cadena signals: {head[0] if head else '-'}")
    return n


def at(bars, t):
    """Open of the first 1-min bar in [t, t + tol_min], or None."""
    w = bars[(bars.index >= t) & (bars.index <= t + pd.Timedelta(minutes=PARAMS["tol_min"]))]
    return float(w["open"].iloc[0]) if len(w) else None


def score_one(sig, bars, spy, close=None):
    """Outcome dict (no spread) for one signal from minute-bar frames (UTC index, open/high/low).
    `close` = session close (UTC, from the calendar); the last exit is close - 5 min. Direction = sign of the abnormal gap."""
    d, g = sig["session_date"], sig["abn_gap"]
    close = close if close is not None else ny_utc(d, "16:00")
    out = {"signal_id": sig["id"], "direction": "up" if g > 0 else "down"}
    for tag, hhmm in (("0931", "09:31"), ("0935", "09:35")):
        out["entry_" + tag] = at(bars, ny_utc(d, hhmm))
        e, se = out["entry_" + tag], at(spy, ny_utc(d, hhmm))
        for xt, xh in EXITS.items():
            tx = close - pd.Timedelta(minutes=5) if xt == "1555" else ny_utc(d, xh)
            x, sx = at(bars, tx), at(spy, tx)
            ok = None not in (e, x)
            out[f"fade_{tag}_{xt}"] = fade_ret(e, x, g) if ok else None
            if tag == "0935":
                out[f"abn_0935_{xt}"] = out[f"fade_0935_{xt}"] + (1 if g > 0 else -1) * (sx / se - 1) \
                    if ok and None not in (se, sx) else None
    e = out["entry_0935"]
    out["mae"] = out["mfe"] = None
    if e:
        s = -(1 if g > 0 else -1)
        after = bars[bars.index >= ny_utc(d, "09:35")]
        r = pd.concat([s * (after["high"] / e - 1), s * (after["low"] / e - 1)])
        out["mae"], out["mfe"] = float(r.min()), float(r.max())
    return out


def fetch_spread_bps(symbol, date):
    try:
        d = api(f"{DATA}/v2/stocks/{symbol}/quotes", {"start": rfc(ny_utc(date, "09:35")), "end": rfc(ny_utc(date, "09:36")),
                "limit": 1000, "feed": PARAMS["feed"]})
        q = pd.DataFrame(d.get("quotes") or [])
        q = q[(q["bp"] > 0) & (q["ap"] >= q["bp"])]
        return float(((q["ap"] - q["bp"]) / ((q["ap"] + q["bp"]) / 2) * 1e4).median()) if len(q) else None
    except Exception:
        return None


def fetch_minutes(symbol, date):
    return alpaca_bars(symbol, "1m", ny_utc(date, "09:30"), ny_utc(date, "16:00"), feed=PARAMS["feed"])


def cmd_score(db_path, now=None):
    import exchange_calendars as xcals
    load_env()
    now = now or pd.Timestamp.now(tz="UTC")
    cal, db, n, spies = xcals.get_calendar("XNYS"), connect(db_path), 0, {}
    todo = db.execute("SELECT * FROM signals WHERE id NOT IN (SELECT signal_id FROM outcomes) ORDER BY id").fetchall()
    for sig in todo:
        d = sig["session_date"]
        close = cal.session_close(pd.Timestamp(d))
        if close > now:
            continue
        if d not in spies:
            spies[d] = fetch_minutes("SPY", d)
        bars = fetch_minutes(sig["symbol"], d)
        if bars.empty or spies[d].empty:   # no data: write nothing, rescore later
            continue
        out = score_one(dict(sig), bars, spies[d], close)
        out.update(created_utc=now.strftime("%Y-%m-%dT%H:%M:%SZ"), session_date=d, symbol=sig["symbol"],
                   signal_hash=sig["row_hash"], spread_bps=fetch_spread_bps(sig["symbol"], d))
        append(db, "outcomes", {c: out.get(c) for c in OUT_COLS})
        n += 1
    db.commit()
    print(f"{n} resultados nuevos")
    return n


# ---------------- report ----------------
def cost_bps(dv, spread):
    return spread if spread is not None and spread == spread else next(c for lim, c in PARAMS["cost_bps"] if dv < lim)


def tstat(m):
    if len(m) < PARAMS["min_cluster_sessions"] or m.std() == 0:
        return float("nan")
    return float(m.mean() / (m.std() / len(m) ** 0.5))


def cluster_t(df, col):
    return tstat(df.groupby("session_date")[col].mean())


def diff_t(a, b, col):
    """Day-clustered t of (mean a - mean b) over the days where both populations exist."""
    return tstat((a.groupby("session_date")[col].mean() - b.groupby("session_date")[col].mean()).dropna())


def load_joined(db):
    return pd.read_sql("SELECT s.id, s.session_date, s.symbol, s.arm, s.gap, s.median_dollar_vol, s.params_hash, s.is_adr, "
                       "s.forced, o.direction, o.fade_0935_1555 AS gross, o.spread_bps "
                       "FROM signals s LEFT JOIN outcomes o ON o.signal_id=s.id", db)


def build_report(db):
    """Verdict is evaluated once, on the first min_sessions sessions (by date) of non-forced, non-ADR signals."""
    df = load_joined(db)
    pre = df[(df["forced"] == 0) & (df["is_adr"] == 0)]
    days = sorted(pre["session_date"].unique())
    frozen = len(days) >= PARAMS["min_sessions"]
    pre = pre[pre["session_date"].isin(days[:PARAMS["min_sessions"]])]
    sc = pre.dropna(subset=["gross"]).copy()
    unsc = ", ".join(f"{a}={int(x.isna().sum())}" for a, x in pre.groupby("arm")["gross"]) or "0"
    L = ["# gapwatch report", "", f"Sesiones en la muestra: {len(days[:PARAMS['min_sessions']])} (congelada: {frozen}) | senales: {len(pre)} | "
         f"puntuadas: {len(sc)} | sin puntuar por brazo: {unsc} | excluidas (forzadas/ADR): {len(df) - len(pre)}", ""]
    if sc.empty:
        L += ["Sin resultados puntuados todavia.", "", "VEREDICTO PRE-REGISTRADO: insufficient evidence, keep collecting"]
        return "\n".join(L) + "\n"
    sc["net"] = sc["gross"] - [cost_bps(v, s) / 1e4 for v, s in zip(sc["median_dollar_vol"], sc["spread_bps"])]
    L += ["| arm | dir | N | gross mean | gross median | net mean | net median | hit | t (net, clustered) |",
          "|---|---|---|---|---|---|---|---|---|"]
    for (arm, dr), g in sc.groupby(["arm", "direction"]):
        L.append(f"| {arm} | {dr} | {len(g)} | {g.gross.mean():+.3%} | {g.gross.median():+.3%} | {g.net.mean():+.3%} | "
                 f"{g.net.median():+.3%} | {(g.net > 0).mean():.0%} | {cluster_t(g, 'net'):.2f} |")
    lg = sc[sc.direction == "down"]
    nc, ca = lg[lg.arm == "no_cause"], lg[lg.arm == "cause"]
    diff = nc.net.mean() - ca.net.mean() if len(nc) and len(ca) else float("nan")
    L += ["", f"Diferencia no_cause - cause (net medio, solo largos): {diff:+.3%}, t agrupado por dia {diff_t(nc, ca, 'net'):.2f}",
          "", "Peores 5 operaciones (net):"]
    L += [f"- {r.session_date} {r.symbol} {r.arm} {r.net:+.2%}" for r in sc.nsmallest(5, "net").itertuples()]
    if not frozen:
        v = "insufficient evidence, keep collecting (solo estadisticas descriptivas)"
    elif pre["params_hash"].nunique() > 1:
        v = "RECHAZADO: mas de un params_hash en la muestra evaluada"
    else:
        met = (len(sc[sc.arm == "no_cause"]) >= PARAMS["min_no_cause"] and len(nc) and nc.net.mean() > 0
               and cluster_t(nc, "net") > PARAMS["min_t"] and diff > 0)
        v = "CUMPLIDOS" if met else "NO CUMPLIDOS"
    L += ["", "VEREDICTO PRE-REGISTRADO: " + v]
    return "\n".join(L) + "\n"


def cmd_report(db_path, verify=False):
    db = connect(db_path)
    if verify:
        bad = {t: b for t in TABLES if (b := verify_chain(db, t)) is not None}
        if bad:
            print("CADENA ROTA (sin veredicto): " + ", ".join(f"{t} id={b}" for t, b in bad.items()))
            return 1
    txt = build_report(db) + ("\nverify: OK\n" if verify else "")
    Path(PARAMS["report"]).parent.mkdir(parents=True, exist_ok=True)
    Path(PARAMS["report"]).write_text(txt)
    print(txt)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m bot.gapwatch", description="Observa y puntua gaps. Nunca opera.")
    ap.add_argument("cmd", choices=["universe", "scan", "score", "report"])
    ap.add_argument("--db", default=f"{PARAMS['dir']}/ledger.db")
    ap.add_argument("--force", action="store_true", help="scan: ignorar ventana horaria (no anula dia sin sesion)")
    ap.add_argument("--verify", action="store_true", help="report: recomputar cadenas hash")
    a = ap.parse_args(argv)
    if a.cmd == "universe":
        cmd_universe()
    elif a.cmd == "scan":
        cmd_scan(a.db, a.force)
    elif a.cmd == "score":
        cmd_score(a.db)
    else:
        raise SystemExit(cmd_report(a.db, a.verify))


if __name__ == "__main__":
    main()
