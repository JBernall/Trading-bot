"""Intraday bar loader: CSV dir (data/intraday/<TICKER>_<interval>.csv) or yfinance fallback.
Returns tz-aware America/New_York OHLCV, regular session only (NYSE calendar incl. half-days),
index = bar START time, plus columns `session` (date), `session_open` / `session_close` (tz-aware XNYS
calendar open/close; a day whose first bar != session_open is missing its opening bar).

CSV timestamps: if they carry UTC offsets (e.g. download.py writes America/New_York with -05:00/-04:00, mixed
across DST) they are parsed with utc=True and converted. Naive timestamps are interpreted in `tz`
(default "America/New_York"); pass tz="UTC" for naive-UTC vendor exports.
Prices: Alpaca CSVs are downloaded with adjustment=all; the yfinance fallback uses auto_adjust=True
(split+dividend adjusted)."""
import re
from pathlib import Path
import pandas as pd

NY = "America/New_York"
# yfinance intraday look-back limits (yfinance rejects longer periods): 1m 7d/request (30d total),
# 2m-30m 60d, 1h 730d. See report for what was actually returned.
YF_PERIOD = {"1m": "7d", "2m": "60d", "5m": "60d", "15m": "60d", "30m": "60d", "1h": "730d", "60m": "730d"}
COLS = ["open", "high", "low", "close", "volume"]


def interval_minutes(interval: str) -> int:
    return 60 if interval in ("1h", "60m") else int(interval.rstrip("m"))


def regular_session(df: pd.DataFrame) -> pd.DataFrame:
    import exchange_calendars as xcals
    idx = df.index.tz_localize(NY) if df.index.tz is None else df.index.tz_convert(NY)
    df = df.set_axis(idx)
    sched = xcals.get_calendar("XNYS").schedule.loc[str(idx[0].date()):str(idx[-1].date())]
    o = dict(zip(sched.index.date, sched["open"].dt.tz_convert(NY)))
    c = dict(zip(sched.index.date, sched["close"].dt.tz_convert(NY)))
    dates = idx.date
    so = pd.DatetimeIndex([o.get(d, pd.NaT) for d in dates]).tz_convert(NY) if o else None
    sc = pd.DatetimeIndex([c.get(d, pd.NaT) for d in dates]).tz_convert(NY)
    keep = ~so.isna() & (idx >= so) & (idx < sc)
    out = df.loc[keep, COLS].copy()
    out["session"] = dates[keep]
    out["session_open"] = so[keep]
    out["session_close"] = sc[keep]
    return out.dropna(subset=["open", "high", "low", "close"])


_OFFSET = re.compile(r"(?:Z|[+-]\d{2}:?\d{2})$")


def load_csv(path: Path, tz: str = NY) -> pd.DataFrame:
    """Load OHLCV CSV (column `datetime` = bar start). Offsets present -> parsed as UTC instants;
    naive -> localized to `tz`. Returned index is tz-aware America/New_York."""
    df = pd.read_csv(path)
    df.columns = [c.lower() for c in df.columns]
    raw = df.pop("datetime").astype(str).str.strip()
    if raw.str.contains(_OFFSET).any():
        t = pd.DatetimeIndex(pd.to_datetime(raw, utc=True)).tz_convert(NY)
    else:
        t = pd.DatetimeIndex(pd.to_datetime(raw)).tz_localize(tz).tz_convert(NY)
    return df.set_index(t)[COLS].astype(float)


def load_yf(ticker: str, interval: str, period: str | None = None) -> pd.DataFrame:
    import yfinance as yf
    df = yf.download(ticker, interval=interval, period=period or YF_PERIOD.get(interval, "60d"),
                     auto_adjust=True, prepost=False, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df.columns = [c.lower() for c in df.columns]
    return df[COLS].astype(float)


def load_bars(ticker: str, interval: str = "5m", csv_dir: str | None = None, tz: str = NY) -> pd.DataFrame:
    if csv_dir:
        p = Path(csv_dir) / f"{ticker}_{interval}.csv"
        if p.exists():
            return regular_session(load_csv(p, tz))
    return regular_session(load_yf(ticker, interval))
