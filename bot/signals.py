"""Owner: branch strategy-backtest. The ONE decision function shared by backtest and live."""
import numpy as np
import pandas as pd
from bot.config import Params, META, LEVERAGE_CAPS, LEVERAGE_LADDER, BENCHMARK
from bot.contracts import DayPlan, Position, Entry, Exit, StopUpdate

# Market-breadth health test (Mark 3 §4 sizing): fixed thresholds from the doc.
BREADTH_ADX = 22.0
BREADTH_ATR_PCT = 0.025

_breadth_cache: dict = {}


def _breadth_modes(frames, p) -> pd.Series:
    """Mode per date with hysteresis. Health at t depends only on row t and the state
    machine runs forward, so reading the result at D is look-ahead free."""
    key = (id(frames), tuple((t, len(f)) for t, f in frames.items()),
           p.breadth_on, p.breadth_off, p.breadth_on_days, p.breadth_off_days)
    hit = _breadth_cache.get(key)
    if hit is not None and hit[0] is frames:
        return hit[1]
    healthy = pd.DataFrame({t: ((f.adx > BREADTH_ADX) & (f.ema_fast_slope > 0) & (f.atr_pct < BREADTH_ATR_PCT))
                            .astype(float).where(f.adx.notna()) for t, f in frames.items()})
    pct = healthy.mean(axis=1, skipna=True).fillna(0.0).to_numpy()
    modes, mode, on_run, off_run = [], "conservative", 0, 0
    for x in pct:
        on_run = on_run + 1 if x > p.breadth_on else 0
        off_run = off_run + 1 if x < p.breadth_off else 0
        if on_run >= p.breadth_on_days:
            mode = "aggressive"
        elif off_run >= p.breadth_off_days:
            mode = "conservative"
        modes.append(mode)
    s = pd.Series(modes, index=healthy.index)
    _breadth_cache.clear()
    _breadth_cache[key] = (frames, s)
    return s


def _ck(corr, atr_pct, adx):
    # Doc leaves 0.30-0.40 undefined: everything < 0.40 gets the best bucket.
    fc = 0.33 if corr < 0.40 else 0.22 if corr <= 0.60 else 0.11 if corr <= 0.70 else 0.0
    fv = 0.33 if atr_pct < 0.01 else 0.22 if atr_pct <= 0.02 else 0.11 if atr_pct <= 0.03 else 0.0
    fa = 0.33 if adx > 30 else 0.22 if adx >= 25 else 0.11 if adx >= 22 else 0.0
    return fc + fv + fa


def _rets(fr, tickers, w):
    return pd.DataFrame({t: fr[t]["ret"].iloc[-w:] for t in tickers}).dropna()


def _corr_with(r: pd.DataFrame, t, others) -> float:
    """corr(asset, equal-weight portfolio of `others`); 0 when not computable."""
    if not others or len(r) < 3:
        return 0.0
    with np.errstate(all="ignore"):
        c = np.corrcoef(r[t], r[others].mean(axis=1))[0, 1]
    return 0.0 if np.isnan(c) else float(c)


def _avg_pair_corr(r: pd.DataFrame) -> float:
    if r.shape[1] < 2 or len(r) < 3:
        return 0.0
    with np.errstate(all="ignore"):
        c = np.corrcoef(r.to_numpy().T)
    v = c[np.triu_indices_from(c, 1)]
    v = v[~np.isnan(v)]
    return float(v.mean()) if len(v) else 0.0


def _leverage(atr_pct, ticker, p):
    if not p.leverage_enabled or atr_pct <= 0:
        return 1.0
    raw = p.exposure_target / atr_pct
    lev = max([x for x in LEVERAGE_LADDER if x <= raw], default=1)
    return float(min(lev, LEVERAGE_CAPS.get(META.get(ticker, {}).get("asset_class"), 1)))


def _entry_veto(f, p):
    """Rules 3, 4, 6 + quality filter. None if ok, else the blocking rule."""
    if len(f) < p.ema_slow:
        return "history"
    w = f.iloc[-p.trend_window:]
    trend = (w.adx > p.adx_min) & (w.ema_fast > w.ema_mid) \
        & ((w.ema_mid > w.ema_slow) | (w.adx <= p.adx_for_slow_ema))
    if p.cmf_min > -1:              # cmf_min <= -1 disables the CMF leg
        trend &= w.cmf > p.cmf_min
    if p.use_slopes:
        trend &= (w.ema_fast_slope > 0) & (w.ema_mid_slope > 0)
    if not trend.all():
        return "trend"
    if (f.rsi.iloc[-p.rsi_window:] > p.rsi_overbought).all():
        return "rsi"
    last = f.iloc[-1]
    if not last.adtv >= p.adtv_min:
        return "adtv"
    if not last.atr_pct <= p.atr_pct_max:
        return "atr_pct"
    return None


def _exit_reason(f, p, corr):
    w = f.iloc[-p.exit_trend_window:]
    bear = (w.ema_fast < w.ema_mid) & (w.adx > p.adx_min)
    if p.cmf_min > -1:              # else -cmf_min >= 1 would make the CMF leg always true
        bear &= w.cmf < -p.cmf_min
    if p.use_slopes:
        bear &= (w.ema_fast_slope < 0) & (w.ema_mid_slope < 0)
    if len(w) == p.exit_trend_window and bear.all():
        return "trend"
    if len(f) >= p.exit_rsi_window and (f.rsi.iloc[-p.exit_rsi_window:] > p.exit_rsi_overbought).all():
        return "rsi"
    if corr > p.exit_corr_max:
        return "corr"
    return None


