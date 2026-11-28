"""Brokers: IBBroker (ib_async, IB Gateway/TWS) and PaperBroker (in-memory fake for --dry-run/tests)."""
import os
from bot.live.alerts import notify

PAPER_PORTS = {4002, 7497}   # IB Gateway paper, TWS paper

# yfinance ticker -> ib_async Stock(...) kwargs; None = unsupported (skipped with a warning).
# ponytail: US ETF proxies; EU retail accounts may need UCITS equivalents here (PRIIPs/KID).
SYMBOL_MAP: dict[str, dict | None] = {"BTC-USD": None, "ETH-USD": None}


def contract_params(ticker: str) -> dict | None:
    return SYMBOL_MAP.get(ticker, {"symbol": ticker, "exchange": "SMART", "currency": "USD"})


def ib_port() -> int:
    return int(os.environ.get("IB_PORT", 4002))


class IBBroker:
    def __init__(self, host=None, port=None, client_id=None):
        from ib_async import IB
        self.ib = IB()
        self.ib.connect(host or os.environ.get("IB_HOST", "127.0.0.1"), port or ib_port(),
                        clientId=int(client_id or os.environ.get("IB_CLIENT_ID", 1)))
        self._contracts = {}

    def _contract(self, ticker):
        if ticker not in self._contracts:
            params = contract_params(ticker)
            if params is None:
                notify(f"WARN {ticker} unsupported at IB, skipped")
                return None
            from ib_async import Stock
            c = Stock(**params)
            self.ib.qualifyContracts(c)
            self._contracts[ticker] = c
        return self._contracts[ticker]

    def _summary(self, tag):
        for v in self.ib.accountSummary():
            if v.tag == tag and v.currency in ("USD", "BASE", ""):
                return float(v.value)
        raise RuntimeError(f"{tag} not in account summary")

    def equity(self):
        return self._summary("NetLiquidation")

    def cash(self):
        return self._summary("TotalCashValue")

    def positions(self):
        return {p.contract.symbol: p.position for p in self.ib.positions() if p.position}

    def buy_limit(self, ticker, qty, limit, stop=None):
        """DAY limit buy; if `stop` is given, a GTC stop child is attached (activates on fill)."""
        from ib_async import LimitOrder, StopOrder
        c = self._contract(ticker)
        if c is None:
            return None
        parent = LimitOrder("BUY", qty, round(limit, 2), tif="DAY", transmit=stop is None)
        trade = self.ib.placeOrder(c, parent)
        if stop is not None:
            child = StopOrder("SELL", qty, round(stop, 2), tif="GTC", parentId=parent.orderId, transmit=True)
            self.ib.placeOrder(c, child)
        return trade.order.orderId

    def sell_market(self, ticker, qty):
        from ib_async import MarketOrder
        c = self._contract(ticker)
        if c is None:
            return None
        return self.ib.placeOrder(c, MarketOrder("SELL", qty)).order.orderId

    def set_stop(self, ticker, qty, stop):
        from ib_async import StopOrder
        c = self._contract(ticker)
        if c is None:
            return None
        for t in self.ib.openTrades():
            if t.contract.symbol == c.symbol and t.order.orderType == "STP" and t.order.action == "SELL":
                self.ib.cancelOrder(t.order)
        return self.ib.placeOrder(c, StopOrder("SELL", qty, round(stop, 2), tif="GTC")).order.orderId

    def cancel_all(self, ticker=None):
        if ticker is None:
            self.ib.reqGlobalCancel()
            return
        for t in self.ib.openTrades():
            if t.contract.symbol == ticker:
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
        else:
            self.stops.pop(ticker, None)
        self._next("cancel_all", ticker)

    def disconnect(self):
        pass
