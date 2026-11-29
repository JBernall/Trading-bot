"""Panel del bot. Run: streamlit run bot/dashboard.py"""
import glob
import json
import os
import sqlite3
from datetime import datetime

import pandas as pd
import streamlit as st

try:
    from bot.config import INITIAL_CAPITAL, MAX_DRAWDOWN_KILL
except Exception:  # dashboard must run even if bot package can't import
    INITIAL_CAPITAL, MAX_DRAWDOWN_KILL = 5_000.0, 0.25

DB = os.environ.get("BOT_DB", "bot.db")
KILL = os.environ.get("BOT_KILL_FILE", "KILL")
PAUSE = os.environ.get("BOT_PAUSE_FILE", "PAUSE")
RESULTS = os.environ.get("BOT_RESULTS", "results")

st.set_page_config(page_title="Trading bot", page_icon="📈", layout="wide")


def q(sql):
    if not os.path.exists(DB):
        return pd.DataFrame()
    try:
        with sqlite3.connect(f"file:{DB}?mode=ro", uri=True) as con:
            return pd.read_sql(sql, con)
    except Exception:
        return pd.DataFrame()


def last_run():
    m = q("SELECT value FROM meta WHERE key='last_run'")
    try:
        return json.loads(m.iloc[0, 0]) if len(m) else {}
    except Exception:
        return {}


def meta_json(key, default):
    m = q(f"SELECT value FROM meta WHERE key='{key}'")
    try:
        return json.loads(m.iloc[0, 0]) if len(m) else default
    except Exception:
        return default


def last_prices() -> dict:
    m = q("SELECT value FROM meta WHERE key='last_prices'")
    try:
        return json.loads(m.iloc[0, 0]).get("prices", {}) if len(m) else {}
    except Exception:
        return {}


def pct(x):
    return f"{x * 100:+.1f} %".replace(".", ",").replace("-", "−")


def ts_naive(ts):
    t = pd.Timestamp(ts)
    return t.tz_convert(None) if t.tzinfo else t


def run_label(lr):
    """'hace X · 2026-11-27 · 3 órdenes' from meta.last_run."""
    if not lr:
        return "—"
    n = lr.get("orders") or 0
    return " · ".join(x for x in (ago(lr.get("ts")), lr.get("date"), f"{n} {'orden' if n == 1 else 'órdenes'}") if x)


def ago(ts):
    try:
        s = (datetime.now() - ts_naive(ts).to_pydatetime()).total_seconds()
    except Exception:
        return "—"
    if s < 3600:
        return f"hace {max(int(s // 60), 0)} min"
    if s < 86400:
        return f"hace {int(s // 3600)} h"
    return f"hace {int(s // 86400)} d"


def status(lr):
    if os.path.exists(KILL):
        return "🔴 Parado — cierre total (vende todo en la próxima ejecución)", "error"
    if os.path.exists(PAUSE):
        return "⏸️ Pausado — sin nuevas entradas (sigue gestionando salidas y stops)", "warning"
    if not lr:
        return "⚪ Sin ejecuciones todavía", "info"
    try:  # older than 2 business days -> stale
        stale = len(pd.bdate_range(ts_naive(lr["ts"]).normalize(), pd.Timestamp.now().normalize())) > 3
    except Exception:
        stale = True
    if lr.get("status") not in ("ok", "nothing") or stale:
        why = "sin ejecutar hace más de 2 días hábiles" if stale else lr.get("message", "")
        return f"⚠️ Error — {lr.get('status', '?')}: {why}", "warning"
    if lr.get("mode") == "execute":
        return ("🟢 Pasiva" if lr.get("strategy") == "passive" else "🟢 Operando"), "success"
    return "🟡 Simulación (dry-run)", "info"


