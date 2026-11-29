"""Figures for docs/paper.md, reproducible from results/*.csv.

Usage: python scripts/make_figures.py [--results results] [--out docs/img]
Dev-only dependency: matplotlib (not in requirements.txt).
Prints the derived numbers quoted in the paper (annual OOS returns, trade stats).
"""
import argparse
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

C = {"lite": "#1f6f8b", "mark3": "#e07a22", "buy_hold": "#7a7a7a", "tsmom": "#5b8c3a"}
NAMES = {"lite": "Lite (OOS, universo IB)", "mark3": "Mark 3 (OOS, universo completo)", "buy_hold": "Comprar y mantener (universo IB)", "tsmom": "Momentum 12 m (universo IB)"}

plt.rcParams.update({"figure.dpi": 130, "axes.spines.top": False, "axes.spines.right": False,
                     "axes.grid": True, "grid.alpha": 0.3, "font.size": 10})


def load_oos(results):
    lite = pd.read_csv(os.path.join(results, "equity_lite_ib.csv"), index_col="date", parse_dates=True)
    m3 = pd.read_csv(os.path.join(results, "equity.csv"), index_col="date", parse_dates=True)
    start = lite["oos_strategy"].first_valid_index()
    s = pd.DataFrame({"lite": lite["oos_strategy"], "buy_hold": lite["buy_hold"], "tsmom": lite["tsmom"]}).loc[start:]
    s["mark3"] = m3["oos_strategy"].reindex(s.index)
    s = s.ffill().dropna()
    return s / s.iloc[0] * 10_000  # rebased to 10,000 at OOS start


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default="results")
    ap.add_argument("--out", default="docs/img")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    eq = load_oos(a.results)
    order = ["lite", "mark3", "buy_hold", "tsmom"]
    print(f"OOS window {eq.index[0].date()} -> {eq.index[-1].date()}")
    print("NOTE: buy_hold/tsmom series here are the IB-universe (22 tickers) benchmarks from equity_lite_ib.csv")

    # (a) equity log
    fig, ax = plt.subplots(figsize=(8, 4.2))
    for k in order:
        ax.plot(eq.index, eq[k], color=C[k], lw=1.6 if k in ("lite", "mark3") else 1.1, label=NAMES[k])
    ax.set_yscale("log")
    ax.set_title("Capital fuera de muestra (walk-forward), base 10.000, escala log")
    ax.set_ylabel("Capital (USD, log)")
    ax.legend(frameon=False)
    fig.tight_layout(); fig.savefig(os.path.join(a.out, "a_equity_oos.png")); plt.close(fig)

    # (b) drawdowns
    dd = eq / eq.cummax() - 1
    fig, ax = plt.subplots(figsize=(8, 3.8))
    for k in order:
        ax.plot(dd.index, dd[k] * 100, color=C[k], lw=1.2, label=NAMES[k])
    ax.set_title("Caída desde máximos (drawdown), fuera de muestra")
    ax.set_ylabel("%")
    ax.legend(frameon=False, loc="lower left")
    fig.tight_layout(); fig.savefig(os.path.join(a.out, "b_drawdown_oos.png")); plt.close(fig)
    print("Max DD (rebased OOS series):", {k: round(float(dd[k].min()), 3) for k in order})

    # (c) annual returns
    ye = eq.resample("YE").last()
    first = eq.iloc[[0]]
    ann = pd.concat([first, ye]).pct_change().dropna()
    ann.index = ann.index.year
    ann = ann[~ann.index.duplicated(keep="last")]
    fig, ax = plt.subplots(figsize=(9, 4))
    w = 0.2
    x = np.arange(len(ann))
    for i, k in enumerate(order):
        ax.bar(x + (i - 1.5) * w, ann[k] * 100, w, color=C[k], label=NAMES[k])
    ax.axhline(50, color="crimson", ls="--", lw=1)
    ax.text(x[0] - 0.5, 51.5, "objetivo 50 %", color="crimson", fontsize=8)
    ax.set_xticks(x); ax.set_xticklabels([str(y) for y in ann.index], rotation=45)
    ax.set_title(f"Rentabilidad por año natural, fuera de muestra ({ann.index[-1]} parcial)")
    ax.set_ylabel("%")
    ax.legend(frameon=False, ncol=4, fontsize=8, loc="upper left", bbox_to_anchor=(0, -0.18))
    fig.tight_layout(); fig.savefig(os.path.join(a.out, "c_annual_returns.png")); plt.close(fig)
    print("Annual returns (%):\n" + (ann[order] * 100).round(1).to_string())

    # (d) leverage curves
    fig, ax1 = plt.subplots(figsize=(8, 4))
    for lab, f, k in [("Lite", "scenarios_lite_ib_oos.csv", "lite"), ("Mark 3", "scenarios_mark3_oos.csv", "mark3")]:
        s = pd.read_csv(os.path.join(a.results, f))
        ax1.plot(s.L, s.cagr * 100, "o-", color=C[k], label=f"{lab}: CAGR")
        ax1.plot(s.L, s.max_dd * 100, "s--", color=C[k], alpha=0.6, label=f"{lab}: caída máx.")
        md = os.path.join(a.results, f.replace(".csv", ".md"))
        import re
        m = re.search(r"max achievable CAGR ([\d.-]+)% at L=([\d.]+)", open(md).read())
        if m:  # optimum from the scenarios report (may fall between grid points, e.g. L=1.5)
            c, L = float(m.group(1)), float(m.group(2))
            ax1.plot([L], [c], "*", ms=14, color=C[k], mec="black", zorder=5)
            ax1.annotate(f"máx. {c:.1f} % (×{L:g})".replace(".", ","), (L, c), xytext=(6, 8),
                         textcoords="offset points", fontsize=8, color=C[k])
    ax1.axhline(50, color="crimson", ls="--", lw=1)
    ax1.axhline(-25, color="black", ls=":", lw=1)
    ax1.text(1, 52, "objetivo 50 %", color="crimson", fontsize=8)
    ax1.text(1, -23, "kill switch −25 %", fontsize=8)
    ax1.set_xlabel("Apalancamiento constante L (×)")
    ax1.set_ylabel("%")
    ax1.set_title("Apalancamiento frente a CAGR y caída máxima (OOS, financiación 6 %)")
    ax1.legend(frameon=False, fontsize=8, ncol=2)
    fig.tight_layout(); fig.savefig(os.path.join(a.out, "d_leverage.png")); plt.close(fig)

    # (e) trade return distribution
    fig, ax = plt.subplots(figsize=(8, 3.8))
    for lab, f, k in [("Lite (muestra completa, universo IB)", "trades_lite_ib.csv", "lite"),
                      ("Mark 3 (muestra completa)", "trades.csv", "mark3")]:
        t = pd.read_csv(os.path.join(a.results, f))
        r = (t.exit_price / t.entry_price - 1) * 100
        ax.hist(r.clip(-30, 30), bins=80, alpha=0.55, color=C[k], label=lab)
        print(f"{lab}: n={len(r)} median={r.median():.2f}% mean={r.mean():.2f}% "
              f"p5={r.quantile(.05):.2f}% p95={r.quantile(.95):.2f}% win={(t.pnl > 0).mean():.3f}")
    ax.set_title("Rentabilidad por operación, muestra completa\n(salida / entrada − 1, recortada a ±30 %)")
    ax.set_xlabel("% por operación (antes de costes)"); ax.set_ylabel("Nº de operaciones")
    ax.legend(frameon=False)
    fig.tight_layout(); fig.savefig(os.path.join(a.out, "e_trade_returns.png")); plt.close(fig)


if __name__ == "__main__":
    main()
