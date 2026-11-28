"""Brokers: IBBroker (ib_async, IB Gateway/TWS) and PaperBroker (in-memory fake for --dry-run/tests)."""
import os
from bot.live.alerts import notify

PAPER_PORTS = {4002, 7497}   # IB Gateway paper, TWS paper

# yfinance proxy -> ib_async Stock(...) kwargs; None = unsupported (skipped with a warning).
# IB_UNIVERSE=us (default): trade proxies as-is. IB_UNIVERSE=ucits: EU retail (PRIIPs/KID) equivalents.
US_MAP: dict[str, dict | None] = {"BTC-USD": None, "ETH-USD": None}
# UNVERIFIED: confirm each with IB contract search in paper (symbol, exchange AND currency; LSE may quote GBX).
_LSE = {"GLD": "SGLN", "SLV": "SSLN", "PPLT": "SPLT", "CPER": "COPA", "USO": "CRUD", "BNO": "BRNT",
        "SPY": "CSPX", "QQQ": "CNDX", "IWM": "R2US", "EWJ": "IJPN", "EEM": "EIMI", "XLE": "IUES",
        "XLK": "IUIT", "XLF": "IUFS", "XLV": "IUHC", "XLI": "XSIN", "XLU": "IUUS", "GDX": "GDX",
        "IEF": "IBTM", "TLT": "IDTL"}
UCITS_MAP: dict[str, dict | None] = {
    **{k: {"symbol": v, "exchange": "LSEETF", "currency": "USD"} for k, v in _LSE.items()},
    "EZU": {"symbol": "SXRT", "exchange": "IBIS2", "currency": "EUR"},
    "EWG": {"symbol": "EXS1", "exchange": "IBIS2", "currency": "EUR"},
    "UNG": None, "DBA": None, "BTC-USD": None, "ETH-USD": None}
REVERSE = {v["symbol"]: k for k, v in UCITS_MAP.items() if v}


def ucits() -> bool:
    return os.environ.get("IB_UNIVERSE", "us").lower() == "ucits"


def contract_params(ticker: str) -> dict | None:
    if ucits():
        return UCITS_MAP.get(ticker)
    return US_MAP.get(ticker, {"symbol": ticker, "exchange": "SMART", "currency": "USD"})


def proxy_of(symbol: str) -> str:
    return REVERSE.get(symbol, symbol) if ucits() else symbol


def ib_port() -> int:
    return int(os.environ.get("IB_PORT", 4002))


