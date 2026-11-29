# Arquitectura del bot

Guía para los propietarios: cómo funciona el bot, sin entrar en el código línea a línea. Todo lo que aparece aquí existe en el repositorio; los valores salen de `bot/config.py`.

## 1. Qué es

Un bot que **una vez al día**, tras el cierre de Wall Street, mira precios diarios de unos 28 ETF/activos, decide si comprar, vender o mover stops, y envía las órdenes a **Interactive Brokers (IBKR)**. Avisa por Telegram y muestra todo en un panel web.

```mermaid
flowchart LR
    A["Precios diarios (yfinance)"] --> B["Indicadores (EMA, ADX, CMF, RSI, ATR)"]
    B --> C["Decisión (plan_day)"]
    C --> D["Guardas de seguridad"]
    D --> E["Órdenes en IBKR"]
    E --> F[("SQLite bot.db")]
    F --> G["Panel Streamlit"]
    C --> H["Avisos Telegram"]
```

La misma función de decisión (`plan_day` en `bot/signals.py`) se usa en el backtest y en vivo, para que lo probado sea lo que se ejecuta.

## 2. El ciclo diario

`deploy/crontab` (supercronic dentro del contenedor `bot`, `TZ=Europe/London`) lanza el runner **de lunes a viernes a las 22:30 (hora de Londres)**, cuando el mercado de EE. UU. ya ha cerrado, y el **watchdog a las 23:30**. Los festivos se detectan con el calendario oficial de la NYSE (`exchange_calendars`, XNYS): en un día sin sesión el runner termina sin hacer nada (`not a US session`).

```mermaid
sequenceDiagram
    participant Cron as Cron 22:30 Londres
    participant R as Runner
    participant Y as yfinance
    participant IB as IBKR
    participant DB as SQLite
    participant T as Telegram
    participant W as Watchdog 23:30
    Cron->>R: python -m bot.live.runner
    R->>R: valida BOT_MODE / TRADING_MODE / IB_PORT / BOT_ALLOW_LIVE
    R->>R: ¿sesión NYSE? (calendario XNYS)
    R->>Y: descarga ~400 días de precios
    R->>R: ¿datos de la última sesión? ¿ya procesado?
    R->>IB: cuenta paper (DU)? fichero KILL?
    R->>IB: patrimonio, caja, posiciones
    R->>R: kill switch (pérdida diaria / drawdown)
    R->>R: reconciliación BD vs broker
    R->>R: plan_day + guardas de órdenes
    R->>IB: salidas, nuevos stops, compras límite (sin compras si hay PAUSE)
    R->>DB: órdenes, decisiones, patrimonio, latido last_run
    R->>T: resumen del día
    Note over DB: El panel lee bot.db
    W->>DB: lee last_run
    W-->>T: aviso si no corrió o falló
```

**Convenio de tiempos** (`bot/contracts.py`): el bot decide **después del cierre del día D** usando solo datos hasta D, y las órdenes se ejecutan **el día D+1**:

- Compras: orden límite válida para D+1; se llena si el precio baja hasta el límite.
- Salidas técnicas detectadas en D: venta a mercado en la apertura de D+1.
- Stops: órdenes que quedan en el broker y saltan durante D+1.

Cada salida del runner (también los rechazos) escribe un **latido** (`meta.last_run`: fecha, estado, modo, mensaje) que muestran el panel y el watchdog; tras una ejecución sana, si está definido `HEALTHCHECK_URL`, hace un GET a esa URL (vigilancia externa).

Al día siguiente, el runner revisa qué compras se llenaron (adopta la cantidad real), cancela las que no y registra los stops que saltaron.

## 3. Cómo decide

```mermaid
flowchart TD
    A["Activo sin posición"] --> B{"¿Tendencia alcista N días?"}
    B -- no --> X["Veto"]
    B -- sí --> C{"¿RSI sobrecomprado?"}
    C -- sí --> X
    C -- no --> D{"¿Liquidez ≥ 5 M$/día y ATR% bajo tope?"}
    D -- no --> X
    D -- sí --> E{"¿Correlación con cartera ≤ tope?"}
    E -- no --> X
    E -- sí --> F{"¿Cabe en topes activo/sector/región y volatilidad de cartera?"}
    F -- no --> X
    F -- sí --> G["Compra límite + stop"]
```

**Tendencia alcista** = durante `trend_window` días seguidos: ADX > 14, EMA20 > EMA50, pendientes de EMA20 y EMA50 positivas, EMA50 > EMA124 (Mark 3: solo si ADX > 30; Lite: siempre) y, solo en Mark 3, CMF > 0,10.

