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
- **Intradía (ORB, zona de ruido, Gao en SPY/QQQ; Alpaca SIP 5 min, 2016–2026, 2742 sesiones):** en walk-forward OOS 2019–2026 solo pasa la **zona de ruido en QQQ a 1×/2×**, por poco (Sharpe 1,28 con costes papel, 0,76 con conservador; 1,18 con costes MNQ). Falla en SPY; ORB y Gao fallan en ambos. Un revisor independiente estima un **Sharpe realista ≈ 0,6 (0,4–0,8)** y los 10 mejores días aportan ~40 % del resultado.
- **Test preregistrado en 14 mercados (2016–2026):** la misma regla pierde en 11 de los 12 mercados nuevos; solo QQQ y XLK (Nasdaq/tecnología) son claramente positivos. Todas las carteras fallan el criterio (Sharpe ≥ 1,0), Kelly es negativo → apalancamiento 0×. El resultado de QQQ es compatible con selección/pruebas múltiples (§10.5).
- La única cifra cercana al 50 % (mezcla 80 % zona de ruido + 20 % QQQ a 4×, costes papel: CAGR 56,1 %, caída −22,2 %, sin financiación) usa pesos elegidos tras ver los datos y un solo mercado: **no está validada** (§10.3, §10.6).

Recomendación ampliada (§10.6): núcleo pasivo/60-40 con un 20–30 % de tendencia en futuros como protección en crisis (si hay ≥ ~100.000 USD); zona de ruido en MNQ a 1× solo como experimento en paper 6–12 meses con criterios de abandono; ningún apalancamiento sin esa evidencia. **El 50 % anual no lo respalda ninguna configuración validada:** exigiría un Sharpe ≈ 1,0–1,2 sostenido, y lo que sobrevive (Sharpe realista 0,6–0,8) da, como estimación gruesa, ~15–25 %/año con caídas del 25–40 %.

**Cuenta de 5.000 $ (§11, `results/report_small_account.md`).** Con el capital inicial real (5.000 $, `INITIAL_CAPITAL`) los costes fijos por orden dominan. La zona de ruido en CFD de QQQ (comisión verificada 0,005 $/acción, mínimo 1 $/orden) pasa en walk-forward OOS 2019–2026 de Sharpe 1,12 sin mínimos a **0,11 a 1×** y **0,61 a 2×**, con un arrastre de costes de ~9 % del capital al año; ninguna variante activa es viable a 5.000 $ según el criterio del informe (Sharpe ≥ 0,5 y arrastre < ⅓ del bruto). Capital mínimo estimado: ~10.000 $ (intradía 2×) y ~15.000 $ (Lite B1). Recomendación: dinero real solo en pasivo (60/40 o índice global); intradía QQQ CFD en paper para reunir evidencia de ejecución; reconsiderar lo activo con ≥ ~10–15.000 $ y un paper que cuadre con el backtest.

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

**Ejecución real (IBKR UK):** un cliente minorista europeo no puede comprar los ETFs de EE. UU., así que cada proxy se traduce a un UCITS/ETC (`docs/research.md`). Por ejemplo: GLD→SGLN, USO→CRUD, BNO→BRNT, SPY→VUAA, QQQ→CNDX, EZU→SXRT (Xetra), EWG→EXS1 (Xetra), TLT→IDTL, IEF→VDTY. El mapa está marcado **sin verificar** y hay que comprobarlo en la cuenta paper.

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
   - **Intradía:** con 10,9 años de datos de 5 min (§10.3), solo la zona de ruido en QQQ pasa el walk-forward OOS 2019–2026 (1×/2×, por poco); falla en SPY y en el test preregistrado de 14 mercados (§10.5), con Kelly negativo. Siguiente paso: paper trading en **MNQ a 1× durante 6–12 meses como experimento** (coste ≤ 0,6 pb/lado, ejecución < 1 min), sin apalancamiento hasta tener esa evidencia.
   - El objetivo del 50 % anual no lo respalda ninguna configuración validada (§10.6).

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

Los propietarios pidieron (a) mejorar la vía de tendencia **como complemento de cartera** y (b) explorar operativa intradía con apalancamiento alto. Fuentes de todas las cifras de este anexo: `results/report_trend_v2.md`, `results/equity_trend_v2.csv`, `results/report_intraday_{QQQ,SPY}_5m.md`, `results/wf_intraday_{QQQ,SPY}_5m_{papel,conservador}.md` (+ `_equity.csv`), `results/analysis_intraday_QQQ.md`, `results/report_portfolio_mm.md`, `docs/preregistro.md`, `docs/research_intraday.md` y `docs/intraday.md`. Las figuras f y g y la tabla de apalancamiento de la mezcla 80/20 las genera `scripts/make_figures.py`. Son **fuera de muestra** el walk-forward de §10.1, los walk-forward intradía 2019–2026 de §10.3 y, en el sentido de no haberse ajustado nada sobre ellos, los 12 mercados nuevos de §10.5; el resto es dentro de muestra.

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

