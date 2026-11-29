# Seguimiento de tendencia en un universo diversificado de ETFs: evidencia fuera de muestra 2011–2026 y viabilidad de un objetivo del 50 % anual

> **Aviso:** documento de investigación, no asesoramiento financiero; rentabilidades pasadas o simuladas no garantizan resultados futuros.

Fecha: 2026-11-29. Fuentes de todas las cifras: `results/report.md` (Mark 3, universo completo), `results/report_lite_ib.md` (Lite, universo operable en IBKR), `results/scenarios_mark3_oos.md`, `results/scenarios_lite_ib_oos.md`, `results/equity*.csv`, `results/trades*.csv`, `bot/config.py`, `bot/validation.py`, `bot/scenarios.py`, `PLAN.md`, `docs/research.md` y `docs/costes.md`. Las cifras derivadas (rentabilidad por año, estadísticas por operación) las calcula `scripts/make_figures.py` a partir de esos CSV. Convención: **OOS** = fuera de muestra (walk-forward 2011-01-03 → 2026-11-27); "dentro de muestra" = muestra completa 2007–2026 con parámetros por defecto.

---

## 1. Resumen ejecutivo

**Qué es.** Un bot diario, solo largos y sin apalancamiento, que sigue tendencias en ETFs de materias primas (oro, plata, platino, cobre, petróleo), índices bursátiles, sectores de EE. UU. y bonos del Tesoro. Hay dos versiones: **Mark 3** (las reglas completas del documento original, ~30 parámetros y muchos filtros) y **Lite** (solo la entrada por tendencia y un stop dinámico ancho, sin take-profit ni filtros de correlación).

**Qué se probó.** Un backtest conservador en varios puntos (decisión al cierre, ejecución al día siguiente, el stop gana al take-profit, costes incluidos) pero optimista en otros (§4.3) sobre 2007–2026, con un walk-forward de 4 años de entrenamiento y 1 de prueba que da 16 años fuera de muestra (2011–2026). Además: sensibilidad ±20 %, Monte Carlo, costes ×2 y escenarios de apalancamiento.

**Resultado (fuera de muestra, la cifra que cuenta, con un matiz: el diseño de Lite se inspiró en variantes de Mark 3 vistas sobre toda la muestra 2007–2026, así que el OOS de Lite solo protege la elección dentro de su rejilla de 6 combinaciones y es optimista; §7):**

| | CAGR | Volatilidad | Sharpe | Caída máx. |
|---|---|---|---|---|
| *Universo IB (22 ETFs)* | | | | |
| **Lite** | 4,3 % | 9,7 % | 0,485 | −14,4 % |
| Comprar y mantener | 8,7 % | 14,1 % | 0,663 | −31,4 % |
| Momentum 12 m | 8,4 % | 14,1 % | 0,644 | −26,8 % |
| *Universo completo (28 tickers, con cripto)* | | | | |
| **Mark 3** | 2,5 % | 4,5 % | 0,557 | −10,2 % |
| Comprar y mantener | 9,0 % | 13,4 % | 0,711 | −29,0 % |
| Momentum 12 m | 11,7 % | 14,1 % | 0,853 | −28,2 % |

Ninguna versión pasa los criterios de la Fase 2 (Sharpe OOS ≥ 0,8 y batir a las dos referencias). Ambas caen mucho menos que las referencias, pero también ganan bastante menos.

**¿50 % anual?** No con esta evidencia. Con apalancamiento constante y financiación del 6 %, lo máximo que se alcanza es **5,9 % (Lite, ×1,5)** y **6,7 % (Mark 3, ×3; caída máx. −28,2 %)**. Con Mark 3 a ×3, en el bootstrap de años de 1 año la probabilidad de ganar ≥50 % en un año es del **0,8 %** (y la de tocar el kill switch del −25 %, del 1,2 %). Subir más la palanca empeora el CAGR: ×5 da 6,0 % con caída máx. −46,9 %, y ×8 da 3,2 % con −68,2 %.

**Recomendación.** No poner capital real todavía. Pasar Lite a paper trading en IBKR UK ≥3 meses **como prueba operativa** (órdenes, datos, kill switch), no como prueba de que haya ventaja. En paralelo, ampliar el universo con mercados poco correlacionados (micro-futuros) y probar vol-targeting y combinación de horizontes. El objetivo realista, si alguna versión pasa la validación, es de un dígito bajo a un dígito medio anual sin apalancar.

**Actualización (noviembre 2026, §10).** Dos líneas nuevas, ambas **dentro de muestra**:
- **Tendencia v2 (CTA L/S en 26 micro-futuros, 2000–2026):** CAGR 4,0 %, Sharpe 0,299 ± 0,197, caída máx. −47,5 %; sola no demuestra ventaja. Como complemento sí aporta: gana en 2008, 2020 y 2022 (+41,4 %, +50,7 %, +28,5 %), su correlación con el 60/40 es −0,045 y un 70/30 (60/40 + tendencia) baja la caída máxima de −34,7 % a −19,4 %. La mejora del Sharpe (0,437 → 0,540) no es significativa. Con contratos enteros solo es la cartera diseñada con ≥ ~100.000 USD.
- **Intradía apalancado (ORB, zona de ruido, Gao en SPY/QQQ):** sin evidencia. Las cifras de 5 min cubren 45 días y no significan nada; en ~2,9 años de barras de 1 h nada es significativo y Gao pierde siempre. La palanca multiplica costes y caídas tanto como la ventaja. Solo la zona de ruido merece una prueba seria con datos de 1 min desde 2016.

Recomendación ampliada: núcleo indexado/60-40 con un 20–30 % de tendencia L/S como complemento (si hay ≥ ~100.000 USD), e intradía solo tras pasar puertas de decisión (§10.4). **El 50 % anual sigue sin respaldo en ninguna línea.**

---

## 2. Tesis de inversión

### 2.1 Por qué el seguimiento de tendencia puede funcionar

- **Momentum de serie temporal.** Moskowitz, Ooi y Pedersen (2012), *Time Series Momentum*, documentan que la rentabilidad de los últimos 12 meses de un activo predice la del mes siguiente en decenas de futuros de materias primas, índices, bonos y divisas. El efecto aparece en todas las clases de activos y es más fuerte en la cartera diversificada que en cualquier mercado por separado.
- **Un siglo de evidencia.** Hurst, Ooi y Pedersen, *A Century of Evidence on Trend-Following Investing* (AQR, 2017), extienden el resultado hacia atrás más de cien años y en decenas de mercados, con rentabilidad positiva en todas las décadas y baja correlación con acciones y bonos.
- **"Crisis alpha".** Esas carteras suelen ganar en las caídas largas de la bolsa (2008, 2022), porque se ponen cortas o se quedan fuera de los activos que caen. Nuestro sistema es **solo largos**, así que la defensa se limita a quedarse en liquidez. Por eso la caída máxima es pequeña, pero no gana con las caídas.
- **Explicación conductual.** Los precios reaccionan tarde a la información (anclaje, conservadurismo) y luego se pasan de largo (comportamiento de manada, rebalanceos forzados). Esto produce tendencias que duran semanas o meses.

### 2.2 Lo que la ventaja NO es

