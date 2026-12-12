# Operar con noticias: qué aguanta y qué no

**Paper de acción — 5 de diciembre de 2026**

Esto es investigación propia con datos propios, no asesoramiento financiero; quien lo escribe no es un asesor autorizado. Ninguna cifra de aquí es una promesa de rentabilidad.

> **Actualización 7 dic 2026:** la tesis de daños colaterales (incluida la línea fuera de horario) está evaluada en
> `docs/plan_lunes.md`. Resultado: tampoco aguanta; las cifras fuera de horario del 5–6 dic estaban sesgadas.

## 1. Resumen

La idea de partida era: sale una noticia (despiden al CEO, lo recontratan), se sabe hacia dónde irá la acción, se opera, y sabiendo a quién escuchar se gana de forma sostenida. La hemos probado cinco veces con datos reales de acciones de EE. UU., cada vez con una versión más afinada, y con un auditor independiente detrás de cada prueba.

Resultado:

1. **Operar la dirección de la noticia no ha dado ventaja neta en ninguna prueba.** El precio ya se ha movido cuando un minorista puede entrar. Lo que queda después es más pequeño que el coste de entrar y salir.
2. **Existe un patrón real y estable, pero no es operable tal cual:** los huecos de apertura con causa documentada se mantienen y los que no la tienen revierten, medidos desde el precio de apertura. Ese precio no se puede conseguir; desde las 09:35 lo que queda no supera los costes y, quitando los días en que cae todo el mercado, desaparece en 2024–2026.
3. **La IA clasifica de forma coherente si un movimiento tiene causa** (el veredicto por titulares coincide con el de búsqueda web en el 64% de los 160 casos investigados, 88% cuando ambos son firmes; es acuerdo entre dos métodos de IA, no una medida de acierto), pero en la muestra reciente esa clasificación no predijo rentabilidad.
4. **La pista más cercana a la idea original** —seguir la dirección de un hueco con noticia, entrando a las 09:35— da +30 a +41 puntos básicos brutos por operación y +9 a +18 netos, con costes infravalorados en 5–12 bps. En 2019–2023 todo viene de las ventas en corto (+66 brutos frente a −3 en las compras) y unos 15 bps son la deriva genérica de estas acciones. No supera el listón que fijamos antes de mirar. Queda como hipótesis, no como resultado.
5. **Producto entregado:** `gapwatch`, un instrumento que registra cada día las señales y sus resultados en un libro con cadena de hashes, sin enviar órdenes, con criterios de éxito fijados de antemano. Su alcance es limitado: en 60 sesiones solo detectaría un efecto de unos 80 bps netos o más, muy por encima de lo estimado, y hoy no mide la hipótesis del punto 4 (su brazo "con causa" no se basa en 8-K).

**La evidencia no respalda arriesgar dinero en esta estrategia.** El registro sirve para descartar o detectar un efecto grande, no para confirmar uno pequeño.

## 2. Qué se probó

Un punto básico (bps) es 0,01%. "Neto" significa después de la horquilla de compra-venta y comisiones. "Anormal" significa descontando lo que hizo el mercado (SPY) en el mismo intervalo. Los valores t por encima de 2 indican que el efecto difícilmente es azar; con muchas pruebas a la vez hace falta más.

### Prueba 1 — Titulares de agregador (abril–noviembre 2026)

292.421 titulares, 6.672 eventos medidos con barras de un minuto. Entrando un minuto después del titular, la deriva restante es de +3 a +14 bps brutos y de −11 a −21 netos. De 552 combinaciones de tipo de noticia y horizonte pasaron 8, que son un único efecto contado ocho veces (venta en corto tras ampliaciones de capital en valores poco líquidos, a 3–5 días), sin coste de préstamo y con unos 13 falsos positivos esperados: no confirmado. Limitación: una sola fuente (fiscal.ai), menos de siete meses.

### Prueba 2 — Documentos oficiales 8-K de la SEC (2019–2026)