### 10.3 Intradía con datos reales (Alpaca SIP 5 min, `bot/intraday/`)

**Tasas base (de `docs/research_intraday.md`, SIN VERIFICAR, del conocimiento del modelo).** Menos del 1 % de los day traders minoristas de Taiwán ganó de forma consistente tras comisiones (Barber et al.); en Brasil, el 97 % de quienes operaron ≥300 días en el mini-índice perdió (Chague et al., 2019); el 74–89 % de las cuentas minoristas de CFDs pierde (ESMA/FCA). La prima de la renta variable se gana sobre todo de noche (Lou, Polk y Skouras, 2019): un bot intradía renuncia a ella.

**Estrategias** (todas planas al cierre; ejecución a la apertura de la barra siguiente; el stop gana al objetivo dentro de la barra; límite de pérdida diaria −3 %):
- **A. ORB 5 min** (Zarattini y Aziz, 2023): stop en el rango y objetivo 10R, y una variante con stop del 10 % del ATR.
- **B. Zona de ruido** (Zarattini, Aziz y Barbon, 2024): ruptura de una banda de "ruido" intradía, revisiones cada 30 min, salida por banda/VWAP, objetivo de volatilidad diaria del 2 %.
- **C. Momentum intradía de Gao et al. (2018)**.

Topes de apalancamiento 1×, 2× y 4× (en ORB manda el tope: con stops de ~0,1–0,3 % el tamaño por riesgo pide 3–10×). Costes por lado: **papel** = $0,0035/acción + $0,001/acción; **conservador** = $0,0035/acción + 1 pb. Modo ETF, acciones fraccionales.

**Datos.** Alpaca SIP 5 min, ajustados, **2016-01-04 → 2026-11-27: 2742 sesiones (10,88 años)**, ninguna sesión sin barra de 09:30. Sustituyen a las cifras anteriores de esta sección (45 días de 5 min y ~2,9 años de proxies de 1 h), que quedan obsoletas. Con 10,88 años solo un |Sharpe| > 0,6 se distingue de cero (t ≈ 2, iid).

**Muestra completa 2016–2026 (dentro de muestra, parámetros de los artículos; `results/report_intraday_{QQQ,SPY}_5m.md`). Sharpe (CAGR, caída máx.):**

| Mercado | Estrategia | Papel 1× | Papel 2× | Papel 4× | Conservador 1× | Conservador 2× | Conservador 4× |
|---|---|---|---|---|---|---|---|
| QQQ | A. ORB 10R | 0,64 (5,8 %, −12,7 %) | 0,69 (11,4 %, −21,8 %) | 0,79 (20,1 %, −27,8 %) | 0,14 (0,9 %, −20,5 %) | 0,16 (1,2 %, −36,6 %) | 0,18 (1,2 %, −48,6 %) |
| QQQ | A. ORB ATR10 % | 0,89 (8,1 %, −8,5 %) | 0,90 (15,9 %, −16,4 %) | 0,95 (29,3 %, −30,3 %) | 0,37 (3,0 %, −11,4 %) | 0,37 (5,2 %, −21,9 %) | 0,36 (7,0 %, −38,7 %) |
| QQQ | B. Zona de ruido | **1,47** (12,1 %, −6,9 %) | 1,48 (18,6 %, −12,9 %) | 1,41 (21,5 %, −18,9 %) | 0,94 (7,5 %, −11,2 %) | 0,89 (10,5 %, −21,2 %) | 0,79 (11,2 %, −31,4 %) |
| QQQ | C. Gao | −0,13 (−0,9 %, −28,0 %) | −0,22 (−2,8 %, −50,0 %) | −0,20 (−5,8 %, −74,1 %) | −0,99 (−5,5 %, −47,5 %) | −1,13 (−11,6 %, −75,1 %) | −1,14 (−22,2 %, −94,0 %) |
| SPY | A. ORB 10R | 0,26 (1,6 %, −12,0 %) | 0,30 (3,1 %, −22,4 %) | 0,28 (3,9 %, −37,7 %) | −0,41 (−3,0 %, −34,2 %) | −0,40 (−5,9 %, −57,1 %) | −0,50 (−12,8 %, −83,2 %) |
| SPY | A. ORB ATR10 % | 0,23 (1,2 %, −14,0 %) | 0,27 (2,5 %, −23,6 %) | 0,32 (4,8 %, −36,5 %) | −0,56 (−3,4 %, −37,2 %) | −0,54 (−6,6 %, −60,0 %) | −0,51 (−12,6 %, −83,4 %) |
| SPY | B. Zona de ruido | 0,93 (5,8 %, −10,0 %) | 0,97 (10,4 %, −18,0 %) | 0,89 (12,6 %, −27,7 %) | 0,22 (1,2 %, −16,1 %) | 0,21 (1,7 %, −28,7 %) | 0,07 (−0,0 %, −44,6 %) |
| SPY | C. Gao | −0,31 (−1,6 %, −21,5 %) | −0,32 (−3,4 %, −40,1 %) | −0,39 (−8,1 %, −63,4 %) | −1,32 (−6,3 %, −51,1 %) | −1,33 (−12,4 %, −76,8 %) | −1,48 (−24,3 %, −95,4 %) |