- **No es una ventaja de predicción a corto plazo.** El sistema acierta menos de la mitad de las veces en Lite (porcentaje de operaciones ganadoras OOS 38,9 %). Lo que gana viene de que las ganancias medias son mayores que las pérdidas medias (OOS: +44,6 $ frente a −25,7 $).
- **No es estable año a año.** Los fondos de tendencia profesionales tienen años planos o negativos largos. `PLAN.md` §2 recoge el SG Trend Index: +27 % en 2022, −4 % en 2023, +2,7 % en 2024 y +2,4 % en 2025.
- **No escala con pocos mercados.** La literatura funciona con 50–60 mercados poco correlacionados. Nosotros operamos 22 ETFs, de los que 9 son renta variable de EE. UU. (SPY, QQQ, IWM y seis sectores), muy correlacionados entre sí. Es una de las causas probables del resultado flojo.

---

## 3. Universo y datos

**Universo completo (Mark 3, `config.UNIVERSE`, 28 tickers):** GLD, SLV, PPLT, CPER (metales); USO, BNO, UNG (energía); DBA (agricultura); SPY, QQQ, IWM, EZU, EWG, EWJ, EEM (índices); XLE, XLK, XLF, XLV, XLI, XLU, GDX (sectores); IEF, TLT (bonos); FXE, FXY (divisas); BTC-USD, ETH-USD (cripto).

**Universo IB (Lite, 22 tickers, cabecera de `report_lite_ib.md`):** BNO, CPER, EEM, EWG, EWJ, EZU, GDX, GLD, IEF, IWM, PPLT, QQQ, SLV, SPY, TLT, USO, XLE, XLF, XLI, XLK, XLU, XLV. Son los que tienen equivalente UCITS en el mapa de ejecución. Quedan fuera UNG, DBA, FXE, FXY y las criptomonedas.

**Datos:** barras diarias ajustadas de yfinance desde `START_DATE = 2007-01-01`. Las curvas de capital empiezan el 2007-01-03. Capital inicial simulado de 10.000 USD, sin conversión de divisa.

**Ejecución real (IBKR UK):** un cliente minorista europeo no puede comprar los ETFs de EE. UU., así que cada proxy se traduce a un UCITS/ETC (`docs/research.md`). Por ejemplo: GLD→SGLN, USO→CRUD, BNO→BRNT, SPY→CSPX, QQQ→CNDX, EZU→SXRT (Xetra), EWG→EXS1 (Xetra), TLT→IDTL, IEF→IBTM. El mapa está marcado **sin verificar** y hay que comprobarlo en la cuenta paper.

**Limitaciones:**
1. **Supervivencia y selección:** el universo se eligió hoy entre ETFs que siguen existiendo y son líquidos. Es un sesgo optimista.
2. **Proxy ≠ instrumento operado:** los UCITS tienen otra divisa (USD/GBP/EUR), otro TER, otro spread y, en materias primas, otra forma de hacer el rollover. No se ha medido el error de seguimiento.
3. **Cripto:** está en el universo de Mark 3 pero no en el operable en vivo. Por eso los resultados de Mark 3 (universo completo) no se pueden replicar tal cual en IBKR.
4. **Divisas:** el backtest está en USD. Una cuenta en GBP añade riesgo de tipo de cambio, que no está modelado (`docs/research.md`, "FX ignored in UCITS sizing").

---

## 4. Metodología

### 4.1 Reglas Mark 3 (resumen, `bot/config.py` y `bot/signals.py`)

- **Entrada por tendencia** (`_entry_veto` en `bot/signals.py`): las condiciones tienen que cumplirse `trend_window = 3` barras seguidas, todas con desigualdad estricta: ADX(14) > 14, EMA 20 > EMA 50, EMA 50 > EMA 124 (solo exigida cuando ADX > 30), CMF(32) > 0,10 y pendientes de EMA 20 y EMA 50 > 0.
- **Vetos:** RSI(14) > 70 (sobrecompra); correlación > 0,70 con la cartera abierta; ADTV < 5 M$; ATR% de la cartera > 15 %; ATR% del activo > 3 %. Además, topes de concentración del 10 % por activo, 20 % por sector y 30 % por región.
- **Precio de compra:** orden límite = cierre previo − k × rango medio High-Low, con k = 0,3, 0,6 o 1,0 según el ADX.
- **Salidas:** stop = entrada × (1 − 1,5 × ATR%); TP1 a 2 × ATR% (se vende el 50 %); stop dinámico a 1,5 × ATR%; espejo bajista de la tendencia; sobrecompra RSI > 75; correlación > 0,85; cierre de emergencia si SPY cae > 3 % en un día.
- **Tamaño:** riesgo máximo por operación del 1 % del capital total, modulado por un índice de amplitud de mercado (modo conservador o agresivo) y por la puntuación Ck. Sin apalancamiento (`leverage_enabled = False`).

### 4.2 Simplificación Lite (`config.LITE`)

Se mantiene la entrada por tendencia (ADX > 14, EMA 20 > EMA 50, pendientes > 0) con una diferencia: EMA 50 > EMA 124 se exige **siempre** (`adx_for_slow_ema = 0`). Siguen activos la salida por tendencia bajista (espejo de la entrada), el cierre de emergencia si SPY cae > 3 % en un día, el filtro ADTV ≥ 5 M$, el ATR% del activo ≤ 6 % y el modo de amplitud de mercado en el tamaño. Se desactiva todo lo demás: CMF, RSI, filtros de correlación, ATR% de cartera, descuento en el precio límite (k = 0), take-profit (`tp1_k = inf`) y puntuación Ck. El stop pasa a 3 × ATR% y es dinámico desde el día siguiente a la entrada (`trail_from_entry`). Topes de 25 % por activo, 50 % por sector y 60 % por región. Sin regla overnight.

### 4.3 Supuestos del backtest

- **Momento de ejecución:** la decisión se toma con el cierre del día D y se ejecuta el día D+1. La orden límite se llena si el mínimo de D+1 toca el límite, al precio menor entre la apertura y el límite. Los stops y objetivos se escalan al precio de ejecución real.
- **Supuestos conservadores:** si la apertura salta por debajo del stop, la salida es a la apertura. Si en la misma barra se tocan el stop y el objetivo, gana el stop. Mark 3 añade la regla overnight de §5: si hay un hueco bajista mayor que k × ATR% (k = 0,8, o 0,7 tras fin de semana) cerca del stop, se sale a la apertura.
- **Simplificaciones optimistas:** no se aplica stop el mismo día de la entrada; la orden límite se da por llena con solo tocar el precio (sin cola ni llenado parcial); la liquidez no invertida no rinde nada, pero el Sharpe se calcula con tipo libre de riesgo 0, lo que lo sobrevalora en años de tipos positivos; y no hay deslizamiento extra en huecos más allá de salir a la apertura. Por eso el backtest **no** es simplemente "pesimista".
- **Costes:** `COST_PER_SIDE` = 0,05 % del nominal por lado (0,20 % en cripto), contando spread y comisión. Prueba de estrés con costes ×2.
- **Referencias:** comprar y mantener con pesos iguales y momentum de 12 meses (largo si la rentabilidad de 252 días es > 0), las dos con rebalanceo mensual y sobre el mismo universo. En `report_lite_ib.md` las referencias también pagan `COST_PER_SIDE` sobre la rotación.

### 4.4 Validación

- **Walk-forward:** ventanas móviles de 4 años de entrenamiento y 1 de prueba (`walk_forward(train_years=4, test_years=1)`). En cada entrenamiento se elige la combinación con mejor Sharpe de una rejilla pequeña:
  - Mark 3: `stop_k ∈ {1,5; 3,0}`, `tp1_k ∈ {2,0; 100,0}`, `max_per_asset ∈ {0,10; 0,25}` (8 combinaciones).
  - Lite: `(stop_k, trail_k) ∈ {(2,2); (3,3); (4,4)}`, `trend_window ∈ {1; 3}` (6 combinaciones).
  Se concatenan los 16 años de prueba (2011–2026).
