#!/usr/bin/env python
"""EDGAR 8-K event study (study #2): does the move continue after a primary-source 8-K with an exact timestamp?

Re-run everything from cache:
    .venv/bin/python scripts/edgar_event_study.py --stage all
Stages: sec (frames + submissions download) -> events (parse, funnel) -> daily (Alpaca daily bars) -> sample+minute
(entry-day 1-min bars) -> analyze (report).  Only data.sec.gov is used (www.sec.gov refused our User-Agent).
Credentials come from nes.load_creds() (study #1 helper) and are never printed.

PRE-REGISTERED DESIGN (fixed before any return is computed)
Universe: union of CIKs in XBRL frames us-gaap/Assets CY2019Q4I, CY2021Q4I, CY2023Q4I, CY2025Q4I; ticker = first plain-letter
  (<=5) ticker of the submissions file listed on NYSE/Nasdaq/NYSE American (survivorship: CIKs with no ticker are lost).
Events: form == "8-K", acceptanceDateTime 2019-01-01..2026-11-20. Session of acceptance (NY): regular 09:30-16:00 on a trading
  day, after-hours 16:00-20:00, overnight (20:00-04:00 or non-trading day), pre-market 04:00-09:30.
Entry: regular -> open of first 1-min bar >= acceptance+5min (skip if acceptance after 15:30); otherwise next regular session,
  open of the 09:35 bar. Alternative entry (sensitivity): 09:31 bar (regular: first bar >= acceptance+1min).
P_pre: regular -> close of last 1-min bar before acceptance; otherwise previous regular close (daily bar).
R0 = P_pre -> entry, abnormal = stock - SPY over the same interval. Subsequent abnormal returns entry -> close D0, D+1, D+3,
  D+5, D+10 (daily closes, minus SPY). Beta = 1 assumed.
Liquidity: median daily dollar volume over 20 sessions before entry day; drop < 1M USD. Buckets 1-5M, 5-25M, 25-100M, >100M.
  Price bucket <5, 5-20, >20 (close before event). Prior momentum: abnormal 20-day return before event (terciles).
Event types (items w/o 9.01): single 1.01 1.02 1.03 2.01 2.02 2.03 2.05 2.06 3.01 3.02 4.01 4.02 5.02 5.07 7.01 8.01,
  "2.02+7.01", else "other/multi". ("5.02 only" is identical to single 5.02 so it is not a separate label.)
Dedupe: one event per (symbol, entry day), item sets merged. Sampling: <=14,000 events, <=1,200 per type per period (cap
  lowered uniformly until the total fits), seed 42, uniform in time. DISCOVERY = acceptance < 2024-01-01, CONFIRMATION after.

TESTS
A. Continuation (primary): S_h = sign(R0) x subsequent abnormal return to horizon h, |R0| >= 1%. By |R0| bucket (1-3, 3-7, >7%),
   by sign of R0 (R0>0 = long continuation = the long-only side), session, liquidity bucket, event type, event type x |R0|
   bucket, session x |R0| bucket x liquidity.
B. A-priori signed types, no R0 filter: 4.02(-) 1.03(-) 3.01(-) 2.06(-) 3.02(-) 2.05(both signs reported) 5.02(no prior; both).
C. Cell stats: N, mean bps, median, hit rate, t (SE clustered by entry day; NaN if < 30 clusters), 1%-winsorised mean. N<100 marked.
D. Costs round trip: 1-5M 80bps, 5-25M 40, 25-100M 20, >100M 10; breakeven cost = gross mean; net = gross - cost.
E. Discovery cells (type x session x |R0| bucket x sign x liquidity x horizon family: see CELLS) with N>=100, net>0, clustered
   t>2.5; count of cells examined, expected false positives, Benjamini-Hochberg 10% survivors; confirmation read-off without
   re-selection; share confirming (same sign, net>0).
F. Tradable rule from discovery survivors only, evaluated on CONFIRMATION only (equal weight, 1 unit capital, <=10 concurrent).
G. Sanity: placebo (random days, same symbols, same N; DAILY-bar version: gap open->close and daily closes), share of move before
   entry by session, entry 09:31 vs 09:35.
"""
import argparse
import hashlib
import json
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
import news_event_study as nes  # noqa: E402  (reused: creds, Alpaca get_json, to_ns, rfc, cstats, md, b)

ROOT = nes.ROOT
DATA = ROOT / "data" / "edgar_pilot"
SUBS, FRAMES = DATA / "sub", DATA / "frames"
RES = ROOT / "results"
NY = nes.NY
SEED = 42
UA = {"User-Agent": "TradingResearch/1.0 (research script)", "Accept-Encoding": "identity"}
SEC_RATE = 6.0  # requests per second to data.sec.gov
FRAME_PERIODS = ["CY2019Q4I", "CY2021Q4I", "CY2023Q4I", "CY2025Q4I"]
EV_START, EV_END = pd.Timestamp("2019-01-01", tz=NY), pd.Timestamp("2026-11-21", tz=NY)  # end exclusive
SPLIT = pd.Timestamp("2024-01-01", tz=NY)
MINUTE = nes.MIN
log = nes.log
EXCH = {"NYSE", "Nasdaq", "NYSE American", "NYSE MKT", "NYSE Amex"}


# ------------------------------------------------------------------ SEC download (data.sec.gov only)
class SecLimiter:
    def __init__(self, rate):
        self.iv, self.lock, self.next = 1.0 / rate, threading.Lock(), 0.0

    def wait(self):
        with self.lock:
            now = time.monotonic()
            t = max(now, self.next)
            self.next = t + self.iv
        time.sleep(max(0.0, t - now))


SLIM = SecLimiter(SEC_RATE)
_bad403 = [0]
_abort = threading.Event()


class SecRefused(Exception):
    pass


def sec_get(url, dest):
    """GET json from data.sec.gov into dest (cached). 404 -> writes {} marker. Repeated 403 -> abort (UA refused)."""
    if dest.exists():
        return json.loads(dest.read_text() or "{}")
    for attempt in range(8):
        if _abort.is_set():
            raise SecRefused("aborted")
        SLIM.wait()
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                raw = r.read()
            _bad403[0] = 0
            tmp = dest.with_suffix(".tmp" + str(threading.get_ident()))
            tmp.write_bytes(raw)
            tmp.rename(dest)
            return json.loads(raw)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                dest.write_text("{}")
                return {}
            if e.code in (403, 429):
                _bad403[0] += 1
                if _bad403[0] >= 12:
                    _abort.set()
                    raise SecRefused(f"data.sec.gov answered {e.code} repeatedly for {url}")
                time.sleep(20 * (attempt + 1))
                continue
            time.sleep(min(60, 2 ** attempt))
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            time.sleep(min(60, 2 ** attempt))
    raise SecRefused(f"too many retries {url}")


def candidate_ciks():
    s = set()
    for p in FRAME_PERIODS:
        f = FRAMES / f"{p}.json"
        if not f.exists():
            sec_get(f"https://data.sec.gov/api/xbrl/frames/us-gaap/Assets/USD/{p}.json", f)
        d = json.loads(f.read_text())
        if "data" not in d:
            raise SystemExit(f"frame {p} has unexpected shape: {list(d)[:5]}")
        s |= {int(x["cik"]) for x in d["data"]}
    return sorted(s)