# ---------------- Sidebar: controles ----------------
with st.sidebar:
    st.header("Controles")
    st.caption("Pausar / Cerrar todo / Reanudar aplican a **ambas** estrategias: diaria e intradía (MNQ).")
    lr0 = last_run()
    st.write(f"**Estrategia:** {os.environ.get('BOT_STRATEGY') or lr0.get('strategy', '—')}")
    st.write(f"**Modo:** {os.environ.get('BOT_MODE') or lr0.get('mode', '—')}")
    if os.path.exists(KILL) or os.path.exists(PAUSE):
        if st.checkbox("Confirmo reanudar", key="ok_resume") and st.button("▶️ Reanudar", key="resume"):
            for f in (KILL, PAUSE):
                if os.path.exists(f):
                    os.remove(f)
            st.rerun()
    if not os.path.exists(KILL):
        if not os.path.exists(PAUSE) and st.checkbox("Confirmo pausar", key="ok_pause") \
                and st.button("⏸️ Pausar (sin nuevas entradas)", key="pause"):
            with open(PAUSE, "w") as f:
                f.write(datetime.now().isoformat())
            st.rerun()
        st.divider()
        if st.checkbox("Entiendo que en la PRÓXIMA ejecución (22:30 Londres) el bot cancelará todas las órdenes "
                       "y VENDERÁ A MERCADO todas las posiciones, y no volverá a operar hasta reanudar.",
                       key="ok_kill") and st.button("🛑 Cerrar todo y parar", key="kill", type="primary"):
            with open(KILL, "w") as f:
                f.write(f"{datetime.now().isoformat()} dashboard\nDelete this file to re-enable the bot.\n")
            st.rerun()


def passive_weights(pos, cap):
    """Weights by instrument market value from broker holdings (meta.passive_state, written by the runner).
    Unfilled buys are not counted as held."""
    st.subheader("Cartera pasiva: objetivo vs actual")
    try:
        from bot.passive import BAND
    except Exception:
        BAND = 0.05
    ps = meta_json("passive_state", {})
    if not ps.get("holdings"):
        st.caption("Sin estado de la cartera pasiva todavía (se escribe en cada ejecución).")
        return
    eq = ps.get("equity_usd") or cap
    t = pd.DataFrame({"instrumento": list(ps["holdings"])})
    t["acciones"] = t.instrumento.map(lambda i: ps["holdings"][i].get("shares", 0))
    t["valor $"] = t.instrumento.map(lambda i: ps["holdings"][i].get("value_usd", 0.0))
    t["objetivo %"] = t.instrumento.map(ps.get("targets", {})).fillna(0) * 100
    t["actual %"] = t["valor $"] / eq * 100 if eq else 0.0
    t["desvío %"] = t["actual %"] - t["objetivo %"]
    st.dataframe(t.style.format(precision=1), hide_index=True, width="stretch")
    st.caption(f"Efectivo: {ps.get('cash_usd', 0):,.0f} $ · datos del {ps.get('date', '—')}"
               + (" · **rebalanceo en curso** (compras pendientes)" if ps.get("pending_buys") else ""))
    st.caption(f"Rebalancea si algún desvío supera ±{BAND:.0%} o en la primera ejecución de cada año.")