Lectura: el escenario de costes decide casi todo (con ~440–500 vueltas de capital al año a 1×, el conservador resta ~5–6 puntos/año frente a ~0,6–1,0 del papel). Gao pierde en todas las celdas. La palanca no sube el Sharpe: escala CAGR, caídas y costes.

**Walk-forward 2019–2026 (OOS; entrenamiento 3 años naturales → prueba 1 año; 1988 sesiones, 7,89 años; configuración elegida por Sharpe de entrenamiento a 1× con los mismos costes; `results/wf_intraday_{QQQ,SPY}_5m_{papel,conservador}.md`).** Criterio PASS fijado antes de ejecutarlo: Sharpe OOS > 1 con papel **y** > 0,7 con conservador **y** ≥ 6/8 años positivos con ambos.

| Mercado | Estrategia | Palanca | Sharpe papel (± SE) | Sharpe conservador | CAGR papel / cons. (1×) | Caída máx. papel / cons. (1×) | Años positivos papel / cons. (1×) | Veredicto |
|---|---|---|---|---|---|---|---|---|
| QQQ | Zona de ruido | 1× | 1,28 ± 0,48 | 0,76 | 10,1 % / 5,9 % | −6,9 % / −9,1 % | 8/8 / 7/8 | **PASS** |
| QQQ | Zona de ruido | 2× | 1,30 ± 0,48 | 0,74 | (2×) 15,5 % / 8,2 % | (2×) −11,8 % / −15,9 % | (2×) 8/8 / 6/8 | **PASS** |
| QQQ | Zona de ruido | 4× | 1,23 ± 0,47 | 0,69 | (4×) 17,0 % / 8,4 % | (4×) −14,5 % / −15,7 % | (4×) 8/8 / 6/8 | FAIL |
| QQQ | ORB | 1× / 2× / 4× | 0,79 / 0,80 / 0,84 | 0,16 / 0,17 / 0,21 | 7,5 % / 1,0 % | −8,5 % / −12,9 % | 8/8 / 5/8 | FAIL |
| QQQ | Gao | 1× / 2× / 4× | −0,20 / −0,32 / −0,23 | −1,00 / −1,17 / −1,13 | −1,4 % / −6,1 % | −28,0 % / −46,2 % | 2/8 / 1/8 | FAIL |
| SPY | Zona de ruido | 1× / 2× / 4× | 0,91 / 0,90 / 0,92 | 0,25 / 0,20 / 0,19 | 5,7 % / 1,4 % | −8,7 % / −13,9 % | 7/8 / 4/8 | FAIL |
| SPY | ORB | 1× / 2× / 4× | 0,29 / 0,34 / 0,42 | −0,29 / −0,25 / −0,23 | 1,8 % / −2,3 % | −13,7 % / −24,0 % | 5/8 / 4/8 | FAIL |
| SPY | Gao | 1× / 2× / 4× | −0,19 / −0,20 / −0,25 | −1,12 / −1,14 / −1,28 | −1,1 % / −5,8 % | −21,5 % / −42,8 % | 2/8 / 1/8 | FAIL |
| QQQ | Comprar y mantener | 1× | 0,90 ± 0,42 | (sin costes) | 20,8 % | −35,0 % | 7/8 | referencia |
| SPY | Comprar y mantener | 1× | 0,87 ± 0,42 | (sin costes) | 16,2 % | −33,8 % | 7/8 | referencia |

Solo pasa la **zona de ruido en QQQ a 1× y 2×**, y por poco (0,76 y 0,74 con conservador frente al umbral de 0,7; peor año con conservador, 2019: −3,1 % a 1×). La misma regla en SPY, el mercado del artículo original, falla (0,25 con conservador). El criterio de abandono de §10.4 "depende de un solo ETF" se cumple.

**Revisión independiente (sus conclusiones; condiciones operativas en `docs/intraday.md` §7):**
- El walk-forward está limpio (sin fuga del periodo de prueba). Aun así, los parámetros base los publicaron los autores sobre SPY 2007–2024, que solapa el OOS: **no es un OOS totalmente limpio**.
- Resultados con barras de 1 min ≈ resultados con 5 min: con la configuración fija (lookback 14, revisiones cada 30 min) el Sharpe OOS 2019–2026 es 1,43 en ambas resoluciones, con correlación diaria 0,999. No depende de la resolución.
- Coste realista de MNQ (abajo) y latencia de 5 min (decisión al cierre de barra, orden a la apertura de la siguiente) ya incluidos.
- Corregido por el número de configuraciones y estrategias probadas (Sharpe deflactado, suponiendo 12–24 pruebas efectivas), la probabilidad de que el Sharpe verdadero sea positivo es 0,81–0,98 con costes "papel", pero solo 0,25–0,69 con costes conservadores: con SE ≈ 0,48 no se puede descartar que sea en buena parte selección. Estas cifras son la estimación del revisor; no hay script reproducible en el repositorio.
- **Concentración:** los 10 mejores días aportan ~40 % de la suma de rentabilidades diarias de la zona de ruido 1× OOS con costes papel (el revisor da 41 %; con costes conservadores, 68 %; cálculo en `scripts/make_figures.py`).
- **Sharpe realista esperado ≈ 0,6 (rango 0,4–0,8)**, muy por debajo de lo publicado y del 1,28 del backtest.

