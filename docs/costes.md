# Costes del bot

Estimación orientativa de lo que cuesta tener el bot funcionando (servidor + broker + operativa). Las cifras de IBKR y las de AWS no se han comprobado hoy en las webs oficiales: todas las marcadas **(sin verificar)** hay que confirmarlas en la web del proveedor antes de decidir. Tipos de cambio supuestos: 1 £ ≈ 1,17 €, 1 $ ≈ 0,92 € (sin verificar).

> **Idea clave:** casi todos los costes son **fijos** (servidor, datos, comisión mínima por orden). Pesan muchísimo en una cuenta pequeña. Con 10.000 € los costes pueden comerse **8–14 % del capital al año**, más que la rentabilidad del backtest (0,5–4,3 % anual).

---

## 1. AWS (servidor en Londres, eu-west-2)

| Concepto | Bajo | Alto | Fuente / supuesto |
|---|---|---|---|
| EC2 t4g.medium, 24x7, bajo demanda | 27 $ | 35 $ (t3.medium si se usa x86) | `docs/deploy.md`; ~0,037 $/h ARM (sin verificar) |
| EBS gp3 20 GB (sistema) + 10 GB (datos) | 2,8 $ | 2,8 $ | ~0,093 $/GB-mes (sin verificar) |
| Snapshots diarios (14, incrementales, pequeños) | 0,2 $ | 0,5 $ | Disco de datos casi vacío |
| IPv4 pública (instancia o Elastic IP con dominio) | 3,7 $ | 3,7 $ | 0,005 $/h por IPv4 pública (sin verificar) |
| Transferencia de datos saliente | 0 $ | 1 $ | Poco tráfico (descarga precios, Telegram) |
| SSM, Parameter Store estándar, SNS, 1 alarma CloudWatch | 0,1 $ | 0,3 $ | Prácticamente gratis |
| **Total AWS / mes** | **~34 $ (≈ 31 €)** | **~43 $ (≈ 40 €)** | Cuadra con `docs/deploy.md` (~35 $; x86 ~43 $) |
| **Total AWS / año** | **≈ 380 €** | **≈ 480 €** | |

Un *Savings Plan* de 1 año reduce la parte de EC2 en ~⅓ (sin verificar).

---

## 2. Interactive Brokers UK

| Concepto | Bajo | Alto | Fuente / supuesto |
|---|---|---|---|
| Comisión ETF LSE, plan **fijo** | 0,05 % del importe, **mínimo ~3 £** por orden | máx. ~1 % | Tarifa IBKR UK (sin verificar) |
| Comisión ETF LSE, plan **escalonado** (*tiered*) | 0,05 %, **mínimo ~1 £** + tasas de bolsa/compensación (~0,3–0,6 £) | — | Tarifa IBKR UK (sin verificar) |
| Comisión Xetra (SXRT, EXS1) | 0,05 %, mínimo ~1,25 € (escalonado) | mínimo ~3 € (fijo) | (sin verificar) |
| Conversión de divisa (GBP/EUR ↔ USD) | ~0,002 % (0,2 pb) | mínimo ~2 $ por conversión | (sin verificar). Muchos ETFs UCITS cotizan en USD: conviene mantener saldo en USD para no convertir en cada orden |
| Datos LSE Level 1 no profesional | ~1 £/mes | ~5 £/mes | (sin verificar) |
| Datos Xetra / Deutsche Börse Level 1 | ~3 €/mes | ~5 €/mes | (sin verificar) |
| US Securities Snapshot & Futures Value Bundle (opcional) | 0 $ (se suele bonificar con ≥30 $ de comisiones/mes) | 10 $/mes | (sin verificar) |
| Comisión de inactividad / mínimo de actividad | 0 | 0 | IBKR la eliminó en 2021 (sin verificar) |
| Intereses de margen (si se apalanca) | 0 (sin apalancar) | referencia + ~1,5 %/año sobre lo prestado | (sin verificar). El plan es **no** apalancar en Fases 3–4 |
| **Datos de mercado / año** | **≈ 60 €** | **≈ 180 €** | |

