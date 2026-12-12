# Guía de configuración: de cero a bot en paper

Guía para los propietarios del bot. No hace falta ser programador: sigue los pasos en orden y copia los comandos tal cual. Donde pone `<algo>` tienes que poner tu dato.

> **Aviso:** el backtest actual (`results/report.md`, `PLAN.md` §10) **no pasa** los criterios de validación. Esta guía sirve para montar el bot en **cuenta paper (dinero simulado)**. No pases a dinero real sin cumplir el paso 10.

> **Con 5.000 $: recomendación.** Dinero real solo en una cartera pasiva (60/40 o índice global). El intradía con CFD de QQQ, solo en paper para medir la ejecución. Las estrategias activas no son viables a este tamaño por los costes fijos (mínimo de 1 $ por orden ≈ 9 % del capital al año; AWS ≈ 8–10 % al año). Detalle en [paper §11](paper.md#11-cuenta-de-5000-) y [costes §7](costes.md#7-cuenta-de-5000-).

---

## 0. Qué vas a montar

Un servidor pequeño en Amazon Web Services (AWS, región Londres `eu-west-2`) que funciona 24 horas. Dentro corren tres piezas en Docker: **IB Gateway** (la conexión con tu cuenta de Interactive Brokers UK), el **bot** (se ejecuta solo de lunes a viernes a las 22:30 hora de Londres, después del cierre de EE. UU.) y un **panel web** para ver capital, posiciones y actividad. El servidor no tiene puertos abiertos a internet: entras con AWS Session Manager. Las contraseñas se guardan cifradas en AWS Parameter Store y la configuración normal en `/etc/trading-bot/app.env` dentro del servidor. Los avisos llegan por Telegram, incluido un vigilante que avisa si un día el bot no se ejecutó.

**Tiempo estimado:** 1–2 horas de trabajo tuyo, más 1–3 días de espera de IBKR (aprobación de cuenta y suscripciones de datos).

### 0.0 Modo IA (por defecto)

`BOT_STRATEGY=ai`: Claude propone operaciones una vez al día y el código fija tamaño, apalancamiento y stops. Pasos extra respecto al resto de la guía:

1. Crea una clave en <https://console.anthropic.com> (API keys) y pon un límite de gasto mensual.
2. En local: añade `ANTHROPIC_API_KEY=...` a `.env`. En AWS: guárdala como SecureString en `/trading-bot/ANTHROPIC_API_KEY` (igual que los secretos del §6) y reinicia el servicio.
3. Deja `BOT_MODE=dry-run` unos días y revisa "Decisiones de la IA" en el panel antes de pasar a paper.

Sin clave el bot no opera: registra el fallo, avisa por Telegram y no envía órdenes. Criterios para dar la prueba por buena: [preregistro_ia.md](preregistro_ia.md).

### 0.1 Modo pasivo (opcional)

Con 5.000 $ el análisis recomienda **pasivo** para dinero real, y es el modo por defecto (`BOT_STRATEGY=passive`; `lite` y `mark3` siguen disponibles).

- **Qué hace:** compra una cartera 60/40 (60 % `SPY` → `VUAA` en UCITS, 40 % `IEF` → `VDTY`) con acciones enteras **del propio ETF** (calculadas una sola vez con el precio de `VUAA`/`VDTY` en USD), dejando ≈1 % en efectivo para comisiones. Después solo rebalancea si algún peso se desvía más de ±5 puntos del objetivo o, como mínimo, una vez por año natural: en la **primera ejecución de cada año** (cualquier mes) si aún no hubo rebalanceo ese año. Órdenes de menos de 200 $ se omiten. Suelen ser 1–2 rebalanceos al año y costes casi nulos. Sin stops ni take profit.
- **Rebalanceo en dos fases:** si hay que vender, en esa ejecución solo se envían las ventas; las compras salen en la siguiente (cuando ya hay efectivo). Cada ejecución cancela las órdenes pendientes de los ETF pasivos (compras no ejecutadas, stops que quedaran de `mark3`/`lite`) y vuelve a planificar desde lo que realmente tienes en IBKR. El rebalanceo solo se da por cerrado (`last_rebalance`) cuando una ejecución posterior confirma que las compras se llenaron; si no, se reintenta.
- **IBKR manda:** las posiciones del bróker son la verdad; si la base de datos difiere, el bot las adopta con un aviso (no se para). Si tienes posiciones u órdenes en tickers **fuera** de `PASSIVE_WEIGHTS` (p. ej. al cambiar desde `mark3`), el bot no opera y avisa por Telegram; pon `PASSIVE_LIQUIDATE_OTHERS=yes` para que las cancele y venda primero.
- **Cambiar los pesos:** `PASSIVE_WEIGHTS` en `app.env` / `.env`, p. ej. `PASSIVE_WEIGHTS=SPY:1.0` para 100 % bolsa. Ojo: una cartera solo de acciones ha tenido caídas de −33 % o peores (2020, 2008 fue −50 %); el 60/40 cae bastante menos.
- **Seguridad:** en pasivo el kill switch automático (pérdida diaria / drawdown) **no vende**: vender en plena caída es justo el error que el pasivo evita. El archivo `KILL` manual (botón «Cerrar todo» del panel) cancela y vende todo **en la siguiente ejecución** (no al instante). Al borrar `KILL` («Reanudar»), la siguiente ejecución **vuelve a comprar** la cartera completa. `PAUSE` impide nuevas compras. **No compra por encima del efectivo disponible en la divisa del ETF** (USD para `VUAA`/`VDTY`): si tu efectivo está en GBP, el bot avisa y no compra; convierte GBP→USD manualmente en IBKR (no hace cambio de divisa automático).
- **¿Hace falta AWS?** Para este modo el servidor es excesivo: cuesta ≈8–10 % al año de 5.000 $, más que todo lo que ahorra. Es equivalente ejecutar el bot en local con Docker una vez por semana, cualquier día, también en fin de semana (usa los cierres de la última sesión completada): `docker compose run --rm bot python -m bot.live.runner --execute`, o incluso rebalancear a mano dos veces al año en la web de IBKR.

---

## 1. Interactive Brokers UK

### 1.1 Abrir la cuenta
1. Abre una cuenta de particular (*Individual*) en IBKR UK (interactivebrokers.co.uk) y espera la aprobación.
2. Decide la **divisa base** (GBP o EUR). El bot calcula en USD y convierte con el tipo de cambio de IBKR; cualquiera vale, pero apúntala, la necesitarás para revisar el panel.

### 1.2 Activar la cuenta paper
1. En el **Client Portal** → menú de usuario → *Settings* → *Paper Trading Account* → solicitarla.
2. IBKR te crea un **usuario paper distinto** (normalmente con prefijo distinto) y una contraseña propia. El número de cuenta paper empieza por **`DU`**.
3. Apunta el usuario y la contraseña paper. Son los que pondrás en el bot (paso 6). **No uses tu usuario real todavía.**
4. En *Settings* de la cuenta paper puedes compartir las suscripciones de datos de la cuenta real con la paper (*Share real-time market data with paper account*). Actívalo.

### 1.3 Acceso por API
IB Gateway (dentro de Docker) ya activa la API por su cuenta; no tienes que configurar nada en TWS. Solo comprueba que la cuenta no tiene la API bloqueada en *Settings → API* (debería estar permitido por defecto).

### 1.4 Permisos de trading
En Client Portal → *Settings* → *Trading Permissions*, solicita:
- **Stocks / ETFs – United Kingdom** (LSE).
- **Stocks / ETFs – Germany** (Xetra).
- (Opcional) **United States**: como cliente minorista UK casi seguro **no podrás comprar ETFs domiciliados en EE. UU.** (normativa PRIIPs/KID). Por eso el bot usa por defecto `IB_UNIVERSE=ucits` (equivalentes europeos).
- **CFDs** (para el intradía con CFD de QQQ, cuenta de 5.000 $): en *Trading Permissions* añade **CFDs**, tanto en la cuenta real como en la paper. Aviso de IBKR: el 58,9 % de las cuentas minoristas pierden dinero con CFDs). Necesitas también los datos de mercado de EE. UU. para QQQ (`docs/intraday.md` §8). En la cuenta paper, activa el intradía en el `.env` con:
  ```
  INTRADAY_ENABLED=yes
  INTRADAY_INSTRUMENT=QQQ_CFD
  ```
  (`QQQ_CFD` ya es el valor por defecto en `docker-compose.yml`; `INTRADAY_LEVERAGE` por defecto es 1). Solo paper: no actives `INTRADAY_ALLOW_LIVE`.