- **Sensibilidad:** cada parámetro clave se mueve ±20 % sobre la muestra completa.
- **Monte Carlo:** 1.000 remuestreos con reposición de las rentabilidades por operación, capitalizadas.
- **Criterios de la Fase 2 (`PLAN.md` §7):** Sharpe OOS ≥ 0,8; ≥ 200 operaciones OOS; batir fuera de muestra a comprar y mantener y al momentum de 12 meses; resultado estable con perturbaciones de ±20 % (todo Sharpe > 0 y ≥ 50 % del base). Si no pasa, la regla es "simplificar, no añadir".

### 4.5 Historial de revisión

El código pasó revisiones adversariales que encontraron y corrigieron errores antes de dar cifras por buenas (commits `df01a75`, `2f61fac` y siguientes):
- **Regla overnight** mal aplicada en los huecos de apertura. Se corrigió para que solo actúe con un hueco bajista cerca del stop, con un factor distinto tras el fin de semana.
- **Calendario de fin de semana:** las órdenes pendientes se perdían cuando un activo no cotizaba (cripto frente a ETFs). Ahora persisten hasta la siguiente barra de ese activo, y las métricas usan días de calendario.
- **Inflación de las referencias:** las referencias se calculaban sin rellenar huecos y sin costes. Ahora se rellenan hacia delante (commit `df01a75`) y pagan costes de rotación (commit `2f61fac`), lo que evita comparar la estrategia con un listón irreal.
- Otros: stops escalados al precio de ejecución, correlación del mismo día, Monte Carlo con capitalización, exposición bruta, y un fallo del walk-forward al concatenar.

Matiz: `report.md` (Mark 3) no incluye la nota de "referencias con costes" que sí lleva `report_lite_ib.md`, así que sus referencias podrían ser las de antes de ese cambio. El efecto de 0,05 % por lado en una rotación mensual es pequeño y no cambia la conclusión.

---

## 5. Resultados

### 5.1 Mark 3 (universo completo, `results/report.md`)

| | CAGR | Vol | Sharpe | Caída máx. | Calmar | Operaciones | % ganadoras |
|---|---|---|---|---|---|---|---|
| Estrategia, dentro de muestra | 0,5 % | 2,8 % | 0,202 | −11,0 % | 0,048 | 1.910* | 59,4 % |
| Costes ×2, dentro de muestra | −0,2 % | 2,8 % | −0,057 | −12,5 % | −0,016 | 1.904 | 58,6 % |
| **Estrategia OOS** | **2,5 %** | **4,5 %** | **0,557** | **−10,2 %** | 0,241 | 722 | 50,0 % |
| Comprar y mantener OOS | 9,0 % | 13,4 % | 0,711 | −29,0 % | 0,310 | — | — |
| Momentum 12 m OOS | 11,7 % | 14,1 % | 0,853 | −28,2 % | 0,413 | — | — |

\*Las 1.910 filas incluyen 561 salidas parciales TP1 (venta del 50 %) contadas como operaciones separadas (`reason = tp1` en `trades.csv`), así que las posiciones distintas son bastantes menos.

La métrica `exposure` dentro de muestra es 0,761, pero la **exposición bruta media es solo del 15,8 %** del capital: los filtros vetan casi todo (fuera de muestra, con los parámetros elegidos por el walk-forward, sube al 34,2 %). Con costes ×2 la estrategia pierde dinero dentro de muestra.

### 5.2 Lite (universo IB, `results/report_lite_ib.md`)

| | CAGR | Vol | Sharpe | Caída máx. | Calmar | Operaciones | % ganadoras |
|---|---|---|---|---|---|---|---|
| Estrategia, dentro de muestra | 5,3 % | 9,5 % | 0,591 | −18,4 % | 0,286 | 1.452 | 42,4 % |
| Costes ×2, dentro de muestra | 4,7 % | 9,5 % | 0,530 | −19,0 % | 0,247 | 1.459 | 41,1 % |
| Comprar y mantener, dentro de muestra | 8,1 % | 16,3 % | 0,559 | −43,6 % | 0,186 | — | — |
| Momentum 12 m, dentro de muestra | 7,5 % | 14,2 % | 0,578 | −30,5 % | 0,245 | — | — |
| **Estrategia OOS** | **4,3 %** | **9,7 %** | **0,485** | **−14,4 %** | 0,300 | 1.644 | 38,9 % |
| Comprar y mantener OOS | 8,7 % | 14,1 % | 0,663 | −31,4 % | 0,278 | — | — |
| Momentum 12 m OOS | 8,4 % | 14,1 % | 0,644 | −26,8 % | 0,314 | — | — |

Lite tiene una exposición bruta media del 69,5 % OOS (63,6 % dentro de muestra). Dentro de muestra su Sharpe (0,591) supera ligeramente a los de las referencias. Fuera de muestra no los supera.

### 5.3 Criterios de la Fase 2

| Criterio | Mark 3 | Lite |
|---|---|---|
| Sharpe OOS ≥ 0,8 | NO PASA (0,557) | NO PASA (0,485) |
| ≥ 200 operaciones OOS | PASA (722) | PASA (1.644) |
| Bate a comprar y mantener OOS (Sharpe) | NO PASA (0,557 frente a 0,711) | NO PASA (0,485 frente a 0,663) |
| Bate al momentum 12 m OOS (Sharpe) | NO PASA (0,557 frente a 0,853) | NO PASA (0,485 frente a 0,644) |
| Estable con ±20 % | PASA | PASA |

### 5.4 Parámetros elegidos en el walk-forward

- **Mark 3:** `tp1_k = 100` (en la práctica, sin take-profit) en 14 de 16 ventanas. `stop_k = 3,0` en 12 de 16. Es decir, el sistema mejora cuando deja correr las ganancias, que es justo la idea detrás de Lite.
- **Lite:** stop/trailing a 2× en 8 ventanas, 4× en 7 y 3× en 1. `trend_window = 1` en 8 y `= 3` en 8. Ninguna combinación domina, lo que indica que el óptimo de la rejilla cambia con el régimen de mercado.

### 5.5 Sensibilidad (±20 %, dentro de muestra)

- **Mark 3:** Sharpe entre 0,137 (`adx_min` −20 %) y 0,396 (`tp1_k` +20 %), con un base de 0,202. Todos son positivos, pero el nivel es muy bajo.
- **Lite:** Sharpe entre 0,515 (`ema_slow` −20 %) y 0,650 (`trend_window` −20 %), con un base de 0,591. Estable.

### 5.6 Monte Carlo (dentro de muestra, percentiles 5/50/95)

- Mark 3: caída máxima −12,1 % / −6,5 % / −3,9 %; capital final 9.616 / 11.058 / 12.792 USD.
- Lite: caída máxima −16,3 % / −10,1 % / −7,0 %; capital final 17.755 / 27.733 / 43.697 USD.

Cuidado: el remuestreo es por operación y las encadena una tras otra, ignorando que en la realidad hay varias posiciones abiertas a la vez y correlacionadas. Por eso subestima las caídas: la caída máxima real dentro de muestra de Lite (−18,4 %) es peor que el percentil 5 simulado (−16,3 %).

### 5.7 Figuras (de `scripts/make_figures.py`)

![Capital OOS](img/a_equity_oos.png)

*Figura (a). Capital fuera de muestra, rebasado a 10.000 el 2011-01-03, en escala logarítmica. Las referencias son las del universo IB (`equity_lite_ib.csv`), comparables con Lite. Mark 3 opera sobre el universo completo; sus referencias propias (universo completo) tienen Sharpe OOS 0,711 y 0,853 (§5.1).*

