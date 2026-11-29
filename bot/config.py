"""Phase 0 decisions + Mark 3 parameters (corrected per PLAN.md §3).

Shared file: branches must NOT edit it. Need a new knob? Define a module-level
default in your own module and report it.
"""
from dataclasses import dataclass, field

# ---- Phase 0 defaults (placeholders until the user decides) -----------------
INITIAL_CAPITAL = 5_000.0           # owners start with ~5k; ponytail: no FX conversion, backtest in USD
MAX_DRAWDOWN_KILL = 0.25            # kill switch: stop bot at -25% from equity peak
MAX_DAILY_LOSS_KILL = 0.05          # kill switch: stop bot at -5% in one day
BENCHMARK = "SPY"                   # Mark 3 exit rule 9 (emergency market switch)
START_DATE = "2007-01-01"

# ESMA retail leverage caps by asset class
LEVERAGE_CAPS = {"fx": 30, "gold": 20, "index": 20, "commodity": 10, "equity": 5, "bond": 5, "crypto": 2}
LEVERAGE_LADDER = (1, 2, 5, 10, 20, 30)

# Costs per side, as fraction of notional (spread + commission)
COST_PER_SIDE = {"crypto": 0.0020, "default": 0.0005}
FINANCING_ANNUAL = 0.07             # leveraged (CFD) long financing, benchmark + spread; refine with broker data

# Universe: yfinance proxies with long daily history and volume.
# Live execution in the EU maps these to UCITS equivalents (see bot/live).
UNIVERSE = [
    # ticker, asset_class, sector, region
    ("GLD", "gold", "metals", "global"),
    ("SLV", "commodity", "metals", "global"),
    ("PPLT", "commodity", "metals", "global"),
    ("CPER", "commodity", "metals", "global"),
    ("USO", "commodity", "energy", "global"),
    ("BNO", "commodity", "energy", "global"),
    ("UNG", "commodity", "energy", "global"),
    ("DBA", "commodity", "agriculture", "global"),
    ("SPY", "index", "broad", "us"),
    ("QQQ", "index", "tech", "us"),
    ("IWM", "index", "broad", "us"),
    ("EZU", "index", "broad", "europe"),
    ("EWG", "index", "broad", "europe"),
    ("EWJ", "index", "broad", "asia"),
    ("EEM", "index", "broad", "emerging"),
    ("XLE", "equity", "energy", "us"),
    ("XLK", "equity", "tech", "us"),
    ("XLF", "equity", "financials", "us"),
    ("XLV", "equity", "health", "us"),
    ("XLI", "equity", "industrials", "us"),
    ("XLU", "equity", "utilities", "us"),
    ("GDX", "equity", "metals", "global"),
    ("IEF", "bond", "rates", "us"),
    ("TLT", "bond", "rates", "us"),
    ("FXE", "fx", "currency", "europe"),
    ("FXY", "fx", "currency", "asia"),
    ("BTC-USD", "crypto", "crypto", "global"),
    ("ETH-USD", "crypto", "crypto", "global"),
]
TICKERS = [u[0] for u in UNIVERSE]
META = {u[0]: {"asset_class": u[1], "sector": u[2], "region": u[3]} for u in UNIVERSE}


@dataclass(frozen=True)
class Params:
    # --- indicator periods (Mark 3 table) ---
    ema_fast: int = 20
    ema_mid: int = 50
    ema_slow: int = 124
    adx_period: int = 14              # "TR Smooth"
    cmf_period: int = 32
    rsi_period: int = 14
    atr_period: int = 14
    hl_window: int = 5                # window for average High-Low range (buy target)
    adtv_window: int = 20
    corr_window: int = 20

    # --- entry rule 3: trend (all conditions true for `trend_window` consecutive bars) ---
    trend_window: int = 3
    cmf_min: float = 0.10
    adx_min: float = 14.0
    adx_for_slow_ema: float = 30.0    # EMA slow only enforced when ADX > this
    use_slopes: bool = True           # EMA fast & mid slope > 0
    # --- entry rule 4: overbought veto ---
    rsi_overbought: float = 70.0
    rsi_window: int = 3
    # --- entry rule 5/8: correlation with open portfolio ---
    corr_max_asset: float = 0.70
    corr_max_portfolio: float = 0.70
    # --- entry rule 6: liquidity (dollar ADTV) ---
    adtv_min: float = 5_000_000.0
    # --- entry rule 7: portfolio volatility ---
    port_atr_pct_max: float = 0.15
    # --- entry rule 9: concentration caps (fraction of equity) ---
    max_per_asset: float = 0.10
    max_per_sector: float = 0.20
    max_per_region: float = 0.30      # ponytail: "global" region counts as one bucket

    # --- quality filter ---
    atr_pct_max: float = 0.03

    # --- buy price: base - k * avg HL range. base in {"prev_close","prev_low"} (live-compatible) ---
    buy_base: str = "prev_close"
    k_strong: float = 0.3             # ADX > 30
    k_mid: float = 0.6                # 23.5 < ADX <= 30
    k_weak: float = 1.0               # otherwise

    # --- exits ---
    exit_trend_window: int = 2        # bearish mirror of rule 3
    exit_rsi_overbought: float = 75.0
    exit_rsi_window: int = 3
    exit_corr_max: float = 0.85
    emergency_drop: float = 0.03      # benchmark daily drop that closes everything
    stop_k: float = 1.5               # stop = entry * (1 - stop_k * atr_pct)
    tp1_k: float = 2.0                # tp1 = entry * (1 + tp1_k * atr_pct); doc had 1:1 (=stop_k), see PLAN §3.4
    tp1_fraction: float = 0.5
    tp2_k: float = 2.0                # tp2 = close * (1 + tp2_k * atr_pct)
    trail_k: float = 1.5              # trailing stop = max(stop, close * (1 - trail_k * atr_pct))
    trail_from_entry: bool = False    # Lite: trail the stop from the day after entry, not only after TP1
    overnight_rule: bool = True       # Mark 3 §5 pessimistic gap rule
    overnight_k: float = 0.8
    overnight_k_weekend: float = 0.7

    # --- sizing ---
    capitalization: float = 1.0       # fraction of available cash deployed
    risk_per_trade: float = 0.01      # max loss at stop as fraction of total equity
    breadth_on: float = 0.60
    breadth_off: float = 0.40
    breadth_on_days: int = 3
    breadth_off_days: int = 2
    use_ck: bool = True               # False: Ck=1 for every candidate (no Ck sizing, no Ck veto)
    leverage_enabled: bool = False    # Phase 0: no leverage until Phase 4
    exposure_target: float = 0.10     # leverage = exposure_target / atr_pct, capped by ladder + ESMA

    extra: dict = field(default_factory=dict, compare=False, hash=False)


# Lite variant (PLAN §10 follow-up): trend entry only, no TP (tp1_k=inf never fires), no Ck, wide trailing stop, more exposure.
# Disabled rules use out-of-range thresholds; signals.py skips the CMF legs when cmf_min <= -1.
LITE = Params(adx_for_slow_ema=0.0, cmf_min=-1.0, rsi_overbought=101.0,
              corr_max_asset=1.01, corr_max_portfolio=1.01, exit_corr_max=1.01,
              port_atr_pct_max=1.0, exit_rsi_overbought=101.0,
              k_strong=0.0, k_mid=0.0, k_weak=0.0, tp1_k=float("inf"), use_ck=False,
              stop_k=3.0, trail_k=3.0, trail_from_entry=True,
              max_per_asset=0.25, max_per_sector=0.5, max_per_region=0.6,
              atr_pct_max=0.06, overnight_rule=False)