# ---------------- Panel en vivo ----------------
@st.fragment(run_every=60)
def live():
    lr = last_run()
    text, kind = status(lr)
    getattr(st, kind)(f"### {text}")

    eq = q("SELECT date, equity FROM equity ORDER BY date")
    pos = q("SELECT * FROM positions")
    if len(eq):
        s = eq.set_index("date")["equity"]
        cap, dd = s.iloc[-1], s.iloc[-1] / s.cummax().iloc[-1] - 1
        hoy = s.iloc[-1] - s.iloc[-2] if len(s) > 1 else 0.0
    else:
        s, cap, dd, hoy = None, lr.get("equity"), 0.0, 0.0
    c = st.columns(6)
    c[0].metric("Capital", f"{cap:,.0f} $" if cap else "—")
    c[1].metric("P&L hoy", f"{hoy:+,.0f} $")
    c[2].metric("P&L total", pct(cap / INITIAL_CAPITAL - 1) if cap else "—")
    if lr.get("strategy") == "passive":   # no automatic drawdown kill in passive
        c[3].metric("Drawdown", pct(dd))
    else:
        c[3].metric("Drawdown / límite", f"{pct(dd)} / {pct(-MAX_DRAWDOWN_KILL)}")
    c[4].metric("Posiciones abiertas", len(pos))
    c[5].metric("Última ejecución", run_label(lr))

    st.subheader("Capital")
    if s is not None:
        st.line_chart(s)
        st.area_chart((s / s.cummax() - 1).rename("drawdown"), color="#dc2626", height=150)
    else:
        bt = sorted(glob.glob(os.path.join(RESULTS, "equity*.csv")))
        if bt:
            st.caption(f"Sin datos en vivo — backtest: {os.path.basename(bt[0])}")
            st.line_chart(pd.read_csv(bt[0], index_col=0, parse_dates=True))
        else:
            st.info("Sin datos todavía. Arranca el bot o ejecuta `python -m bot.validation --quick`.")

    if lr.get("strategy") == "passive":
        passive_weights(pos, cap)
    ai_last = meta_json("ai_last", {})
    if lr.get("strategy") == "ai" and ai_last:
        st.subheader("Decisiones de la IA")
        st.caption(f"{ai_last.get('date', '')} · {ai_last.get('model', '')} · "
                   f"{ai_last.get('tokens_in', 0)}+{ai_last.get('tokens_out', 0)} tokens")
        if ai_last.get("error"):
            st.warning(f"Sin decisiones: {ai_last['error']}")
        else:
            st.write(ai_last.get("market_view", ""))
            if ai_last.get("decisions"):
                st.dataframe(pd.DataFrame(ai_last["decisions"]), hide_index=True, use_container_width=True)

    st.subheader("Posiciones")
    if len(pos):
        t = pd.DataFrame({"ticker": pos.ticker, "cantidad": pos.qty, "entrada": pos.entry_price,
                          "precio actual": pos.ticker.map(last_prices()).fillna(pos.entry_price), "stop": pos.stop})
        t["P&L %"] = (t["precio actual"] / t.entrada - 1) * 100
        t["dist. stop %"] = (t["precio actual"] / t.stop - 1) * 100
        st.dataframe(t.style.format(precision=2).map(
            lambda v: f"color: {'#16a34a' if v >= 0 else '#dc2626'}", subset=["P&L %"]),
            hide_index=True, width="stretch")
    else:
        st.caption("Sin posiciones abiertas.")

    st.subheader("Actividad")
    act = pd.concat([
        q("SELECT date AS fecha, ticker || ' · ' || action AS que, detail AS detalle FROM decisions "
          "ORDER BY id DESC LIMIT 20"),
        q("SELECT ts AS fecha, level AS que, message AS detalle FROM events ORDER BY id DESC LIMIT 20"),
    ])
    if len(act):
        st.dataframe(act.sort_values("fecha", ascending=False).head(20), hide_index=True, width="stretch")
    else:
        st.caption("Sin actividad registrada.")


live()

# ---------------- Intradía (MNQ) ----------------
COST_LIMIT_BP, COST_WINDOW, MNQ_MULT = 0.6, 20, 2.0
_DETAIL = r"expected=(?P<esperado>[-\d.]+) fill=(?P<ejecutado>[-\d.]+) comm=(?P<comision>[-\d.]+) cost=(?P<coste_bp>[-\d.]+)bp"



def intraday_badge(hb):
    if not hb:
        return "⚪ Sin ejecuciones intradía todavía", "info"
    s, msg = hb.get("status"), hb.get("message") or ""
    if s == "disabled":
        return "⚪ Desactivado (INTRADAY_ENABLED ≠ yes)", "info"
    if s == "nothing" and "capital insuficiente" in msg:
        return f"💤 Capital insuficiente — {msg}", "warning"
    if s == "nothing":
        return f"🟡 Sin señal — {msg}" if msg else "🟡 Sin señal", "info"
    if s == "ok":
        return ("🟢 Operó" if hb.get("trades") else "🟡 Sin señal"), ("success" if hb.get("trades") else "info")
    return f"⚠️ Error — {s}: {msg}", "warning"