### 1.5 Suscripciones de datos de mercado
Client Portal → *Settings* → *Market Data Subscriptions*. Suscribe, como usuario **no profesional**:
- **LSE (UK) Level 1** — para los ETFs de Londres.
- **Xetra / Deutsche Börse Level 1** — para SXRT y EXS1.
- **US Securities Snapshot and Futures Value Bundle** — útil para tipos y referencias; opcional.

Precios aproximados en `docs/costes.md`. Sin estas suscripciones el bot no puede poner precio a los instrumentos y **se salta las órdenes**.

### 1.6 Verificar cada ticker UCITS
La tabla de equivalencias (`UCITS_MAP` en `bot/live/broker.py`) **no está verificada**. Entra en la cuenta paper (TWS o Client Portal), usa el buscador de contratos y comprueba para cada fila: que existe, el **mercado** (LSEETF / IBIS2) y la **divisa** (USD, GBP, GBX = peniques, o EUR). Rellena la tabla:

| Activo original | Símbolo UCITS | Mercado esperado | Divisa esperada | ¿Existe? | Mercado real | Divisa real | ¿Puedo comprar? |
|---|---|---|---|---|---|---|---|
| GLD (oro) | SGLN | LSEETF | USD | | | | |
| SLV (plata) | SSLN | LSEETF | USD | | | | |
| PPLT (platino) | SPLT | LSEETF | USD | | | | |
| CPER (cobre) | COPA | LSEETF | USD | | | | |
| USO (crudo WTI) | CRUD | LSEETF | USD | | | | |
| BNO (Brent) | BRNT | LSEETF | USD | | | | |
| SPY (S&P 500) | VUAA | LSEETF | USD | | | | |
| QQQ (Nasdaq 100) | CNDX | LSEETF | USD | | | | |
| IWM (Russell 2000) | R2US | LSEETF | USD | | | | |
| EWJ (Japón) | IJPN | LSEETF | USD | | | | |
| EEM (emergentes) | EIMI | LSEETF | USD | | | | |
| XLE (energía) | IUES | LSEETF | USD | | | | |
| XLK (tecnología) | IUIT | LSEETF | USD | | | | |
| XLF (financieras) | IUFS | LSEETF | USD | | | | |
| XLV (salud) | IUHC | LSEETF | USD | | | | |
| XLI (industriales) | XSIN | LSEETF | USD | | | | |
| XLU (utilities) | IUUS | LSEETF | USD | | | | |
| GDX (mineras oro) | GDX | LSEETF | USD | | | | |
| IEF (bonos del Tesoro EE. UU.) | VDTY | LSEETF | USD | | | | |
| TLT (bonos 20a+) | IDTL | LSEETF | USD | | | | |
| EZU (zona euro) | SXRT | IBIS2 | EUR | | | | |
| EWG (Alemania) | EXS1 | IBIS2 | EUR | | | | |

