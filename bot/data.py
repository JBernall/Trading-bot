"""Owner: branch data-indicators."""
from pathlib import Path
import pandas as pd
import yfinance as yf
from bot.contracts import PRICE_COLS


def _clean(df: pd.DataFrame) -> pd.DataFrame:
    if isinstance(df.columns, pd.MultiIndex):  # yfinance: (field, ticker)
        df = df.droplevel(1, axis=1)
    df = df.rename(columns=str.lower)[PRICE_COLS]
    df.index = pd.to_datetime(df.index).tz_localize(None)
    df.index.name, df.columns.name = "date", None
    return df[~df.index.duplicated(keep="last")].sort_index().dropna(subset=["close"])


def load_prices(tickers: list[str], start: str, end: str | None = None, cache_dir: str = "data/cache",
                force_refresh: bool = False) -> dict[str, pd.DataFrame]:
    """Daily adjusted OHLCV per ticker (contracts.PRICE_COLS), cached on disk."""
    Path(cache_dir).mkdir(parents=True, exist_ok=True)
    start_ts, end_ts = pd.Timestamp(start), (pd.Timestamp(end) if end else None)
    today = pd.Timestamp.today().normalize()
    need_last = (min(end_ts, today) if end_ts is not None else today) - pd.offsets.BDay(1)
    out = {}
    for t in tickers:
        path = Path(cache_dir) / f"{t}.csv"
        df = None
        if path.exists() and not force_refresh:
            df = pd.read_csv(path, index_col=0, parse_dates=True)
            if df.empty or df.index[0] > start_ts + pd.offsets.BDay(5) or df.index[-1] < need_last:
                df = None
        if df is None:
            try:
                raw = yf.download(t, start=start, end=end, auto_adjust=True, progress=False)
                if raw is None or raw.empty:
                    raise ValueError("empty download")
                df = _clean(raw)
                df.to_csv(path)
            except Exception as e:
                print(f"warning: skipping {t}: {e}")
                continue
        out[t] = df.loc[start_ts:end_ts, PRICE_COLS]
    return out
