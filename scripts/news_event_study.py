#!/usr/bin/env python
"""News event study: how much abnormal move REMAINS for a slow trader entering >= 1 min after a headline?

Re-run everything from cache with one command:
    .venv/bin/python scripts/news_event_study.py --stage all --cap 600
Stages: news (download headlines) -> events (typing/dedupe/sampling) -> bars (download 1m bars) -> analyze (report).

Credentials are read from .env.alpaca inside this script and are never printed or written.

A-PRIORI EXPECTED SIGNS (fixed before looking at any return; returns are signed by these):
  ceo_cfo_departure(-) ceo_cfo_appointment(+) guidance_raise(+) guidance_cut(-) earnings_beat(+) earnings_miss(-)
  contract_win(+) fda_approval(+) fda_rejection(-) offering_dilution(-) buyback(+) acquisition_target(+)
  analyst_upgrade(+) analyst_downgrade(-) price_target_raise(+) price_target_cut(-) investigation_lawsuit(-)
  short_report(-) dividend_cut(-) dividend_raise(+) partnership(+)
(The brief lists 21 types; they are all below. Typing is regex on the HEADLINE only, no LLM.)

Cost ASSUMPTIONS (round trip, bps): low-liquidity tercile 60, mid 25, high 8. Second pass: max(assumption,
2*median(|close-open|/close) of entry-minute bars per liquidity tercile/variant/delay).
Abnormal = stock return - SPY return over the same clock interval (beta = 1 assumed, no SPY hedge costs).
"""
import argparse
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "news_pilot"
NEWS_DIR = DATA / "news"
RES = ROOT / "results"
NY = "America/New_York"
NEWS_START, NEWS_END = pd.Timestamp("2026-04-01", tz="UTC"), pd.Timestamp("2026-11-21", tz="UTC")  # end exclusive
# NOTE: the Alpaca news API returns nothing before 2026-04-29 for this account, so the brief's 2024-01-01 start and
# 2026-01-01 split are impossible. Split fixed a priori at 2026-08-01 instead.
SPLIT = pd.Timestamp("2026-08-01", tz=NY)
SEED = 42
MIN = 60_000_000_000
RATE_PER_MIN = 150  # global request budget (limit is ~200/min; stay well under)
HNAMES = ["+30m", "+2h", "close D0", "close D+1", "close D+3", "close D+5"]
DELAYS = (1, 5, 30)
VARIANTS = ("A", "B")
COST_ASSUMED = {"low": 60.0, "mid": 25.0, "high": 8.0}

# ------------------------------------------------------------------ typing
# type -> (sign, [regex...]); headline only, case-insensitive.
TYPES = {
    "ceo_cfo_departure": (-1, [
        r"\b(ceo|cfo|chief executive|chief financial)\b.*\b(resign|steps? down|stepping down|departure|departs|retire|"
        r"terminated|ousted|to leave|leaves|exit|fired)",
        r"\b(ceo|cfo|chief executive officer|chief financial officer)\b.*\b(transition|succession)\b"]),
    "ceo_cfo_appointment": (+1, [
        r"\b(appoints?|names?|hires?|elects?|promotes?|announces appointment of|welcomes?)\b.*\b(new )?(ceo|cfo|chief executive|"
        r"chief financial)\b"]),
    "guidance_raise": (+1, [
        r"\b(raises?|boosts?|lifts?|increases?|hikes?|ups)\b.*\b(guidance|outlook|forecast)\b",
        r"\b(guidance|outlook|forecast)\b.*\b(raised|increased|boosted|lifted)\b"]),
    "guidance_cut": (-1, [
        r"\b(lowers?|cuts?|reduces?|trims?|slashes?|withdraws?|suspends?)\b.*\b(guidance|outlook|forecast)\b",
        r"\b(guidance|outlook|forecast)\b.*\b(lowered|cut|reduced|withdrawn|slashed)\b"]),
    "earnings_beat": (+1, [
        r"\b(beats?|tops?|exceeds?|surpass(es)?|above (analyst )?(estimates|expectations)|better[- ]than[- ]expected)\b.*"
        r"\b(eps|earnings|quarter|q[1-4]|revenue|sales|results|estimates|profit)\b",
        r"\b(eps|earnings|revenue|sales|results)\b.*\b(beats?|tops?|exceeds?|surpass(es)?|above (estimates|expectations)|"
        r"better[- ]than[- ]expected)\b"]),
    "earnings_miss": (-1, [
        r"\b(misses|missed|falls? short|lags|disappoints?|below (analyst )?(estimates|expectations)|"
        r"worse[- ]than[- ]expected|lower[- ]than[- ]expected)\b.*\b(eps|earnings|quarter|q[1-4]|revenue|sales|results|"
        r"estimates|profit)\b",
        r"\b(eps|earnings|revenue|sales|results)\b.*\b(misses|missed|falls? short|lags|disappoints?|below (estimates|"
        r"expectations)|worse[- ]than[- ]expected|lower[- ]than[- ]expected)\b"]),
    "contract_win": (+1, [
        r"\b(awarded|wins?|secures?|lands?|receives?|signs?|inks?|announces?)\b.*\b(contract|contracts|purchase order|"
        r"task order)\b"]),
    "fda_approval": (+1, [
        r"\bfda\b.*\b(approv\w*|clears?|clearance|grants?)\b", r"\b(approved|cleared) by (the )?fda\b"]),
    "fda_rejection": (-1, [
        r"complete response letter", r"\bcrl\b", r"\bclinical hold\b", r"\bfda\b.*\b(rejects?|refuses?|declines?)\b",
        r"\brefuse[- ]to[- ]file\b", r"\b(fails?|failed|misses|missed|did not meet|does not meet)\b.*\b(primary )?"
        r"(endpoint|endpoints)\b"]),
    "offering_dilution": (-1, [
        r"\bprices?\b.*\boffering\b", r"\bannounces? pricing of\b", r"\bpublic offering\b", r"\bregistered direct\b",
        r"\bat[- ]the[- ]market\b", r"\bconvertible (senior )?notes\b", r"\bprivate placement\b.*\b(shares|common)\b"]),
    "buyback": (+1, [
        r"\b(share|stock) (repurchase|buyback)\b", r"\bbuyback\b", r"\brepurchase (program|authorization|plan)\b",
        r"\b(repurchase|buy back)s? (up to|of up to)\b"]),
    "acquisition_target": (+1, [
        r"\b(to be|agrees? to be|agreed to be) (acquired|bought|purchased|taken private)\b",
        r"\bgo(ing)?[- ]private\b", r"\btake[- ]private\b",
        r"\b(receives?|rejects?) (an? )?(unsolicited |non-binding |takeover |buyout |acquisition )+(offer|proposal|bid)\b",
        r"\btakeover (offer|bid)\b"]),
    "analyst_upgrade": (+1, [r"\bupgrades?\b", r"\bupgraded\b"]),
    "analyst_downgrade": (-1, [r"\bdowngrades?\b", r"\bdowngraded\b"]),
    "price_target_raise": (+1, [
        r"\b(raises?|lifts?|boosts?|increases?|hikes?)\b.*\bprice (target|objective)\b", r"\bprice target (raised|increased)\b"]),
    "price_target_cut": (-1, [
        r"\b(lowers?|cuts?|slashes?|reduces?|trims?)\b.*\bprice (target|objective)\b", r"\bprice target (lowered|cut|reduced)\b"]),
    "investigation_lawsuit": (-1, [
        r"\b(sec|doj|ftc|department of justice)\b.*\b(probe|investigation|subpoena|inquiry|charges|sues?|lawsuit)\b",
        r"\bsubpoena\b", r"\bunder investigation\b", r"\bsued by\b", r"\bfiles? (a )?(lawsuit|suit)\b",
        r"\b(antitrust|criminal) (probe|investigation|lawsuit|charges)\b"]),
    "short_report": (-1, [
        r"\bshort[- ]seller\b", r"\bshort (report|attack|position)\b", r"\b(hindenburg|muddy waters|citron|scorpion capital|"
        r"spruce point|fuzzy panda|culper|kerrisdale|grizzly research|viceroy|wolfpack|bonitas|iceberg research|"
        r"gotham city|blue orca|morpheus research|fraud discovery institute)\b"]),
    "dividend_cut": (-1, [
        r"\b(cuts?|suspends?|eliminates?|reduces?|lowers?|omits?|slashes?|halts?)\b.*\bdividend\b"]),
    "dividend_raise": (+1, [
        r"\b(raises?|increases?|boosts?|hikes?|lifts?)\b.*\bdividend\b"]),
    "partnership": (+1, [
        r"\bpartners? with\b", r"\bpartnership (with|between)\b", r"\bcollaborat(es?|ion) with\b",
        r"\bstrategic (partnership|alliance|collaboration)\b", r"\bteams? up with\b", r"\bjoins? forces\b",
        r"\b(signs?|enters?|inks?|announces?)\b.*\b(partnership|collaboration|alliance)\b"]),
}
TYPES = {k: (s, [re.compile(p, re.I) for p in ps]) for k, (s, ps) in TYPES.items()}
SPAM = re.compile(
    r"\b(rosen law|pomerantz|levi (&|and) korsinsky|bragar|faruqi|schall|gross law|kessler topaz|bernstein liebhard|"
    r"hagens berman|block (&|and) leviton|robbins geller|glancy|kahn swick|johnson fistel|rigrodsky|portnoy|"
    r"bronstein|howard g\. smith|law offices|class action lawsuit|securities class action|lead plaintiff|"
    r"investors? who lost|investors? (alert|reminder)|shareholders? (alert|reminder)|encourages? (investors|shareholders)|"
    r"reminds? (investors|shareholders)|on behalf of (investors|shareholders|purchasers)|investigat\w+ on behalf|"
    r"securities fraud|llp|pllc|esq\b|losses? in excess|recover(y)? (your )?losses|"
    r"investors? (are )?encouraged|deadline (alert|approaching|reminder)|shareholder rights|"
    r"contact (the|our) firm|wolf haldenstein|the schall|class period)\b", re.I)
