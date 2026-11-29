# Intradía: evidencia, costes y datos (2026-11-29)

Todo de conocimiento del modelo (la red de búsqueda estaba bloqueada): **SIN VERIFICAR** salvo indicación. Comprobar antes de decidir.

## Resultados del day trading minorista
- Taiwán (Barber, Lee, Liu, Odean, 1992–2006): <1 % de day traders gana de forma consistente tras comisiones; ~80 % abandona en 2 años.
- Brasil (Chague, De-Losso, Giovannetti 2019, futuros mini-índice 2013–15): de quienes operaron ≥300 días, 97 % perdió; 1,1 % ganó más que el salario mínimo.
- CFDs (ESMA 2018 / FCA PS19/18): 74–89 % de cuentas minoristas pierden.

## Estrategias con evidencia publicada
| Estudio | Datos | Resultado declarado | Críticas |
|---|---|---|---|
| Gao, Han, Li, Zhou 2018 (JFE) momentum intradía | SPY 1993–2013 | 1ª media hora predice la última; ~6 %/año | Se debilita tras 2013; costes |
| Zarattini & Aziz 2023 ORB 5 min | QQQ 2016–2023 | Sharpe ~2,4 con 4× | Un solo periodo alcista, costes ligeros |
| Zarattini, Aziz, Barbon 2024 zona de ruido | SPY 2007–2024 | ~19,6 %/año, Sharpe ~1,33 | Parámetros con retrospectiva |
| Lou, Polk, Skouras 2019 | Acciones EE. UU. | La prima de la bolsa se gana de noche; intradía ≈ 0 | Un bot intradía largo renuncia a la prima |

## Costes IBKR micro-futuros
MES $5×índice (tick $1,25), MNQ $2×índice (tick $0,50), MGC 10 oz (tick $1), MCL 100 bbl (tick $1). Comisión+tasas ≈ $0,50–0,62 por lado; deslizamiento típico 1 tick. Margen intradía IBKR a menudo 25–50 % del nocturno (puede no aplicar en IBKR UK). Los futuros no tienen los topes de apalancamiento de los CFDs en UK.

## Datos intradía
- yfinance: 5 min ≈ 60 días, 1 h ≈ 730 días → insuficiente.
- IBKR API: 1 min ~1 año por petición, con límites de ritmo (60 peticiones/10 min).
- **Alpaca gratis**: 1 min SPY/QQQ desde 2016 (requiere cuenta gratuita y clave API).
- Databento: futuros CME 1 min, el crédito de alta (~$125) cubre ~10 años de ES/NQ.
- Polygon ~$29/mes (5 años minuto); FirstRate ~$100–200 pago único.
- **Recomendado:** Alpaca gratis para ETFs + Databento para MES/MNQ; contrastar una muestra con IBKR.

## Operativa
Proceso activo 14:30–21:00 Londres (cambia 2–3 semanas al año por horario de verano distinto), cierre forzoso 15:55 ET, stops en el servidor del broker (bracket/OCA), reconexión y reconciliación tras cortes, paper 1–3 meses comparando deslizamiento real con el backtest.

## CFDs en IBKR UK — VERIFICADO en la web oficial (2026-11-29)

Fuentes: https://www.interactivebrokers.co.uk/en/pricing/commissions-cfd-share.php y https://www.interactivebrokers.co.uk/en/pricing/commissions-cfd-index.php

- Aviso oficial: 58,9 % de las cuentas minoristas pierden dinero con CFDs en IBKR.
- **CFDs sobre acciones/ETFs de EE. UU.** (p. ej. QQQ): 0,005 $/acción, **mínimo 1,00 $ por orden**, tasas incluidas (tramo ≤ 300.000 acciones/mes). Modificar una orden cuenta como orden nueva a efectos de mínimos si se ejecuta en tramos.
- **CFDs sobre índices:** US Tech 100 (`IBUST100`) 0,010 % mín. 1 $; US 500 (`IBUS500`) y US 30 0,005 % mín. 1 $; multiplicador 1 (1 unidad ≈ nivel del índice → demasiado grueso para 5.000 $).
- Implicación para 5.000 $: CFD de QQQ a 2× ≈ 19 acciones → coste ≈ 1 pb por lado (mínimo de 1 $) + medio céntimo de spread, equivalente al escenario "conservador" del backtest.
- Sin verificar aún: margen exacto (tope minorista FCA 5:1 en acciones/ETFs), financiación nocturna (no aplica si se cierra cada día), datos de mercado necesarios.