def stage_sec():
    SUBS.mkdir(parents=True, exist_ok=True)
    FRAMES.mkdir(parents=True, exist_ok=True)
    ciks = candidate_ciks()
    log(f"candidate CIKs (union of frames): {len(ciks)}")
    todo = [c for c in ciks if not (SUBS / f"CIK{c:010d}.json").exists()]
    log(f"submissions to download: {len(todo)} (~{len(todo) / SEC_RATE / 60:.0f} min)")
    done = [0]

    def go(c):
        sec_get(f"https://data.sec.gov/submissions/CIK{c:010d}.json", SUBS / f"CIK{c:010d}.json")
        done[0] += 1
        if done[0] % 500 == 0:
            log(f"submissions {done[0]}/{len(todo)}")

    try:
        with ThreadPoolExecutor(4) as ex:
            list(ex.map(go, todo))
        # older pages needed to reach 2019
        extra = []
        for c in ciks:
            d = json.loads((SUBS / f"CIK{c:010d}.json").read_text() or "{}")
            if not d:
                continue
            rec = d["filings"]["recent"]["filingDate"]
            if rec and min(rec) > "2019-01-01":
                for fobj in d["filings"].get("files", []):
                    if fobj["filingTo"] >= "2019-01-01":
                        extra.append(fobj["name"])
        log(f"older filing pages needed: {len(extra)}")
        with ThreadPoolExecutor(4) as ex:
            list(ex.map(lambda n: sec_get(f"https://data.sec.gov/submissions/{n}", SUBS / n), extra))
    except SecRefused as e:
        log("STOP: " + str(e))
        sys.exit(3)
    log("sec stage finished")


# ------------------------------------------------------------------ calendar / events
import re  # noqa: E402

ITEM_TYPES = ["1.01", "1.02", "1.03", "2.01", "2.02", "2.03", "2.05", "2.06", "3.01", "3.02", "4.01", "4.02", "5.02",
              "5.07", "7.01", "8.01"]
TYPE_ORDER = ITEM_TYPES + ["2.02+7.01", "other/multi"]
H = [0, 1, 3, 5, 10]
HN = {0: "D0", 1: "D+1", 3: "D+3", 5: "D+5", 10: "D+10"}
LIQ_EDGES = [1e6, 5e6, 25e6, 100e6, np.inf]
LIQ_LAB = ["1-5M", "5-25M", "25-100M", ">100M"]
COST_BPS = {"1-5M": 80.0, "5-25M": 40.0, "25-100M": 20.0, ">100M": 10.0}
PRIORS = {"4.02": -1, "1.03": -1, "3.01": -1, "2.06": -1, "3.02": -1, "2.05": 0, "5.02": 0}  # 0 = no prior, both reported


class Cal:
    def __init__(self):
        import exchange_calendars as xcals
        s = xcals.get_calendar("XNYS").schedule.loc["2018-10-01":"2026-12-31"]
        self.sdates = s.index.date
        self.so, self.sc = nes.to_ns(s["open"]), nes.to_ns(s["close"])
        self.dmap = {d: i for i, d in enumerate(self.sdates)}
        self.S = len(self.sdates)


def type_of(items):
    it = set(items) - {"9.01"}
    if len(it) == 1 and next(iter(it)) in ITEM_TYPES:
        return next(iter(it))
    if it == {"2.02", "7.01"}:
        return "2.02+7.01"
    return "other/multi"


def pick_ticker(d):
    for t, e in zip(d.get("tickers") or [], d.get("exchanges") or []):
        if e in EXCH and re.fullmatch(r"[A-Z]{1,5}", t or ""):
            return t
    return None


def stage_events():
    cal = Cal()
    fun = {}
    frames = {p: len({x["cik"] for x in json.loads((FRAMES / f"{p}.json").read_text())["data"]}) for p in FRAME_PERIODS}
    ciks = candidate_ciks()
    fun["frames CIK counts"] = frames
    fun["candidate CIKs (union)"] = len(ciks)
    tick, parts, nomain, notick, nonz = {}, [], 0, 0, 0
    notz_count = 0
    for c in ciks:
        f = SUBS / f"CIK{c:010d}.json"
        d = json.loads(f.read_text() or "{}") if f.exists() else {}
        if not d:
            nomain += 1
            continue
        t = pick_ticker(d)
        if t is None:
            notick += 1
            continue
        tick[c] = t
        fl = d["filings"]
        arrs = [fl["recent"]] + [json.loads((SUBS / x["name"]).read_text() or "{}") for x in fl.get("files", [])
                                 if (SUBS / x["name"]).exists()]
        for a in arrs:
            if not a or "form" not in a:
                continue
            df = pd.DataFrame({"form": a["form"], "acc": a["acceptanceDateTime"], "items": a["items"],
                               "accn": a["accessionNumber"]})
            df = df[df["form"] == "8-K"]
            if len(df):
                df["cik"] = c
                parts.append(df)
    fun["candidates with no submissions file/404"] = nomain
    fun["candidates with no NYSE/Nasdaq/NYSE American plain-letter ticker (delisted/renamed/OTC): dropped"] = notick
    fun["candidates with usable ticker"] = len(tick)
    cnt = pd.Series(tick).value_counts()
    coll = set(cnt[cnt > 1].index)
    fun["tickers shared by >1 CIK (dropped)"] = len(coll)
    F = pd.concat(parts, ignore_index=True).drop_duplicates("accn")
    F["sym"] = F["cik"].map(tick)
    F = F[~F["sym"].isin(coll)]
    fun["8-K (not 8-K/A) filings, all dates, usable tickers"] = len(F)
    fun["acceptanceDateTime strings not ending in Z"] = int((~F["acc"].str.endswith("Z")).sum())
    ts = pd.to_datetime(F["acc"], utc=True)
    F = F[(ts >= EV_START.tz_convert("UTC")) & (ts < EV_END.tz_convert("UTC"))].copy()
    F["ts"] = pd.to_datetime(F["acc"], utc=True)
    fun["8-K filings 2019-01-01..2026-11-20"] = len(F)
    F["items"] = F["items"].fillna("")
    F[["sym", "cik", "ts", "items"]].assign(ts=nes.to_ns(F["ts"])).to_csv(DATA / "filings_8k.csv.gz", index=False)
    (DATA / "filings_8k.csv.gz.hours.json").write_text(json.dumps(
        {"hist_utc": pd.Series(F["ts"].dt.hour).value_counts().sort_index().to_dict(),
         "hist_ny_if_Z_is_UTC": pd.Series(F["ts"].dt.tz_convert(NY).dt.hour).value_counts().sort_index().to_dict()}))
    t = nes.to_ns(F["ts"])  # ns
    j = np.clip(np.searchsorted(cal.so, t, "right") - 1, 0, cal.S - 1)
    reg = (t >= cal.so[j]) & (t < cal.sc[j])
    d_ny = F["ts"].dt.tz_convert(NY).dt.date
    jd = d_ny.map(cal.dmap)
    trading = jd.notna().to_numpy()
    jdi = jd.fillna(0).astype(int).to_numpy()
    so_d, sc_d = cal.so[jdi], cal.sc[jdi]
    H1 = int(5.5 * 3600e9)
    sess = np.full(len(F), "overnight", dtype=object)
    sess[trading & (t >= so_d - H1) & (t < so_d)] = "pre-market"
    sess[trading & (t >= sc_d) & (t < so_d + int(10.5 * 3600e9))] = "after-hours"
    sess[reg & trading] = "regular"
    F["session"] = sess
    F["reg"] = (sess == "regular")
    F["ej"] = np.where(F["reg"], j, np.searchsorted(cal.so, t, "right"))
    late = F["reg"].to_numpy() & (t > cal.sc[j] - 30 * MINUTE)
    fun["dropped: regular-session acceptance after 15:30 (entry impossible)"] = int(late.sum())
    F = F[~late]
    fun["session counts (before dedupe)"] = F["session"].value_counts().to_dict()
    F = F.sort_values("ts")
    g = F.groupby(["sym", "ej"], sort=False)
    ev = g.agg(cik=("cik", "first"), acc=("ts", "first"), session=("session", "first"), reg=("reg", "first"),
               items=("items", lambda s: ",".join(sorted(set(",".join(s).replace(" ", "").split(",")) - {""}))),
               nfil=("ts", "size")).reset_index()
    fun["events after dedupe (one per symbol x entry day)"] = len(ev)
    ev["acc_ns"] = nes.to_ns(ev["acc"])
    ev["type"] = ev["items"].apply(lambda s: type_of(s.split(",") if s else []))
    ev["period"] = np.where(ev["acc"] < SPLIT.tz_convert("UTC"), "DISCOVERY", "CONFIRMATION")
    ev = ev.drop(columns=["acc"])
    ev.to_csv(DATA / "events_dedup.csv.gz", index=False)
    (DATA / "events_funnel.json").write_text(json.dumps(fun, indent=1, default=str))
    log("events funnel:", json.dumps(fun, default=str))


