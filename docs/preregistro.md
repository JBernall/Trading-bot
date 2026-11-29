# Preregistro: cartera multi-mercado (2026-11-29)

Escrito y commiteado **antes** de ver ningún resultado de estos mercados. Su objetivo es evitar la búsqueda de parámetros hasta que el backtest "salga bien".

## Hipótesis

Combinar fuentes de rentabilidad poco correlacionadas sube el Sharpe de la cartera. Con Sharpe ≈ 1,0 tras costes, un apalancamiento prudente (medio Kelly) daría ~35–40 % anual con caídas grandes. El 50 % exige Sharpe ≥ ~1,2.

## Reglas fijas (no se tocan después de ver resultados)

1. **Estrategia intradía:** zona de ruido tal como está en `bot/intraday/backtest.py`, con los parámetros del paper: lookback 14 días, revisiones cada 30 min desde las 10:00 ET, trailing por banda/VWAP, cierre a las 16:00, objetivo 2 % de volatilidad diaria y tope 1× por mercado. Sin optimización por mercado.
2. **Mercados nuevos** (nunca examinados en este proyecto): IWM, DIA, GLD, SLV, TLT, IEF, USO, XLE, EEM, EFA, XLF, XLK, en barras de 5 min de Alpaca SIP desde 2016-01-04. QQQ y SPY se incluyen, pero se informan aparte porque ya se miraron.
3. **Costes realistas por mercado:** coste de 1 tick + $0,62 por lado del micro-futuro equivalente (MES, MNQ, MYM, M2K, MGC, SIL, ZN/ZB, MCL…), convertido a puntos básicos del nocional. Donde no haya micro-futuro, 1 pb por lado. Se repite todo con el doble de coste como estrés.
4. **Cartera:** pesos de igual riesgo entre los mercados intradía, usando solo la volatilidad de los 60 días anteriores. A eso se suma, como sleeve aparte, la tendencia en futuros (Trend v2, largo/corto, configuración fija), a igual riesgo que el bloque intradía.
5. **Evaluación:** 2016–2026 completo (los parámetros no se han ajustado en estos mercados), y además 2021–2026 por separado como comprobación de estabilidad.
6. **Criterio de éxito:** Sharpe de la cartera ≥ 1,0 con costes realistas y ≥ 0,8 con costes ×2, en ambos periodos. Si no se cumple, se informa así, sin ajustar nada.
7. **Apalancamiento:** se calculan la fracción de Kelly y el medio Kelly a partir del Sharpe y la volatilidad, se informan la caída máxima y la probabilidad de que salte el kill switch, y se aplican los límites regulatorios.

## Qué no se hará

- Cambiar parámetros, mercados o pesos después de ver los resultados.
- Descartar mercados porque salgan mal.
- Presentar como validado algo que no cumpla el criterio 6.