![Drawdown](img/b_drawdown_oos.png)

*Figura (b). Caída desde máximos, OOS. Mínimos: Lite −14,4 %, Mark 3 −10,2 %, comprar y mantener −31,4 %, momentum 12 m −26,8 %.*

![Rentabilidad anual](img/c_annual_returns.png)

*Figura (c). Rentabilidad por año natural, OOS (2026 parcial, hasta el 27-nov). Ningún año de ninguna serie llega al 50 %. El mejor año de Lite fue 2020 (+21,6 %) y el peor 2015 (−7,0 %). Lite queda por detrás de comprar y mantener en 11 de los 16 años.*

| Año | Lite | Mark 3 | Comprar y mantener | Momentum 12 m |
|---|---|---|---|---|
| 2011 | −5,0 | −0,4 | −0,4 | −2,2 |
| 2012 | −0,5 | −0,4 | 11,5 | 10,0 |
| 2013 | 15,1 | 5,0 | 7,7 | 24,6 |
| 2014 | −4,7 | −0,3 | −1,7 | 6,4 |
| 2015 | −7,0 | −3,6 | −9,2 | −0,8 |
| 2016 | 2,2 | 4,9 | 14,8 | 1,7 |
| 2017 | 14,6 | 3,8 | 18,2 | 20,1 |
| 2018 | −4,8 | −2,4 | −9,0 | −15,0 |
| 2019 | 11,5 | 5,5 | 25,3 | 18,4 |
| 2020 | 21,6 | 13,8 | 10,8 | 20,1 |
| 2021 | −6,4 | 5,2 | 17,1 | 14,6 |
| 2022 | 1,8 | −3,1 | −5,7 | −5,5 |
| 2023 | 11,6 | 4,0 | 12,6 | 0,1 |
| 2024 | 5,5 | −1,4 | 12,5 | 11,0 |
| 2025 | 12,0 | 12,6 | 33,7 | 33,5 |
| 2026* | 7,0 | −2,1 | 10,4 | 7,6 |

*En %. 2026 hasta el 27-nov. Las referencias son las del universo IB.*

![Distribución por operación](img/e_trade_returns.png)

*Figura (e). Rentabilidad por operación, dentro de muestra (precio de salida / entrada − 1, antes de costes). Lite: 1.452 operaciones, mediana −0,70 %, media +0,78 %, percentiles 5/95 de −5,68 % / +11,28 %. Es el perfil típico de una estrategia de tendencia: muchas pérdidas pequeñas y una cola derecha de ganancias. Mark 3: 1.910 operaciones, mediana +1,13 %, media +1,01 %, percentiles 5/95 de −3,21 % / +5,96 %. Gana más a menudo, pero con ganancias muy pequeñas por el take-profit cercano.*

---

## 6. ¿Qué haría falta para el 50 %?

### 6.1 Escenarios de apalancamiento (OOS, `bot/scenarios.py`)

Supuestos: apalancamiento constante rebalanceado a diario sobre la curva OOS y financiación del 6 %/año solo sobre la parte prestada. Es una aproximación optimista: en la realidad, los stops intradía, las llamadas de margen y los huecos lo empeoran.

**Lite (2011-01-03 → 2026-11-27):**

| L | CAGR | Vol | Sharpe | Caída máx. | Peor 12 m | % de ventanas de 12 m ≥ 50 % | Ruina (−50 %) | Primer toque del −25 % |
|---|---|---|---|---|---|---|---|---|
| 1 | 4,3 % | 9,7 % | 0,49 | −14,4 % | −12,8 % | 0,0 % | No | — |
| 2 | 5,3 % | 19,4 % | 0,36 | −31,4 % | −26,7 % | 3,1 % | No | 2012-04-13 |
| 3 | 3,4 % | 29,1 % | 0,26 | −54,4 % | −40,4 % | 9,5 % | Sí | 2011-07-27 |
| 5 | −3,2 % | 48,4 % | 0,18 | −81,9 % | −62,3 % | 18,5 % | Sí | 2011-03-15 |
| 8 | −18,6 % | 77,5 % | 0,13 | −98,6 % | −83,1 % | 22,2 % | Sí | 2011-03-10 |
| 10 | −31,1 % | 96,9 % | 0,12 | −99,9 % | −90,9 % | 21,7 % | Sí | 2011-02-24 |

CAGR máximo alcanzable: **5,9 % con L = 1,5**. Bootstrap con L = 1,5 (2.000 años simulados, bloques de 20 días): P(año ≥ 50 %) = **0,4 %**, P(tocar el kill switch del −25 %) = 1,8 %, año mediano 5,7 %.

**Mark 3 (2011-01-03 → 2026-11-28):**

| L | CAGR | Vol | Sharpe | Caída máx. | Peor 12 m | % de ventanas de 12 m ≥ 50 % | Ruina (−50 %) | Primer toque del −25 % |
|---|---|---|---|---|---|---|---|---|
| 1 | 2,5 % | 4,5 % | 0,56 | −10,2 % | −9,5 % | 0,0 % | No | — |
| 2 | 4,8 % | 9,1 % | 0,56 | −19,6 % | −18,3 % | 0,0 % | No | — |
| 3 | 6,7 % | 13,6 % | 0,55 | −28,2 % | −26,5 % | 3,9 % | No | 2023-02-24 |
| 5 | 6,0 % | 22,7 % | 0,37 | −46,9 % | −43,1 % | 12,2 % | No | 2012-05-15 |
| 8 | 3,2 % | 36,3 % | 0,27 | −68,2 % | −61,9 % | 16,8 % | Sí | 2011-09-27 |
| 10 | 0,4 % | 45,4 % | 0,24 | −78,0 % | −71,1 % | 19,1 % | Sí | 2011-03-15 |

CAGR máximo alcanzable: **6,7 % con L = 3**. Bootstrap con L = 3: P(año ≥ 50 %) = **0,8 %**, P(tocar el kill switch del −25 %) = 1,2 %, año mediano 6,2 %. Exposición bruta media OOS: 0,342, obtenida reconstruyendo las 16 ventanas de test con los parámetros elegidos (reproduce el capital final de `equity.csv` exactamente); `report.md` muestra 0,0 porque es anterior al seguimiento de exposición. Con ninguna L se llega a un CAGR del 50 %.

![Apalancamiento](img/d_leverage.png)

*Figura (d). CAGR y caída máxima en función del apalancamiento constante, OOS (de `scenarios_*_oos.csv`). Las estrellas marcan el CAGR máximo de cada versión (Lite 5,9 % a ×1,5; Mark 3 6,7 % a ×3).*

### 6.2 Por qué apalancar más no ayuda: financiación y arrastre de la volatilidad

La rentabilidad compuesta es, de forma aproximada, μ·L − ½·σ²·L² − r·max(0, L·e − 1), donde e es la exposición bruta media y r = 6 % la financiación. Hay dos frenos distintos:

- **Financiación.** Como la estrategia no está invertida al 100 %, la palanca solo pide prestado cuando L·e > 1. En Lite (e ≈ 0,69) eso ocurre a partir de L ≈ 1,45, y desde ahí cada unidad extra de palanca paga un 6 % por el capital prestado mientras aporta un rendimiento esperado de solo ~4,8 % (μ ≈ CAGR + σ²/2): por eso el óptimo de Lite está en L ≈ 1,5. En Mark 3 (e ≈ 0,34) la financiación empieza en L ≈ 2,9, y por eso su óptimo está en L ≈ 3.
- **Arrastre de la volatilidad.** Sin financiación, el óptimo limitado por la volatilidad sería L ≈ μ/σ² ≈ 0,048/0,0094 ≈ 5 para Lite. No es este término el que fija el máximo en ×1,5, aunque sí hunde el CAGR a palancas altas (Lite a ×5: −3,2 %).