UNG, DBA, FXE, FXY, BTC-USD y ETH-USD no están en `UCITS_MAP` y el bot los ignora en modo UCITS. Si alguna fila es distinta, pásasela a quien mantenga el código para corregir `UCITS_MAP` **antes** de ejecutar órdenes.

---

## 2. Telegram (avisos)

1. En Telegram, abre un chat con **@BotFather** y envía `/newbot`. Elige nombre y usuario (debe acabar en `bot`).
2. BotFather te da un **token** del tipo `123456789:AA...`. Guárdalo: es secreto.
3. Abre un chat con tu bot nuevo y envíale cualquier mensaje (por ejemplo "hola").
4. Obtén tu **chat id** (sustituye `<TOKEN>`):

```bash
curl -s "https://api.telegram.org/bot<TOKEN>/getUpdates"
```

**Qué deberías ver:** un texto JSON con `"chat":{"id":123456789,...}`. Ese número es tu `TELEGRAM_CHAT_ID`. Si sale vacío (`"result":[]`), vuelve a escribir al bot y repite. Para un grupo: añade el bot al grupo, escribe algo, y el id será negativo (`-100...`).

---

## 3. AWS

### 3.1 Cuenta y usuario
1. Crea una cuenta en aws.amazon.com y activa la verificación en dos pasos (MFA) en el usuario raíz.
2. En la consola → **IAM** → *Users* → *Create user* (por ejemplo `trading-admin`). Asígnale la política **AdministratorAccess** (lo más sencillo; Terraform crea roles IAM, EC2, SSM, SNS, DLM y CloudWatch).
3. En ese usuario → *Security credentials* → *Create access key* → tipo *Command Line Interface*. Guarda el **Access key ID** y el **Secret access key**.

### 3.2 Instalar herramientas (Mac)
Si no tienes Homebrew, instálalo desde brew.sh. Luego:

```bash
brew install awscli
```

```bash
brew tap hashicorp/tap
```

```bash
brew install hashicorp/tap/terraform
```

```bash
brew install --cask session-manager-plugin
```

### 3.3 Configurar credenciales

```bash
aws configure
```

Responde: tu Access key ID, tu Secret access key, región **`eu-west-2`**, formato `json`. Comprueba:

```bash
aws sts get-caller-identity
```

**Qué deberías ver:** un JSON con tu `Account` y el `Arn` del usuario `trading-admin`.

```bash
terraform -version
```

**Qué deberías ver:** `Terraform v1.6` o superior.

### 3.4 Alerta de gasto
Consola → **Billing and Cost Management** → **Budgets** → *Create budget* → plantilla *Monthly cost budget* → importe **50 USD** → tu email. Te avisará si el gasto se dispara (lo normal son ~35 USD/mes, ver `docs/costes.md`).

---

## 4. Repositorio en GitHub

El servidor descarga el código con un `git clone` normal del valor `repo_url` (ver `infra/user_data.sh.tftpl`). **Ese clone no tiene credenciales**, así que **un repositorio privado falla** tal cual.

1. Crea un repositorio **privado** en GitHub (por ejemplo `Trading-bot`) y sube el código:

```bash
git remote add origin https://github.com/<tu-usuario>/Trading-bot.git
```

```bash
git push -u origin main
```

   `git push` necesita que tu ordenador esté autenticado en GitHub: lo más fácil es instalar la CLI de GitHub y ejecutar `gh auth login` (o usar un token personal como contraseña cuando te la pida).

