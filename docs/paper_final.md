# Sistema final: núcleo de índice con volatilidad objetivo + intradía de tendencia en papel

*7 de diciembre de 2026. Sustituye como documento principal a `paper_noticias.md` y `plan_lunes.md`
(que quedan como anexos de lo descartado).*

## 1. Resumen

Tras ~40 hipótesis probadas con el mismo protocolo (especificación previa, tramos separados, costes reales, auditoría
adversaria), el resultado es:

- **No se ha encontrado ninguna ventaja demostrada** sobre tener el índice. El objetivo de 50 % anual sostenido no tiene soporte.
- Lo construido es, por tanto, un sistema de dos piezas que refleja lo que los datos sí sostienen:
  1. **Núcleo**: Nasdaq-100 con volatilidad objetivo del 20 % (apalancamiento variable 0–3×). Es riesgo de mercado
     dosificado, no acierto. Es de donde sale la rentabilidad.
  2. **Satélite en papel**: momentum intradía de "zona de ruido" en QQQ. Única regla activa que pasó su listón;
     la auditoría la califica de **frágil**. Se sigue en papel con regla de corte fijada.
- Todo arranca en **papel**. El libro de papel (`bot/paperbook.py`) no necesita broker ni envía órdenes.

## 2. Método

Reglas aplicadas a todas las pruebas:

1. Especificación escrita antes de calcular; máximo ~8 variantes por familia y todas reportadas.
2. Tres tramos: descubrimiento / confirmación / caja cerrada (se mira una vez con la variante elegida).
3. Señal al cierre *t*, ejecución en *t+1*. Costes por lado realistas para cada vehículo.
4. Corrección por número de pruebas. Auditoría independiente de todo lo que parezca funcionar.

Dos falsos positivos cazados por ese protocolo, que justifican su dureza:
selección de eventos con información futura (fuera de horario: +74 bps que eran −4 netos) y racha de un periodo
(IA eligiendo arrastrados: +97 bps en jul–nov 2026, +5 en 2024–2025).

## 3. Qué se probó y qué quedó

| Bloque | Hipótesis | Resultado |
|---|---|---|
| Noticias y 8-K | Dirección por titular, deriva tras 8-K, huecos con/sin causa, IA clasificando causa | Nulo |
| Daños colaterales | Arrastrados en apertura, 09:35, intradía, días, fuera de horario, ETF, vínculos económicos, IA eligiendo | Real en la apertura, no capturable después |
| Fábrica pre-registrada | 24 hipótesis (subasta, volumen, registros oscuros, estrés) | 0 pasan |
| A. Tendencia en 26 futuros | Señal 12 meses | Sharpe 0,34 / 0,37; inviable < 100k |
| B. Factores en acciones | Momentum, baja vol., máximos, reversión | Alfa t ≈ 1; beta 1,5–3; sesgo de supervivencia |
| C. Índice apalancado con filtro | 2×/3× con media 200, vol. objetivo, paridad de riesgo | Igual Sharpe que índice 1× |
| D. Cripto | Tendencia y momentum | No bate a mantener BTC |
| E. Intradía índices | Última media hora, rango de apertura, zona de ruido | Solo zona de ruido en QQQ; frágil |
| F. Reversión diaria y calendario | RSI-2, tres caídas, cambio de mes, festivos | Pierde contra mantener |

Detalle: `results/hunt_A.md` … `hunt_F.md`, `results/hunt_E_audit.md`, `results/afterhours_audit.md`, `results/holdfade_prep.md`.

## 4. Núcleo: Nasdaq-100 con volatilidad objetivo 20 %

**Regla** (`bot/voltarget.py`): en el último cierre de cada semana, L = min(3, 20 % / volatilidad realizada de 20 días
anualizada). Se ejecuta en la sesión siguiente. L se consigue mezclando un producto 1× y uno 3× diario
(w1 + 3·w3 = L, w1 + w3 ≤ 1); L < 1 deja el resto en efectivo. Vehículos UCITS: CNDX/EQQQ (1×) y QQQ3 (3×).

**Resultados simulados** (futuros NQ, financiación y 0,6 % de gastos incluidos, 5 pb por operación; `results/hunt_C.md`):

| Tramo | Anual | Volatilidad | Sharpe | Caída máx. | Exposición media |
|---|---|---|---|---|---|
| 2001–2009 | +3,6 % | 22 % | 0,15 | −40 % | 1,0× |
| 2010–2023 | +20,7 % | 23 % | 0,87 | −28 % | 1,4× |
| 2024–nov 2026 | +19,6 % | 23 % | 0,70 | −19 % | — |

Años: mejor +77 % (2017), peor −29 % (2008); 2022 −23 %; 2002 −21 %. Nasdaq 1× en los mismos tramos: Sharpe 0,84 y 0,63.

**Lo que es y lo que no es:**
- La diferencia de Sharpe con Nasdaq 1× (0,03–0,07) es ruido. La regla no predice nada: sube exposición en calma y la baja en tormenta.
- La rentabilidad depende de que el Nasdaq siga subiendo. 2001–2009 dio +3,6 % anual con −40 %; en euros sin cubrir, −2,7 % anual y −46 %.
- Remuestreo sobre 2010–2023: probabilidad de un año ≥ +50 %: ~14 %; de caída peor que −40 % en 3 años: ~2 %.
  Con toda la historia 2001–2023: ~9 % y ~4–7 %.
- Los productos 3× diarios pierden por composición en mercados laterales volátiles y pueden cerrarse o reestructurarse en caídas extremas de un día.
- `VOLTARGET_MAX_LEV` limita el apalancamiento (1,0 = nunca usar el 3×).
- En el runner de IBKR: `--execute` se rechaza si `VOLTARGET_MAX_LEV` no está fijado a mano; corte por caída `VOLTARGET_KILL_DD` (40 % por defecto).
- Estado a 4 dic 2026: volatilidad alta → L = 0,46 (46 % en Nasdaq 1×, resto en efectivo).

