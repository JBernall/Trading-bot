# Datos intradía y backtest intradía

> **Aviso:** nada de lo intradía está validado todavía. No hay ninguna estrategia intradía aprobada para dinero real.

## 1. Cuenta gratuita de Alpaca (solo para datos)
1. Regístrate en alpaca.markets (gratis). Una cuenta **paper** basta para datos de mercado.
2. En el panel paper → "API Keys" → "Generate". Guarda Key ID y Secret (el secret solo se muestra una vez).
3. Exporta en tu shell (no las pongas en el repo):
   ```bash
   export ALPACA_API_KEY_ID=...
   export ALPACA_API_SECRET_KEY=...
   ```
El plan gratuito usa el feed **IEX** (`--feed iex`, por defecto): solo una fracción del volumen consolidado, así que volumen y algunos extremos difieren del SIP. `--feed sip` requiere plan de pago (o datos con >15 min de retraso; sin verificar).

## 2. Descargar SPY y QQQ (1 min desde 2016)
```bash
python -m bot.intraday.download --source alpaca --ticker SPY --interval 1m --start 2016-01-01
python -m bot.intraday.download --source alpaca --ticker QQQ --interval 1m --start 2016-01-01
# el motor usa 5m por defecto y data.py NO remuestrea: descarga también 5m
python -m bot.intraday.download --source alpaca --ticker QQQ --interval 5m --start 2016-01-01
python -m bot.intraday.download --source alpaca --ticker SPY --interval 5m --start 2016-01-01
```
- Salida: `data/intraday/<TICKER>_<interval>.csv` (datetime, open, high, low, close, volume; hora de Nueva York, solo sesión regular, precios ajustados `adjustment=all`).
- Reanudable: si se corta, vuelve a lanzar el mismo comando; continúa desde la última marca de tiempo. Escribe por bloques mensuales.
- Tiempo/tamaño estimados: ~390 barras/día × ~2.500 sesiones ≈ 1 M filas por ticker en 1m (~60–70 MB de CSV, unos minutos: ~120 peticiones con paginación de 10.000). 5m ≈ 200 k filas (~13 MB).

## 3. Alternativa: IBKR (ib_async, solo lectura)
Con TWS/IB Gateway abierto (por defecto puerto 4002, paper):
```bash
export IB_HOST=127.0.0.1 IB_PORT=4002 IB_CLIENT_ID=7   # clientId distinto del bot
python -m bot.intraday.download --source ibkr --ticker SPY --interval 1m --start 2016-01-01
python -m bot.intraday.download --source ibkr --ticker @MES --interval 5m   # futuro continuo
```
- Bloques de `1 W` (1 min) o `1 M` (5 min) hacia atrás, `useRTH=True`, `TRADES`. Ritmo: ≤60 peticiones/10 min y ≥15 s entre peticiones idénticas → ~520 semanas de 1m tardan ≥1,5 h. IB puede no servir 1 min muy antiguo.
- `@MES` (ContFuture): IB solo admite `endDateTime` vacío → **una sola petición** (histórico reciente). Para años de MES/MNQ usar Databento.

## 4. Verificar cobertura
```bash
python -m bot.intraday.download --ticker QQQ --interval 5m --check
```
Muestra primera/última fecha, sesiones vs. calendario NYSE (exchange_calendars), sesiones que faltan y barras por sesión (1m: 390, 5m: 78; medias jornadas menos).

## 5. Backtest
```bash
python -m bot.intraday --ticker QQQ --interval 5m --csv-dir data/intraday
```
Sin `--csv-dir` (o sin el CSV) usa yfinance (~60 días de 5m): inservible para validar.

## 6. Cómo interpretar
Estándares mínimos antes de creer en un resultado:
- **≥5 años** de datos y varios regímenes (2018, 2020, 2022 incluidos).
- **Walk-forward**: parámetros elegidos en un tramo y medidos fuera de muestra; nada de optimizar sobre todo el periodo.
- **Costes realistas**: comisión + deslizamiento (≥1 tick en futuros, unos céntimos/acción en ETFs). Un intradía con muchas operaciones muere por costes.
- **Apalancamiento**: un Sharpe "con 4×" multiplica rentabilidad y drawdown; compara siempre sin apalancar.

Tasas base (`docs/research_intraday.md`, sin verificar): <1 % de day traders minoristas gana de forma consistente; 74–89 % de cuentas CFD pierden. Resultados publicados (momentum intradía, ORB 5 min, zona de ruido) se debilitan fuera de su periodo y con costes. Lo esperable a priori es que la estrategia **no** supere estos filtros.
