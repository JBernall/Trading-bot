"""analyst: forward-test instrument for an AI analyst in the US extended-hours session.
When a large LEADER stock moves >= 4% (SPY-abnormal) after the close or before the open, an LLM judges which of its related
stocks (candidates) will keep moving the same way until the next 09:30 open. Every judgement is logged BEFORE the outcome and
scored next morning against the mechanical baseline "take all candidates in the leader's direction".
OBSERVE ONLY: Alpaca market-data GET requests (+ one optional POST to an LLM endpoint). It never places, modifies or cancels orders.

  python -m bot.analyst watch | ingest FILE | score | report      (see docs/analyst.md)
"""
import argparse
import hashlib
import json
import os
import random
import sqlite3
import time
import urllib.request
from pathlib import Path

import pandas as pd

from bot import collateral as co
from bot import gapwatch as gw
from bot.intraday.data import NY

PARAMS = {
    "dir": "data/analyst", "trigger": 0.04, "min_bars": 5, "bar_window_min": 15, "data_delay_min": 15, "feed": "sip",
    "adjustment": "split", "min_corr": 0.45, "high_corr": 0.60, "max_headlines": 8, "ingest_deadline": "09:25",
    "ollama_url": "http://localhost:11434/api/generate", "ollama_model": "qwen2.5:7b", "ollama_timeout": 120,
    "anthropic_url": "https://api.anthropic.com/v1/messages", "anthropic_model": "claude-sonnet-5-5", "anthropic_timeout": 120,
    "min_interval": 1.1, "chunk": 100, "loop_sleep": 60, "min_nights": 20, "min_nights_verdict": 40, "min_t": 2.0, "min_with_bps": 60,
}
RULE_VERSION = "1"
PROMPT = """You are an equity analyst working in the US extended-hours session (after-hours 16:00-20:00 New York, pre-market 04:00-09:30). A large LEADER stock has just moved sharply versus SPY. Across all such triggers its related stocks (the candidates) do NOT drift on average until the next 09:30 regular-session open (about zero): many leader moves fade or are idiosyncratic. Only when the leader's move holds and carries real information for the group do the candidates keep moving the same way.

For EVERY candidate decide, in the leader's direction and until the next 09:30 open:
- "with": the candidate will move in the leader's direction
- "against": the candidate will move opposite to the leader's direction
- "skip": no clear edge
expected_bps: your expected move of the candidate relative to SPY until the next 09:30 open, in basis points, signed in the leader's direction (positive = same direction as the leader). confidence: 0 to 1.
Reason like an analyst: what the leader's news is probably about; whether it carries information for this candidate or only for the broad market; whether the candidate already priced it in (move_pct versus the leader's move); whether its price is stale (minutes_since_last_trade, thin dollar_volume_20d); the candidate's own news (n_headlines); the broad market (spy_move_pct). Be selective: reserve "with" for cases where you have a real reason; skip when unsure.
Reply with JSON only, no other text: {"thesis": "<max 20 words>", "verdicts": [{"symbol": "...", "action": "with|against|skip", "expected_bps": 0, "confidence": 0.0}]}
Give one verdict per candidate."""
PROMPT_HASH = hashlib.sha256(PROMPT.encode()).hexdigest()
CRITERION = ("Pre-registered criterion: the analyst adds value if the within-trigger difference (with - skip) is > 0 with "
             "night-clustered t > 2 AND the \"with\" mean exceeds 60 bps gross (rough cost of crossing an extended-hours spread "
             "once and exiting at the auction). Do not evaluate before 40 nights with at least one \"with\".")
MIN = pd.Timedelta(minutes=1)
REQS = [0]
_last = [0.0]


# ---------------- Alpaca layer (GET only, throttled below 60 requests/min) ----------------
def _api(url, params=None):
    wait = PARAMS["min_interval"] - (time.monotonic() - _last[0])
    if wait > 0:
        time.sleep(wait)
    _last[0] = time.monotonic()
    REQS[0] += 1
    return gw.api(url, params)


def _paged(url, params, key):
    out, token = {}, None
    while True:
        d = _api(url, dict(params, **({"page_token": token} if token else {})))
        for s, rows in (d.get(key) or {}).items():
            out.setdefault(s, []).extend(rows)
        token = d.get("next_page_token")
        if not token:
            return out


def _frame(rows):
    df = pd.DataFrame(rows)
    idx = pd.DatetimeIndex(pd.to_datetime(df["t"], utc=True))
    return pd.DataFrame({"open": df["o"].values, "high": df["h"].values, "low": df["l"].values,
                         "close": df["c"].values, "volume": df["v"].values}, index=idx)


def get_bars(symbols, start, end):
    """{symbol: 1-min DataFrame (UTC index; open/high/low/close/volume)} for bars stamped in [start, end)."""
    out = {}
    for ch in gw.chunks(sorted(set(symbols)), PARAMS["chunk"]):
        d = _paged(f"{gw.DATA}/v2/stocks/bars", {"symbols": ",".join(ch), "timeframe": "1Min", "start": gw.rfc(start),
                   "end": gw.rfc(end), "limit": 10000, "adjustment": PARAMS["adjustment"], "feed": PARAMS["feed"]}, "bars")
        out.update({s: _frame(r) for s, r in d.items() if r})
    return out


