# paperbook: forward paper ledger (no broker, no orders)

Run once per day after the US close. Two frozen strategies, simulated fills, SQLite ledger at `data/paperbook/paper.db`.
The tool never places orders: its only network use is Alpaca market-data GET requests (credentials from env or `.env.alpaca`, never printed).

    python -m bot.paperbook run [--date YYYY-MM-DD] [--db data/paperbook/paper.db]
    python -m bot.paperbook backfill --start YYYY-MM-DD --end YYYY-MM-DD     # replay rows
    python -m bot.paperbook report [--include-replay]

## Daily procedure
1. After the US close (+20 min) run `python -m bot.paperbook run`.
2. Copy the two `ANCHOR ... last_row_hash=...` lines printed by `report` and keep them OUTSIDE the database (paste in a chat/commit). They are the tamper evidence: if a later report shows a different hash for the same row count, the DB was rewritten.

`run` without `--date` records EVERY session after the last forward row up to the last completed session, in order (the first ever run starts at the last completed session). A session written after the next session's open is stored with `late=1` (still counted: you cannot choose which days count); late rows are counted in the report. Pending CORE rebalances fill at the first session after the decision. `run --date D` for an older date writes a **replay** row; `backfill` writes replay rows.

Completeness rule: a session is recorded only if QQQ and TQQQ daily bars exist for it and its 5-min bars are complete (first bar 09:30, last bar = close minus 5 min, NYSE half days honoured). Fetches end at now minus 16 min (free SIP feed refuses the last 15 min). Incomplete sessions are never cached and nothing is written: the tool exits with a message, rerun later. Both sleeves of a session are inserted in ONE transaction.

Frozen parameters: `params_hash` covers PARAMS, NoiseArea defaults, Params/micro_costs values, voltarget constants (incl. effective max leverage) and the sha256 of `bot/intraday/backtest.py`, `bot/intraday/costs.py`, `bot/voltarget.py`. `run` and `report` refuse if the first forward row has a different hash.

What replay is: rows computed after the fact (hindsight about data availability). `report --include-replay` shows them as a separate REPLAY section with no verdict; they never feed forward state nor the verdict.

Integrity: tables `core` and `intraday` are append-only (UPDATE/DELETE triggers) and hash-chained (`prev_hash`, `row_hash`; same scheme as gapwatch); `report` verifies both chains. Each row stores `params_hash` and `late`. `report` prints the latest row_hash and row count per chain (anchor).

Data: Alpaca stock bars, `adjustment=all` (split and dividend adjusted), feed `sip` as in gapwatch (free plans get it 15 min delayed, irrelevant after the close). 5-min QQQ bars are cached in `data/paperbook/QQQ_5m.csv`.

## Sleeve CORE (Nasdaq-100 volatility target)
`bot/voltarget.py` unchanged. Start 10,000 paper units. After each close: on rebalance days (`is_rebalance_day`) compute `L = target_leverage(QQQ closes up to today)` and `weights(L)` (QQQ/TQQQ, rest cash) and store it as **pending**. The next session fills it at **that session's close** with cost 5 bps of traded notional; targets are sized on equity after cost so cash never goes negative. Between rebalances positions drift with their prices; cash earns 0. Benchmark: 1x QQQ buy and hold from the same start. No pass/fail (index beta with a volatility brake): the report shows tracking vs QQQ, realised leverage, and flags a drawdown from peak above 40%.

## Sleeve INTRADAY (noise-area momentum on QQQ)
Calls the existing engine: `bot.intraday.backtest.run_backtest(bars, NoiseArea(), Params(leverage_cap=2.0, initial_equity=<sleeve equity>), micro_costs())`.
- Strategy: `NoiseArea()` with default parameters (lookback 14, check every 30 min, target vol 2%).
- Params: leverage cap 2.0 (the `bot/intraday/live.py` default for the QQQ_CFD instrument), daily loss limit 3% (Params default).
- Costs: `bot.intraday.costs.micro_costs()` = MNQ commission $0.62/contract/side + 1 tick slippage per side, expressed per QQQ share (K=41, both UNVERIFIED, see costs.py). live.py itself sets no explicit Costs; this is the MNQ/CFD-style model the intraday reports use.
- History: last 30 sessions up to the day (>= 15 needed; fewer = flat day). Each session counts, trade or not. The day return equals `eq[today]/eq[yesterday]-1` of the engine, applied to the 10,000 paper sleeve (the strategy is scale-invariant). Trades store entry/exit time, side, prices, leverage, gross and net bps.

## Pre-registered criteria (frozen constants in `PARAMS`)
INTRADAY, on forward sessions only, walked path-wise in order:
- KILL at the first session where, after >= 60 sessions, cumulative net P&L < -8% of the sleeve, or after >= 250 sessions mean net bps per trade <= 0. A KILL is permanent (the date is reported).
- PASS is judged exactly once, at forward session 775: mean daily net return t > 2 at that point. Not re-evaluated afterwards.
- "not enough data yet" below 60 sessions, otherwise UNDECIDED.

Changing any frozen value changes `params_hash`; do not edit them after the first forward row.

## Known limits
- Existing DBs created before the `late` column must be recreated (schema change).
- Replay rows are computed with hindsight; never use them for the verdict.
