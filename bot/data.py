"""Owner: branch data-indicators."""
import pandas as pd


def load_prices(tickers: list[str], start: str, end: str | None = None, cache_dir: str = "data/cache") -> dict[str, pd.DataFrame]:
    """Daily adjusted OHLCV per ticker (contracts.PRICE_COLS), cached on disk."""
    raise NotImplementedError