**Costes MNQ (OOS 2019–2026, `results/analysis_intraday_QQQ.md`).** Micro-futuro MNQ simulado sobre QQQ con NQ ≈ 41 × QQQ y comisión $0,62/contrato/lado (ambos **SIN VERIFICAR**); no se modelan roll, base NQ–QQQ, margen, FX ni impuestos. *micro* = $0,62 + 1 tick ($1,12/contrato/lado, de 1,24 pb en 2016 a 0,22 pb en 2026 según el precio de QQQ); *micro_2tick* = $0,62 + 2 ticks.

| Costes | Palanca | CAGR | Vol | Sharpe ± SE | Caída máx. | Peor año | Años positivos | Arrastre/año |
|---|---|---|---|---|---|---|---|---|
| micro | 1× | 9,1 % | 7,6 % | 1,18 ± 0,46 | −7,4 % | +0,6 % (2019) | 8/8 | 1,6 % |
| micro | 2× | 13,6 % | 11,3 % | 1,18 ± 0,46 | −12,6 % | −0,2 % (2019) | 7/8 | 2,6 % |
| micro | 4× | 14,7 % | 13,2 % | 1,10 ± 0,45 | −15,4 % | +0,5 % (2019) | 8/8 | 3,1 % |
| micro_2tick | 1× | 8,0 % | 7,6 % | 1,06 ± 0,44 | −7,7 % | −2,9 % (2019) | 7/8 | 2,1 % |
| micro_2tick | 2× | 11,8 % | 11,3 % | 1,04 ± 0,44 | −13,2 % | −6,4 % (2019) | 7/8 | 3,4 % |
| micro_2tick | 4× | 12,1 % | 13,2 % | 0,93 ± 0,43 | −15,9 % | −10,1 % (2019) | 7/8 | 4,0 % |

Un tick más de deslizamiento por lado quita ~0,1 de Sharpe; 4× apenas añade sobre 2×.

**Contratos enteros (micro, OOS 2019–2026).** Un MNQ representaba ~14.555 USD de nocional en 2019 y ~55.324 USD en 2026, así que con poco capital no se puede seguir el tamaño objetivo:

| Cuenta | Palanca | CAGR | Sharpe ± SE | Caída máx. | % días OOS con operación |
|---|---|---|---|---|---|
| 10.000 USD | 1× | 0,0 % | 0,00 | 0,0 % | 0 % |
| 10.000 USD | 2× | 0,7 % | 0,26 ± 0,36 | −4,1 % | 7 % |
| 25.000 USD | 1× | 5,5 % | 1,03 ± 0,44 | −3,9 % | 40 % |
| 25.000 USD | 2× | 10,0 % | 1,10 ± 0,45 | −10,6 % | 54 % |
| 50.000 USD | 1× | 6,6 % | 1,08 ± 0,45 | −8,0 % | 55 % |
| 50.000 USD | 2× | 12,3 % | 1,19 ± 0,46 | −11,1 % | 55 % |
| 100.000 USD | 1× | 8,0 % | 1,18 ± 0,46 | −6,6 % | 55 % |
| 100.000 USD | 2× | 12,8 % | 1,17 ± 0,46 | −12,2 % | 55 % |
| fraccional (ref.) | 1× | 9,1 % | 1,18 ± 0,46 | −7,4 % | 55 % |

Con 10.000 USD no se puede operar; con 25.000 se pierde ~1/3 de la rentabilidad; con 50.000–100.000 se replica el resultado fraccional. Al precio actual hace falta ≥ ~50.000 USD para 1 contrato a 1×.

**Mezcla 80 % zona de ruido + 20 % QQQ (OOS 2019–2026, rebalanceo diario, sin costes de rebalanceo).** Correlación diaria con QQQ −0,05. Con costes micro: CAGR 11,9 %, vol 7,6 %, **Sharpe 1,52 ± 0,52**, caída máx. **−6,0 %**, peor año +4,8 % (2022), 8/8 años positivos (`analysis_intraday_QQQ.md`). Las diferencias entre 70/30, 80/20 y 50/50 no son estadísticamente distinguibles (SE ~0,5). **Los pesos 80/20 se eligieron después de ver los datos.**

