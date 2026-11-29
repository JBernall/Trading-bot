# Guía de configuración: de cero a bot en paper

Guía para los propietarios del bot. No hace falta ser programador: sigue los pasos en orden y copia los comandos tal cual. Donde pone `<algo>` tienes que poner tu dato.

> **Aviso:** el backtest actual (`results/report.md`, `PLAN.md` §10) **no pasa** los criterios de validación. Esta guía sirve para montar el bot en **cuenta paper (dinero simulado)**. No pases a dinero real sin cumplir el paso 10.

---

## 0. Qué vas a montar

Un servidor pequeño en Amazon Web Services (AWS, región Londres `eu-west-2`) que funciona 24 horas. Dentro corren tres piezas en Docker: **IB Gateway** (la conexión con tu cuenta de Interactive Brokers UK), el **bot** (se ejecuta solo de lunes a viernes a las 22:30 hora de Londres, después del cierre de EE. UU.) y un **panel web** para ver capital, posiciones y actividad. El servidor no tiene puertos abiertos a internet: entras con AWS Session Manager. Las contraseñas se guardan cifradas en AWS Parameter Store. Los avisos llegan por Telegram.

**Tiempo estimado:** 1–2 horas de trabajo tuyo, más 1–3 días de espera de IBKR (aprobación de cuenta y suscripciones de datos).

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
| SPY (S&P 500) | CSPX | LSEETF | USD | | | | |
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
| IEF (bonos 7-10a) | IBTM | LSEETF | USD | | | | |
| TLT (bonos 20a+) | IDTL | LSEETF | USD | | | | |
| EZU (zona euro) | SXRT | IBIS2 | EUR | | | | |
| EWG (Alemania) | EXS1 | IBIS2 | EUR | | | | |

UNG, DBA, BTC-USD y ETH-USD no tienen equivalente y el bot los ignora en modo UCITS. Si alguna fila es distinta, pásasela a quien mantenga el código para corregir `UCITS_MAP` **antes** de ejecutar órdenes.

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

2. Solución más sencilla para que el servidor pueda clonarlo: un **token de solo lectura**.
   - GitHub → *Settings* → *Developer settings* → *Fine-grained tokens* → *Generate new token*.
   - *Repository access*: solo `Trading-bot`. *Permissions* → *Contents*: **Read-only**. Caducidad: 1 año.
   - Copia el token (`github_pat_...`).
   - En el paso 5 usarás `repo_url = "https://x-access-token:<TOKEN>@github.com/<tu-usuario>/Trading-bot.git"`.

   **Ojo:** el token queda guardado en el estado de Terraform (`infra/terraform.tfstate`), en los datos de arranque del servidor y en `/opt/trading-bot/.git/config`. Por eso debe ser de **solo lectura y de un solo repositorio**. No subas nunca `terraform.tfvars` ni `terraform.tfstate` a GitHub.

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
# arch       = "x86_64"   # solo si IB Gateway no arranca en arm64
EOF
```

3. Inicializa:

```bash
terraform init
```

**Qué deberías ver:** `Terraform has been successfully initialized!`

4. Revisa el plan:

```bash
terraform plan
```

**Qué deberías ver:** unos ~20 recursos a crear (`to add`), **0 to destroy**.

5. Crea todo:

```bash
terraform apply
```

Escribe `yes`. Tarda 2–5 minutos.

**Qué crea:** una instancia EC2 `t4g.medium` (ARM, 4 GB) sin SSH; un disco de sistema de 20 GB y un disco de datos de 10 GB (base de datos del bot); copias diarias del disco de datos (se guardan 14); los parámetros de secretos en Parameter Store (con valor `CHANGE_ME`); un rol IAM para Session Manager; una alarma de CloudWatch si el servidor deja de responder, con aviso por email (SNS). Si pusiste `alert_email`, **confirma el correo que te manda AWS**.

---

## 6. Secretos en Parameter Store

1. Muestra los comandos exactos:

```bash
terraform output set_secret_commands
```

2. Ejecuta uno por secreto, sustituyendo `REPLACE_ME`. **Empieza la línea con un espacio** para que no se guarde en el historial:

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

```bash
 aws ssm put-parameter --overwrite --type SecureString --region eu-west-2 --name /trading-bot/DASH_PASS_HASH --value 'no-usado'