En ambos casos el tope (5,9 % y 6,7 %) queda lejísimos del 50 %. Para llegar al 50 % con apalancamiento razonable haría falta un Sharpe fuera de muestra muy por encima de 1 y estable, algo que no tenemos ni que tienen de media los fondos profesionales del sector (`PLAN.md` §2).

### 6.3 Límites regulatorios

- CFDs para minoristas ESMA/FCA (`config.LEVERAGE_CAPS`): índices ×20, oro ×20, otras materias primas ×10, acciones ×5, cripto ×2.
- ETFs en cuenta de margen IBKR UK: unos ×2 (**sin verificar**, `bot/scenarios.py`). Con ETFs UCITS, que es como está montado el bot, el óptimo de Mark 3 (×3) ya supera ese tope. Además, Mark 3 tal como se probó incluye cripto, que no está en el universo operable en IBKR UK. Haría falta pasar a CFDs (financiación diaria cara, `PLAN.md` §3) o a futuros.

### 6.4 Costes fijos en cuentas pequeñas (`docs/costes.md`, cifras sin verificar)

AWS, datos de mercado y comisiones (Lite OOS ≈ 103 operaciones/año ≈ 207 órdenes/año) suman unos **810–1.440 €/año en una cuenta de 10.000 € (≈ 8–14 % del capital)**, ≈ 2–3 % en 50.000 € y ≈ 1,5–2 % en 100.000 €. El spread no se suma aquí porque el backtest ya lo cobra dentro de `COST_PER_SIDE`. Con una rentabilidad OOS bruta del 4,3 % (Lite), **una cuenta de menos de ~50.000 € probablemente pierda dinero neto**.

### 6.5 Conclusión de la sección

Con la evidencia disponible, el 50 % anual **no se puede alcanzar**. Ni Lite ni Mark 3 llegan a ese CAGR con ningún apalancamiento; el mejor bootstrap (Mark 3 ×3) da un 0,8 % de probabilidad de un año ≥ 50 %.

**Expectativa razonable (sin apalancar, antes de costes fijos):** Lite OOS 4,3 % anual con caída máx. −14,4 %; Mark 3 OOS 2,5 % con caída máx. −10,2 %. La incertidumbre es grande: el estadístico t del Sharpe es ≈ Sharpe × √años ≈ 0,485 × √15,9 ≈ **1,9** para Lite y 0,557 × √15,9 ≈ **2,2** para Mark 3, **antes** de corregir por el número de variantes probadas (§7), así que no se puede descartar un Sharpe real cercano a cero. Además, Mark 3 tal como se probó no se puede operar en IBKR UK (incluye cripto), y la cifra de Lite es optimista por el sesgo de diseño señalado en el §1. No damos un rango con palanca porque elegirlo a la vista de estas tablas sería otro ajuste a posteriori. Hoy ninguna versión supera la validación.

---

## 7. Riesgos

1. **Riesgo de modelo:** las reglas son heurísticas del documento Mark 3, no salen de un modelo estadístico. El walk-forward elige entre 6–8 combinaciones, que no es lo mismo que validar la arquitectura de las reglas.
2. **Sobreajuste y sesgo de selección:** Lite se diseñó **después** de ver que Mark 3 fallaba, inspirado en variantes de Mark 3 evaluadas sobre toda la muestra 2007–2026 (`c_noTP_stop3`, `d_c+wider_caps` en `report.md`, que incluyen el periodo OOS); el walk-forward solo protege la elección entre sus 6 combinaciones, no esa decisión de diseño, y su universo se acotó después a los ETFs operables. Cada intento adicional infla el mejor Sharpe observado. El *Deflated Sharpe Ratio* (Bailey y López de Prado, 2014) corrige el Sharpe por el número de pruebas y por la no normalidad. Aplicado aquí, el 0,485 de Lite valdría todavía menos. No lo hemos calculado.
3. **Régimen:** el periodo OOS (2011–2026) fue muy alcista para la renta variable de EE. UU. (comprar y mantener: 33,7 % en 2025). Una estrategia solo larga y con filtros queda por detrás en ese régimen y puede comportarse de otra forma en uno distinto.
4. **Ejecución:** los UCITS tienen spreads más anchos y menos volumen que los proxies de EE. UU. El mapa de tickers está sin verificar, dos líneas se negocian en Xetra (IBIS2) y el resto en LSE, con divisa por confirmar, y el tamaño de las posiciones ignora el tipo de cambio (`docs/research.md`).
5. **Operativo:** IB Gateway con reinicios diarios y 2FA, un servidor en la nube y la dependencia de yfinance para las señales. Un fallo de datos o una sesión caída puede dejar posiciones sin stop. Hay kill switch (−25 % desde máximos, −5 % en un día) y reconciliación, pero no se han probado en vivo.
6. **Regulatorio y fiscal:** posibles cambios en los límites de apalancamiento de ESMA/FCA, la regulación PRIIPs para los ETFs de EE. UU., y el *reporting fund status* de HMRC para cada UCITS (`docs/costes.md` §5).

---

## 8. Recomendación y próximos pasos

1. **Paper trading de Lite ≥ 3 meses en IBKR UK** (Fase 3). El objetivo es operativo: órdenes que se ejecutan, datos LSE/Xetra, reconciliación, kill switch y cero errores en el último mes. Tres meses **no** dan para medir si hay ventaja: con un Sharpe de 0,5, el ruido de un trimestre es mucho mayor que la señal.
2. **Mejoras que conviene investigar** (cada una se valida con el mismo walk-forward, contra las mismas referencias y contando cuántas pruebas se hacen):
   - Más mercados poco correlacionados mediante **micro-futuros** (oro, crudo, índices, bonos, divisas, agrícolas). Permiten posiciones cortas y apalancamiento implícito sin financiación diaria.
   - **Vol-targeting** a nivel de cartera, en vez de topes fijos por activo.
   - **Combinación de horizontes** (por ejemplo 1, 3 y 12 meses), que es lo que hace la literatura citada, en lugar de un único juego de EMAs.
   - **Historia más larga** (futuros desde los años 80–90) para tener más ciclos y más operaciones independientes.
3. **Criterios de decisión:**
   - Dinero real (Fase 4) solo si una variante supera la Fase 2 OOS (Sharpe ≥ 0,8 y bate a las dos referencias) **y** el paper trading termina sin errores operativos.
   - Capital inicial que se pueda perder entero, sin apalancar o a ×1–2, y ≥ 50.000 € para que los costes fijos no se coman la rentabilidad (o un servidor propio para recortarlos).