Apalancamiento de esa mezcla, calculado por `scripts/make_figures.py` desde `wf_intraday_QQQ_5m_{papel,conservador}_equity.csv`: rentabilidad diaria = 0,8 × zona de ruido 1× + 0,2 × QQQ cierre-cierre, multiplicada por L, **sin coste de financiación** (la pata QQQ apalancada sí lo tendría en la realidad). 2026 (parcial) cuenta como año. El Sharpe aquí es el aritmético diario anualizado y con costes papel (1,60) sale algo por encima del 1,52 de la versión micro.

| Costes | L | CAGR | Vol | Sharpe | Caída máx. | Peor año | Años ≥ 50 % | Kill switch −25 % |
|---|---|---|---|---|---|---|---|---|
| papel | 1 | 12,8 % | 7,7 % | 1,60 | −5,6 % | +5,7 % (2022) | 0/8 | no |
| papel | 2 | 26,4 % | 15,4 % | 1,60 | −11,2 % | +10,7 % (2022) | 0/8 | no |
| papel | 3 | 40,9 % | 23,1 % | 1,60 | −16,8 % | +14,8 % (2022) | 2/8 | no |
| papel | 4 | 56,1 % | 30,8 % | 1,60 | −22,2 % | +18,0 % (2022) | 4/8 | no |
| papel | 5 | 72,1 % | 38,5 % | 1,60 | −27,5 % | +20,2 % (2022) | 6/8 | salta 2020-03-20 |
| conservador | 1 | 9,3 % | 7,8 % | 1,18 | −7,1 % | +3,0 % (2022) | 0/8 | no |
| conservador | 2 | 18,7 % | 15,6 % | 1,18 | −13,9 % | +5,0 % (2022) | 0/8 | no |
| conservador | 3 | 28,2 % | 23,4 % | 1,18 | −20,3 % | +6,1 % (2022) | 1/8 | no |
| conservador | 4 | 37,7 % | 31,2 % | 1,18 | −26,4 % | +6,2 % (2022) | 2/8 | salta 2022-10-11 |
| conservador | 5 | 47,1 % | 39,0 % | 1,18 | −32,1 % | +5,3 % (2022) | 3/8 | salta 2020-03-20 |

Es la única tabla del proyecto en la que aparece un ~50 % anual (papel, 4×). Pero: (1) los pesos se eligieron viendo los datos; (2) la pata intradía es la zona de ruido en QQQ, cuyo Sharpe de backtest duplica el realista según el revisor; (3) con costes conservadores el 4× da 37,7 % y salta el kill switch; (4) el test preregistrado de §10.5 indica que el resultado de QQQ no se generaliza. **No es una configuración validada.**

**Conclusión de §10.3.** Con 10,9 años de datos reales, la zona de ruido en QQQ es la única regla intradía que pasa el walk-forward (por poco y solo a 1× y 2×). ORB y Gao fallan; en SPY no pasa nada. La evidencia es de un solo mercado, con un Sharpe realista ≈ 0,6.

### 10.4 Qué se debería hacer (plan con puertas de decisión)

1. **Cartera: núcleo indexado / 60-40 + 20–30 % en tendencia L/S como complemento.** El argumento es la reducción de caídas y la protección en crisis (§10.2), no más rentabilidad. Requiere **capital ≥ ~100.000 USD** para micro-futuros; por debajo, la cartera de tendencia **no es replicable con contratos enteros** (5 instrumentos con 10.000 USD, 14 con 25.000) y lo honesto es un fondo o ETF de tendencia gestionado, o renunciar al complemento. Antes de dinero real: backtest con futuros ajustados por roll (p. ej. Databento) y paper trading de rolls y márgenes.
2. **Intradía: estado de las puertas.**
   - **Puerta 1, datos:** hecha (Alpaca SIP 5 min, 2016–2026, 2742 sesiones; §10.3).
   - **Puerta 2, validación:** pasada **solo** por la zona de ruido en QQQ a 1×/2×, y por poco; falla en SPY, y el test preregistrado multi-mercado (§10.5) falla el criterio 6 con Kelly negativo. Se cumple uno de los criterios de abandono fijados antes ("depende de un solo ETF").
   - **Puerta 3, como experimento y no como validación:** paper trading de la zona de ruido en **MNQ a 1×** durante 6–12 meses, con las condiciones del revisor (coste all-in ≤ 0,6 pb/lado, ejecución < 1 min, solo 1×). Sharpe esperado ≈ 0,6 (0,4–0,8).
   - **Sin apalancamiento > 1×** mientras no haya esa evidencia de paper.
3. **Criterios de abandono:** se abandona el intradía si en paper el coste supera 0,6 pb/lado o la ejecución se retrasa sistemáticamente, o si un análisis posterior con datos nuevos (2027 en adelante) no reproduce un Sharpe > 0 en QQQ. Se abandona la tendencia como complemento si, con datos ajustados por roll, deja de mejorar la caída máxima y los años de crisis frente al 60/40, o si el capital es < ~100.000 USD y no hay vehículo gestionado razonable.

**El objetivo del 50 % anual sigue sin respaldo en ninguna configuración validada** (§10.6).