_REFS = {}


def get_refs(symbols, close):
    """{symbol: close of the last 1-min bar before the regular close (the 15:59 bar) within 15 min of it}; cached per close."""
    cache = _REFS.setdefault(close, {})
    miss = [s for s in symbols if s not in cache]
    if miss:
        for s, df in get_bars(miss, close - 15 * MIN, close).items():
            cache[s] = float(df["close"].iloc[-1])
    return {s: cache[s] for s in symbols if s in cache}


def get_news(symbols, start, end):
    """{symbol: [{t, headline}]} stamped in [start, end]; one article counts for each listed symbol (batched)."""
    out = {}
    for ch in gw.chunks(sorted(set(symbols)), gw.PARAMS["news_chunk"]):
        token = None
        while True:
            d = _api(f"{gw.DATA}/v1beta1/news", dict({"symbols": ",".join(ch), "start": gw.rfc(start), "end": gw.rfc(end),
                     "limit": 50, "sort": "desc"}, **({"page_token": token} if token else {})))
            for n in d.get("news", []):
                for s in set(n.get("symbols") or []) & set(ch):
                    out.setdefault(s, []).append({"t": n["created_at"], "headline": n["headline"]})
            token = d.get("next_page_token")
            if not token:
                break
    return out


def get_quotes(symbols, start, end):
    """{symbol: (bid, ask)} last valid quote stamped in [start, end); {} if unavailable (context only)."""
    try:
        d = _paged(f"{gw.DATA}/v2/stocks/quotes", {"symbols": ",".join(sorted(set(symbols))), "start": gw.rfc(start),
                   "end": gw.rfc(end), "limit": 10000, "feed": PARAMS["feed"]}, "quotes")
    except Exception:
        return {}
    out = {}
    for s, rows in d.items():
        ok = [r for r in rows if r.get("bp", 0) > 0 and r.get("ap", 0) >= r["bp"]]
        if ok:
            out[s] = (float(ok[-1]["bp"]), float(ok[-1]["ap"]))
    return out


def get_names(symbols):
    """{symbol: (name, sector)}: local cache, then the EDGAR pilot submissions, then the Alpaca assets name (sector may be '')."""
    p = Path(PARAMS["dir"]) / "names.json"
    cache = json.loads(p.read_text()) if p.exists() else {}
    miss = [s for s in symbols if s not in cache]
    if miss:
        for f in Path("data/edgar_pilot/sub").glob("*.json"):
            try:
                d = json.loads(f.read_text())
            except Exception:
                continue
            for t in d.get("tickers") or []:
                if t in miss and t not in cache:
                    cache[t] = [d.get("name"), d.get("sicDescription")]
        miss = [s for s in miss if s not in cache]
        if miss:
            try:
                for a in _api(gw.PARAMS["assets_url"], {"status": "active", "asset_class": "us_equity"}):
                    if a["symbol"] in miss:
                        cache[a["symbol"]] = [a.get("name"), ""]
                cache.update({s: ["", ""] for s in miss if s not in cache})
            except Exception:
                pass
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(cache))
    return {s: tuple(cache.get(s, ["", ""])) for s in symbols}


# ---------------- pure helpers ----------------
def window(now, force=False):
    """Active extended-hours window at `now`, or None. AH: close+2min..20:00 NY (event date = next session);
    PM: 04:00..09:25 NY of a session day (event date = today). force ignores the hour limits (never the session day)."""
    import exchange_calendars as xcals
    cal = xcals.get_calendar("XNYS")
    d = pd.Timestamp(now.tz_convert(NY).date())
    if not cal.is_session(d):
        return None
    cl = cal.session_close(d)
    ah_end = min(gw.ny_utc(d.date(), "20:00"), cl + pd.Timedelta(hours=4))
    pm_lo, pm_end = gw.ny_utc(d.date(), "04:00"), gw.ny_utc(d.date(), PARAMS["ingest_deadline"])
    if cl + 2 * MIN <= now < ah_end or (force and now >= cl):
        return {"kind": "AH", "event_date": str(cal.next_session(d).date()), "close": cl, "end": ah_end}
    if pm_lo <= now < pm_end or (force and now < cal.session_open(d)):
        return {"kind": "PM", "event_date": str(d.date()), "close": cal.session_close(cal.previous_session(d)), "end": pm_end}
    return None


def usable(df, cutoff, tmin):
    """Complete extended-session bars only: stamped >= tmin (after the closing cross) and ending by the cutoff."""
    if df is None or df.empty:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"], index=pd.DatetimeIndex([], tz="UTC"))
    return df[(df.index >= tmin) & (df.index <= cutoff - MIN)]