class IBBroker:
    def __init__(self, host=None, port=None, client_id=None):
        from ib_async import IB
        self.ib = IB()
        self.ib.connect(host or os.environ.get("IB_HOST", "127.0.0.1"), port or ib_port(),
                        clientId=int(client_id if client_id is not None else os.environ.get("IB_CLIENT_ID", 0)))
        self._contracts = {}
        self.ref_prices: dict[str, float] = {}   # proxy last closes, set by the runner

    def _ratio(self, ticker):
        """instrument price / proxy close (1.0 in us mode); None = unknown -> caller must not send."""
        if not ucits():
            return 1.0
        c, ref = self._contract(ticker), self.ref_prices.get(ticker)
        if c is None or not ref:
            return None
        bars = self.ib.reqHistoricalData(c, "", "5 D", "1 day", "TRADES", True)
        if not bars or not bars[-1].close > 0:
            notify(f"WARN {ticker}: no {c.symbol} price at IB, order skipped")
            return None
        # ponytail: ignores FX when instrument currency != USD (and GBX pence quotes);
        # upgrade path = convert notional via IB FX rate. Ratio absorbs the price level only.
        return bars[-1].close / ref

    def _contract(self, ticker):
        if ticker not in self._contracts:
            params = contract_params(ticker)
            if params is None:
                notify(f"WARN {ticker} unsupported at IB, skipped")
                return None
            from ib_async import Stock
            c = Stock(**params)
            self.ib.qualifyContracts(c)
            if not c.conId:
                notify(f"WARN {ticker} could not be qualified at IB, skipped")
                return None
            self._contracts[ticker] = c
        return self._contracts[ticker]

    def _summary(self, tag):
        vals = [v for v in self.ib.accountSummary() if v.tag == tag]
        if not vals:
            raise RuntimeError(f"{tag} not in account summary")
        return float(next((v for v in vals if v.currency == "BASE"), vals[0]).value)

    def accounts(self):
        return self.ib.managedAccounts()

    def _open(self, ticker=None):
        return [t for t in self.ib.reqAllOpenOrders() if ticker is None or proxy_of(t.contract.symbol) == ticker]

    def open_buy_tickers(self):
        return {proxy_of(t.contract.symbol) for t in self._open() if t.order.action == "BUY"}

    def _held(self):
        """proxy -> (proxy-unit qty, proxy-unit avg cost) for open positions."""
        out = {}
        for p in self.ib.positions():
            if p.position:
                t = proxy_of(p.contract.symbol)
                r = self._ratio(t) or 1.0
                out[t] = (round(p.position * r), p.avgCost / r)
        return out

    def avg_costs(self):
        return {t: c for t, (_, c) in self._held().items()}

    def stop_fills(self):
        """ticker -> shares sold today (IB reports the current day's executions)."""
        out = {}
        for f in self.ib.fills():
            if f.execution.side == "SLD":
                t = proxy_of(f.contract.symbol)
                out[t] = out.get(t, 0) + f.execution.shares * (self._ratio(t) or 1.0)
        return out

    def equity(self):
        return self._summary("NetLiquidation")

    def cash(self):
        return self._summary("TotalCashValue")

    def positions(self):
        return {t: q for t, (q, _) in self._held().items()}

    def buy_limit(self, ticker, qty, limit, stop=None):
        """DAY limit buy; if `stop` is given, a GTC stop child is attached (activates on fill)."""
        from ib_async import LimitOrder, StopOrder
        c, r = self._contract(ticker), self._ratio(ticker)
        if c is None or r is None:
            return None
        qty, limit, stop = int(qty / r), limit * r, stop and stop * r   # proxy units -> instrument units
        if qty < 1:
            return None
        parent = LimitOrder("BUY", qty, round(limit, 2), tif="DAY", transmit=stop is None)
        trade = self.ib.placeOrder(c, parent)
        if stop is not None:
            child = StopOrder("SELL", qty, round(stop, 2), tif="GTC", parentId=parent.orderId, transmit=True)
            self.ib.placeOrder(c, child)
        return trade.order.orderId

    def sell_market(self, ticker, qty):
        from ib_async import MarketOrder
        c, r = self._contract(ticker), self._ratio(ticker)
        if c is None or r is None:
            return None
        return self.ib.placeOrder(c, MarketOrder("SELL", round(qty / r))).order.orderId

    def set_stop(self, ticker, qty, stop):
        """Modify the resting stop in place; place a new one only if none exists."""
        from ib_async import StopOrder
        c, r = self._contract(ticker), self._ratio(ticker)
        if c is None or r is None:
            return None
        qty, stop = round(qty / r), stop * r
        for t in self._open(ticker):
            if t.order.orderType == "STP" and t.order.action == "SELL":
                t.order.auxPrice, t.order.totalQuantity = round(stop, 2), qty
                return self.ib.placeOrder(t.contract, t.order).order.orderId
        return self.ib.placeOrder(c, StopOrder("SELL", qty, round(stop, 2), tif="GTC")).order.orderId

    def cancel_all(self, ticker=None):
        if ticker is None:
            self.ib.reqGlobalCancel()
            return
        for t in self._open(ticker):
            self.ib.cancelOrder(t.order)

    def disconnect(self):
        self.ib.disconnect()


class PaperBroker:
    """In-memory fake. Limits fill immediately at the limit price; market sells at `prices[ticker]`."""

    def __init__(self, cash=10_000.0, positions=None, prices=None):
        self._cash, self.pos = cash, dict(positions or {})
        self.prices = dict(prices or {})
        self.stops: dict[str, tuple[float, float]] = {}
        self.calls: list[tuple] = []
        self._id = 0
        self.costs: dict[str, float] = {}
        self.open_buys: set[str] = set()
        self.fills: dict[str, float] = {}
        self.accts = ["DU0000000"]
        self.ref_prices: dict[str, float] = {}

    def accounts(self):
        return self.accts

    def open_buy_tickers(self):
        return set(self.open_buys)

    def avg_costs(self):
        return dict(self.costs)

    def stop_fills(self):
        return dict(self.fills)

    def _next(self, *call):
        self.calls.append(call)
        self._id += 1
        return self._id

    def equity(self):
        return self._cash + sum(q * self.prices.get(t, 0) for t, q in self.pos.items())

    def cash(self):
        return self._cash

    def positions(self):
        return {t: q for t, q in self.pos.items() if q}

    def buy_limit(self, ticker, qty, limit, stop=None):
        self.pos[ticker] = self.pos.get(ticker, 0) + qty
        self._cash -= qty * limit
        self.costs[ticker] = limit
        if stop is not None:
            self.stops[ticker] = (qty, stop)
        return self._next("buy_limit", ticker, qty, limit)

    def sell_market(self, ticker, qty):
        self.pos[ticker] = self.pos.get(ticker, 0) - qty
        self._cash += qty * self.prices.get(ticker, 0)
        if not self.pos[ticker]:
            self.stops.pop(ticker, None)
        return self._next("sell_market", ticker, qty)

    def set_stop(self, ticker, qty, stop):
        self.stops[ticker] = (qty, stop)
        return self._next("set_stop", ticker, qty, stop)

    def cancel_all(self, ticker=None):
        if ticker is None:
            self.stops.clear()
            self.open_buys.clear()
        else:
            self.stops.pop(ticker, None)
            self.open_buys.discard(ticker)
        self._next("cancel_all", ticker)

    def disconnect(self):
        pass