### 10.5 Test preregistrado multi-mercado (`docs/preregistro.md`, `results/report_portfolio_mm.md`)

Para saber si la zona de ruido es una ventaja general o una casualidad de QQQ, se escribió y commiteó un **preregistro antes de ver ningún dato de los mercados nuevos**:
1. Zona de ruido tal cual (lookback 14, revisiones cada 30 min desde las 10:00, trailing banda/VWAP, plana al cierre, 2 % de vol diaria, tope 1×), **sin ajuste por mercado**.
2. 12 mercados nunca examinados (IWM, DIA, GLD, SLV, TLT, IEF, USO, XLE, EEM, EFA, XLF, XLK), 5 min Alpaca SIP desde 2016-01-04; QQQ y SPY se informan aparte porque ya se habían mirado.
3. Costes: 1 tick + $0,62 por lado del micro-futuro equivalente (1 pb si no hay micro), con estrés ×2. Tabla de costes **SIN VERIFICAR**.
4. Cartera de igual riesgo (vol de los 60 días previos) + sleeve de tendencia v2 a igual riesgo.
5. Periodos 2016–2026 y 2021–2026.
6. **Éxito: Sharpe de cartera ≥ 1,0 con costes ×1 y ≥ 0,8 con ×2, en ambos periodos.**
7. Kelly y medio Kelly a partir de la media y la varianza; kill switch −25 %.

**Por mercado, 2016–2026, costes ×1 (muestra completa; para los 12 nuevos es fuera de muestra en el sentido de que no se ajustó nada sobre ellos):**

| Mercado | Sharpe ± SE | CAGR | Caída máx. | Años positivos | Sharpe ×2 |
|---|---|---|---|---|---|
| QQQ (ya visto) | **1,25 ± 0,41** | 10,2 % | −10,9 % | 10/11 | 0,91 |
| XLK | **0,72 ± 0,34** | 5,8 % | −11,4 % | 8/11 | 0,19 |
| SPY (ya visto) | 0,18 ± 0,31 | 1,0 % | −21,6 % | 6/11 | −0,65 |
| EFA | 0,02 ± 0,30 | −0,0 % | −11,1 % | 8/11 | −0,84 |
| DIA | −0,46 ± 0,32 | −2,9 % | −31,7 % | 3/11 | −1,09 |
| GLD | −0,50 ± 0,32 | −2,6 % | −33,2 % | 4/11 | −1,28 |
| EEM | −0,58 ± 0,33 | −3,2 % | −36,8 % | 4/11 | −1,35 |
| XLE | −0,70 ± 0,34 | −6,2 % | −51,0 % | 2/11 | −1,23 |
| XLF | −0,70 ± 0,34 | −5,1 % | −46,6 % | 2/11 | −1,35 |
| IWM | −0,83 ± 0,35 | −7,0 % | −59,7 % | 1/11 | −1,65 |
| SLV | −1,06 ± 0,38 | −8,9 % | −67,1 % | 2/11 | −2,25 |
| USO | −1,14 ± 0,39 | −11,4 % | −77,6 % | 2/11 | −2,28 |
| TLT | −2,31 ± 0,58 | −10,6 % | −70,3 % | 0/11 | −4,56 |
| IEF | −2,93 ± 0,70 | −6,3 % | −50,4 % | 0/11 | −5,76 |

En 2021–2026 el patrón se repite: QQQ 1,46, XLK 0,90, SPY 0,69 y los otros 11 entre −0,02 y −2,62.

![Figura g: Sharpe por mercado, test preregistrado](img/g_multimarket.png)

**Carteras (igual riesgo, rebalanceo diario):**

| Cartera | 2016–26 ×1 | 2016–26 ×2 | 2021–26 ×1 | 2021–26 ×2 | CAGR 2016–26 ×1 | Caída máx. 2016–26 ×1 | Criterio 6 |
|---|---|---|---|---|---|---|---|
| Bloque intradía (14) | −1,32 | −3,36 | −1,15 | −2,99 | −3,6 % | −34,9 % | **FAIL** |
| Bloque intradía (solo nuevos) | −1,89 | −4,21 | −1,83 | −3,99 | −4,7 % | −42,2 % | **FAIL** |
| Intradía (14) + tendencia v2 | −0,69 | −2,17 | −0,75 | −2,11 | −2,3 % | −27,0 % | **FAIL** |
| Intradía (nuevos) + tendencia v2 | −1,09 | −2,76 | −1,24 | −2,83 | −3,4 % | −34,9 % | **FAIL** |
| Tendencia v2 sola | 0,26 | 0,26 | 0,16 | 0,16 | 3,4 % | −45,4 % | **FAIL** |

Correlación media entre mercados intradía 0,19; entre el bloque intradía y la tendencia v2, −0,09. Diversificar no ayuda cuando las piezas tienen Sharpe negativo. **La fracción de Kelly f = μ/σ² es negativa** en todas las carteras (p. ej. intradía (14) + tendencia v2, 2016–2026: −20,7×), así que **el apalancamiento coherente con Kelly es 0×**. Apalancar solo acelera las pérdidas: con L ≥ 2 salta el kill switch del −25 % en todas las carteras y periodos, y ningún año llega al 50 %.