4. **Qué nos haría cambiar de opinión:** un Sharpe OOS ≥ 0,8 estable en un universo más amplio, con pocas pruebas declaradas y repetido en un periodo de reserva (*hold-out*) que nadie haya visto. A la inversa, si el momentum de 12 meses sencillo sigue ganando a nuestras reglas, lo racional es operar ese momentum (o un fondo de tendencia) y no un sistema propio.
5. **Actualización de noviembre 2026 (detalle y puertas en §10.4):**
   - Las mejoras del punto 2 (micro-futuros, vol targeting, varios horizontes, cortos) ya se probaron en la **tendencia v2** (§10.1). Sola no supera la validación (Sharpe 0,299 ± 0,197, dentro de muestra), pero como **complemento del 20–30 % junto a un núcleo indexado/60-40** reduce caídas y pérdidas en crisis (§10.2). Requiere ≥ ~100.000 USD; por debajo, con contratos enteros no se replica una cartera diversificada.
   - **Intradía:** ninguna estrategia tiene evidencia (§10.3). Siguiente paso: datos de 1 min SPY/QQQ 2016–hoy (Alpaca, gratis) → walk-forward con costes papel y conservador → solo si el Sharpe OOS tras costes es > 1 y estable, paper trading 3 meses a 1× → solo después, ≤ 2×.
   - El objetivo del 50 % anual no lo respalda ninguna de las líneas investigadas.

---

## 9. Apéndice

### 9.1 Parámetros (de `bot/config.py`)

| Parámetro | Mark 3 | Lite |
|---|---|---|
| EMA rápida / media / lenta | 20 / 50 / 124 | 20 / 50 / 124 |
| ADX mínimo | 14 | 14 |
| ADX a partir del cual se exige la EMA lenta | 30 | 0 (siempre) |
| CMF mínimo | 0,10 | desactivado (−1) |
| `trend_window` | 3 | 3 (WF: 1 o 3) |
| Veto RSI de sobrecompra (entrada / salida) | 70 / 75 | desactivado (101) |
| Correlación máx. activo / cartera / salida | 0,70 / 0,70 / 0,85 | desactivado (1,01) |
| ATR% máx. de cartera | 0,15 | 1,0 |
| ATR% máx. del activo | 0,03 | 0,06 |
| k del precio límite (fuerte / medio / débil) | 0,3 / 0,6 / 1,0 | 0 / 0 / 0 |
| `stop_k` / `trail_k` | 1,5 / 1,5 | 3,0 / 3,0 |
| Stop dinámico desde la entrada | No | Sí |
| `tp1_k` (fracción) | 2,0 (50 %) | inf |
| Puntuación Ck | Sí | No |
| Regla overnight (k / k fin de semana) | Sí (0,8 / 0,7) | No |
| Tope por activo / sector / región | 10 % / 20 % / 30 % | 25 % / 50 % / 60 % |
| Riesgo por operación | 1 % | 1 % |
| ADTV mínimo | 5 M$ | 5 M$ |
| Emergencia SPY | −3 % diario | −3 % diario |
| Coste por lado | 0,05 % (cripto 0,20 %) | 0,05 % |
| Kill switch | −25 % desde máximos; −5 % diario | ídem |

### 9.2 Reproducibilidad

```bash
python -m bot.validation                                  # Mark 3, universo completo -> results/report.md, equity.csv, trades.csv
python -m bot.validation --strategy lite --universe ib    # Lite -> results/report_lite_ib.md, equity_lite_ib.csv, trades_lite_ib.csv
python -m bot.scenarios --equity results/equity_lite_ib.csv --column oos_strategy --label lite_ib_oos --exposure 0.69 --financing 0.06
python -m bot.scenarios --equity results/equity.csv --column oos_strategy --label mark3_oos --exposure 0.342 --financing 0.06
python scripts/make_figures.py                            # figuras -> docs/img/ (requiere matplotlib, solo para desarrollo)
```

Las exposiciones (0,69 y 0,342) y la financiación (6,0 %) son las que aparecen en la línea "Assumptions" de cada `scenarios_*.md`.

### 9.3 Glosario

- **CAGR:** tasa de crecimiento anual compuesta del capital.
- **Volatilidad:** desviación típica anualizada de las rentabilidades diarias.
- **Sharpe:** rentabilidad media anualizada dividida entre la volatilidad. Por encima de 1, fuera de muestra, es excelente.
- **Caída máxima (drawdown):** mayor pérdida desde un máximo previo del capital hasta el mínimo posterior.
- **Calmar:** CAGR dividido entre el valor absoluto de la caída máxima.
- **Walk-forward:** se optimiza en una ventana pasada (4 años), se aplica sin tocar en la siguiente (1 año) y se avanza. Solo cuentan los tramos de aplicación.
- **OOS (fuera de muestra):** resultados en datos que no se usaron para elegir los parámetros.
- **Dentro de muestra:** resultados en los mismos datos con los que se diseñó o ajustó la estrategia. Son optimistas por construcción.
- **Kill switch:** parada automática del bot al superar una pérdida límite (−25 % desde máximos o −5 % en un día).
- **Exposición bruta:** fracción media del capital invertida en posiciones.

---

## 10. Anexo: nuevas líneas de investigación (noviembre 2026)

Los propietarios pidieron (a) mejorar la vía de tendencia **como complemento de cartera** y (b) explorar operativa intradía con apalancamiento alto. Fuentes de todas las cifras de este anexo: `results/report_trend_v2.md`, `results/equity_trend_v2.csv`, `results/report_intraday_{QQQ,SPY}_{5m,1h}.md`, `docs/research_intraday.md` y `docs/intraday.md`. La figura f la genera `scripts/make_figures.py`. Salvo el walk-forward de §10.1, **nada de este anexo es fuera de muestra**.

### 10.1 Tendencia v2: un CTA en micro-futuros (`bot/trend_v2.py`)

**Diseño.** Seguimiento de tendencia al estilo CTA (Carver; Moskowitz, Ooi y Pedersen) sobre 26 futuros CME (índices, metales, energía, tipos, divisas y agrícolas):
- Señal EWMAC (cruce de medias exponenciales) en **4 velocidades** (8/32, 16/64, 32/128 y 64/256 días), escaladas y limitadas a ±2; **largo y corto**.
- **Vol targeting del 20 %** anual a nivel de cartera, con multiplicador de diversificación (**IDM**, tope 2,5).
- **Contratos enteros** (micros donde existen) con un **buffer del 10 %** para no operar cambios pequeños. Costes: comisión + 1 tick por lado (sin verificar).
- Capital 100.000 USD, 2000-01-03 → 2026-11-27 (≈27 años; 2000 es calentamiento). Capital compuesto; el efectivo no rinde.

**Resultado principal: configuración fija L/S con las 4 velocidades, sin cambiar de configuración.** Muestra completa: no se eligió por walk-forward, pero el diseño se hizo conociendo la literatura y estos años, así que es **dentro de muestra**.

| | CAGR | Volatilidad | Sharpe ± SE | Caída máx. | 2008 | 2020 | 2022 |
|---|---|---|---|---|---|---|---|
| **Tendencia v2 L/S (principal)** | 4,0 % | 19,7 % | 0,299 ± 0,197 | −47,5 % | +41,4 % | +50,7 % | +28,5 % |
| Tendencia v2 solo largos | 7,3 % | 16,8 % | 0,501 ± 0,205 | −58,1 % | +27,8 % | +37,3 % | +1,9 % |
| Comprar y mantener (equiponderado, vol escalada) | 9,6 % | 17,4 % | 0,612 ± 0,210 | −58,8 % | −6,0 % | +25,5 % | −24,6 % |
| 60/40 ES/ZN (solo precio) | 4,3 % | 11,1 % | 0,437 ± 0,202 | −34,7 % | −20,5 % | +14,4 % | −16,4 % |

