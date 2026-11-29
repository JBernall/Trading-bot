import argparse
from pathlib import Path

from bot.intraday.data import load_bars, regular_session, load_csv, NY
from bot.intraday.report import write_report

ap = argparse.ArgumentParser(description="Intraday flat-at-close backtests (ORB, noise-area, Gao)")
ap.add_argument("--ticker", default="QQQ")
ap.add_argument("--interval", default="5m")
ap.add_argument("--csv-dir", default=None)
ap.add_argument("--tz", default=NY, help="timezone of naive CSV timestamps (offset-aware ones are converted)")
ap.add_argument("--futures", choices=["MES", "MNQ"], default=None,
                help="futures mode; requires <csv-dir>/<MES|MNQ>_<interval>.csv (real futures prices)")
ap.add_argument("--out", default="results")
a = ap.parse_args()

fut_csv = a.futures and a.csv_dir and Path(a.csv_dir) / f"{a.futures}_{a.interval}.csv"
if a.futures and fut_csv and fut_csv.exists():
    bars = regular_session(load_csv(fut_csv, a.tz))
    print(write_report(a.futures, a.interval, bars, f"CSV {fut_csv}", a.out, futures=a.futures))
else:
    if a.futures:
        print(f"No futures CSV for {a.futures} ({fut_csv or 'no --csv-dir'}); staying in fractional ETF mode.")
    csv = a.csv_dir and (Path(a.csv_dir) / f"{a.ticker}_{a.interval}.csv").exists()
    bars = load_bars(a.ticker, a.interval, a.csv_dir, a.tz)
    print(write_report(a.ticker, a.interval, bars, "CSV " + a.csv_dir if csv else "yfinance (auto_adjust)", a.out))
