"""hunt_E_audit: adversarial, independent re-implementation of the "QQQ noise-area momentum" claim.

Does NOT import scripts/hunt_E.py. Reads data/intraday/*_5m.csv and QQQ_1m.csv (bars labelled by START, NY time),
optionally fetches SMH/TQQQ 5-min bars from Alpaca's data API (cached under data/hunt_E_audit/, credentials never printed).

  .venv/bin/python scripts/hunt_E_audit.py --fetch-only   # download replication symbols (rate limited)
  .venv/bin/python scripts/hunt_E_audit.py                # run the audit, write results/hunt_E_audit.md
"""
from __future__ import annotations

import sys
import urllib.parse
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "intraday"
CACHE = ROOT / "data" / "hunt_E_audit"
OUT = ROOT / "results" / "hunt_E_audit.md"

DISC = ("2016-01-04", "2020-12-31")
CONF = ("2021-01-01", "2025-11-27")
LOCK = ("2025-11-28", "2026-11-27")
POOL = (DISC[0], CONF[1])
ALL = (DISC[0], LOCK[1])
PERIODS = (("Discovery", DISC), ("Confirmation", CONF), ("Lockbox", LOCK), ("Pooled D+C", POOL), ("All 2016-26", ALL))
MNQ_MULT = 82.0          # MNQ notional ~ 2 x NDX ~ 82 x QQQ
TICK, COMM = 0.50, 0.62  # usd per MNQ tick, usd commission+fees per side
WARM = 21                # days dropped at the start for every cell (max lookback 20 + 1)

VERDICT = """**FRAGILE** (not an artefact of code or look-ahead; not confirmed as an edge).

What the audit could NOT break:
- The numbers reproduce exactly from raw bars with an independent implementation (trades, bps, t, every year to 1e-16). Band uses
  prior days only, open is the 09:30 print, timestamps are bar-start, half-days close at the last print. One real flaw (afternoon
  checkpoints blanked for 14 sessions after each half-day) changes nothing material.
- k=1/14d/30min is not a spike: all 27 cells of the k x lookback x interval surface have pooled net t > 2 (claimed cell ranks 7th;
  60-min checks are better, 15-min worse). Filling 1 minute late with 2 ticks still gives pooled t ~3.2; 5 minutes late with 2 ticks ~2.6.

The 3 strongest reasons it is not CONFIRMED:
1. The split is not out-of-sample and the effect is instrument-specific. `results/wf_intraday_QQQ_5m_*.md` and
   `analysis_intraday_QQQ.md` (2026-11-29) ran this same rule on this same QQQ file through 2026-11 before hunt_E was "pre-registered",
   so discovery/confirmation/lockbox were all already seen and Bonferroni-12 undercounts the looks. With the frozen spec SPY is
   null (pooled t ~1.2 at 1 bp), IWM and DIA are significantly NEGATIVE (t ~-2.2). On new data the frozen spec is positive for the
   tech baskets XLK (pooled t 2.6) and SMH (pooled t 2.7), but both are 0.6-0.8 correlated with the QQQ P&L (not independent
   samples), both FAIL in discovery (t 0.8-0.9) and only work 2021+, and 1 bp/side is optimistic for SMH. That is weak
   partial replication of a "tech trend-day since 2021" effect, not of the 2016-25 claim.
2. It is a long-gamma payoff carried by a handful of days: the best 1% of days (25-28) are 73-75% of net P&L; without them pooled
   t = 1.26 (0.9 if 2018 is also dropped). 2025-04-09 alone is +8.6 points. On the quietest 60% of days it loses ~11 bps/day; the
   regression intercept is -23 to -28 bps/day (t -9 to -12): nothing is left that is not the size of the day's move.
3. Discovery is thin and spec-dependent: 2018 is 30 of the 36 points earned in 2016-20; discovery t > 2 in only 11/27 surface cells
   (median 1.6); anchoring the band on the open alone (instead of max/min of open and previous close) gives discovery t = 0.1 and pooled t = 1.9.

Forward test needed to confirm the pooled net mean at t > 2 with the observed per-day sd (~55 bps): **~775 trading days (3.1 years)**
at the claimed fill and cost; ~1,200 days (4.8 years) with a 1-minute-late fill and 2 ticks. A 1-contract paper/forward test cannot
confirm or kill this in under 3 years; a kill rule should be set on drawdown, not on significance.
"""


