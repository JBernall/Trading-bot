# collateral

Instrumento de medida (forward test) de la tesis del "dano colateral": cuando un valor grande y muy seguido (LIDER) abre con un gap
anormal grande (|gap - gap SPY| >= 5%), lista sus valores relacionados (PEERS), que han hecho, y lo registra para puntuarlo despues.

**No es** una estrategia ni consejo de inversion. **No opera**: nunca coloca, modifica ni cancela ordenes; solo hace GET de datos de
mercado de Alpaca. Un humano lee la salida. Reutiliza de `bot/gapwatch.py` el entorno, el calendario, el feed (SIP con respaldo IEX),
las noticias y el ledger SQLite encadenado por hash (solo anadir; triggers contra UPDATE/DELETE).

## Rutina diaria (hora de Madrid)
1. **`python -m bot.gapwatch universe`** (necesario antes; el universo no puede tener mas de 5 sesiones) y despues
   **`python -m bot.collateral peers`**: fin de semana o antes de la apertura. Escribe `data/collateral/peers_<fecha>.csv`
   (correlacion de retornos diarios anormales vs SPY, 250 sesiones, top 10 con corr >= 0.3, y beta del peer sobre el lider).
   `scan` rechaza un fichero de peers de mas de 5 sesiones.
2. **`python -m bot.collateral scan`** hacia las **15:50** (09:50 NY). En las semanas en que difieren los cambios de hora EEUU/UE
   (finales de marzo, y finales de octubre a principios de noviembre) la apertura es una hora antes en Madrid: **14:50**.
   Ventana valida 09:46-11:00 NY. `--force` solo salta la ventana horaria, nunca un dia sin sesion; esas filas quedan marcadas y se
   excluyen del informe. Un segundo scan del mismo dia no escribe nada.
3. **`python -m bot.collateral score`** despues de las **22:15** (cierre 16:00 NY + margen). Necesita ademas el cierre de la sesion
   siguiente (retorno cierre->cierre siguiente), asi que cada senal se puntua cuando existe ese cierre; sin datos de minuto no se escribe nada.
4. **`python -m bot.collateral report --verify`**: verifica las dos cadenas (sale con error si estan rotas, sin estadisticas).

## Aviso: datos con 15 minutos de retraso
Con la cuenta gratuita, SIP no esta disponible para datos recientes y se usa IEX (menos volumen, barras de 1 min mas ralas). Por eso el
scan no corre antes de 09:46 NY y los titulares se cortan a 09:35 NY. Un peer sin barra de 09:30 simplemente no aparece.

## Como leer la tabla
Por lider: gap bruto y anormal, hasta 3 titulares (<= 09:35 NY) y los peers ordenados por |esperado - real|.
- **gap anorm.**: gap del peer menos gap de SPY. **esperado** = beta x gap anormal del lider.
- **clase**: UNDER (|real| < 0.5|esperado| o signo contrario), IN-LINE, OVER (> 1.5|esperado|, mismo signo).
- **titulares**: noticias propias del peer hasta 09:35; si hay, su movimiento tiene causa propia (el informe las excluye).
- Un peer de varios lideres se asigna al de mayor |gap|.

El informe da, por direccion del lider (down/up) x clase, n, sesiones, media y t agrupado por dia del retorno anormal 09:35->cierre con
signo del lider (positivo = el peer siguio al lider). **Bruto, sin costes.** Con menos de 20 sesiones: "muestra insuficiente". No hay
veredicto aprobado/suspenso: la tesis aun no tiene regla pre-registrada.

## Replay (probar sin esperar al mercado)
`scan --date YYYY-MM-DD [--db RUTA]` y `score --date YYYY-MM-DD [--db RUTA]` tratan esa sesion pasada (debe ser sesion real) como "hoy",
con el mismo codigo que en vivo (cierre previo, barra de 09:30, titulares <= 09:35 NY, mismo corte de informacion), ignorando la ventana
horaria. Usa el fichero de peers mas reciente (no hay peers puntuales del pasado), asi que hay sesgo de look-ahead en los peers. Las filas
llevan `replay=1` (dentro del hash), la BD por defecto es `data/collateral/replay.db` (nunca el ledger real) y `report` las excluye salvo
`--include-replay`. Una sesion solo se puntua cuando existe el cierre de la siguiente; `score` hace una peticion de minutos por simbolo y
Alpaca limita por minuto (HTTP 429 con reintento y espera exponencial): ~4-5 min por sesion; `scan` ~14 s.