def last_close(df, asof):
    """(price, stamp) of the last bar stamped <= asof, or (None, None)."""
    w = df[df.index <= asof] if df is not None and len(df) else None
    return (float(w["close"].iloc[-1]), w.index[-1]) if w is not None and len(w) else (None, None)


def detect_triggers(bars, refs, cutoff, tmin, leaders):
    """Leaders whose last price (bars stamped <= cutoff-1min, after tmin) is >= 4% from the 15:59 close in SPY-abnormal terms,
    with >= 5 one-minute bars in the last 15 minutes. bars/refs include SPY. Sorted by |abnormal move|."""
    out = []
    spy = usable(bars.get("SPY"), cutoff, tmin)
    if "SPY" not in refs:
        return out
    for l in leaders:
        u = usable(bars.get(l), cutoff, tmin)
        w = u[u.index >= cutoff - PARAMS["bar_window_min"] * MIN]
        if l not in refs or len(w) < PARAMS["min_bars"]:
            continue
        asof = w.index[-1]
        sp, _ = last_close(spy, asof)
        if sp is None:
            continue
        lm, sm = float(w["close"].iloc[-1]) / refs[l] - 1, sp / refs["SPY"] - 1
        if abs(lm - sm) >= PARAMS["trigger"]:
            out.append({"leader": l, "asof": asof, "leader_move": lm, "spy_move": sm, "abn": lm - sm, "n_bars": len(w)})
    return sorted(out, key=lambda t: -abs(t["abn"]))


