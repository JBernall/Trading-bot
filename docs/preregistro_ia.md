# Preregistro: estrategia dirigida por IA (2026-11-29)

Escrito y commiteado **antes** de ver ningún resultado de `BOT_STRATEGY=ai`. Mismo propósito que `preregistro.md`: no ajustar hasta que "salga bien".

## Hipótesis

Un LLM de frontera (Claude), leyendo indicadores y titulares una vez al día, elige direcciones con Sharpe neto ≥ 1,2. Con apalancamiento 2× bajo límites de riesgo fijos, eso daría ~50 % anual.

## Por qué solo vale el test hacia delante

El modelo ha visto el pasado en su entrenamiento, así que un backtest histórico está contaminado. La única prueba válida es **paper trading en tiempo real**, con decisiones registradas antes de conocer el resultado (`meta.ai_last` y tabla `events` en SQLite).

## Reglas fijas

1. **Código:** `bot/ai.py` tal como está en este commit. Una llamada diaria tras el cierre de EE. UU.; órdenes para la sesión siguiente.
2. **Modelo:** `claude-opus-5-5`, esfuerzo `high`. Cambiar de modelo reinicia el contador de la prueba.
3. **Carcasa de riesgo (no la decide la IA):** riesgo 1 % del capital por operación a convicción 1, stop entre 1 y 4 ATR, exposición bruta ≤ 2× capital, máximo 5 posiciones, convicción mínima 0,5, topes regulatorios por clase de activo, kill switch −5 % diario / −25 % desde máximo.
4. **Universo:** `config.UNIVERSE` actual, solo largos.
5. **Cuenta:** paper de IBKR, 5.000 USD, costes reales del broker.
6. **Duración:** mínimo 6 meses **y** ≥ 100 operaciones cerradas. No se evalúa antes.
7. **Referencia:** SPY comprado y mantenido en el mismo periodo.

## Criterio de éxito (todos)

- Sharpe neto anualizado ≥ 1,2, incluyendo comisiones, financiación y coste de API.
- Rentabilidad superior a SPY en el periodo.
- Caída máxima ≤ 25 % (el kill switch no ha saltado).

## Si falla

Se informa tal cual. No se cambia prompt, modelo ni límites para "arreglar" el resultado; cualquier cambio es un experimento nuevo con preregistro nuevo. No se pasa a dinero real.

## Si pasa

Dinero real escalonado: 500 → 1.500 → 5.000 USD, un escalón por mes. Vuelta a paper si el Sharpe real cae por debajo de la mitad del de paper.
