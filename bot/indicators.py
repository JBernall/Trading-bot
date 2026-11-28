"""Owner: branch data-indicators."""
import pandas as pd
from bot.config import Params


def add_indicators(df: pd.DataFrame, p: Params) -> pd.DataFrame:
    """Return copy of df with contracts.IND_COLS added. No look-ahead: row t uses rows <= t only."""
    raise NotImplementedError
