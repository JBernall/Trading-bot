# Bot de trading — investigación y plan de acción

Fecha: 2026-11-28. Insumos: documento *Strategia Modello di training — Mark 3*, diagrama de arquitectura multi-agente (TradingAgents) e investigación web (fuentes al final).

> Esto es un plan de ingeniería y un resumen de evidencia pública, no asesoramiento financiero personalizado. Las cifras marcadas con (†) vienen de conocimiento general y no las verifiqué en esta sesión: confirmarlas con el broker antes de decidir.

## 1. Conclusiones en corto

1. **El 50 % anual no es un objetivo de diseño realista; es una hipótesis a testear.** Los mejores fondos profesionales de trend-following (la misma familia que Mark 3) rinden de media un dígito anual con caídas del 20 %. Llegar al 50 % exige apalancamiento ×3–×5 sobre una estrategia buena, y eso implica aceptar caídas del 40–60 % en algún momento.
2. **El núcleo debe ser Mark 3 (reglas deterministas), no la arquitectura de agentes LLM de la imagen.** Mark 3 exige "cero valoraciones subjetivas"; un debate Bullish/Bearish entre LLMs es exactamente lo contrario, no es backtesteable de forma fiable y la evidencia con dinero real es mala (31 de 38 cuentas perdieron).
3. **Oro + petróleo solos no bastan.** Trend-following gana por diversificación entre 30–40 mercados poco correlacionados. Mark 3 ya lo pide (Regla 1). Oro y petróleo entran en el universo, no lo definen.
4. **Restricciones regulatorias UE rompen parte del documento**: la escalera de apalancamiento "hasta ×30" solo existe para divisas principales. Oro ×20, otras materias primas ×10, acciones ×5, cripto ×2.
5. **Camino recomendado**: backtester propio en Python sobre barras diarias → walk-forward → paper trading en Interactive Brokers ≥3 meses → dinero real pequeño. Cada fase tiene criterio de paso/no-paso.

## 2. Reality check del objetivo de 50 %

| Referencia | Dato |
|---|---|
| SG Trend Index (10 mayores fondos trend-following) | 2022 **+27 %**, 2023 **−4 %**, 2024 **+2,7 %**, 2025 **+2,4 %** |
| Peor racha reciente | **−21,8 %** de caída hasta mayo 2025 (tercera más profunda desde 1999) |
| Mejor racha reciente | **+24,4 %** en 12 meses a abril 2026 |
| Alpha Arena (LLMs operando con dinero real, 2025) | **31 de 38 cuentas perdieron**; ganador temporada 1 +20 %, GPT-5 −63 %; 43 k$ en comisiones sobre 380 k$ |

Aritmética orientativa: una estrategia con ratio de Sharpe 1 (ya excelente fuera de muestra) y volatilidad del 15 % rinde ~15 % anual. Para 50 % hay que apalancar ~×3,3 → volatilidad ~50 % → una caída del 50 % pasa a ser un evento esperable, no un accidente.

Implicación práctica: definir **ahora** la caída máxima tolerable. Ese número fija el apalancamiento, y el apalancamiento fija el rendimiento alcanzable. No al revés.

Ejemplo de 2026 de por qué importa: según fuentes de mercado, el oro cayó ~37 % desde su máximo de enero 2026 y el WTI bajó ~19 % en el último mes (aunque sigue +42 % interanual). Hay fluctuación de sobra; el problema nunca es la falta de movimiento sino estar en el lado correcto con tamaño que sobreviva al error.

## 3. Revisión del documento Mark 3

Base sólida: desplazamiento de ventana (sin look-ahead), walk-forward, supuestos pesimistas en barras diarias (stop gana a take-profit), costes incluidos, filtros de cartera. Es más riguroso que la media. Problemas a resolver antes de programar:

| # | Problema | Dónde | Propuesta |
|---|---|---|---|
| 1 | **Apalancamiento ×30 no disponible** para minoristas UE salvo FX principales | Rendimiento §2 | Escalera por clase de activo: FX ×30, oro/índices ×20, materias primas ×10, acciones ×5, cripto ×2 |
| 2 | **Coste de financiación de CFDs apalancados en multiday.** Típicamente tipo de referencia + ~2,5–3 % anual sobre el nocional (†). A ×10 mantenido, eso es del orden de 60–70 % anual sobre el margen | Costes §3 | Modelarlo desde el día 1 en el backtest; comparar contra micro-futuros (sin financiación diaria) |
| 3 | **Riesgo por operación muy alto.** Fórmula: exposición 10 % / ATR 0,7 % → ×10. Con stop a 1,5×ATR la pérdida por stop es ~10,5 % del capital asignado. Tres stops correlacionados = −30 % | Sizing §5–6 | Fijar riesgo por operación como % del capital **total** (0,5–1 %) y derivar tamaño de ahí |
| 4 | **Relación beneficio/riesgo 1:1** en el primer tramo (stop y TP1 a la misma distancia k×ATR), y luego stop a break-even | Stops §4 | Exige >50 % de aciertos tras costes. Verificar en backtest; probar TP1 más lejano o solo trailing |
| 5 | **Demasiados parámetros** (~30+: umbrales, ventanas de entrada y salida separadas, variantes) frente a pocas operaciones | Todo | Contar grados de libertad; exigir ≥200 operaciones fuera de muestra; empezar con el mínimo de filtros y añadir solo los que mejoren fuera de muestra |
| 6 | Hueco en Fcorr: correlación entre **0,30 y 0,40 no está definida** | Sizing §4 | Cerrar el tramo (p. ej. <0,40 → +0,33) |
| 7 | Errata: "ATR% 15 % (0,0015)". El ejemplo numérico (99 → stop 96,78) corresponde a **1,5 % (0,015)** | Stops §4 | Corregir |
| 8 | Modo agresivo: "peso proporcional a Ck" y luego "repesado por Ck" y "residuo redistribuido" son tres reglas que no cuadran entre sí | Sizing §4 B | Elegir una: peso = Ck / ΣCk, sin segundo escalado |
| 9 | Filtro ATR% < 3 % excluye casi siempre cripto y a menudo petróleo y gas | Rendimiento §2 | Umbral por clase de activo, o aceptarlo conscientemente |
| 10 | Solo largos en multiday | Estrategia | Correcto para empezar. En años como este el sistema estará mucho tiempo en liquidez: asumirlo |

## 4. Sobre la arquitectura multi-agente de la imagen

El diagrama es el de *TradingAgents* (Tauric Research, arXiv 2412.20138). Estado comprobado hoy en GitHub: licencia Apache-2.0, ~124 k estrellas, versión v1.0.1 (25-nov-2026). El README actual lo describe como un **agente de investigación financiera** (informes con fuentes, agentes de renta variable, macro, quant y riesgo), no como un bot que ejecuta órdenes.

Por qué no usarlo como motor de decisión:

- **No se puede backtestear honestamente.** El modelo ya "ha leído" el pasado en su entrenamiento; cualquier backtest tiene fuga de información. Y no es determinista: misma entrada, distinta salida.
- **Evidencia con dinero real negativa** (Alpha Arena, tabla arriba). Más libertad y más apalancamiento → peores resultados.
- **Contradice el principio 2 de Mark 3** (cero valoraciones subjetivas).
- Coste y latencia por decisión, sin ventaja demostrada.

Dónde sí aporta un LLM (Fase 5, opcional): **veto por evento** (no abrir posición antes de resultados, reunión de banco central u OPEP), y **parte diario** en lenguaje natural de lo que hizo el bot y por qué. Ambos son aditivos y medibles: se comparan contra el sistema sin ellos.

## 5. Universo de activos

Objetivo: 30–40 instrumentos líquidos y poco correlacionados, con ADTV > 5 M (Regla 6).