TICKER = re.compile(r"^[A-Z]{1,5}$")


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# ------------------------------------------------------------------ http
def load_creds():
    env = {}
    for line in (ROOT / ".env.alpaca").read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.replace("export ", "").strip()] = v.strip().strip("'\"")
    return {"APCA-API-KEY-ID": env["ALPACA_API_KEY_ID"], "APCA-API-SECRET-KEY": env["ALPACA_API_SECRET_KEY"]}


class Limiter:
    def __init__(self, per_min):
        self.iv, self.lock, self.next = 60.0 / per_min, threading.Lock(), 0.0

    def wait(self):
        with self.lock:
            now = time.monotonic()
            t = max(now, self.next)
            self.next = t + self.iv
        time.sleep(max(0.0, t - now))


LIM = Limiter(RATE_PER_MIN)
_HEADERS = None


class ApiError(Exception):
    def __init__(self, code, body=""):
        super().__init__(f"HTTP {code}: {body[:160]}")
        self.code = code


def get_json(url, retries=8):
    global _HEADERS
    if _HEADERS is None:
        _HEADERS = load_creds()
    for attempt in range(retries):
        LIM.wait()
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=_HEADERS), timeout=60) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(15 + 10 * attempt)
                continue
            if e.code >= 500:
                time.sleep(min(60, 2 ** attempt))
                continue
            raise ApiError(e.code, e.read().decode(errors="replace")) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            time.sleep(min(60, 2 ** attempt))
    raise ApiError(-1, "too many retries")


rfc = lambda ts: ts.tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ")


def to_ns(idx):
    return pd.DatetimeIndex(idx).tz_convert("UTC").tz_localize(None).as_unit("ns").asi8


# ------------------------------------------------------------------ news
_news_n = [0]


def fetch_news_month(start):
    path = NEWS_DIR / f"{start:%Y-%m}.jsonl"
    if path.exists():
        return
    end = min(start + pd.offsets.MonthBegin(1), NEWS_END)
    items, token, pages = [], None, 0
    while True:
        q = {"start": rfc(start), "end": rfc(end), "limit": 50, "include_content": "false", "sort": "asc"}
        if token:
            q["page_token"] = token
        d = get_json("https://data.alpaca.markets/v1beta1/news?" + urllib.parse.urlencode(q))
        for n in d.get("news") or []:
            items.append({"id": n.get("id"), "headline": n.get("headline"), "created_at": n.get("created_at"),
                          "symbols": n.get("symbols"), "source": n.get("source")})
        pages += 1
        _news_n[0] += 1
        if _news_n[0] % 100 == 0:
            log(f"news pages fetched so far: {_news_n[0]}")
        token = d.get("next_page_token")
        if not token:
            break
    NEWS_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(json.dumps(i) for i in items))
    tmp.rename(path)
    log(f"news {start:%Y-%m}: {len(items)} items, {pages} pages")


