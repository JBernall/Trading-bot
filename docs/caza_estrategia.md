# Caza de estrategia en 1 hora (7 dic 2026)

Siete agentes Fable: seis familias de estrategia en paralelo + un auditor adversario. Reglas comunes: especificación
fijada antes de calcular, máx. ~8 variantes y todas reportadas, tres tramos (descubrimiento / confirmación / caja cerrada
mirada una vez), costes reales, viabilidad para cuentas de 5–20k EUR desde Europa. Informe de cada una en `results/hunt_*.md`.

## Resultado

| Familia | Mejor variante | Neto fuera de muestra | Veredicto |
|---|---|---|---|
| A. Tendencia en 26 futuros | Señal 12 meses, mensual | Sharpe 0,34 / 0,37 | Débil; solo diversifica. Inviable <100k |
| B. Factores acciones EE. UU. | Momentum 12-1, 20 valores | +43% / +25% anual bruto de riesgo | Alfa t 1,0; beta 1,5–3; caída −55%; sesgo de supervivencia. No es ventaja |
| C. Índice apalancado con filtro | Nasdaq con objetivo de vol. 20% | +20,7% / +19,6%, Sharpe 0,87 / 0,70 | Igual que Nasdaq 1× (0,84 / 0,63). Beta con freno |
| D. Cripto tendencia/momentum | BTC > media 100 días | Sharpe 1,00 / −0,48 | No bate a mantener BTC. Descartada |
| E. Intradía índices | "Zona de ruido" QQQ (MNQ) | +5,9 / +5,1 bps por operación, Sharpe 1,4 / 1,2 | Única que pasa su listón. Auditoría: FRÁGIL |
| F. Reversión diaria y calendario | RSI-2 | +3,5% vs +11,9% del índice | Pierde contra mantener. Calendario nulo |

**Ninguna familia da ventaja demostrada sobre tener el índice.** La rentabilidad alta que aparece (B, C) es riesgo de
mercado apalancado en una década buena para tecnología, no acierto de la regla.

## La única candidata activa: zona de ruido en QQQ (E)

Regla: banda = apertura ± movimiento medio de 14 días a esa hora; cada 30 min de 10:00 a 15:30, si el cierre de 5 min
sale de la banda se entra a favor; fuera al volver a la banda o al cierre.

A favor (auditoría independiente, `results/hunt_E_audit.md`): código reproducido exacto, sin mirada al futuro,
las 27 celdas de la rejilla de parámetros dan t>2, aguanta entrar 1 min tarde con 2 ticks (t≈3,2) y coste doble.

En contra:
1. No es fuera de muestra: el repo ya había corrido esta regla sobre el mismo fichero. Solo funciona en tecnología
   (SPY nulo; IWM y DIA negativos).
2. Es una apuesta a días de tendencia fuerte: el 1% de mejores días hace el 73–75% del beneficio; sin ellos t 1,3.
   Pierde ~11 bps/día en el 60% de días tranquilos.
3. 2016–2020 se sostiene por 2018.
4. Tamaño: un MNQ ≈ 53k USD de nominal (2,5× una cuenta de 20k). En 5–10k implica apalancamiento alto.
5. Confirmarla hacia delante: ~775 sesiones (3 años); ~1.200 con ejecución realista.

Uso razonable: prueba en papel con regla de corte. No asignación de capital.

## Qué queda como "más rentable" con lo que hay

Ordenado por lo que los datos sostienen, no por la cifra más alta:

1. **Beta de índice al nivel de riesgo que cada uno aguante** (lo ya construido en modo pasivo). Es lo único con
   rentabilidad esperada positiva bien establecida. Subir la rentabilidad aquí = subir riesgo, no hay atajo:
   Nasdaq con objetivo de volatilidad 20% dio ~20% anual 2010–2026 con caídas de −28%, y +3,6% anual con −40% en 2001–2009.
   Probabilidad de un año ≥+50%: 9–14%. Probabilidad de caída peor que −40% en 3 años: 2–8%.
2. **Zona de ruido QQQ en papel**, como opción barata sobre una ventaja posible, con criterio de corte fijado.
3. Nada más. Tendencia en futuros solo tiene sentido como diversificador desde ~100k.

El objetivo de 50% anual sostenido sigue sin soporte: ninguna de las ~40 hipótesis probadas en todo el proyecto lo sostiene.

Esto es investigación, no asesoramiento financiero personalizado. La decisión de riesgo es de cada titular.
