# Research notes (2026-11-28)

Checked against installed source / PyPI: ib_async 2.1.0 API names; yfinance latest = 1.8.0 (we run 1.6).
Everything else is UNVERIFIED (from model knowledge) — confirm on IBKR pages before relying on it.

## ib_async 2.1.0 (verified signatures)
`IB.connect(host, port, clientId)`, `accountSummary()` (tag NetLiquidation), `positions()`,
`reqHistoricalData(contract, '', '2 Y', '1 day', 'ADJUSTED_LAST', True)`, `placeOrder(contract, order) -> Trade`,
`MarketOrder/LimitOrder/StopOrder(action, qty, price, tif='GTC')`, `cancelOrder`, `reqGlobalCancel`, `openTrades`, `IB.sleep`.

## Costs (UNVERIFIED)
- IBKR index/share CFD long financing: benchmark (€STR/SOFR) + 1.5%. Config uses FINANCING_ANNUAL=0.07 (conservative).
- Commodity CFDs: financing embedded in forward price.
- https://www.interactivebrokers.com/en/pricing/cfd-financing.php

## PRIIPs (UNVERIFIED)
EU retail at IBKR cannot buy US-domiciled ETFs (GLD, USO, SPY): no KID. Futures not affected.
Live trading must map backtest proxies to UCITS/ETC equivalents:

| Proxy | EU equivalent | Exchange |
|---|---|---|
| GLD | SGLN | LSEETF |
| SLV | SSLN | LSEETF |
| PPLT | SPLT | LSEETF |
| CPER | COPA | LSEETF |
| USO | CRUD | LSEETF |
| BNO | BRNT | LSEETF |
| UNG | NGAS (poor: roll decay) | LSEETF |
| DBA | AIGA (partial match) | LSEETF |
| SPY | CSPX | LSEETF |
| QQQ | CNDX | LSEETF |
| IWM | R2US | LSEETF |
| EZU | SXRT | IBIS2 |
| EWG | EXS1 | IBIS2 |
| EWJ | IJPN | LSEETF |
| EEM | EIMI | LSEETF |
| XLE | IUES | LSEETF |
| XLK | IUIT | LSEETF |
| XLF | IUFS | LSEETF |
| XLV | IUHC | LSEETF |
| XLI | XSIN | LSEETF |
| XLU | IUUS | LSEETF |
| GDX | GDX (VanEck UCITS) | LSEETF |
| IEF | IBTM | LSEETF |
| TLT | IDTL | LSEETF |

## CME micro futures (margins UNVERIFIED, change often)
MGC 10 oz (~$1.5–2.5k) · MCL 100 bbl (~$0.6–0.9k) · MES $5×idx (~$1.5–2.5k) · MNQ $2×idx (~$2–3.5k)

## yfinance
`auto_adjust=True` default; multi-ticker download → MultiIndex (Price, Ticker); batch + cache, back off on YFRateLimitError.
