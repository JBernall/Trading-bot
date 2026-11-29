"""Passive buy-and-hold with band/annual rebalancing (BOT_STRATEGY=passive). Pure functions.

Weights are US proxies (SPY, IEF, ...); with IB_UNIVERSE=ucits the broker maps them to UCITS (VUAA, VDTY, ...).
"""
import math
import os
from dataclasses import dataclass
from datetime import date

DEFAULT_WEIGHTS = "SPY:0.6,IEF:0.4"
BAND = 0.05            # absolute drift that triggers a rebalance
MIN_ORDER_USD = 200.0  # smaller trades are skipped (commission drag)
CASH_BUFFER = 0.01     # fraction of equity kept as cash for commissions/slippage


@dataclass(frozen=True)
class Order:
    ticker: str
    side: str   # "BUY" | "SELL"
    qty: int


def parse_weights(s: str | None = None) -> dict[str, float]:
    s = s if s is not None else os.environ.get("PASSIVE_WEIGHTS", DEFAULT_WEIGHTS)
    w = {t.strip().upper(): float(x) for t, x in (p.split(":") for p in s.split(",") if p.strip())}
    if not w or any(v < 0 for v in w.values()) or sum(w.values()) > 1 + 1e-9:
        raise ValueError(f"PASSIVE_WEIGHTS must be TICKER:w,... with w>=0 and sum<=1, got {s!r}")
    return w


def current_weights(closes, positions, equity) -> dict[str, float]:
    return {t: q * closes.get(t, 0) / equity for t, q in positions.items() if q} if equity > 0 else {}


def needs_rebalance(closes, positions, equity, weights, last_rebalance, today, band=BAND) -> str | None:
    cur = current_weights(closes, positions, equity)
    if not any(cur.get(t) for t in weights):
        return "initial"
    if last_rebalance is None or last_rebalance.year < today.year:   # first run of each calendar year
        return "annual"
    drift = max(abs(cur.get(t, 0) - weights.get(t, 0)) for t in set(cur) | set(weights))
    return f"drift {drift:.1%}" if drift > band else None


def plan_passive(closes: dict[str, float], positions: dict[str, float], cash: float, equity: float,
                 weights: dict[str, float], last_rebalance: date | None, today: date,
                 band=BAND, min_order_usd=MIN_ORDER_USD, cash_buffer=CASH_BUFFER, force=False) -> list[Order]:
    """Orders to move to target weights (whole shares), sells first. [] when inside the band (unless `force`:
    a rebalance already in progress). `closes` must be the prices of the units in `positions` (USD)."""
    if not force and not needs_rebalance(closes, positions, equity, weights, last_rebalance, today, band):
        return []
    investable = equity * (1 - cash_buffer)
    sells, buys = [], []
    for t in sorted(set(weights) | {t for t, q in positions.items() if q}):
        px = closes.get(t)
        if not px:
            continue
        held = positions.get(t, 0)
        delta = math.floor(weights.get(t, 0) * investable / px + 1e-9) - held
        if abs(delta) * px < min_order_usd:
            continue
        (sells if delta < 0 else buys).append((t, delta, px))
    out = [Order(t, "SELL", int(math.floor(-d + 1e-9))) for t, d, _ in sells]
    avail = cash + sum(-d * px for _, d, px in sells) - cash_buffer * equity
    for t, d, px in buys:
        q = int(min(d, math.floor(max(avail, 0) / px)))
        if q * px >= min_order_usd:
            out.append(Order(t, "BUY", q))
            avail -= q * px
    return [o for o in out if o.qty > 0]