# ------------------------------------------------------------------ daily bars
def daily_dir():
    d = DATA / "daily"
    d.mkdir(parents=True, exist_ok=True)
    return d


def fetch_daily_batch(batch, end):
    q = {"symbols": ",".join(batch), "timeframe": "1Day", "start": "2018-10-15T00:00:00Z", "end": end, "limit": 10000,
         "adjustment": "all", "feed": "sip"}
    rows, token = [], None
    try:
        while True:
            qq = dict(q, **({"page_token": token} if token else {}))
            d = nes.get_json("https://data.alpaca.markets/v2/stocks/bars?" + urllib.parse.urlencode(qq))
            for s, bs in (d.get("bars") or {}).items():
                for x in bs:
                    rows.append((s, x["t"], x["o"], x["c"], x["v"]))
            token = d.get("next_page_token")
            if not token:
                break
    except nes.ApiError as e:
        if e.code in (400, 422) and len(batch) > 1:
            h = len(batch) // 2
            return fetch_daily_batch(batch[:h], end) + fetch_daily_batch(batch[h:], end)
        if e.code in (400, 404, 422):
            return []
        raise
    return rows


def stage_daily():
    ev = pd.read_csv(DATA / "events_dedup.csv.gz")
    syms = sorted(set(ev["sym"]) | {"SPY"})
    batches = [syms[i:i + 50] for i in range(0, len(syms), 50)]
    nes.DATA = DATA  # feed detection helper writes feed.txt under nes.DATA
    nes.detect_feed()
    end = (pd.Timestamp.now(tz="UTC") - pd.Timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    nes.LIM = nes.Limiter(170)
    todo = []
    for b_ in batches:
        p = daily_dir() / f"b_{hashlib.md5(','.join(b_).encode()).hexdigest()[:12]}.csv.gz"
        if not p.exists():
            todo.append((b_, p))
    log(f"daily: {len(syms)} symbols, {len(batches)} batches, {len(todo)} to download")

    def go(x):
        b_, p = x
        rows = fetch_daily_batch(b_, end)
        pd.DataFrame(rows, columns=["sym", "t", "o", "c", "v"]).to_csv(p, index=False, compression="gzip")

    with ThreadPoolExecutor(4) as ex:
        for i, _ in enumerate(ex.map(go, todo)):
            if (i + 1) % 10 == 0:
                log(f"daily batches {i + 1}/{len(todo)}")
    log("daily stage finished")


class Daily:
    def __init__(self, cal):
        df = pd.concat([pd.read_csv(f) for f in sorted(daily_dir().glob("b_*.csv.gz"))], ignore_index=True)
        d = pd.to_datetime(df["t"], utc=True).dt.tz_convert(NY).dt.date
        df["i"] = d.map(cal.dmap)
        df = df.dropna(subset=["i"])
        df["i"] = df["i"].astype(int)
        self.a = {}
        for s, g in df.groupby("sym", sort=False):
            o, c, v = (np.full(cal.S, np.nan) for _ in range(3))
            o[g["i"].to_numpy()], c[g["i"].to_numpy()], v[g["i"].to_numpy()] = g["o"], g["c"], g["v"]
            self.a[s] = (o, c, v)
        self.spy = self.a["SPY"]


def features(D, sym, j, S):
    """dollar volume (median of 20 sessions before entry day), price, momentum; None if unusable."""
    if sym not in D.a or j < 21 or j >= S:
        return None
    o, c, v = D.a[sym]
    dv = c[j - 20:j] * v[j - 20:j]
    if np.isfinite(dv).sum() < 15:
        return None
    pc = c[j - 5:j]
    pc = pc[np.isfinite(pc)]
    sc_ = D.spy[1]
    if not len(pc) or not (np.isfinite(c[j - 1]) and np.isfinite(c[j - 21]) and np.isfinite(sc_[j - 1]) and np.isfinite(sc_[j - 21])):
        return None
    return dict(dvol=float(np.nanmedian(dv)), pclose=float(c[j - 1]),
                mom=float((c[j - 1] / c[j - 21] - 1) - (sc_[j - 1] / sc_[j - 21] - 1)))


# ------------------------------------------------------------------ sampling + minute bars
def waterfill(pools, total=14000, cap=1200):
    for c in range(cap, 0, -1):
        if sum(min(p, c) for p in pools) <= total:
            return c
    return 1


def minute_dir():
    d = DATA / "minute"
    d.mkdir(parents=True, exist_ok=True)
    return d


def stage_sample():
    cal = Cal()
    D = Daily(cal)
    ev = pd.read_csv(DATA / "events_dedup.csv.gz")
    fun = json.loads((DATA / "events_funnel.json").read_text())
    fun["events with daily bars + 20-day history"] = 0
    feats = [features(D, s, j, cal.S) for s, j in zip(ev["sym"], ev["ej"])]
    ok = np.array([f is not None for f in feats])
    fun["events with daily bars + 20-day history"] = int(ok.sum())
    ev = ev[ok].copy()
    for k in ("dvol", "pclose", "mom"):
        ev[k] = [f[k] for f in np.array(feats, dtype=object)[ok]]
    fun["dropped: dollar volume < 1,000,000/day"] = int((ev["dvol"] < 1e6).sum())
    ev = ev[ev["dvol"] >= 1e6].copy()
    fun["events after liquidity filter (pool)"] = len(ev)
    pool = ev.groupby(["type", "period"]).size()
    cap = waterfill(pool.tolist())
    rng = np.random.default_rng(SEED)
    parts = []
    ev = ev.sort_values("acc_ns")
    for (t, p), g in ev.groupby(["type", "period"]):
        if len(g) > cap:
            g = g.iloc[np.sort(rng.choice(len(g), cap, replace=False))]
        parts.append(g)
    smp = pd.concat(parts).sort_values("acc_ns")
    fun["per type-period cap used (<=1200, lowered to fit 14,000)"] = cap
    fun["sampled events"] = len(smp)
    smp.to_csv(DATA / "events_sampled.csv", index=False)
    pool.rename("pool").reset_index().merge(smp.groupby(["type", "period"]).size().rename("sampled").reset_index(),
                                           how="left").to_csv(RES / "edgar_pilot_pools.csv", index=False)
    (DATA / "sample_funnel.json").write_text(json.dumps(fun, indent=1, default=str))
    log("sampled", len(smp), "cap", cap)
    # minute bars: group by entry date, multi-symbol requests
    nes.LIM = nes.Limiter(170)
    jobs = []
    for j, g in smp.groupby("ej"):
        syms = sorted(set(g["sym"]))
        chunks = [syms[i:i + 20] for i in range(0, len(syms), 20)]
        chunks[0] = ["SPY"] + [s for s in chunks[0] if s != "SPY"]
        for ch in chunks:
            p = minute_dir() / f"{cal.sdates[j]}_{hashlib.md5(','.join(ch).encode()).hexdigest()[:10]}.csv.gz"
            if not p.exists():
                jobs.append((j, ch, p))
    log(f"minute chunks to download: {len(jobs)}")

    def go(x):
        j, ch, p = x
        s, e = pd.Timestamp(int(cal.so[j]), tz="UTC"), pd.Timestamp(int(cal.sc[j]), tz="UTC")
        q = {"symbols": ",".join(ch), "timeframe": "1Min", "start": nes.rfc(s), "end": nes.rfc(e), "limit": 10000,
             "adjustment": "all", "feed": "sip"}
        rows, token = [], None
        try:
            while True:
                qq = dict(q, **({"page_token": token} if token else {}))
                d = nes.get_json("https://data.alpaca.markets/v2/stocks/bars?" + urllib.parse.urlencode(qq))
                for sy, bs in (d.get("bars") or {}).items():
                    for y in bs:
                        rows.append((sy, y["t"], y["o"], y["c"], y["v"]))
                token = d.get("next_page_token")
                if not token:
                    break
        except nes.ApiError as err:
            if err.code not in (400, 422):
                log("minute fail", p.name, err)
                return
            rows = []  # a bad symbol in the chunk: retry one by one
            for sy in ch:
                try:
                    d = nes.get_json("https://data.alpaca.markets/v2/stocks/bars?" + urllib.parse.urlencode(dict(q, symbols=sy)))
                    rows += [(sy, y["t"], y["o"], y["c"], y["v"]) for y in (d.get("bars") or {}).get(sy, [])]
                except nes.ApiError:
                    pass
        pd.DataFrame(rows, columns=["sym", "t", "o", "c", "v"]).to_csv(p, index=False, compression="gzip")

    with ThreadPoolExecutor(6) as ex:
        for i, _ in enumerate(ex.map(go, jobs)):
            if (i + 1) % 200 == 0:
                log(f"minute chunks {i + 1}/{len(jobs)}")
    log("minute stage finished")


# ------------------------------------------------------------------ measurement
def load_minute_day(date):
    out = {}
    for f in minute_dir().glob(f"{date}_*.csv.gz"):
        df = pd.read_csv(f)
        if len(df):
            df["t"] = nes.to_ns(pd.to_datetime(df["t"], utc=True))
            for s, g in df.groupby("sym"):
                out[s] = nes.Arr(g[["t", "o", "c", "v"]])
    return out


def measure_event(cal, D, r, A, SP):
    """Returns dict with pre/entry prices and abnormal+raw paths for entry at 09:35-equivalent ('5') and 09:31 ('1')."""
    j, t_acc, sym = int(r.ej), int(r.acc_ns), r.sym
    o_d, c_d, _ = D.a[sym]
    so_c = D.spy[1]
    open_j, close_j = int(cal.so[j]), int(cal.sc[j])
    if r.reg:
        i = np.searchsorted(A.st, t_acc - MINUTE, "right") - 1
        k = np.searchsorted(SP.st, t_acc - MINUTE, "right") - 1
        if i < 0 or k < 0 or A.st[i] < open_j or SP.st[k] < open_j:
            return None
        ppre, spre = A.cl[i], SP.cl[k]
    else:
        ppre, spre = c_d[j - 1], so_c[j - 1]
    if not (np.isfinite(ppre) and np.isfinite(spre) and ppre > 0 and spre > 0):
        return None
    out = {"ppre": ppre}
    for tag, dm in (("5", 5), ("1", 1)):
        te = (t_acc if r.reg else open_j) + dm * MINUTE
        i = np.searchsorted(A.st, te, "left")
        if i >= A.n or A.st[i] - te > 10 * MINUTE or A.st[i] >= close_j:
            continue
        tE, E = A.st[i], A.op[i]
        k = np.searchsorted(SP.st, tE, "left")
        if k >= SP.n or SP.st[k] - tE > 2 * MINUTE:
            continue
        SE = SP.op[k]
        out[f"r0_{tag}"] = (E / ppre - 1) - (SE / spre - 1)
        out[f"te_{tag}"] = tE
        for h in range(0, 11):
            if j + h >= cal.S:
                continue
            cx, sx = c_d[j + h], so_c[j + h]
            if np.isfinite(cx) and np.isfinite(sx):
                out[f"ab{tag}_{h}"] = (cx / E - 1) - (sx / SE - 1)
                out[f"rw{tag}_{h}"] = cx / E - 1
    return out if "r0_5" in out else None


def bucket_abs(x):
    return pd.cut(x.abs(), [0.01, 0.03, 0.07, np.inf], labels=["1-3%", "3-7%", ">7%"], right=False)


def cs(x, g):
    s = nes.cstats(x, g)
    if len(set(np.asarray(g)[~np.isnan(np.asarray(x, float))])) < 30:
        s["t"] = np.nan
    return s


def stats(L, keys):
    rows = []
    for key, g in L.groupby(keys, observed=True, sort=False):
        key = key if isinstance(key, tuple) else (key,)
        x, d, cost = g["gross"].to_numpy(), g["day"].to_numpy(), g["cost"].to_numpy()
        a, nt = cs(x, d), cs(x - cost, d)
        rows.append(dict(zip(keys, key), n=a["n"], gross=a["mean"], median=a["median"], hit=a["hit"], t=a["t"],
                         wmean=a["wmean"], cost=cost.mean(), net=nt["mean"], t_net=nt["t"]))
    return pd.DataFrame(rows, columns=list(keys) + ["n", "gross", "median", "hit", "t", "wmean", "cost", "net", "t_net"])


def wide(st, keys, hs=("D0", "D+1", "D+3", "D+5", "D+10")):
    """one row per key; per horizon 'gross/net (t)'; * marks N<100."""
    rows = []
    kk = [k for k in keys if k != "h"]
    for key, g in st.groupby(kk, observed=True, sort=False) if kk else [((), st)]:
        key = key if isinstance(key, tuple) else (key,)
        row = dict(zip(kk, key))
        gi = g.set_index("h")
        row["N"] = int(gi["n"].max())
        for h in hs:
            if h in gi.index:
                r = gi.loc[h]
                row[h] = (f"{r['gross'] * 1e4:+.0f}/{r['net'] * 1e4:+.0f} ({r['t']:+.1f})" + ("*" if r["n"] < 100 else ""))
            else:
                row[h] = "n/a"
        rows.append(row)
    return pd.DataFrame(rows)


def stack(E, retpref, signcol, extra=()):
    """long format: one row per event x horizon with gross = sign * abnormal return."""
    parts = []
    base = ["sym", "day", "period", "session", "type", "liq", "cost", "pb", "momt", "absb", "side"] + list(extra)
    for h in H:
        p = E[[c for c in base if c in E.columns]].copy()
        p["h"] = HN[h]
        p["gross"] = E[signcol] * E[f"{retpref}_{h}"]
        parts.append(p[p["gross"].notna()])
    return pd.concat(parts, ignore_index=True)


def pval(t):
    from math import erf, sqrt
    return 0.5 * (1 - erf(t / sqrt(2))) if np.isfinite(t) else np.nan


def bh(p, q=0.10):
    p = np.asarray(p, float)
    n = len(p)
    order = np.argsort(p)
    thr = q * (np.arange(1, n + 1)) / n
    ok = p[order] <= thr
    keep = np.zeros(n, bool)
    if ok.any():
        keep[order[:np.nonzero(ok)[0].max() + 1]] = True
    return keep


def simulate(trades, D, cal, years, use_raw=False, maxpos=10):
    """trades: DataFrame(ej, acc_ns, dir, k, cost, ab: list of 11 cum abnormal, rw: same). Returns metrics dict."""
    if not len(trades):
        return None
    tr = trades.sort_values(["ej", "acc_ns"])
    w = 1.0 / maxpos
    pnl = np.zeros(cal.S)
    open_exit, done = [], []
    for r in tr.itertuples():
        open_exit = [x for x in open_exit if x >= r.ej]
        if len(open_exit) >= maxpos:
            continue
        path = r.rw if use_raw else r.ab
        if r.k >= len(path) or not np.isfinite(path[r.k]):
            continue
        prev = 0.0
        for d in range(r.k + 1):
            v = path[d]
            if not np.isfinite(v):
                v = prev
            pnl[r.ej + d] += w * r.dir * (v - prev)
            prev = v
        pnl[r.ej] -= w * r.cost
        open_exit.append(r.ej + r.k)
        done.append(r.dir * path[r.k] - r.cost)
    if not done:
        return None
    d0 = tr["ej"].min()
    lo, hi = int(tr["ej"].min()), int(tr["ej"].max()) + 11
    series = pnl[lo:hi]
    eq = np.cumprod(1 + series)
    dd = (eq / np.maximum.accumulate(eq) - 1).min()
    done = np.array(done)
    top = np.sort(done)[::-1][:max(1, int(np.ceil(0.05 * len(done))))]
    return dict(trades=len(done), per_year=len(done) / years, mean_net_bps=done.mean() * 1e4,
                ann_ret=series.mean() * 252, sharpe=series.mean() / series.std() * np.sqrt(252) if series.std() > 0 else np.nan,
                maxdd=dd, top5_share=top.sum() / done.sum() if done.sum() != 0 else np.nan)


def stage_analyze():
    cal = Cal()
    D = Daily(cal)
    smp = pd.read_csv(DATA / "events_sampled.csv", keep_default_na=False)
    smp["reg"] = smp["reg"].astype(str) == "True"
    feed = (DATA / "feed.txt").read_text().strip() if (DATA / "feed.txt").exists() else "?"
    rows, nomin, nomeas = [], 0, 0
    for j, g in smp.groupby("ej"):
        md_ = load_minute_day(cal.sdates[j])
        SP = md_.get("SPY")
        for r in g.itertuples():
            A = md_.get(r.sym)
            if A is None or SP is None:
                nomin += 1
                continue
            m = measure_event(cal, D, r, A, SP)
            if m is None:
                nomeas += 1
                continue
            m.update(sym=r.sym, ej=j, acc_ns=r.acc_ns, session=r.session, reg=r.reg, type=r.type, items=r.items,
                     period=r.period, dvol=r.dvol, pclose=r.pclose, mom=r.mom, day=j)
            rows.append(m)
    E = pd.DataFrame(rows)
    sf = json.loads((DATA / "sample_funnel.json").read_text())
    sf["sampled events with no minute bars for symbol/SPY that day"] = nomin
    sf["dropped: no entry bar within 10 min / no pre-price / SPY missing"] = nomeas
    sf["events measured"] = len(E)
    E["liq"] = pd.cut(E["dvol"], LIQ_EDGES, labels=LIQ_LAB, right=False)
    E["cost"] = E["liq"].map(COST_BPS).astype(float) / 1e4
    E["pb"] = pd.cut(E["pclose"], [0, 5, 20, 1e9], labels=["<5", "5-20", ">20"], right=False)
    E["momt"] = pd.qcut(E["mom"], 3, labels=["mom low", "mom mid", "mom high"])
    E["side"] = np.sign(E["r0_5"]).astype(float)
    E["absb"] = bucket_abs(E["r0_5"])
    E["absb_alt"] = bucket_abs(E["r0_1"]) if "r0_1" in E else np.nan
    E["sidelab"] = np.where(E["side"] > 0, "R0>0 long-cont", "R0<0 short-cont")
    E.drop(columns=["acc_ns"]).to_csv(RES / "edgar_pilot_events.csv", index=False)
    LA = stack(E[E["absb"].notna()], "ab5", "side", ("sidelab",))
    LA = LA.assign(sidelab=np.where(LA["side"] > 0, "R0>0 long-cont", "R0<0 short-cont"))
    # ---------------- B: a-priori signed types
    LB = []
    for t, pr in PRIORS.items():
        sub = E[E["type"] == t]
        for sg in ([pr] if pr else [-1, 1]):
            for h in H:
                p = sub[["day", "period", "session", "type", "liq", "cost"]].copy()
                p["h"] = HN[h]
                p["prior"] = sg
                p["gross"] = sg * sub[f"ab5_{h}"]
                LB.append(p[p["gross"].notna()])
    LB = pd.concat(LB, ignore_index=True)

    out = []
    W = out.append
    W("# EDGAR 8-K event study (study #2): does the move continue after the exact public timestamp?\n")
    W(f"> Bars: Alpaca feed `{feed}` (SIP requested explicitly, adjustment=all). SEC data: data.sec.gov only. "
      "Cells are `gross/net bps (cluster-t on gross)`, `*` = N<100. Net = gross minus assumed round-trip cost.\n")
    W("Re-run from cache: `.venv/bin/python scripts/edgar_event_study.py --stage all`\n")
    funnel = json.loads((DATA / "events_funnel.json").read_text())
    W("## 1. Data funnel\n")
    fr = funnel.pop("frames CIK counts")
    sf.pop("frames CIK counts", None)
    W("XBRL frames (us-gaap/Assets) CIK counts: " + ", ".join(f"{k}: {v:,}" for k, v in fr.items()) + "\n")
    allf = dict(sf)
    W(nes.md(pd.DataFrame([(k, f"{v:,}" if isinstance(v, int) else json.dumps(v)) for k, v in allf.items()], columns=["step", "count"])))
    pools = pd.read_csv(RES / "edgar_pilot_pools.csv")
    pools["measured"] = [int(((E["type"] == t) & (E["period"] == p)).sum()) for t, p in zip(pools["type"], pools["period"])]
    W("\n### Pool sizes (after liquidity filter), sampled, measured, by type and period\n")
    W(nes.md(pools.pivot(index="type", columns="period", values=["pool", "sampled", "measured"]).reindex(TYPE_ORDER).fillna(0)
             .astype(int).pipe(lambda d: d.set_axis([f"{a}/{b}" for a, b in d.columns], axis=1)).reset_index()))
    hrs = json.loads((DATA / "filings_8k.csv.gz.hours.json").read_text())
    f8 = pd.read_csv(DATA / "filings_8k.csv.gz", keep_default_na=False)
    f8["ts"] = pd.to_datetime(f8["ts"], utc=True)
    nyt = f8["ts"].dt.tz_convert(NY)
    is202 = f8["items"].str.contains("2.02")
    asr = (nyt.dt.hour * 60 + nyt.dt.minute)
    shift = (f8["ts"].dt.tz_localize(None).dt.hour * 60 + f8["ts"].dt.minute)  # as if the UTC clock were ET
    W("\n### Timestamp-convention check\n")
    W("`acceptanceDateTime` in the submissions API carries a trailing `Z` on every row "
      f"({sf['acceptanceDateTime strings not ending in Z']} exceptions), i.e. it is UTC, and was converted to US/Eastern. "
      "Verification: SEC dissemination runs 06:00-22:00 ET, and 2.02 earnings 8-Ks should cluster 16:00-17:30 ET and 06:00-09:00 ET. "
      f"Share of item-2.02 8-Ks accepted 16:00-17:30 ET when Z is honoured: {(((asr >= 960) & (asr < 1050))[is202]).mean():.1%}; "
      f"if the Z were ignored (clock read as ET): {(((shift >= 960) & (shift < 1050))[is202]).mean():.1%}. "
      f"Share of ALL 8-Ks inside 06:00-22:00 ET: Z honoured {(((asr >= 360) & (asr < 1320))).mean():.1%} vs Z ignored "
      f"{(((shift >= 360) & (shift < 1320))).mean():.1%}. The Z-honoured reading is the one consistent with EDGAR hours; used throughout.")
    W("\nET acceptance-hour histogram of all 8-Ks (hour: count): " + ", ".join(f"{k}:{v}" for k, v in sorted(hrs["hist_ny_if_Z_is_UTC"].items(), key=lambda x: int(x[0]))) + "\n")
    W("Session mix of measured events: " + ", ".join(f"{k} {v}" for k, v in E["session"].value_counts().items()))
    W(f"\nLiquidity bucket mix: " + ", ".join(f"{k} {v}" for k, v in E['liq'].value_counts().items()) +
      f"; |R0|>=1%: {(E['absb'].notna()).sum():,} of {len(E):,} ({E['absb'].notna().mean():.1%}).\n")

    # ---------------- A
    W("\n## A. Continuation test: S_h = sign(R0) x subsequent abnormal return, |R0| >= 1%\n")
    W("Entry 09:35-equivalent. Horizons are measured from the entry price to the daily close.\n")
    A_tabs = {}
    for name, keys in [("overall", []), ("absb", ["absb"]), ("sidelab", ["sidelab"]), ("sidelab_absb", ["sidelab", "absb"]),
                       ("session", ["session"]), ("session_sidelab", ["session", "sidelab"]), ("liq", ["liq"]),
                       ("type", ["type"]), ("type_sidelab", ["type", "sidelab"]), ("type_absb", ["type", "absb"]),
                       ("session_absb_liq", ["session", "absb", "liq"]),
                       ("period", ["period"]), ("period_session_absb", ["period", "session", "absb"])]:
        L = LA if keys else LA.assign(all_="all")
        kk = keys if keys else ["all_"]
        st = stats(L, kk + ["h"])
        A_tabs[name] = st
        st.to_csv(RES / f"edgar_pilot_A_{name}.csv", index=False)
        W(f"\n### A by {', '.join(keys) if keys else 'all events'}\n")
        w_ = wide(st, kk + ["h"])
        if "type" in keys:
            w_["_o"] = w_["type"].map({t: i for i, t in enumerate(TYPE_ORDER)})
            w_ = w_.sort_values(["_o"] + [k for k in keys if k != "type"]).drop(columns="_o")
        W(nes.md(w_))
    W("\nMean of |R0| and mean turnover context: median |R0| among |R0|>=1% events = "
      f"{E.loc[E['absb'].notna(), 'r0_5'].abs().median() * 1e4:.0f} bps.\n")

    # ---------------- B
    W("\n## B. A-priori signed types (no R0 filter), return = prior sign x abnormal return from entry\n")
    stB = stats(LB.assign(key=LB["type"] + " (" + LB["prior"].map({-1: "short", 1: "long"}) + ")"), ["key", "h"])
    stB.to_csv(RES / "edgar_pilot_B.csv", index=False)
    W(nes.md(wide(stB, ["key", "h"])))
    W("\n(2.05 and 5.02 have no prior sign: both long and short are shown and are mirror images before costs.)\n")

    # ---------------- D (breakeven)
    W("\n## D. Costs and breakeven\n")
    W("Assumed round trip: 1-5M 80 bps, 5-25M 40, 25-100M 20, >100M 10. Cell strings above show gross/net. "
      "Breakeven round-trip cost of any cell equals its gross mean (bps). By liquidity bucket, A (|R0|>=1%), D+1 and D+5:\n")
    dd = A_tabs["liq"]
    dd = dd[dd["h"].isin(["D+1", "D+5"])]
    W(nes.md(pd.DataFrame({"liq": dd["liq"], "h": dd["h"], "N": dd["n"], "gross bps": (dd["gross"] * 1e4).round(1),
                           "assumed cost bps": (dd["cost"] * 1e4).round(0), "net bps": (dd["net"] * 1e4).round(1),
                           "breakeven bps": (dd["gross"] * 1e4).round(1)})))

    # ---------------- E
    W("\n## E. Discovery -> confirmation\n")
    fams = {
        "A:type|side": ["type", "sidelab"], "A:type|absb|side": ["type", "absb", "sidelab"],
        "A:session|absb|liq|side": ["session", "absb", "liq", "sidelab"], "A:absb|side": ["absb", "sidelab"],
    }
    allc = []
    for fam, keys in fams.items():
        for per in ("DISCOVERY", "CONFIRMATION"):
            st = stats(LA[LA["period"] == per], keys + ["h"])
            st["fam"], st["period"] = fam, per
            st["cell"] = [fam + " | " + " | ".join(str(r[k]) for k in keys) + " | " + r["h"] for _, r in st.iterrows()]
            allc.append(st[["cell", "fam", "period", "n", "gross", "t", "net", "t_net", "cost", "median", "hit", "wmean"]])
    for per in ("DISCOVERY", "CONFIRMATION"):
        L_ = LB[LB["period"] == per].assign(key=lambda d: d["type"] + " | " + d["prior"].map({-1: "short", 1: "long"}))
        st = stats(L_, ["key", "h"])
        st["fam"], st["period"] = "B:type|prior", per
        st["cell"] = ["B:type|prior | " + r["key"] + " | " + r["h"] for _, r in st.iterrows()]
        allc.append(st[["cell", "fam", "period", "n", "gross", "t", "net", "t_net", "cost", "median", "hit", "wmean"]])
    C = pd.concat(allc, ignore_index=True)
    Dd = C[C["period"] == "DISCOVERY"].drop(columns="period")
    Cc = C[C["period"] == "CONFIRMATION"].drop(columns="period")
    M = Dd.merge(Cc, on=["cell", "fam"], how="left", suffixes=("_d", "_c"))
    M["pnet_d"] = M["t_d"].map(pval)  # one-sided p on gross t; net>0 required separately
    tested = M[(M["n_d"] >= 100) & M["t_d"].notna()].copy()
    tested["tnet_p"] = tested["t_net_d"].map(pval)
    tested["bh"] = bh(tested["tnet_p"].fillna(1).to_numpy())
    M = M.merge(tested[["cell", "bh"]], on="cell", how="left")
    M.to_csv(RES / "edgar_pilot_cells_disc_conf.csv", index=False)
    sel = tested[(tested["net_d"] > 0) & (tested["t_net_d"] > 2.5)].sort_values("t_net_d", ascending=False)
    nex = len(tested)
    W(f"Cells examined (discovery N>=100 and defined clustered t): **{nex:,}** across families {list(fams) + ['B:type|prior']} x 5 horizons. "
      f"Under the null, one-sided P(t>2.5) = 0.62%, so the expected number of false positives is **{0.0062 * nex:.1f}** "
      f"(cells overlap heavily across horizons/families, so effective independent tests are fewer and clustering of false positives more likely). "
      f"Cells with net>0 and t>2.5 (using t of the NET mean, net = gross - assumed cost): **{len(sel)}**; "
      f"Benjamini-Hochberg (10%, one-sided p of net t over all examined cells) survivors: **{int(tested['bh'].sum())}**; "
      f"of the listed cells, BH survivors: {int(sel['bh'].sum()) if len(sel) else 0}.\n")
    if len(sel):
        sc_ = sel.copy()
        conf_ok = (sc_["n_c"].fillna(0) > 0) & (sc_["net_c"] > 0)
        tb = pd.DataFrame({"cell": sc_["cell"].str.replace(" | ", " / ", regex=False), "BH": np.where(sc_["bh"], "BH", ""), "N disc": sc_["n_d"],
                           "gross disc": (sc_["gross_d"] * 1e4).round(0), "net disc": (sc_["net_d"] * 1e4).round(0),
                           "t net disc": sc_["t_net_d"].round(2), "N conf": sc_["n_c"].fillna(0).astype(int),
                           "gross conf": (sc_["gross_c"] * 1e4).round(0), "net conf": (sc_["net_c"] * 1e4).round(0),
                           "t conf (gross)": sc_["t_c"].round(2), "net>0 in conf": np.where(conf_ok, "yes", "no")})
        W(nes.md(tb.head(60)))
        if len(tb) > 60:
            W(f"\n(first 60 of {len(tb)}; all in results/edgar_pilot_cells_disc_conf.csv)")
        W(f"\nShare of listed cells confirming with same sign and net>0: **{conf_ok.mean():.0%}** ({int(conf_ok.sum())}/{len(sc_)}). "
          f"Share with confirmation gross>0 (same sign before costs): {((sc_['gross_c'] > 0) & (sc_['n_c'].fillna(0) > 0)).mean():.0%}. "
          f"Among BH survivors: {int((conf_ok & sc_['bh'].astype(bool)).sum())} of {int(sc_['bh'].astype(bool).sum())} confirm.")
    else:
        W("No discovery cell met N>=100, net>0 and clustered t>2.5.")
    gsel = tested[(tested["gross_d"] > 0) & (tested["t_d"] > 2.5)]
    gc = gsel.merge(Cc, on=["cell", "fam"], how="left", suffixes=("", "_c2"))
    W(f"\nBefore costs: {len(gsel)} discovery cells had gross>0 and t>2.5; of those {int(((gc['gross_c'] > 0) & (gc['n_c'].fillna(0) > 0)).sum())} "
      f"have gross>0 in confirmation and {int((gc['t_c'] > 2).sum())} have confirmation t>2.\n")

    # strongest / weakest
    rk = tested.sort_values("t_net_d", ascending=False)
    cols = ["cell", "n_d", "gross_d", "net_d", "t_net_d", "n_c", "gross_c", "net_c", "t_c"]
    fmt = lambda d: pd.DataFrame({"cell": d["cell"].str.replace(" | ", " / ", regex=False), "N disc": d["n_d"], "gross disc": (d["gross_d"] * 1e4).round(0),
                                  "net disc": (d["net_d"] * 1e4).round(0), "t net disc": d["t_net_d"].round(2),
                                  "N conf": d["n_c"].fillna(0).astype(int), "gross conf": (d["gross_c"] * 1e4).round(0),
                                  "net conf": (d["net_c"] * 1e4).round(0), "t conf": d["t_c"].round(2)})
    W("\n### Ten strongest cells (discovery net t, N>=100) with confirmation read-off\n")
    W(nes.md(fmt(rk.head(10))))
    W("\n### Ten weakest cells\n")
    W(nes.md(fmt(rk.tail(10))))

    # ---------------- F
    W("\n## F. Tradable rule from discovery selections, evaluated on CONFIRMATION only\n")
    years = (pd.Timestamp("2026-11-20") - pd.Timestamp("2024-01-01")).days / 365.25
    if not len(sel):
        W("No discovery cell qualified, so no rule is built or tested.")
    else:
        pick = {"all listed cells": sel, "BH survivors only": sel[sel["bh"].astype(bool)]}
        Ec = E[E["period"] == "CONFIRMATION"].copy()
        Ec["pick"] = Ec["absb"].notna()
        hk = {v: k for k, v in HN.items()}
        res = []
        for name, S_ in pick.items():
            if not len(S_):
                res.append((name, "n/a: none", None))
                continue
            tr = {}
            for _, c in S_.iterrows():
                fam, rest = c["cell"].split(" | ", 1)
                vals = rest.split(" | ")
                h = hk[vals[-1]]
                vals = vals[:-1]
                if fam == "B:type|prior":
                    m = (Ec["type"] == vals[0])
                    dr = {"short": -1, "long": 1}[vals[1]]
                else:
                    keys = fams[fam]
                    m = Ec["absb"].notna()
                    for k_, v_ in zip(keys, vals):
                        col = {"absb": "absb", "sidelab": "sidelab"}.get(k_, k_)
                        m &= (Ec[col].astype(str) == v_)
                    dr = 1 if "R0>0" in vals[-1] else -1
                for idx in Ec.index[m]:
                    if idx not in tr or c["t_net_d"] > tr[idx][3]:
                        tr[idx] = (h, dr, 0, c["t_net_d"])
            if not tr:
                res.append((name, "no confirmation events fall in selected cells", None))
                continue
            T = pd.DataFrame({"ej": [int(Ec.loc[i, "ej"]) for i in tr], "acc_ns": [int(Ec.loc[i, "acc_ns"]) if "acc_ns" in Ec else 0 for i in tr],
                              "dir": [v[1] for v in tr.values()], "k": [v[0] for v in tr.values()],
                              "cost": [Ec.loc[i, "cost"] for i in tr],
                              "ab": [[Ec.loc[i, f"ab5_{h}"] if f"ab5_{h}" in Ec else np.nan for h in range(11)] for i in tr],
                              "rw": [[Ec.loc[i, f"rw5_{h}"] if f"rw5_{h}" in Ec else np.nan for h in range(11)] for i in tr]})
            for lab, TT, raw in (("long+short, abnormal (SPY-hedged), no borrow cost", T, False),
                                 ("long-only, abnormal (SPY-hedged)", T[T["dir"] > 0], False),
                                 ("long-only, raw stock return (unhedged)", T[T["dir"] > 0], True)):
                res.append((name, lab, simulate(TT, D, cal, years, use_raw=raw)))
        rows_ = []
        for name, lab, r in res:
            if r is None:
                rows_.append((name, lab, "-", "-", "-", "-", "-", "-", "-"))
            else:
                rows_.append((name, lab, r["trades"], f"{r['per_year']:.0f}", f"{r['mean_net_bps']:.0f}", f"{r['ann_ret']:.2%}",
                              f"{r['sharpe']:.2f}", f"{r['maxdd']:.1%}", f"{r['top5_share']:.0%}"))
        W(nes.md(pd.DataFrame(rows_, columns=["selection", "version", "trades", "trades/yr", "mean net bps/trade", "ann. return on capital",
                                              "Sharpe", "max DD", "P&L share of top 5% trades"])))
        W("\nEqual weight 1/10 of capital per position, max 10 concurrent (later signals skipped), cost charged at entry, daily P&L "
          "aggregated over the confirmation window, idle days count as zero.")

    # ---------------- G
    W("\n## G. Sanity checks\n")
    rng = np.random.default_rng(SEED + 5)
    rows_ = []
    S_all = cal.S
    jlo, jhi = int(np.searchsorted(cal.so, EV_START.tz_convert("UTC").value)), int(np.searchsorted(cal.so, EV_END.tz_convert("UTC").value)) - 11
    for r in E.itertuples():
        o_, c_, _ = D.a[r.sym]
        so_, sc__ = D.spy[0], D.spy[1]
        for _ in range(30):
            jr = int(rng.integers(jlo, jhi))
            if np.isfinite([o_[jr], c_[jr - 1], so_[jr], sc__[jr - 1]]).all() and c_[jr - 1] > 0:
                break
        else:
            continue
        r0 = (o_[jr] / c_[jr - 1] - 1) - (so_[jr] / sc__[jr - 1] - 1)
        row = {"r0": r0, "day": jr, "sym": r.sym}
        for h in H:
            row[f"ab_{h}"] = (c_[jr + h] / o_[jr] - 1) - (sc__[jr + h] / so_[jr] - 1)
        # close-entry placebo: R0 = close-to-close return of day jr, entry at that close, drift to later closes (no open-print artifact)
        if np.isfinite([c_[jr], sc__[jr]]).all():
            row["r0c"] = (c_[jr] / c_[jr - 1] - 1) - (sc__[jr] / sc__[jr - 1] - 1)
            for h in H[1:]:
                row[f"abc_{h}"] = (c_[jr + h] / c_[jr] - 1) - (sc__[jr + h] / sc__[jr] - 1)
        rows_.append(row)
    PL = pd.DataFrame(rows_)
    PLC = PL[PL["r0c"].abs() >= 0.01].copy() if "r0c" in PL else PL.iloc[:0]
    PL = PL[PL["r0"].abs() >= 0.01]
    PL["side"] = np.sign(PL["r0"])
    LP = []
    for h in H:
        p = PL[["day"]].copy()
        p["h"] = HN[h]
        p["gross"] = PL["side"] * PL[f"ab_{h}"]
        p["cost"] = 0.0
        LP.append(p[p["gross"].notna()])
    LP = pd.concat(LP)
    stp = stats(LP.assign(all_="placebo"), ["all_", "h"])
    sta = A_tabs["overall"].rename(columns={"all_": "all_"})
    W("### Placebo (random day per event, same symbols; DAILY-bar version: enter at the open of the random day, R0 = overnight gap, "
      "|R0|>=1%, subsequent = open->close D0 and daily closes). Compared with the real |R0|>=1% events (gross bps, cluster t):\n")
    pr = []
    for h in HN.values():
        a_ = sta[sta["h"] == h].iloc[0]
        p_ = stp[stp["h"] == h].iloc[0]
        pr.append((h, int(a_["n"]), f"{a_['gross'] * 1e4:+.1f} ({a_['t']:+.1f})", int(p_["n"]), f"{p_['gross'] * 1e4:+.1f} ({p_['t']:+.1f})"))
    W(nes.md(pd.DataFrame(pr, columns=["horizon", "N real", "real gross bps (t)", "N placebo", "placebo gross bps (t)"])))
    LC = []
    for h in H[1:]:
        p = PLC[["day"]].copy()
        p["h"] = HN[h]
        p["gross"] = np.sign(PLC["r0c"]) * PLC[f"abc_{h}"]
        p["cost"] = 0.0
        LC.append(p[p["gross"].notna()])
    stc = stats(pd.concat(LC).assign(all_="placebo2"), ["all_", "h"])
    W("\nSecond placebo (close-entry): random day, R0 = that day's close-to-close abnormal return, |R0|>=1%, enter at the close, drift to later closes:\n")
    W(nes.md(pd.DataFrame([(h, int(r_["n"]), f"{r_['gross'] * 1e4:+.1f} ({r_['t']:+.1f})") for h, r_ in stc.set_index("h").iterrows()],
                          columns=["horizon", "N", "placebo gross bps (t)"])))
    W("\n(The placebo enters at the daily open, not the 09:35 print, so it measures gap continuation on days without a specific 8-K; it is a "
      "rough null for generic gap drift; the open print itself reverts on average (negative values), which the 09:35 entry avoids, not an exact replica of the real entry.)\n")
    W("\n### Share of total move (|R0| + drift to D+5) that occurs before entry, by session (|R0|>=1%)\n")
    sub = E[E["absb"].notna()].copy()
    sub["d5"] = sub["side"] * sub["ab5_5"]
    sub["a0"] = sub["r0_5"].abs()
    shr = []
    for s_, g in list(sub.groupby("session")) + [("all", sub)]:
        g = g[g["d5"].notna()]
        if len(g):
            shr.append((s_, len(g), f"{g['a0'].mean() * 1e4:.0f}", f"{g['d5'].mean() * 1e4:+.0f}", f"{g['a0'].mean() / (g['a0'].mean() + g['d5'].mean()):.0%}"))
    W(nes.md(pd.DataFrame(shr, columns=["session", "N", "mean |R0| bps", "mean drift to D+5 bps (signed)", "share before entry"])))
    W("\n### Entry sensitivity: 09:31 vs 09:35 (non-regular) / acceptance+1 vs +5 min (regular); |R0|>=1% defined at each entry\n")
    sens = []
    if "r0_1" in E:
        for lab, rcol, pref in (("5-min entry", "r0_5", "ab5"), ("1-min entry", "r0_1", "ab1")):
            sE = E[E[rcol].abs() >= 0.01].copy()
            sE["sd"] = np.sign(sE[rcol])
            for h in H:
                x = sE["sd"] * sE[f"{pref}_{h}"]
                c_ = cs(x.to_numpy(), sE["day"].to_numpy())
                nt = cs((x - sE["cost"]).to_numpy(), sE["day"].to_numpy())
                sens.append((lab, HN[h], c_["n"], f"{c_['mean'] * 1e4:+.1f} ({c_['t']:+.1f})", f"{nt['mean'] * 1e4:+.1f}"))
        W(nes.md(pd.DataFrame(sens, columns=["entry", "horizon", "N", "gross bps (t)", "net bps"])))

    W("\n## Limitations\n")
    W("- **Survivorship**: tickers come from the CURRENT submissions metadata of CIKs that filed XBRL balance sheets in any of 2019Q4/2021Q4/2023Q4/2025Q4. "
      "Companies that were delisted/renamed/acquired before 2025 and have no current exchange ticker are dropped (count in the funnel); "
      "companies that left after 2019 but filed in 2019Q4/2021Q4 are only kept if their metadata still holds a ticker. Reused tickers were dropped. "
      "Alpaca may also lack bars for old delisted tickers. This favours survivors, mostly biasing long-side results upward.\n"
      "- **Benchmark**: SPY with beta=1, no size/industry/beta adjustment; the 'abnormal' sign mixes in beta-driven moves for high/low-beta names.\n"
      "- **Shorts**: no borrow cost, no availability, no short-sale restrictions modelled; many small caps with negative 8-K news are hard to borrow. Short-side results are upper bounds.\n"
      "- **Entry price**: open of the first 1-minute bar at/after the target time (fallback to a bar up to 10 min later). This is optimistic for market orders in thin names and after news; costs are assumed, not measured.\n"
      "- **Timing**: acceptanceDateTime is the EDGAR acceptance time, the earliest 8-K availability on EDGAR, but NOT necessarily the first public disclosure. "
      "Items likely to be the FIRST public disclosure: 5.02, 1.01, 4.02, 3.01, 1.03, 2.05 (and often 2.01, 3.02, 5.07-adjacent). Items often PRECEDED by a wire press release hours earlier "
      "(8-K merely follows): 2.02 (earnings; the 8-K is usually filed at or after the release), 7.01 and 8.01 (Reg FD/other, often exhibit copies of press releases). "
      "For those, the measured R0 mostly reflects reaction to the already-public release, which inflates the 'before entry' share and the apparent reaction timing; "
      "continuation tests there say little about the 8-K itself.\n"
      "- **Price adjustment**: adjustment=all makes old prices split/dividend-adjusted, so the price buckets and dollar-volume (price x volume) for older years are distorted "
      "for names with later splits; buckets are therefore approximate.\n"
      "- **Dedupe/typing**: events are typed from item codes only (no text); merged same-day filings go to 'other/multi' when item sets differ; type 2.02+7.01 excludes 9.01.\n"
      "- **Multiple testing**: see E; cells overlap across horizons, families and event types. t-stats cluster by entry day only (not by symbol), N<30 clusters give NaN.\n"
      "- **Sampling**: type-period caps change type weights; pooled numbers weight types by sample size, not by population frequency.\n"
      "- **Placebo** is a daily-bar construction with a different entry price.\n")
    (RES / "edgar_pilot.md").write_text("\n".join(out))
    log("wrote results/edgar_pilot.md")


STAGE_FUNCS = {"events": stage_events, "daily": stage_daily, "minute": stage_sample, "analyze": stage_analyze}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", default="all", choices=["all", "sec", "events", "daily", "minute", "analyze"])
    a = ap.parse_args()
    print("Re-run from cache with: .venv/bin/python scripts/edgar_event_study.py --stage all")
    if a.stage in ("all", "sec"):
        stage_sec()
    for name in ("events", "daily", "minute", "analyze"):
        if a.stage in ("all", name) and name in globals().get("STAGE_FUNCS", {}):
            STAGE_FUNCS[name]()


if __name__ == "__main__":
    main()
