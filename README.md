# Trading bot (IA + reglas)

## Modo por defecto: IA (`BOT_STRATEGY=ai`)

Una vez al día, tras el cierre de EE. UU., Claude recibe indicadores, posiciones y titulares de los 28 activos y propone comprar, cerrar o mantener, con convicción, distancia de stop y tesis. **La IA solo elige dirección**: el tamaño, el apalancamiento (≤ 2× por defecto), los stops (1–4 ATR), el máximo de posiciones y el kill switch los impone código fijo ([bot/ai.py](bot/ai.py), [bot/live/guard.py](bot/live/guard.py)). Si la API falla o el modelo se niega, no se envía ninguna orden y los stops existentes siguen en el broker.

- Requiere `ANTHROPIC_API_KEY` en `.env` (en AWS: parámetro SSM `/trading-bot/ANTHROPIC_API_KEY`).
- Arranca en `BOT_MODE=dry-run`. Cada decisión queda en SQLite (`meta.ai_last`, `events`) y en el panel.
- **Sin validar.** Un LLM no se puede backtestear de forma honesta (ya vio el pasado), así que la única prueba es paper en tiempo real con criterios fijados de antemano: [docs/preregistro_ia.md](docs/preregistro_ia.md). Ninguna estrategia de este repo ha demostrado un 50 % anual.
- Solo largos. Ajustes: `AI_MODEL`, `AI_MAX_LEVERAGE`, `AI_RISK_PER_TRADE`, `AI_MAX_POSITIONS`, `AI_MIN_CONVICTION` (ver `.env.example`).

Las estrategias de reglas (`passive`, `voltarget`, `lite`, `mark3`) siguen disponibles cambiando `BOT_STRATEGY`.

## Estrategias de reglas (Mark 3 / Lite)

Bot de seguimiento de tendencia sobre velas diarias que opera ETF (UCITS) en Interactive Brokers UK, una vez al día tras el cierre de EE. UU. Estado actual: **paper trading**; el backtest no pasa todavía los criterios para dinero real.

## Si empiezas con 5.000 $

Con 5.000 $ los costes fijos mandan: el mínimo de 1 $ por orden del CFD de QQQ supone ≈ 9 % del capital al año y el servidor en AWS otro ≈ 8–10 %, así que ninguna estrategia activa del repo es viable a ese tamaño. Recomendación: dinero real solo en pasivo (60/40 o índice global); el intradía con CFD de QQQ (`INTRADAY_INSTRUMENT=QQQ_CFD`), solo en paper y preferiblemente en local con Docker, para reunir evidencia de ejecución; reconsiderar lo activo con ≥ ~10.000–15.000 $ y un paper que cuadre con el backtest. Detalle: [docs/paper.md §11](docs/paper.md#11-cuenta-de-5000-), [docs/costes.md §7](docs/costes.md#7-cuenta-de-5000-) (los informes de `results/` no se versionan; se regeneran con `python -m bot.small_account`).

La estrategia **`voltarget`** (`BOT_STRATEGY=voltarget`): objetivo de volatilidad sobre Nasdaq-100 (QQQ 1x + TQQQ 3x, apalancamiento L = 20 % / vol 20 d, tope `VOLTARGET_MAX_LEV`), rebalanceo semanal por el camino pasivo; sin validar, solo dry-run/paper: ver [guía](docs/guia-configuracion.md#voltarget-volatilidad-objetivo-nasdaq-100).

El modo **pasivo** (`BOT_STRATEGY=passive`, 60/40 `SPY:0.6,IEF:0.4` con rebalanceo por desvío ±5 % o anual, en dos fases ventas→compras, sin comprar por encima del efectivo en la divisa del ETF; `PASSIVE_WEIGHTS` para cambiarlo; vale ejecutarlo en local una vez por semana): ver [guía §0.1](docs/guia-configuracion.md#01-modo-pasivo-opcional).

## Documentación

| Documento | Para qué |
|---|---|
| [docs/paper.md](docs/paper.md) | Paper técnico: estrategia, metodología y resultados |
| [docs/arquitectura.md](docs/arquitectura.md) | Cómo funciona el bot: ciclo diario, decisión, capas de seguridad, infraestructura |
| [docs/guia-configuracion.md](docs/guia-configuracion.md) | Guía paso a paso (no técnica) de cero a bot en paper en AWS |
| [docs/costes.md](docs/costes.md) | Costes mensuales (AWS, datos IBKR, comisiones) |
| [docs/deploy.md](docs/deploy.md) | Despliegue en AWS con Terraform (referencia técnica, inglés) |
| [docs/docker.md](docs/docker.md) | Contenedores y operación con Docker Compose (inglés) |
| [docs/research.md](docs/research.md) | Notas de investigación (IBKR, UCITS, datos) |
| [PLAN.md](PLAN.md) | Plan del proyecto, fases y criterios de paso |

## Inicio rápido (local)

Requiere Python 3.12 y [uv](https://docs.astral.sh/uv/).

```bash
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -r requirements.txt
```

Tests:

```bash
.venv/bin/python -m pytest -q
```

Backtest y validación (walk-forward, sensibilidad; resultados en `results/`; `--quick` para una pasada rápida):

```bash
.venv/bin/python -m bot.validation --strategy lite --quick
```

Simulación de un día en vivo (dry-run, broker simulado, no habla con IB):

```bash
.venv/bin/python -m bot.live.runner --dry-run --strategy lite --db bot.db
```

Panel (lee `bot.db`; abre http://localhost:8501):

```bash
.venv/bin/streamlit run bot/dashboard.py
```