Hay dos variantes. Por defecto el bot desplegado usa **Lite** (`BOT_STRATEGY=lite`).

| Regla | Mark 3 completo | Lite |
|---|---|---|
| Tendencia: días seguidos | 3 | 3 |
| ADX mínimo | 14 | 14 |
| EMA50 > EMA124 | solo si ADX > 30 | **siempre** (`LITE.adx_for_slow_ema = 0.0`) |
| CMF > 0,10 (flujo de dinero) | sí | no |
| Veto RSI > 70 (3 días) | sí | no |
| Liquidez mínima | 5 M$/día | 5 M$/día |
| ATR% máximo del activo | 3 % | 6 % |
| Correlación máx. con cartera | 0,70 | sin límite |
| Volatilidad media de cartera | ≤ 15 % | sin límite |
| Puntuación Ck (correlación, volatilidad, ADX) | sí | no (todas iguales) |
| Precio de compra | cierre − k × rango medio (k 0,3/0,6/1,0 según ADX) | cierre de D |
| Stop inicial | 1,5 × ATR% | 3 × ATR% |
| Take-profit parcial (TP1) | 50 % a +2 × ATR% | no |
| Trailing stop | 1,5 × ATR%, tras TP1 | 3 × ATR%, desde el día siguiente a la entrada |
| Tope por activo / sector / región | 10 % / 20 % / 30 % | 25 % / 50 % / 60 % |

**Salidas** (cualquier variante):

- **Stop**: orden protectora en el broker.
- **Trailing**: cada día el stop sube a `cierre × (1 − k × ATR%)`; nunca baja.
- **Tendencia bajista**: 2 días seguidos con EMA20 < EMA50, ADX > 14 y pendientes negativas → venta en la apertura.
- **Mark 3 además**: RSI > 75 tres días, o correlación con la cartera > 0,85.
- **Emergencia**: si el SPY cae un **3 % o más** en el día, se cierra todo y no se abren posiciones.

Modo de mercado: si más del 60 % de los activos están "sanos" 3 días seguidos, pasa a **agresivo** (reparte la caja según Ck); si baja del 40 % durante 2 días, vuelve a **conservador** (reparto igual).

## 4. Cómo dimensiona cada posición

Para cada candidato, el importe es el **mínimo** de:

1. Su parte de la caja disponible (caja ÷ nº de candidatos en modo conservador).
2. Tope por activo × patrimonio.
3. Tope de riesgo: lo que se perdería si salta el stop ≤ **1 % del patrimonio** → `importe ≤ 1 % × patrimonio × precio / (precio − stop)`.
4. Hueco que queda en su sector y en su región.

**Apalancamiento desactivado** (`leverage_enabled=False`): siempre ×1.

**Ejemplo (Lite)**: patrimonio y caja 10 000 $, 2 candidatos, precio límite 100 $, ATR% 2 %.

| Paso | Cálculo | Resultado |
|---|---|---|
| Stop | 100 × (1 − 3 × 0,02) | 94 $ |
| Parte de la caja | 10 000 / 2 | 5 000 $ |
| Tope por activo | 25 % × 10 000 | 2 500 $ |
| Tope de riesgo | 1 % × 10 000 × 100 / (100 − 94) | 1 667 $ |
| **Importe** | mínimo | **1 667 $ → 16 participaciones** (se redondea a enteras) |

Aquí manda el tope de riesgo: si salta el stop se pierden 16 × 6 $ = 96 $, menos del 1 % del patrimonio. En Mark 3 el mismo caso daría stop 97 $ tope de riesgo 3 333 $ y tope por activo 1 000 $ → manda el tope por activo: 10 participaciones.

## 5. Ciclo de vida de una posición

```mermaid
stateDiagram-v2
    [*] --> Senal: plan_day tras cierre D
    Senal --> OrdenLimite: compra límite + stop adjunto
    OrdenLimite --> Descartada: no se llena en D+1
    OrdenLimite --> Abierta: se llena (total o parcial)
    Descartada --> [*]
    Abierta --> Protegida: stop en el broker
    Protegida --> Protegida: trailing sube el stop
    Protegida --> TP1: Mark 3, vende 50 %
    TP1 --> Protegida: stop a precio de entrada
    Protegida --> Cerrada: stop, tendencia bajista o emergencia
    Cerrada --> [*]
```

## 6. Capas de seguridad

