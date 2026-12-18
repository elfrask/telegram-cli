# telegram-cli — convierte a tu agente en un bot de Telegram

`tgc` es un CLI en Python que le da a cualquier agente (Claude, Codex, scripts
autónomos, cron jobs, agentes propios) un canal **seguro, rápido y privado** para
hablar contigo desde Telegram:

- 📨 **Enviar mensajes, reportes, archivos, fotos y vídeos** con un comando.
- ✅ **Avisar de que ha terminado** una tarea (`tgc notify done …`).
- ❓ **Preguntar y esperar tu respuesta** con botones, **encadenando varias
  preguntas en un solo comando** (`tgc ask … --next …`), pudiendo siempre
  responder escribiendo o cancelar el proceso. Cada pregunta admite
  **«Responder con varias respuestas»** (acumula varios mensajes/opciones y los
  envía juntos con «Aceptar y enviar»), y se puede responder citando cualquier
  mensaje del chat o con el caption de un adjunto.
- 🧭 **Menús encadenados** con navegación, "Atrás" y "Cancelar" editando el mismo
  mensaje (`tgc menu --file panel.yaml`).
- 📋 **Formularios** de varias preguntas con opciones, validación y resumen
  (`tgc form --file briefing.yaml`).
- 🧩 **Mini app y formularios web** (tercer paso opcional): `tgc setup-app` publica
  un enlace con la IPv6 de tu máquina y un código de 4 dígitos; después
  `tgc webform` despliega formularios HTML avanzados (archivos, cámara, audio,
  selección múltiple, markdown, imágenes) en `/form/<id>` y envía el enlace al
  chat. Con `--https` obtiene automáticamente un certificado de Let's Encrypt,
  apto para BotFather y el botón de mini app de Telegram; después de registrarla
  en BotFather, se inicializa sola al abrirla desde Telegram.
- 📥 **Recibir mensajes y archivos**: el servidor local encola lo que el usuario
  escribe (texto, respuestas a mensajes y adjuntos) y el agente lo lee con
  `tgc inbox list|get|wait`.
- 🛰️ **Servidor local (daemon)**: se arranca solo con cualquier comando y se
  gestiona con `tgc server`, `tgc server restart` (seguro tras actualizar) y
  `tgc server shutdown`.
- 📸 **Capturas de pantalla**: `tgc screenshot` guarda en `$captures` y se adjunta
  con `tgc send --file '$captures/panel.png'` (GDI en Windows, sin dependencias).
- 🔐 **Autenticación en dos pasos** de un solo uso: `tgc set token` guarda el bot
  en `~/.tgc/key.token` y `tgc login` fija **la cuenta a la que llegarán los
  mensajes** en `~/.tgc/secrets.json` (por token, QR, LAN/p2p en WiFi o código).

Sin dependencias obligatorias (solo Python ≥ 3.10 y stdlib): el servidor local
corre en tu máquina y la Bot API de Telegram hace de puente con tu móvil. La
mini app es **opcional**; si la usás, tgc abre el puerto web que elijas en tu
IPv6 (o en `--host`). El DNS wildcard (`sslip.io`/`nip.io`) y, con `--https`,
Let's Encrypt son los únicos servicios externos que intervienen.

```bash
tgc set token 123456:ABC...           # bot de @BotFather → ~/.tgc/key.token
tgc login                             # te vincula como cuenta destino (una vez)
tgc notify done "Migración completada" --details filas=1240 --duration 312
tgc ask "¿Despliego a producción?" --option si --option no --timeout 600
tgc send "Informe semanal" --file reporte.pdf --format markdown
tgc setup-app --https                 # paso 3 opcional: enlace HTTPS + código de 4 dígitos
tgc webform --title "Briefing" --field nombre:text:Nombre --json
```

**Versión actual: v1.2.0** — preguntas encadenadas y respuestas múltiples en
`tgc ask` (`--next`, «Responder con varias respuestas»), `tgc send --text-file`,
y mini app opcional con HTTPS automático de Let's Encrypt, auto-inicialización
desde Telegram y formularios web completos (`setup-app --https` + `webform`).
Incluye lo de v1.1.0: servidor local (`tgc server`, `restart`, `shutdown`) y
bandeja de mensajes (`tgc inbox list/get/wait`) sin túnel, autenticación en dos
pasos (`set token` + `login`), capturas de pantalla y `tgc skill` completo.

---

## Instalación