# ----------------------------------------------------------------------------- data
def load_mat(path: Path, step: int):
    df = pd.read_csv(path)
    s = df["datetime"].astype(str)
    date = s.str.slice(0, 10).to_numpy()
    mins = s.str.slice(11, 13).astype(int).to_numpy() * 60 + s.str.slice(14, 16).astype(int).to_numpy() - 570
    ok = (mins >= 0) & (mins < 390) & (mins % step == 0)
    dates = np.unique(date[ok])
    di = np.searchsorted(dates, date[ok])
    bi = mins[ok] // step
    O = np.full((len(dates), 390 // step), np.nan)
    C = O.copy()
    O[di, bi] = df["open"].to_numpy(float)[ok]
    C[di, bi] = df["close"].to_numpy(float)[ok]
    return pd.to_datetime(dates), O, C


def fetch(sym: str) -> Path:
    out = CACHE / f"{sym}_5m.csv"
    if out.exists():
        return out
    sys.path.insert(0, str(ROOT / "scripts"))
    import news_event_study as nes
    nes.LIM = nes.Limiter(55)
    CACHE.mkdir(parents=True, exist_ok=True)
    q = {"timeframe": "5Min", "start": "2016-01-04T00:00:00Z", "end": "2026-11-28T00:00:00Z", "limit": 10000,
         "adjustment": "all", "feed": "sip", "sort": "asc"}
    rows, tok, n = [], None, 0
    while True:
        qq = dict(q, **({"page_token": tok} if tok else {}))
        d = nes.get_json(f"https://data.alpaca.markets/v2/stocks/{sym}/bars?" + urllib.parse.urlencode(qq))
        rows.extend(d.get("bars") or [])
        tok = d.get("next_page_token")
        n += 1
        if not tok:
            break
    df = pd.DataFrame(rows)
    t = pd.to_datetime(df["t"], utc=True).dt.tz_convert("America/New_York")
    hm = t.dt.hour * 60 + t.dt.minute
    keep = (hm >= 570) & (hm < 960)
    res = pd.DataFrame({"datetime": t.dt.strftime("%Y-%m-%d %H:%M:%S")[keep], "open": df["o"][keep], "high": df["h"][keep],
                        "low": df["l"][keep], "close": df["c"][keep], "volume": df["v"][keep]})
    res.to_csv(out, index=False)
    print(f"fetched {sym}: {len(res)} RTH bars in {n} requests", flush=True)
    return out


# ----------------------------------------------------------------------------- strategy (independent implementation)
def day_stats(O, C):
    nd, nb = C.shape
    valid = ~np.isnan(C)
    last = np.where(valid.any(1), nb - 1 - np.argmax(valid[:, ::-1], axis=1), -1)
    dc = np.where(last >= 0, C[np.arange(nd), np.maximum(last, 0)], np.nan)
    return last, dc, np.r_[np.nan, dc[:-1]]


def sigma_mat(O, C, L, strict):
    """Mean |close(t)/open - 1| over the L PRIOR days. strict: any missing bar in the window -> NaN (the claimant's
    behaviour, which blanks afternoons for L days after each half-day); otherwise the last L available prior days."""
    am = pd.DataFrame(np.abs(C / O[:, [0]] - 1.0))
    if strict:
        return am.rolling(L, min_periods=L).mean().shift(1).to_numpy()
    cols = {}
    for c in am.columns:
        s = am[c].dropna()
        cols[c] = s.rolling(L).mean().reindex(am.index).ffill().shift(1)
    return pd.DataFrame(cols).to_numpy()


def checkpoints(interval):
    # bar index j starts at 09:30 + 5j min. checks 10:00 .. 15:30 (60-min: 10:00 .. 15:00)
    return [j for j in range(6, 73) if (5 * j - 30) % interval == 0]


def sim(O, C, k=1.0, L=14, interval=30, use_pc=True, strict=False, F=None, sigma=None):
    """Signal on close of bar j-1 (ends at the checkpoint), fill at F[d, j] (default O[d, j] = next bar open)."""
    nd, nb = C.shape
    F = O if F is None else F
    last, dc, pc = day_stats(O, C)
    sg = sigma_mat(O, C, L, strict) if sigma is None else sigma
    chk = checkpoints(interval)
    gross, sides = np.zeros(nd), np.zeros(nd)
    trades = []  # (day, j_entry, j_exit, dir, ret)
    for d in range(nd):
        op = O[d, 0]
        if last[d] < 0 or np.isnan(op) or (use_pc and np.isnan(pc[d])):
            continue
        hi, lo = (max(op, pc[d]), min(op, pc[d])) if use_pc else (op, op)
        pos, entry, je = 0, np.nan, -1
        for j in chk:
            if j > last[d]:
                break
            px, s, f = C[d, j - 1], sg[d, j - 1], F[d, j]
            if np.isnan(px) or np.isnan(s) or np.isnan(f):
                continue
            tgt = 1 if px > hi * (1 + k * s) else (-1 if px < lo * (1 - k * s) else 0)
            if tgt == pos:
                continue
            if pos:
                r = pos * (f / entry - 1.0)
                gross[d] += r
                sides[d] += 1
                trades.append((d, je, j, pos, r))
            if tgt:
                entry, je = f, j
                sides[d] += 1
            pos = tgt
        if pos:
            r = pos * (dc[d] / entry - 1.0)
            gross[d] += r
            sides[d] += 1
            trades.append((d, je, 99, pos, r))
    return gross, sides, trades


def nw_t(x, lag=5):
    x = np.asarray(x, float)
    n = len(x)
    if n < 30 or x.std() == 0:
        return float("nan")
    e = x - x.mean()
    v = e @ e / n
    for h in range(1, lag + 1):
        v += 2 * (1 - h / (lag + 1)) * (e[h:] @ e[:-h]) / n
    return float(x.mean() / np.sqrt(v / n))


def net_series(dates, O, gross, sides, usd=None, bps=None):
    cost = (usd / (MNQ_MULT * O[:, 0])) if usd is not None else np.full(len(dates), bps * 1e-4)
    cost = np.nan_to_num(cost)
    return pd.Series(gross - sides * cost, index=dates), pd.Series(gross, index=dates), pd.Series(sides, index=dates)


def summ(net, gross, sides, per, warm=WARM):
    net, gross, sides = net.iloc[warm:], gross.iloc[warm:], sides.iloc[warm:]
    n, g, s = net.loc[per[0]:per[1]], gross.loc[per[0]:per[1]], sides.loc[per[0]:per[1]]
    ntr = s.sum() / 2
    return {"days": len(n), "trades": int(round(ntr)), "gross": 1e4 * g.sum() / ntr if ntr else np.nan,
            "net": 1e4 * n.sum() / ntr if ntr else np.nan, "t": nw_t(n.to_numpy()),
            "ann": 252 * n.mean(), "sh": n.mean() / n.std() * np.sqrt(252) if n.std() > 0 else np.nan,
            "mean_d": n.mean(), "sd_d": n.std()}


def row(r):
    return f"{r['trades']} | {r['gross']:+.2f} | {r['net']:+.2f} | {r['t']:+.2f} | {r['ann']:+.1%} | {r['sh']:+.2f}"


HDR = "Trades | Gross bps/tr | Net bps/tr | t (NW5) | Ann ret | Sharpe"
SEP = "---|---|---|---|---|---"


def main() -> int:
    if "--fetch-only" in sys.argv:
        for s in ("SMH", "TQQQ"):
            try:
                fetch(s)
            except Exception as e:  # noqa: BLE001
                print(f"fetch {s} failed: {type(e).__name__}", flush=True)
        return 0

    md = ["# hunt_E audit: QQQ noise-area momentum (adversarial, independent re-implementation)\n",
          "Script: `scripts/hunt_E_audit.py` (does not import `hunt_E.py`). MNQ costs per side = ticks x $0.50 + $0.62 on 82 x QQQ notional. "
          "t = Newey-West lag 5 on the daily net series (zero on no-trade days).\n"]
    dates, O, C = load_mat(DATA / "QQQ_5m.csv", 5)
    FUT = TICK + COMM

    # ---------------- 0. data checks
    d1, O1, C1 = load_mat(DATA / "QQQ_1m.csv", 1)
    common = dates.intersection(d1)
    a, b = np.searchsorted(dates, common), np.searchsorted(d1, common)
    o_ok = np.isclose(O[a], O1[b][:, 0::5], rtol=0, atol=0.011) | np.isnan(O[a]) | np.isnan(O1[b][:, 0::5])
    c_ok = np.isclose(C[a], C1[b][:, 4::5], rtol=0, atol=0.011) | np.isnan(C[a]) | np.isnan(C1[b][:, 4::5])
    last, dc, pc = day_stats(O, C)
    half = int((last < 77).sum())
    miss = int(np.isnan(C[np.arange(len(dates))[:, None], np.arange(78)[None, :]] ).sum() - sum(77 - last[last >= 0]))
    no_open = int(np.isnan(O[:, 0]).sum())
    md.append("## 0. Data and timestamp checks\n")
    md.append(f"- QQQ 5m: {len(dates)} days {dates[0].date()}..{dates[-1].date()}; short sessions (last bar before 15:55): {half}; "
              f"missing bars inside sessions: {miss}; days without a 09:30 bar: {no_open}.")
    md.append(f"- 5m label = bar START: 5m open == 1m open of the same minute in {o_ok.mean():.2%} of bars; 5m close == 1m close of "
              f"minute +4 in {c_ok.mean():.2%} ({len(common)} common days). So the signal 'close of the bar before the checkpoint' is the last "
              "print before hh:00/hh:30 and the fill 'next bar open' is the first print after it: no look-ahead in the timestamps.")
    md.append("- Prices are dividend-adjusted (QQQ 2016-01-04 open 101.11 vs ~109.9 traded). Intraday ratios are unaffected; cost in bps is "
              "slightly OVERstated in early years (conservative).")
    md.append("- sigma uses only days d-L..d-1 (verified by construction here and by the exact reconciliation below); open = open of the "
              "09:30 bar; band anchored on max/min(open, previous close) as in the published rule.\n")

    # ---------------- 1. reconciliation
    md.append("## 1. Independent re-implementation vs the claim\n")
    md.append(f"| Version | Period | {HDR} |\n|---|---|{SEP}|")
    claim = {"Discovery": (985, 5.42, 3.59, 2.09), "Confirmation": (1021, 6.64, 5.89, 3.42), "Lockbox": (191, 5.53, 5.12, 1.35),
             "Pooled D+C": (2006, 6.04, 4.76, 3.91)}
    for nm, (tr, g, n, t) in claim.items():
        md.append(f"| CLAIM (hunt_E.md) | {nm} | {tr} | {g:+.2f} | {n:+.2f} | {t:+.2f} | | |")
    base = {}
    variants = (("A. replica (claimant's NaN handling, warm-up 15)", dict(strict=True), 15),
                ("B. audit base: sigma = last 14 AVAILABLE prior days", dict(strict=False), WARM),
                ("C. band on the open only (ignore previous close)", dict(strict=False, use_pc=False), WARM))
    for nm, kw, warm in variants:
        g, s, tr = sim(O, C, **kw)
        ns = net_series(dates, O, g, s, usd=FUT)
        base[nm[0]] = (g, s, tr, ns)
        for pn, per in PERIODS:
            md.append(f"| {nm} | {pn} | {row(summ(*ns, per, warm=warm))} |")
    gA, sA, trA, nsA = base["A"]
    gB, sB, trB, nsB = base["B"]
    # yearly reconciliation against the claimant's CSV
    try:
        by = pd.read_csv(ROOT / "results" / "hunt_E_by_year.csv")
        by = by[(by.instr == "QQQ") & (by.variant == "NOISE")].set_index("year")["net_ret"]
        mine = nsA[0].iloc[15:].loc[POOL[0]:POOL[1]]
        mine = mine.groupby(mine.index.year).sum()
        md.append(f"\nYearly net (replica A) vs `hunt_E_by_year.csv`: max abs difference {float((mine - by).abs().max()):.2e} "
                  f"over {len(by)} years (the claimant publishes no trade list, so the reconciliation is by day-sum per year, trade count and bps).")
    except Exception as e:  # noqa: BLE001
        md.append(f"\n(yearly reconciliation unavailable: {type(e).__name__})")
    strict_sig = sigma_mat(O, C, 14, True)
    chk = checkpoints(30)
    blanks = int(np.isnan(strict_sig[15:, [j - 1 for j in chk]]).any(axis=1).sum())
    md.append(f"\nImplementation flaw found (not look-ahead): the claimant's `rolling(14, min_periods=14)` returns NaN for every afternoon "
              f"checkpoint during the 14 sessions after each half-day, so on {blanks} days ({blanks/len(dates):.0%}) some checkpoints are silently "
              "skipped (positions can neither be opened nor closed there). Version B removes that; the difference between A and B is the size of the effect.\n")

    # ---------------- 2. costs / fills
    md.append("## 2. Fill and cost realism (audit base B, MNQ)\n")
    idx5 = np.searchsorted(d1, dates)
    has1 = (idx5 < len(d1)) & (d1[np.minimum(idx5, len(d1) - 1)] == dates)
    C1a = np.full((len(dates), 390), np.nan)
    O1a = C1a.copy()
    C1a[has1], O1a[has1] = C1[idx5[has1]], O1[idx5[has1]]
    F_1mclose = C1a[:, 0::5]          # close of the first minute after the checkpoint (1 min late)
    F_1mopen2 = O1a[:, 1::5]          # open of the second minute (hh:01:00)
    F_1mopen2 = np.c_[F_1mopen2]
    F_5close = C                      # close of the next 5m bar (5 min late)
    F_next5open = np.c_[O[:, 1:], np.full(len(dates), np.nan)]
    fills = (("next 5m bar OPEN (claim)", None), ("1 min late: close of the hh:00 1-min bar", F_1mclose),
             ("1 min late: open of the hh:01 1-min bar", F_1mopen2), ("5 min late: next 5m bar CLOSE", F_5close))
    md.append(f"| Fill | Cost/side | Period | {HDR} |\n|---|---|---|{SEP}|")
    fill_res = {}
    for fn, F in fills:
        g, s, tr = sim(O, C, F=F)
        for cn, usd in (("1 tick", FUT), ("2 ticks (+1 extra)", 2 * TICK + COMM), ("3 ticks", 3 * TICK + COMM), ("2x claim cost", 2 * FUT)):
            ns = net_series(dates, O, g, s, usd=usd)
            for pn, per in PERIODS:
                r = summ(*ns, per)
                fill_res[(fn, cn, pn)] = r
                if pn in ("Pooled D+C", "All 2016-26") or (cn == "1 tick"):
                    md.append(f"| {fn} | {cn} | {pn} | {row(r)} |")
    # adverse drift right after the signal
    dr1, dr5, gap = [], [], []
    for (d, je, jx, p, r) in trB:
        if not np.isnan(F_1mclose[d, je]):
            dr1.append(p * (F_1mclose[d, je] / O[d, je] - 1))
        dr5.append(p * (C[d, je] / O[d, je] - 1))
        gap.append(p * (O[d, je] / C[d, je - 1] - 1))
    op_px = np.nanmedian(O[:, 0])
    md.append(f"\nEntry micro-structure ({len(trB)} round trips): signal-close -> fill-open gap in trade direction {1e4*np.mean(gap):+.2f} bps; "
              f"drift in trade direction during the first minute after the fill {1e4*np.mean(dr1):+.2f} bps (t {np.mean(dr1)/np.std(dr1)*np.sqrt(len(dr1)):+.1f}), "
              f"first 5 minutes {1e4*np.mean(dr5):+.2f} bps (t {np.mean(dr5)/np.std(dr5)*np.sqrt(len(dr5)):+.1f}). Positive = the price keeps running "
              "away from a late order, i.e. the first-print fill is optimistic by that amount per ENTRY.")
    md.append(f"One MNQ tick = {1e4*TICK/(MNQ_MULT*O[-1,0]):.2f} bps at today's price, {1e4*TICK/(MNQ_MULT*op_px):.2f} bps at the sample median "
              "(adjusted) price. MNQ did not exist before May 2019; 2016-19 would have been NQ (same tick in bps, lower fee share).\n")

    # ---------------- 3. robustness surface
    md.append("## 3. Robustness the claimant did not choose (audit base, MNQ 1 tick, next-bar-open fill)\n")
    md.append("Net bps/trade and NW t, pooled discovery+confirmation / all 2016-26. Claimed cell = k 1.0, lookback 14, 30 min.\n")
    md.append("| check interval | lookback | k=0.8 | k=1.0 | k=1.2 |\n|---|---|---|---|---|")
    surf = {}
    for iv in (15, 30, 60):
        for L in (10, 14, 20):
            sg = sigma_mat(O, C, L, False)
            cells = []
            for k in (0.8, 1.0, 1.2):
                g, s, _ = sim(O, C, k=k, L=L, interval=iv, sigma=sg)
                ns = net_series(dates, O, g, s, usd=FUT)
                rp, ra = summ(*ns, POOL), summ(*ns, ALL)
                rd, rc = summ(*ns, DISC), summ(*ns, CONF)
                surf[(iv, L, k)] = (rp, ra, rd, rc)
                cells.append(f"{rp['net']:+.2f} (t {rp['t']:+.2f}) / {ra['net']:+.2f} (t {ra['t']:+.2f})")
            md.append(f"| {iv} min | {L} | " + " | ".join(cells) + " |")
    tp = np.array([v[0]["t"] for v in surf.values()])
    td = np.array([v[2]["t"] for v in surf.values()])
    tc = np.array([v[3]["t"] for v in surf.values()])
    base_t = surf[(30, 14, 1.0)][0]["t"]
    md.append(f"\nSurface summary (27 cells): pooled t min {tp.min():+.2f} / median {np.median(tp):+.2f} / max {tp.max():+.2f}; claimed cell {base_t:+.2f} "
              f"(rank {int((tp > base_t).sum()) + 1} of 27). Cells with pooled t > 2: {int((tp > 2).sum())}/27; > 2.87: {int((tp > 2.87).sum())}/27. "
              f"Discovery t > 2 in {int((td > 2).sum())}/27 cells (median {np.median(td):+.2f}); confirmation t > 2 in {int((tc > 2).sum())}/27 (median {np.median(tc):+.2f}).")
    by_iv = {iv: np.mean([surf[(iv, L, k)][0]["t"] for L in (10, 14, 20) for k in (0.8, 1.0, 1.2)]) for iv in (15, 30, 60)}
    md.append("Mean pooled t by check interval: " + ", ".join(f"{iv} min {v:+.2f}" for iv, v in by_iv.items()) + ".\n")

    netB = nsB[0].iloc[WARM:]
    md.append("### Yearly (audit base B, net of 1 tick + fee)\n")
    md.append("| Year | Days | Trades | Net sum | Net bps/tr | t (NW5) | Net sum, 1-min-late fill |\n|---|---|---|---|---|---|---|")
    g1, s1, _ = sim(O, C, F=F_1mclose)
    net1 = net_series(dates, O, g1, s1, usd=FUT)[0].iloc[WARM:]
    sB_s = nsB[2].iloc[WARM:]
    for y, grp in netB.groupby(netB.index.year):
        ntr = sB_s.loc[grp.index].sum() / 2
        md.append(f"| {y} | {len(grp)} | {ntr:.0f} | {grp.sum():+.1%} | {1e4*grp.sum()/ntr:+.2f} | {nw_t(grp.to_numpy()):+.2f} | {net1.loc[grp.index].sum():+.1%} |")
    md.append("\n### Concentration\n")
    md.append("| Sample | Days | Net sum | Mean bps/day | t (NW5) |\n|---|---|---|---|---|")
    for pn, per in (("Pooled D+C", POOL), ("All 2016-26", ALL)):
        x = netB.loc[per[0]:per[1]]
        n1 = int(np.ceil(0.01 * len(x)))
        srt = x.sort_values(ascending=False)
        for lab, y in ((f"{pn}: all days", x), (f"{pn}: without best 1% ({n1} days)", x.drop(srt.index[:n1])),
                       (f"{pn}: without best AND worst 1%", x.drop(srt.index[:n1]).drop(srt.index[-n1:])),
                       (f"{pn}: without 2018", x[x.index.year != 2018]),
                       (f"{pn}: without 2018 and best 1%", x.drop(srt.index[:n1])[lambda z: z.index.year != 2018])):
            md.append(f"| {lab} | {len(y)} | {y.sum():+.1%} | {1e4*y.mean():+.2f} | {nw_t(y.to_numpy()):+.2f} |")
        md.append(f"| {pn}: share of net P&L from best 1% of days | | {srt.iloc[:n1].sum()/x.sum():.0%} | | |")
    md.append("")
    oc_all = pd.Series(dc / O[:, 0] - 1.0, index=dates)
    gap_all = pd.Series(O[:, 0] / pc - 1.0, index=dates)
    top = netB.loc[ALL[0]:ALL[1]].sort_values(ascending=False).head(12)
    md.append("Best 12 days (net, open-to-close QQQ move, overnight gap): " +
              "; ".join(f"{d.date()} {v:+.1%} (oc {oc_all[d]:+.1%}, gap {gap_all[d]:+.1%})" for d, v in top.items()) + ".\n")
    md.append("### Gross P&L by ENTRY checkpoint (audit base B, all 2016-26; exit whenever the rule exits)\n")
    md.append("| Entry time | Round trips | Gross sum | Gross bps/trade | Long share |\n|---|---|---|---|---|")
    tb = pd.DataFrame(trB, columns=["d", "je", "jx", "dir", "ret"])
    tb = tb[tb.d >= WARM]
    for je, grp in tb.groupby("je"):
        mm = 570 + 5 * je
        md.append(f"| {mm//60:02d}:{mm%60:02d} | {len(grp)} | {grp.ret.sum():+.1%} | {1e4*grp.ret.mean():+.2f} | {(grp.dir > 0).mean():.0%} |")
    lg, sh = tb[tb.dir > 0], tb[tb.dir < 0]
    md.append(f"\nLong round trips {len(lg)}: {1e4*lg.ret.mean():+.2f} bps gross; short {len(sh)}: {1e4*sh.ret.mean():+.2f} bps gross. "
              f"Median round trip {1e4*tb.ret.median():+.2f} bps; win rate {(tb.ret > 0).mean():.0%}.\n")

    # ---------------- 4. out-of-instrument replication
    md.append("## 4. Out-of-instrument replication, frozen spec (k=1, 14d, 30 min, next-bar-open fill), run once\n")
    md.append("ETF cost 1 bp per side (claimant's ETF convention). XLK was already on disk but never used by hunt_E; SMH/TQQQ fetched "
              "from Alpaca (SIP, adjustment=all). TQQQ is 3x QQQ, so it is a mechanical echo, not independent evidence. QQQ shown at the same 1 bp cost for comparison.\n")
    md.append(f"| Instr | Period | {HDR} |\n|---|---|{SEP}|")
    rep = {}
    for sym, path in (("QQQ", DATA / "QQQ_5m.csv"), ("XLK", DATA / "XLK_5m.csv"), ("SMH", CACHE / "SMH_5m.csv"), ("TQQQ", CACHE / "TQQQ_5m.csv"),
                      ("SPY", DATA / "SPY_5m.csv"), ("IWM", DATA / "IWM_5m.csv"), ("DIA", DATA / "DIA_5m.csv")):
        if not path.exists():
            md.append(f"| {sym} | not fetched (time limit) | | | | | | |")
            continue
        dts, Os, Cs = load_mat(path, 5)
        g, s, _ = sim(Os, Cs)
        ns = net_series(dts, Os, g, s, bps=1.0)
        for pn, per in PERIODS:
            r = summ(*ns, per)
            rep[(sym, pn)] = r
            md.append(f"| {sym} | {pn} | {row(r)} |")
        if sym != "QQQ":
            x, y = ns[0].iloc[WARM:], nsB[1].iloc[WARM:] - nsB[2].iloc[WARM:] * 1e-4
            j = x.index.intersection(y.index)
            rep[(sym, "corr")] = float(np.corrcoef(x.loc[j], y.loc[j])[0, 1])
    md.append("\nDaily P&L correlation with QQQ noise-area: " + ", ".join(f"{k[0]} {v:+.2f}" for k, v in rep.items() if k[1] == "corr") + ".\n")

    # ---------------- 5. beta to volatility / trend days
    md.append("## 5. Is it long-volatility / trend-day beta?\n")
    cc = pd.Series(dc / pc - 1.0, index=dates).iloc[WARM:]
    oc = pd.Series(dc / O[:, 0] - 1.0, index=dates).iloc[WARM:]
    y = netB.loc[ALL[0]:ALL[1]]
    X0 = pd.DataFrame({"abs_cc": cc.abs(), "sign_oc": np.sign(oc), "abs_oc": oc.abs()}).loc[y.index].fillna(0)

    def ols(cols):
        X = np.c_[np.ones(len(y)), X0[cols].to_numpy()]
        beta, *_ = np.linalg.lstsq(X, y.to_numpy(), rcond=None)
        e = y.to_numpy() - X @ beta
        XtXi = np.linalg.inv(X.T @ X)
        V = XtXi @ (X.T * e**2) @ X @ XtXi  # White
        return beta, beta / np.sqrt(np.diag(V)), 1 - e.var() / y.var()

    md.append("OLS on all days 2016-26, White t-stats. P&L and regressors in return units; intercept in bps/day.\n")
    md.append("| Regressors | Intercept bps/day (t) | b |abs close-close| (t) | b sign(open-close) bps (t) | b |abs open-close| (t) | R2 |\n|---|---|---|---|---|---|")
    for cols in (["abs_cc"], ["abs_cc", "sign_oc"], ["abs_oc", "sign_oc"]):
        b, t, r2 = ols(cols)
        d = dict(zip(cols, zip(b[1:], t[1:])))
        f = lambda c, sc=1.0: f"{d[c][0]*sc:+.3f} ({d[c][1]:+.1f})" if c in d else ""
        md.append(f"| {' + '.join(cols)} | {1e4*b[0]:+.2f} ({t[0]:+.1f}) | {f('abs_cc')} | {f('sign_oc', 1e4)} | {f('abs_oc')} | {r2:.2f} |")
    q = pd.qcut(X0["abs_oc"], 5, labels=False)
    md.append("\nMean net bps/day by quintile of |open-to-close| (1 = quietest): " +
              ", ".join(f"Q{int(i)+1} {1e4*y[q == i].mean():+.1f}" for i in range(5)) +
              f". Raw mean {1e4*y.mean():+.2f} bps/day; mean |close-close| {1e4*X0['abs_cc'].mean():.0f} bps.")
    md.append("Reading: the intercept is what the rule earns on a day with zero absolute move, i.e. the 'premium' paid for the long-gamma "
              "profile; the unconditional mean is positive only because realised absolute moves were large enough to cover it. There is no "
              "return left that is unrelated to the size of the day's move.\n")

    # ---------------- 6. forward test
    md.append("## 6. Forward-test size\n")
    md.append("| Basis | Mean bps/day | SD bps/day | Days for t>2 (iid) | Years |\n|---|---|---|---|---|")
    fw = {}
    for lab, (fn, cn) in (("claim fill, 1 tick", ("next 5m bar OPEN (claim)", "1 tick")),
                          ("1 min late, 2 ticks", ("1 min late: close of the hh:00 1-min bar", "2 ticks (+1 extra)")),
                          ("5 min late, 2 ticks", ("5 min late: next 5m bar CLOSE", "2 ticks (+1 extra)"))):
        r = fill_res[(fn, cn, "Pooled D+C")]
        n = (2 * r["sd_d"] / r["mean_d"]) ** 2 if r["mean_d"] > 0 else float("inf")
        fw[lab] = n
        md.append(f"| Pooled D+C, {lab} | {1e4*r['mean_d']:+.2f} | {1e4*r['sd_d']:.1f} | {n:,.0f} | {n/252:.1f} |")
    md.append("")
    md.append("## Verdict\n")
    md.append(VERDICT)
    OUT.write_text("\n".join(md) + "\n")
    print("\n".join(md))
    return 0


if __name__ == "__main__":
    sys.exit(main())