| Clase | Candidatos |
|---|---|
| Metales | Oro, plata, cobre, platino |
| Energía | WTI, Brent, gas natural |
| Índices | S&P 500, Nasdaq 100, Euro Stoxx 50, DAX, Nikkei, emergentes |
| Sectores | Energía, tecnología, financiero, salud, mineras de oro |
| Renta fija | Bonos EE. UU. 10 años, Bund |
| Divisas | EUR/USD, USD/JPY, GBP/USD |
| Cripto | BTC, ETH (con límite ×2) |

Vehículo, por orden de preferencia para un minorista europeo:

1. **Micro-futuros** (CME: MGC oro, MCL crudo, MES, MNQ…): apalancamiento implícito, sin financiación diaria, coste bajo. Requieren gestionar el rollover.
2. **ETC/ETF UCITS** sin apalancar: lo más simple para la fase sin palanca. Los ETF de EE. UU. (GLD, USO) no suelen estar disponibles para minoristas UE por la normativa PRIIPs (†). Ojo: los ETC de petróleo pierden por contango en el rollover.
3. **CFDs**: lo más cómodo y lo más caro en multiday. Solo si los futuros no encajan por tamaño de cuenta.

Evitar ETP apalancados diarios (×3) para mantener varios días: se degradan por el rebalanceo diario.

## 6. Broker y stack técnico

**Broker: Interactive Brokers** (recomendado). Mayor cobertura de mercados, cuenta paper gratuita, micro-futuros + ETC UCITS + CFDs en una sola API. Contra: requiere IB Gateway en ejecución y la API es más áspera. Alternativas: Saxo OpenAPI (multi-activo), IG o Capital.com (CFDs con REST sencillo), Alpaca (API muy simple, pero su entidad europea está orientada a empresas y cubre sobre todo acciones y cripto).

**Stack mínimo:**

| Pieza | Elección | Por qué |
|---|---|---|
| Lenguaje | Python + pandas | Estándar; todo el ecosistema está aquí |
| Backtester | **Bucle propio sobre barras diarias** (unos cientos de líneas) | Las reglas de Mark 3 (filtros de cartera, salida parcial 50 %, orden pesimista intradía, descuento overnight) son demasiado específicas; forzarlas en un framework cuesta más que escribirlas. Backtrader está sin mantenimiento desde 2023 |
| Datos | yfinance para prototipo → histórico de IBKR o EODHD para validar | Gratis primero; pagar solo cuando el prototipo lo merezca |
| Ejecución | `ib_async` contra IB Gateway | Mismo módulo de señales que el backtest |
| Estado | SQLite | Un fichero; posiciones, órdenes, registro de decisiones |
| Planificación | cron, una ejecución diaria tras el cierre | Multiday no necesita servicio permanente |
| Alertas | Bot de Telegram | Fills, errores, kill switch |
| Panel | Streamlit, en Fase 3 | No antes de tener algo que mirar |

Descartado por ahora: NautilusTrader/LEAN (solo compensan si se pasa a intradía), base de datos de series temporales, microservicios, capa LLM.

Regla de oro de diseño: **una sola función `señales(datos, parámetros)`** usada idéntica por backtest, paper y real. La divergencia entre backtest y producción es la causa más común de fracaso.

## 7. Plan por fases

