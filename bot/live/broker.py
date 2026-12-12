"""Brokers: IBBroker (ib_async, IB Gateway/TWS) and PaperBroker (in-memory fake for --dry-run/tests)."""
import logging
import os
import time
from bot.live.alerts import notify

log = logging.getLogger("bot.live")
# IB Gateway paper, TWS paper, gnzsnz/ib-gateway container paper (socat). 4001/4003/7496 = live.
PAPER_PORTS = {4002, 4004, 7497}
CONNECT_DELAY = 15   # seconds between connect attempts (IB_CONNECT_RETRIES attempts, default 10)

# yfinance proxy -> ib_async Stock(...) kwargs; None = unsupported (skipped with a warning).
# IB_UNIVERSE=us (default): trade proxies as-is. IB_UNIVERSE=ucits: EU retail (PRIIPs/KID) equivalents.
US_MAP: dict[str, dict | None] = {"BTC-USD": None, "ETH-USD": None}
# UNVERIFIED: confirm each with IB contract search in paper (symbol, exchange AND currency; LSE may quote GBX).
_LSE = {"GLD": "SGLN", "SLV": "SSLN", "PPLT": "SPLT", "CPER": "COPA", "USO": "CRUD", "BNO": "BRNT",
        # SPY->VUAA (~$141) and IEF->VDTY (~$21, USD Treasury broad) instead of CSPX (~$786) / IBTM (GBP line):
        # cheap USD lines keep a 5k 60/40 within ~1-3 pp of target with whole shares (yfinance prices 2026-11-28).
        "SPY": "VUAA", "QQQ": "CNDX", "IWM": "R2US", "EWJ": "IJPN", "EEM": "EIMI", "XLE": "IUES",
        "XLK": "IUIT", "XLF": "IUFS", "XLV": "IUHC", "XLI": "XSIN", "XLU": "IUUS", "GDX": "GDX",
        "IEF": "VDTY", "TLT": "IDTL"}
