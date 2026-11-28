"""Owner: branch strategy-backtest."""
import pandas as pd
from bot.config import Params
from bot.contracts import Result


def run_backtest(frames: dict[str, pd.DataFrame], p: Params, start: str | None = None, end: str | None = None,
                 initial_capital: float | None = None) -> Result:
    """frames already contain IND_COLS. Simulates plan_day fills day by day."""
    raise NotImplementedError