| Fase | Duración | Entregable | Criterio para pasar |
|---|---|---|---|
| **0. Decisiones** | 1 semana | Capital, caída máxima tolerable, broker, universo cerrado, tabla de Mark 3 corregida (§3) | Todo decidido por escrito |
| **1. Backtester** | 2–3 semanas | Descarga de datos, indicadores (EMA, ADX, CMF, RSI, ATR%), Mark 3 completo sin apalancar, costes, tests | Reproduce a mano 5 operaciones de ejemplo; supera o iguala fuera de muestra a dos referencias: comprar-y-mantener y un momentum simple de 12 meses |
| **2. Validación** | 2 semanas | Walk-forward, sensibilidad de parámetros (±20 %), Monte Carlo sobre el orden de operaciones, estrés con costes ×2 | Fuera de muestra: Sharpe ≥ 0,8, ≥200 operaciones, resultado estable al perturbar parámetros. Si no pasa → simplificar reglas, no añadir |
| **3. Paper trading** | ≥3 meses | Bot diario en cuenta paper de IBKR, alertas, panel | Desviación pequeña y explicable frente al backtest del mismo periodo; cero errores operativos en el último mes |
| **4. Real pequeño** | ≥3 meses | Capital que se pueda perder entero, sin apalancar o ×1–2 | Comportamiento dentro del rango del backtest. Solo entonces subir apalancamiento por escalones |
| **5. Extensiones** | Después | Veto LLM por eventos, intradía horario, cortos | Cada una se mide contra el sistema sin ella |

Si la Fase 1 muestra que Mark 3 no bate a un momentum simple, esa es la respuesta más valiosa del proyecto y llega en un mes, sin arriesgar nada.

## 8. Salvaguardas obligatorias (desde Fase 3)

- **Kill switch** manual y automático: pérdida diaria > X %, caída desde máximos > Y %, o índice de referencia −3 % en el día (Regla 9 de Mark 3) → cerrar todo y parar.
- Límites duros en código, independientes de la estrategia: tamaño máximo por orden, apalancamiento máximo, número máximo de órdenes al día.
- Claves de API en variables de entorno, nunca en el repositorio; sin permiso de retirada de fondos.
- Registro de cada decisión (qué reglas pasaron, cuáles vetaron) para poder auditar.
- Reconciliación diaria: posiciones del bot contra posiciones del broker; si difieren, parar.
- Fiscalidad: cada cierre tributa; el interés compuesto real es después de impuestos. Consultar con un asesor.

## 9. Decisiones pendientes

1. Capital inicial (condiciona futuros vs. CFDs vs. ETC).
2. Caída máxima que aceptáis sin apagar el bot.
3. País de residencia fiscal y broker (¿ya tenéis cuenta en alguno?).
4. Quién vigila el bot a diario y quién puede pulsar el kill switch.

## Fuentes

- ESMA, medidas de intervención en CFDs: https://www.esma.europa.eu/press-news/esma-news/esma-adopts-final-product-intervention-measures-cfds-and-binary-options
- Top Traders Unplugged, informe trend-following diciembre 2025: https://www.toptradersunplugged.com/trend-following-performance-report-december-2025/
- Informe trend-following abril 2026: https://atstradingsolutions.com/trend-following-performance-report-april-2026/
- AI for Alpha, perspectiva a largo plazo de CTA (2022–2025): resultado de búsqueda, PDF no abierto
- Bentley Reid, caída del SG Trend a mayo 2025: https://www.bentleyreid.com/wp-content/uploads/2025/10/Trend-Theme-Update-2025-Q3.pdf (resultado de búsqueda)
- Alpha Arena recomputado: https://tradingagentstack.com/alpha-arena-results/
- TradingAgents: https://github.com/TauricResearch/TradingAgents
- Frameworks de backtesting en 2026: https://itjob.work/blog/python-backtesting-tools-review
- Alpaca Europa: https://alpaca.markets/eu
- Oro y petróleo, noviembre 2026: https://discoveryalert.com/analysis/gold-silver-oil-outlook-rate-hike-november-2026/ y https://tradingeconomics.com/commodity/crude-oil (resultados de búsqueda)

## 10. Estado (2026-11-28)

Construido (60 tests): datos + indicadores, motor Mark 3 (`bot/signals.py` = única función de decisión, compartida con live), backtest pesimista, validación (walk-forward, sensibilidad, Monte Carlo, costes ×2), panel Streamlit, capa live IBKR (paper por defecto, kill switch, reconciliación, idempotencia, modo UCITS). Informe completo: `results/report.md`.

