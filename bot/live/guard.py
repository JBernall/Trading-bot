"""Hard limits independent of the strategy (PLAN.md §8). Pure functions."""
import os
from dataclasses import replace
from pathlib import Path
from bot.config import LEVERAGE_CAPS, MAX_DAILY_LOSS_KILL, MAX_DRAWDOWN_KILL, META
from bot.contracts import DayPlan

MAX_ORDER_FRACTION = 0.25   # max margin per order (notional / leverage), fraction of equity
MAX_ORDERS_PER_DAY = 10     # entries + exits; stop updates are modifications, not counted


def kill_path() -> Path:
    return Path(os.environ.get("BOT_KILL_FILE", "KILL"))


def kill_file_present() -> bool:
    return kill_path().exists()


def pause_path() -> Path:
    return Path(os.environ.get("BOT_PAUSE_FILE", "PAUSE"))


def pause_file_present() -> bool:
    """PAUSE = no new entries; exits/stops keep being managed (unlike KILL, which flattens)."""
    return pause_path().exists()


def check_kill(equity_history: list[float], today_equity: float) -> str | None:
    if equity_history:
        prev, peak = equity_history[-1], max(max(equity_history), today_equity)
        if prev > 0 and today_equity / prev - 1 <= -MAX_DAILY_LOSS_KILL:
            return f"daily loss {today_equity / prev - 1:.2%} breaches -{MAX_DAILY_LOSS_KILL:.0%}"
        if peak > 0 and today_equity / peak - 1 <= -MAX_DRAWDOWN_KILL:
            return f"drawdown {today_equity / peak - 1:.2%} breaches -{MAX_DRAWDOWN_KILL:.0%}"
    return None


def check_orders(plan: DayPlan, equity: float) -> tuple[DayPlan, list[str]]:
    """Drop entries that break hard limits. Exits are always kept (they reduce risk)."""
    violations, entries = [], []
    budget = MAX_ORDERS_PER_DAY - len(plan.exits)
    for e in plan.entries:
        cap = LEVERAGE_CAPS.get(META.get(e.ticker, {}).get("asset_class"), 1)
        if e.qty <= 0 or e.limit_price <= 0:
            violations.append(f"{e.ticker}: bad qty/price")
        elif e.leverage > cap:
            violations.append(f"{e.ticker}: leverage {e.leverage} > cap {cap}")
        elif e.qty * e.limit_price / e.leverage > MAX_ORDER_FRACTION * equity:
            violations.append(f"{e.ticker}: order {e.qty * e.limit_price:.0f} > {MAX_ORDER_FRACTION:.0%} equity")
        elif len(entries) >= budget:
            violations.append(f"{e.ticker}: max {MAX_ORDERS_PER_DAY} orders/day")
        else:
            entries.append(e)
    return replace(plan, entries=entries), violations


def reconcile(db_positions: dict[str, float], broker_positions: dict[str, float]) -> list[str]:
    out = []
    for t in sorted(set(db_positions) | set(broker_positions)):
        a, b = db_positions.get(t, 0), broker_positions.get(t, 0)
        if abs(a - b) > 1e-6:
            out.append(f"{t}: db={a} broker={b}")
    return out


def check_passive_orders(orders, prices: dict[str, float], equity: float, cash: float,
                         weights: dict[str, float], band: float) -> tuple[list, list[str]]:
    """Passive mode: per-order notional <= (target weight + band) of equity, max orders/day, and no margin
    (buys must fit in cash + this run's sell proceeds). Sells are always kept. `prices` = order prices."""
    kept, violations = [], []
    avail = cash + sum(o.qty * prices.get(o.ticker, 0) for o in orders if o.side == "SELL")
    for o in orders:
        px = prices.get(o.ticker, 0)
        if o.side == "SELL":
            kept.append(o)
        elif o.qty <= 0 or px <= 0:
            violations.append(f"{o.ticker}: bad qty/price")
        elif o.qty * px > (weights.get(o.ticker, 0) + band) * equity:
            violations.append(f"{o.ticker}: order {o.qty * px:.0f} > {weights.get(o.ticker, 0) + band:.0%} equity")
        elif o.qty * px > avail + 1e-6:
            violations.append(f"{o.ticker}: order {o.qty * px:.0f} > cash {avail:.0f} (no margin)")
        elif len(kept) >= MAX_ORDERS_PER_DAY:
            violations.append(f"{o.ticker}: max {MAX_ORDERS_PER_DAY} orders/day")
        else:
            kept.append(o)
            avail -= o.qty * px
    return kept, violations
