"""Owner: branch validation-dashboard."""
import numpy as np
import pandas as pd


def max_drawdown(equity: pd.Series) -> float:
    if len(equity) == 0:
        return 0.0
    return float((equity / equity.cummax() - 1).min())


def compute_stats(equity: pd.Series, trades: pd.DataFrame) -> dict:
    """Keys: cagr, vol, sharpe, max_dd, calmar, n_trades, win_rate, avg_win, avg_loss, exposure."""
    equity = equity.dropna()
    s = dict(cagr=0.0, vol=0.0, sharpe=0.0, max_dd=0.0, calmar=0.0, n_trades=0,
             win_rate=0.0, avg_win=0.0, avg_loss=0.0, exposure=0.0)
    if len(equity) >= 2 and equity.iloc[0] > 0:
        years = (len(equity) - 1) / 252
        s["cagr"] = float((equity.iloc[-1] / equity.iloc[0]) ** (1 / years) - 1) if equity.iloc[-1] > 0 else -1.0
        r = equity.pct_change().dropna()
        sd = float(r.std()) if len(r) > 1 else 0.0
        if sd > 1e-12:
            s["vol"] = sd * np.sqrt(252)
            s["sharpe"] = float(r.mean() / sd * np.sqrt(252))
        s["max_dd"] = max_drawdown(equity)
        s["calmar"] = s["cagr"] / -s["max_dd"] if s["max_dd"] < 0 else 0.0
    if trades is not None and len(trades):
        pnl = trades["pnl"].astype(float)
        s["n_trades"] = int(len(pnl))
        s["win_rate"] = float((pnl > 0).mean())
        s["avg_win"] = float(pnl[pnl > 0].mean()) if (pnl > 0).any() else 0.0
        s["avg_loss"] = float(pnl[pnl <= 0].mean()) if (pnl <= 0).any() else 0.0
        if len(equity):
            held = np.zeros(len(equity), dtype=bool)
            for a, b in zip(pd.to_datetime(trades["entry_date"]), pd.to_datetime(trades["exit_date"])):
                held |= (equity.index >= a) & (equity.index <= b)
            s["exposure"] = float(held.mean())
    return s
