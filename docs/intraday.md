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

## 7. Paper trading (IBKR: CFD de QQQ por defecto, o MNQ)

> Instrumento: `INTRADAY_INSTRUMENT` = `QQQ_CFD` (**por defecto**, el único viable con 5.000 $; ver §8) o `MNQ` (cuentas ≥ ~60.000 $). Todo lo de abajo dice "MNQ" pero aplica igual al CFD: el stop de catástrofe, reintentos, cancelación confirmada, job flatten-only, SIGTERM, reconexión y opt-in live son el mismo código, parametrizado por contrato.
Runner: `bot/intraday/live.py` (servicio `intraday` en `docker-compose.yml`, horario en `deploy/crontab.intraday`: 09:25 ET cada día laborable; se salta días sin sesión NYSE y respeta medias jornadas, cierre 13:00 → plano a las 12:55). Usa **la misma clase `NoiseArea` del backtest** y las salidas de la estrategia son **solo en los chequeos** (cierre de barra, orden en la apertura siguiente), igual que el backtest; `test_parity_with_backtest_multiday` comprueba que en una serie de varios días live y `run_backtest` producen los mismos trades (número, lado, barra de entrada y salida).

**Requisitos**
- Cuenta paper de IBKR (prefijo `DU`) con permisos de futuros y **suscripción de datos en tiempo real CME** (MNQ) activa también para la cuenta paper.
- Capital ≥ ~50 000 $ para 1 contrato a 1×. Si no llega: heartbeat `capital insuficiente` y no opera.
- Contrato: `Future('MNQ','CME')`, vencimiento más próximo con ≥8 días naturales restantes (`ROLL_DAYS = 8`).
- "Master API client ID" = 3 (`IB_CLIENT_ID_INTRADAY_FLAT`) ya viene configurado en `docker-compose.yml` (`TWS_MASTER_CLIENT_ID`), para que el job de cierre pueda cancelar órdenes del runner (client id 2). Si usáis otro IB Gateway, ajustadlo a mano.

**Cómo activarlo**: `INTRADAY_ENABLED=yes` en `/etc/trading-bot/app.env` y reiniciar el servicio **fuera de la sesión** (antes de 09:25 o después de 16:00 ET). Otras variables: `INTRADAY_LEVERAGE` (1), `INTRADAY_MAX_CONTRACTS` (1, se aplica a posición + órdenes en curso), `INTRADAY_INSTRUMENT` (QQQ_CFD), `INTRADAY_MAX_SHARES` (1000, solo CFD), `INTRADAY_MAX_COST_BP` (1,5 CFD / 0,6 MNQ), `IB_CLIENT_ID_INTRADAY` (2), `IB_CLIENT_ID_INTRADAY_FLAT` (3).

**Opt-in live separado**: cuentas no `DU` se rechazan salvo `TRADING_MODE=live` + `INTRADAY_ALLOW_LIVE=yes` + puerto live (4001/4003/7496). Es independiente de `BOT_ALLOW_LIVE` del bot diario.

**Qué hace**
- Al arrancar: cancela **todas** las órdenes MNQ en curso (reqAllOpenOrders, cualquier cliente) y cierra posiciones MNQ en cualquier contrato (alerta). Sin datos de mercado o con historia incompleta → estado `error` + alerta.
- En cada chequeo envía orden a mercado por la diferencia de contratos. Nunca envía una orden nueva mientras haya otra orden MNQ (no stop) viva. Si no se ejecuta en 60 s se cancela y se espera la confirmación (`PendingCancel` no cuenta como cancelada).
- **Stop de catástrofe** (no el trailing): tras cada entrada, STP en el servidor, TIF **GTC**, al precio en el que la posición perdería el presupuesto diario restante (3 % del equity inicial + P&L MNQ del día), redondeado al tick y siempre al lado correcto del mercado. En un día normal no se toca; solo protege si el bot muere o se desconecta. Antes de cualquier salida se cancela y se espera la confirmación; se relee la posición (si el stop se ejecutó entretanto, no se manda la salida).
- Salidas/cierre 15:55: hasta 3 intentos (cancelar lo no ejecutado, reenviar, releer posición). Si se ejecuta parcialmente o falla se vuelve a poner el stop para la posición restante; si tras 3 intentos no está plano: heartbeat `error` con la posición real + Telegram CRITICAL, y el stop queda puesto.
- Límite diario −3 % calculado sobre el **P&L de MNQ** (ledger de ejecuciones propias; `reqPnLSingle` si es peor), no sobre NetLiquidation (que incluye los ETFs). El tamaño sí usa el equity de la cuenta.
- Desconexión (errores 1100/1102, `disconnectedEvent`): reconecta con backoff (2…60 s), cierra y para el día (`error`). Si no reconecta, queda el stop GTC y el job de cierre. SIGTERM/SIGINT o excepción: cierra antes de salir.
- **Job flatten-only** (`python -m bot.intraday.live --flatten-only`, cron 15:57 y 12:57 ET; solo actúa entre cierre−5 min y cierre+4 h de la sesión del día, así que 12:57 solo actúa en medias jornadas): con su propio client id cancela todas las órdenes MNQ y cierra cualquier posición MNQ, con alerta si encuentra algo. Heartbeat en `meta.last_run_intraday_flat`.
- `KILL` → cierra y sale; `PAUSE` → no abre nuevas posiciones pero gestiona las abiertas.