def stage_news():
    NEWS_DIR.mkdir(parents=True, exist_ok=True)
    months = list(pd.date_range(NEWS_START, NEWS_END - pd.Timedelta(days=1), freq="MS", tz="UTC"))
    with ThreadPoolExecutor(4) as ex:
        list(ex.map(fetch_news_month, months))


# ------------------------------------------------------------------ events
def load_news():
    rows = []
    for f in sorted(NEWS_DIR.glob("*.jsonl")):
        for line in f.read_text().splitlines():
            if line.strip():
                rows.append(json.loads(line))
    return pd.DataFrame(rows)


ADJ_PT = re.compile(r"\b(adjusts?|changes?|revises?|updates?)\b.*\bprice (target|objective)\b.*?\bto\b\W*([A-Za-z$\u20ac\u00a3]*)\s*([\d.,]+).*?\bfrom\b\W*"
                    r"([A-Za-z$\u20ac\u00a3]*)\s*([\d.,]+)", re.I)


def classify(h):
    hits = [t for t, (_, ps) in TYPES.items() if any(p.search(h) for p in ps)]
    m = ADJ_PT.search(h)  # "Adjusts Price Target on X to $43 From $60": direction from the numbers
    if m:
        try:
            new_, old_ = float(m.group(4).replace(",", "")), float(m.group(6).replace(",", ""))
            if new_ > old_:
                hits.append("price_target_raise")
            elif new_ < old_:
                hits.append("price_target_cut")
        except ValueError:
            pass
    return list(dict.fromkeys(hits))


def stage_events(cap):
    nw = load_news()
    drops = {"raw items": len(nw)}
    nw = nw.drop_duplicates("id")
    drops["unique ids"] = len(nw)
    nw["created_at"] = pd.to_datetime(nw["created_at"], utc=True)
    nw = nw[(nw.created_at >= NEWS_START) & (nw.created_at < NEWS_END)]
    one = nw["symbols"].apply(lambda s: isinstance(s, list) and len(s) == 1)
    drops["dropped: not exactly one symbol"] = int((~one).sum())
    nw = nw[one].copy()
    nw["symbol"] = nw["symbols"].str[0]
    ok = nw["symbol"].apply(lambda s: bool(TICKER.match(s or "")))
    drops["dropped: symbol not plain US ticker"] = int((~ok).sum())
    nw = nw[ok]
    spam = nw["headline"].fillna("").apply(lambda h: bool(SPAM.search(h)))
    drops["dropped: law-firm spam / shareholder-rights"] = int(spam.sum())
    nw = nw[~spam].copy()
    drops["single-symbol clean headlines"] = len(nw)
    nw["types"] = nw["headline"].fillna("").apply(classify)
    untyped = nw["types"].apply(len) == 0
    drops["dropped: matches no type"] = int(untyped.sum())
    nw = nw[~untyped]
    signs = nw["types"].apply(lambda ts: {TYPES[t][0] for t in ts})
    mixed = signs.apply(len) > 1
    drops["dropped: opposite-sign multi-type"] = int(mixed.sum())
    nw = nw[~mixed]
    drops["typed headlines (unique)"] = len(nw)
    ev = nw.explode("types").rename(columns={"types": "type"})
    ev["sign"] = ev["type"].map(lambda t: TYPES[t][0])
    ev = ev.sort_values("created_at")
    pool_counts = ev.groupby("type").size()
    # dedupe: first headline per (symbol, type) within 3 trading days (anchored on the kept one)
    keep, last = [], {}
    for i, (sym, t, ts) in enumerate(zip(ev["symbol"], ev["type"], ev["created_at"])):
        d = ts.tz_convert(NY).date()
        k = (sym, t)
        if k in last and np.busday_count(last[k], d) < 3:
            continue
        last[k] = d
        keep.append(i)
    dd = ev.iloc[keep]
    drops["typed rows (event x type)"] = len(ev)
    drops["dropped: stale duplicate (same symbol+type within 3 trading days)"] = len(ev) - len(dd)
    rng = np.random.default_rng(SEED)
    parts = []
    for t, g in dd.groupby("type"):
        if len(g) > cap:
            g = g.iloc[np.sort(rng.choice(len(g), cap, replace=False))]
        parts.append(g)
    smp = pd.concat(parts).sort_values("created_at")
    drops[f"dropped: over cap ({cap}/type)"] = len(dd) - len(smp)
    drops["sampled event rows"] = len(smp)
    # appendix examples
    rng2 = np.random.default_rng(SEED + 1)
    ex = {}
    for t, g in ev.groupby("type"):
        ex[t] = g["headline"].iloc[rng2.choice(len(g), min(15, len(g)), replace=False)].tolist()
    DATA.mkdir(parents=True, exist_ok=True)
    smp[["id", "symbol", "type", "sign", "created_at", "headline", "source"]].to_csv(DATA / "events_sampled.csv", index=False)
    (DATA / "events_meta.json").write_text(json.dumps({
        "drops": drops, "pool": pool_counts.to_dict(), "dedup": dd.groupby("type").size().to_dict(),
        "sampled": smp.groupby("type").size().to_dict(), "examples": ex, "cap": cap,
        "sources": nw["source"].value_counts().head(8).to_dict()}, indent=1))
    log("events:", json.dumps(drops))
    log("per type pool/dedup/sampled:", {t: (int(pool_counts.get(t, 0)), int((dd["type"] == t).sum()),
                                           int((smp["type"] == t).sum())) for t in TYPES})


# ------------------------------------------------------------------ bars
def bars_dir():
    return DATA / ("bars_" + feed_name())


def feed_name():
    return (DATA / "feed.txt").read_text().strip()


def detect_feed():
    DATA.mkdir(parents=True, exist_ok=True)
    p = DATA / "feed.txt"
    if p.exists():
        return
    q = {"timeframe": "1Min", "start": "2025-03-10T14:00:00Z", "end": "2025-03-10T14:30:00Z", "limit": 5,
         "adjustment": "all", "feed": "sip"}
    try:
        get_json("https://data.alpaca.markets/v2/stocks/SPY/bars?" + urllib.parse.urlencode(q))
        p.write_text("sip")
        log("feed: sip accepted")
    except ApiError as e:
        p.write_text("iex")
        log(f"feed: sip refused ({e.code}); FALLING BACK TO IEX")


