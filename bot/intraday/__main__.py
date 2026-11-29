import argparse
from pathlib import Path

from bot.intraday.data import load_bars
from bot.intraday.report import write_report

ap = argparse.ArgumentParser(description="Intraday flat-at-close backtests (ORB, noise-area, Gao)")
ap.add_argument("--ticker", default="QQQ")
ap.add_argument("--interval", default="5m")
ap.add_argument("--csv-dir", default=None)
ap.add_argument("--out", default="results")
a = ap.parse_args()
csv = a.csv_dir and (Path(a.csv_dir) / f"{a.ticker}_{a.interval}.csv").exists()
bars = load_bars(a.ticker, a.interval, a.csv_dir)
print(write_report(a.ticker, a.interval, bars, "CSV " + a.csv_dir if csv else "yfinance", a.out))
