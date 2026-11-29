# Trading bot (Mark 3 / Lite)

Bot de seguimiento de tendencia sobre velas diarias que opera ETF (UCITS) en Interactive Brokers UK, una vez al día tras el cierre de EE. UU. Estado actual: **paper trading**; el backtest no pasa todavía los criterios para dinero real.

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