def fetch_bars(symbol, start, end):
    feed = feed_name()
    rows, token = [], None
    while True:
        q = {"timeframe": "1Min", "start": rfc(start), "end": rfc(end), "limit": 10000, "adjustment": "all", "feed": feed}
        if token:
            q["page_token"] = token
        d = get_json(f"https://data.alpaca.markets/v2/stocks/{symbol}/bars?" + urllib.parse.urlencode(q))
        rows += d.get("bars") or []
        token = d.get("next_page_token")
        if not token:
            break
    if not rows:
        return pd.DataFrame({"t": [], "o": [], "c": [], "v": []})
    df = pd.DataFrame(rows)
    return pd.DataFrame({"t": to_ns(pd.to_datetime(df["t"], utc=True)), "o": df["o"], "c": df["c"], "v": df["v"]})


def win_bounds(date):
    d = pd.Timestamp(date, tz="UTC")
    return d - pd.Timedelta(days=4), min(d + pd.Timedelta(days=13), pd.Timestamp.now(tz="UTC") - pd.Timedelta(hours=1))


def fetch_cached(job):
    sym, date = job
    path = bars_dir() / f"{sym}_{date}.csv.gz"
    if path.exists():
        return 0
    s, e = win_bounds(date)
    try:
        df = fetch_bars(sym, s, e)
    except ApiError as err:
        if err.code in (400, 404, 422):  # unknown symbol etc.
            df = pd.DataFrame({"t": [], "o": [], "c": [], "v": []})
        else:
            log(f"bars fail {sym} {date}: {err}")
            return 1
    df.to_csv(path, index=False, compression="gzip")
    return 0


def fetch_spy():
    d = bars_dir().parent / ("spy_" + feed_name())
    d.mkdir(parents=True, exist_ok=True)
    months = pd.date_range("2026-03-01", "2026-12-01", freq="MS", tz="UTC")
    jobs = []
    for m in months:
        p = d / f"SPY_{m:%Y-%m}.csv.gz"
        if not p.exists():
            jobs.append((m, p))

    def go(j):
        m, p = j
        s = max(m, pd.Timestamp("2026-03-25", tz="UTC"))
        e = min(m + pd.offsets.MonthBegin(1), pd.Timestamp.now(tz="UTC") - pd.Timedelta(hours=1))
        if s >= e:
            return
        fetch_bars("SPY", s, e).to_csv(p, index=False, compression="gzip")
        log(f"SPY {m:%Y-%m} done")

    with ThreadPoolExecutor(4) as ex:
        list(ex.map(go, jobs))
    return d


def stage_bars():
    detect_feed()
    bars_dir().mkdir(parents=True, exist_ok=True)
    fetch_spy()
    smp = pd.read_csv(DATA / "events_sampled.csv", parse_dates=["created_at"], keep_default_na=False)
    smp["date"] = smp["created_at"].dt.tz_convert(NY).dt.date.astype(str)
    jobs = sorted(set(zip(smp["symbol"], smp["date"])))
    todo = [j for j in jobs if not (bars_dir() / f"{j[0]}_{j[1]}.csv.gz").exists()]
    log(f"bar windows: {len(jobs)} total, {len(todo)} to download (~{len(todo) / RATE_PER_MIN:.0f}+ min)")
    done = 0
    with ThreadPoolExecutor(8) as ex:
        for r in ex.map(fetch_cached, todo):
            done += 1
            if done % 200 == 0:
                log(f"bars {done}/{len(todo)}")
    log("bars stage finished")


# ------------------------------------------------------------------ measurement
class Arr:  # sorted 1-min bars as arrays
    def __init__(self, df):
        df = df.sort_values("t").drop_duplicates("t")
        self.st, self.op, self.cl, self.vol = (df["t"].to_numpy(np.int64), df["o"].to_numpy(float),
                                               df["c"].to_numpy(float), df["v"].to_numpy(float))
        self.n = len(self.st)


def sessions():
    import exchange_calendars as xcals
    s = xcals.get_calendar("XNYS").schedule.loc["2026-03-01":"2026-12-31"]
    o, c = to_ns(s["open"]), to_ns(s["close"])
    return s.index.date, o, c


def load_spy():
    d = DATA / ("spy_" + feed_name())
    df = pd.concat([pd.read_csv(f) for f in sorted(d.glob("SPY_*.csv.gz"))])
    return Arr(df)


class Ctx:
    def __init__(self):
        self.sdates, self.so, self.sc = sessions()
        self.dmap = {d: i for i, d in enumerate(self.sdates)}
        self.spy = load_spy()

    def spy_open(self, t):
        s = self.spy
        i = np.searchsorted(s.st, t, "left")
        if i < s.n and s.st[i] - t <= 10 * MIN:
            return s.op[i]
        return s.cl[i - 1] if i > 0 else np.nan

    def spy_close(self, t):
        s = self.spy
        i = np.searchsorted(s.st, t, "left") - 1
        return s.cl[i] if i >= 0 else np.nan

    def sess_close(self, w, j):
        if j < 0 or j >= len(self.sc):
            return np.nan
        lo, hi = np.searchsorted(w.st, self.so[j], "left"), np.searchsorted(w.st, self.sc[j], "left")
        return w.cl[hi - 1] if hi > lo else np.nan

    def regular_idx(self, w):
        j = np.searchsorted(self.so, w.st, "right") - 1
        ok = (j >= 0) & (w.st < self.sc[np.clip(j, 0, len(self.sc) - 1)])
        return np.nonzero(ok)[0], j


def session_bucket(ctx, t0):
    ts = pd.Timestamp(t0, tz="UTC").tz_convert(NY)
    d = ts.date()
    j = ctx.dmap.get(d)
    if j is None:
        return "overnight/weekend"
    pre = pd.Timestamp(f"{d} 04:00", tz=NY).tz_convert("UTC").value
    post = pd.Timestamp(f"{d} 20:00", tz=NY).tz_convert("UTC").value
    if pre <= t0 < ctx.so[j]:
        return "pre-market"
    if ctx.so[j] <= t0 < ctx.sc[j]:
        return "regular"
    if ctx.sc[j] <= t0 < post:
        return "after-hours"
    return "overnight/weekend"


