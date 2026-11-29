"""Tiny SQLite wrapper over contracts.SCHEMA."""
import logging
import sqlite3
from datetime import datetime
import pandas as pd
from bot.contracts import SCHEMA, Position


log = logging.getLogger("bot.live")


def _now():
    return datetime.now().isoformat(timespec="seconds")


def _d(date):
    return str(pd.Timestamp(date).date())


class State:
    def __init__(self, path="bot.db"):
        self.db = sqlite3.connect(path)
        self.db.executescript(SCHEMA + "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);")

    def get_meta(self, key):
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row and row[0]

    def set_meta(self, key, value):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, str(value)))

    def load_positions(self) -> list[Position]:
        rows = self.db.execute("SELECT ticker, qty, entry_price, entry_date, stop, take_profit, tp1_done, leverage FROM positions")
        return [Position(t, q, ep, pd.Timestamp(d), s, tp, bool(done), lev) for t, q, ep, d, s, tp, done, lev in rows]

    def save_positions(self, positions: list[Position]):
        with self.db:
            self.db.execute("DELETE FROM positions")
            self.db.executemany("INSERT INTO positions VALUES (?,?,?,?,?,?,?,?)", [
                (p.ticker, p.qty, p.entry_price, _d(p.entry_date), p.stop, p.take_profit, int(p.tp1_done), p.leverage)
                for p in positions if p.qty > 0])

    def log_order(self, ticker, side, qty, kind, price=None, status="sent", broker_id=None):
        log.info("order %s %s %s %s price=%s status=%s id=%s", ticker, side, qty, kind, price, status, broker_id)
        with self.db:
            self.db.execute("INSERT INTO orders (ts,ticker,side,qty,kind,price,status,broker_id) VALUES (?,?,?,?,?,?,?,?)",
                            (_now(), ticker, side, qty, kind, price, status, None if broker_id is None else str(broker_id)))

    def log_decision(self, date, ticker, action, detail=""):
        log.info("decision %s %s %s: %s", _d(date), ticker, action, detail)
        with self.db:
            self.db.execute("INSERT INTO decisions (date,ticker,action,detail) VALUES (?,?,?,?)", (_d(date), ticker, action, detail))

    def log_equity(self, date, equity, cash):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO equity VALUES (?,?,?)", (_d(date), equity, cash))

    def equity_history(self) -> list[float]:
        return [e for (e,) in self.db.execute("SELECT equity FROM equity ORDER BY date")]

    def log_event(self, level, message):
        log.log(logging.getLevelName(level) if level in ("INFO", "ERROR", "CRITICAL") else logging.INFO, message)
        with self.db:
            self.db.execute("INSERT INTO events (ts,level,message) VALUES (?,?,?)", (_now(), level, message))