**Resultado Fase 1–2 (2007–2026, fuera de muestra 2011–2026): NO PASA.**

| | CAGR | Vol | Sharpe | Max DD |
|---|---|---|---|---|
| Mark 3 walk-forward OOS | 2,5 % | 4,5 % | 0,56 | −10,2 % |
| Comprar y mantener (OOS) | 9,0 % | 13,4 % | 0,71 | −29,0 % |
| Momentum 12 m (OOS) | 11,7 % | 14,1 % | 0,85 | −28,2 % |

Criterios: Sharpe ≥ 0,8 ✗ · ≥200 operaciones ✓ (722) · bate referencias ✗ · estable ±20 % ✓.

Lectura: sin look-ahead y contabilidad cuadrada (revisión Opus). El walk-forward eligió casi siempre "sin take-profit" y stop ancho: el sistema mejora cuando deja correr ganancias. Exposición media muy baja (~16 % del capital): los filtros vetan casi todo. Con estos números, 50 % anual exigiría apalancar ×10+ un Sharpe de 0,56: inviable.

Siguiente paso recomendado (§7 "simplificar, no añadir"): versión reducida (tendencia + stop ancho, sin TP1, menos filtros, más exposición) y re-validar contra momentum 12 m. Paper trading en IBKR solo con una variante que pase la Fase 2.

Pendiente de verificar en cuenta paper IBKR: tickers UCITS (`docs/research.md`), divisa base, suscripciones de datos LSE/Xetra.

### 10.1 Mark 3 Lite (2026-11-29)

Versión simplificada (solo tendencia EMA+ADX, sin TP, trailing 3×ATR desde la entrada, sin filtros CMF/RSI/correlación/Ck, topes 25/50/60 %), validada sobre el universo operable en IBKR UK (22 ETFs, sin cripto/UNG/DBA/FX) y con referencias que pagan costes.

| Fuera de muestra 2011–2026 | CAGR | Vol | Sharpe | Max DD |
|---|---|---|---|---|
| Lite | 4,3 % | 9,7 % | 0,49 | −14,4 % |
| Mark 3 (universo completo) | 2,5 % | 4,5 % | 0,56 | −10,2 % |
| Comprar y mantener | 8,7 % | 14,1 % | 0,66 | −31,4 % |
| Momentum 12 m | 8,4 % | 14,1 % | 0,64 | −26,8 % |

Fase 2: **NO PASA** (Sharpe < 0,8; no bate referencias). Estable ±20 % y ≥200 operaciones sí.

Escenarios de apalancamiento (`python -m bot.scenarios`, financiación 6 % solo sobre lo prestado): máximo alcanzable Lite 5,9 % anual a 1,5×; Mark 3 12,7 % a 7,5× con caída −62 %. **50 % anual no alcanzable con la evidencia actual.** Detalle en `docs/paper.md`.

Decisión pendiente de los dueños: paper trading de Lite como prueba operativa (no de rentabilidad), o seguir investigando (micro-futuros, más mercados, volatility targeting).

### 10.2 Nuevas líneas (2026-11-29)

**Trend v2** (`python -m bot.trend_v2`): CTA en 26 futuros, largo/corto, vol targeting. Sola: CAGR 4,0 %, Sharpe 0,30, max DD −47,5 % (2000–2026). En crisis: 2008 +41 %, 2020 +51 %, 2022 +29 %. Correlación con 60/40 ≈ 0.

**Cartera combinada** 70 % 60/40 + 30 % tendencia: max DD −34,7 % → −19,4 %, 2008 −20,5 % → −3,9 %, Sharpe 0,44 → 0,54 (no significativo, error ±0,20). Requiere ≥ ~$100k para replicar con micro-futuros enteros.

**Intradía** (`python -m bot.intraday`): ORB, zona de ruido, Gao. Sin datos suficientes (45 días en 5 min; 2,9 años en 1 h). Única candidata: zona de ruido. Siguiente paso: descargar 1 min 2016–hoy con Alpaca (`python -m bot.intraday.download`, clave gratuita) y validar con walk-forward antes de cualquier paper trading.