**Reinicios**: **nunca** `systemctl restart trading-bot` (ni `docker compose restart intraday`) durante la sesión: el SIGTERM cierra la posición y ese día no se vuelve a operar. Si hace falta, usar `KILL`/`PAUSE`, o reiniciar fuera de horario.

**Monitorización**: `meta.last_run_intraday` (JSON `{ts,date,status,trades,pnl,contracts,message}`, `contracts` = posición real al terminar), tablas `orders`/`decisions` (ticker `MNQ`), Telegram en entradas/salidas/cierres/errores. Coste all-in por lado (deslizamiento vs cierre de la barra de decisión + comisión, bp) en `meta.intraday_costs`, alerta si la media de 20 sesiones supera `INTRADAY_MAX_COST_BP` (0,6 bp/lado en MNQ, 1,5 en QQQ_CFD). Se espera el `commissionReport` real (hasta 5 s); si no llega el coste se registra como desconocido y no entra en la media.

**Condiciones del revisor**
- Coste all-in ≤ 0,6 bp/lado (media 20 días); si se supera, la ventaja desaparece.
- Órdenes ejecutadas en < 1 min tras el chequeo (si no, alerta y cancelación confirmada).
- Solo 1× de apalancamiento.
- Esperar años planos: es normal que la estrategia pase uno o dos años sin ganar.

El paper trading prueba la **ejecución**, no la ventaja: un año de paper no tiene poder estadístico para confirmar el edge. Sharpe realista esperado ≈ 0,6 (rango 0,4–0,8), muy por debajo de lo publicado.

## 8. Cuenta de 5.000 $ (CFD de QQQ)
Con 5.000 $ en IBKR UK (minorista) un contrato MNQ (~55.000 $ nocionales) es imposible. El modo por defecto `INTRADAY_INSTRUMENT=QQQ_CFD` opera el **CFD de QQQ** de IBKR (producto propio de IBKR; el ETF QQQ probablemente no se puede comprar como minorista UK por PRIIPs).

**Requisitos**
- Permiso de trading de **CFDs** en la cuenta IBKR UK (también en la paper).
- Suscripción de **datos de mercado de EE. UU.** para el subyacente QQQ (las señales salen de las barras de 5 min `TRADES` de `Stock('QQQ','SMART','USD')`; el histórico del CFD no es fiable). Las órdenes van a `CFD('QQQ','SMART','USD')`, cualificado y comprobado su `conId`; posiciones, órdenes y ejecuciones se filtran por ese `conId`.
- Aviso de IBKR: **el 58,9 % de las cuentas minoristas pierden dinero con CFDs** con este proveedor.
- Nunca se mantiene de un día para otro (se aplicaría financiación overnight del CFD): plano a las 15:55 (12:55 en media jornada) + job flatten-only a las 15:57.

**Tamaño**: acciones enteras = floor(equity_usd × apalancamiento / precio). `INTRADAY_LEVERAGE` por defecto 1, **tope duro 5** (límite FCA para CFDs de acciones/ETF; margen exacto sin verificar): un valor > 5 hace que el runner se niegue a arrancar (rc 4, alerta). Si sale < 1 acción no opera ese día. Tope de posición `INTRADAY_MAX_SHARES` (1000).

| Equity | Apalancamiento | Precio QQQ (ilustrativo) | Acciones | Nocional | Comisión/orden | Comisión por lado |
|---|---|---|---|---|---|---|
| 5.000 $ | 1× | 500 $ | 10 | 5.000 $ | 1,00 $ (mínimo) | ≈ 2 pb |
| 5.000 $ | 2× | 500 $ | 20 | 10.000 $ | 1,00 $ (mínimo) | ≈ 1 pb |

**Costes**: comisión IBKR UK para CFDs de acciones/ETF de EE. UU. = máx(1 $, 0,005 $ × acciones) por orden, todo incluido. A 5.000 $ siempre se paga el mínimo de 1 $, así que el coste por lado a 2× es ≈ **1 pb** de comisión + ~medio céntimo de spread/deslizamiento. El runner registra en cada ejecución la comisión esperada (`exp_comm`), la real de IB (`comm`), el deslizamiento en pb frente al precio de decisión y el coste all-in (deslizamiento + comisión). Por eso la alerta de coste (`INTRADAY_MAX_COST_BP`) vale **1,5 pb/lado por defecto en QQQ_CFD** (en MNQ sigue 0,6): con 0,6 saltaría siempre solo por el mínimo de 1 $.

**Qué esperar**: con estos costes el Sharpe fuera de muestra del walk-forward corresponde al escenario **"conservador" (~0,74–0,76)**, antes de cualquier recorte; la estimación realista del revisor (≈ 0,6, rango 0,4–0,8) sigue aplicando y probablemente algo por debajo. A 1× el mínimo de 1 $ pesa el doble (≈ 2 pb/lado), peor que el escenario conservador.

**Modo MNQ** (`INTRADAY_INSTRUMENT=MNQ`): solo para cuentas ≥ ~60.000 $ (1 contrato a 1× más margen de seguridad); coste ≈ 0,6 bp/lado. Ojo al cambiar de instrumento: el job flatten-only solo limpia el instrumento configurado; cerrad a mano cualquier posición del otro.