2. Solución más sencilla para que el servidor pueda clonarlo: un **token de solo lectura**.
   - GitHub → *Settings* → *Developer settings* → *Fine-grained tokens* → *Generate new token*.
   - *Repository access*: solo `Trading-bot`. *Permissions* → *Contents*: **Read-only**. Caducidad: 1 año.
   - Copia el token (`github_pat_...`).
   - En el paso 5 usarás `repo_url = "https://x-access-token:<TOKEN>@github.com/<tu-usuario>/Trading-bot.git"`.

   **Ojo:** el token queda guardado en el estado de Terraform (`infra/terraform.tfstate`), en los datos de arranque del servidor (*user data*, visibles para quien tenga acceso a tu cuenta AWS) y en `/opt/trading-bot/.git/config`. Por eso debe ser de **solo lectura y de un solo repositorio**. No subas nunca `terraform.tfvars` ni `terraform.tfstate` a GitHub.

(Alternativa sin token: repositorio público. No lo recomendamos.)

---

## 5. Terraform: crear el servidor

1. Entra en la carpeta de infraestructura:

```bash
cd infra
```

2. Crea `terraform.tfvars` (cambia los valores `<...>`):

```bash
cat > terraform.tfvars <<'EOF'
repo_url     = "https://x-access-token:<TOKEN>@github.com/<tu-usuario>/Trading-bot.git"
repo_ref     = "main"
alert_email  = "<tu-email>"
bot_strategy = "lite"
bot_mode     = "dry-run"
trading_mode = "paper"
ib_universe  = "ucits"
# availability_zone = "eu-west-2a"  # por defecto; servidor y disco de datos viven aquí. NO lo cambies después.
# arch          = "x86_64"             # solo si IB Gateway no arranca en arm64
# domain        = "bot.ejemplo.com"    # opcional: panel público con HTTPS
# allowed_cidrs = ["<tu-ip>/32"]       # OBLIGATORIO si pones domain
EOF
```