El objetivo de 50 % anual sigue sin apoyo en ninguna línea.

### 10.3 Intradía con datos reales y test preregistrado (2026-11-29)

- Datos: Alpaca SIP 5 min, 2016–2026, 14 ETFs, 2742 sesiones completas (`python -m bot.intraday.download`).
- Zona de ruido en **QQQ** pasa walk-forward 2019–2026 a 1× y 2× (Sharpe 1,18 con coste MNQ realista). Revisor: Sharpe real esperable ≈ 0,6 (0,4–0,8) por latencia, coste y pruebas múltiples.
- Cartera 80 % zona de ruido + 20 % QQQ: Sharpe 1,52; a 4× ≈ 38–57 % anual en backtest (pesos elegidos viendo datos).
- **Test preregistrado** (`docs/preregistro.md`, parámetros fijos, 12 mercados nuevos): **FALLA**. Solo XLK (tecnología) positivo; los otros 11 pierden. Cartera multi-mercado Sharpe −1,32; Kelly negativo → no operar.
- Conclusión: la ventaja es específica del Nasdaq y no está validada como general. **El 50 % anual no está respaldado por ninguna configuración validada.**

Listo para usar: cartera diaria (núcleo pasivo + 20–30 % tendencia en futuros) y experimento intradía MNQ 1× en paper (`INTRADAY_ENABLED=yes`), con salvaguardas revisadas. Nada de apalancamiento ni dinero real sin 6–12 meses de paper que cuadren con el backtest.

### 10.4 Cuenta inicial de 5.000 $ (2026-11-29)

- `INITIAL_CAPITAL = 5000`. Comisión CFD EE. UU. en IBKR UK **verificada**: 0,005 $/acción, mínimo 1 $ por orden.
- Simulación (`results/report_small_account.md`, 2019–2026): intradía CFD de QQQ 2× ≈ 6,4 %/año, Sharpe 0,61, coste ≈ 9 %/año del capital por el mínimo de 1 $; Lite con mínimo ~1,3 $ ≈ 8,1 %, Sharpe 0,70 (0,36 en 2016–26); SPY comprado una vez 16,0 %; 60/40 10,0 %.
- Capital mínimo para que lo activo tenga sentido: intradía ~10.000 $ (2×), Lite ~15.000 $.
- AWS (~35 $/mes) ≈ 8 %/año de 5.000 $: para paper, mejor Docker en local o apagar la instancia cuando no se use.
- **Recomendación con 5.000 $:** dinero real en pasivo (60/40 o índice global); intradía `QQQ_CFD` solo en paper para medir ejecución; reconsiderar lo activo al superar ~10–15.000 $ con evidencia de paper.

### 10.5 Estrategia dirigida por IA (2026-11-29)

Decisión del usuario: enfoque 100 % IA, sin 60/40. `BOT_STRATEGY=ai` pasa a ser el modo por defecto (sigue arrancando en dry-run).

- **Hecho:** `bot/ai.py` (una llamada diaria a Claude con salida estructurada → `DayPlan`), carcasa de riesgo determinista, integración en el runner, panel, secreto en SSM, tests. Criterios de evaluación fijados en `docs/preregistro_ia.md`.
- **Fase A (ahora):** dry-run local unos días para revisar decisiones y coste de API por ejecución.
- **Fase B:** paper IBKR (`BOT_MODE=execute`, `TRADING_MODE=paper`), ≥ 6 meses y ≥ 100 operaciones cerradas.
- **Fase C (solo si B cumple el preregistro):** dinero real escalonado 500 → 1.500 → 5.000 USD.
- **No hecho:** cortos (el motor en vivo es solo largos), debate multi-agente alcista/bajista, IA en el intradía. Cada uno sería un experimento nuevo con su preregistro.
