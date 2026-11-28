"""Owner: branch strategy-backtest. The ONE decision function shared by backtest and live."""
import pandas as pd
from bot.config import Params
from bot.contracts import DayPlan, Position


def plan_day(frames: dict[str, pd.DataFrame], date: pd.Timestamp, positions: list[Position],
             equity: float, cash: float, p: Params) -> DayPlan:
    """frames already contain IND_COLS. Uses data up to and including `date` only."""
    raise NotImplementedError
