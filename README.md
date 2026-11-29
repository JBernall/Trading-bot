# Trading bot (Mark 3 / Lite)

Bot de seguimiento de tendencia sobre velas diarias que opera ETF (UCITS) en Interactive Brokers UK, una vez al día tras el cierre de EE. UU. Estado actual: **paper trading**; el backtest no pasa todavía los criterios para dinero real.

## Si empiezas con 5.000 $

Con 5.000 $ los costes fijos mandan: el mínimo de 1 $ por orden del CFD de QQQ supone ≈ 9 % del capital al año y el servidor en AWS otro ≈ 8–10 %, así que ninguna estrategia activa del repo es viable a ese tamaño. Recomendación: dinero real solo en pasivo (60/40 o índice global); el intradía con CFD de QQQ (`INTRADAY_INSTRUMENT=QQQ_CFD`), solo en paper y preferiblemente en local con Docker, para reunir evidencia de ejecución; reconsiderar lo activo con ≥ ~10.000–15.000 $ y un paper que cuadre con el backtest. Detalle: [docs/paper.md §11](docs/paper.md#11-cuenta-de-5000-), [docs/costes.md §7](docs/costes.md#7-cuenta-de-5000-) (los informes de `results/` no se versionan; se regeneran con `python -m bot.small_account`).

Por eso el modo por defecto es **pasivo** (`BOT_STRATEGY=passive`, 60/40 `SPY:0.6,IEF:0.4` con rebalanceo por desvío ±5 % o anual, en dos fases ventas→compras, sin comprar por encima del efectivo en la divisa del ETF; `PASSIVE_WEIGHTS` para cambiarlo; vale ejecutarlo en local una vez por semana): ver [guía §0.1](docs/guia-configuracion.md#01-modo-pasivo-por-defecto).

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
