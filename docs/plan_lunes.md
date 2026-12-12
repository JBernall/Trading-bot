# Daños colaterales: veredicto y plan (7 dic 2026)

Sustituye a las cifras fuera de horario dadas el 5–6 dic. Complementa `docs/paper_noticias.md`.

## 1. Veredicto

**No hay nada validado para poner dinero hoy.** La línea que mejor pinta tenía (arrastrados fuera de horario) era
un artefacto de selección. Lo único utilizable hoy es la prueba hacia delante sin dinero (`bot/analyst.py`).

## 2. Qué pasó con la línea fuera de horario

Los estudios (piloto 11 acciones, 13 ETF, 14 analista IA) solo incluían líderes que **al día siguiente abrieron
con hueco ≥5%**. Eso no se sabe al entrar (~22:10 Madrid). Al añadir los líderes que dispararon ≥4% tras el cierre
y luego NO abrieron ≥5% (1.062 eventos, tantos como los originales):

| Conjunto | 2021–23 bruto | 2024–26 bruto |
|---|---|---|
| Original (sesgado) | +38,5 bps (t 5,4) | +74,2 (t 7,0) |
| Añadidos (los que se desinflan) | −14,1 (t −2,1) | −38,6 (t −4,0) |
| Todos juntos (sin filtro de horquilla) | +19,6 (t 3,8) | +29,5 (t 4,4) |

Conjunto completo, con cotización real (pares ≥$100M/día, horquilla ≤60 bps, salida en subasta):

| Regla | Periodo | n | Bruto (punto medio) | Neto | t neto | % positivas |
|---|---|---|---|---|---|---|
| Cruzar horquilla | 2021–23 | 1.468 | +9,7 | −10,5 | −1,5 | 44% |
| Cruzar horquilla | 2024–26 | 2.406 | +15,1 | −3,9 | −0,5 | 47% |
| Límite a punto medio | 2021–23 | 1.115 | +4,9 | −2,5 | −0,3 | 47% |
| Límite a punto medio | 2024–26 | 2.000 | +12,0 | +4,6 | +0,5 | 50% |

Listón fijado antes (t>3 y t>2, 4 de 6 años): **no pasa**. Años netos positivos: 1 de 6 (cruzando), 4 de 6 (límite).
Detalle: `results/afterhours_audit.md`. Chequeo de precios rancios: limpio (bruto desde punto medio real ≈ bruto desde barra).
Queda un bruto pequeño (+20/+30) concentrado en valores de horquilla ancha; no cubre costes. Las órdenes límite que no se
ejecutan son justo las ganadoras (selección adversa). Cartera limpia: −1,2%/año cruzando, +2,8%/año con límite (Sharpe 0,4).

Cifras que quedan **retiradas**: +239 bps "correlación alta + tras el cierre", +93 base, +149 elegidas por IA,
y todo el piloto 13 de ETF (mismo sesgo; además fallaba su listón incluso sesgado).

## 3. Mapa completo de la tesis "si cae el líder, ir a por los arrastrados"

| Momento de entrada | Resultado |
|---|---|
| En la apertura 09:30 | Arrastre real y grande (+97 a +300 bps) pero **ya está en el precio de apertura** |
| Desde 09:35 | Nada (pares estadísticos, vínculos económicos, competidores) |
| Intradía tras un golpe | Nada (+1,9 / −0,4 bps brutos a 30 min) |
| Varios días / semanas | Nada o negativo neto |
| Fuera de horario, tras el disparo | Nada una vez quitado el sesgo (esta auditoría) |
| ETF fuera de horario | No pasa; EU minorista además no puede comprar ETF de EE. UU. |
| 24 hipótesis de fábrica pre-registradas | 0 pasan |

El mercado propaga la noticia a los arrastrados más rápido de lo que se puede entrar con datos y costes minoristas.

## 4. Última puerta: ¿una IA distingue el disparo que aguanta? (pilotos 15 y 15b)

Juicio a ciegas por evento (entrar / descartar), conjunto limpio. Criterio escrito antes (`results/holdfade_prereg.md`):
elegidas − resto > 0 con t>2 y elegidas > +60 bps brutos.

| Prueba | Juez | "Entrar" n | Bruto elegidas | Resto | Diferencia (t) | Neto real elegidas |
|---|---|---|---|---|---|---|
| 15: jul–nov 2026, 246 casos | Sonnet | 61 | +97 | +6 | +91 (2,6–3,0) pasa | +39 (t 0,7) |
| 15: jul–nov 2026 | Haiku | 45 | +53 | +23 | +30 (0,8) no pasa | — |
| 15b: 2024–2025, 240 casos | Sonnet | 58 | +14 | +9 | **+5 (0,2) no pasa** | **−27** |

Por qué no vale el acierto de Sonnet en jul–nov: la regla tonta "los arrastrados ya se movieron ≥40 bps a los 2 min"
da lo mismo en ese periodo (+85 bruto, +45 neto) y pierde en todos los demás (2022 −20, 2024 −23, 2025 −29,
2026 ene–jun −16). 39 de las 61 elegidas de Sonnet coinciden con esa regla. Fue racha del periodo, no comprensión.
En 2024–2025, donde la racha no existe, Sonnet no separa nada (y eso pese a que podría recordar esos años).

**Conclusión:** con precio, vínculos y titulares, la IA tampoco encuentra ventaja en esta tesis. Solo queda sin probar
la IA leyendo el texto completo del 8-K (requiere permiso para identificarse ante la SEC); expectativa baja.

## 5. Plan

1. **Dinero real:** solo el modo pasivo ya construido (VUAA/VDTY). Nada activo.
2. **Opcional, sin dinero:** `bot/analyst.py watch` en la ventana 22:02–02:00 Madrid como registro hacia delante
   (limpio por diseño). Expectativa honesta: ~0. Criterio de `docs/analyst.md`; si en 40 noches no pasa, se apaga.
3. **No seguir** buscando variantes de esta tesis sobre los mismos datos: cada corte nuevo es otra oportunidad de autoengaño
   (ya van 24 hipótesis de fábrica + 15 pilotos, y dos falsos positivos cazados por auditoría).
4. Si se quiere seguir investigando: cambiar de fuente de ventaja (no de regla). Lo que el consejo de expertos dejó
   en pie: ingresos por producto/servicios, cartera pasiva, y como mucho primas documentadas con riesgo definido.

Decisiones pendientes del usuario: identificarse ante la SEC para leer el texto de los 8-K (hoy solo titulares);
descargar `qwen2.5:7b` desde otra red para el modelo abierto.

Esto es investigación, no asesoramiento financiero personalizado.
