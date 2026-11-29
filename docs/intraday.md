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

## 7. Paper trading (MNQ, IBKR)
Runner: `bot/intraday/live.py` (servicio `intraday` en `docker-compose.yml`, horario en `deploy/crontab.intraday`: 09:25 ET cada día laborable; se salta días sin sesión NYSE y respeta medias jornadas, cierre 13:00 → plano a las 12:55). Usa **la misma clase `NoiseArea` del backtest** (bandas, σ de 14 días, chequeos :00/:30 desde las 10:00, salida trailing banda/VWAP, reversión, límite diario −3 %), solo sobre barras de 5 min completas.

**Requisitos**
- Cuenta paper de IBKR (prefijo `DU`) con permisos de futuros y **suscripción de datos en tiempo real CME** (MNQ) activa también para la cuenta paper.
- Capital ≥ ~50 000 $ para 1 contrato a 1× (MNQ ≈ 2 $ × índice; con el índice en 21 000 → ~42 000 $ nocionales). Si no llega: heartbeat `capital insuficiente` y no opera.
- Contrato: `Future('MNQ','CME')`, vencimiento más próximo con ≥5 días naturales restantes (se rueda al siguiente trimestral 5 días antes del vencimiento; como nunca hay posición overnight, rodar es solo cambiar de contrato).

**Cómo activarlo**: `INTRADAY_ENABLED=yes` en `/etc/trading-bot/app.env` y `sudo systemctl restart trading-bot`. Otras variables: `INTRADAY_LEVERAGE` (1), `INTRADAY_MAX_CONTRACTS` (1), `INTRADAY_SYMBOL` (MNQ, único soportado), `IB_CLIENT_ID_INTRADAY` (2, distinto del bot diario). Cuentas no `DU` se rechazan salvo `TRADING_MODE=live` + `BOT_ALLOW_LIVE=yes`.

**Qué hace**: al arrancar cancela/cierra cualquier posición MNQ heredada (y alerta); en cada chequeo envía orden a mercado por la diferencia de contratos (`floor(equity × leverage / (precio × 2))`, tope `INTRADAY_MAX_CONTRACTS`) y coloca/modifica un **STP en el servidor** al nivel trailing (protege si se cae la conexión; puede ejecutarse entre chequeos, algo que el backtest no modela). 15:55 ET: cierre a mercado y cancelación de stops. `KILL` → cierra y sale; `PAUSE` → no abre nuevas posiciones pero gestiona las abiertas.

**Monitorización**: `meta.last_run_intraday` (JSON `{ts,date,status,trades,pnl,contracts,message}`), tablas `orders`/`decisions` (ticker `MNQ`), Telegram en entradas/salidas/cierres/errores. Coste: por cada ejecución se compara el precio esperado (cierre de la barra de decisión ≈ apertura de la siguiente) con el de ejecución; coste all-in por lado (deslizamiento + comisión, bp) en `meta.intraday_costs`, con alerta si la media de 20 sesiones supera 0,6 bp/lado.

**Condiciones del revisor**
- Coste all-in ≤ 0,6 bp/lado (media 20 días); si se supera, la ventaja desaparece.
- Órdenes ejecutadas en < 1 min tras el chequeo (si no, alerta `not filled in 60s`).
- Solo 1× de apalancamiento.
- Esperar años planos: es normal que la estrategia pase uno o dos años sin ganar.

El paper trading prueba la **ejecución**, no la ventaja: un año de paper no tiene poder estadístico para confirmar el edge. Sharpe realista esperado ≈ 0,6 (rango 0,4–0,8), muy por debajo de lo publicado.