---

## 3. Coste de operar al año (según la frecuencia del backtest)

**Frecuencia** (de `results/`):
- **Mark 3:** 1.910 operaciones en ~19,4 años (2007-07 → 2026-11) ≈ **98 operaciones/año**. Posición media ≈ 6,7 % del capital (mediana 530 $ sobre 10.000 $).
- **Lite:** walk-forward OOS 1.644 operaciones en 15,9 años (2011-01-03 → 2026-11-27, `report_lite_ib.md`) ≈ **103 operaciones/año**; con parámetros por defecto (`trades_lite_ib.csv`) serían 1.452 en 19,4 años ≈ 75/año. Usamos la cifra OOS. Supuesto: posición media ≈ 10 % del capital (Lite tiene más exposición).

En Mark 3 cada fila del informe implica aproximadamente **1,8 órdenes** (las 561 salidas parciales TP1 son filas propias que comparten entrada) → **≈ 180 órdenes/año**. Lite no tiene take-profit: cada operación = entrada + salida = 2 órdenes → **Lite ≈ 207 órdenes/año**.

**Spread:** el backtest ya cobra `COST_PER_SIDE` = 0,05 % por lado, que incluye el spread. La columna de spread de abajo es solo informativa para comparar con lo que paga el backtest; **no** hay que restarla otra vez de la rentabilidad del backtest (sería contarla dos veces). Por eso el total del §6 no la incluye.

**Lite, ≈ 207 órdenes/año, orden media = 10 % del capital:**

| Cuenta | Orden media | Comisión fija / año | Comisión escalonada / año | Spread (0,03–0,10 % por orden) / año |
|---|---|---|---|---|
| 10.000 € | 1.000 € | 207 × 3,5 € = **~725 € (7,2 %)** | 207 × ~1,8 € = **~375 € (3,7 %)** | 60–210 € (0,6–2,1 %), ya en el backtest |
| 50.000 € | 5.000 € | 207 × 3,5 € = **~725 € (1,4 %)** | 207 × ~3,1 € = **~640 € (1,3 %)** | 310–1.035 € (0,6–2,1 %), ya en el backtest |
| 100.000 € | 10.000 € | 207 × 5,0 € = **~1.035 € (1,0 %)** | 207 × ~5,6 € = **~1.160 € (1,2 %)** | 620–2.070 € (0,6–2,1 %), ya en el backtest |

**Mark 3, 180 órdenes/año, orden media = 6,7 % del capital:**

| Cuenta | Orden media | Comisión fija / año | Comisión escalonada / año |
|---|---|---|---|
| 10.000 € | 670 € | 180 × 3,5 € = 630 € (6,3 %) | 180 × ~1,6 € = ~290 € (2,9 %) |
| 50.000 € | 3.350 € | 180 × 3,5 € = 630 € (1,3 %) | 180 × ~2,3 € = ~410 € (0,8 %) |
| 100.000 € | 6.700 € | 180 × 3,9 € = 700 € (0,7 %) | 180 × ~3,9 € = ~700 € (0,7 %) |

Conclusión: en cuentas pequeñas elegid el plan **escalonado** (mínimo por orden más bajo). Por encima de ~50.000 € la diferencia entre planes es pequeña.

---

## 4. Opcionales

| Concepto | Coste | Nota |
|---|---|---|
| Dominio para panel público | ~10 £/año (≈ 12 €) | Solo si se usa `domain` en Terraform. Sin dominio, panel por Session Manager (gratis) |
| Telegram | Gratis | |
| GitHub privado | Gratis | |

---

## 5. Fiscalidad en Reino Unido (orientativo, no es asesoramiento)

