"""Download intraday bars to data/intraday/<TICKER>_<interval>.csv (datetime, open, high, low, close, volume;
America/New_York, regular session only). Sources: Alpaca market data v2 REST, IBKR via ib_async (read-only).
Resumes from the last timestamp in an existing CSV and appends per chunk.

  python -m bot.intraday.download --source alpaca --ticker SPY --interval 1m --start 2016-01-01
  python -m bot.intraday.download --ticker SPY --interval 1m --check
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from pathlib import Path

import pandas as pd

from bot.intraday.data import COLS, NY, load_csv, regular_session

ALPACA_URL = "https://data.alpaca.markets/v2/stocks/{symbol}/bars"
ALPACA_TF = {"1m": "1Min", "5m": "5Min"}
IB_BAR = {"1m": "1 min", "5m": "5 mins"}
# IB chunk per request: 1 min bars -> '1 W' (~2k bars, well inside IB's per-request cap), 5 mins -> '1 M'.
IB_CHUNK = {"1m": ("1 W", pd.Timedelta(days=7)), "5m": ("1 M", pd.Timedelta(days=30))}


def csv_path(out: str, ticker: str, interval: str) -> Path:
    return Path(out) / f"{ticker}_{interval}.csv"


def last_timestamp(path: Path):
    if not path.exists() or path.stat().st_size == 0:
        return None
    df = pd.read_csv(path, usecols=["datetime"])
    if df.empty:
        return None
    return pd.Timestamp(df["datetime"].iloc[-1]).tz_convert(NY) if pd.Timestamp(df["datetime"].iloc[-1]).tzinfo \
        else pd.Timestamp(df["datetime"].iloc[-1]).tz_localize(NY)


def append_bars(path: Path, df: pd.DataFrame, after=None) -> int:
    """Filter to regular session, drop rows <= after, append to CSV. Returns rows written."""
    if df.empty:
        return 0
    df = regular_session(df.sort_index())[COLS]
    df = df[~df.index.duplicated()]
    if after is not None:
        df = df[df.index > after]
    if df.empty:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    out = df.copy()
    out.index = out.index.strftime("%Y-%m-%d %H:%M:%S%z").str.replace(r"(\d\d)(\d\d)$", r"\1:\2", regex=True)
    out.index.name = "datetime"
    out.to_csv(path, mode="a", header=not path.exists() or path.stat().st_size == 0)
    return len(out)


def month_chunks(start: pd.Timestamp, end: pd.Timestamp):
    cur = start
    while cur < end:
        nxt = min((cur + pd.offsets.MonthBegin(1)).normalize(), end)
        yield cur, nxt
        cur = nxt


# ---------------- Alpaca ----------------
def _get_json(url, headers, urlopen, retries=6, sleep=time.sleep):
    for attempt in range(retries):
        try:
            with urlopen(urllib.request.Request(url, headers=headers), timeout=60) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code == 429 or e.code >= 500:
                sleep(min(60, 2 ** attempt))
                continue
            raise RuntimeError(f"Alpaca HTTP {e.code}: {e.read()[:300]!r}") from None
        except urllib.error.URLError:
            sleep(min(60, 2 ** attempt))
    raise RuntimeError("Alpaca: too many retries")


def alpaca_bars(symbol, interval, start, end, feed="iex", urlopen=urllib.request.urlopen, sleep=time.sleep):
    """All bars in [start, end) following next_page_token. Returns UTC-indexed DataFrame."""
    key, secret = os.environ.get("ALPACA_API_KEY_ID"), os.environ.get("ALPACA_API_SECRET_KEY")
    if not key or not secret:
        raise SystemExit("Faltan ALPACA_API_KEY_ID / ALPACA_API_SECRET_KEY en el entorno")
    headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
    rfc = lambda ts: ts.tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ")   # Alpaca rejects fractional seconds
    params = {"timeframe": ALPACA_TF[interval], "start": rfc(start), "end": rfc(end), "limit": 10000,
              "adjustment": "all", "feed": feed}
    rows, token = [], None
    while True:
        q = dict(params, **({"page_token": token} if token else {}))
        data = _get_json(ALPACA_URL.format(symbol=symbol) + "?" + urllib.parse.urlencode(q), headers, urlopen,
                         sleep=sleep)
        rows += data.get("bars") or []
        token = data.get("next_page_token")
        if not token:
            break
    if not rows:
        return pd.DataFrame(columns=COLS)
    df = pd.DataFrame(rows)
    idx = pd.DatetimeIndex(pd.to_datetime(df["t"], utc=True))
    return pd.DataFrame({"open": df["o"].values, "high": df["h"].values, "low": df["l"].values,
                         "close": df["c"].values, "volume": df["v"].values}, index=idx)


def download_alpaca(ticker, interval, start, end, out, feed="iex", urlopen=urllib.request.urlopen,
                    sleep=time.sleep, log=print):
    path = csv_path(out, ticker, interval)
    last = last_timestamp(path)
    s = max(start, last + pd.Timedelta(minutes=1)) if last is not None else start
    total = 0
    for a, b in month_chunks(s, end):
        n = append_bars(path, alpaca_bars(ticker, interval, a, b, feed, urlopen, sleep), last)
        if n:
            last = last_timestamp(path)
        total += n
        log(f"{ticker} {a.date()}..{b.date()}: +{n}")
    return total


# ---------------- IBKR ----------------
def plan_ib_chunks(start: pd.Timestamp, end: pd.Timestamp, interval: str):
    """End datetimes (walking backwards from end) and IB duration string covering [start, end]."""
    dur, step = IB_CHUNK[interval]
    ends, cur = [], end
    while cur > start:
        ends.append(cur)
        cur = cur - step
    return dur, ends


class Pacer:
    """IB pacing: <=60 historical requests per rolling 10 min, >=15 s between identical requests."""

    def __init__(self, max_req=60, window=600.0, identical_gap=15.0, clock=time.monotonic, sleep=time.sleep):
        self.max_req, self.window, self.gap = max_req, window, identical_gap
        self.clock, self.sleep, self.times, self.last_by_key = clock, sleep, deque(), {}

    def wait_time(self, key=None) -> float:
        now = self.clock()
        while self.times and now - self.times[0] >= self.window:
            self.times.popleft()
        w = 0.0
        if len(self.times) >= self.max_req:
            w = self.window - (now - self.times[0])
        if key in self.last_by_key:
            w = max(w, self.gap - (now - self.last_by_key[key]))
        return max(0.0, w)

    def acquire(self, key=None):
        w = self.wait_time(key)
        if w > 0:
            self.sleep(w)
        t = self.clock()
        self.times.append(t)
        self.last_by_key[key] = t


def ib_contract(ticker):
    from ib_async import ContFuture, Stock
    if ticker.startswith("@"):  # e.g. @MES -> continuous future on CME
        return ContFuture(ticker[1:], "CME")
    return Stock(ticker, "SMART", "USD")


def download_ibkr(ticker, interval, start, end, out, ib=None, pacer=None, log=print):
    path = csv_path(out, ticker.lstrip("@"), interval)
    last = last_timestamp(path)
    s = last if last is not None else start
    own = ib is None
    if own:
        from ib_async import IB
        ib = IB()
        ib.connect(os.environ.get("IB_HOST", "127.0.0.1"), int(os.environ.get("IB_PORT", 4002)),
                   clientId=int(os.environ.get("IB_CLIENT_ID", 7)), readonly=True)
    pacer = pacer or Pacer()
    contract = ib_contract(ticker)
    if hasattr(ib, "qualifyContracts"):
        ib.qualifyContracts(contract)
    dur, ends = plan_ib_chunks(s, end, interval)
    frames = []
    try:
        for e in ends:
            # ContFuture does not accept an explicit endDateTime in IB; only "" (now) works -> one request.
            edt = "" if ticker.startswith("@") else e.tz_convert("UTC").strftime("%Y%m%d-%H:%M:%S")
            pacer.acquire((edt, dur))
            bars = ib.reqHistoricalData(contract, endDateTime=edt, durationStr=dur, barSizeSetting=IB_BAR[interval],
                                        whatToShow="TRADES", useRTH=True, formatDate=2)
            if bars:
                df = pd.DataFrame([{"t": b.date, "open": b.open, "high": b.high, "low": b.low, "close": b.close,
                                    "volume": b.volume} for b in bars])
                frames.append(df.set_index(pd.DatetimeIndex(pd.to_datetime(df.pop("t"), utc=True))))
            log(f"{ticker} hasta {e}: {len(bars or [])} barras")
            if ticker.startswith("@") or not bars:
                break
    finally:
        if own:
            ib.disconnect()
    if not frames:
        return 0
    df = pd.concat(frames).sort_index()
    df = df[(df.index >= start.tz_convert("UTC")) & (df.index < end.tz_convert("UTC"))]
    return append_bars(path, df[~df.index.duplicated()], last)


# ---------------- Check ----------------
def check(path: Path, out=None) -> dict:
    out = out or sys.stdout
    import exchange_calendars as xcals
    df = regular_session(load_csv(path))
    sessions = pd.Index(sorted(set(df["session"])))
    cal = xcals.get_calendar("XNYS").sessions_in_range(str(sessions[0]), str(sessions[-1]))
    expected = set(cal.date)
    missing = sorted(expected - set(sessions))
    per = df.groupby("session").size()
    res = {"first": str(sessions[0]), "last": str(sessions[-1]), "sessions": len(sessions),
           "expected": len(expected), "missing": len(missing), "bars": len(df),
           "bars_per_session": per.describe()[["min", "50%", "max"]].to_dict()}
    print(f"{path}: {res['first']} -> {res['last']} | sesiones {res['sessions']}/{res['expected']} "
          f"| faltan {res['missing']} | barras {res['bars']}", file=out)
    print(f"barras/sesión: min {per.min()} mediana {per.median():.0f} max {per.max()}", file=out)
    if missing:
        print("primeras sesiones faltantes: " + ", ".join(map(str, missing[:10])), file=out)
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m bot.intraday.download")
    ap.add_argument("--source", choices=["alpaca", "ibkr"], default="alpaca")
    ap.add_argument("--ticker", default="SPY", help="ETF/acción; '@MES' = futuro continuo CME (solo IBKR)")
    ap.add_argument("--interval", choices=["1m", "5m"], default="1m")
    ap.add_argument("--start", default="2016-01-01")
    ap.add_argument("--end", default=None)
    ap.add_argument("--out", default="data/intraday")
    ap.add_argument("--feed", choices=["iex", "sip"], default="iex")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    if a.check:
        check(csv_path(a.out, a.ticker.lstrip("@"), a.interval))
        return
    start = pd.Timestamp(a.start, tz=NY)
    # free Alpaca plans reject SIP data from the last 15 minutes -> default end 16 min ago
    end = pd.Timestamp(a.end, tz=NY) if a.end else (pd.Timestamp.now(tz=NY) - pd.Timedelta(minutes=16)).floor("min")
    if a.source == "alpaca":
        n = download_alpaca(a.ticker, a.interval, start, end, a.out, a.feed)
    else:
        n = download_ibkr(a.ticker, a.interval, start, end, a.out)
    print(f"escritas {n} filas en {csv_path(a.out, a.ticker.lstrip('@'), a.interval)}")


if __name__ == "__main__":
    main()