def measure(ctx, w, t0):
    """Unsigned abnormal returns; keys '{v}{d}_init', '{v}{d}_ebar', '{v}{d}_h{k}' and meta."""
    out = {}
    ridx, _ = ctx.regular_idx(w)
    rst, rop, rcl = w.st[ridx], w.op[ridx], w.cl[ridx]
    # P_pre
    i = np.searchsorted(w.st, t0 - 2 * MIN, "right") - 1
    if i >= 0 and w.st[i] >= t0 - 60 * MIN:
        ppre, tpre = w.cl[i], w.st[i] + MIN
    else:
        j = np.searchsorted(ctx.sc, t0, "right") - 1
        ppre, tpre = ctx.sess_close(w, j), (ctx.sc[j] if j >= 0 else 0)
    if not np.isfinite(ppre) or ppre <= 0:
        return None
    spre = ctx.spy_close(tpre)
    out["ppre"] = ppre
    for v in VARIANTS:
        for d in DELAYS:
            keys = [f"{v}{d}_init", f"{v}{d}_ebar"] + [f"{v}{d}_h{k}" for k in range(6)]
            res = dict.fromkeys(keys, np.nan)
            out.update(res)
            te = t0 + d * MIN
            if v == "A":
                i = np.searchsorted(w.st, te, "left")
                if i >= w.n or w.st[i] - te > 10 * MIN:
                    continue
                tE, pE, bar = w.st[i], w.op[i], abs(w.cl[i] - w.op[i]) / w.cl[i]
            else:
                i = np.searchsorted(rst, te, "left")
                if i >= len(rst):
                    continue
                jj = np.searchsorted(ctx.so, rst[i], "right") - 1
                if rst[i] - max(te, ctx.so[jj]) > 10 * MIN:
                    continue
                tE, pE, bar = rst[i], rop[i], abs(rcl[i] - rop[i]) / rcl[i]
            se = ctx.spy_open(tE)
            out[f"{v}{d}_init"] = (pE / ppre - 1) - (se / spre - 1)
            out[f"{v}{d}_ebar"] = bar
            jE = np.searchsorted(ctx.so, tE, "right") - 1
            for k, hm in enumerate((30, 120)):
                tx = tE + hm * MIN
                if v == "A":
                    i = np.searchsorted(w.st, tx, "left")
                    if i < w.n and w.st[i] - tx <= 10 * MIN:
                        px, sx = w.op[i], ctx.spy_open(w.st[i])
                    else:
                        continue
                else:
                    if tx >= ctx.sc[jE]:
                        px, sx = ctx.sess_close(w, jE), ctx.spy_close(ctx.sc[jE])
                    else:
                        i = np.searchsorted(rst, tx, "left")
                        if i < len(rst) and rst[i] < ctx.sc[jE] and rst[i] - tx <= 10 * MIN:
                            px, sx = rop[i], ctx.spy_open(rst[i])
                        else:
                            continue
                out[f"{v}{d}_h{k}"] = (px / pE - 1) - (sx / se - 1)
            k0 = np.searchsorted(ctx.sc, tE, "right")
            for k, m in zip((2, 3, 4, 5), (0, 1, 3, 5)):
                j = k0 + m
                if j >= len(ctx.sc):
                    continue
                px = ctx.sess_close(w, j)
                if np.isfinite(px):
                    out[f"{v}{d}_h{k}"] = (px / pE - 1) - (ctx.spy_close(ctx.sc[j]) / se - 1)
    # liquidity: median daily regular-session dollar volume
    if len(ridx):
        _, jj = ctx.regular_idx(w)
        dv = pd.Series(w.cl[ridx] * w.vol[ridx]).groupby(jj[ridx]).sum()
        out["dollarvol"] = float(dv.median())
    else:
        out["dollarvol"] = np.nan
    return out


def read_window(sym, date):
    p = bars_dir() / f"{sym}_{date}.csv.gz"
    if not p.exists():
        return None
    df = pd.read_csv(p)
    return Arr(df) if len(df) else None


# ------------------------------------------------------------------ statistics
def cstats(x, g):
    x, g = np.asarray(x, float), np.asarray(g)
    m = ~np.isnan(x)
    x, g = x[m], g[m]
    n = len(x)
    if n < 2:
        return dict(n=n, mean=np.nan, median=np.nan, t=np.nan, hit=np.nan, wmean=np.nan)
    mean = x.mean()
    e = pd.Series(x - mean).groupby(g).sum()
    G = len(e)
    se = np.sqrt((e ** 2).sum() * (G / max(G - 1, 1))) / n
    lo, hi = np.percentile(x, [1, 99])
    return dict(n=n, mean=mean, median=np.median(x), t=mean / se if se > 0 else np.nan, hit=(x > 0).mean(),
                wmean=np.clip(x, lo, hi).mean())


def cell_stats(L, keys):
    rows = []
    for key, s in L.groupby(keys, observed=True):
        key = key if isinstance(key, tuple) else (key,)
        g = s["day"].to_numpy()
        a, na, ns = cstats(s["gross"], g), cstats(s["na"], g), cstats(s["ns"], g)
        rows.append(dict(zip(keys, key), n=a["n"], gross=a["mean"], median=a["median"], t_gross=a["t"], hit=a["hit"],
                         wmean=a["wmean"], net_a=na["mean"], t_net_a=na["t"], net_s=ns["mean"], t_net_s=ns["t"]))
    cols = list(keys) + ["n", "gross", "median", "t_gross", "hit", "wmean", "net_a", "t_net_a", "net_s", "t_net_s"]
    return pd.DataFrame(rows, columns=cols)


