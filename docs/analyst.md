# analyst

Instrumento de **medida** (forward test) de un analista de IA en sesion extendida de EEUU. **No opera**: no hay ordenes
ni endpoint de trading; solo GET de datos de Alpaca y, opcionalmente, un POST a un LLM. **No es consejo financiero.**

## Que mide
La investigacion (`results/afterhours_collateral.md`) encontro que cuando un LIDER grande se mueve >= 4% (anormal vs SPY)
en extendido, sus acciones relacionadas siguen en la misma direccion hasta la apertura de las 09:30, despacio tras el
cierre. Un test ciego (`data/ai_analyst/`) mostro que un LLM elige candidatos mejores que "todos". Aqui el analista juzga en
vivo, **cada juicio se registra antes del resultado** y a la manana siguiente se puntua contra el baseline mecanico
("todos los candidatos, en la direccion del lider"). La situacion tiene los mismos campos que `scripts/ai_analyst_tasks.py`.
Candidatos: peers del ultimo `peers_*.csv` (`python -m bot.collateral peers`, max. 5 sesiones) con corr >= 0.45
("high correlation" >= 0.60, resto "moderate correlation"), como en el estudio.

## Rutina nocturna (hora de Madrid)
| Paso | Comando | Madrid normal | Semanas con horario distinto* |
|---|---|---|---|
| Peers (1 vez al dia) | `python -m bot.collateral peers` | antes de las 22:00 | igual |
| After-hours | `python -m bot.analyst watch` | 22:02-02:00 | 21:02-01:00 |
| Pre-market | `python -m bot.analyst watch` | 10:00-15:25 | 09:00-14:25 |
| Puntuar | `python -m bot.analyst score` | despues de 15:50 del dia siguiente | despues de 14:50 |
| Informe | `python -m bot.analyst report` | cuando se quiera | |

*EEUU cambia de hora ~2-3 semanas antes que Europa en marzo y ~1 semana despues en octubre/noviembre: en esas semanas la
diferencia es 5 h en vez de 6 h. Las ventanas se miden siempre en hora de Nueva York (16:02-20:00 y 04:00-09:25).
`watch` sin `--once` repite cada 60 s hasta cerrar la ventana (<= 55 peticiones/min). En after-hours la "fecha de evento" es la
**siguiente** sesion. `score` espera a que el SIP (15 min de retraso) tenga las barras de 09:30-09:35 (>= 09:52 NY).
`--force` ignora los limites horarios (filas `forced=1`, fuera del informe). Un disparo por lider y noche.

## Datos con 15 min de retraso
El SIP gratuito llega con 15 min de retraso: el juicio se hace con precios de hace 15 min (`data_delay_min`, y `asof_utc`
= ultima barra vista). En el estudio, tras 15 min de la senal en after-hours aun quedaba sin realizar ~la mitad del efecto,
asi que el instrumento mide algo alcanzable, pero el efecto restante es menor que en el estudio. La entrada puntuada es la
primera barra >= asof + 2 min (como en el test ciego), no un precio ejecutable.

## Backends (`--backend`, por defecto el primero disponible)
- `anthropic`: si existe `ANTHROPIC_API_KEY`; modelo `PARAMS["anthropic_model"]` (claude-sonnet-5-5), temperatura 0. Solo se
  envian las instrucciones y el JSON de la situacion.
- `ollama`: `http://localhost:11434`, modelo `PARAMS["ollama_model"]` (qwen2.5:7b; hay que tenerlo descargado), JSON, temp. 0.
- `file`: escribe `data/analyst/pending/<fecha>_<lider>.json` (situacion) y `.txt` (prompt + hash) y registra `pending`.
  El analista (p. ej. una sesion de Claude) responde un JSON con `event_date`, `leader`, `situation_hash`, `thesis`,
  `verdicts` y opcional `model`; luego `python -m bot.analyst ingest veredicto.json` anade filas nuevas (nada se actualiza).
  Se rechaza si el hash no coincide, si ya se ingirio, o si llega despues de las 09:25 NY del dia del evento.
Si el LLM falla o devuelve JSON invalido, todas las filas quedan `error`; candidatos que falten -> `skip`.

## Replay
`watch --date 2026-11-05 --at 16:30 --once` repite esa noche (fecha NY del reloj; evento = sesion siguiente) usando solo
barras y titulares <= esa hora (sin retraso). Filas `replay=1` en `data/analyst/replay.db`, nunca en el ledger real.
Los peers son los del fichero mas reciente (correlaciones con algo de look-ahead). `score --date <fecha del evento>`.

## Leer el informe
`report [--include-replay] [--db ...]` verifica las cadenas hash (sale con codigo != 0 si estan rotas) y muestra, **bruto,
sin costes ni horquilla**, la media en bps SPY-anormal (con signo del lider) y la t agrupada por noche para: baseline
(todos), analista `with`, `skip`, `against` (signo cambiado) y la diferencia `with - skip` dentro del mismo disparo; total y
por sesion. Con menos de 20 noches: "muestra insuficiente". Las filas `no_fill` (sin barra tras asof+2 min) no entran.

## Criterio pre-registrado (no evaluar antes de 40 noches con al menos un "with")
El analista aporta valor si la diferencia `with - skip` es > 0 con t agrupada por noche > 2 **y** la media de `with` supera
60 bps brutos (coste aproximado de cruzar una horquilla de extendido una vez y salir en la subasta).

## Aviso (7 dic 2026)

Las cifras retrospectivas fuera de horario (+93 / +239 bps) estaban infladas por seleccion con informacion futura
(ver `docs/plan_lunes.md`). Base esperada limpia: ~0 a +15 bps brutos. Esta herramienta no usa ese filtro: su
registro hacia delante es valido. El criterio de arriba no cambia.
