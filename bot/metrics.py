"""Owner: branch validation-dashboard."""
import pandas as pd


def compute_stats(equity: pd.Series, trades: pd.DataFrame) -> dict:
    """Keys: cagr, vol, sharpe, max_dd, calmar, n_trades, win_rate, avg_win, avg_loss, exposure."""
    raise NotImplementedError
