"""MNQ (Micro E-mini Nasdaq-100) cost model expressed in QQQ (ETF-mode) units.

One MNQ contract = $2 x NQ index points; tick = 0.25 pt = $0.50.
NQ ~= K_NQ_QQQ x QQQ. UNVERIFIED: K = 41 is an approximation (NDX/QQQ has been ~40-42 over 2016-2026; NQ also
carries a small futures basis). Commission $0.62/contract/side is UNVERIFIED for IBKR UK (tiered rates and
exchange/regulatory fees vary).

A contract is equivalent to 2*K QQQ shares, so a fixed $/contract cost is a fixed $/QQQ-share cost:
    $/share = cost_per_contract / (2*K)
The engine's ETF mode (commission_per_share + slip_abs) therefore reproduces it exactly, and the bp-of-notional
cost shrinks automatically as the index level rises.
"""
from bot.intraday.backtest import Costs

MNQ_MULT = 2.0          # $ per NQ index point
MNQ_TICK = 0.25         # index points
K_NQ_QQQ = 41.0         # UNVERIFIED approximation NQ / QQQ
MNQ_COMM = 0.62         # UNVERIFIED $/contract/side


def contract_cost(ticks: float = 1.0, comm: float = MNQ_COMM) -> float:
    """$ per contract per side = commission + ticks x tick value."""
    return comm + ticks * MNQ_TICK * MNQ_MULT


def contract_notional(qqq_px: float, k: float = K_NQ_QQQ) -> float:
    return MNQ_MULT * k * qqq_px


def cost_bps(qqq_px: float, ticks: float = 1.0, comm: float = MNQ_COMM, k: float = K_NQ_QQQ) -> float:
    """Per-side cost in bp of contract notional."""
    return contract_cost(ticks, comm) / contract_notional(qqq_px, k) * 1e4


def micro_costs(ticks: float = 1.0, comm: float = MNQ_COMM, k: float = K_NQ_QQQ) -> Costs:
    """ETF-mode Costs (per QQQ share) equivalent to MNQ commission + `ticks` slippage per side."""
    per_share = 1.0 / (MNQ_MULT * k)
    return Costs(commission_per_share=comm * per_share, slip_bps=0.0,
                 slip_abs=ticks * MNQ_TICK * MNQ_MULT * per_share)


def futures_costs(ticks: float = 1.0, comm: float = MNQ_COMM, k: float = K_NQ_QQQ) -> Costs:
    """Costs for QQQ bars run with multiplier 2*K (1 unit = 1 contract) and integer=True."""
    return Costs(commission_per_share=comm, slip_bps=0.0, slip_abs=ticks * MNQ_TICK / k)


def micro_scenarios() -> dict:
    return {"micro": micro_costs(1.0), "micro_2tick": micro_costs(2.0)}
