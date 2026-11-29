# Guía de uso — `tgc` (telegram-cli)

`tgc` convierte a un agente de IA (o a cualquier script) en un **bot de Telegram
privado**: enviar mensajes y archivos, preguntar y **esperar la respuesta**,
menús encadenados, formularios, notificaciones de «tarea terminada», inbox de
archivos recibidos y vinculación de un solo uso. Esta guía va por casos de uso,
con comandos reales y la salida que producen.

> Contrato entre módulos: [`INTERFACES.md`](INTERFACES.md). Cómo encaja todo:
> [`ARCHITECTURE.md`](ARCHITECTURE.md). Esquemas de menús/formularios:
> [`INTERACTION.md`](INTERACTION.md). Vinculación a fondo: [`LINKING.md`](LINKING.md).
> Para agentes: `tgc skill --print` o [`../telegram_cli/skill/SKILL.md`](../telegram_cli/skill/SKILL.md).

## Índice

1. [Requisitos e instalación](#1-requisitos-e-instalación)
2. [Inicio rápido en 5 minutos](#2-inicio-rápido-en-5-minutos)
3. [Conceptos: daemon, home, owner y modo JSON](#3-conceptos-daemon-home-owner-y-modo-json)
4. [Vinculación (una sola vez)](#4-vinculación-una-sola-vez)
5. [Comandos, uno a uno](#5-comandos-uno-a-uno)
6. [Recetas por caso de uso](#6-recetas-por-caso-de-uso)
7. [Menús encadenados y formularios](#7-menús-encadenados-y-formularios)
8. [Configuración](#8-configuración)
9. [Diagnóstico y problemas frecuentes](#9-diagnóstico-y-problemas-frecuentes)
10. [Seguridad y privacidad](#10-seguridad-y-privacidad)
11. [Integración con agentes de IA](#11-integración-con-agentes-de-ia)
12. [Referencia rápida](#12-referencia-rápida)

---

## 1. Requisitos e instalación

- **Python 3.10+** (probado en 3.13, Windows/Linux/macOS).
- **Cero dependencias obligatorias**: todo es stdlib. Opcionales, con degradación
  avisada:
  - `cryptography` → cifrado real del token (AES-256-GCM) y vinculación LAN.
  - `Pillow` → QR en PNG (sin él siempre queda el QR ASCII).
  - `PyYAML` → specs de menús/formularios en `.yaml` (sin él, `.json`).
  - `rich` → salida más bonita (opcional; los colores ANSI funcionan sin él).
- Un bot creado en [@BotFather](https://t.me/BotFather) y el **token** del bot.

```bash
pip install -e .                 # instalación básica (sin dependencias)
pip install -e ".[full]"         # con cryptography + Pillow + PyYAML + rich
tgc version
```

```text
tgc 1.0.0
Python 3.13.9 (win32)
Home: C:\Users\tu_usuario\.telegram-cli
```

Sin instalar, también funciona:

```bash
python -m telegram_cli --help
python -m telegram_cli version
```

El ejecutable es `tgc`; todos los comandos aceptan `--json` y las opciones
globales.

---

## 2. Inicio rápido en 5 minutos

```bash
# 1) Vincula el bot (pide el token con entrada oculta)
tgc link

# 2) Comprueba que todo está bien
tgc status --json
tgc doctor --json

# 3) Avisa de que una tarea ha terminado
tgc notify done "Migración completada" --details filas=1240 --duration 312

# 4) Pregunta algo y espera la respuesta
tgc ask "¿Despliego a producción?" --option si --option no --timeout 600
```

Durante `tgc link`, el CLI muestra en la **terminal** (stderr) el enlace
`https://t.me/tu_bot?start=ABCD2345`, la línea exacta
`Código de vinculación: ABCD2345` y el QR ASCII. Abre el enlace en el móvil
(o envía `/start ABCD2345` al bot) y listo: ese chat queda vinculado como *owner*.
Es de un solo uso y caduca a los 10 minutos.

---

## 3. Conceptos: daemon, home, owner y modo JSON

### Daemon

Telegram solo permite **una** conexión `getUpdates` por bot. Por eso `tgc` tiene
un proceso local, el **daemon**, que hace el polling y atiende a todos los
comandos por un canal IPC en `127.0.0.1`. Los comandos `tgc` son clientes
efímeros: se conectan, piden la operación, imprimen el resultado y salen.

- Cualquier comando lo **auto-arranca** si no está en marcha (`actions.auto_start_daemon`).
- `tgc serve` lo arranca explícitamente; `tgc stop` lo para.
- `--no-daemon` **desactiva el auto-arranque** (útil en tests); si no hay daemon
  el comando falla con exit 5.
- `tgc serve --foreground` lo ejecuta en primer plano (útil para depurar; imprime
  NDJSON `{"ok":true,"event":"started"...}` y `{"ok":true,"event":"stopped"...}`
  con `--json`).

### Home

Directorio de datos. Precedencia: `--home DIR` › `TGC_HOME` › `~/.telegram-cli`
(en Windows `C:\Users\tu_usuario\.telegram-cli`). Contiene:

| archivo | contenido |
|---|---|
| `link.json` | owner + token cifrado |
| `settings.json` | configuración (`tgc config`) |
| `state.json` | offset de updates, asks pendientes, inbox |
| `key` | clave local del cifrado (0600) |
| `history.jsonl` | historial redactado |
| `inbox/<fecha>/` | archivos recibidos del owner |
| `runtime/daemon.json` | pid/puerto/secreto del daemon |
| `logs/daemon.log` | log del daemon |

Aislar un entorno (tests, varias cuentas, demos):

```bash
TGC_HOME="$PWD/.tgc-demo" TGC_API_BASE="http://127.0.0.1:8080" tgc status --json
```

### Owner

La primera cuenta que completa la vinculación es el **owner**. `tgc` solo atiende
a ese usuario (salvo `security.allowed_user_ids` y `allow_groups`). Todo lo demás
se ignora y se audita.

### Modo JSON (contrato para agentes)

Con `--json` (o `TGC_JSON=1`) **stdout lleva solo el objeto JSON de resultado**;
los mensajes humanos y el progreso van a **stderr**. Cada comando devuelve un
objeto con `ok: true` o `ok: false`:

```json
{"ok": true, "message_ids": [42], "sent_at": 1764000000.0}
```

```json
{"ok": false, "error": {"code": "not_linked", "message": "No hay ninguna vinculacion. Ejecuta `tgc link`..."}}
```

El exit code acompaña al JSON: **0** si `ok`, y el código del catálogo de
[§12](#12-referencia-rápida) si no. Sin `--json`, el resultado principal también
va a stdout (en español) y los colores ANSI solo aparecen si stdout es una
terminal.

---

## 4. Vinculación (una sola vez)

El bot solo puede tener un `owner` activo. La vinculación se hace **una vez** por
máquina/usuario; después `tgc` reutiliza `link.json`. Las cuatro vías:

### 4.1 Token (por defecto)

```bash
tgc link
```

1. Pide el token de @BotFather con `getpass` (no se muestra en pantalla).
2. Valida el token con `getMe`.
3. Guarda el token **cifrado** y muestra en la terminal:
   - el enlace `https://t.me/tu_bot?start=ABCD2345`,
   - el mensaje `/start ABCD2345`,
   - la línea `Código de vinculación: ABCD2345`,
   - el QR ASCII y una cuenta atrás.
4. Espera a que abras el enlace o envíes el código. Al confirmar:

```text
✅ Vinculacion completada con @mi_bot
  Owner: @tu_usuario
  Metodo: token
```

Con `--json`, al final imprime el `LinkResult` completo:

```json
{"ok": true, "link": {"bot_id": 123456789, "bot_username": "mi_bot",
 "api_base": "https://api.telegram.org", "owner": {"user_id": 424242,
 "username": "tu_usuario", "first_name": "Tu"}, "...": "..."},
 "method": "token", "bot_username": "mi_bot",
 "owner": {"user_id": 424242, "username": "tu_usuario", "first_name": "Tu"},
 "deep_link": "https://t.me/mi_bot?start=ABCD2345",
 "pairing_code": "ABCD2345", "qr_ascii": "██...", "qr_png": null,
 "url": null, "message": "", "warnings": []}
```

Opciones útiles:

```bash
TGC_BOT_TOKEN="123456:ABC..." tgc link          # token por entorno (sin prompt)
tgc link --token "123456:ABC..."                # token por argumento (queda en el historial del shell)
tgc link --api-base https://mi-bot-api.local    # Bot API local/self-hosted
tgc link --force                                # re-vincular (guarda link.bak)
tgc link --no-qr                                # sin QR ASCII
tgc link --timeout 120                          # caducidad del código en segundos
```

### 4.2 Código (terminales sin UTF-8)

```bash
tgc link --method code
```

Igual que token pero **sin QR**: solo deep link y `Código de vinculación: …`.
Ideal para SSH/consolas cuyo juego de caracteres no representa los bloques del QR.

### 4.3 QR / página LAN (terminal headless)

```bash
tgc link --method qr
```

El CLI sirve una página HTTP **efímera y de un solo uso** en tu WiFi. El usuario
abre la URL en el móvil, pega allí el token (se cifra con la clave efímera de la
página), y después confirma el owner con el deep link/QR que muestra el CLI.
Pensado para servidores sin teclado. Sin TLS: úsalo solo en una LAN de confianza.

### 4.4 LAN P2P (transferir un bot ya vinculado)

```bash
# En el equipo que YA tiene el bot vinculado:
tgc link lan --serve --yes          # publica y pide aprobación; muestra un código

# En el equipo nuevo, en la misma WiFi:
tgc link lan --join                  # descubre el peer por UDP y pide el código
tgc link lan --join --code ABCD2345  # (o el código de un solo uso)
tgc link lan --join --peer 192.168.1.10:45678 --code ABCD2345
```

El token viaja cifrado con X25519 + HKDF-SHA256 + AES-GCM (requiere
`cryptography`; sin él la vía LAN se rechaza por seguridad). El host queda
«transferido»: no debe seguir corriendo su daemon sobre ese bot (409).

### 4.5 Re-vincular, desvincular, rotar

```bash
tgc link --force            # re-vincula (antes copia link.json a link.bak)
tgc unlink --yes            # borra owner + token y para el daemon
tgc unlink --keep-token --yes   # borra solo el owner (conserva el token)
```

Ya vinculado sin `--force` falla con exit **9** (`already_linked`).

---

## 5. Comandos, uno a uno

### 5.1 `tgc link`

Ver [§4](#4-vinculación-una-sola-vez). Flags: `--method token|qr|lan|code`,
`--token`, `--api-base`, `--force`, `--no-qr`, `--timeout`, `--serve`, `--join`,
`--yes`, `--code`, `--peer`, `--json`.

### 5.2 `tgc unlink`

```bash
tgc unlink --yes
tgc unlink --keep-token --yes
```

```json
{"ok": true, "unlinked": true, "kept_token": false}
```

Si no había vinculación: `unlinked: false` y exit 0.

### 5.3 `tgc status`

Estado del daemon y de la vinculación. **No arranca** el daemon y **no falla** si
no lo hay (exit 0):

```bash
tgc status
```

```text
● Daemon: en ejecucion (pid 32140, puerto 55123, uptime 1h 02m)
  Vinculado: si — @mi_bot (owner @tu_usuario)
  Home: C:\Users\tu_usuario\.telegram-cli
```

Sin daemon:

```text
○ Daemon: sin daemon
  Vinculado: no
  Home: C:\Users\tu_usuario\.telegram-cli
  Pista: `tgc serve` lo arranca (o cualquier comando lo auto-arranca).
```

```json
{"ok": true, "running": true, "linked": true,
 "daemon": {"running": true, "linked": true, "version": "1.0.0",
            "pid": 32140, "port": 55123, "uptime": 3721.5,
            "bot_username": "mi_bot", "owner_username": "tu_usuario",
            "owner_user_id": 424242, "chat_id": 424242, "pending": 0,
            "queue": 0, "poll_offset": 12345, "last_update_at": 1764000000.0,
            "last_error": null, "api_base": "https://api.telegram.org",
            "home": "C:\\Users\\tu_usuario\\.telegram-cli"},
 "home": "C:\\Users\\tu_usuario\\.telegram-cli"}
```

### 5.4 `tgc doctor`

Diagnóstico de la instalación. **Siempre sale 0**; la salud está en `healthy`:

```bash
tgc doctor
```

```text
tgc doctor — diagnostico de la instalacion
  [ OK  ] python: 3.13.9 (C:\Program Files\Python313\python.exe)
  [ OK  ] home: C:\Users\tu_usuario\.telegram-cli (escritura OK)
  [ OK  ] crypto: cryptography disponible · clave local presente
  [ OK  ] link: vinculado a @mi_bot (owner @tu_usuario)
  [ OK  ] token: getMe OK: @mi_bot (token 123456789:***)
  [ OK  ] daemon: en ejecucion (pid 32140, puerto 55123, version 1.0.0)
  [ OK  ] qr: encoder QR disponible · charset unicode · PNG si
  [AVISO] optional: disponibles: ninguna · faltan: PyYAML, rich
  [ OK  ] api_base: https://api.telegram.org

Resultado: saludable (0 fallos, 1 avisos)
```

Comprueba: Python, home y permisos de escritura, backend de cifrado y clave,
vinculación, token (`getMe` con el token **redactado**), daemon, encoder QR,
dependencias opcionales y `api_base`. JSON:

```json
{"ok": true, "healthy": true,
 "checks": [{"name": "python", "status": "ok", "detail": "3.13.9 (...)"},
            {"name": "link", "status": "warn", "detail": "sin vincular",
             "hint": "Ejecuta `tgc link`."}, "..."],
 "home": "...", "version": "1.0.0"}
```

### 5.5 `tgc serve` / `tgc stop`

```bash
tgc serve            # arranca en segundo plano (idempotente)
tgc serve --foreground   # en primer plano, logs en la terminal
tgc stop             # lo para
```

```json
{"ok": true, "started": true, "already_running": false,
 "pid": 32140, "port": 55123, "version": "1.0.0", "home": "..."}
```

`stop`: `{"ok": true, "stopped": true}` (`false` si no había ninguno).

### 5.6 `tgc logs`

```bash
tgc logs                 # últimas 50 líneas
tgc logs --lines 200
tgc logs --follow        # sigue el fichero (Ctrl+C para salir)
```

JSON: `{"ok": true, "path": "...", "lines": ["..."], "follow": false, "exists": true}`.
Con `--follow --json` emite NDJSON `{"ok":true,"event":"line","line":"..."}`.

### 5.7 `tgc send`

Envía texto y/o archivos al owner.

```bash
tgc send "Despliegue terminado"
tgc send "Informe semanal" --file reporte.pdf --format markdown
tgc send --photo captura.png --caption "Estado de la UI"
tgc send "Log del fallo" --document error.log --reply-to 42
tgc send --video demo.mp4 --silent
```

| Flag | Efecto |
|---|---|
| `--file P` | archivo (tipo autodetectado por extensión; repetible) |
| `--photo/--video/--audio/--document P` | fuerza el tipo (repetible) |
| `--caption C` | pie del primer archivo |
| `--format html\|markdown\|plain` | `plain` literal (defecto), `markdown` convertido a HTML de Telegram, `html` tu texto ya es HTML |
| `--silent` | sin notificación push |
| `--reply-to ID` | responde a un mensaje |

```json
{"ok": true, "message_ids": [1001, 1002], "sent_at": 1764000000.0}
```

El texto largo se parte solo en trozos de 4096 caracteres; los captions
demasiado largos se truncan.

### 5.8 `tgc ask`

Pregunta al owner y **espera** la respuesta.

```bash
tgc ask "¿Despliego a producción?" --option si --option no --timeout 600
tgc ask "Elige entorno" --option prod,Producción --option staging,Staging
tgc ask "¿Qué nombre le pongo?" --free-text --timeout 120
tgc ask "¿Qué módulos despliego?" --multi --option api --option web --option worker
tgc ask "¿Sigo?" --no-wait
```

| Flag | Efecto |
|---|---|
| `--option VAL` | un botón con etiqueta y valor `VAL` |
| `--option VAL,ETIQUETA` | valor + texto mostrado distinto |
| `--options "a,b,c"` | varias opciones simples |
| `--free-text` | permite responder escribiendo (reply al mensaje) |
| `--multi` | permite elegir varias (`values` en el JSON) |
| `--timeout S` | espera máxima (defecto 300 s) |
| `--header TEXTO` | contexto encima de la pregunta |
| `--no-wait` | no espera: imprime `request_id` y sale 0 |

Salida humana:

```text
Pregunta enviada. Esperando respuesta...
✅ Respuesta: si (12.4 s)
```

JSON (respondida):

```json
{"ok": true, "status": "answered", "request_id": "a1b2c3d4",
 "value": "si", "label": "si", "text": null, "values": [],
 "by_user_id": 424242, "by_username": "tu_usuario", "message_id": 1005,
 "started_at": 1764000000.0, "answered_at": 1764000012.4, "elapsed": 12.4,
 "error": null}
```

Timeouts y cancelación **también** devuelven JSON, pero con exit **3**:

```json
{"ok": false, "status": "timeout", "request_id": "a1b2c3d4", "...": "..."}
{"ok": false, "status": "cancelled", "request_id": "a1b2c3d4", "...": "..."}
```

`--no-wait`:

```json
{"ok": true, "status": "pending", "request_id": "a1b2c3d4", "message_id": 1005}
```

### 5.9 `tgc wait` / `tgc cancel` / `tgc pending`

```bash
tgc wait a1b2c3d4 --timeout 300      # recupera la respuesta (o espera)
tgc cancel a1b2c3d4                  # cancela la pregunta
tgc pending                          # lista asks/menús abiertos
```

```json
{"ok": true, "items": [{"request_id": "a1b2c3d4", "kind": "ask",
 "chat_id": 424242, "text": "¿Sigo?", "created_at": 1764000000.0,
 "seconds_left": 298.0}], "count": 1}
```

### 5.10 `tgc menu`

Menú encadenado con botones; edita **el mismo mensaje** al navegar. Ver
[§7](#7-menús-encadenados-y-formularios) para el esquema del spec.

```bash
tgc menu --file deploy.json
tgc menu --file deploy.yaml --start confirm --timeout 900
tgc menu --inline '{"name":"q","start":"main","nodes":{"main":{"text":"¿Sigo?","options":[{"label":"Sí","value":"si"},{"label":"No","value":"no"}]}}}'
```

```json
{"ok": true, "status": "completed", "menu": "deploy",
 "path": ["main", "confirm"], "answers": {"main": "prod", "confirm": "ok"},
 "final_node": "confirm", "message_id": 1007, "elapsed": 21.0, "error": null}
```

`status`: `completed` (exit 0), `cancelled`/`timeout` (exit 3), `error` (exit 1).

### 5.11 `tgc form`

Formulario de preguntas secuenciales con validación, resumen y corrección.

```bash
tgc form --file briefing.json
tgc form --file briefing.yaml --timeout 1800
```

```json
{"ok": true, "status": "completed", "form": "briefing",
 "responses": {"nombre": "Atlas", "presupuesto": "12000", "prioridad": "Alta",
               "urgente": "si", "stack": "Python, Node"},
 "elapsed": 44.2, "message_id": 1008, "history": [...]}
```

Tipos: `text`, `number`, `choice`, `confirm`, `multi`. Al final hay un resumen
editable («✅ Confirmar» / «✏️ Corregir») y «✖ Cancelar».

### 5.12 `tgc notify`

Notificación con plantilla (la receta «tarea terminada»):

```bash
tgc notify done "Migración completada" --details filas=1240 --duration 312
tgc notify error "Falló el build" --title "Build roto" --details fase=tests --file build.log
tgc notify info "Despliegue en curso"
tgc notify progress "Paso 3/5" --duration 45
```

```json
{"ok": true, "kind": "done", "message_ids": [1001], "sent_at": 1764000000.0}
```

`--title` es opcional: por defecto `done` → «Tarea completada», `error` →
«Error», `info` → «Información» y `progress` → «En progreso». `--details K=V` es
repetible, `--duration` va en segundos y se muestra como `5m 12s`, `--file`
adjunta un archivo con el texto como pie.

### 5.13 `tgc inbox list` / `tgc inbox get`

Todo lo que el owner envía al bot se descarga a `<home>/inbox/<fecha>/` y se
indexa.

```bash
tgc inbox list --limit 20
tgc inbox get 20260101-3f2a1b
```

```json
{"ok": true, "items": [{"id": "20260101-3f2a1b", "message_id": 1010,
 "chat_id": 424242, "kind": "document", "name": "datos.xlsx",
 "path": "C:\\...\\inbox\\20260101\\...-datos.xlsx", "size": 18432,
 "mime": "application/vnd...", "received_at": 1764000000.0,
 "from_id": 424242, "from_username": "tu_usuario"}], "count": 1}
```

### 5.14 `tgc history`

Historial redactado (sin token) de entradas y salidas del bot:

```bash
tgc history --limit 50
```

```json
{"ok": true, "items": [{"ts": 1764000000.0, "direction": "out",
 "kind": "message", "chat_id": 424242, "message_id": 1001,
 "request_id": null, "text": "Migración completada", "file_path": null,
 "ok": true, "error": null, "meta": {}}], "count": 1}
```

### 5.15 `tgc config`

```bash
tgc config show
tgc config get ui.locale
tgc config get defaults.ask_timeout
tgc config set ui.locale en
tgc config set security.allow_groups true
tgc config set defaults.ask_timeout 600
tgc config set security.allowed_user_ids "[111, 222]"
```

Claves punteadas: `security.*`, `ui.*`, `actions.*`, `log_level`,
`defaults.<nombre>` y `templates.<nombre>` (ver [§8](#8-configuración)).
`config set` valida tipos y claves; `config get` devuelve JSON
`{"ok": true, "key": "...", "value": ...}`.

### 5.16 `tgc commands`

Publica en Telegram la lista de comandos del bot (`setMyCommands`):

```bash
tgc commands
```

```text
✅ Comandos del bot actualizados (4):
  /start — Iniciar y ver el estado del bot
  /help — Ayuda y comandos disponibles
  /status — Estado de la vinculacion y del daemon
  /cancel — Cancelar la pregunta o menu pendiente
```

### 5.17 `tgc capabilities`

Catálogo **machine-readable** del CLI (misma fuente que el parser): comandos,
argumentos, ejemplos, esquema JSON y exit codes. Es lo que un agente debe leer
para descubrir la superficie:

```bash
tgc capabilities --json
```

```json
{"ok": true, "name": "tgc", "version": "1.0.0",
 "json": {"enabled_by": ["--json", "TGC_JSON=1"],
          "stdout": "SOLO el objeto JSON de resultado",
          "stderr": "mensajes humanos y progreso"},
 "global_options": [{"flags": ["--json"], "type": "boolean", "global": true, "...": "..."}],
 "commands": [{"name": "tgc ask", "command": "ask", "summary": "...",
               "usage": "tgc ask TEXTO [--option ...]",
               "options": [{"flags": ["--option"], "repeatable": true, "...": "..."}],
               "examples": ["tgc ask ..."], "json_output": {"status": "..."}}],
 "exit_codes": [{"code": 0, "name": "ok", "description": "ok"}, "..."],
 "env": {"TGC_HOME": "...", "TGC_JSON": "...", "...": "..."},
 "notes": ["..."]}
```

### 5.18 `tgc skill`

Imprime o instala la skill para agentes IA:

```bash
tgc skill --print                                   # imprime el SKILL.md (Markdown)
tgc skill --install .claude/skills/telegram-cli     # copia a DIR/SKILL.md
```

```json
{"ok": true, "installed": true, "path": ".claude/skills/telegram-cli/SKILL.md", "bytes": 15199}
```

Con `--print --json` devuelve `{"ok":true,"installed":false,"path":"...","content":"..."}`.

### 5.19 `tgc version`

```bash
tgc version
tgc version --json
```

```json
{"ok": true, "version": "1.0.0", "python": "3.13.9", "platform": "win32", "home": "..."}
```

---

## 6. Recetas por caso de uso

### 6.1 Avisar de que una tarea terminó (lo más común)

```bash
tgc notify done "Backup completado" --details archivos=312 --duration 47 --json
```

Exit 0 → aviso entregado a Telegram (`message_ids`). Si el bot no está
vinculado, exit 4: pide al usuario `tgc link`.

### 6.2 Pedir aprobación antes de una acción destructiva

```bash
tgc ask "Voy a borrar la tabla users (1.2M filas). ¿Continúo?" \
  --option si --option no --timeout 600 --json
```

- Exit 0 + `status=answered` + `value=si` → adelante.
- Exit 3 + `status=timeout|cancelled` → **no** ejecutes; informa y para.

### 6.3 Preguntar sin bloquear el agente

```bash
tgc ask "¿Reinicio el servicio?" --option si --option no --no-wait --json
# guarda request_id y sigue trabajando
tgc wait "$RID" --timeout 300 --json     # recoge la respuesta
tgc pending --json                        # o consulta qué está abierto
tgc cancel "$RID" --json                  # o cancélalo
```

### 6.4 Pedir una decisión guiada (menú encadenado)

```bash
cat > deploy.json <<'JSON'
{
  "name": "deploy",
  "title": "Despliegue",
  "start": "main",
  "nodes": {
    "main": {"text": "¿Qué entorno?", "options": [
      {"label": "Producción", "value": "prod", "next": "confirm"},
      {"label": "Staging", "value": "staging", "next": "confirm"}]},
    "confirm": {"text": "¿Seguro?", "options": [
      {"label": "Sí, desplegar", "value": "si"},
      {"label": "No", "value": "no"}]}
  }
}
JSON
tgc menu --file deploy.json --json
```

### 6.5 Recoger datos con un formulario

```bash
cat > briefing.json <<'JSON'
{
  "name": "briefing",
  "questions": [
    {"id": "nombre", "text": "¿Nombre del proyecto?", "type": "text"},
    {"id": "presupuesto", "text": "¿Presupuesto (EUR)?", "type": "number",
     "validate": "^[0-9]+$"},
    {"id": "prioridad", "text": "Prioridad", "type": "choice",
     "options": ["Alta", "Media", "Baja"]},
    {"id": "urgente", "text": "¿Es urgente?", "type": "confirm"}
  ]
}
JSON
tgc form --file briefing.json --json
```

### 6.6 Enviar un reporte con adjuntos

```bash
tgc send "Informe semanal adjunto" --file reporte.pdf --format markdown --json
tgc send --photo dashboard.png --caption "Métricas de hoy" --json
tgc send "Diff del PR" --document cambios.diff --silent --json
```

### 6.7 Leer lo que el usuario ha enviado (inbox)

```bash
tgc inbox list --json
# elige un item y obtén su ruta local:
tgc inbox get 20260101-3f2a1b --json
```

### 6.8 Pipeline típico de un agente

```bash
set -e
tgc notify info "Empezando la migración" --json
tgc send "Log inicial" --file migracion.log --silent --json
# ... trabajo ...
if [ $? -eq 0 ]; then
  tgc notify done "Migración completada" --details filas=1240 --duration 312 --json
else
  tgc notify error "La migración falló" --file migracion.log --json
fi
```

> Con `set -e`, recuerda que `ask`/`menu`/`form` salen con 3 si no hay respuesta;
> trátalo como un caso de negocio, no como un fallo técnico.

---

## 7. Menús encadenados y formularios

Los specs se cargan con `--file` (`.json`, o `.yaml`/`.yml` si PyYAML está
instalado) o `--inline JSON`. El motor navega **editando el mismo mensaje** y
siempre responde los callbacks (el móvil no se queda girando). Ver el esquema
completo en [`INTERACTION.md`](INTERACTION.md).

### 7.1 Menú (`MenuSpec`)

```yaml
name: deploy
title: Despliegue
start: main
allow_back: true
allow_cancel: true
timeout: 1800
nodes:
  main:
    text: "¿Qué entorno desplegamos?"
    options:
      - label: Producción
        value: prod
        next: confirm
      - label: Staging
        value: staging
        next: confirm
  confirm:
    text: "¿Confirmas el despliegue en el entorno elegido?"
    options:
      - label: "Sí, adelante"
        value: si
      - label: "No"
        value: no
  final:
    text: "Despliegue lanzado."
    terminal: true
```

- `next` en la opción o mapa `next: {valor_o_etiqueta: nodo}` en el nodo.
- Opción **sin destino** (o nodo `terminal: true`) completa el menú.
- `action` por nodo: `{"kind": "send_file", "path": "..."}` o
  `{"kind": "send_text", "text": "..."}`.
- También se puede navegar escribiendo el número de la opción, `atras` o
  `cancelar` en el chat.

### 7.2 Formulario (`FormSpec`)

```yaml
name: briefing
title: Briefing del proyecto
summary: true
questions:
  - id: nombre
    text: "¿Nombre del proyecto?"
    type: text
    required: true
  - id: presupuesto
    text: "¿Presupuesto en EUR?"
    type: number
    validate: "^[0-9]+$"
    default: "12000"
  - id: prioridad
    text: "Prioridad"
    type: choice
    options: [Alta, Media, Baja]
  - id: urgente
    text: "¿Es urgente?"
    type: confirm
  - id: stack
    text: "Stack"
    type: multi
    options: [Python, Node, Go]
    required: false
```

Tipos y atributos: `text|number|choice|confirm|multi`; `required`, `validate`
(regex), `default`, `help`, `placeholder`. Al terminar se muestra un resumen
editable; al confirmar, `FormResult.responses` trae las respuestas por `id`.

---

## 8. Configuración

`settings.json` se gestiona con `tgc config`; los cambios se aplican en el
siguiente comando (el daemon los recarga al arrancar/operar).

| Clave | Tipo | Defecto | Para qué |
|---|---|---|---|
| `security.allow_others` | bool | `false` | permitir usuarios distintos del owner |
| `security.allow_groups` | bool | `false` | permitir grupos |
| `security.allowed_user_ids` | list[int] | `[]` | otros `user_id` autorizados |
| `security.auto_download` | bool | `true` | descargar archivos entrantes al inbox |
| `security.max_download_mb` | int | `20` | tamaño máximo de descarga |
| `security.max_pending` | int | `8` | asks simultáneos |
| `security.pairing_ttl` | float | `600` | validez del código de vinculación (s) |
| `security.pairing_max_attempts` | int | `5` | intentos del código |
| `security.max_upload_mb` | int | `50` | tamaño máximo de subida |
| `ui.locale` | `es\|en` | `es` | idioma de plantillas |
| `ui.qr` | `auto\|ascii\|png\|none` | `auto` | formato del QR |
| `ui.ascii_charset` | `auto\|unicode\|ascii` | `auto` | charset del QR ASCII |
| `ui.colors` | bool | `true` | colores ANSI |
| `actions.auto_start_daemon` | bool | `true` | auto-arranque del daemon |
| `actions.poll_timeout` | int | `30` | long-poll de `getUpdates` |
| `actions.send_retries` | int | `3` | reintentos de envío |
| `actions.request_timeout` | float | `35` | timeout HTTP de la Bot API |
| `actions.typing_hint` | bool | `true` | enviar «escribiendo…» |
| `log_level` | `debug\|info\|warning\|error\|critical` | `info` | log del daemon |
| `defaults.<nombre>` | número/texto | — | p. ej. `defaults.ask_timeout`: 600 |
| `templates.<nombre>` | texto | — | sobreescribe la plantilla de `notify`/mensajes |

Ejemplos:

```bash
tgc config set ui.locale en
tgc config set defaults.ask_timeout 600
tgc config set security.allowed_user_ids "[111, 222]"
tgc config set templates.done "✅ {title}\n{body}\n{details}"
```

Variables de entorno (no sustituyen a la config, la complementan):

| Variable | Efecto |
|---|---|
| `TGC_HOME` | directorio de datos |
| `TGC_JSON=1` | equivale a `--json` |
| `TGC_API_BASE` | base de la Bot API (local/self-hosted) |
| `TGC_BOT_TOKEN` | token para `tgc link` sin prompt |
| `TGC_LOCALE` | `es`/`en` |
| `TGC_LOG_LEVEL` | nivel del log del daemon |
| `TGC_DAEMON_PORT` | puerto IPC fijo (por defecto efímero) |
| `TGC_DEBUG=1` | traceback completo en errores inesperados |

---

## 9. Diagnóstico y problemas frecuentes

Empieza siempre por:

```bash
tgc status --json
tgc doctor --json
tgc logs --lines 100
```

| Problema | Diagnóstico | Solución |
|---|---|---|
| exit 4 `not_linked` | `status.linked=false` | `tgc link` (lo hace el usuario) |
| exit 5 `daemon` | `status.running=false`; `tgc logs` | `tgc serve`; quita `--no-daemon`; revisa `logs/daemon.log` |
| exit 7 `telegram` | `doctor` check `token` falla | token revocado/cambiado → `tgc link --force`; bot bloqueado → desbloquearlo en Telegram |
| exit 9 `already_linked` | `link.json` con owner | `--force` solo si el usuario lo confirma (guarda `link.bak`) |
| exit 3 `timeout`/`cancelled` | el usuario no respondió o canceló | subir `--timeout`; no reintentar en bucle; `tgc pending`/`tgc cancel` |
| exit 2 `usage` | flags mal | `tgc <comando> --help`; consulta `capabilities --json` |
| QR ilegible | terminal cp1252 | `tgc link --no-qr` o `--method code` |
| `409 Conflict` | dos daemons sobre el mismo bot | `tgc stop` en la otra máquina; `tgc link lan` transfiere la titularidad |
| `doctor` marca `optional` | faltan PyYAML/rich | opcional; instala `telegram-cli[full]` si quieres YAML/estilos |
| archivos que no llegan al inbox | `security.auto_download`/`max_download_mb` | ajusta con `tgc config set` |
| UnicodeEncodeError en consola | consola cp1252 | ya se tolera (`errors=replace`); si usas `--json`, redirige stdout a fichero UTF-8 |

`tgc doctor` **no** arranca el daemon ni modifica nada: es seguro ejecutarlo
siempre.

---

## 10. Seguridad y privacidad

- **Solo el owner**: el bot atiende únicamente al `user_id` vinculado (más los
  `allowed_user_ids`/grupos si se habilitan explícitamente). Cada update se
  filtra y audita.
- **El token nunca se imprime**: `tgc` no lo escribe en stdout, JSON, historial,
  logs ni excepciones; `doctor` lo muestra redactado (`123456789:***`). Para
  automatizar el link usa `TGC_BOT_TOKEN` (no `--token`, que queda en el
  historial del shell).
- **Token cifrado en reposo**: AES-256-GCM con una clave local de 32 B (0600)
  si `cryptography` está instalado; si no, fallback base64 con permisos 0600 y
  aviso en `doctor`.
- **Vinculación de un solo uso**: código de 8 caracteres solo en memoria y
  hash en disco, TTL 10 min, máximo 5 intentos, un único owner; chat privado.
- **Daemon local**: escucha solo en `127.0.0.1`, autenticación por secreto de
  32 B por conexión.
- **LAN**: transferencia cifrada (X25519 + HKDF-SHA256 + AES-GCM) con aprobación
  explícita en el host; sin `cryptography` se rechaza. Sin TLS en la página QR:
  solo LAN de confianza.
- **Historial redactado**: `history.jsonl` pasa todo por `redact()`.
- En una máquina compartida: `tgc unlink --yes` al terminar. Si sospechas
  compromiso, revoca el bot en @BotFather.
- No envíes secretos por Telegram: el canal es privado, pero el teléfono puede
  perderse.

---

## 11. Integración con agentes de IA

1. Instala la skill en el directorio que use tu agente:

   ```bash
   tgc skill --install ~/.claude/skills/telegram-cli      # Claude Code y similares
   tgc skill --print > SKILL.md                            # o guárdala donde toque
   ```

2. Enséñale a descubrir el CLI en tiempo de ejecución:

   ```bash
   tgc capabilities --json
   ```

   Ese JSON es la **fuente de verdad** de comandos, flags, ejemplos y esquemas de
   salida; la skill solo lo explica.

3. Reglas de oro para el agente (están en la skill):
   - invocar siempre con `--json` y leer **stdout** como un único JSON;
   - decidir por exit code + `ok`/`status`;
   - tratar exit 3 como «sin respuesta», no como error técnico;
   - no pedir el token por el chat ni vincular desde el agente;
   - no hacer spam: una notificación por tarea, agrupar detalles;
   - usar `--no-wait` + `tgc wait` si la tarea puede morir.

Ejemplo de wrapper (bash) para un agente:

```bash
tgc_json() {
  local out
  out=$(tgc "$@" --json) || return $?
  printf '%s\n' "$out"
}

tgc_json notify done "Tarea terminada" --details id=42 >/dev/null
```

---

## 12. Referencia rápida

```text
tgc link [--method token|qr|lan|code] [--token T] [--api-base URL] [--force]
         [--no-qr] [--timeout S]
tgc link lan --serve [--yes] [--code X]  |  tgc link lan --join [--code X] [--peer IP:PORT]
tgc unlink [--keep-token] [--yes]
tgc status | tgc doctor
tgc serve [--foreground] | tgc stop | tgc logs [--follow] [--lines N]
tgc send [TEXTO] [--file P ...] [--photo P] [--video P] [--audio P] [--document P]
         [--caption C] [--format html|markdown|plain] [--silent] [--reply-to ID]
tgc ask TEXTO [--option VAL[,ETIQUETA]]... [--options "a,b,c"] [--free-text]
         [--multi] [--timeout S] [--header TEXT] [--no-wait]
tgc wait RID [--timeout S] | tgc cancel RID | tgc pending
tgc menu [--file SPEC|--inline JSON] [--start NODE] [--timeout S]
tgc form [--file SPEC|--inline JSON] [--timeout S]
tgc notify done|error|info|progress TEXTO [--title T] [--details K=V ...]
         [--duration S] [--file P]
tgc inbox list [--limit N] | tgc inbox get ID
tgc history [--limit N]
tgc config show | tgc config get CLAVE | tgc config set CLAVE VALOR
tgc commands
tgc capabilities [--json]
tgc skill [--print|--install DIR]
tgc version
```

Opciones globales (en cualquier posición): `--json`, `--home DIR`,
`--no-color`, `--no-daemon`, `--locale es|en`, `-h/--help`.

Exit codes:

| Código | Nombre | Significado |
|---|---|---|
| 0 | ok | éxito |
| 1 | error | error genérico |
| 2 | usage | argumentos inválidos |
| 3 | timeout | sin respuesta o cancelado por el usuario |
| 4 | not_linked | bot sin vincular |
| 5 | daemon | daemon no disponible / error IPC |
| 6 | denied | denegado por seguridad |
| 7 | telegram | error de la Bot API |
| 8 | qr | QR no representable |
| 9 | conflict | conflicto (ya vinculado, etc.) |
| 130 | interrupted | Ctrl+C |

Con `--json`, los errores salen como
`{"ok": false, "error": {"code": "...", "message": "..."}}` en stdout, con el
mismo mensaje legible en stderr.
