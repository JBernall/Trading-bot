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

    fig_blend(a.results, a.out)
    fig_multimarket(a.results, a.out)
    blend_leverage(a.results)


def fig_blend(results, out):
    """(f) 60/40 + trend v2 L/S blends (daily rebalanced), from equity_trend_v2.csv. Full sample, in-sample config."""
    f = os.path.join(results, "equity_trend_v2.csv")
    if not os.path.exists(f):
        print("skip f_blend: no equity_trend_v2.csv"); return
    e = pd.read_csv(f, index_col="Date", parse_dates=True)
    r = e[["strategy", "60_40_ES_ZN (price-only)"]].pct_change().fillna(0)
    t, b = r["strategy"], r["60_40_ES_ZN (price-only)"]
    tv = t * (b.std() / t.std())  # vol-matched (in-sample scalar)
    blends = {"100 % 60/40 (solo precio)": b, "100 % tendencia L/S": t,
              "70/30 60/40 + tendencia": 0.7 * b + 0.3 * t, "50/50 vol-igualada": 0.5 * b + 0.5 * tv}
    cols = ["#7a7a7a", "#e07a22", "#1f6f8b", "#5b8c3a"]
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(8, 6.4), sharex=True, gridspec_kw={"height_ratios": [3, 2]})
    for (k, x), c in zip(blends.items(), cols):
        eq = (1 + x).cumprod() * 100_000
        dd = eq / eq.cummax() - 1
        ax1.plot(eq.index, eq, color=c, lw=1.3, label=k)
        ax2.plot(dd.index, dd * 100, color=c, lw=1.1)
        yrs = len(x) / 252
        print(f"blend {k}: CAGR={(eq.iloc[-1] / 1e5) ** (1 / yrs) - 1:.3f} vol={x.std() * 252 ** .5:.3f} "
              f"maxDD={dd.min():.3f}")
    ax1.set_yscale("log"); ax1.set_ylabel("Capital (USD, log)")
    ax1.set_title(f"60/40 + tendencia v2 L/S, rebalanceo diario, {e.index[0].year}–{e.index[-1].year}\n"
                  "(muestra completa, dentro de muestra; bono solo precio)")
    ax1.legend(frameon=False, fontsize=8)
    ax2.set_ylabel("Caída desde máx. (%)")
    fig.tight_layout(); fig.savefig(os.path.join(out, "f_blend.png")); plt.close(fig)


def fig_multimarket(results, out):
    """(g) Per-market noise-area Sharpe (x1 costs, 2016-2026) from report_portfolio_mm.md (preregistered test)."""
    import re
    f = os.path.join(results, "report_portfolio_mm.md")
    if not os.path.exists(f):
        print("skip g_multimarket: no report_portfolio_mm.md"); return
    txt = open(f).read().split("## Per market, 2021-2026")[0]
    rows = re.findall(r"^\| (\w+) \| x1 \| [^|]+\| [^|]+\| ([-\d.]+) ± ([\d.]+) \|", txt, re.M)
    d = pd.DataFrame(rows, columns=["m", "sr", "se"]).astype({"sr": float, "se": float}).sort_values("sr")
    hi = {"QQQ", "XLK"}
    cols = ["#1f6f8b" if m in hi else ("#b0b0b0" if m != "SPY" else "#7a7a7a") for m in d.m]
    fig, ax = plt.subplots(figsize=(8, 4.2))
    ax.bar(d.m, d.sr, yerr=d.se, color=cols, capsize=3, error_kw={"lw": 0.8, "alpha": 0.6})
    ax.axhline(0, color="black", lw=0.8)
    ax.axhline(1.0, color="crimson", ls="--", lw=1)
    ax.text(-0.4, 1.05, "criterio Sharpe 1,0", color="crimson", fontsize=8)
    ax.set_ylabel("Sharpe (± 1 SE)")
    ax.set_title("Zona de ruido 1×, costes realistas (×1), 2016–2026, test preregistrado\n"
                 "azul: Nasdaq/tecnología (QQQ, XLK); QQQ y SPY ya se habían examinado")
    plt.setp(ax.get_xticklabels(), rotation=45)
    fig.tight_layout(); fig.savefig(os.path.join(out, "g_multimarket.png")); plt.close(fig)
    print("multimarket Sharpe x1:", dict(zip(d.m, d.sr)), "positive:", int((d.sr > 0).sum()))


def blend_leverage(results):
    """80 % noise-area 1x + 20 % QQQ buy&hold (OOS 2019-2026, daily rebalanced), levered L x, no financing.
    Weights were chosen after seeing the data."""
    for cost in ("papel", "conservador"):
        f = os.path.join(results, f"wf_intraday_QQQ_5m_{cost}_equity.csv")
        if not os.path.exists(f):
            print(f"skip blend leverage: no {f}"); continue
        e = pd.read_csv(f, index_col=0, parse_dates=True)
        r = e.pct_change()
        r.iloc[0] = e.iloc[0] - 1
        na = r["Noise-area 1x"]
        top = na.sort_values(ascending=False).head(10).sum() / na.sum()
        print(f"[{cost}] noise-area 1x: top-10 days / sum of daily returns = {top:.2f}")
        base = 0.8 * na + 0.2 * r["Buy & hold (close-close)"]
        print(f"[{cost}] 80/20 blend, levered (no financing), OOS {e.index[0].date()} -> {e.index[-1].date()}")
        print("| L | CAGR | Vol | Sharpe | MaxDD | Worst year | Years >= 50 % | Kill -25 % |")
        for L in range(1, 6):
            x = (L * base).clip(lower=-1)
            eq = (1 + x).cumprod()
            yrs = len(x) / 252
            dd = eq / eq.cummax() - 1
            yr = eq.resample("YE").last().pct_change()
            yr.iloc[0] = eq.resample("YE").last().iloc[0] - 1
            kill = dd[dd <= -0.25]
            print(f"| {L} | {eq.iloc[-1] ** (1 / yrs) - 1:+.1%} | {x.std() * 252 ** .5:.1%} | "
                  f"{x.mean() / x.std() * 252 ** .5:.2f} | {dd.min():.1%} | {yr.min():+.1%} ({yr.idxmin().year}) | "
                  f"{int((yr >= 0.5).sum())}/{len(yr)} | {kill.index[0].date() if len(kill) else 'no'} |")


if __name__ == "__main__":
    main()
