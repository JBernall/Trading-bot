"""Owner: branch validation-dashboard. Run: streamlit run bot/dashboard.py"""
import os
import sqlite3

import pandas as pd
import streamlit as st

st.set_page_config(page_title="Trading bot", layout="wide")
bt, live = st.tabs(["Backtest", "Live"])

with bt:
    if os.path.exists("results/equity.csv"):
        eq = pd.read_csv("results/equity.csv", index_col=0, parse_dates=True)
        st.subheader("Equity vs benchmarks")
        st.line_chart(eq)
        st.subheader("Drawdown")
        st.line_chart(eq / eq.cummax() - 1)
    else:
        st.info("No backtest results yet. Run: python -m bot.validation --quick")
    if os.path.exists("results/trades.csv"):
        st.subheader("Trades")
        st.dataframe(pd.read_csv("results/trades.csv"), use_container_width=True)
    if os.path.exists("results/report.md"):
        with st.expander("Report", expanded=True):
            st.markdown(open("results/report.md").read())

with live:
    db = os.environ.get("BOT_DB", "bot.db")
    if not os.path.exists(db):
        st.info(f"No live database at {db}. Set BOT_DB or start the live bot.")
    else:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)

        def q(sql):
            try:
                return pd.read_sql(sql, con)
            except Exception as e:  # table missing / locked
                st.caption(f"unavailable: {e}")
                return pd.DataFrame()

        e = q("SELECT date, equity, cash FROM equity ORDER BY date")
        if len(e):
            st.subheader("Equity")
            st.line_chart(e.set_index("date")[["equity"]])
        for title, sql in [("Positions", "SELECT * FROM positions"),
                           ("Orders", "SELECT * FROM orders ORDER BY id DESC LIMIT 100"),
                           ("Decisions", "SELECT * FROM decisions ORDER BY id DESC LIMIT 200"),
                           ("Events", "SELECT * FROM events ORDER BY id DESC LIMIT 100")]:
            st.subheader(title)
            st.dataframe(q(sql), use_container_width=True)
        con.close()