## 5. Satélite: zona de ruido en QQQ (solo papel)

**Regla** (`bot/intraday/backtest.py`, clase `NoiseArea`): banda = max/min(apertura, cierre previo) × (1 ± movimiento medio
de 14 días a esa hora). Cada 30 min desde las 10:00, si el cierre de la barra de 5 min sale de la banda se entra a favor;
salida al volver a la banda/VWAP o al cierre. Nunca queda posición de un día para otro.

**Evidencia** (`results/hunt_E.md`, coste de MNQ: 1 tick + 0,62 $ por lado):

| Tramo | Operaciones | Neto por operación | t | Anual a 1× | Sharpe |
|---|---|---|---|---|---|
| 2016–2020 | 985 | +3,6 pb | 2,1 | +7,2 % | 0,83 |
| 2021–nov 2025 | 1.021 | +5,9 pb | 3,4 | +12,3 % | 1,38 |
| Últimos 12 meses | 191 | +5,1 pb | 1,4 | +9,8 % | 1,20 |

**Auditoría adversaria** (`results/hunt_E_audit.md`) — veredicto **FRÁGIL**:
- A favor: reimplementación independiente idéntica; sin mirada al futuro; 27 de 27 combinaciones de parámetros con t > 2; aguanta entrada tardía y coste doble.
- En contra: los datos ya se habían usado antes en este repo; solo funciona en tecnología (SPY nulo, IWM y DIA negativos);
  el 1 % de mejores días aporta ~74 % del beneficio; pierde ~11 pb/día en el 60 % de días tranquilos; 2016–2020 depende de 2018.
- Tamaño: un MNQ ≈ 53.000 $ de nominal. Con CFD de QQQ el mínimo de comisión hace inviable < ~10.000 $.

**Criterios fijados de antemano** (codificados en `bot/paperbook.py`):
- **Corte**: tras ≥ 60 sesiones, pérdida acumulada < −8 % del tramo; o tras ≥ 250 sesiones, media neta por operación ≤ 0.
- **Aprobado**: solo tras ≥ 775 sesiones con t > 2 en la media diaria neta.
- Entre medias: sin decidir. No se pasa a dinero real por una buena racha.

## 6. El sistema

| Pieza | Fichero | Qué hace | Órdenes |
|---|---|---|---|
| Regla del núcleo | `bot/voltarget.py` | Apalancamiento y pesos | No |
| Libro de papel | `bot/paperbook.py` | Simula ambas piezas cada día tras el cierre; registro encadenado con hash; informe y veredictos | **Nunca** |
| Runner diario IBKR | `bot/live/runner.py` (`BOT_STRATEGY=voltarget`) | Rebalanceo real del núcleo por la vía del modo pasivo | Solo con `--execute`; por defecto simulación |
| Runner intradía IBKR | `bot/intraday/live.py` | Zona de ruido sobre cuenta papel de IBKR | Cuenta papel |
| Capas de seguridad | `bot/live/guard.py` | Interruptor de parada, rechazo de cuentas reales sin opt-in | — |

Uso diario (tras el cierre de EE. UU., 22:15 Madrid o después):

```bash
.venv/bin/python -m bot.paperbook run
```

```bash
.venv/bin/python -m bot.paperbook report
```

Si se salta algún día, `run` recupera en orden todas las sesiones pendientes (marcadas como tardías, pero cuentan: no se puede
elegir qué días entran). El informe imprime una línea `ANCHOR` por cadena; guárdala fuera de la base de datos tras cada ejecución.

Simulación del rebalanceo real del núcleo, sin enviar nada:

```bash
BOT_STRATEGY=voltarget .venv/bin/python -m bot.live.runner --dry-run --db bot.db
```

Detalle operativo: `docs/paperbook.md`, `docs/guia-configuracion.md`, `docs/intraday.md`.

## 7. Límites

- Ninguna de las dos piezas es una ventaja validada. El núcleo es riesgo de mercado; el satélite, una hipótesis en observación.
- Simulación del núcleo sobre futuros con supuestos planos de financiación y dividendos; los ETP reales difieren.
- La muestra del núcleo empieza en 2001-07 y no incluye casi nada de la caída de 2000.
- El mapeo del producto 3× en IBKR (QQQ3) no está verificado contra el broker; exige prueba en cuenta papel y puede requerir permiso de productos complejos.
- El libro de papel usa datos de Alpaca tras el cierre y rellena al precio de barra: mide la regla, no la ejecución real.
- Revisión Opus del código: 9 defectos en el runner y 9 en el libro de papel, corregidos y con test de regresión (331 tests). Quedan heredados del modo pasivo: límites de compra sobre el cierre anterior de Londres (pueden no ejecutarse) y posiciones casadas solo por símbolo.
- `--dry-run` usa un broker simulado: **no** verifica los contratos CNDX/QQQ3. Antes de ejecutar en la cuenta papel de IBKR hay que comprobarlos a mano en TWS.
- Sin periodo reservado nuevo: lo único limpio a partir de hoy es el registro hacia delante.

## 8. Reproducir

```bash
.venv/bin/python scripts/hunt_C.py
```

```bash
.venv/bin/python scripts/hunt_E.py
```

```bash
.venv/bin/python scripts/hunt_E_audit.py
```

```bash
.venv/bin/python -m pytest -q
```

*Investigación, no asesoramiento financiero personalizado. El nivel de riesgo lo decide cada titular.*