UCITS_MAP: dict[str, dict | None] = {
    **{k: {"symbol": v, "exchange": "LSEETF", "currency": "USD"} for k, v in _LSE.items()},
    "EZU": {"symbol": "SXRT", "exchange": "IBIS2", "currency": "EUR"},
    "EWG": {"symbol": "EXS1", "exchange": "IBIS2", "currency": "EUR"},
    # UNVERIFIED: WisdomTree NASDAQ 100 3x Daily Leveraged (voltarget 3x leg). Exchange/currency/primary exchange NOT
    # checked against IB. --dry-run does NOT verify QQQ3/CNDX (simulated broker): by hand in TWS check it resolves to
    # 'WisdomTree NASDAQ 100 3x Daily Leveraged', USD line on LSE (LQQ3 is the GBX line), and that the account has
    # the complex/leveraged products permission. Holdings are matched by symbol only (no other exchange's QQQ3/CNDX).
    "TQQQ": {"symbol": "QQQ3", "exchange": "LSEETF", "currency": "USD"},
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
        host, port = host or os.environ.get("IB_HOST", "127.0.0.1"), port or ib_port()
        cid = int(client_id if client_id is not None else os.environ.get("IB_CLIENT_ID", 0))
        tries = int(os.environ.get("IB_CONNECT_RETRIES", 10))
        for i in range(1, tries + 1):   # the gateway container may still be starting
            try:
                self.ib.connect(host, port, clientId=cid)
                log.info("connected to IB %s:%s clientId=%s", host, port, cid)
                break
            except Exception as e:
                log.warning("IB connect %d/%d to %s:%s failed: %r", i, tries, host, port, e)
                if i == tries:
                    raise ConnectionError(f"IB gateway {host}:{port} unreachable after {tries} attempts") from e
                time.sleep(CONNECT_DELAY)
        self._contracts, self._fx = {}, {}
        self.ref_prices: dict[str, float] = {}   # proxy last closes, set by the runner

    def fx(self, ccy):
        """Units of `ccy` per 1 USD (GBX = pence = GBP*100). None if IB has no rate -> never size."""
        if ccy in ("USD", None):
            return 1.0
        if ccy == "GBX":
            g = self.fx("GBP")
            return g and g * 100
        if ccy not in self._fx:
            from ib_async import Forex
            bars = self.ib.reqHistoricalData(Forex(ccy + "USD"), "", "5 D", "1 day", "MIDPOINT", True)
            rate = bars[-1].close if bars and bars[-1].close > 0 else None
            if rate is None:
                notify(f"WARN no {ccy}USD rate at IB")
            self._fx[ccy] = rate and 1 / rate
        return self._fx[ccy]

    def _base(self):
        return next((v.currency for v in self.ib.accountSummary()
                     if v.tag == "NetLiquidation" and v.currency != "BASE"), "USD")

    def usd_rate(self):
        """USD per 1 unit of account base currency. Strategy/plan_day work in USD; equity()/cash() are base."""
        f = self.fx(self._base())
        if not f:
            raise RuntimeError(f"no FX rate for base currency {self._base()}: refusing to size")
        return 1 / f

    def _ratio(self, ticker):
        """(price ratio, qty ratio) instrument vs proxy; (1, 1) in us mode; None = unknown -> caller must not send.
        price ratio = instrument close / proxy close (same currency as the instrument, stops/limits scale by it).
        qty ratio = price ratio / FX(USD->instrument ccy): proxy notional in USD -> instrument units."""
        if not ucits():
            return 1.0, 1.0
        c, ref = self._contract(ticker), self.ref_prices.get(ticker)
        if c is None or not ref:
            return None
        bars = self.ib.reqHistoricalData(c, "", "5 D", "1 day", "TRADES", True)
        if not bars or not bars[-1].close > 0:
            notify(f"WARN {ticker}: no {c.symbol} price at IB, order skipped")
            return None
        f = self.fx(contract_params(ticker)["currency"])
        if not f:
            notify(f"WARN {ticker}: no FX for {c.symbol}, order skipped")
            return None
        return bars[-1].close / ref, bars[-1].close / ref / f

    def _contract(self, ticker):
        if ticker not in self._contracts:
            params = contract_params(ticker)
            if params is None:
                notify(f"WARN {ticker} unsupported at IB, skipped")
                return None
            from ib_async import Stock
            c = Stock(**{**params, "currency": "GBP" if params["currency"] == "GBX" else params["currency"]})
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
                pr, qr = self._ratio(t) or (1.0, 1.0)
                out[t] = (round(p.position * qr), p.avgCost / pr)
        return out

    def avg_costs(self):
        return {t: c for t, (_, c) in self._held().items()}

    def stop_fills(self):
        """ticker -> shares sold today (IB reports the current day's executions)."""
        out = {}
        for f in self.ib.fills():
            if f.execution.side == "SLD":
                t = proxy_of(f.contract.symbol)
                out[t] = out.get(t, 0) + f.execution.shares * (self._ratio(t) or (1.0, 1.0))[1]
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
        (pr, qr) = r
        qty, limit, stop = int(qty / qr), limit * pr, stop and stop * pr   # proxy units -> instrument units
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
        return self.ib.placeOrder(c, MarketOrder("SELL", round(qty / r[1]))).order.orderId

    def set_stop(self, ticker, qty, stop):
        """Modify the resting stop in place; place a new one only if none exists."""
        from ib_async import StopOrder
        c, r = self._contract(ticker), self._ratio(ticker)
        if c is None or r is None:
            return None
        qty, stop = round(qty / r[1]), stop * r[0]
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

    # ---- passive mode: instrument units, no proxy<->instrument qty conversion ----
    def instrument_quote(self, ticker):
        """(last close of the traded instrument in USD, instrument currency) or None. us mode: the proxy close."""
        if not ucits():
            px = self.ref_prices.get(ticker)
            return (px, "USD") if px else None
        c = self._contract(ticker)
        if c is None:
            return None
        bars = self.ib.reqHistoricalData(c, "", "5 D", "1 day", "TRADES", True)
        ccy = contract_params(ticker)["currency"]
        f = self.fx(ccy)
        if not bars or not bars[-1].close > 0 or not f:
            notify(f"WARN {ticker}: no {c.symbol} price/FX at IB")
            return None
        return bars[-1].close / f, ("GBP" if ccy == "GBX" else ccy)

    def holdings(self):
        """proxy key -> instrument shares (exactly what the broker holds, no ratio)."""
        return {proxy_of(p.contract.symbol): p.position for p in self.ib.positions() if p.position}

    def open_orders(self):
        """[(proxy key, action, orderType)] for every open order."""
        return [(proxy_of(t.contract.symbol), t.order.action, t.order.orderType) for t in self._open()]

    def cash_usd_by_currency(self):
        """{currency: cash converted to USD} from accountValues CashBalance (skips BASE / unknown FX)."""
        out = {}
        for v in self.ib.accountValues():
            if v.tag == "CashBalance" and v.currency not in ("BASE", ""):
                f = self.fx(v.currency)
                if f:
                    out[v.currency] = out.get(v.currency, 0.0) + float(v.value) / f
        return out

    def buy_limit_exact(self, ticker, qty, limit_usd):
        """DAY limit buy of exactly `qty` instrument shares; `limit_usd` converted to the instrument currency."""
        from ib_async import LimitOrder
        c = self._contract(ticker)
        f = self.fx(contract_params(ticker)["currency"]) if c is not None else None
        if c is None or not f or int(qty) < 1:
            return None
        return self.ib.placeOrder(c, LimitOrder("BUY", int(qty), round(limit_usd * f, 2), tif="DAY")).order.orderId

    def sell_market_exact(self, ticker, qty):
        """Market sell of exactly `qty` instrument shares (falls back to the position's own contract)."""
        from ib_async import MarketOrder
        c = self._contract(ticker) if contract_params(ticker) is not None else None
        if c is None:
            c = next((p.contract for p in self.ib.positions() if proxy_of(p.contract.symbol) == ticker), None)
            if c is None:
                return None
            if not getattr(c, "exchange", ""):
                c.exchange = "SMART"
        return self.ib.placeOrder(c, MarketOrder("SELL", int(qty))).order.orderId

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
        self.currency: dict[str, str] = {}      # ticker -> instrument currency (default USD)
        self.ccy_cash: dict[str, float] | None = None   # {ccy: USD value}; None = all cash is USD
        self.fill_buys = True                   # False: limit buys stay open (unfilled)

    def instrument_quote(self, ticker):
        px = self.prices.get(ticker)
        return (px, self.currency.get(ticker, "USD")) if px else None

    def holdings(self):
        return self.positions()

    def open_orders(self):
        return [(t, "BUY", "LMT") for t in sorted(self.open_buys)] + [(t, "SELL", "STP") for t in sorted(self.stops)]

    def cash_usd_by_currency(self):
        return dict(self.ccy_cash) if self.ccy_cash is not None else {"USD": self._cash}

    def buy_limit_exact(self, ticker, qty, limit_usd):
        if not self.fill_buys:
            self.open_buys.add(ticker)
            return self._next("buy_limit", ticker, qty, limit_usd)
        return self.buy_limit(ticker, qty, limit_usd)

    def sell_market_exact(self, ticker, qty):
        return self.sell_market(ticker, qty)

    def accounts(self):
        return self.accts

    def usd_rate(self):
        return 1.0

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