338.023 documentos, 13.652 eventos medidos. Seguir la dirección: +26 bps brutos y −15 netos al día siguiente. De 175 combinaciones, ninguna pasa. Los cambios de directivos (apartado 5.02, el caso "despiden al CEO") dan −46 bps brutos al día siguiente (t −3,8): −80 netos para quien compra, con costes supuestos, y +11 netos para quien vende en corto antes de pagar el préstamo de acciones. Es la señal de dirección más clara del estudio, y aun así no deja margen.

### Prueba 3 — Huecos de apertura con y sin documento (340.685 días-hueco, 2019–2026)

Auditoría de la prueba 2 y cambio de pregunta: en vez de predecir la dirección, usar la noticia como filtro. Desde el cierre del mismo día en adelante no hay nada. De la apertura al cierre del mismo día, en huecos bajistas del 4–7%, medido a favor del hueco y en bruto, los que tienen 8-K se mantienen (+18 y +37 bps) y los que no lo tienen revierten (−93 y −55): diferencia de +111 bps (t 5,9) en 2019–2023 y +92 bps (t 4,1) en 2024–2026. Es el efecto más sólido del proyecto.

### Prueba 4 — ¿Se puede operar ese patrón? (67.960 días-hueco; 10.788 con barras de un minuto)

Entrada realista a las 09:35, salida a las 15:55, horquillas medidas con cotizaciones reales (13 a 34 bps según liquidez; ida y vuelta de 10 a 32 bps).

| Comprar huecos bajistas sin noticia | 2019–2023 neto | 2024–2026 neto |
|---|---|---|
| Hueco 4–7% | +47 bps (t 1,7) | +8 bps (t 0,3) |
| Hueco 7–12% | +41 bps (t 1,1) | −18 bps |

De 108 combinaciones, 5 pasan en el primer periodo y ninguna se confirma en el segundo. En los huecos de más del 7%, a las 09:35 la acción ya ha recuperado entre 30 y 57 bps. La regla construida con los 5 supervivientes (ventas en corto de huecos al alza, no confirmadas) da 5,9% anual aritmético, 3,7% compuesto, Sharpe 0,28 y caída máxima del 30%; las reglas de compra pierden o quedan en torno a cero. La cifra del +44% anual de una regla corta de referencia es un artefacto (no paga el préstamo de acciones y el 5% de las operaciones aporta más del 100% del beneficio).

El auditor añadió dos correcciones que empeoran el cuadro: los costes están infravalorados (se usó la mediana de la horquilla y el coste esperado es la media, un 30–75% mayor), y estas acciones pierden de por sí unos 15 bps frente al mercado en un día cualquiera, un tamaño parecido al de casi todos los efectos medidos.

### Prueba 4b — Seguir el hueco con noticia (fijada por escrito antes de mirar)

Entrar a las 09:35 a favor del hueco cuando hay un 8-K, salir a las 15:55.

| Periodo | n | Bruto | Neto | t (neto) | % positivas |
|---|---|---|---|---|---|
| 2019–2023 | 1.875 | +29,7 | +9,1 | 0,68 | 49,6% |
| 2024–2026 | 1.913 | +40,7 | +17,7 | 1,25 | 51,1% |

Listón fijado: t > 2,5 en el primer periodo; neto positivo y t > 1,5 en el segundo. **No se cumple.** Los subgrupos cambian de signo entre periodos (resultados trimestrales: −11 y luego +30; resto: +63 y luego −16), lo que apunta a ruido. Una cartera simulada en 2024–2026 (periodo ya visto, submuestra aleatoria del 15%, costes optimistas) pasa de +16,8% anual con caída máxima del 32% a −8,9% anual con caída del 80% solo por cambiar cómo se reparte el capital entre posiciones. Un resultado que depende de ese detalle no es una estimación de rentabilidad.

### Prueba 5 — ¿Aporta la IA al decidir si hay causa? (300 huecos, julio–noviembre 2026, a ciegas)