```bash
git clone https://github.com/elfrask/telegram-cli.git
cd telegram-cli
python -m venv .venv && . .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e .
tgc --help
```

Opcionales recomendados (el CLI funciona sin ellos):

```bash
pip install -e ".[full]"     # cryptography (cifrado), Pillow (QR PNG), PyYAML, rich
```

| Extra | Para qué | Sin él |
|---|---|---|
| `cryptography` | cifrar el token en reposo, el canal LAN y obtener el certificado HTTPS automático | token en `key.token` en claro con permisos 0600 (avisa), LAN deshabilitada y HTTPS automático no disponible (usar `--tls-cert`/`--tls-key`) |
| `Pillow` | QR en PNG (`pairing/qr.png`) | QR ASCII en terminal (siempre funciona) |
| `PyYAML` | specs `.yaml` de menús/formularios | usar `.json` |
| `rich` | colores y tablas | salida ANSI simple |

### Binarios precompilados (Windows, Linux y macOS)

Cada release publica binarios autocontenidos (Python + extras incluidos) en
[Releases](https://github.com/elfrask/telegram-cli/releases/latest):

| Plataforma | Asset | Notas |
|---|---|---|
| Windows x64 | `tgc-vX.Y.Z-windows-x64.exe` | SmartScreen puede avisar (sin firmar) |
| Linux x64 | `tgc-vX.Y.Z-linux-x64` | `chmod +x` tras descargar |
| macOS Intel | `tgc-vX.Y.Z-macos-x64` | `chmod +x`; Gatekeeper puede pedir permiso |
| macOS Apple Silicon | `tgc-vX.Y.Z-macos-arm64` | `chmod +x`; Gatekeeper puede pedir permiso |

Descarga el binario y su `.sha256`, verifica el hash y ejecuta `tgc version`
(Windows: `tgc.exe version`). El resto de comandos es idéntico a la instalación
con `pip`.

Los binarios los construye PyInstaller en GitHub Actions (`scripts/build_exe.py`
+ `packaging/tgc.spec`) y **solo se publican con un tag `v*` o un dispatch manual
aprobado**, nunca por push a una rama: ver [`docs/RELEASES.md`](docs/RELEASES.md).

---

## Autenticación (dos pasos + mini app opcional)

`tgc` separa **el bot que envía** del **usuario que recibe**. Son dos archivos
distintos bajo `~/.tgc/` (configurable con `TGC_HOME`):

| Archivo | Qué guarda | Comando |
|---|---|---|
| `~/.tgc/key.token` | **token del bot** (texto plano 0600; opcionalmente cifrado) | `tgc set token` |
| `~/.tgc/secrets.json` | **sesión**: a qué cuenta/usuario llegan los mensajes (owner), bot, método y fecha | `tgc login` |
| `~/.tgc/miniapp.json` | **mini app opcional**: disponible, IP/puerto, URL y TLS | `tgc setup-app` |

`secrets.json` **nunca** contiene el token: solo sus metadatos (fingerprint).

### Paso 1 — el bot

Habla con [@BotFather](https://t.me/BotFather), `/newbot`, y copia el token:

```bash
tgc set token                      # pide el token de forma oculta (getpass)
tgc set token 123456:ABC...        # o pásalo directamente
TGC_BOT_TOKEN=123456:ABC tgc set token   # o por entorno (CI/agentes)
```

Se valida con `getMe` y se guarda en `~/.tgc/key.token` (0600). Si quieres
cifrarlo en reposo con AES-256-GCM (requiere `cryptography`):

```bash
tgc set token --encrypt            # guarda un blob cifrado y avisa al resto del CLI
```

### Paso 2 — la cuenta destino (`tgc login`)

```bash
tgc login                          # deep link + QR + código; pulsa Start en el móvil
```

El CLI muestra un QR y un **código de un solo uso** (`Código de vinculación:
ABCD2345`), abre el chat del bot y espera a que envíes `/start ABCD2345` desde
**tu** cuenta. Esa cuenta queda guardada como `session.owner` en `secrets.json`:
es la única que puede interactuar con el agente y la que recibe todo. Caduca en
10 minutos, admite 5 intentos y **no se reutiliza**.

Vías alternativas de login:

```bash
tgc login --method code      # solo código en texto (terminales sin UTF-8)
tgc login --method qr        # QR + URL del deep link (sin teclear nada)
tgc login --method lan       # transferir la sesión desde otro equipo ya logueado
tgc login lan --serve        # (en la máquina origen) publica la sesión con un código
tgc login lan --join         # (en la máquina nueva) recibe token+sesión cifrados
```

> **Un solo uso de verdad**: un segundo `tgc login` sin `--force` falla con exit 9.
> `--force` guarda una copia en `~/.tgc/backups/<fecha>/` y vuelve a empezar.
> `tgc logout` borra la sesión pero **conserva** el token; `tgc logout --all`
> borra también `key.token`.
>
> **Atajo compatible**: `tgc link` = `set token` + `login` en un solo paso (útil
> para automatizar); `tgc link --token …` y `tgc unlink` siguen disponibles.

### Paso 3 opcional — mini app (`tgc setup-app`)

Si querés que el agente pueda desplegar **formularios web avanzados**, asociá la
mini app local:

```bash
tgc setup-app --https              # URL HTTPS (Let's Encrypt) + código de 4 dígitos
tgc status --json                  # app.available debe ser true cuando verifiques
tgc webform --title "Briefing" --field nombre:text:Nombre --json
```

El servidor web queda dentro del daemon y solo se abre después de este paso.
Ver [`docs/MINIAPP.md`](docs/MINIAPP.md).

### Migración desde el layout v1.0 (anterior a la release pública)

Si ya tenías `~/.telegram-cli/link.json` (o un `link.json` dentro de un
`TGC_HOME`), la primera orden de `tgc` lo migra automáticamente a
`key.token` + `secrets.json`, preservando el cifrado y la sesión, y deja el
original como `link.json.migrated`. No hace falta hacer nada.

---

## Comandos

Todo comando admite `--json` (salida machine-readable estable) y `TGC_JSON=1`.
Los mensajes humanos van a stderr; stdout queda limpio para el agente.

| Comando | Qué hace |
|---|---|
| `tgc set token [--encrypt]` | Guarda el token del bot en `key.token` |
| `tgc login [--method code\|qr\|lan]` | Vincula la cuenta destino en `secrets.json` |
| `tgc logout [--all]` | Borra la sesión (conservando el token salvo `--all`) |
| `tgc setup-app [--https]` | Paso 3 opcional: asocia la mini app, genera enlace y código de 4 dígitos; `--https` obtiene certificado Let's Encrypt |
| `tgc webform [--json-input JSON]` | Despliega un formulario web en `/form/<id>` y envía el enlace al chat |
| `tgc link` | Atajo: set token + login en un paso |
| `tgc status`, `tgc doctor` | Estado y diagnóstico (sesión, archivos, permisos) |
| `tgc probe token`, `tgc probe session` | Prueba real del token (getMe) y de la sesión (envío al owner; `--no-send` lo omite) |
| `tgc display list` | Monitores detectados (índices/nombres para `--display`) |
| `tgc screenshot [--display N] [--offset x,y] [--size x,y] [--output nombre.png]` | Captura un monitor/región en `~/.tgc/captures` |
| `tgc server [--foreground]`, `tgc server status`, `tgc server restart`, `tgc server shutdown` | Servidor local (arranca solo; `restart` conserva cola y offset) |
| `tgc logs` | Log del servidor |
| `tgc send TEXTO [--file …] [--photo …]` | Mensaje y/o adjuntos (rutas con variables: `--file '$captures/x.png'`) |
| `tgc ask TEXTO [--option …] [--next …]` | Preguntas y **espera** tus respuestas (varias en un comando; botones, texto libre o cancelar) |
| `tgc wait RID` / `tgc cancel RID` / `tgc pending` | Recuperar/cancelar preguntas |
| `tgc menu --file panel.yaml` | Menú encadenado con botones |
| `tgc form --file briefing.yaml` | Formulario multi-pregunta |
| `tgc notify done\|error\|info\|progress TEXTO` | Notificaciones con plantilla |
| `tgc inbox list [--unread]`, `tgc inbox get ID`, `tgc inbox wait [--timeout S]` | Mensajes y archivos recibidos; `wait` espera el próximo mensaje sin leer |
| `tgc history`, `tgc config`, `tgc commands` | Historial, ajustes, comandos del bot |
| `tgc capabilities --json` | Catálogo de comandos para agentes |
| `tgc skill [--print\|--install DIR]` | Imprime (o instala) la skill completa para tu agente |

---

### Preguntar y esperar (lo importante)

Una pregunta suelta:

```bash
tgc ask "¿Despliego a producción?" \
  --option "si,Sí, adelante" \
  --option "no,Mejor no" \
  --timeout 900 --json
```

```json
{"ok":true,"status":"answered","request_id":"ab12cd34","value":"si","label":"Sí, adelante","elapsed":42.1}
```

**Varias preguntas en un solo comando** (como un agente normal): cada `--next`
añade una pregunta con sus propias opciones; si no respondes con un botón, **escribe
la respuesta** (siempre habilitado, `--no-free-text` para desactivarlo) y **cancela**
cuando quieras (botón ✖, `/cancel` o escribiendo `cancelar`):

```bash
tgc ask "¿Despliego a producción?" --option si --option no \
        --next "¿A qué entorno?" --option staging --option production \
        --next "¿Alguna nota para el equipo?" --timeout 900 --json
```

```json
{"ok":true,"status":"answered","request_id":"a1b2c3d4","total":3,
 "responses":[
   {"index":0,"question":"¿Despliego a producción?","status":"answered","value":"si","label":"si"},
   {"index":1,"question":"¿A qué entorno?","status":"answered","value":"production","label":"production"},
   {"index":2,"question":"¿Alguna nota para el equipo?","status":"answered","text":"avisa a soporte"}],
 "value":"si","label":"si"}
```

Cada pregunta se envía como mensaje propio con botones; al responderla se edita ese
mensaje (sin ensuciar el chat) y aparece la siguiente. `--timeout` es por pregunta
y `--total-timeout` acota la cadena entera. Si cancelas a mitad, el JSON devuelve
`status:"cancelled"`, `cancelled_at` y las respuestas ya dadas (exit 3).

Si el agente no puede quedarse esperando: `--no-wait` devuelve un `request_id` y
luego `tgc wait <id>` recupera la respuesta (sobrevive a reinicios del proceso).

### Menús encadenados

```yaml
# panel.yaml
name: deploy
start: main
nodes:
  main:
    text: "*¿Qué hacemos?*"
    options:
      - {label: "🚀 Desplegar", value: deploy}
      - {label: "📊 Estado", value: status}
    next: {deploy: confirm, status: info}
  confirm:
    text: "¿Seguro, a *producción*?"
    options: [{label: "✅ Sí", value: "yes"}, {label: "↩️ Volver", value: "no"}]
    next: {"yes": done, "no": main}
  info:   {text: "Todo en verde.", terminal: true}
  done:   {text: "✅ Lanzado. Te aviso al acabar.", terminal: true}
```

```bash
tgc menu --file panel.yaml --json
# {"ok":true,"status":"completed","path":["main","confirm","done"],"answers":{"main":"deploy","confirm":"yes"}}
```

Los botones editan **el mismo mensaje** (no ensucian el chat) y siempre hay
"Atrás"/"Cancelar". También puedes responder con el número de la opción.

### Formularios

```bash
tgc form --file briefing.yaml --json
# {"ok":true,"status":"completed","responses":{"proyecto":"mi-app","entorno":"staging", ...}}
```

Tipos de pregunta: `text`, `number`, `choice`, `confirm`, `multi` (varias
opciones), con `required`, `validate` (regex), `default`, `help` y resumen final
editable. Ver [`examples/`](examples/).

### Mini app y formularios web

La mini app es un **tercer paso opcional** de la autenticación. Publica el
servidor web del daemon usando la IPv6 global de la máquina con un nombre
`sslip.io`/`nip.io` que el chat puede abrir:

```bash
tgc setup-app --https --json
# {"url":"https://2803-...-b325.sslip.io:8787","code":"0427", ...}
```

Abrí el enlace, ingresá el código de 4 dígitos y `tgc status --json` mostrará
`app.available: true`. El servidor sigue abierto dentro del daemon; podés
detenerlo con `tgc server shutdown`. Para Telegram/BotFather usá `--https`: tgc
obtiene el certificado por ACME HTTP-01 usando el puerto 80 (tiene que estar
libre y permitido en el firewall), lo guarda en `~/.tgc/tls/` y lo renueva solo.

**Después de registrar la Mini App en BotFather:** BotFather no expone ninguna
API ni aviso de registro, así que tgc no puede detectar ese instante. El paso
siguiente es abrir la Mini App desde Telegram (el enlace que devuelve BotFather,
el botón del bot o `https://t.me/<bot>/<app>`). Telegram le añade a la página un
`initData` firmado con el token del bot; tgc valida la firma y que la cuenta sea
el owner, y marca `available: true` automáticamente, sin pedir el código. Ese
código de 4 dígitos sigue siendo el método alternativo si abrís la URL en un
navegador común. Si reiniciás el daemon antes de abrirla, la URL sigue sirviendo
la página pendiente y se inicializa igual desde Telegram; si preferís el código,
volvé a ejecutar `tgc setup-app --https`.

Con la mini app asociada, el agente construye formularios complejos (preferí
JSON para no gastar tokens):

```bash
tgc webform --title "Briefing" \
  --field '{"id":"nombre","type":"text","label":"Nombre","required":true}' \
  --field '{"id":"foto","type":"camera","label":"Foto","mode":"photo"}' \
  --markdown '## Contanos tu proyecto' --image '$captures/panel.png' --json
```

El formulario queda en `~/.tgc/form/<id>/` (`json-form`, `manifest.json`,
`state.json`, `responses/`, `assets/`) y se sirve en `/form/<id>`. Por defecto es
de un solo uso; `--uses N` permite varias respuestas y `tgc webform --id <id>`
lo reutiliza o reabre. Cada despliegue envía al chat un botón de URL (y de mini
app si el enlace es HTTPS). Detalle completo en [`docs/MINIAPP.md`](docs/MINIAPP.md).

### Notificar el final de una tarea

```bash
tgc notify done "Backup completado" --details "archivos=1240 tamaño=3.4 GB" --duration 312
tgc notify error "Falló el deploy" --details etapa=migraciones
```

---

## Servidor local y recepción de mensajes

`tgc` mantiene un **servidor local** (el daemon) que hace polling de Telegram,
atiende los comandos del bot (`/start`, `/help`, `/status`, `/cancel`) y **encola
todo lo demás que escribe el usuario**: texto, respuestas a mensajes y adjuntos.
Así el agente no solo puede enviar: también puede **recibir**.

**No hace falta arrancarlo a mano:** cualquier comando `tgc` lo arranca si no está
corriendo. Para gestionarlo explícitamente:

```bash
tgc server                    # arranca si hace falta y muestra el estado
tgc server status --json      # pid, puerto, uptime y mensajes sin leer
tgc server restart --json     # reinicio seguro: conserva la cola y el offset
tgc server shutdown --json    # lo apaga (la cola queda guardada en state.json)
```

El agente lee los mensajes con la bandeja de entrada:

```bash
tgc inbox list --unread --json          # mensajes sin leer (más archivos recibidos)
tgc inbox get msg-42-1003 --json        # lee uno y lo marca leído
tgc inbox wait --timeout 300 --json     # bloquea hasta el próximo mensaje (exit 3 si vence)
```

Cada mensaje trae `text`, `files[]` (con `path` al archivo descargado en
`~/.tgc/inbox/`), `reply_to` cuando el usuario respondió a un mensaje concreto
(con `message_id`, `text` y `direction`) y `read`/`unread`. La cola se guarda en
`state.json` (hasta 200 mensajes) y **sobrevive a reinicios** del servidor y del
agente. Para responder al usuario: `tgc send --reply-to <message_id> "texto"`.

---

## Para agentes de IA

Instala el skill en tu agente:

```bash
tgc skill                                  # imprime la skill completa
tgc skill --install ~/.claude/skills/telegram-cli
```

El skill ([`telegram_cli/skill/SKILL.md`](telegram_cli/skill/SKILL.md)) enseña
cuándo avisar, cómo preguntar y esperar, cómo usar menús/formularios, cómo
recibir y contestar mensajes con `tgc inbox`, el contrato JSON y los exit codes.
`tgc capabilities --json` da el catálogo completo en tiempo de ejecución.

> **Para agentes:** antes de desistir de `tgc`, o si es la primera vez que lo usás,
> ejecutá `tgc status --json`. Las credenciales viven en `~/.tgc`
> (`key.token` + `secrets.json`), **no** en variables de entorno: que no haya
> `TGC_*` configuradas no significa que `tgc` no funcione. Si `logged_in` es
> `true`, seguí; solo si es `false` pedile al humano `tgc set token` y
> `tgc login`. `tgc --help` y la skill imprimen este mismo aviso.

Contrato de salida estable: un objeto JSON por comando, exit codes fijos
(`0` ok, `2` uso, `3` timeout, `4` sin sesión/token, `5` daemon, `6` seguridad,
`7` Bot API, `9` conflicto). El token nunca aparece en salidas ni logs.

---

## Seguridad y privacidad

- **Solo tú**: el bot atiende únicamente al `user_id` de la sesión (chat privado;
  grupos desactivados por defecto).
- **Token en `key.token`** con permisos 0600; por defecto en claro (como
  `~/.ssh`/`~/.aws`) y opcionalmente **cifrado AES-256-GCM** con
  `tgc set token --encrypt`. `tgc doctor` avisa si está en claro.
- **`secrets.json` no contiene el token**, solo la sesión y su fingerprint.
- **Daemon solo en loopback**, autenticado con secreto de 32 bytes.
- **Códigos de vinculación** hasheados, TTL 10 min, 5 intentos, un solo uso.
- **Mini app**: código de 4 dígitos con TTL 10 min e intentos limitados; las
  respuestas se guardan bajo `~/.tgc/form/<id>/` y su lectura HTTP exige un
  token privado; el servidor web solo se abre si ejecutás `tgc setup-app`. Con
  `--https` el certificado se obtiene con Let's Encrypt y el puerto 80 se usa
  temporalmente; el firewall debe permitir TCP 80 y el puerto web (8787 por
  defecto).
- **LAN cifrada** (X25519 + HKDF + AES-GCM) y con aprobación explícita.
- Los mensajes van por Telegram (cifrado en tránsito TLS); el contenido queda en
  tu chat privado, no en servicios de terceros.

Detalle y modelo de amenaza: [`docs/LINKING.md`](docs/LINKING.md) y
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

---

## Cómo funciona

```
agente ──tgc subcomando──► IPC local ──► SERVIDOR LOCAL (único poller) ──► Bot API ──► tu móvil
```

Un servidor local (daemon) mantiene una sola conexión `getUpdates` (Telegram solo
permite una por bot) y expone primitivas por IPC local; los comandos son clientes
efímeros y concurrentes, así que un `ask` puede esperar mientras el agente sigue
enviando mensajes. Lo que el usuario escribe y no es un comando del bot queda en
la **cola de mensajes** que el agente lee con `tgc inbox`. Estado en `~/.tgc/`
(`TGC_HOME`): `key.token`, `secrets.json`, `settings.json`, `state.json`,
`history.jsonl`, `inbox/`, `logs/`, `backups/`.

---

## Tests

```bash
python -m pytest -q                 # suite contra Bot API falsa (sin red)
python scripts/demo_offline.py      # demo general: set token → login → notify → ask → menú → form
TGC_BOT_TOKEN=123:ABC python scripts/e2e_live.py   # prueba real opcional con tu móvil
```

La suite integra CLI + daemon + Bot API falsa en localhost: autenticación en dos
pasos y migración, vinculación one-time, seguridad de owner, envíos, archivos,
preguntas encadenadas (botones, texto libre, cancelar, timeout), menús,
formularios, mini app/formularios web, capturas, bandeja de mensajes (recepción,
respuestas, reinicio) y reinicios. Evidencia en [`docs/TEST_REPORT.md`](docs/TEST_REPORT.md).

---

## Documentación

- 🌐 Sitio oficial: [elfrask.github.io/telegram-cli-page](https://elfrask.github.io/telegram-cli-page/) — landing, instalación del CLI y prompts «pídeselo a tu agente» y guía del CLI.
- 🚀 [Notas de despliegue](https://elfrask.github.io/telegram-cli-page/deploy-notes/) — infraestructura, pipelines de CI/release y notas de las versiones 1.0.0 y 1.1.0.
- [`PLAN.md`](PLAN.md) — plan de desarrollo, fases, riesgos y criterios.
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — diseño, IPC y fallos.
- [`docs/INTERFACES.md`](docs/INTERFACES.md) — contrato congelado entre módulos.
- [`docs/LINKING.md`](docs/LINKING.md) — autenticación, archivos y modelo de amenaza.
- [`docs/INTERACTION.md`](docs/INTERACTION.md) — esquema de menús y formularios.
- [`docs/MINIAPP.md`](docs/MINIAPP.md) — mini app, `setup-app`, `webform`, rutas y esquema JSON.
- [`docs/USAGE.md`](docs/USAGE.md) — guía de uso por casos.
- [`docs/TEST_REPORT.md`](docs/TEST_REPORT.md) — pruebas y resultados.
- [`docs/RELEASES.md`](docs/RELEASES.md) — pipeline de releases, EXE de Windows y controles (tags, environments, aprobaciones).
- [`AGENTS.md`](AGENTS.md) — para agentes que mantengan el repo.

## Licencia

MIT.