def avg_cost(hist):
    last = hist[-COST_WINDOW:]
    n = sum(h.get("n", 0) for h in last)
    return (sum(h["bp"] * h.get("n", 0) for h in last) / n) if n else None


def intraday_pnl(orders):
    """Cumulative realised P&L ($) from filled MNQ orders (FIFO-free: position returns to flat each day)."""
    pos, cash, out = 0, 0.0, []
    for o in orders.itertuples():
        sgn = 1 if o.side == "BUY" else -1
        pos += sgn * o.qty
        cash -= sgn * o.qty * o.price * MNQ_MULT
        if pos == 0:
            out.append((o.ts, cash))
    return pd.Series(dict(out), name="P&L acumulado $") if out else None


st.header("Intradía (MNQ)")
hb = meta_json("last_run_intraday", {})
text, kind = intraday_badge(hb)
getattr(st, kind)(f"### {text}")
c = st.columns(3)
c[0].metric("P&L intradía (última sesión)", f"{hb.get('pnl') or 0:+,.0f} $" if hb else "—")
c[1].metric("Contratos", hb.get("contracts", 0) if hb else "—")
c[2].metric("Última ejecución intradía", " · ".join(x for x in (ago(hb.get("ts")), hb.get("date")) if x) if hb else "—")

avg = avg_cost(meta_json("intraday_costs", []))
if avg is None:
    st.caption(f"Coste medio: sin fills todavía (límite {COST_LIMIT_BP} bp/lado).")
elif avg > COST_LIMIT_BP:
    st.error(f"🔴 Coste medio {COST_WINDOW} sesiones: {avg:.2f} bp/lado > límite {COST_LIMIT_BP}")
else:
    st.success(f"🟢 Coste medio {COST_WINDOW} sesiones: {avg:.2f} bp/lado ≤ límite {COST_LIMIT_BP}")

st.subheader("Últimas órdenes MNQ")
dec = q("SELECT date AS fecha, action AS motivo, detail FROM decisions WHERE ticker='MNQ' "
        "AND detail LIKE '%expected=%' ORDER BY id DESC LIMIT 20")
if len(dec):
    t = pd.concat([dec[["fecha", "motivo"]], dec.detail.str.split(" ", n=2, expand=True)[[0, 1]]
                   .set_axis(["lado", "cantidad"], axis=1), dec.detail.str.extract(_DETAIL).astype(float)], axis=1)
    st.dataframe(t.style.format(precision=2), hide_index=True, width="stretch")
else:
    st.caption("Sin órdenes intradía registradas.")

orders = q("SELECT ts, side, qty, price FROM orders WHERE ticker='MNQ' AND status='filled' ORDER BY id")
pnl = intraday_pnl(orders) if len(orders) else None
if pnl is not None:
    st.subheader("P&L intradía acumulado")
    st.line_chart(pnl)
else:
    st.caption("Sin operaciones cerradas para el gráfico de P&L.")

# ---------------- Backtest ----------------
with st.expander("📊 Backtest"):
    reps = sorted(glob.glob(os.path.join(RESULTS, "report*.md")))
    if not reps:
        st.info("Sin informes. Ejecuta `python -m bot.validation --quick`.")
    else:
        rep = st.selectbox("Informe", reps, format_func=os.path.basename)
        suffix = os.path.basename(rep)[len("report"):-3]  # report_lite_ib.md -> _lite_ib
        p = os.path.join(RESULTS, f"equity{suffix}.csv")
        if os.path.exists(p):
            st.line_chart(pd.read_csv(p, index_col=0, parse_dates=True))
        st.markdown(open(rep).read())
        p = os.path.join(RESULTS, f"trades{suffix}.csv")
        if os.path.exists(p):
            st.dataframe(pd.read_csv(p), width="stretch")
