"""Intraday bar loader: CSV dir (data/intraday/<TICKER>_<interval>.csv) or yfinance fallback.
Returns tz-aware America/New_York OHLCV, regular session only (NYSE calendar incl. half-days),
index = bar START time, plus columns `session` (date) and `session_close` (tz-aware close time)."""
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
    out["session_close"] = sc[keep]
    return out.dropna(subset=["open", "high", "low", "close"])


def load_csv(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path)
    df.columns = [c.lower() for c in df.columns]
    t = pd.DatetimeIndex(pd.to_datetime(df.pop("datetime")))
    return df.set_index(t)[COLS].astype(float)


def load_yf(ticker: str, interval: str, period: str | None = None) -> pd.DataFrame:
    import yfinance as yf
    df = yf.download(ticker, interval=interval, period=period or YF_PERIOD.get(interval, "60d"),
                     auto_adjust=False, prepost=False, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df.columns = [c.lower() for c in df.columns]
    return df[COLS].astype(float)


def load_bars(ticker: str, interval: str = "5m", csv_dir: str | None = None) -> pd.DataFrame:
    if csv_dir:
        p = Path(csv_dir) / f"{ticker}_{interval}.csv"
        if p.exists():
            return regular_session(load_csv(p))
    return regular_session(load_yf(ticker, interval))