def situation_hash(sit):
    return hashlib.sha256(json.dumps(sit, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def build_situation(event_date, kind, trig, cands, cbars, crefs, news, names, close):
    """The blind-test task JSON (same fields as scripts/ai_analyst_tasks.py) plus per-candidate context.
    Nothing stamped after trig['asof'] is used (bars and headlines). cands: DataFrame(peer, corr, peer_dollar_vol)."""
    l, asof, tmin = trig["leader"], trig["asof"], close + MIN
    nm = lambda s: tuple(names.get(s) or ("", ""))
    ntime = lambda t: pd.Timestamp(t).tz_convert(NY)
    hl = lambda s: sorted((pd.Timestamp(h["t"]), h["headline"]) for h in news.get(s, [])
                          if close < pd.Timestamp(h["t"]) <= asof)
    heads = hl(l)[-PARAMS["max_headlines"]:]
    out, ctx = [], {}
    for r in cands.itertuples():
        px, ts = last_close(cbars.get(r.peer)[cbars[r.peer].index >= tmin] if r.peer in cbars else None, asof)
        ref = crefs.get(r.peer)
        mv = (px / ref - 1) * 100 if px is not None and ref else None
        out.append({"symbol": r.peer, "name": nm(r.peer)[0], "sector": nm(r.peer)[1],
                    "relation": "high correlation" if r.corr >= PARAMS["high_corr"] else "moderate correlation",
                    "corr_250d": round(float(r.corr), 4), "move_pct": None if mv is None else round(mv, 4),
                    "minutes_since_last_trade": None if ts is None else int((asof - ts) // MIN),
                    "dollar_volume_20d": round(float(r.peer_dollar_vol)), "n_headlines": len(hl(r.peer))})
        ctx[r.peer] = {"price": px, "last_trade_utc": None if ts is None else ts.strftime("%Y-%m-%dT%H:%M:%SZ")}
    random.Random(f"{event_date}_{l}").shuffle(out)   # as in the blind test: no ordering by correlation
    sit = {"task_id": f"{event_date}_{l}", "leader": l, "name": nm(l)[0], "sector": nm(l)[1],
           "session": "after-hours" if kind == "AH" else "pre-market", "T_new_york": f"{ntime(asof):%H:%M}",
           "leader_move_pct": round(trig["leader_move"] * 100, 4), "spy_move_pct": round(trig["spy_move"] * 100, 4),
           "has_headlines": bool(heads),
           "leader_headlines": [{"time_ny": f"{ntime(t):%m-%d %H:%M}", "headline": h} for t, h in heads], "candidates": out}
    return sit, ctx


def prompt_for(sit):
    return PROMPT + "\n\nSITUATION:\n" + json.dumps(sit, indent=1)


def parse_verdicts(raw, symbols):
    """(thesis, [verdict per symbol]). Missing candidate -> skip; invalid JSON -> every candidate 'error'; bad action -> skip."""
    try:
        d = raw if isinstance(raw, dict) else json.loads(raw[raw.index("{"):raw.rindex("}") + 1])
        by = {str(v.get("symbol")): v for v in d["verdicts"] if isinstance(v, dict)}
        assert isinstance(d["verdicts"], list)
        thesis = str(d.get("thesis", ""))[:300]
    except Exception:
        return "", [{"symbol": s, "action": "error", "expected_bps": None, "confidence": None} for s in symbols]
    out = []
    for s in symbols:
        v = by.get(s) or {}
        act = v.get("action")
        try:
            bps, conf = float(v.get("expected_bps", 0)), min(1.0, max(0.0, float(v.get("confidence", 0))))
        except (TypeError, ValueError):
            bps, conf = 0.0, 0.0
        out.append({"symbol": s, "action": act, "expected_bps": bps, "confidence": conf} if act in ("with", "against", "skip")
                   else {"symbol": s, "action": "skip", "expected_bps": 0.0, "confidence": 0.0})
    return thesis, out


# ---------------- backends ----------------
def _post(url, body, headers, timeout):
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def choose_backend():
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    try:
        with urllib.request.urlopen(PARAMS["ollama_url"].replace("/api/generate", "/api/tags"), timeout=1) as r:
            if any(m.get("name", "").startswith(PARAMS["ollama_model"]) for m in json.loads(r.read().decode()).get("models", [])):
                return "ollama"
    except Exception:
        pass
    return "file"


def judge(sit, backend):
    """One analyst call. Returns {thesis, verdicts, backend, model, prompt_hash}; pending for `file`; 'error' verdicts on any failure."""
    syms = [c["symbol"] for c in sit["candidates"]]
    prompt = prompt_for(sit)
    meta = {"backend": backend, "prompt_hash": hashlib.sha256(prompt.encode()).hexdigest()}
    if backend == "file":
        return dict(meta, model=None, thesis=None, verdicts=[{"symbol": s, "action": "pending", "expected_bps": None,
                                                              "confidence": None} for s in syms])
    model = PARAMS["ollama_model"] if backend == "ollama" else PARAMS["anthropic_model"]
    try:
        if backend == "ollama":
            raw = _post(PARAMS["ollama_url"], {"model": model, "prompt": prompt, "format": "json", "stream": False,
                        "options": {"temperature": 0}}, {}, PARAMS["ollama_timeout"])["response"]
        else:   # only the instructions and the situation JSON leave the machine
            body = {"model": model, "max_tokens": 2000, "temperature": 0, "messages": [{"role": "user", "content": prompt}]}
            raw = _post(PARAMS["anthropic_url"], body, {"x-api-key": os.environ["ANTHROPIC_API_KEY"],
                        "anthropic-version": "2023-06-01"}, PARAMS["anthropic_timeout"])["content"][0]["text"]
    except Exception as e:
        print(f"AVISO: backend {backend} fallo ({type(e).__name__}); filas con action=error")
        raw = None
    thesis, verdicts = parse_verdicts(raw if raw is not None else "", syms)
    return dict(meta, model=model, thesis=thesis, verdicts=verdicts)


# ---------------- ledger ----------------
TEXT = {"created_utc", "event_date", "stage", "leader", "candidate", "session", "situation_hash", "relation", "last_trade_utc",
        "action", "thesis", "backend", "model", "prompt_hash", "scan_time_utc", "asof_utc", "feed", "params_hash",
        "rule_version", "signal_hash", "entry_utc", "exit_utc", "status"}
INTS = {"leader_dir", "minutes_since_last_trade", "n_headlines", "baseline", "forced", "replay", "data_delay_min", "signal_id"}
SIG_COLS = ["created_utc", "event_date", "stage", "leader", "candidate", "session", "leader_dir", "leader_move_pct", "spy_move_pct",
            "situation_hash", "relation", "corr_250d", "cand_move_pct", "cand_price", "last_trade_utc",
            "minutes_since_last_trade", "cand_bid", "cand_ask", "cand_spread_bps", "dollar_volume_20d", "n_headlines", "action",
            "expected_bps", "confidence", "thesis", "backend", "model", "prompt_hash", "scan_time_utc", "asof_utc",
            "data_delay_min", "feed", "baseline", "forced", "replay", "params_hash", "rule_version"]
OUT_COLS = ["signal_id", "signal_hash", "created_utc", "event_date", "leader", "candidate", "stage", "status", "leader_dir",
            "entry_utc", "exit_utc", "entry_px", "exit_px", "raw_bps", "spy_bps", "abn_bps", "signed_abn_bps", "signed_raw_bps",
            "spread_bps"]
TABLES = {"signals": SIG_COLS, "outcomes": OUT_COLS}
_cols = lambda cols: ", ".join(c + (" INTEGER" if c in INTS else " TEXT" if c in TEXT else " REAL") for c in cols)
SCHEMA = f"""
CREATE TABLE IF NOT EXISTS signals(id INTEGER PRIMARY KEY, {_cols(SIG_COLS)}, prev_hash TEXT, row_hash TEXT, UNIQUE(event_date, leader, candidate, stage));
CREATE TABLE IF NOT EXISTS outcomes(id INTEGER PRIMARY KEY, {_cols(OUT_COLS)}, prev_hash TEXT, row_hash TEXT, UNIQUE(signal_id));
""" + "".join(f"CREATE TRIGGER IF NOT EXISTS {t}_no_{o.lower()} BEFORE {o} ON {t} BEGIN SELECT RAISE(ABORT, 'append-only'); END;"
              for t in TABLES for o in ("UPDATE", "DELETE"))


def connect(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def _norm(c, v):
    """Value as stored by SQLite for the column type, so the hash recomputed from a read-back row is identical."""
    if v is None:
        return None
    return int(v) if c in INTS else str(v) if c in TEXT else float(v)


def append(db, table, content):
    content = {c: _norm(c, content.get(c)) for c in TABLES[table]}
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


def params_hash():
    return hashlib.sha256(json.dumps([PARAMS, RULE_VERSION, PROMPT_HASH], sort_keys=True, default=str).encode()).hexdigest()


def stamp(t):
    return None if t is None else pd.Timestamp(t).tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------- watch ----------------
def pending_dir(replay):
    return Path(PARAMS["dir"]) / "pending" / ("replay" if replay else "")


def print_trigger(sit, res, trig):
    print(f"\n=== LIDER {sit['leader']} ({sit['name'] or '?'}) - {sit['session']}, T {sit['T_new_york']} NY ===")
    print(f"  movimiento {sit['leader_move_pct']:+.2f}% (SPY {sit['spy_move_pct']:+.2f}%, anormal {trig['abn'] * 100:+.2f}%)")
    for h in sit["leader_headlines"]:
        print(f"  titular {h['time_ny']}: {h['headline']}")
    if not sit["leader_headlines"]:
        print("  sin titulares hasta asof")
    print(f"  tesis ({res['backend']}/{res['model'] or '-'}): {res['thesis'] or '(pendiente de analista)'}")
    v = {x["symbol"]: x for x in res["verdicts"]}
    print(f"  {'cand':<7}{'relacion':<10}{'corr':>6}{'mov %':>8}{'min':>6}  {'accion':<8}{'esperado':>9}{'conf':>6}")
    for c in sit["candidates"]:
        x = v[c["symbol"]]
        f = lambda val, fmt: "-" if val is None else format(val, fmt)
        print(f"  {c['symbol']:<7}{c['relation'].split()[0]:<10}{c['corr_250d']:>6.2f}{f(c['move_pct'], '+.2f'):>8}"
              f"{f(c['minutes_since_last_trade'], 'd'):>6}  {x['action']:<8}{f(x['expected_bps'], '+.0f'):>9}{f(x['confidence'], '.2f'):>6}")


def run_pass(db_path, now, backend, replay=False, force=False, peers_dir=None):
    """One scan pass as of `now`. Returns the number of new triggers logged."""
    real = pd.Timestamp.now(tz="UTC")
    w = window(now, force)
    if w is None:
        print(f"Fuera de ventana: solo 16:02-20:00 y 04:00-09:25 NY en dias de mercado (ahora {now.tz_convert(NY):%Y-%m-%d %H:%M} NY).")
        return 0
    delay = 0 if replay else PARAMS["data_delay_min"]
    cutoff = (now - delay * MIN).floor("min")
    close, tmin, ev = w["close"], w["close"] + MIN, w["event_date"]
    if cutoff < tmin + PARAMS["min_bars"] * MIN:
        print(f"Esperando datos: con {delay} min de retraso aun no hay {PARAMS['min_bars']} barras de sesion extendida.")
        return 0
    pe = co.load_peers(pd.Timestamp(ev), peers_dir)
    pe = pe[pe["corr"] >= PARAMS["min_corr"]]
    leaders = sorted(pe["leader"].unique())
    db = connect(db_path)
    done = {r[0] for r in db.execute("SELECT DISTINCT leader FROM signals WHERE event_date=?", (ev,))}
    todo = [l for l in leaders if l not in done]
    refs = get_refs(todo + ["SPY"], close)
    bars = get_bars(todo + ["SPY"], cutoff - PARAMS["bar_window_min"] * MIN, cutoff)
    trigs = detect_triggers(bars, refs, cutoff, tmin, todo)
    for trig in trigs:
        l, asof = trig["leader"], trig["asof"]
        cands = pe[pe["leader"] == l].sort_values("corr", ascending=False)
        syms = list(cands["peer"])
        cbars = get_bars(syms, close - 15 * MIN, asof + MIN)
        crefs = {s: float(df[(df.index >= close - 15 * MIN) & (df.index < close)]["close"].iloc[-1]) for s, df in cbars.items()
                 if len(df[(df.index >= close - 15 * MIN) & (df.index < close)])}
        news = get_news([l] + syms, close, asof)
        sit, ctx = build_situation(ev, w["kind"], trig, cands, cbars, crefs, news, get_names([l] + syms), close)
        quotes = get_quotes(syms, asof - 5 * MIN, asof + MIN)
        res = judge(sit, backend)
        h = situation_hash(sit)
        if backend == "file":
            pdir = pending_dir(replay)
            pdir.mkdir(parents=True, exist_ok=True)
            (pdir / f"{ev}_{l}.json").write_text(json.dumps(sit, indent=1))
            (pdir / f"{ev}_{l}.txt").write_text(
                prompt_for(sit) + f"\n\n=== META (not part of the prompt) ===\nreply with the JSON above, plus the fields "
                f"\"event_date\": \"{ev}\", \"leader\": \"{l}\", \"situation_hash\": \"{h}\", optional \"model\"; then run: "
                f"python -m bot.analyst ingest <file.json>\n")
        v = {x["symbol"]: x for x in res["verdicts"]}
        sc = {c["symbol"]: c for c in sit["candidates"]}
        for s in syms:
            bid, ask = quotes.get(s, (None, None))
            c, x = sc[s], v[s]
            append(db, "signals", {
                "created_utc": stamp(real), "event_date": ev, "stage": "judge", "leader": l, "candidate": s,
                "session": sit["session"], "leader_dir": 1 if trig["abn"] > 0 else -1, "leader_move_pct": sit["leader_move_pct"],
                "spy_move_pct": sit["spy_move_pct"], "situation_hash": h, "relation": c["relation"], "corr_250d": c["corr_250d"],
                "cand_move_pct": c["move_pct"], "cand_price": ctx[s]["price"], "last_trade_utc": ctx[s]["last_trade_utc"],
                "minutes_since_last_trade": c["minutes_since_last_trade"], "cand_bid": bid, "cand_ask": ask,
                "cand_spread_bps": (ask - bid) / ((ask + bid) / 2) * 1e4 if bid else None,
                "dollar_volume_20d": c["dollar_volume_20d"], "n_headlines": c["n_headlines"], "action": x["action"],
                "expected_bps": x["expected_bps"], "confidence": x["confidence"], "thesis": res["thesis"],
                "backend": res["backend"], "model": res["model"], "prompt_hash": res["prompt_hash"], "scan_time_utc": stamp(real),
                "asof_utc": stamp(asof), "data_delay_min": delay, "feed": PARAMS["feed"], "baseline": 1, "forced": int(force),
                "replay": int(replay), "params_hash": params_hash(), "rule_version": RULE_VERSION})
        db.commit()
        print_trigger(sit, res, trig)
    print(f"\npasada {now.tz_convert(NY):%Y-%m-%d %H:%M} NY, evento {ev}: {len(trigs)} disparos nuevos, {REQS[0]} peticiones. "
          f"Instrumento de medida, no consejo; no opera.")
    return len(trigs)


def cmd_watch(db_path, backend=None, once=False, date=None, at="16:30", force=False):
    replay = bool(date)
    backend = backend or choose_backend()
    if replay:
        now = gw.ny_utc(date, at)
        if now > pd.Timestamp.now(tz="UTC"):
            raise SystemExit("--date/--at debe estar en el pasado")
    print(f"backend: {backend}" + (f" | REPLAY {date} {at} NY (db {db_path})" if replay else ""))
    while True:
        if not replay:
            now = pd.Timestamp.now(tz="UTC")
        w = window(now, force)
        try:
            run_pass(db_path, now, backend, replay, force)
        except RuntimeError as e:
            if once:
                raise
            print(f"AVISO: pasada fallida ({e}); se reintenta")
        if once or replay or w is None or pd.Timestamp.now(tz="UTC") >= w["end"]:
            return
        time.sleep(PARAMS["loop_sleep"])


# ---------------- ingest ----------------
def cmd_ingest(path, db_path=None, now=None):
    """Append the analyst's verdict rows for a pending situation. Returns (ok, message); nothing is ever updated."""
    now = now or pd.Timestamp.now(tz="UTC")
    try:
        v = json.loads(Path(path).read_text())
        ev, l, h = v["event_date"], v["leader"], v["situation_hash"]
    except Exception:
        return False, "fichero de veredicto ilegible o sin event_date/leader/situation_hash"
    dbs = [db_path] if db_path else [f"{PARAMS['dir']}/ledger.db", f"{PARAMS['dir']}/replay.db"]
    for p in dbs:
        if not Path(p).exists():
            continue
        db = connect(p)
        rows = db.execute("SELECT * FROM signals WHERE event_date=? AND leader=? AND stage='judge' AND action='pending'",
                          (ev, l)).fetchall()
        if rows:
            break
    else:
        return False, f"no hay situacion pendiente para {ev} {l}"
    replay = bool(rows[0]["replay"])
    sf = pending_dir(replay) / f"{ev}_{l}.json"
    if rows[0]["situation_hash"] != h or not sf.exists() or situation_hash(json.loads(sf.read_text())) != h:
        return False, "rechazado: el hash de la situacion no coincide"
    if not replay and now >= gw.ny_utc(ev, PARAMS["ingest_deadline"]):
        return False, f"rechazado por tardio: despues de {PARAMS['ingest_deadline']} NY del {ev}"
    if db.execute("SELECT 1 FROM signals WHERE event_date=? AND leader=? AND stage='ingest'", (ev, l)).fetchone():
        return False, "rechazado: ya hay un veredicto ingerido para esta situacion"
    thesis, ver = parse_verdicts(v, [r["candidate"] for r in rows])
    by = {x["symbol"]: x for x in ver}
    for r in rows:
        x = by[r["candidate"]]
        row = {c: r[c] for c in SIG_COLS} | {"stage": "ingest", "created_utc": stamp(now), "action": x["action"],
               "expected_bps": x["expected_bps"], "confidence": x["confidence"], "thesis": thesis, "backend": "file",
               "model": str(v.get("model") or "external"), "scan_time_utc": stamp(now)}
        append(db, "signals", row)
    db.commit()
    return True, f"ingeridas {len(rows)} filas para {ev} {l}"


# ---------------- score ----------------
def score_one(row, cb, sb, open_utc):
    """Outcome dict or None if data is missing. Entry = open of the first bar >= asof+2min; exit = open of the first bar in
    [09:30, 09:35]. SPY at the candidate's entry/exit bar stamps (bar open, else previous close). Signed in the leader's direction."""
    if cb.empty or sb.empty:
        return None
    t0 = pd.Timestamp(row["asof_utc"]) + 2 * MIN
    xs = cb[(cb.index >= open_utc) & (cb.index <= open_utc + 5 * MIN)]
    if xs.empty or sb.empty or sb.index[-1] < open_utc:
        return None
    base = {"signal_id": row["id"], "signal_hash": row["row_hash"], "event_date": row["event_date"], "leader": row["leader"],
            "candidate": row["candidate"], "stage": row["stage"], "leader_dir": row["leader_dir"], "spread_bps": None}
    es = cb[(cb.index >= t0) & (cb.index <= xs.index[0])]
    if es.empty:
        return base | {"status": "no_fill"}
    spy = lambda t: float(sb["open"].loc[t]) if t in sb.index else (float(sb[sb.index < t]["close"].iloc[-1]) if (sb.index < t).any() else None)
    te, tx = es.index[0], xs.index[0]
    se, sx = spy(te), spy(tx)
    if None in (se, sx):
        return None
    pe, px = float(es["open"].iloc[0]), float(xs["open"].iloc[0])
    raw, sp = (px / pe - 1) * 1e4, (sx / se - 1) * 1e4
    d = row["leader_dir"]
    return base | {"status": "ok", "entry_utc": stamp(te), "exit_utc": stamp(tx), "entry_px": pe, "exit_px": px, "raw_bps": raw,
                   "spy_bps": sp, "abn_bps": raw - sp, "signed_abn_bps": d * (raw - sp), "signed_raw_bps": d * raw}


def cmd_score(db_path, now=None, date=None):
    import exchange_calendars as xcals
    gw.load_env()
    now = now or pd.Timestamp.now(tz="UTC")
    cal, db, n, wait = xcals.get_calendar("XNYS"), connect(db_path), 0, 0
    todo = db.execute("SELECT * FROM signals WHERE id NOT IN (SELECT signal_id FROM outcomes) AND (? IS NULL OR event_date=?) "
                      "ORDER BY id", (date, date)).fetchall()
    for ev in sorted({r["event_date"] for r in todo}):
        rows = [r for r in todo if r["event_date"] == ev]
        op = cal.session_open(pd.Timestamp(ev))
        if now < op + (5 + PARAMS["data_delay_min"] + 2) * MIN:   # 09:30 bar + tolerance + SIP delay
            print(f"{ev}: aun sin datos del 09:30-09:35 (con retraso SIP); no se escribe nada")
            wait += len(rows)
            continue
        t0 = min(pd.Timestamp(r["asof_utc"]) for r in rows) + 2 * MIN
        bars = get_bars({r["candidate"] for r in rows} | {"SPY"}, t0 - MIN, op + 6 * MIN)
        for r in rows:
            out = score_one(dict(r), bars.get(r["candidate"], pd.DataFrame()), bars.get("SPY", pd.DataFrame()), op)
            if out is None:
                wait += 1
                continue
            append(db, "outcomes", dict(out, created_utc=stamp(now)))
            n += 1
    db.commit()
    print(f"{n} resultados nuevos; {wait} filas sin puntuar (faltan datos; se reintentan). {REQS[0]} peticiones.")
    return n


# ---------------- report ----------------
def tstat(m):
    """t of the mean of per-night means (needs >= 2 nights and nonzero spread)."""
    m = pd.Series(m).dropna()
    return float(m.mean() / (m.std() / len(m) ** 0.5)) if len(m) >= 2 and m.std() > 0 else float("nan")


def night_t(df, col):
    return tstat(df.groupby("event_date")[col].mean())


def paired_diff(df, a="with", b="skip", col="v"):
    """Within-trigger mean(a) - mean(b), for triggers having scored rows of both; returns (n_triggers, mean diff, night-clustered t)."""
    g = df[df["act"].isin([a, b])].groupby(["event_date", "leader", "act"])[col].mean().unstack()
    if a not in g or b not in g:
        return 0, float("nan"), float("nan")
    d = (g[a] - g[b]).dropna()
    return len(d), float(d.mean()) if len(d) else float("nan"), tstat(d.groupby(level="event_date").mean())


def load_frame(db, include_replay=False):
    df = pd.read_sql("SELECT s.event_date, s.leader, s.candidate, s.session, s.stage, s.action AS act, s.replay, s.forced, "
                     "o.status, o.signed_abn_bps AS v FROM signals s LEFT JOIN outcomes o ON o.signal_id=s.id "
                     "WHERE ?=1 OR (s.replay=0 AND s.forced=0)", db, params=(int(include_replay),))
    return df[(df["status"] == "ok") & df["v"].notna()]


def build_report(db, include_replay=False):
    sc = load_frame(db, include_replay)
    base = sc[sc["stage"] == "judge"]
    an = sc[sc["act"].isin(["with", "against", "skip"])].copy()
    an["v"] = an["v"].where(an["act"] != "against", -an["v"])   # sign-adjusted: what the 'against' calls would have earned
    nights = base["event_date"].nunique()
    L = ["# analyst: informe (bruto, sin costes ni horquilla)", "",
         "Retorno SPY-anormal de la entrada (primera barra >= asof+2min) al open de 09:30, con signo en la direccion del lider; "
         "en bps. 'against' va con signo cambiado. Solo estadistica descriptiva hasta cumplir el criterio.",
         f"Noches: {nights} | disparos: {base.groupby(['event_date', 'leader']).ngroups} | filas baseline puntuadas: {len(base)}"
         + (" | INCLUYE REPLAY/FORZADAS" if include_replay else "")]
    if nights < PARAMS["min_nights"]:
        L.append(f"muestra insuficiente ({nights} < {PARAMS['min_nights']} noches): t no se interpreta")
    L += ["", "| sesion | grupo | filas | noches | media bps (bruto, sin costes ni horquilla) | t por noche |", "|---|---|---|---|---|---|"]
    for ses, lab in (("all", "todas"), ("after-hours", "after-hours"), ("pre-market", "pre-market")):
        pick = lambda d: d if ses == "all" else d[d["session"] == ses]
        for name, d in (("baseline (todos)", pick(base)), ("analista with", pick(an[an["act"] == "with"])),
                        ("analista skip", pick(an[an["act"] == "skip"])), ("analista against (signo cambiado)", pick(an[an["act"] == "against"]))):
            L.append(f"| {lab} | {name} | {len(d)} | {d['event_date'].nunique()} | " +
                     (f"{d['v'].mean():+.1f} | {night_t(d, 'v'):.2f} |" if len(d) else "- | - |"))
        n, m, t = paired_diff(pick(an))
        L.append(f"| {lab} | diferencia with - skip (mismo disparo) | {n} disparos | - | " + (f"{m:+.1f} | {t:.2f} |" if n else "- | - |"))
    n, m, t = paired_diff(an)
    nw = an[an["act"] == "with"]["event_date"].nunique()
    L += ["", CRITERION, ""]
    if nw < PARAMS["min_nights_verdict"]:
        L.append(f"VEREDICTO: no evaluable todavia ({nw}/{PARAMS['min_nights_verdict']} noches con al menos un 'with').")
    else:
        wm = an[an["act"] == "with"]["v"].mean()
        ok = n and m > 0 and t > PARAMS["min_t"] and wm > PARAMS["min_with_bps"]
        L.append(f"VEREDICTO: {'CUMPLIDO' if ok else 'NO CUMPLIDO'} (with-skip {m:+.1f} bps, t {t:.2f}; media with {wm:+.1f} bps)")
    return "\n".join(L) + "\n"


def cmd_report(db_path, include_replay=False):
    db = connect(db_path)
    bad = {t: b for t in TABLES if (b := verify_chain(db, t)) is not None}
    if bad:
        print("CADENA ROTA (sin estadisticas): " + ", ".join(f"{t} id={b}" for t, b in bad.items()))
        return 1
    print(build_report(db, include_replay) + "\ncadenas: OK")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m bot.analyst", description="Analista IA en sesion extendida. Nunca opera.")
    ap.add_argument("cmd", choices=["watch", "ingest", "score", "report"])
    ap.add_argument("file", nargs="?", help="ingest: fichero de veredicto JSON")
    ap.add_argument("--db", default=None, help="por defecto data/analyst/ledger.db (replay.db con --date)")
    ap.add_argument("--date", help="watch: repetir esa noche (fecha NY del reloj); score: filtrar por fecha de evento")
    ap.add_argument("--at", default="16:30", help="watch --date: hora NY HH:MM")
    ap.add_argument("--backend", choices=["ollama", "anthropic", "file"])
    ap.add_argument("--once", action="store_true", help="watch: una sola pasada")
    ap.add_argument("--force", action="store_true", help="watch: ignorar limites horarios (filas forced=1)")
    ap.add_argument("--include-replay", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd != "ingest":
        a.db = a.db or f"{PARAMS['dir']}/{'replay' if a.date else 'ledger'}.db"
    if a.cmd == "watch":
        cmd_watch(a.db, a.backend, a.once, a.date, a.at, a.force)
    elif a.cmd == "ingest":
        ok, msg = cmd_ingest(a.file, a.db)
        print(msg)
        raise SystemExit(0 if ok else 1)
    elif a.cmd == "score":
        cmd_score(a.db, date=a.date)
    else:
        raise SystemExit(cmd_report(a.db, a.include_replay))


if __name__ == "__main__":
    main()