```

(`DASH_PASS_HASH` solo se usa con dominio público; sin dominio pon cualquier texto.)

3. **Aplicar los secretos.** El servidor ya arrancó con `CHANGE_ME`. Un simple reinicio **no** vuelve a leerlos: hay que regenerar el fichero `.env` relanzando el script de arranque. Abre una consola en el servidor:

```bash
$(terraform output -raw shell_command)
```

Dentro del servidor:

```bash
sudo /var/lib/cloud/instance/scripts/part-001
```

```bash
cd /opt/trading-bot && sudo docker compose up -d
```

**Qué deberías ver:** sin errores; al final, contenedores `ib-gateway`, `bot` y `dashboard` en marcha. Comprueba:

```bash
sudo docker compose ps
```

Los tres deben salir `Up` (el panel, `healthy`). Escribe `exit` para salir.

---

## 7. Abrir el panel

Desde tu ordenador (carpeta `infra`):

```bash
$(terraform output -raw dashboard_port_forward_command)
```

Deja esa ventana abierta y abre en el navegador **http://localhost:8501**.

**Qué muestra:** estado de la última ejecución (fecha, modo, estrategia, nº de órdenes, errores), capital y drawdown frente al límite, curva de capital, posiciones abiertas con stops, registro de actividad y decisiones, y un botón **Controles → KILL** que para el bot (crea el fichero de parada). Para cerrar, `Ctrl+C` en la ventana del túnel.

---

## 8. Primera ejecución manual

Entra al servidor y ve a la carpeta del bot:

```bash
$(terraform output -raw shell_command)
```

```bash
sudo -i
```

```bash
cd /opt/trading-bot
```

### 8.1 Simulación (dry-run): no envía nada a IBKR

```bash
docker compose exec bot python -m bot.live.runner --dry-run --strategy lite --db /data/bot.db
```

**Qué deberías ver:** líneas de log y al final `last_run {"status": ..., "mode": "dry-run", ...}`. Las órdenes aparecen como `dry-run`.

### 8.2 Paper: envía órdenes a la cuenta paper (DU...)

```bash
docker compose exec bot python -m bot.live.runner --execute --strategy lite --db /data/bot.db
```

**Qué deberías ver:** `connected to IB ib-gateway:4004` y, si toca operar, órdenes `sent`. Compruébalas en TWS / Client Portal de la cuenta paper. El bot se niega a ejecutar si la cuenta no empieza por `DU` (código 4): es una protección.

Nota: si el día ya se procesó, verás `already processed` y no hace nada (es normal).

### 8.3 Ver el código de salida

```bash
echo $?
```

| Código | Significado |
|---|---|
| 0 | Correcto (o nada que hacer: fin de semana / festivo / ya procesado) |
| 2 | **KILL**: fichero de parada o límite de pérdida/drawdown. Ha cancelado y cerrado todo |
| 3 | **Descuadre**: las posiciones del bot no coinciden con las de IBKR. Para |
| 4 | **Rechazado por seguridad**: `--execute` contra cuenta o puerto real sin `--i-understand-live` |
| 5 | **Datos obsoletos**: la última vela no es la última sesión. Para |

### 8.4 Logs

```bash
docker compose logs --tail=200 bot
```

```bash
docker compose logs --tail=200 ib-gateway
```

```bash
cat /var/log/trading-bot-init.log
```

(el último es el registro del primer arranque del servidor).

### 8.5 Activar las ejecuciones automáticas en paper
Por defecto el cron corre en `dry-run`. Para que opere solo en paper, cambia en `/opt/trading-bot/.env` la línea a `BOT_MODE=execute` y aplica:

```bash
docker compose up -d
```

(Hazlo también en `terraform.tfvars` con `bot_mode = "execute"` para que no se pierda si se recrea el servidor; ojo: cambiar variables de Terraform **reemplaza** la instancia, el disco de datos se conserva.)

---

## 9. Operación diaria y semanal

- **Cada día (2 min):** abre el panel o mira Telegram. El bot avisa por Telegram de errores, `STOP` y `KILL SWITCH`. Ausencia de avisos no garantiza que corriera: comprueba en el panel que la fecha de la última ejecución es la de ayer.
- **Cada semana:** revisa posiciones del panel contra las de IBKR.
- **2FA semanal (solo cuenta real):** IB Gateway se reinicia a diario y obliga a volver a iniciar sesión cada semana (domingo). Con cuenta real tendrás que **aprobar la notificación en la app IBKR Mobile**; si no, el bot pierde la conexión. La cuenta paper normalmente no lo pide.
- **Parar el bot** (desde el panel, botón KILL, o en el servidor):

```bash
docker compose exec bot touch /data/KILL
```

En la siguiente ejecución cancela todo, cierra todas las posiciones y se detiene (código 2).

- **Reanudar:**

```bash
docker compose exec bot rm /data/KILL
```

- **Apagar todo sin cerrar posiciones** (parada técnica):

```bash
docker compose down
```

- **Actualizar el código:**

```bash
cd /opt/trading-bot && git pull
```

```bash
docker compose up -d --build
```

---

## 10. Pasar de paper a dinero real

> **ADVERTENCIA:** con dinero real puedes perder todo el capital invertido. El backtest actual **no pasa** la validación (Sharpe fuera de muestra 0,56, peor que comprar y mantener). Solo debería usarse una variante que haya pasado la Fase 2 de `PLAN.md`. Esto no es asesoramiento financiero.

**Criterios mínimos (PLAN.md §7):**
1. Fase 2 superada por la variante que se va a usar (Sharpe fuera de muestra ≥ 0,8, ≥200 operaciones, estable con parámetros ±20 %, bate a las referencias).
2. **≥3 meses** de paper con desviación pequeña y explicable frente al backtest del mismo periodo.
3. **Cero errores operativos en el último mes** (sin códigos 3/5 no explicados, sin descuadres).
4. Todos los tickers del paso 1.6 verificados.
5. Empezar con capital que se pueda perder entero, **sin apalancamiento**, durante ≥3 meses (Fase 4).

**Checklist exacta de cambios:**
1. Secretos con el **usuario y contraseña reales** (`/trading-bot/TWS_USERID`, `/trading-bot/TWS_PASSWORD`) y regenerar `.env` como en el paso 6.3.
2. En `/opt/trading-bot/.env`: `TRADING_MODE=live` y **`IB_PORT=4003`** (puerto real; con 4004 no conectará a la cuenta real). Mantén `BOT_MODE=dry-run`. Aplica con `docker compose up -d`, aprueba el 2FA en IBKR Mobile y comprueba con un dry-run manual (paso 8.1) que conecta y hay datos.
3. Cambiar a `BOT_MODE=execute` (el valor correcto es `execute`, no `live`).
4. Añadir `--i-understand-live`: el runner rechaza (código 4) cualquier cuenta que no sea `DU...` o cualquier puerto no paper sin esa opción. El cron (`deploy/crontab`) **no** la incluye, así que hay que añadirla a la línea del cron y reconstruir (`docker compose up -d --build`).
5. Confirma que llegan los avisos de Telegram y que sabes usar el KILL.
6. Recomendado: pon un límite de capital pequeño en la cuenta real (la que se pueda perder).

---

## 11. Solución de problemas

| Síntoma | Causa probable | Arreglo |
|---|---|---|
| `IB connect 1/10 ... failed` en logs del bot | IB Gateway aún arrancando, credenciales mal o `CHANGE_ME` en `.env` | Espera 2–3 min; `docker compose logs ib-gateway`; revisa secretos y repite el paso 6.3 |
| Gateway se queda esperando login / se reinicia en bucle | 2FA sin aprobar (cuenta real) o usuario real en vez del paper | Aprueba en IBKR Mobile; comprueba que usas el usuario paper con `TRADING_MODE=paper` |
| Gateway no arranca en el servidor ARM | Imagen sin soporte arm64 | `arch = "x86_64"` en `terraform.tfvars` y `terraform apply` (reemplaza la instancia; disco de datos se conserva) |
| Código **5**, aviso `STOP: stale data` | Yahoo Finance no ha publicado aún la vela del día, o falla la descarga | Vuelve a lanzarlo más tarde (paso 8.2). Si se repite varios días, revisar la fuente de datos |
| Código **3**, `DB vs broker mismatch` | Alguien operó a mano en la cuenta, o una orden se ejecutó parcialmente | No operes a mano en la cuenta del bot. Compara panel e IBKR; corrige a mano posiciones o la base de datos con ayuda técnica antes de reanudar |
| Código **2**, `KILL SWITCH` | Fichero KILL o límite de pérdida diaria/drawdown superado | Revisa qué pasó. Para reanudar: `docker compose exec bot rm /data/KILL` |
| Código **4**, `refused` | `--execute` contra cuenta no `DU` o puerto real | En paper: revisa usuario paper e `IB_PORT=4004`. En real: ver paso 10 |
| Log dice que no puede cualificar un contrato / ticker | Símbolo, mercado o divisa de `UCITS_MAP` incorrectos, o falta permiso de trading | Verifica la fila en el buscador de contratos (paso 1.6) y pide corregir el mapa; revisa permisos (1.4) |
| Órdenes omitidas por falta de precio | Sin suscripción de datos LSE/Xetra, o no compartida con la cuenta paper | Suscríbete (1.5) y activa compartir datos con paper (1.2) |
| El panel no abre en localhost:8501 | Túnel cerrado o falta el plugin | Reabre el comando del paso 7; instala `session-manager-plugin` |
| `git clone` falla en `/var/log/trading-bot-init.log` | Repo privado sin token o token caducado | Paso 4: token de solo lectura en `repo_url` y `terraform apply` |

---

## 12. Desmontar todo

1. Para el bot y, si es cuenta real, cierra posiciones (KILL, paso 9).
2. Haz una copia final del disco de datos:

```bash
aws ec2 create-snapshot --region eu-west-2 --description "trading-bot final" --volume-id $(aws ec2 describe-volumes --region eu-west-2 --filters Name=tag:Name,Values=trading-bot-data --query 'Volumes[0].VolumeId' --output text)
```

**Qué deberías ver:** un JSON con `"SnapshotId": "snap-..."` y `"State": "pending"`.

3. Borra la infraestructura (desde `infra`):

```bash
terraform destroy
```

Escribe `yes`.

4. Las copias (snapshots) **siguen existiendo y cobrándose** (céntimos al mes). Bórralas en la consola EC2 → *Snapshots* cuando ya no las quieras. Revoca también el token de GitHub y la clave de acceso de AWS si no los vas a usar.