Agentes que no veían el resultado clasificaron cada hueco como "con causa", "sin causa" o "dudoso" a partir de los titulares previos a la apertura.

| Veredicto de la IA | n | Reversión anormal desde la apertura (no operable) | t simple |
|---|---|---|---|
| Sin causa | 203 | −15 bps | −0,4 |
| Con causa | 63 | +84 bps | 1,2 |
| Dudoso | 34 | −85 bps | −0,8 |

Sin efecto, y con el signo contrario al de la tesis. La muestra mezcla huecos al alza y a la baja del 5–44% y solo detectaría diferencias entre brazos de unos 200 bps o más; no puede ver los 92–111 bps de la prueba 3, así que ni la refuta ni la apoya. La variante con búsqueda web quedó a medias (160 de 300 casos) por el límite de búsquedas de la sesión; lo investigado tampoco muestra efecto.

## 3. Por qué sale así

- **Velocidad.** El movimiento ocurre en segundos o en la subasta de apertura. Con datos gratuitos retrasados 15 minutos y ejecución manual o por API minorista, se llega tarde por diseño.
- **Coste.** Los efectos que sobreviven miden 10–40 bps; la ida y vuelta cuesta 10–32 bps medidos, y más en realidad.
- **La noticia obvia es la más vigilada.** El caso del CEO es el más negociado por quien tiene mejor infraestructura.
- **Hipótesis no probada aquí:** lo que revierte sería una prima por dar liquidez, que cobra quien cotiza en la apertura y no quien llega a las 09:35.

Sobre la idea del compañero —ir al subconjunto del mercado que suele seguir un patrón, con volumen—: es exactamente lo que se buscó. El subconjunto existe (huecos con y sin causa en acciones líquidas), tiene volumen, y el patrón es estable. Lo que falla es el margen: no queda nada después de costes con nuestra velocidad de acceso.

## 4. Límites de este trabajo

- Solo acciones que cotizan hoy: faltan las quebradas o excluidas, lo que favorece artificialmente comprar caídas.
- "Sin 8-K" no es "sin noticia". No se ha probado a que la IA lea el contenido del documento; hace falta identificarse ante la SEC con un contacto y esa decisión está pendiente del dueño del proyecto.
- El periodo 2024–2026 se miró en varias pruebas; no es una muestra virgen.
- No se modelan paradas de cotización, impacto propio ni disponibilidad de acciones para vender en corto.
- Noticias: una sola fuente y solo desde abril de 2026. No se ha probado X ni otros medios; la prueba ciega sugiere que identificar la causa no es el cuello de botella, lo es el precio de entrada.

## 5. El producto: `gapwatch`

Qué es: un instrumento de medida, no un bot de trading. No envía órdenes a ningún bróker.

Qué hace cada sesión:

1. `universe` — lista de acciones líquidas (≥ 5 M$ diarios; sin ETF, apalancados, warrants).
2. `scan` — entre las 09:46 y las 11:00 de Nueva York (hacia las 15:50 de Madrid) detecta huecos anormales ≥ 4%, y asigna cada uno a "con causa" o "sin causa" usando solo información fechada hasta las 09:35.
3. `score` — al cierre anota qué habría pasado operando contra el hueco desde las 09:35, neto de una horquilla mediana medida a las 09:35, sin comisiones ni préstamo de acciones. El resultado de seguir el hueco es el mismo número con el signo cambiado en bruto.
4. `report` — estadísticas y veredicto.

Garantías y sus límites: libro SQLite con cadena de hashes y disparadores contra modificar o borrar (una manipulación completa solo se detecta si la cabeza de la cadena se guarda fuera, por ejemplo copiándola cada día); parámetros y criterios sellados en cada fila; veredicto único sobre las primeras 60 sesiones, que no se recalcula. Con datos gratuitos la señal se registra unos 15 minutos después de la hora de entrada, así que el libro no demuestra que la decisión se tomó antes de entrar. Se excluyen ADR de la muestra y se apartan huecos de más del 40%.