Para residentes fiscales en Reino Unido, las ganancias al vender ETFs tributan por **Capital Gains Tax (CGT)** por encima de la exención anual (muy reducida en los últimos años; sin verificar el importe actual). Es importante que cada ETF UCITS tenga **"reporting fund status"** ante HMRC: si no lo tiene, las ganancias se gravan como **renta** (tipo marginal del impuesto sobre la renta) en lugar de como plusvalía, y además hay que declarar la renta "reportada" de los fondos de acumulación aunque no se cobre. Con ~100 operaciones al año habrá muchas ventas que declarar (y reglas de *bed and breakfasting* de 30 días). Si sois residentes en otro país (por ejemplo España), aplica su normativa. Consultad con un asesor fiscal antes de operar con dinero real.

---

## 6. Total orientativo por tamaño de cuenta (Lite, plan escalonado o fijo, sin impuestos)

| | 10.000 € | 50.000 € | 100.000 € |
|---|---|---|---|
| AWS | 380–480 € | 380–480 € | 380–480 € |
| Datos de mercado | 60–180 € | 60–180 € | 60–180 € |
| Comisiones (207 órdenes/año) | 375–725 € | 640–725 € | 1.035–1.160 € |
| Conversión de divisa | 0–50 € | 0–50 € | 0–50 € |
| **Total / año** | **≈ 810–1.440 €** | **≈ 1.080–1.440 €** | **≈ 1.480–1.870 €** |
| **% del capital / año** | **≈ 8–14 %** | **≈ 2–3 %** | **≈ 1,5–2 %** |
| Equivalente mensual | ≈ 70–120 € | ≈ 90–120 € | ≈ 120–155 € |

El spread no aparece porque ya está descontado en la rentabilidad del backtest (`COST_PER_SIDE`); estos son costes **adicionales** a ella.

Durante el **paper trading** solo se pagan AWS y los datos de mercado: **≈ 40–55 € al mes**.

Comparación: el backtest de Mark 3 da 0,5 % anual (muestra completa) y 2,5 % fuera de muestra, **antes** de estos costes fijos. Con menos de ~50.000 € los costes superan la rentabilidad esperada. Una alternativa barata es ejecutar el bot en un ordenador propio siempre encendido (ahorra los ~400 € de AWS) a cambio de menos fiabilidad.

---

## 7. Cuenta de 5.000 $

Capital inicial real de los propietarios: 5.000 $ (`INITIAL_CAPITAL`). Cálculo con las cifras de este documento (anuales, % de 5.000 $):

| Concepto | Coste / año | % de 5.000 $ | Fuente |
|---|---|---|---|
| AWS (§1: ~34–43 $/mes) | ≈ 408–516 $ | **≈ 8,2–10,3 %** | §1 (sin verificar) |
| Datos de mercado (§2: ≈ 60–180 €/año) | ≈ 65–196 $ | ≈ 1,3–3,9 % | §2 (sin verificar); el CFD de QQQ necesita además datos de EE. UU. del subyacente (`docs/intraday.md` §8) |
| Comisiones + deslizamiento, zona de ruido CFD QQQ (0,005 $/acción, **mín. 1 $/orden, verificado**) | — | ≈ 8,7–9,1 % | `results/report_small_account.md` (arrastre de costes OOS) |
| Comisiones + spread, Lite B1 (mín. ~1 £, sin verificar) | — | ≈ 3,4 % | ídem, 2019–2026 |

**Conclusión:** a 5.000 $ **solo el servidor de AWS ya cuesta ~8–10 % del capital al año**, más de lo que el backtest espera ganar con las estrategias activas tras comisiones (zona de ruido 2× OOS: +6,4 %/año; Lite B1 2019–26: +8,1 %). Sumando AWS y comisiones del intradía, los costes rondan el 17–19 % anual.

Qué hacer:
- Mientras sea paper, ejecutar el bot en un **ordenador propio con Docker** (`docs/docker.md`) o en la instancia más barata que funcione, y **apagar AWS cuando no se use** (`docs/guia-configuracion.md` §12 para desmontarlo).
- Con dinero real en una cartera pasiva no hace falta servidor: unas pocas órdenes al año se pueden poner a mano.
- Recomendación completa: `docs/paper.md` §11.