def plan_day(frames: dict[str, pd.DataFrame], date: pd.Timestamp, positions: list[Position],
             equity: float, cash: float, p: Params) -> DayPlan:
    """frames already contain IND_COLS. Uses data up to and including `date` only."""
    date = pd.Timestamp(date)
    fr = {t: f.loc[:date] for t, f in frames.items()}
    fr = {t: f for t, f in fr.items() if len(f)}
    modes = _breadth_modes(frames, p).loc[:date]
    plan = DayPlan(date=date, mode=modes.iloc[-1] if len(modes) else "conservative")
    held = {pos.ticker: pos for pos in positions}
    held_t = sorted(t for t in held if t in fr)

    # ---- exits / trailing updates on held positions ----
    bench = fr.get(BENCHMARK)
    # last available benchmark bar (an ETF-closed date still sees Friday's drop; blocks weekend entries)
    emergency = bench is not None and bench.ret.iloc[-1] <= -p.emergency_drop
    r_held = _rets(fr, held_t, p.corr_window)
    for t in held_t:
        if emergency:
            plan.exits.append(Exit(t, held[t].qty, "emergency"))
            continue
        # exit corr = asset vs equal-weight portfolio of the OTHER held positions
        reason = _exit_reason(fr[t], p, _corr_with(r_held, t, [o for o in held_t if o != t]))
        if reason:
            plan.exits.append(Exit(t, held[t].qty, reason))
        elif held[t].tp1_done or (p.trail_from_entry and fr[t].index[-1] > held[t].entry_date):
            last = fr[t].iloc[-1]
            plan.updates.append(StopUpdate(t, max(held[t].stop, last.close * (1 - p.trail_k * last.atr_pct)),
                                           last.close * (1 + p.tp2_k * last.atr_pct) if held[t].tp1_done
                                           else held[t].take_profit))
    if emergency:
        return plan

    # ---- candidates: per-asset rules, then rules 5/8 vs portfolio after exits ----
    port = [t for t in held_t if t not in {e.ticker for e in plan.exits}]
    cands = []
    for t in sorted(fr):
        if t in held or fr[t].index[-1] != date:
            continue
        veto = _entry_veto(fr[t], p)
        corr = 0.0
        if veto is None and port:
            r = _rets(fr, port + [t], p.corr_window)
            corr = _corr_with(r, t, port)
            if corr > p.corr_max_asset:
                veto = "corr_asset"
            elif _avg_pair_corr(r) > p.corr_max_portfolio:
                veto = "corr_portfolio"
        last = fr[t].iloc[-1]
        ck = (_ck(corr, last.atr_pct, last.adx) if p.use_ck else 1.0) if veto is None else 0.0
        if veto is None and ck <= 0:
            veto = "ck"
        if veto:
            plan.vetoes[t] = veto
        else:
            cands.append((t, ck, corr))
    if not cands:
        return plan

    # ---- sizing; priority Ck desc, corr asc, ticker (doc "Gestione Saturazione Limiti") ----
    cands.sort(key=lambda c: (-c[1], c[2], c[0]))
    k, sum_ck = len(cands), sum(c[1] for c in cands)
    budget = cash * p.capitalization
    accepted = []
    expo = {t: held[t].qty * fr[t].close.iloc[-1] for t in port}       # notional exposure
    atrp = {t: fr[t].atr_pct.iloc[-1] for t in port}
    for t, ck, corr in cands:
        if accepted:  # rules 5/8 also vs same-day candidates already accepted
            grp = port + accepted
            r = _rets(fr, grp + [t], p.corr_window)
            if _corr_with(r, t, grp) > p.corr_max_asset:
                plan.vetoes[t] = "corr_asset"
                continue
            if _avg_pair_corr(r) > p.corr_max_portfolio:
                plan.vetoes[t] = "corr_portfolio"
                continue
        last = fr[t].iloc[-1]
        base = last.close if p.buy_base == "prev_close" else last.low
        kk = p.k_strong if last.adx > 30 else p.k_mid if last.adx > 23.5 else p.k_weak
        limit = base - kk * last.hl_avg
        if not limit > 0:
            plan.vetoes[t] = "price"
            continue
        stop = limit * (1 - p.stop_k * last.atr_pct)
        tp = float("inf") if p.tp1_k == float("inf") else limit * (1 + p.tp1_k * last.atr_pct)  # inf*0 = nan
        lev = _leverage(last.atr_pct, t, p)
        margin = budget / k * ck if plan.mode == "conservative" else budget * ck / sum_ck
        notional = min(margin * lev, p.max_per_asset * equity)
        if limit > stop:  # risk cap: (limit - stop) * qty <= risk_per_trade * equity
            notional = min(notional, p.risk_per_trade * equity / (limit - stop) * limit)
        # rule 9: shrink to the room left in the sector / region bucket (exposure, fraction of equity)
        m = META.get(t, {})
        for key, cap in (("sector", p.max_per_sector), ("region", p.max_per_region)):
            if key in m:
                used = sum(v for o, v in expo.items() if META.get(o, {}).get(key) == m[key])
                notional = min(notional, cap * equity - used)
        if notional <= 0:
            plan.vetoes[t] = "concentration"
            continue
        # rule 7: exposure-weighted atr_pct of portfolio incl. candidate
        tot = sum(expo.values()) + notional
        if (sum(expo[o] * atrp[o] for o in expo) + notional * last.atr_pct) / tot > p.port_atr_pct_max:
            plan.vetoes[t] = "port_vol"
            continue
        plan.entries.append(Entry(t, notional / limit, limit, stop, tp, lev, ck))
        expo[t], atrp[t] = notional, last.atr_pct
        accepted.append(t)
    return plan
