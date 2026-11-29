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
    INITIAL_CAPITAL, MAX_DRAWDOWN_KILL = 10_000.0, 0.25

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
        return "🟢 Operando", "success"
    return "🟡 Simulación (dry-run)", "info"


# ---------------- Sidebar: controles ----------------
with st.sidebar:
    st.header("Controles")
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
