"""Nasdaq-100 volatility target (variant V5 of scripts/hunt_C.py, results/hunt_C.md). Pure functions.

Leverage L = min(cap, target / 20-day realised vol annualised), decided on the last close of the week and traded
on the next session. L is delivered with a 1x and a 3x daily product so that w1 + 3*w3 = L and w1 + w3 <= 1;
L < 1 leaves the rest in cash. Proxies: QQQ (1x) and TQQQ (3x); UCITS equivalents e.g. CSNDX/EQQQ and QQQ3.

This is index beta with a volatility brake, NOT a validated edge: out of sample its Sharpe equals 1x Nasdaq.
"""
import math
import os
from datetime import date

TARGET_VOL = 0.20
WINDOW = 20
MAX_LEV = 3.0          # as tested; lower with VOLTARGET_MAX_LEV (1.0 = never use the 3x product)
ONE_X, THREE_X = "QQQ", "TQQQ"


def max_lev() -> float:
    v = float(os.environ.get("VOLTARGET_MAX_LEV", MAX_LEV))
    if not 0 < v <= MAX_LEV:
        raise ValueError(f"VOLTARGET_MAX_LEV must be in (0, {MAX_LEV}], got {v}")
    return v


def target_leverage(closes, target=TARGET_VOL, window=WINDOW, cap=None) -> float | None:
    """closes: daily closes of the 1x index, oldest first, last = decision close. None if not enough history."""
    cap = max_lev() if cap is None else cap
    c = [float(x) for x in closes][-(window + 1):]
    if len(c) < window + 1 or min(c) <= 0:
        return None
    r = [c[i] / c[i - 1] - 1 for i in range(1, len(c))]
    m = sum(r) / len(r)
    vol = math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1) * 252)
    return cap if vol <= 0 else min(cap, target / vol)


def weights(lev: float) -> dict[str, float]:
    """Capital weights of the 1x and 3x products delivering `lev` (0..3); the remainder is cash."""
    lev = max(0.0, min(MAX_LEV, lev))
    if lev <= 1:
        return {ONE_X: lev}
    w3 = (lev - 1) / 2
    return {ONE_X: 1 - w3, THREE_X: w3}


def is_rebalance_day(today: date, last_decision: date | None, next_session: date | None = None) -> bool:
    """Weekly, on the LAST session of the ISO week (as backtested); orders go out the next session.
    `last_decision` = date of the previous leverage decision (not of the fills). `next_session` = next trading
    day after `today`; without it Friday is assumed (ponytail: wrong on Friday holidays, pass next_session).
    A missed week-end run is caught up on the next run (>= 7 days since the last decision)."""
    if last_decision is None or (today - last_decision).days >= 7:
        return True
    if last_decision >= today:
        return False
    week_end = next_session.isocalendar()[:2] != today.isocalendar()[:2] if next_session else today.weekday() == 4
    return week_end


if __name__ == "__main__":   # self-check
    flat = [100 * 1.001 ** i for i in range(30)]
    assert target_leverage(flat, cap=3.0) == 3.0                       # ~zero vol -> cap
    noisy = [100 * (1.02 if i % 2 else 0.98) ** 1 * (1 + 0.0001 * i) for i in range(30)]
    L = target_leverage(noisy, cap=3.0)
    assert 0 < L < 1, L                                                # ~32% daily-swing vol -> below 1x
    assert target_leverage([100] * 5) is None
    for lev in (0, 0.5, 1, 1.4, 2, 3):
        w = weights(lev)
        assert abs(w.get(ONE_X, 0) + 3 * w.get(THREE_X, 0) - lev) < 1e-12 and sum(w.values()) <= 1 + 1e-12
    assert is_rebalance_day(date(2026, 12, 11), date(2026, 12, 4)) and not is_rebalance_day(date(2026, 12, 9), date(2026, 12, 4))
    # Friday 2026-12-25 is a holiday: Thursday 24th is the week's last session
    assert is_rebalance_day(date(2026, 12, 24), date(2026, 12, 18), next_session=date(2026, 12, 28))
    assert not is_rebalance_day(date(2026, 12, 23), date(2026, 12, 18), next_session=date(2026, 12, 24))
    assert not is_rebalance_day(date(2026, 12, 11), date(2026, 12, 11), next_session=date(2026, 12, 14))
    print("ok")