def md(df, floatfmt=None):
    cols = list(df.columns)
    out = ["| " + " | ".join(map(str, cols)) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    for _, r in df.iterrows():
        out.append("| " + " | ".join(str(r[c]) for c in cols) + " |")
    return "\n".join(out)


def b(x, d=1):
    return "nan" if pd.isna(x) else f"{x * 1e4:.{d}f}"


def cell(r, col="gross", tcol="t_gross"):
    star = "*" if r["n"] < 100 else ""
    return f"{r[col] * 1e4:+.0f} ({r[tcol]:+.1f}){star}"


# ------------------------------------------------------------------ analyze
def stage_analyze():
    meta = json.load(open(DATA / "events_meta.json"))
    smp = pd.read_csv(DATA / "events_sampled.csv", parse_dates=["created_at"], keep_default_na=False)
    ctx = Ctx()
    feed = feed_name()
    rows, nobars = [], 0
    for r in smp.itertuples():
        t0 = to_ns([r.created_at])[0]
        date = r.created_at.tz_convert(NY).date().isoformat()
        w = read_window(r.symbol, date)
        if w is None:
            nobars += 1
            continue
        m = measure(ctx, w, t0)
        if m is None:
            nobars += 1
            continue
        m.update(id=r.id, symbol=r.symbol, type=r.type, sign=r.sign, t0=t0, headline=r.headline,
                 day=r.created_at.tz_convert(NY).date().toordinal(), sess=session_bucket(ctx, t0),
                 period="discovery" if r.created_at < SPLIT else "confirmation", date=date)
        rows.append(m)
    R = pd.DataFrame(rows)
    log(f"measured {len(R)} / {len(smp)} (no bars or no pre-price: {nobars})")
    R = R[R["dollarvol"].notna()].copy()
    R["liq"] = pd.qcut(R["dollarvol"], 3, labels=["low", "mid", "high"])
    R["pbucket"] = pd.cut(R["ppre"], [0, 5, 20, 1e9], labels=["<5", "5-20", ">20"], right=False)
    tercile_edges = R["dollarvol"].quantile([1 / 3, 2 / 3]).tolist()

    # costs
    spread = {}
    for v in VARIANTS:
        for d in DELAYS:
            for l in ("low", "mid", "high"):
                med = R.loc[R["liq"] == l, f"{v}{d}_ebar"].median()
                spread[(v, d, l)] = max(COST_ASSUMED[l], 2 * med * 1e4)

    # long format
    parts = []
    keep = ["id", "symbol", "type", "sign", "day", "sess", "period", "liq", "pbucket", "headline"]
    for v in VARIANTS:
        for d in DELAYS:
            for k in range(6):
                sub = R[keep].copy()
                sub["v"], sub["d"], sub["h"] = v, d, k
                sub["gross"] = R["sign"] * R[f"{v}{d}_h{k}"]
                sub["init"] = R["sign"] * R[f"{v}{d}_init"]
                sub["total5"] = R["sign"] * R[f"{v}{d}_init"]  # placeholder replaced below
                ca = sub["liq"].map(COST_ASSUMED).astype(float) / 1e4
                cs = sub["liq"].map({l: spread[(v, d, l)] for l in COST_ASSUMED}).astype(float) / 1e4
                sub["na"], sub["ns"] = sub["gross"] - ca, sub["gross"] - cs
                parts.append(sub[sub["gross"].notna()].drop(columns="total5"))
    L = pd.concat(parts, ignore_index=True)
    L["type_h"] = L["type"]
    # pooled long: one row per headline id
    P = L.drop_duplicates(["id", "v", "d", "h"]).copy()

    lines = []
    A = lines.append
    A("# News event study: how much abnormal move remains for a slow trader?\n")
    if feed != "sip":
        A("> **WARNING: SIP was refused; all bars are IEX only (thin: IEX is ~2-3% of volume; minute bars missing for illiquid names, "
          "entry prices unrepresentative).**\n")
    else:
        A("> Bar feed actually used: **SIP** (accepted by the API), adjustment=all, 1-minute, extended hours included.\n")
    A("Command to reproduce from cache: `.venv/bin/python scripts/news_event_study.py --stage all --cap %d`\n" % meta["cap"])

    A("## 1. Data\n")
    dr = meta["drops"]
    A(md(pd.DataFrame([(k, f"{v:,}") for k, v in dr.items()], columns=["step", "count"])))
    A(f"\n**Deviation from brief**: the Alpaca News API returned no items before 2026-04-29 (probed 2024-2026-04-28: empty), so the sample is 2026-04-29 .. 2026-11-20 (UTC), about 6.7 months, not 2024-2026. Top sources among typed headlines: {meta['sources']}.")
    A(f"\nEvents measured (bars + pre-price available): **{len(R):,}** of {len(smp):,} sampled rows "
      f"({len(smp) - len(R):,} dropped: no bars returned for the window / no pre-price; "
      f"{(len(smp) - len(R)) / len(smp):.1%}). Distinct headlines: {R['id'].nunique():,}. Cap per type: {meta['cap']}.")
    A(f"\nLiquidity terciles of median daily regular-session dollar volume: <${tercile_edges[0] / 1e6:.2f}M, "
      f"${tercile_edges[0] / 1e6:.2f}M-${tercile_edges[1] / 1e6:.2f}M, >${tercile_edges[1] / 1e6:.2f}M.")
    A("\nSession of t0 (pooled headlines): " + ", ".join(f"{k} {v}" for k, v in R.drop_duplicates('id')['sess'].value_counts().items()))
    cnt = pd.DataFrame({"typed pool": pd.Series(meta["pool"]), "after dedupe": pd.Series(meta["dedup"]),
                        "sampled": pd.Series(meta["sampled"]),
                        "measured": R.groupby("type").size(),
                        "discovery": R[R.period == "discovery"].groupby("type").size(),
                        "confirmation": R[R.period == "confirmation"].groupby("type").size()}).reindex(list(TYPES)).fillna(0).astype(int)
    cnt.insert(0, "sign", [("+" if TYPES[t][0] > 0 else "-") for t in cnt.index])
    cnt = cnt.reset_index().rename(columns={"index": "type"})
    A("\n### Counts per type\n")
    A(md(cnt))
    A("\n### Costs\nAssumed round-trip cost (bps): low-liq 60, mid 25, high 8 (ASSUMPTIONS, not measured). Spread-based pass = "
      "max(assumption, 2 x median(|close-open|/close) of entry-minute bars), bps by variant/delay/tercile:\n")
    A(md(pd.DataFrame([(f"{v}{d}m", l, f"{spread[(v, d, l)]:.1f}") for v in VARIANTS for d in DELAYS
                       for l in COST_ASSUMED], columns=["variant+delay", "tercile", "cost bps"])))

    # sanity
    A("\n## 2. Sanity checks\n")
    A("### Share of the 5-day move already done before entry at +1 min\n")
    A("Definition: mean signed abnormal initial reaction (P_pre -> entry) divided by mean(initial + remaining drift to close D+5), "
      "same events, variant A (any session) delay +1 min. Also variant B (entry at next regular bar) for reference.\n")
    sh = []
    Pj = R.copy()
    for v in VARIANTS:
        tot = Pj["sign"] * (Pj[f"{v}1_init"] + Pj[f"{v}1_h5"])
        ini = Pj["sign"] * Pj[f"{v}1_init"]
        dr5 = Pj["sign"] * Pj[f"{v}1_h5"]
        for name, mask in [("pooled", slice(None))] + [(s, Pj["sess"] == s) for s in Pj["sess"].unique()]:
            msk = (tot.notna() & (Pj["sess"] == name)) if name != "pooled" else tot.notna()
            msk = msk.drop_duplicates() if False else msk
            sub = Pj[msk].drop_duplicates("id")
            if len(sub) < 20:
                continue
            ti, td = (sub["sign"] * sub[f"{v}1_init"]), (sub["sign"] * sub[f"{v}1_h5"])
            sh.append((v, name, len(sub), b(ti.mean()), b(td.mean()), f"{ti.mean() / (ti.mean() + td.mean()):.0%}" if ti.mean() + td.mean() != 0 else "n/a"))
    A(md(pd.DataFrame(sh, columns=["variant", "session of t0", "N", "initial bps", "remaining D+5 bps", "share before entry"])))
    A("\n(Where remaining drift is negative the share exceeds 100%: the move mean-reverts after entry.)\n")

    rng = np.random.default_rng(SEED + 7)
    pl_rows = []
    for r in R.drop_duplicates("id").itertuples():
        w = read_window(r.symbol, r.date)
        if w is None:
            continue
        day_lo = pd.Timestamp(f"{r.date} 04:00", tz=NY).tz_convert("UTC").value
        day_hi = pd.Timestamp(f"{r.date} 20:00", tz=NY).tz_convert("UTC").value
        cand = w.st[(w.st >= day_lo) & (w.st < day_hi)]
        if len(cand) < 5:
            continue
        t0 = int(rng.choice(cand))
        m = measure(ctx, w, t0)
        if m:
            m["rs"] = rng.choice([-1, 1])
            m["day"] = r.day
            pl_rows.append(m)
    PL = pd.DataFrame(pl_rows)
    A("### Placebo: random timestamps (same symbols/days), random signs, variant A +1 min\n")
    pr = []
    for k in range(6):
        s = cstats(PL["rs"] * PL["A1_h%d" % k], PL["day"])
        pr.append((HNAMES[k], s["n"], b(s["mean"]), f"{s['t']:+.2f}"))
    A(md(pd.DataFrame(pr, columns=["horizon", "N", "mean bps (gross)", "t"])))
    A("\n(Placebo timestamps are drawn from the symbol's own bar times on the event date, which over-represents active minutes.)\n")

    # pooled tables
    A("\n## 3. Pooled test: all types with a-priori signs (one row per headline)\n")
    A("Cells: N, gross mean bps (cluster-by-day t), net mean under assumed costs, net under spread-based costs, hit rate (gross). "
      "* = N<100.\n")
    for per in ("all", "discovery", "confirmation"):
        Pp = P if per == "all" else P[P["period"] == per]
        st = cell_stats(Pp, ["v", "d", "h"])
        if st.empty:
            continue
        tb = pd.DataFrame({"variant": st["v"], "entry": st["d"].astype(str) + "m", "horizon": st["h"].map(dict(enumerate(HNAMES))),
                           "N": st["n"], "gross bps (t)": [cell(r) for _, r in st.iterrows()],
                           "net assumed bps (t)": [cell(r, "net_a", "t_net_a") for _, r in st.iterrows()],
                           "net spread bps": [b(x, 0) for x in st["net_s"]],
                           "hit": [f"{x:.1%}" for x in st["hit"]], "winsor mean bps": [b(x) for x in st["wmean"]]})
        A(f"\n### Pooled, period={per}\n")
        A(md(tb))
        st.to_csv(RES / f"news_pilot_pooled_{per}.csv", index=False)
    A("\n### Pooled by liquidity tercile (entry +1 min)\n")
    st = cell_stats(P[P["d"] == 1], ["v", "liq", "h"])
    tb = pd.DataFrame({"variant": st["v"], "liq": st["liq"], "horizon": st["h"].map(dict(enumerate(HNAMES))), "N": st["n"],
                       "gross bps (t)": [cell(r) for _, r in st.iterrows()],
                       "net assumed (t)": [cell(r, "net_a", "t_net_a") for _, r in st.iterrows()],
                       "net spread bps": [b(x, 0) for x in st["net_s"]], "hit": [f"{x:.1%}" for x in st["hit"]]})
    A(md(tb))
    st.to_csv(RES / "news_pilot_pooled_liq.csv", index=False)
    for key, title in (("pbucket", "price bucket"), ("sess", "session of t0")):
        A(f"\n### Pooled by {title} (entry +1 min, variant A and B)\n")
        st = cell_stats(P[P["d"] == 1], ["v", key, "h"])
        tb = pd.DataFrame({"variant": st["v"], title: st[key], "horizon": st["h"].map(dict(enumerate(HNAMES))), "N": st["n"],
                           "gross bps (t)": [cell(r) for _, r in st.iterrows()],
                           "net assumed (t)": [cell(r, "net_a", "t_net_a") for _, r in st.iterrows()]})
        A(md(tb))
        st.to_csv(RES / f"news_pilot_pooled_{key}.csv", index=False)

    # per type
    A("\n## 4. By event type (entry +1 min). Cell = mean bps (t, clustered by day); * = N<100\n")
    allcells = cell_stats(L, ["type", "v", "d", "h"])
    allcells.to_csv(RES / "news_pilot_cells_alltypes.csv", index=False)
    init = L.drop_duplicates(["type", "v", "d", "id"]).groupby(["type", "v", "d"])["init"].mean()
    for v in VARIANTS:
        for col, tcol, nm in (("gross", "t_gross", "gross"), ("net_a", "t_net_a", "net, assumed costs")):
            A(f"\n### Variant {v}, entry +1 min, {nm}\n")
            rows_ = []
            for t in TYPES:
                row = {"type": t, "sign": "+" if TYPES[t][0] > 0 else "-"}
                sub = allcells[(allcells.type == t) & (allcells.v == v) & (allcells.d == 1)].set_index("h")
                row["N(+30m)"] = int(sub["n"].get(0, 0)) if len(sub) else 0
                row["initial bps"] = b(init.get((t, v, 1), np.nan), 0)
                for k in range(6):
                    row[HNAMES[k]] = cell(sub.loc[k], col, tcol) if k in sub.index else "n/a"
                rows_.append(row)
            A(md(pd.DataFrame(rows_)))

    # discovery -> confirmation
    A("\n## 5. Discovery -> confirmation (pre-registration style)\n")
    A("Discovery = created_at before 2026-08-01; confirmation = 2026-08-01 onward (the brief's 2026-01-01 split is impossible because news starts 2026-04-29; the new date was fixed before any returns were examined). Cells = type x variant x entry delay x horizon, "
      "and the same split by liquidity tercile. Selection rule fixed in advance: discovery N>=100, net mean (assumed costs) > 0 and "
      "cluster t > 2. Confirmation is read off for exactly those cells, no re-selection; 'confirmed' = net mean > 0 and t > 1.\n")
    Ld, Lc = L[L.period == "discovery"], L[L.period == "confirmation"]
    L["liq_all"] = "all"
    res = []
    for liqmode in ("all", "liq"):
        keys = ["type", "v", "d", "h"] + (["liq"] if liqmode == "liq" else [])
        d_ = cell_stats(Ld, keys)
        c_ = cell_stats(Lc, keys)
        m = d_.merge(c_, on=keys, how="left", suffixes=("_d", "_c"))
        if liqmode == "all":
            m["liq"] = "all"
        res.append(m)
    M = pd.concat(res, ignore_index=True)
    M.to_csv(RES / "news_pilot_cells_disc_conf.csv", index=False)
    tested = M[M["n_d"] >= 100]
    sel = tested[(tested["net_a_d"] > 0) & (tested["t_net_a_d"] > 2)].sort_values("t_net_a_d", ascending=False)
    conf = sel[(sel["net_a_c"] > 0) & (sel["t_net_a_c"] > 1)]
    A(f"Cells with discovery N>=100 (tested): **{len(tested):,}** (of which {int((tested.liq == 'all').sum())} not liquidity-split). "
      f"Expected count passing t>2 by chance alone is roughly {0.0228 * len(tested):.0f} (one-sided, ignoring dependence and costs). "
      f"Selected: **{len(sel)}**. Confirmed (same sign, t>1): **{len(conf)}** "
      f"({(len(conf) / len(sel) if len(sel) else float('nan')):.0%}). "
      f"Selected with confirmation N<30: {int((sel['n_c'].fillna(0) < 30).sum())}.\n")
    if len(sel):
        tb = pd.DataFrame({"type": sel["type"], "var": sel["v"], "entry": sel["d"].astype(str) + "m",
                           "horizon": sel["h"].map(dict(enumerate(HNAMES))), "liq": sel["liq"],
                           "N disc": sel["n_d"], "gross disc": [b(x, 0) for x in sel["gross_d"]],
                           "net disc (t)": [f"{x * 1e4:+.0f} ({t:+.1f})" for x, t in zip(sel["net_a_d"], sel["t_net_a_d"])],
                           "N conf": sel["n_c"].fillna(0).astype(int),
                           "net conf (t)": [("n/a" if pd.isna(x) else f"{x * 1e4:+.0f} ({t:+.1f})") for x, t in zip(sel["net_a_c"], sel["t_net_a_c"])],
                           "confirmed": ["yes" if (not pd.isna(x) and x > 0 and t > 1) else "no" for x, t in zip(sel["net_a_c"], sel["t_net_a_c"])]})
        A(md(tb.head(80)))
        if len(tb) > 80:
            A(f"\n(first 80 of {len(tb)} shown; all in results/news_pilot_cells_disc_conf.csv)")
    # same for spread-based
    sel2 = tested[(tested["net_s_d"] > 0) & (tested["t_net_s_d"] > 2)]
    c2 = sel2[(sel2["net_s_c"] > 0) & (sel2["t_net_s_c"] > 1)]
    A(f"\nUsing the spread-based cost pass instead: selected {len(sel2)}, confirmed {len(c2)}.")
    A(f"\nGross (zero-cost) check: discovery cells with gross mean>0 and t>2: {int(((tested.gross_d > 0) & (tested.t_gross_d > 2)).sum())}; "
      f"of these confirmed (gross>0, t>1) in 2026: "
      f"{int(((tested.gross_d > 0) & (tested.t_gross_d > 2) & (tested.gross_c > 0) & (tested.t_gross_c > 1)).sum())}.")

    # appendix
    A("\n## 6. Limitations\n")
    A("- **Survivorship**: symbols come from the news feed itself, but bars are requested by current ticker string; delisted/renamed "
      "tickers or ticker reuse may return no bars or the wrong company (dropped events: see counts). Adjustment=all adjusts for later splits/dividends, "
      "so returns are consistent within a window.\n"
      "- **Timestamp precision**: created_at is Alpaca's ingestion of the vendor (mostly Benzinga) item, not the true first public "
      "release; it may lag the wire, which would overstate what is 'available' and understate the pre-entry share, or the headline may "
      "trail an earlier press release.\n"
      "- **Regex precision**: headline-only keyword typing is noisy (see appendix examples); e.g. 'beats' headlines with partial context, "
      "price-target and upgrade headlines overlap, 'contract' covers minor orders. Misclassification biases cell means towards zero.\n"
      "- **Entry price**: open of the first 1-minute bar at/after the entry time. This is optimistic for a retail market order (the open "
      "is the first print of the minute, and after news spreads are wide and prints can be stale); in thin extended-hours bars the first "
      "print can be far from executable prices. The spread pass is a crude proxy.\n"
      "- **No borrow costs/availability for shorts** (negative-sign types are modelled as symmetric shorts); hard-to-borrow small caps "
      "would be worse. No market-impact modelling, no SPY hedge costs, beta fixed at 1.\n"
      "- Abnormal return uses SPY only (no size/industry/beta adjustment). Overlapping events (same headline typed twice, e.g. upgrade+price target) "
      "are separate rows in per-type tables but collapsed to one row in pooled tables. Clustering is by calendar day only (no symbol clustering).\n"
      "- Variant B horizons +30m/+2h that cross the regular close are clamped to that day's close. Missing minute bars (illiquid names) make "
      "daily closes the last regular print of the day. Terciles are computed over the pooled sample (including the confirmation period; "
      "this uses no return information).\n"
      "- Cost assumptions (60/25/8 bps) are assumptions, not measurements. Multiple testing: see tested-cell count in section 5.\n")
    A("\n## Appendix: 15 random example headlines per type (from the typed pool, before dedupe/sampling)\n")
    for t, hs in meta["examples"].items():
        A(f"\n**{t}** ({'+' if TYPES[t][0] > 0 else '-'})\n")
        for h in hs:
            A("- " + h.replace("|", "/")[:200])
    RES.mkdir(exist_ok=True)
    (RES / "news_pilot.md").write_text("\n".join(lines))
    log("wrote results/news_pilot.md")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", default="all", choices=["all", "news", "events", "bars", "analyze"])
    ap.add_argument("--cap", type=int, default=600)
    a = ap.parse_args()
    print(f"Re-run from cache with: .venv/bin/python scripts/news_event_study.py --stage all --cap {a.cap}")
    if a.stage in ("all", "news"):
        stage_news()
    if a.stage in ("all", "events"):
        stage_events(a.cap)
    if a.stage in ("all", "bars"):
        stage_bars()
    if a.stage in ("all", "analyze"):
        stage_analyze()


if __name__ == "__main__":
    main()