Notas:
- `bot_mode` solo admite `dry-run` o `execute`; `trading_mode` solo `paper` o `live`.
- Si pones `domain`, Terraform **exige** `allowed_cidrs` (las IP que pueden ver el panel). `0.0.0.0/0` (todo internet) solo se acepta añadiendo `allow_world = true`. Sin `domain` no se abre ningún puerto. Con `domain`, el puerto **80** queda abierto a todo internet (solo para que Let's Encrypt emita el certificado y para redirigir a HTTPS) y el **443** (el panel) solo a `allowed_cidrs`.
- **Con `domain`**, tras el `terraform apply` crea en tu proveedor de DNS un **registro A** de ese dominio apuntando a la IP que muestra `terraform output public_ip`. Sin ese registro Caddy no puede obtener el certificado.
- Estos valores solo se usan **la primera vez** que arranca el servidor (se copian a `/etc/trading-bot/app.env`). Después, la configuración se cambia en ese fichero (paso 8.5).
- **Ojo:** cambiar `terraform.tfvars` más adelante y volver a hacer `terraform apply` puede **reemplazar el servidor** y reescribir `/etc/trading-bot/app.env` con estos valores, deshaciendo tus cambios manuales. Si pasa, vuelve a aplicarlos (el disco de datos se conserva).

3. Inicializa:

```bash
terraform init
```

**Qué deberías ver:** `Terraform has been successfully initialized!`

4. Revisa el plan:

```bash
terraform plan
```

**Qué deberías ver:** unos 14 recursos a crear (15 con dominio) (`to add`), **0 to destroy**.

5. Crea todo:

```bash
terraform apply
```

Escribe `yes`. Tarda 2–5 minutos.

**Qué crea:** una instancia EC2 `t4g.medium` (ARM, 4 GB) sin SSH; un disco de sistema de 20 GB y un disco de datos de 10 GB (base de datos del bot), los dos en la misma zona fija (`availability_zone`), con el disco de datos protegido contra borrado; copias diarias del disco de datos (se guardan 14); un rol IAM para Session Manager; una alarma de CloudWatch si el servidor deja de responder, con aviso por email (SNS). Si pusiste `alert_email`, **confirma el correo que te manda AWS**.

**Terraform ya no crea los secretos** (así sus valores no quedan en el fichero de estado). Los creas tú en el paso 6. Hasta entonces el servicio del bot **se niega a arrancar**: es lo esperado.

---

## 6. Secretos en Parameter Store

1. Muestra los comandos exactos (desde `infra`):

```bash
terraform output set_secret_commands
```

2. Ejecuta uno por secreto, sustituyendo el valor. **Empieza la línea con un espacio** para que no se guarde en el historial. Los valores no pueden contener comillas simples (`'`) ni saltos de línea.

```bash
 aws ssm put-parameter --overwrite --type SecureString --region eu-west-2 --name /trading-bot/TWS_USERID --value '<usuario-paper>'
```

```bash
 aws ssm put-parameter --overwrite --type SecureString --region eu-west-2 --name /trading-bot/TWS_PASSWORD --value '<contraseña-paper>'
```

```bash
 aws ssm put-parameter --overwrite --type SecureString --region eu-west-2 --name /trading-bot/TELEGRAM_TOKEN --value '<token-telegram>'
```

```bash
 aws ssm put-parameter --overwrite --type SecureString --region eu-west-2 --name /trading-bot/TELEGRAM_CHAT_ID --value '<chat-id>'
```

`TWS_USERID` y `TWS_PASSWORD` son obligatorios; los de Telegram, opcionales (pero muy recomendados: sin ellos no hay avisos). `DASH_PASS_HASH` solo hace falta (y entonces es obligatorio) si pusiste `domain`: es el hash bcrypt de la contraseña del panel (ver `docs/docker.md`).

3. **Aplicar los secretos.** Abre una consola en el servidor:

```bash
$(terraform output -raw shell_command)
```

Dentro del servidor, **espera a que termine el primer arranque** (instala Docker y clona el código; unos minutos):

```bash
sudo tail -f /var/log/trading-bot-init.log
```

Cuando el registro indique que ha terminado, pulsa `Ctrl+C`. Después reinicia el servicio (cada arranque vuelve a leer los secretos de Parameter Store; reiniciar el servidor entero no hace falta):

```bash
sudo systemctl restart trading-bot
```

Comprueba el registro:

```bash
sudo journalctl -u trading-bot | grep refresh-secrets
```

El **primer arranque construye la imagen** del bot y puede tardar **varios minutos**; ten paciencia antes de pasar al punto 4.

**Qué deberías ver:** `refresh-secrets: ok: .env and secrets refreshed from SSM`. Si ves `REFUSING to start: SSM parameter(s) still CHANGE_ME or unreadable: ...`, falta algún secreto obligatorio: créalo y repite el reinicio. Si ves `REFUSING to start: /srv/botdata is not the mounted data volume`, el disco de datos no está montado: no sigas y pide ayuda técnica.

4. Comprueba los contenedores:

```bash
cd /opt/trading-bot
```

```bash
sudo docker compose ps
```

Los tres (`ib-gateway`, `bot`, `dashboard`) deben salir `Up` (el panel, `healthy`). Escribe `exit` para salir.

> **Seguridad:** si tu servidor arrancó alguna vez con la versión antigua del script de arranque (anterior a la revisión de seguridad), los secretos pudieron quedar escritos en registros del servidor y de AWS. Cambia la contraseña de IBKR y el token de Telegram (`/revoke` en BotFather), guárdalos de nuevo (paso 6.2) y sustituye la instancia.

---

## 7. Abrir el panel

Desde tu ordenador (carpeta `infra`):

```bash
terraform output -raw dashboard_port_forward_command
```

Copia y ejecuta el comando que imprime. Tiene esta forma (con tu `instance_id`, que ves con `terraform output instance_id`):

```bash
aws ssm start-session --target <instance-id> --document-name AWS-StartPortForwardingSession --parameters portNumber=8501,localPortNumber=8501 --region eu-west-2
```

> **Cuenta paper:** en el Client Portal de IBKR (*Settings → Paper Trading Account → Reset*) ajusta el saldo de la cuenta paper al capital que piensas usar de verdad (p. ej. 10.000). Si no, el P&L y los límites de pérdida/drawdown no significan nada.

Deja esa ventana abierta y abre en el navegador **http://localhost:8501**.

**Qué muestra:** estado de la última ejecución como «hace X · fecha · N órdenes» (más modo, estrategia y errores), capital y drawdown frente al límite, curva de capital, posiciones abiertas con stops, registro de actividad y decisiones. En la barra lateral, **Controles** (cada botón pide marcar antes una casilla de confirmación):

- **⏸️ Pausar (sin nuevas entradas)**: el bot deja de abrir posiciones, pero sigue gestionando salidas, stops y take-profits. El estado pasa a **Pausado**.
- **🛑 Cerrar todo y parar**: en la **próxima ejecución** (22:30 Londres) cancela todas las órdenes, **vende a mercado todas las posiciones** y se queda parado. El estado pasa a **Parado**.
- **▶️ Reanudar**: quita la pausa o la parada.

Para cerrar, `Ctrl+C` en la ventana del túnel.

---

## 8. Primera ejecución manual

Entra al servidor y ve a la carpeta del bot:

```bash
$(terraform output -raw shell_command)
```

```bash
cd /opt/trading-bot
```

(La carpeta se puede leer sin `sudo`, pero los comandos `docker compose` sí necesitan `sudo`.)

### 8.1 Simulación (dry-run): no habla con IBKR

```bash
sudo docker compose exec bot python -m bot.live.runner --dry-run --strategy lite --db /data/bot.db
```

**Qué deberías ver:** líneas de log y al final `last_run {"status": ..., "mode": "dry-run", ...}`. El dry-run usa un broker **simulado**: no se conecta a IB Gateway, así que **no comprueba** ni la conexión ni la cuenta.

### 8.2 Cuenta paper: envía órdenes a la cuenta paper (DU...)

```bash
sudo docker compose exec bot python -m bot.live.runner --execute --strategy lite --db /data/bot.db
```

**Qué deberías ver:** `connected to IB ib-gateway:4004` y, si toca operar, órdenes `sent`. Compruébalas en TWS / Client Portal de la cuenta paper. El bot se niega (código 4) si la cuenta no empieza por `DU`: es una protección.

Se puede lanzar **a cualquier hora**: si el mercado está abierto, el bot ignora la vela de hoy (aún sin cerrar) y decide con la de ayer. Aun así, lo recomendable es hacerlo **después de las 22:00 (hora de Londres)**, con la sesión de hoy ya cerrada.

Nota: si el día ya se procesó, verás `already processed` y no hace nada; en festivos de la bolsa de Nueva York (NYSE) verás `not a US session`. Es normal.

### 8.3 Ver el código de salida

```bash
echo $?
```

| Código | Significado |
|---|---|
| 0 | Correcto (o nada que hacer: fin de semana / festivo NYSE / ya procesado) |
| 1 | **Error / conexión**: fallo inesperado o no se pudo conectar a IB Gateway. El panel muestra estado `error` |
| 2 | **Parada (KILL)**: fichero de parada o límite de pérdida/drawdown. Ha cancelado y cerrado todo |
| 3 | **Descuadre**: las posiciones del bot no coinciden con las de IBKR. Para |
| 4 | **Rechazado por seguridad**: configuración inválida (p. ej. `BOT_MODE` distinto de `dry-run`/`execute`), cuenta no `DU`, o intento de operar en real sin cumplir todas las condiciones del paso 10 |
| 5 | **Datos obsoletos**: la última vela no es la última sesión. Para |

Todo rechazo queda registrado en el panel (última ejecución) y se avisa por Telegram.

### 8.4 Logs

```bash
sudo docker compose logs --tail=200 bot
```

```bash
sudo docker compose logs --tail=200 ib-gateway
```

```bash
sudo journalctl -u trading-bot -n 100
```

```bash
sudo cat /var/log/trading-bot-init.log
```

(el penúltimo muestra los arranques del servicio y la lectura de secretos; el último es el registro del primer arranque del servidor, sin secretos).

### 8.5 Activar las ejecuciones automáticas en la cuenta paper
Por defecto el cron corre en `dry-run` (simulado, sin IBKR). La configuración no secreta está en `/etc/trading-bot/app.env`. **No** edites `/opt/trading-bot/.env`: se regenera en cada arranque. Abre el fichero:

```bash
nano /etc/trading-bot/app.env
```

Cambia la línea a `BOT_MODE=execute` y deja `TRADING_MODE=paper` e `IB_PORT=4004`. Guarda (`Ctrl+O`, `Enter`, `Ctrl+X`) y aplica:

```bash
sudo systemctl restart trading-bot
```

En ese fichero también puedes poner `HEALTHCHECK_URL=<url>` (por ejemplo de healthchecks.io): el bot visita esa dirección tras cada ejecución correcta, y ese servicio te avisa si un día no llega (por ejemplo, si el servidor está caído).

---

## 9. Operación diaria y semanal

- **Cada día (2 min):** abre el panel o mira Telegram. El bot avisa de errores, `STOP` y `KILL SWITCH`. Además, a las **23:30 (Londres) de lunes a viernes** un vigilante (*watchdog*) comprueba que la ejecución de las 22:30 se hizo y terminó bien; si no, manda un aviso `WATCHDOG: ...` por Telegram.
- **Festivos:** el bot usa el calendario de la bolsa de Nueva York (NYSE); en festivos no opera y no lo cuenta como error.
- **Cada semana:** revisa posiciones del panel contra las de IBKR.
- **2FA semanal (solo cuenta real):** IB Gateway se reinicia a diario y obliga a volver a iniciar sesión cada semana (domingo). Con cuenta real tendrás que **aprobar la notificación en la app IBKR Mobile**; si no, el bot pierde la conexión. La cuenta paper normalmente no lo pide.
- **Pausar** (no abre posiciones nuevas, sigue gestionando las abiertas): botón del panel, o en el servidor:

```bash
sudo docker compose exec bot touch /data/PAUSE
```

- **Cerrar todo y parar:** botón del panel, o en el servidor:

```bash
sudo docker compose exec bot touch /data/KILL
```

En la siguiente ejecución cancela todo, vende todas las posiciones y se detiene (código 2). Superar el límite de pérdida diaria o de drawdown crea el mismo fichero.

- **Reanudar** (quita pausa y parada): botón del panel, o:

```bash
sudo docker compose exec bot rm -f /data/PAUSE /data/KILL
```

- **Apagar todo sin cerrar posiciones** (parada técnica):

```bash
sudo systemctl stop trading-bot
```

(Para volver a encenderlo: `sudo systemctl start trading-bot`.)

- **Actualizar el código:**

```bash
cd /opt/trading-bot
```

```bash
sudo git pull
```

```bash
sudo install -m 700 deploy/refresh-secrets.sh bin/refresh-secrets.sh
```

```bash
sudo systemctl restart trading-bot
```

(El reinicio vuelve a leer los secretos, reconstruye la imagen y recrea los contenedores.)

---

## 10. Pasar de paper a dinero real

> **ADVERTENCIA:** con dinero real puedes perder todo el capital invertido. El backtest actual **no pasa** la validación (Sharpe fuera de muestra 0,56, peor que comprar y mantener). Solo debería usarse una variante que haya pasado la Fase 2 de `PLAN.md`. Esto no es asesoramiento financiero.

**Criterios mínimos (PLAN.md §7):**
1. Fase 2 superada por la variante que se va a usar (Sharpe fuera de muestra ≥ 0,8, ≥200 operaciones, estable con parámetros ±20 %, bate a las referencias).
2. **≥3 meses** en la cuenta paper (`BOT_MODE=execute` + `TRADING_MODE=paper`) con desviación pequeña y explicable frente al backtest del mismo periodo. El dry-run **no cuenta**: no habla con IBKR.
3. **Cero errores operativos en el último mes** (sin códigos 3/4/5 no explicados, sin descuadres, sin avisos del watchdog).
4. Todos los tickers del paso 1.6 verificados.
5. Empezar con capital que se pueda perder entero, **sin apalancamiento**, durante ≥3 meses (Fase 4).

**Operar en real exige las cuatro cosas a la vez:** `BOT_MODE=execute`, `TRADING_MODE=live`, `IB_PORT=4003` y `BOT_ALLOW_LIVE=yes`. Casi cualquier combinación incoherente se rechaza (código 4) y avisa. Excepción: `TRADING_MODE=paper` con `IB_PORT=4003` y `BOT_ALLOW_LIVE=yes` pasa las comprobaciones pero no logra conectar (el gateway en paper no escucha en 4003) y termina con **código 1** (error de conexión).

**Checklist exacta de cambios:**
1. Guarda el **usuario y contraseña reales** en `/trading-bot/TWS_USERID` y `/trading-bot/TWS_PASSWORD` (paso 6.2).
2. En `/etc/trading-bot/app.env` pon `TRADING_MODE=live`, `IB_PORT=4003` y **`BOT_MODE=dry-run`** (de momento). Aplica con `sudo systemctl restart trading-bot`, aprueba el 2FA en IBKR Mobile y comprueba en `sudo docker compose logs ib-gateway` que el gateway inicia sesión.
3. En el mismo fichero cambia a `BOT_MODE=execute` y `BOT_ALLOW_LIVE=yes`. Aplica con `sudo systemctl restart trading-bot`.
4. Confirma que llegan los avisos de Telegram (y el watchdog de las 23:30) y que sabes usar Pausar y Cerrar todo.
5. Recomendado: pon un límite de capital pequeño en la cuenta real (la que se pueda perder).

---

## 11. Solución de problemas

| Síntoma | Causa probable | Arreglo |
|---|---|---|
| `journalctl` dice `REFUSING to start: ... CHANGE_ME or unreadable` | Falta un secreto obligatorio | Paso 6.2 y `sudo systemctl restart trading-bot` |
| `journalctl` dice `REFUSING to start: ... not the mounted data volume` | El disco de datos no está montado | No fuerces el arranque; pide ayuda técnica |
| `IB connect 1/10 ... failed` en logs del bot | IB Gateway aún arrancando o credenciales mal | Espera 2–3 min; `sudo docker compose logs ib-gateway`; revisa secretos (paso 6) |
| Gateway se queda esperando login / se reinicia en bucle | 2FA sin aprobar (cuenta real) o usuario real con `TRADING_MODE=paper` | Aprueba en IBKR Mobile; usa el usuario paper con `TRADING_MODE=paper` |
| Gateway no arranca en el servidor ARM | Imagen sin soporte arm64 | `arch = "x86_64"` en `terraform.tfvars` y `terraform apply` (reemplaza la instancia; el disco de datos se conserva) |
| Código **5**, aviso `STOP: stale data` | Yahoo Finance no ha publicado aún la vela del día, o falla la descarga | Vuelve a lanzarlo más tarde (paso 8.2). Si se repite varios días, revisar la fuente de datos |
| Código **3**, `DB vs broker mismatch` | Alguien operó a mano en la cuenta, o una orden se ejecutó parcialmente | No operes a mano en la cuenta del bot. Compara panel e IBKR; corrige con ayuda técnica antes de reanudar |
| Código **2**, `KILL SWITCH` | Fichero KILL o límite de pérdida diaria/drawdown superado | Revisa qué pasó. Para reanudar: botón ▶️ Reanudar o `sudo docker compose exec bot rm -f /data/KILL` |
| Código **4**, `refused` | `BOT_MODE` inválido, cuenta no `DU`, o configuración de real incompleta/incoherente | En paper: usuario paper, `TRADING_MODE=paper`, `IB_PORT=4004`. En real: paso 10 |
| Aviso `WATCHDOG: ...` a las 23:30 | La ejecución de las 22:30 no se hizo o falló | Mira el panel y `sudo docker compose logs --tail=200 bot` |
| Log dice que no puede cualificar un contrato / ticker | Símbolo, mercado o divisa de `UCITS_MAP` incorrectos, o falta permiso de trading | Verifica la fila (paso 1.6) y pide corregir el mapa; revisa permisos (1.4) |
| Órdenes omitidas por falta de precio | Sin suscripción de datos LSE/Xetra, o no compartida con la cuenta paper | Suscríbete (1.5) y activa compartir datos con paper (1.2) |
| El panel no abre en localhost:8501 | Túnel cerrado o falta el plugin | Reabre el comando del paso 7; instala `session-manager-plugin` |
| `git clone` falla en `/var/log/trading-bot-init.log` | Repo privado sin token o token caducado | Paso 4: token de solo lectura en `repo_url` y `terraform apply` |
| `terraform plan` falla pidiendo `allowed_cidrs` | Pusiste `domain` sin lista de IP | Añade `allowed_cidrs = ["<tu-ip>/32"]` |

---

## 12. Desmontar todo

1. Para el bot y, si es cuenta real, cierra posiciones (Cerrar todo y parar, paso 9) y espera a la ejecución siguiente.
2. Haz una copia final del disco de datos:

```bash
aws ec2 create-snapshot --region eu-west-2 --description "trading-bot final" --volume-id $(aws ec2 describe-volumes --region eu-west-2 --filters Name=tag:Name,Values=trading-bot-data --query 'Volumes[0].VolumeId' --output text)
```

**Qué deberías ver:** un JSON con `"SnapshotId": "snap-..."` y `"State": "pending"`.

3. El disco de datos está protegido (`prevent_destroy = true`), así que `terraform destroy` falla a propósito. Abre `infra/main.tf`, busca el recurso `aws_ebs_volume.data` y borra la línea `prevent_destroy = true`.
4. Borra la infraestructura (desde `infra`):

```bash
terraform destroy
```

Escribe `yes`.

5. Borra los secretos (Terraform no los gestiona), uno por uno:

```bash
aws ssm delete-parameter --region eu-west-2 --name /trading-bot/TWS_USERID
```

```bash
aws ssm delete-parameter --region eu-west-2 --name /trading-bot/TWS_PASSWORD
```

```bash
aws ssm delete-parameter --region eu-west-2 --name /trading-bot/TELEGRAM_TOKEN
```

```bash
aws ssm delete-parameter --region eu-west-2 --name /trading-bot/TELEGRAM_CHAT_ID
```

(y `/trading-bot/DASH_PASS_HASH` si lo creaste).

6. Las copias (snapshots) **siguen existiendo y cobrándose** (céntimos al mes). Bórralas en la consola EC2 → *Snapshots* cuando ya no las quieras. Revoca también el token de GitHub y la clave de acceso de AWS si no los vas a usar.

## Voltarget (volatilidad objetivo Nasdaq-100)

`BOT_STRATEGY=voltarget` reutiliza el camino pasivo (ventas→compras en dos fases, IBKR manda, acciones enteras, kill por drawdown solo vía `VOLTARGET_KILL_DD`, dry-run por defecto). Cada semana (`bot.voltarget.is_rebalance_day`) calcula L = min(tope, 20 % / vol anualizada 20 d de QQQ) y reparte entre QQQ (1x) y TQQQ (3x) con w1 + 3·w3 = L; si L < 1 el resto queda en efectivo. Sin historial suficiente no opera. `VOLTARGET_MAX_LEV` (0–3, defecto 3) limita L; un valor inválido hace que el runner se niegue a arrancar. El último L y pesos quedan en `meta.voltarget_last`.

- Cadencia: se decide en la última sesión de la semana ISO (viernes, o jueves si el viernes es festivo), anclada en la fecha de la última DECISIÓN (`meta.voltarget_last.date`), no de los fills. En día de rebalanceo siempre se recalcula L (sustituye a un rebalanceo pendiente); un pendiente de >= 7 días se descarta con un evento. Si la última barra de QQQ no es la última sesión completada, no opera.
- Kill por drawdown: `VOLTARGET_KILL_DD` (defecto 0.40, fracción desde el máximo de equity) liquida y crea el fichero KILL. Con `--execute` el runner se niega si `VOLTARGET_MAX_LEV` no está definida explícitamente.
- `--dry-run` NO verifica los contratos QQQ3/CNDX (usa un broker simulado) y usa precios proxy, así que las cantidades de las líneas UCITS no son representativas; el resumen indica si hoy es día de rebalanceo según `voltarget_last`. Antes de cualquier `--execute` en paper, comprueba a mano en TWS/IB que QQQ3 resuelve a "WisdomTree NASDAQ 100 3x Daily Leveraged", línea USD en LSE (LQQ3 es la línea GBX), y que la cuenta tiene permiso de productos complejos/apalancados.
- Limitaciones heredadas de passive: los límites de compra sobre el cierre previo de LSE pueden no ejecutarse (el rebalanceo sigue pendiente y se reintenta); las posiciones se emparejan solo por símbolo (no mantengas otra línea QQQ3/CNDX de otro mercado en la misma cuenta).
- Prueba: `BOT_STRATEGY=voltarget .venv/bin/python -m bot.live.runner --dry-run` (PaperBroker simulado, no envía nada).
- Con `IB_UNIVERSE=ucits`, TQQQ → QQQ3 (LSE, USD): **contrato SIN verificar** en IB; compruébalo con un dry-run en la cuenta paper antes de `--execute`. Los ETP apalancados pueden requerir el permiso de productos complejos de IBKR.
- Es beta del Nasdaq con freno de volatilidad, no una ventaja validada.