Criterios fijados de antemano para la tesis "sin causa → revierte": al menos 60 sesiones y 300 señales sin causa; media neta del lado largo mayor que cero con t agrupado por día mayor que 2; diferencia positiva frente al brazo con causa (sin exigir significación).

Lo que el instrumento no hace hoy: no consulta la SEC (falta la decisión sobre identificación), así que su brazo "con causa" se basa en titulares, huecos de todo el mercado y, si se activa, el veredicto de un modelo; el informe usa rentabilidad sin descontar el mercado y no calcula la continuación. Además, la tesis que prueba (comprar huecos bajistas sin causa, sin días de caída general) es el subconjunto que en 2024–2026 dio −5, −49 y −74 bps brutos: lo esperable es que no pase.

Estado: 25 pruebas automáticas pasan; el universo se genera en vivo (2.585 acciones); el escaneo no se ha ejecutado todavía en una sesión real (primera ocasión, lunes 7 de diciembre). Un defecto bloqueante y seis graves encontrados en auditoría están corregidos. Pendiente conocido: una señal puntuada con retraso podría alterar el veredicto de las 60 sesiones.

Coste: aproximadamente 1 $ al mes con datos gratuitos retrasados. Instrucciones en `docs/gapwatch.md`.

## 6. Plan de acción

1. **Opcional y barato:** ejecutar `universe`, `scan` y `score` cada sesión durante 60 sesiones (unos tres meses), sin dinero, sabiendo que solo detectaría un efecto grande (unos 80 bps netos).
2. **Sesión 60:** leer el veredicto una sola vez.
   - Si la tesis de reversión se cumple: tres meses más en cuenta simulada con datos en tiempo real (unos 115–120 $ al mes) antes de plantear nada más.
   - Si no: cerrar la tesis de reversión.
3. **La hipótesis de continuación no se puede confirmar con este registro.** Con el error observado (unos 40 bps en 60 sesiones), detectar +15 bps netos con t > 2 exigiría del orden de 1.700 sesiones, unos siete años. Las opciones honestas son: cerrarla, o buscar una versión con efecto mucho mayor por operación (por ejemplo, que la IA lea el contenido del 8-K y seleccione pocos casos) y fijar su definición y tamaño de muestra antes de registrar.
4. **Si el dueño lo autoriza:** prueba de lectura del contenido de los 8-K por IA, solo con documentos posteriores a la fecha de conocimiento del modelo.
5. **Lo que no se hace:** operar la dirección de titulares; comprar caídas sin noticia con todo el universo (pierde); usar la regla corta del +44%.

## 7. Veredicto

La versión intuitiva —noticia, dirección, beneficio— no aguanta en nuestros datos. El patrón de fondo es real pero se lo queda quien está en la apertura. La mejor estimación hoy de la rentabilidad neta de esta familia de estrategias para un minorista es cercana a cero, con una hipótesis abierta (continuación de huecos con noticia, del orden de +10 a +20 bps netos por operación antes de corregir costes, no demostrada) que el registro actual no mide y que, por su tamaño, no se podría confirmar en un plazo razonable. Lo que queda por probar con sentido es si leer el contenido de los documentos permite elegir pocos casos con efecto grande.

## Anexo: reproducir

| Prueba | Script | Informe |
|---|---|---|
| 1 | `scripts/news_event_study.py` | `results/news_pilot.md` |
| 2 | `scripts/edgar_event_study.py` | `results/edgar_pilot.md` |
| 3 | `scripts/gap_news_study.py` | `results/gap_news.md` |
| 4 | `scripts/gap_fade_study.py` | `results/gap_fade.md` |
| 4b y auditoría | `scripts/gap_fade_audit.py` | `results/gap_fade_audit.md` |
| 5 | `scripts/blind_gap_sample.py` | `data/blind_gap/joined_headline.csv` |
| Producto | `bot/gapwatch.py` | `docs/gapwatch.md` |