SE ≈ √((1 + 0,5·S²)/años), aproximación iid; el error real es mayor. El Sharpe de 0,299 está a ~1,5 SE de cero: **por sí sola, la tendencia v2 no demuestra ventaja**. La versión solo largos (mayormente beta) gana más CAGR pero cae más. Lo que sí hace la versión L/S es ganar en los tres años de crisis (2008, 2020, 2022) en que el 60/40 pierde, con una **correlación con el 60/40 de −0,045**. También tiene años muy malos: −17,0 % en 2012, −17,4 % en 2016 y cuatro años negativos seguidos en 2023–2026 (−11,4 %, −8,6 %, −4,1 % y −8,6 %; 2026 parcial). Como referencia (solo texto, sin verificar), el SG Trend Index tuvo un Sharpe de ~0,3–0,6 en 2000–2024.

**Walk-forward (secundario; 5 años de entrenamiento / 1 de prueba, OOS 2005–2026).** Eligiendo velocidades y largo/corto por el Sharpe de entrenamiento: CAGR 4,7 %, vol 20,0 %, Sharpe 0,330 ± 0,219, caída máx. −53,5 % y **−1,5 % en 2022**. En la misma ventana, la configuración fija da Sharpe 0,348 y el 60/40, 0,540. El selector eligió solo largos en 16 de 22 años (slow_LO×7, all_LO×5, fast_LO×4): en la práctica es una inclinación a beta, no un CTA, y pierde justo la protección en crisis. Por eso **no** se usa como cifra principal.

**Realismo de capital (configuración principal, contratos enteros frente a fraccionales):**

| Capital (USD) | Sharpe enteros | Sharpe fraccional | CAGR enteros | Instrumentos operados en los últimos 2 años (de 26) | % días con alguna posición | Corr. enteros/fraccional | Coste/año |
|---|---|---|---|---|---|---|---|
| 10.000 | 0,227 | 0,238 | 1,8 % | 5 | 68,8 % | 0,545 | 0,7 % |
| 25.000 | 0,310 | 0,238 | 3,6 % | 14 | 93,2 % | 0,848 | 1,1 % |
| 50.000 | 0,392 | 0,238 | 5,6 % | 23 | 93,9 % | 0,933 | 1,4 % |
| 100.000 | 0,299 | 0,238 | 4,0 % | 24 | 94,3 % | 0,953 | 1,6 % |
| 250.000 | 0,229 | 0,238 | 2,6 % | 25 | 96,2 % | 0,986 | 1,7 % |

Por debajo de ~100.000 USD la cartera operada **no es la diseñada**: con 10.000 USD solo se mueven 5 instrumentos y con 25.000, 14. Que el Sharpe con 50.000 (0,392) supere al fraccional (0,238) es ruido del redondeo, no una ventaja: todas las diferencias entre filas caben en 1 SE (~0,2). Además, los micros se lanzaron sobre todo en 2019–2023 (MES/MNQ/M2K/MYM 2019, MCL 2021, MNG/MHG 2022–23): **el dimensionado entero con poco capital antes de 2019 usa contratos que no existían** y no era replicable. Los agrícolas (solo tamaño completo) apenas se pueden operar con 100.000 USD.

**Advertencias de datos.** Las series `=F` de yfinance son el contrato más cercano **sin ajustar por rolls**: cada roll crea un salto falso. Se anularon 117 movimientos diarios mayores de 8× la volatilidad reciente (sobre todo HE=F 57, PL=F 22 y LE=F 12). Eso también borra algún día real de crisis y deja pasar saltos pequeños (el carry se mezcla con la rentabilidad). La pata de bonos del 60/40 es solo precio (ZN=F) y pierde el carry/roll-down (~1,5–2 %/año infravalorado), así que el 60/40 y las mezclas están infravalorados. Especificaciones de contratos y costes **sin verificar**.

### 10.2 Cartera combinada: 60/40 + tendencia

Mezclas con rebalanceo diario, misma muestra 2000–2026 (dentro de muestra). "Vol-igualada" = tendencia escalada a la volatilidad del 60/40 en toda la ventana (escalar elegido dentro de muestra).

| | CAGR | Volatilidad | Sharpe ± SE | Caída máx. | 2008 | 2020 | 2022 | Corr. con 60/40 |
|---|---|---|---|---|---|---|---|---|
| 100 % 60/40 | 4,3 % | 11,1 % | 0,437 ± 0,202 | −34,7 % | −20,5 % | +14,4 % | −16,4 % | 1,000 |
| 100 % tendencia L/S | 4,0 % | 19,7 % | 0,299 ± 0,197 | −47,5 % | +41,4 % | +50,7 % | +28,5 % | −0,045 |
| **70/30 60/40 + tendencia** | 4,8 % | 9,5 % | 0,540 ± 0,206 | −19,4 % | −3,9 % | +25,7 % | −3,5 % | 0,785 |
| 50/50 60/40 + tendencia | 4,9 % | 11,1 % | 0,484 ± 0,204 | −24,2 % | +8,2 % | +33,1 % | +5,4 % | 0,460 |
| 70/30 vol-igualada | 4,1 % | 8,3 % | 0,528 ± 0,206 | −21,0 % | −8,5 % | +18,8 % | −7,0 % | 0,916 |
| 50/50 vol-igualada | 3,9 % | 7,7 % | 0,532 ± 0,206 | −14,1 % | −0,1 % | +21,4 % | −0,6 % | 0,691 |

![Figura f: 60/40 + tendencia, capital y caídas](img/f_blend.png)

**Conclusión.** La parte robusta es la **reducción de la caída máxima y el comportamiento en crisis**: con un 30 % en tendencia, la caída máxima pasa de −34,7 % a −19,4 %, y 2008 y 2022 pasan de −20,5 % y −16,4 % a −3,9 % y −3,5 %. Se debe a la correlación casi nula y a que la tendencia ganó en esos años concretos, algo con respaldo en la literatura que no depende de afinar parámetros. En cambio, la **mejora del Sharpe no es significativa**: 0,540 frente a 0,437 es ~0,5 SE. El CAGR sube solo de 4,3 % a 4,8 %. Es un seguro de cartera razonable, no un motor de rentabilidad.

### 10.3 Intradía apalancado (`bot/intraday/`)

**Tasas base (de `docs/research_intraday.md`, SIN VERIFICAR, del conocimiento del modelo).** Menos del 1 % de los day traders minoristas de Taiwán ganó de forma consistente tras comisiones (Barber et al., 1992–2006). En Brasil, el 97 % de quienes operaron ≥300 días en el mini-índice perdió (Chague et al., 2019). El 74–89 % de las cuentas minoristas de CFDs pierde (ESMA/FCA). Además, la prima de la renta variable se gana sobre todo de noche (Lou, Polk y Skouras, 2019): un bot intradía largo renuncia a ella.

**Estrategias probadas** (todas cierran al cierre de la sesión; ejecución a la apertura de la barra siguiente; el stop gana al objetivo dentro de la barra; límite de pérdida diaria −3 %):
- **A. ORB 5 min** (*opening range breakout*, Zarattini y Aziz, 2023): stop en el rango y objetivo 10R, más una variante con stop del 10 % del ATR. Solo con barras de 5 min o menos.
- **B. Zona de ruido** (Zarattini, Aziz y Barbon, 2024): ruptura de una banda de "ruido" intradía con salida dinámica. En 1 h se comprueba cada hora (adaptación).
- **C. Momentum intradía de Gao et al. (2018)**: la primera media hora predice la última. En 1 h usa la barra 09:30–10:30.

Topes de apalancamiento 1×, 2× y 4×. Con un 1 % de riesgo y stops de ~0,1–0,3 % del precio, el tamaño basado en riesgo pide 3–10×, así que **manda el tope**: el riesgo efectivo por operación es stop % × palanca, no el 1 %. Dos escenarios de costes por lado: **conservador** = $0,0035/acción + 1 pb de deslizamiento; **papel** = $0,0035/acción + $0,001/acción. Datos de yfinance ajustados, modo ETF (acciones fraccionales).