```mermaid
flowchart TD
    S["refresh-secrets: secretos reales y disco montado"] --> A["Dry-run por defecto (broker simulado)"]
    A --> B["BOT_MODE=execute para enviar órdenes"]
    B --> C["Real solo con TRADING_MODE=live + IB_PORT=4003 + BOT_ALLOW_LIVE=yes; si no, puerto paper + cuenta DU"]
    C --> D["Sesión NYSE, datos al día y no procesados antes"]
    D --> E["Kill switch (fichero KILL o límites)"]
    E --> F["Reconciliación BD vs broker"]
    F --> P["PAUSE: sin nuevas entradas"]
    P --> G["Guardas de órdenes"]
    G --> H["Órdenes enviadas"]
    H --> W["Watchdog 23:30 + HEALTHCHECK_URL"]
```

- **Arranque seguro** (`deploy/refresh-secrets.sh`, `ExecStartPre` del servicio systemd): en cada `systemctl restart trading-bot` relee los secretos de Parameter Store y regenera `.env`; **se niega a arrancar** los contenedores si algún secreto obligatorio sigue en `CHANGE_ME` o el disco de datos no está montado.
- **Dry-run por defecto**: `BOT_MODE` solo admite `dry-run` o `execute`. En `dry-run` se simula con `PaperBroker` y **no se habla con IB**. Cualquier otro valor se rechaza (código 4).
- **Paper vs real**: probar la cuenta paper = `BOT_MODE=execute` + `TRADING_MODE=paper` (puerto 4004). Operar en real exige **las cuatro**: `BOT_MODE=execute`, `TRADING_MODE=live`, `IB_PORT=4003` y `BOT_ALLOW_LIVE=yes`. Con cuenta que no empiece por `DU`, o con combinaciones incoherentes, el bot se niega, lo registra en el latido y avisa por Telegram.
- **Calendario NYSE**: festivos y medias sesiones de EE. UU. salen de `exchange_calendars` (XNYS), no de "lunes a viernes".
- **Datos obsoletos**: si el último precio no corresponde a la última sesión de EE. UU., se para y avisa.
- **Idempotencia**: guarda el último día procesado; relanzar el mismo día no repite órdenes ni duplica compras abiertas.
- **Pausa vs parada total** (ficheros en `/data`):
  - `PAUSE` (botón "⏸️ Pausar (sin nuevas entradas)"): no abre posiciones nuevas; salidas, stops y take-profits siguen gestionándose. Panel: **Pausado**.
  - `KILL` (botón "🛑 Cerrar todo y parar", o automático por pérdida diaria ≥ **5 %** o drawdown ≥ **25 %** desde el máximo, `bot/live/guard.py`): en la siguiente ejecución cancela órdenes, vende todo a mercado y se detiene (código 2). Panel: **Parado**.
  - "▶️ Reanudar" borra ambos ficheros.
- **Reconciliación**: si la BD y el broker no coinciden en cantidades, se para y avisa.
- **Watchdog** (`bot/live/watchdog.py`, 23:30 Londres, laborables): avisa por Telegram si el último latido no es de la última sesión NYSE completada o su estado no es `ok`/`nothing`. Opcionalmente, `HEALTHCHECK_URL` permite que un servicio externo avise si el servidor entero cae.
- **Guardas de órdenes**: máx. **10 órdenes/día**, cada compra ≤ **25 %** del patrimonio, apalancamiento ≤ límite ESMA por clase de activo. Las salidas nunca se bloquean.

## 7. Infraestructura en AWS Londres

Definida en `infra/main.tf` (región `eu-west-2`) y `docker-compose.yml`.

```mermaid
flowchart LR
    subgraph EC2["EC2 (Londres)"]
        GW["ib-gateway"]
        BOT["bot (cron)"]
        DASH["dashboard :8501"]
        CAD["caddy (opcional)"]
    end
    BOT --> GW
    GW --> IBKR["IBKR"]
    BOT --> EBS[("EBS cifrado /data")]
    DASH --> EBS
    CAD --> DASH
    EBS --> SNAP["Snapshots diarios (14)"]
    SSM["Parameter Store (secretos)"] --> RS["refresh-secrets.sh (systemd)"]
    APPENV["/etc/trading-bot/app.env"] --> RS
    RS --> EC2
    SM["Session Manager"] -.acceso.-> EC2
```