**Interpretación.**
- La ventaja **no es general**. Solo los dos mercados Nasdaq/tecnología (QQQ y XLK, muy parecidos entre sí) son claramente positivos; de los 12 nuevos, 11 pierden o quedan en cero tras costes.
- Solo 1 de 14 mercados (QQQ) supera Sharpe 1, y es justo el mercado sobre el que se desarrolló el método en este proyecto. Con 14 intentos y SE ~0,4, un único Sharpe ~1,2 es compatible con **selección y pruebas múltiples**.
- Por tanto, la vía "mezcla 80/20 a 4× ≈ 50 %" de §10.3 **descansa en una sola familia de mercados y NO está validada**. Según el preregistro, no se ajusta nada tras ver este resultado.

### 10.6 Veredicto sobre el 50 %

**Aritmética.** Con una estrategia de Sharpe SR (sin coste de financiación) apalancada a una fracción f de Kelly, el crecimiento logarítmico es aproximadamente

  g(f) ≈ (f − f²/2) · SR²,  con volatilidad = f · SR

- Kelly completo (f = 1): g ≈ SR²/2, vol = SR.
- Medio Kelly (f = ½): g ≈ 3/8 · SR², vol = SR/2.
- Cuarto de Kelly (f = ¼): g ≈ 7/32 · SR², vol = SR/4.

Un 50 % anual es g = ln 1,5 ≈ 0,405. Eso exige **SR ≈ 0,90 a Kelly completo** (con caídas del 50 % o más, inaceptable en la práctica) o **SR ≈ 1,04 a medio Kelly**. Con margen para errores de estimación y costes reales, hace falta un **SR ≈ 1,0–1,2 sostenido** fuera de muestra. Ninguna configuración validada se acerca: la tendencia v2 tiene 0,30 (dentro de muestra) y la cartera preregistrada es negativa.

**Lo que sobrevive.** La zona de ruido en el Nasdaq (QQQ/MNQ), con un Sharpe realista de 0,6–0,8 (no el 1,28 del backtest). Estimación gruesa con las fórmulas anteriores, suponiendo iid, SR estable (no demostrado) y ningún error de estimación:

| SR | f | g (log) | Rentabilidad simple ≈ e^g − 1 | Vol anual |
|---|---|---|---|---|
| 0,6 | ½ Kelly | 0,135 | ~14 % | 30 % |
| 0,8 | ½ Kelly | 0,240 | ~27 % | 40 % |
| 0,6 | ¼ Kelly | 0,079 | ~8 % | 15 % |
| 0,8 | ¼ Kelly | 0,140 | ~15 % | 20 % |

Es decir, en el mejor caso razonable un **~15–25 %/año** como orden de magnitud, con **caídas del 25–40 %** (y más a medio Kelly con 30–40 % de volatilidad). No es un backtest sino una aproximación a partir de SR², y depende de un solo mercado que el test preregistrado no ha confirmado.

**Recomendación.**
1. **Núcleo pasivo** (indexado / 60-40) **+ 20–30 % en un sleeve de tendencia en futuros** como protección en crisis (§10.2), no como motor de rentabilidad. Requiere ≥ ~100.000 USD o un vehículo gestionado.
2. **Zona de ruido en MNQ a 1×, paper trading 6–12 meses, como experimento**, con criterios de abandono fijados de antemano (`docs/intraday.md` §7): coste all-in > 0,6 pb/lado (media de 20 sesiones), órdenes ejecutadas más de 1 min después del chequeo, o cualquier apalancamiento > 1×. El paper prueba la ejecución, no la ventaja: un año no tiene poder estadístico para confirmarla.
3. **Sin apalancamiento** (ni intradía > 1× ni mezcla apalancada) antes de tener esa evidencia de paper.
4. **El objetivo del 50 % anual no lo respalda ninguna configuración validada.** La única cifra cercana (mezcla 80/20 a 4× con costes papel) depende de pesos elegidos a posteriori y de un único mercado cuyo resultado no se generaliza.

---

## 11. Cuenta de 5.000 $

Fuente: `results/report_small_account.md` (método en `bot/small_account.py`): las estrategias se ejecutan con los motores sin cambios y sus operaciones se reproducen sobre una cuenta que capitaliza, con acciones enteras y comisión mínima por orden.

### 11.1 Fricciones

- **CFD de QQQ en IBKR UK — verificado** (web oficial, 2026-11-29; `docs/research_intraday.md`): 0,005 $/acción, **mínimo 1,00 $ por orden**, tasas incluidas. A 5.000 $ siempre se paga el mínimo (2× ≈ 19–20 acciones). Escenario A1 = 0,005 $/acción mín. 1 $; A2 = 0,01 $/acción mín. 1 $ (dan el mismo resultado porque manda el mínimo). Deslizamiento supuesto: 0,01 $/acción/lado.
- **ETFs en LSE, plan escalonado — sin verificar:** ~0,05 %, mínimo ~1 £ por orden (B1 = máx(1,3 $; 0,05 %)); plan fijo ~3 £ (B2 = 3,8 $ fijos). Spread de 5 pb por lado mantenido.
- Avisos de IBKR: el 58,9 % de las cuentas minoristas pierden dinero con CFDs; tope FCA 5:1 en CFDs de acciones/ETF (margen exacto sin verificar).

