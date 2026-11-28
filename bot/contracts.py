"""Shared data contracts between modules. Branches must NOT edit this file.

Timing convention (identical in backtest and live):
  plan_day(..., date=D) runs AFTER the close of D using data up to and including D.
  - Entries: limit buy for D+1 at buy target; filled on D+1 if low <= limit
    (fill price = min(open, limit)). Stop/TP orders rest from D+1.
  - Technical exits detected at close of D execute at open of D+1.
  - Stops / take-profits are resting orders: engine checks them intraday on D+1
    (stop wins ties; TP only from the day after the fill).
"""
from dataclasses import dataclass, field
import pandas as pd

# ---- price frames: dict[ticker, DataFrame] ----------------------------------
PRICE_COLS = ["open", "high", "low", "close", "volume"]   # tz-naive DatetimeIndex, ascending, adjusted

# ---- columns added by indicators.add_indicators(df, params) -----------------
IND_COLS = [
    "ema_fast", "ema_mid", "ema_slow",
    "ema_fast_slope", "ema_mid_slope",     # ema[t] - ema[t-1]
    "adx", "plus_di", "minus_di",          # Wilder
    "cmf",                                 # Chaikin Money Flow, [-1, 1]
    "rsi",                                 # Wilder, 0..100
    "atr", "atr_pct",                      # atr_pct = atr / close (fraction, 0.015 == 1.5%)
    "hl_avg",                              # rolling mean of (high - low) over params.hl_window
    "adtv",                                # rolling mean of close*volume over params.adtv_window
    "ret",                                 # close.pct_change()
]


@dataclass
class Position:
    ticker: str
    qty: float
    entry_price: float
    entry_date: pd.Timestamp
    stop: float
    take_profit: float
    tp1_done: bool = False
    leverage: float = 1.0


@dataclass
class Entry:
    ticker: str
    qty: float
    limit_price: float
    stop: float
    take_profit: float
    leverage: float = 1.0
    ck: float = 1.0


@dataclass
class Exit:
    ticker: str
    qty: float          # full position qty unless partial
    reason: str         # "trend", "rsi", "corr", "port_vol", "port_corr", "emergency", "cost"


@dataclass
class StopUpdate:
    ticker: str
    stop: float
    take_profit: float


@dataclass
class DayPlan:
    date: pd.Timestamp
    mode: str                                   # "aggressive" | "conservative"
    entries: list[Entry] = field(default_factory=list)
    exits: list[Exit] = field(default_factory=list)
    updates: list[StopUpdate] = field(default_factory=list)
    vetoes: dict[str, str] = field(default_factory=dict)   # ticker -> first rule that blocked it (audit log)


@dataclass
class Result:
    equity: pd.Series          # daily equity, DatetimeIndex
    trades: pd.DataFrame       # TRADE_COLS, one row per (partial) close
    plans: list[DayPlan] = field(default_factory=list)


TRADE_COLS = ["ticker", "entry_date", "entry_price", "exit_date", "exit_price", "qty", "pnl", "reason"]

# ---- SQLite schema used by bot/live (writer) and bot/dashboard (reader) ------
SCHEMA = """
CREATE TABLE IF NOT EXISTS positions (ticker TEXT PRIMARY KEY, qty REAL, entry_price REAL, entry_date TEXT,
  stop REAL, take_profit REAL, tp1_done INTEGER, leverage REAL);
CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, ticker TEXT, side TEXT,
  qty REAL, kind TEXT, price REAL, status TEXT, broker_id TEXT);
CREATE TABLE IF NOT EXISTS decisions (id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT, ticker TEXT,
  action TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS equity (date TEXT PRIMARY KEY, equity REAL, cash REAL);
CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, level TEXT, message TEXT);
"""