- **Contenedores**: `ib-gateway` (sin puertos publicados), `bot` (cron con supercronic), `dashboard` (solo en 127.0.0.1) y `caddy` con HTTPS y contraseña, solo si se activa el perfil `public`.
- **Instancia**: `t4g.medium` (ARM, 4 GB; `t3.medium` si `arch = "x86_64"`), en una zona fija (`availability_zone`, por defecto `eu-west-2a`).
- **Datos**: volumen EBS cifrado montado en `/srv/botdata` (dentro de los contenedores, `/data`) con `bot.db`, caché y ficheros `PAUSE`/`KILL`; en la misma zona que la instancia y con `prevent_destroy` (para borrarlo hay que quitar esa línea, tras hacer un snapshot); snapshots diarios, se guardan 14.
- **Configuración**: lo no secreto (`BOT_MODE`, `TRADING_MODE`, `IB_PORT`, `BOT_ALLOW_LIVE`, `HEALTHCHECK_URL`...) en `/etc/trading-bot/app.env`; los secretos en SSM Parameter Store, creados con la CLI (`terraform output set_secret_commands`; Terraform no los gestiona para que no queden en su estado). El servicio `trading-bot` (systemd) los combina en `.env` en cada arranque.
- **Acceso** por Session Manager: sin SSH y sin puertos de entrada salvo que se configure un dominio; en ese caso el 80 se abre a todo internet (certificado ACME y redirección) y el 443 solo a `allowed_cidrs`, que es obligatorio.
- **Dependencias** fijadas en `requirements.txt`; logs de Docker rotados (10 MB × 3).
- Alarma de CloudWatch con aviso por email (SNS).

## 8. Backtest y validación

```mermaid
flowchart LR
    A["Datos 2007–hoy"] --> B["Backtest pesimista"]
    B --> C["Walk-forward 4 años + 1"]
    C --> D["Sensibilidad ±20 %, Monte Carlo, costes ×2"]
    D --> E{"Criterios Fase 2"}
    E -- pasa --> F["Paper trading IBKR"]
    E -- no pasa --> G["Simplificar reglas"]
```

- **Backtest pesimista** (`bot/backtest.py`): misma `plan_day`; costes por lado (0,05 %, 0,20 % cripto); si en un día se tocan stop y objetivo, gana el stop; regla de huecos nocturnos en Mark 3.
- **Walk-forward** (`bot/validation.py`): optimiza en 4 años, prueba en el siguiente, y avanza.
- **Criterios Fase 2** (`PLAN.md`): fuera de muestra Sharpe ≥ 0,8, ≥ 200 operaciones, estable al mover parámetros ±20 % y batir a comprar-y-mantener y a momentum 12 meses. Mark 3 no los pasó (Sharpe 0,56); de ahí nace Lite.

## 9. Mapa del código

| Fichero | Para qué sirve |
|---|---|
| `bot/config.py` | Parámetros, variante LITE, universo de activos, límites del kill switch |
| `bot/contracts.py` | Convenio de tiempos, estructuras de datos y esquema SQLite |
| `bot/data.py` | Descarga y caché de precios |
| `bot/indicators.py` | EMA, ADX, CMF, RSI, ATR, liquidez |
| `bot/signals.py` | `plan_day`: entradas, salidas, trailing y tamaño |
| `bot/backtest.py` | Simulación histórica pesimista |
| `bot/metrics.py` | Estadísticas (CAGR, Sharpe, drawdown) |
| `bot/validation.py` | Walk-forward, sensibilidad, Monte Carlo, estrés de costes |
| `bot/live/runner.py` | Ciclo diario en vivo |
| `bot/live/guard.py` | Kill switch, guardas de órdenes, reconciliación |
| `bot/live/broker.py` | Conexión IBKR, mapeo a ETF UCITS (LSE/Xetra), conversión de divisa a USD |
| `bot/live/state.py` | Persistencia en SQLite |
| `bot/live/alerts.py` | Avisos por Telegram |
| `bot/live/watchdog.py` | Vigilante de las 23:30 (avisa si no hubo ejecución sana) |
| `bot/dashboard.py` | Panel Streamlit con Pausar / Cerrar todo / Reanudar |
| `docker-compose.yml`, `deploy/` | Contenedores, cron, Caddy, `refresh-secrets.sh` |
| `infra/` | Terraform de AWS |

Nota sobre UCITS: en Europa los ETF de EE. UU. no se pueden comprar como minorista, así que con `IB_UNIVERSE=ucits` cada activo se traduce a su equivalente europeo (p. ej. SPY → VUAA, GLD → SGLN). UNG, DBA, FXE, FXY y las criptos no están en `UCITS_MAP` y se omiten. El mapeo está marcado como pendiente de verificar en paper.