**Resultados (todo dentro de muestra, sin walk-forward, parámetros de los artículos; extracto a 1×):**

| Muestra | Estrategia | Costes | Días | Sharpe | CAGR | Caída máx. | Arrastre costes/año | Años para t = 2 |
|---|---|---|---|---|---|---|---|---|
| QQQ 5 min (45 días) | A. ORB 10R | conservador | 45 | −0,40 | −6,4 % | −5,7 % | 5,3 % | 25,2 |
| QQQ 5 min (45 días) | B. Zona de ruido | conservador | 45 | 2,47 | +33,9 % | −2,3 % | 4,6 % | 0,7 |
| QQQ 5 min (45 días) | C. Gao | conservador | 59 | −2,90 | −10,7 % | −4,1 % | 5,3 % | 0,5 |
| SPY 5 min (45 días) | A. ORB 10R | conservador | 45 | 1,71 | +20,4 % | −2,9 % | 5,3 % | 1,4 |
| SPY 5 min (45 días) | A. ORB ATR10 % | conservador | 45 | 1,33 | +14,2 % | −2,0 % | 5,3 % | 2,3 |
| SPY 5 min (45 días) | B. Zona de ruido | conservador | 45 | 2,21 | +23,3 % | −2,0 % | 5,5 % | 0,8 |
| QQQ 1 h (~2,9 años) | B. Zona de ruido | conservador | 715 | 0,41 | +3,2 % | −9,6 % | 3,3 % | 24,3 |
| QQQ 1 h (~2,9 años) | B. Zona de ruido | papel | 715 | 0,77 | +6,4 % | −7,2 % | 0,3 % | 6,8 |
| QQQ 1 h (~2,9 años) | C. Gao | conservador | 729 | −1,75 | −7,3 % | −20,6 % | 5,3 % | 1,3 |
| SPY 1 h (~2,9 años) | B. Zona de ruido | conservador | 715 | −0,66 | −3,9 % | −15,6 % | 3,6 % | 9,3 |
| SPY 1 h (~2,9 años) | B. Zona de ruido | papel | 715 | −0,08 | −0,6 % | −10,1 % | 0,2 % | 628,7 |
| SPY 1 h (~2,9 años) | C. Gao | conservador | 729 | −2,24 | −7,5 % | −20,4 % | 5,3 % | 0,8 |

Cómo leerla:
- **5 min = 60 sesiones (2026-09-03 → 2026-11-27), 45 días operables tras el calentamiento: estadísticamente no significa nada.** Con 0,24 años, solo un |Sharpe| > 4,1 se distinguiría de cero: ningún resultado positivo lo alcanza (solo Gao en SPY lo supera, en negativo: −8,44 conservador, −6,52 papel). Los CAGR anualizados de dos dígitos salen de un trimestre.
- **1 h (2024-01-02 → 2026-11-27, 730 sesiones, ~2,9 años) son proxies**: ORB no se puede probar en 1 h, y B y C son adaptaciones horarias de reglas pensadas para minutos. Con 2,9 años solo un |Sharpe| > 1,2 sería distinguible de cero, y ninguna celda lo supera. Lo mejor es la zona de ruido en QQQ: 0,77 con costes papel y 0,41 con conservador. En SPY la misma regla pierde con ambos costes.
- **Gao pierde en las cuatro muestras** y con ambos costes (p. ej. SPY 1 h papel 1×: Sharpe −0,82).
- **Costes:** con ~315–500 vueltas de capital al año a 1×, el escenario conservador resta ~3–5 puntos al año, frente a 0,2–0,4 del papel. En QQQ 1 h, la diferencia entre "funciona" y "no funciona" es casi entera el supuesto de deslizamiento.
- **Apalancamiento:** multiplica costes y caídas tanto como la ventaja. Zona de ruido QQQ 1 h conservador: a 1×, Sharpe 0,41, caída −9,6 % y arrastre 3,3 %; a 4×, Sharpe 0,42, caída −17,6 % y arrastre 6,6 %. Gao QQQ 1 h conservador: caída −20,6 % a 1× y −61,6 % a 4×, con un arrastre de 21,3 %/año. Si el Sharpe no cambia, la palanca solo amplía el resultado, sea cual sea su signo.
- **Años necesarios para significación:** (2 / Sharpe)². Para la zona de ruido en QQQ 1 h harían falta 6,8 años (papel) o 24,3 años (conservador) con ese mismo Sharpe.

**Qué se corrigió en el motor antes de estas cifras** (commit `cd9053c`): el rango de apertura de 5 min se calcula igual con barras de 1 o 5 min (y ORB se omite con barras mayores); CSV con zona horaria correcta; la apertura de sesión sale del calendario NYSE (se registran las sesiones sin barra de 09:30, aquí 0); dos escenarios de costes explícitos; y el modo futuros solo se activa con un CSV real de MES/MNQ, de modo que los precios del ETF nunca se escalan a un proxy de futuros.

**Conclusión.** **No hay evidencia todavía** de una ventaja intradía. Las únicas cifras llamativas vienen de 45 días; en ~2,9 años de barras horarias nada es significativo y dos de las tres estrategias pierden. La única candidata que merece una prueba seria es la **ruptura de la zona de ruido**, y solo con muchos años de datos de minuto. El apalancamiento multiplica costes y caídas tanto como la ventaja: no convierte una regla sin ventaja demostrada en una rentable.

### 10.4 Qué se debería hacer (plan con puertas de decisión)

1. **Cartera: núcleo indexado / 60-40 + 20–30 % en tendencia L/S como complemento.** El argumento es la reducción de caídas y la protección en crisis (§10.2), no más rentabilidad. Requiere **capital ≥ ~100.000 USD** para micro-futuros. Por debajo, una cartera de tendencia diversificada **no es replicable con contratos enteros** (5 instrumentos con 10.000 USD, 14 con 25.000). En ese caso, lo honesto es un fondo o ETF de tendencia gestionado, o renunciar al complemento, no un sistema propio con unos pocos contratos. Antes de dinero real: repetir el backtest con futuros ajustados por roll (p. ej. Databento) y hacer paper trading de la operativa de rolls y márgenes.
2. **Intradía, por puertas:**
   - **Puerta 1, datos:** descargar SPY y QQQ en 1 min desde 2016 hasta hoy con Alpaca (gratis, feed IEX; `docs/intraday.md`).
   - **Puerta 2, validación:** walk-forward con costes "papel" y "conservador", empezando por la zona de ruido. Se pasa solo si el **Sharpe OOS > 1 tras costes** y es estable entre años y entre SPY y QQQ.
   - **Puerta 3:** **paper trading 3 meses a 1×**, comparando el deslizamiento real con el supuesto.
   - **Solo después**, considerar como máximo **2×**.
3. **Criterios de abandono:** se abandona el intradía si el Sharpe OOS tras costes conservadores es ≤ 1, si depende de un solo año o de un solo ETF, o si el deslizamiento en paper supera el del escenario conservador. Se abandona la tendencia como complemento si, con datos ajustados por roll, deja de mejorar la caída máxima y los años de crisis frente al 60/40, o si el capital es < ~100.000 USD y no hay un vehículo gestionado razonable.

**El objetivo del 50 % anual sigue sin respaldo en ninguna línea.** La tendencia v2 da un CAGR de 4,0 % (4,8 % en la mezcla 70/30), y las cifras intradía de dos dígitos salen de 45 días sin significación estadística.
