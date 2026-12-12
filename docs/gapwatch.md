# gapwatch

Instrumento de **forward test** (solo observa, puntua y registra; ver regla dura abajo).

## Hipotesis
Los gaps overnight **sin causa informativa** revierten intradia; los gaps **con causa** no.
Se falsea si, con los criterios pre-registrados, el brazo `no_cause` (lado largo, tras costes) no tiene media > 0
con t > 2 agrupado por sesion, o si no supera al brazo `cause`.

## REGLA DURA
Nunca opera: ni paper ni real, ninguna orden, ningun endpoint de trading (solo el GET de listado `/v2/assets`).

## Comandos (`python -m bot.gapwatch ...`)
- `universe`: una vez al dia, antes de la apertura (p. ej. 14:00 Madrid). Crea `data/gapwatch/universe_YYYY-MM-DD.csv`
  (acciones NYSE/NASDAQ/AMEX, mediana 20d de volumen en $ >= 5e6, cierre >= 5; se excluyen por nombre ETF/ETN/Trust/Fund/
  ProShares/Direxion/2X/3X/Leveraged/Inverse/Warrant/Unit/Right, palabra completa; columna `is_adr`). El fichero solo
  aporta lista de simbolos y liquidez: `scan` lo rechaza si tiene mas de 5 sesiones.
- `scan`: entre 09:46 y 11:00 NY (09:31 + retraso de datos de 15 min). Fuera de ventana se niega salvo `--force`
  (`--force` solo anula la hora; en dia sin sesion se niega siempre). Las filas forzadas llevan `forced=1` y quedan fuera
  de la muestra pre-registrada (aun asi, usar `--db` temporal). El cierre previo se descarga en el scan (barra diaria,
  mismo `adjustment` y feed que la barra de 09:30); |gap| > 40% se pone en cuarentena (se cuenta y se imprime). El feed se
  elige una vez por ejecucion (sip; iex solo si Alpaca rechaza SIP reciente). Si la sesion ya tiene senales, un segundo
  scan no escribe nada. Imprime la cabeza de la cadena de `signals`. Ejecutar a las ~15:50 Madrid
  (14:50 en las semanas en que EEUU y Europa tienen horario de verano distinto: EEUU cambia ~2 semanas
  antes en marzo y ~1 semana despues en octubre/noviembre).
- `score`: despues del cierre (p. ej. 23:00 Madrid o al dia siguiente). Puntua senales cuya sesion ya termino.
- `report [--verify]`: escribe `results/gapwatch_report.md`; `--verify` recomputa las dos cadenas hash y, si alguna
  falla, sale con codigo != 0 sin veredicto.

## Limitacion clave: datos con retraso
En el plan gratuito de Alpaca el tiempo real es solo IEX y SIP llega con 15 min de retraso. La senal se registra
~15 min **despues** de la entrada hipotetica (09:35). El ledger prueba que la decision se tomo antes de las salidas de
12:00 y 15:55, pero **no** antes de la entrada. SIP en tiempo real (plan de pago) elimina esa brecha.
Para evitar look-ahead, la comprobacion de causa solo usa titulares y filings con marca de tiempo <= 09:35:00 NY.

## Campos de `signals`
`created_utc`/`scan_time_utc` momento del scan; `info_cutoff_utc` corte de informacion (09:35 NY);
`feed_used` sip o iex (fallback si SIP se rechaza); `prev_close`; `ref_price` open de la barra de 09:30;
`gap` = ref/prev_close-1; `abn_gap` = gap menos gap de SPY; `median_dollar_vol`; `arm` `cause`/`no_cause`;
`n_headlines`, `headlines_json` (hasta 10, con hora y fuente); `market_wide` (mediana del gap del universo > 1%);
`sec_checked` (si se consulto SEC; requiere `SEC_USER_AGENT` y el mapa simbolo->CIK `data/gapwatch/cik_map.json`),
`sec_filings_json`; `llm_json` veredicto opcional (requiere `ANTHROPIC_API_KEY`, solo sobre titulares);
`llm_used`/`llm_error` (sin titulares no se llama al LLM: `no_cause` por regla; temperatura 0, timeout 30 s);
`is_adr` (registrado pero fuera de la muestra); `forced`; `params_json`, `params_hash` (sha256 de criterios + tabla de
costes + PARAMS), `rule_version`; triggers que abortan UPDATE/DELETE en ambas tablas; `prev_hash`/`row_hash` = sha256(prev_hash + JSON canonico) (cadena a prueba de
manipulacion; las filas nunca se actualizan). Un unico signal por (sesion, simbolo).
Regla de brazo: `cause` si hay mercado en bloque, filing SEC, o veredicto LLM de noticia con confianza >= 0.6; sin LLM,
si algun titular no es una mera descripcion del movimiento. Si no, `no_cause`. Solo cuentan como filing los formularios
8-K, 6-K, 10-Q, 10-K, SC TO-T, SC TO-I y 425 (y sus /A).

## Campos de `outcomes` (cadena propia)
`signal_hash` = row_hash de la senal (entra en el hash de la fila). Entradas/salidas usan la primera barra en [t, t+5 min];
la salida final es cierre - 5 min (cierre del calendario; 12:55 en medias sesiones). Sin datos de minuto (simbolo o SPY)
no se escribe resultado (se puntua mas tarde); el informe cuenta las senales sin puntuar por brazo. La direccion del fade
sale del signo del gap anormal (la variable de seleccion).
Retornos **fade** (contra el gap; reversion positiva) con entrada en el open de 09:35 (y 09:31 de referencia) y salida
en el open de 10:30, 12:00, 15:55; `abn_*` = fade menos el de SPY; `mae`/`mfe` = peor/mejor excursion de la
posicion desde 09:35; `spread_bps` = spread cotizado mediano 09:35-09:36 (null si el endpoint no lo da; el informe
usa entonces un coste por tramo de liquidez).

## Criterios pre-registrados (evaluacion unica)
El veredicto se evalua **una sola vez**, sobre las primeras 60 sesiones (por fecha) de senales no forzadas y no ADR.
Antes de existir la sesion 60 el informe solo da estadisticas descriptivas y "insufficient evidence, keep collecting".
Desde entonces el veredicto usa exactamente esas 60 sesiones y no cambia (las sesiones posteriores no entran). Se rechaza
si la muestra evaluada tiene mas de un `params_hash`.
Criterios: >= 300 senales `no_cause`; `no_cause` lado largo (gap anormal bajista) con media neta > 0 y t > 2 (agrupado
por fecha); diferencia `no_cause` - `cause` > 0 sobre la misma poblacion larga (se imprime su t agrupado por dia).
Resultado: `CUMPLIDOS` o `NO CUMPLIDOS`.

## Limitaciones
IEX/SIP con retraso; SPY como unico ajuste de mercado; cobertura de noticias de Alpaca incompleta; el LLM solo ve
titulares; sin SEC no hay filings; costes por spread cotizado, sin impacto ni disponibilidad de short.