### 11.2 ¿Qué funciona con 5.000 $?

| Opción | Periodo | CAGR | Sharpe ± SE | Caída máx. | Arrastre de costes/año | Viable a 5.000 $ |
|---|---|---|---|---|---|---|
| Zona de ruido CFD QQQ 1× (A1) | OOS 2019–26 | +0,6 % | 0,11 ± 0,36 | −13,5 % | 9,1 % | no |
| Zona de ruido CFD QQQ 2× (A1) | OOS 2019–26 | +6,4 % | 0,61 ± 0,39 | −15,9 % | 8,7 % | no |
| Zona de ruido CFD QQQ 3× (A1) | OOS 2019–26 | +7,7 % | 0,64 ± 0,39 | −16,7 % | 8,7 % | no |
| Lite B1 (mín. ~1 £) | 2019–26 | +8,1 % | 0,70 ± 0,40 | −17,7 % | 3,4 % | sí* |
| Lite B2 (3,8 $ fijos) | 2019–26 | +4,0 % | 0,33 ± 0,37 | −30,7 % | 10,3 % | no |
| SPY comprado una vez | 2019–26 | +16,0 % | 0,87 ± 0,42 | −33,3 % | ≈ 0 % | sí (referencia) |
| 60/40 SPY/IEF, rebalanceo anual | 2019–26 | +10,0 % | 0,93 ± 0,43 | −20,1 % | ≈ 0 % | sí (referencia) |

\* En 2016–2026, Lite B1 da CAGR +3,7 %, Sharpe 0,36 y caída −27,5 % (toca el kill switch del −25 %); el barrido de capital lo declara no viable a 5.000 $ (mínimo 15.000 $). La fila 2019–26 es la más favorable.

Referencia sin mínimos (acciones fraccionarias, 0,005 $/acción): la zona de ruido a 1× da +8,7 % y Sharpe 1,12; a 2×, +13,1 % y 1,12. En muestra completa, 2× A1 llega a −27,4 % de caída (un episodio de kill switch) y 3× A1 a −32,3 %.

### 11.3 Por qué: el arrastre de costes

La zona de ruido opera casi cada sesión: entrada y salida, cada una con su mínimo de 1 $. Ese coste es **fijo**, no proporcional al capital, y junto al deslizamiento supone **≈ 9 % del capital al año** a 5.000 $ (9,1 % a 1×; 8,7 % a 2×) frente a un rendimiento bruto de +10,0 % (1×) o +15,6 % (2×). A 1× el coste se come casi todo el bruto. Con acciones fraccionarias sin mínimo el arrastre baja a 1,8 % (1×). El arrastre cae con el capital: a 1×, 4,5 % con 10.000 $ y 3,3 % con 15.000 $.

### 11.4 Capital mínimo

Criterio del informe: Sharpe ≥ 0,5 y arrastre < ⅓ del bruto, barriendo 2.500 / 5.000 / 10.000 / 15.000 / 25.000 / 50.000 $.

| Estrategia | Capital mínimo viable |
|---|---|
| Zona de ruido CFD 1× (A1) | 15.000 $ |
| Zona de ruido CFD 2× (A1) | **10.000 $** (Sharpe 0,95, arrastre 4,9 %) |
| Zona de ruido CFD 3× (A1) | 10.000 $ |
| Lite B1 | **15.000 $** (Sharpe 0,52, arrastre 1,8 %) |

Por debajo de 2.500 $ todo pierde dinero (p. ej. 1× A1: −16,8 %/año, arrastre 26,1 %).

### 11.5 Recomendación para 5.000 $

1. **Dinero real: pasivo** (60/40 o un índice global), con muy pocas órdenes al año. En el backtest el 60/40 pagó 17,05 $ de comisiones en total en 2019–2026.
2. **Intradía QQQ CFD solo en paper** (`INTRADAY_INSTRUMENT=QQQ_CFD`, `INTRADAY_ENABLED=yes`; `docs/intraday.md` §8), para reunir evidencia de ejecución: comisión real frente a la esperada, deslizamiento y coste all-in por lado.
3. **Reconsiderar estrategias activas** cuando el capital llegue a ~10.000–15.000 $ **y** la evidencia del paper cuadre con el backtest. Las cifras de esta sección no cambian el veredicto de §10.6: el 50 % anual no lo respalda ninguna configuración validada.
4. Infraestructura: a 5.000 $ el servidor en AWS (~34–43 $/mes) añade 8–10 % del capital al año; ver `docs/costes.md` §7.

