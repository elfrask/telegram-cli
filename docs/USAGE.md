# Guía de uso — `tgc` (telegram-cli)

`tgc` convierte a un agente de IA (o a cualquier script) en un **bot de Telegram
privado**: enviar mensajes y archivos, preguntar y **esperar la respuesta**,
menús encadenados, formularios, notificaciones de «tarea terminada», inbox de
archivos recibidos y **autenticación en dos pasos** (token del bot → login de tu
cuenta), más una **mini app opcional** para desplegar formularios web. Esta guía
va por casos de uso, con comandos reales y la salida que producen.

> Contrato entre módulos: [`INTERFACES.md`](INTERFACES.md). Cómo encaja todo:
> [`ARCHITECTURE.md`](ARCHITECTURE.md). Esquemas de menús/formularios:
> [`INTERACTION.md`](INTERACTION.md). Vinculación/LAN a fondo:
> [`LINKING.md`](LINKING.md). Para agentes: `tgc skill --print` o
> [`../telegram_cli/skill/SKILL.md`](../telegram_cli/skill/SKILL.md). Mini app y
> formularios web a fondo: [`MINIAPP.md`](MINIAPP.md).

## Índice

1. [Requisitos e instalación](#1-requisitos-e-instalación)
2. [Inicio rápido](#2-inicio-rápido)
3. [Conceptos: daemon, home, owner y modo JSON](#3-conceptos-daemon-home-owner-y-modo-json)
4. [Autenticación en dos pasos](#4-autenticación-en-dos-pasos)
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
  - `cryptography` → cifrado del token (`--encrypt`, AES-256-GCM) y LAN P2P.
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
tgc 1.3.0
Python 3.13.9 (win32)
Home: C:\Users\tu_usuario\.tgc
```

Sin instalar, también funciona:

```bash
python -m telegram_cli --help
python -m telegram_cli version
```

El ejecutable es `tgc`; todos los comandos aceptan `--json` y las opciones
globales.

---

## 2. Inicio rápido

La autenticación es de **dos pasos**: primero guardas el token del bot, después
haces login con tu cuenta de Telegram (la cuenta que recibirá los mensajes).

```bash
# 1) Guarda el token del bot (se pide oculto si no lo pasas)
tgc set token
#    o: TGC_BOT_TOKEN="123456:ABC..." tgc set token
#    cifrado opcional:            tgc set token --encrypt

# 2) Inicia sesión: vincula TU cuenta como owner
tgc login
#    muestra deep link + "Código de vinculación: ABCD2345" + QR ASCII
#    abre el enlace en el móvil o envía /start ABCD2345 al bot

# 3) Comprueba que todo está bien
tgc status --json
tgc doctor --json

# 4) Avisa de que una tarea ha terminado
tgc notify done "Migración completada" --details filas=1240 --duration 312

# 5) Pregunta algo y espera la respuesta
tgc ask "¿Despliego a producción?" --option si --option no --timeout 600
```

Durante `tgc login`, el CLI muestra en la **terminal** (stderr) el enlace
`https://t.me/tu_bot?start=ABCD2345`, la línea exacta
`Código de vinculación: ABCD2345` y el QR ASCII. Abre el enlace en el móvil
(o envía `/start ABCD2345` al bot) y listo: ese chat queda vinculado como *owner*.
El código es de un solo uso y caduca a los 10 minutos.

Atajo compatible con v1.0 (hace `set token` + `login` en una sola orden, útil
para scripts):

```bash
tgc link                     # usa TGC_BOT_TOKEN o pide el token oculto
tgc link --token 123456:ABC... --method code
```

---

## 3. Conceptos: servidor local, home, owner y modo JSON

### Servidor local (daemon)

Telegram solo permite **una** conexión `getUpdates` por bot. Por eso `tgc` tiene
un proceso local, el **servidor** (daemon), que hace el polling, atiende a todos
los comandos por un canal IPC en `127.0.0.1` y **encola los mensajes del owner**
para que el agente los lea con `tgc inbox`. Los comandos `tgc` son clientes
efímeros: se conectan, piden la operación, imprimen el resultado y salen.

- Cualquier comando lo **auto-arranca** si no está en marcha (`actions.auto_start_daemon`).
- `tgc server` lo arranca explícitamente y muestra el estado; `tgc server restart`
  lo reinicia sin perder la cola (`state.json`); `tgc server shutdown` lo apaga.
- `--no-daemon` **desactiva el auto-arranque** (útil en tests); si no hay servidor
  el comando falla con exit 5.
- `tgc server --foreground` lo ejecuta en primer plano (útil para depurar; imprime
  NDJSON `{"ok":true,"event":"started"...}` y `{"ok":true,"event":"stopped"...}`
  con `--json`). Los alias `tgc serve` / `tgc stop` siguen funcionando.

### Home (`~/.tgc`)

Directorio de datos. Precedencia: `--home DIR` › `TGC_HOME` › `~/.tgc`
(en Windows `C:\Users\tu_usuario\.tgc`). Contiene:

| archivo | contenido | lo escribe |
|---|---|---|
| `key.token` | **token del bot**: texto plano 0600 o blob AES-256-GCM (`{"v":1,...}`) | `tgc set token` |
| `secrets.json` | **sesión**: owner (cuenta destino), bot, api_base, pairing; **nunca el token** | `tgc login` |
| `miniapp.json` | asociación opcional de la mini app: available, IP/IPv6, puerto, URL, TLS | `tgc setup-app` |
| `tls/<host>/` | certificado HTTPS automático de Let's Encrypt, clave privada y metadatos (0600) | `tgc setup-app --https` / daemon |
| `form/<id>/` | formularios web: `json-form`, `manifest.json`, `state.json`, assets y respuestas | `tgc webform` |
| `settings.json` | configuración (`tgc config`) | CLI |
| `state.json` | offset de updates, asks pendientes, índice de inbox y cola `messages[]` | daemon |
| `key` | clave local 32 B del cifrado (0600) | crypto |
| `history.jsonl` | historial redactado | daemon/CLI |
| `inbox/<fecha>/` | archivos recibidos del owner | daemon |
| `pairing/` | QR PNG efímeros | linker |
| `runtime/daemon.json` | pid/puerto/secreto del daemon | daemon |
| `logs/daemon.log` | log del daemon | daemon |
| `backups/<UTC>/` | copias de `key.token` + `secrets.json` (login --force / logout) | linker/config |
| `link.json` | **layout v1.0 legacy**: se migra solo y se renombra `link.json.migrated` | — |

Aislar un entorno (tests, varias cuentas, demos):

```bash
TGC_HOME="$PWD/.tgc-demo" TGC_API_BASE="http://127.0.0.1:8080" tgc status --json
```

### Owner

La cuenta que completa `tgc login` es el **owner**. `tgc` solo atiende a ese
usuario (salvo `security.allowed_user_ids` y `allow_groups`). Todo lo demás se
ignora y se audita.

### Modo JSON (contrato para agentes)

Con `--json` (o `TGC_JSON=1`) **stdout lleva solo el objeto JSON de resultado**;
los mensajes humanos y el progreso van a **stderr**. Cada comando devuelve un
objeto con `ok: true` o `ok: false`:

```json
{"ok": true, "message_ids": [42], "sent_at": 1764000000.0}
```

```json
{"ok": false, "error": {"code": "not_linked", "message": "No hay token del bot guardado. Ejecuta `tgc set token` primero..."}}
```

El exit code acompaña al JSON: **0** si `ok`, y el código del catálogo de
[§12](#12-referencia-rápida) si no. Sin `--json`, el resultado principal también
va a stdout (en español) y los colores ANSI solo aparecen si stdout es una
terminal.

---

## 4. Autenticación en dos pasos

El modelo v1.1 separa **token del bot** y **sesión/cuenta destino** en dos
archivos distintos. Esto permite, por ejemplo, cifrar o cambiar el token sin
perder el owner, o rotar la cuenta sin re-pegar el token.

### 4.1 `tgc set token` — token del bot (paso 1)

```bash
tgc set token                       # pide el token con entrada oculta (TTY)
TGC_BOT_TOKEN="123456:ABC..." tgc set token
tgc set token 123456:ABC...         # por argumento (queda en el historial del shell)
tgc set token --encrypt             # cifra el token (AES-256-GCM) en key.token
tgc set token --no-encrypt          # fuerza texto plano 0600
tgc set token --api-base http://127.0.0.1:8081   # Bot API local/self-hosted
tgc set token --no-verify           # sin red: guarda sin validar (se validará en login)
```

- Valida el token con `getMe` salvo `--no-verify`. Token rechazado → exit **7**
  (`bad_token`/`telegram`) y **no** se escribe nada.
- Escribe `~/.tgc/key.token` (0600). **No crea sesión**: para eso, `tgc login`.
- `--encrypt`/`--no-encrypt` fuerzan el modo; sin flag se **conserva** el actual
  (y si no había token, texto plano por defecto).
- Si había una sesión de **otro bot**, se conserva y se avisa por `warnings`.

```bash
tgc set token --json
```

```json
{"ok": true,
 "bot": {"id": 123456789, "username": "mi_bot", "name": "Mi Bot"},
 "token_file": "C:\\Users\\tu_usuario\\.tgc\\key.token",
 "encrypted": false,
 "fingerprint": "sha256:86142783810d57f8",
 "warnings": ["el token se guarda en TEXTO PLANO (0600); usa `tgc set token --encrypt`..."]}
```

El token en sí **nunca** aparece: solo el `fingerprint`.

### 4.2 `tgc login` — cuenta destino (paso 2)

Requiere un token guardado (o `--token`). Vincula tu cuenta de Telegram como
owner con un código de un solo uso:

```bash
tgc login                        # método code (por defecto): código + deep link + QR
tgc login --method code          # idem (siempre imprime el código)
tgc login --method qr            # QR del deep link
tgc login --no-qr                # sin QR ASCII
tgc login --force                # re-loguear (backup previo en backups/<UTC>/)
tgc login --token 123456:ABC...  # token puntual (no hace falta set token antes)
tgc login --api-base http://127.0.0.1:8081
tgc login --timeout 120          # caducidad del código (s)
```

- Sin token guardado ni `--token` → exit **4** (`not_linked`) con la pista
  `tgc set token`.
- Ya logueado sin `--force` → exit **9** (`already_linked`); con `--force` hace
  backup en `backups/<UTC>/` y vuelve a loguear.
- Guarda en `secrets.json → session` el owner (cuenta destino), el bot y el
  `api_base`; **nunca el token**.

Salida humana:

```text
✅ Sesion iniciada con @mi_bot
  Owner: @tu_usuario
  Metodo: code
  Token: C:\Users\tu_usuario\.tgc\key.token
  Sesion: C:\Users\tu_usuario\.tgc\secrets.json
```

```bash
tgc login --json
```

```json
{"ok": true, "logged_in": true, "method": "code",
 "bot_username": "mi_bot",
 "owner": {"user_id": 424242, "username": "tu_usuario", "first_name": "Tu"},
 "deep_link": "https://t.me/mi_bot?start=ABCD2345",
 "pairing_code": "ABCD2345", "qr_ascii": "██...", "qr_png": null,
 "url": null, "message": "Sesion iniciada con @mi_bot", "warnings": [],
 "token_file": "C:\\Users\\tu_usuario\\.tgc\\key.token",
 "secrets_file": "C:\\Users\\tu_usuario\\.tgc\\secrets.json",
 "session": {"logged_in": true, "bot": {"id": 123, "username": "mi_bot"},
             "owner": {"user_id": 424242, "username": "tu_usuario"}, "method": "code"}}
```

### 4.3 LAN P2P (transferir la sesión a otra máquina)

```bash
# En el equipo que YA tiene sesión iniciada:
tgc login lan --serve --yes          # publica; muestra el código de un solo uso

# En el equipo nuevo, en la misma WiFi:
tgc login lan --join                 # descubre el peer por UDP y pide el código
tgc login lan --join --code ABCD2345
tgc login lan --join --peer 192.168.1.10:45678 --code ABCD2345
```

Se transfieren token + sesión por un canal cifrado X25519 + HKDF-SHA256 +
AES-GCM (requiere `cryptography`; sin él se rechaza por seguridad). El host queda
«transferido»: no debe seguir corriendo su daemon sobre ese bot (409).

También se admite el atajo compatible `tgc link lan --serve|--join` (idéntico).

### 4.4 `tgc logout` — cerrar sesión

```bash
tgc logout             # para el daemon y borra la sesión; CONSERVA key.token
tgc logout --all       # borra también key.token (sesión + token)
tgc logout --yes       # sin confirmación
```

```json
{"ok": true, "logged_out": true, "token_removed": false,
 "backup": "C:\\Users\\tu_usuario\\.tgc\\backups\\20260101T120000Z"}
```

Antes de borrar hace backup en `backups/<UTC>/`. Tras `logout` (sin `--all`) un
`tgc login` vuelve a usar el token guardado sin volver a pedirlo.

### 4.5 Atajos compatibles v1.0: `tgc link` y `tgc unlink`

```bash
tgc link                        # = set token (env/prompt) + login
tgc link --token TOKEN          # = set token TOKEN + login
tgc link --method code|qr|lan   # misma semántica de login
tgc unlink --yes                # = logout --all
tgc unlink --keep-token --yes   # = logout
```

Los flags y el JSON de `link`/`unlink` se mantienen compatibles (`method`,
`bot_username`, `owner`, `deep_link`, `pairing_code`, `qr_ascii`, `unlinked`,
`kept_token`), añadiendo `logged_in`, `token_file`, `secrets_file`, `session`,
`token_removed` y `backup`.

### 4.6 Migración automática desde v1.0

Si existe el `link.json` antiguo (en `~/.tgc` o en `~/.telegram-cli`, override
`TGC_LEGACY_HOME`), cualquier lectura (`tgc status`, `doctor`, cualquier comando)
lo migra solo: escribe `key.token` + `secrets.json` y renombra el original a
`link.json.migrated`. El token se descifra y se guarda en el modo actual
(texto plano 0600 por defecto).

### 4.7 Re-login, rotación y Bot API local

```bash
tgc login --force                          # re-loguear (backup + nuevo pairing)
tgc set token --api-base http://127.0.0.1:8081   # cambia token y api_base
tgc set api-base http://127.0.0.1:8081           # solo api_base
```

`tgc set api-base URL` guarda `api_base` en `secrets.json` sin tocar token ni
sesión. Se aplica al reiniciar el servidor (`tgc server restart` y el siguiente
comando lo
arranca).

---

## 5. Comandos, uno a uno

### 5.1 `tgc set token`

Ver [§4.1](#41-tgc-set-token--token-del-bot-paso-1). Flags: `[TOKEN]`,
`--encrypt`, `--no-encrypt`, `--api-base URL`, `--no-verify`, `--json`.

### 5.2 `tgc set api-base`

```bash
tgc set api-base https://api.telegram.org
tgc set api-base http://127.0.0.1:8081 --json
```

```json
{"ok": true, "api_base": "http://127.0.0.1:8081",
 "secrets_file": "C:\\Users\\tu_usuario\\.tgc\\secrets.json"}
```

### 5.3 `tgc login`

Ver [§4.2](#42-tgc-login--cuenta-destino-paso-2). Flags: `--method code|qr|lan`,
`--force`, `--timeout S`, `--no-qr`, `--token T`, `--api-base URL`, y para LAN
`--serve|--join`, `--code X`, `--peer IP:PUERTO`, `--yes`, `--json`.

### 5.4 `tgc logout`

Ver [§4.4](#44-tgc-logout--cerrar-sesión). Flags: `--all`, `--yes`, `--json`.

### 5.5 `tgc link` (atajo compat)

Ver [§4.5](#45-atajos-compatibles-v10-tgc-link-y-tgc-unlink). Flags:
`--method token|qr|lan|code`, `--token`, `--api-base`, `--force`, `--no-qr`,
`--timeout`, `--serve`, `--join`, `--yes`, `--code`, `--peer`, `--json`.

### 5.6 `tgc unlink` (atajo compat)

```bash
tgc unlink --yes
tgc unlink --keep-token --yes
```

```json
{"ok": true, "unlinked": true, "kept_token": false,
 "logged_out": true, "token_removed": true,
 "backup": "C:\\Users\\tu_usuario\\.tgc\\backups\\20260101T120000Z"}
```

Si no había sesión ni token: `unlinked: false` y exit 0.

### 5.7 `tgc status`

Estado del daemon y de la autenticación. **No arranca** el daemon y **no falla**
si no lo hay (exit 0).

> **Para agentes:** ejecutá `tgc status --json` si es tu primera vez con `tgc` o
> antes de dar por hecho que no está configurado. Las credenciales viven en
> `~/.tgc` (`key.token` + `secrets.json`), **no** en variables de entorno: que no
> haya `TGC_*` configuradas no significa que `tgc` no funcione. Si `linked` y
> `logged_in` son `true`, seguí usándolo; solo si son `false` pedile al humano
> `tgc set token` y `tgc login`.

```bash
tgc status
```

```text
● Daemon: en ejecucion (pid 32140, puerto 55123, uptime 1h 02m)
  Logueado: si — @mi_bot (owner @tu_usuario) · login: code
  Mini app: no asociada (opcional: `tgc setup-app`)
  Home: C:\Users\tu_usuario\.tgc
  Token: C:\Users\tu_usuario\.tgc\key.token
  Sesion: C:\Users\tu_usuario\.tgc\secrets.json
```

Sin daemon:

```text
○ Daemon: sin daemon
  Logueado: no (hay token guardado pero falta `tgc login`)
  Home: C:\Users\tu_usuario\.tgc
  Token: C:\Users\tu_usuario\.tgc\key.token
  Sesion: C:\Users\tu_usuario\.tgc\secrets.json
  Pista: `tgc server` lo arranca (o cualquier comando lo auto-arranca).
```

```json
{"ok": true, "running": true, "linked": true, "logged_in": true,
 "session": {"logged_in": true, "bot": {"id": 123, "username": "mi_bot"},
             "owner": {"user_id": 424242, "username": "tu_usuario"},
             "method": "code", "logged_in_at": 1764000000.0,
             "api_base": "https://api.telegram.org",
             "token_present": true, "token_encrypted": false,
             "token_fingerprint": "sha256:...", "token_mode": "plain",
             "token_file": "...", "secrets_file": "...", "home": "..."},
 "paths": {"home": "C:\\Users\\tu_usuario\\.tgc",
            "token_file": "C:\\Users\\tu_usuario\\.tgc\\key.token",
            "secrets_file": "C:\\Users\\tu_usuario\\.tgc\\secrets.json"},
 "app": {"configured": false, "available": false, "usable": false,
         "url": null, "local_url": null, "host": null, "port": 8787,
         "server_running": false, "pending_verification": false,
         "forms_count": 0, "warnings": []},
 "daemon": {"running": true, "pid": 32140, "port": 55123, "uptime": 3721.5,
            "bot_username": "mi_bot", "owner_username": "tu_usuario",
            "pending": 0, "api_base": "https://api.telegram.org", "...": "..."},
 "home": "C:\\Users\\tu_usuario\\.tgc"}
```

### 5.8 `tgc doctor`

Diagnóstico de la instalación. **Siempre sale 0**; la salud está en `healthy`:

```bash
tgc doctor
```

```text
tgc doctor — diagnostico de la instalacion
  [ OK  ] python: 3.13.9 (C:\Program Files\Python313\python.exe)
  [ OK  ] home: C:\Users\tu_usuario\.tgc (escritura OK)
  [ OK  ] crypto: cryptography disponible · clave local presente
  [AVISO] token_file: C:\Users\tu_usuario\.tgc\key.token · texto plano 0600
          → Sugerencia: `tgc set token --encrypt` para cifrar el token.
  [ OK  ] session: sesion iniciada: @mi_bot (owner @tu_usuario, metodo code) · api_base https://api.telegram.org
  [ OK  ] token: getMe OK: @mi_bot (token 123456789:***)
  [AVISO] daemon: sin daemon (se auto-arranca al usar un comando)
  [ OK  ] qr: encoder QR disponible · charset unicode · PNG si
  [AVISO] optional: disponibles: ninguna · faltan: PyYAML, rich
  [ OK  ] api_base: https://api.telegram.org

Resultado: saludable (0 fallos, 4 avisos)
```

Comprueba: Python, home y permisos de escritura, backend de cifrado,
`key.token` (existe, permisos, cifrado → avisa si texto plano), `secrets.json`
(sesión válida), token (`getMe` con el token **redactado**), daemon, encoder QR,
dependencias opcionales y `api_base`.

Comprobaciones nuevas de v1.1 (JSON): `checks[]` incluye `token_file` y `session`
además de `token`, `daemon`, `qr`, `optional`, `api_base`, `home`, `python`,
`crypto`.

### 5.9 `tgc probe token` / `tgc probe session`

Pruebas activas de credenciales: **no arrancan el daemon**. `probe token` lee
`key.token` (descifrándolo si hace falta) y valida el bot con `getMe`;
`probe session` valida `secrets.json`, comprueba que el bot coincide con el
token y envía un mensaje de prueba al owner.

```bash
tgc probe token --json
tgc probe session --json
tgc probe session --no-send --json   # solo valida, sin escribir en Telegram
```

```json
{"ok": true, "valid": true, "kind": "token",
 "bot": {"id": 123, "username": "mi_bot", "name": "Mi Bot"},
 "fingerprint": "sha256:...", "encrypted": true,
 "api_base": "https://api.telegram.org", "elapsed_ms": 42}
```

```json
{"ok": true, "valid": true, "kind": "session", "sent": true,
 "message_id": 17, "chat_id": 424242,
 "owner": {"user_id": 424242, "chat_id": 424242, "username": "owner_test"},
 "bot": {"id": 123, "username": "mi_bot", "name": "Mi Bot"},
 "method": "code", "elapsed_ms": 61}
```

Exit codes: 0 si la prueba pasa; 4 si falta token o sesión; 7 si la Bot API
rechaza el token o no puede enviar al owner; 1 si token y sesión no coinciden.
Ninguna salida contiene el token, solo el fingerprint.

### 5.10 `tgc server` (status / restart / shutdown)

```bash
tgc server                     # arranca si hace falta (idempotente) y muestra el estado
tgc server status --json       # {"running":true,"pid":...,"port":...,"uptime":...,"unread_messages":N}
tgc server restart --json      # reinicio seguro: conserva cola y offset
tgc server shutdown --json     # lo apaga (la cola queda en state.json)
tgc server --foreground        # primer plano, logs en la terminal
```

```json
{"ok": true, "started": true, "already_running": false,
 "pid": 32140, "port": 55123, "version": "1.1.0", "home": "..."}
```

`restart`: `{"ok":true,"restarted":true,"was_running":true,"stopped":true,"pid":...}`.
`shutdown`: `{"ok":true,"stopped":true,"was_running":true,"pid":...}`.
Alias compat: `tgc serve` (arranca) y `tgc stop` (apaga).

### 5.11 `tgc logs`

```bash
tgc logs                 # últimas 50 líneas
tgc logs --lines 200
tgc logs --follow        # sigue el fichero (Ctrl+C para salir)
```

JSON: `{"ok": true, "path": "...", "lines": ["..."], "follow": false, "exists": true}`.
Con `--follow --json` emite NDJSON `{"ok":true,"event":"line","line":"..."}`.

### 5.12 `tgc send`

Envía texto y/o archivos al owner.

```bash
tgc send "Despliegue terminado"
tgc send "Informe semanal" --file reporte.pdf --format markdown
tgc send --photo captura.png --caption "Estado de la UI"
tgc send "Log del fallo" --document error.log --reply-to 42
tgc send --video demo.mp4 --silent
tgc send --text-file informe.md --format markdown
```

| Flag | Efecto |
|---|---|
| `--file P` | archivo (tipo autodetectado por extensión; repetible) |
| `--text-file P` | lee el texto del mensaje de un archivo UTF-8 (útil para multilínea; no combinar con TEXTO) |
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

> En Windows, si invocás `tgc` a través de un wrapper `.cmd`/`.bat`, los
> argumentos con saltos de línea se cortan en el primer salto. Para mensajes o
> preguntas multilínea usá `--text-file ARCHIVO` (o mandá el contenido como
> documento `.md`).

Las rutas de archivo admiten variables: `$captures`, `$inbox`, `$home`,
`$logs`, `$runtime`, `$backups` y `$pairing` (o `${captures}`). Cita el valor
para que tu shell no lo expanda antes: `tgc send --file '$captures/panel.png'`.
`$$` deja un `$` literal; una variable desconocida da exit 2. Ver [§5.28](#528-tgc-screenshot).

### 5.13 `tgc ask`

Pregunta al owner y **espera** la respuesta. Desde v1.2 puede **encadenar varias
preguntas en un solo comando** con `--next`; el texto libre está activo por
defecto (siempre se puede responder escribiendo) y cada pregunta permite
cancelar.

```bash
# Una pregunta (compat v1.1)
tgc ask "¿Despliego a producción?" --option si --option no --timeout 600
tgc ask "¿Qué nombre le pongo?" --free-text --timeout 120
tgc ask "¿Qué módulos despliego?" --multi --option api --option web --option worker
tgc ask "¿Sigo?" --no-wait
tgc ask --text-file pregunta.txt --option si --option no --timeout 86400

# Varias preguntas encadenadas: las flags tras cada --next aplican a esa pregunta
tgc ask "¿Entorno?" --option prod,Producción --option staging,Staging \
        --next "¿Nombre del release?" --no-free-text \
        --next "¿Notas para el equipo?" --timeout 120
```

| Flag | Efecto |
|---|---|
| `--option VAL` / `--option VAL,ETIQUETA` | botón de la pregunta **actual** (repetible) |
| `--text-file P` | lee el texto de la primera pregunta de un archivo UTF-8 (multilínea; no combinar con TEXTO) |
| `--options "a,b,c"` | varias opciones simples de la pregunta actual |
| `--next TEXTO` | **añade otra pregunta**; las flags siguientes aplican a ella |
| `--free-text` | permite responder escribiendo (ya es el **defecto**; no-op compat) |
| `--no-free-text` | solo se puede responder con las opciones de la pregunta |
| `--multi` | elegir varias opciones (`values`) y cerrar con «✅ Listo» |
| `--no-cancel` | quita el botón «✖ Cancelar» de todas las preguntas |
| `--timeout S` | timeout de la pregunta actual (defecto 300 s) |
| `--total-timeout S` | timeout máximo de **toda la cadena** |
| `--header TEXTO` | contexto encima de la pregunta actual |
| `--no-wait` | no espera: imprime `request_id` y sale 0 |

Salida humana de una cadena (progreso por stderr, resultado por stdout):

```text
Enviadas 3 preguntas encadenadas. Esperando respuestas...
Pregunta 1/3: ¿Entorno? → prod
Pregunta 2/3: ¿Nombre del release? → Atlas 2.1
Pregunta 3/3: ¿Notas para el equipo? → desplegar el viernes
✅ Respuestas (3/3):
  1. ¿Entorno? → prod
  2. ¿Nombre del release? → Atlas 2.1
  3. ¿Notas para el equipo? → desplegar el viernes
```

JSON (todas respondidas):

```json
{"ok": true, "status": "answered", "request_id": "a1b2c3d4", "total": 3,
 "cancelled_at": null,
 "responses": [
   {"question": "¿Entorno?", "question_id": "q1", "index": 0,
    "status": "answered", "value": "prod", "label": "Producción",
    "text": null, "values": [], "elapsed": 9.1},
   {"question": "¿Nombre del release?", "question_id": "q2", "index": 1,
    "status": "answered", "value": "Atlas 2.1", "label": null,
    "text": "Atlas 2.1", "values": [], "elapsed": 14.0},
   {"question": "¿Notas para el equipo?", "question_id": "q3", "index": 2,
    "status": "answered", "value": "desplegar el viernes", "label": null,
    "text": "desplegar el viernes", "values": [], "elapsed": 8.2}],
 "value": "prod", "label": "Producción", "text": null, "values": [],
 "by_user_id": 424242, "by_username": "tu_usuario", "message_id": 1005,
 "started_at": 1764000000.0, "answered_at": 1764000031.3, "elapsed": 31.3,
 "error": null}
```

Los campos `value`/`label`/`text`/`values` de nivel raíz son **compat v1.1**:
replican la primera pregunta.

Cancelar o no responder **también** devuelven JSON, pero con exit **3**. Se
conservan las respuestas ya dadas:

```json
{"ok": false, "status": "cancelled", "request_id": "a1b2c3d4", "total": 3,
 "cancelled_at": 1,
 "responses": [{"question": "¿Entorno?", "index": 0, "status": "answered",
                "value": "prod", "...": "..."}], "...": "..."}
```

```json
{"ok": false, "status": "timeout", "request_id": "a1b2c3d4", "total": 2,
 "responses": [{"index": 0, "status": "answered", "...": "..."},
               {"index": 1, "status": "timeout", "...": "..."}], "...": "..."}
```

`--no-wait`:

```json
{"ok": true, "status": "pending", "request_id": "a1b2c3d4", "message_id": 1005,
 "total": 3,
 "questions": [{"text": "¿Entorno?", "index": 0, "id": "q1"},
               {"text": "¿Nombre del release?", "index": 1, "id": "q2"},
               {"text": "¿Notas para el equipo?", "index": 2, "id": "q3"}]}
```

#### Responder con varias respuestas

Cada pregunta incluye el botón **«➕ Responder con varias respuestas»**. Al
tocarlo, la pregunta pasa al estado **«respuestas múltiples»** y el menú cambia
a:

- las opciones de la pregunta, que ahora se pueden marcar/desmarcar;
- **«✅ Aceptar y enviar»**: responde con **todas** las respuestas juntadas
  (textos y opciones, en el orden recibido) y cierra la pregunta;
- **«↩️ Volver a modo selección o respuesta única»**: descarta lo juntado y
  vuelve al modo normal.

Mientras está en respuestas múltiples, cada mensaje de texto (o caption) que
el usuario manda como respuesta se acumula; **tgc no manda mensajes nuevos**:
edita el mismo mensaje de la pregunta y muestra el estado y la lista de
respuestas. Al aceptar, el JSON trae todas las respuestas en `values[]` (en
orden) y el `value`/`label`/`text` compatible según el caso. Si se intenta
aceptar sin respuestas, el bot avisa por `answerCallbackQuery` y la pregunta
sigue abierta. Si se vuelve con al menos una respuesta, aparece una
confirmación («🗑️ Descartar y volver» / «↩️ Seguir respondiendo») y se avisa
que se descartarán; sin respuestas, vuelve directo al modo normal.

#### Responder citando otros mensajes

Mientras hay una única pregunta abierta, el usuario puede responder **citando
cualquier otro mensaje del chat** (un informe, una captura, un mensaje
anterior), no solo el mensaje de la pregunta. También cuenta el texto de un
caption (foto/documento con texto). Con varias preguntas abiertas, citar el
mensaje de la pregunta desambigua. Los adjuntos sin caption no responden el
`ask`: van a la bandeja (`tgc inbox`).

### 5.14 `tgc wait` / `tgc cancel` / `tgc pending`

```bash
tgc wait a1b2c3d4 --timeout 300      # recupera la respuesta (o espera)
tgc cancel a1b2c3d4                  # cancela la pregunta (o la cadena completa)
tgc pending                          # lista asks/menús abiertos
```

`tgc wait` devuelve el **mismo `AskResult`** que `tgc ask` (incluye `responses[]`
y `total` si era una cadena) e imprime todas las respuestas por stdout.

```json
{"ok": true, "items": [{"request_id": "a1b2c3d4", "kind": "ask",
 "chat_id": 424242, "text": "¿Sigo?", "created_at": 1764000000.0,
 "seconds_left": 298.0}], "count": 1}
```

### 5.15 `tgc menu`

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

### 5.16 `tgc form`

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

### 5.17 `tgc notify`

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

### 5.18 `tgc inbox list` / `tgc inbox get` / `tgc inbox wait`

La bandeja contiene los **mensajes del owner** (texto, respuestas y adjuntos) y
los **archivos** descargados a `<home>/inbox/<fecha>/`.

```bash
tgc inbox list --limit 20                 # mensajes + archivos
tgc inbox list --unread --json            # solo mensajes sin leer
tgc inbox list --type messages --limit 50
tgc inbox get msg-424242-1003 --json      # lee un mensaje y lo marca leído
tgc inbox get 20260101-3f2a1b             # detalle de un archivo
tgc inbox wait --timeout 300 --json       # bloquea hasta el próximo mensaje sin leer
```

```json
{"ok": true, "items": [{"id": "msg-424242-1003", "type": "message",
 "kind": "message", "message_id": 1003, "chat_id": 424242,
 "text": "hola, ¿cómo va?", "truncated": false, "files": [],
 "reply_to": {"message_id": 1001, "text": "Migración completada", "direction": "out"},
 "received_at": 1764000000.0, "from_username": "tu_usuario", "read": false,
 "unread": true}], "count": 1, "unread": 1, "messages": 1, "files": 0}
```

- Cada mensaje lleva `type:"message"`; los archivos `type:"file"` (misma forma que
  antes: `id`, `kind`, `name`, `path`, `size`, `mime`, ...).
- `reply_to` aparece cuando el usuario respondió a un mensaje concreto (por
  ejemplo a un `tgc send`): trae `message_id`, `text` y `direction`.
- `inbox get` y `inbox wait` marcan leído. `inbox wait` devuelve
  `{"ok":true,"timed_out":false,"item":{...}}` (exit 0) o
  `{"ok":true,"timed_out":true,"item":null}` (exit 3 si vence `--timeout`; por
  defecto 60 s, máximo 1 h). La cola se guarda en `state.json` (200 mensajes) y
  sobrevive a reinicios.
- Los mensajes que consumen un `ask`/`menu` pendiente o que son comandos del bot
  (`/start`, `/help`, `/status`, `/cancel`) **no** entran en la bandeja.

### 5.19 `tgc history`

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

### 5.20 `tgc config`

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

### 5.21 `tgc commands`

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

### 5.22 `tgc capabilities`

Catálogo **machine-readable** del CLI (misma fuente que el parser): comandos,
argumentos, ejemplos, esquema JSON y exit codes. Es lo que un agente debe leer
para descubrir la superficie. En v1.1 son **28 comandos**, incluidos `set`
(con `subcommands: token|api-base`), `login` y `logout`:

```bash
tgc capabilities --json
```

```json
{"ok": true, "name": "tgc", "version": "1.3.0",
 "command_names": ["set", "login", "logout", "link", "unlink", "status", "..."],
 "commands": [{"name": "tgc set", "command": "set",
               "summary": "Autenticacion (paso 1)...",
               "subcommands": [{"command": "set token", "usage": "..."},
                               {"command": "set api-base", "usage": "..."}],
               "options": [...], "examples": [...], "json_output": {...}}],
 "exit_codes": [{"code": 4, "name": "not_linked", "...": "..."}],
 "exit_code_map": {"0": "ok", "4": "not_linked", "...": "..."},
 "env": {"TGC_HOME": "...", "TGC_BOT_TOKEN": "...", "...": "..."},
 "global_options": [...], "json": {"stdout": "SOLO el objeto JSON ..."}, "...": "..."}
```

### 5.23 `tgc skill`

Imprime o instala la skill para agentes IA:

```bash
tgc skill --print                                   # imprime el SKILL.md (Markdown)
tgc skill --install .claude/skills/telegram-cli     # copia a DIR/SKILL.md
```

```json
{"ok": true, "installed": true, "path": ".claude/skills/telegram-cli/SKILL.md", "bytes": 15199}
```

Con `--print --json` devuelve `{"ok":true,"installed":false,"path":"...","content":"..."}`.

### 5.24 `tgc version`

```bash
tgc version
tgc version --json
```

```json
{"ok": true, "version": "1.3.0", "python": "3.13.9", "platform": "win32", "home": "..."}
```

### 5.25 `tgc screenshot`

Captura un monitor (o una región) y la guarda en `<home>/captures`. Sin
dependencias obligatorias: GDI en Windows; PNG y BMP con `zlib`/`struct`;
JPEG solo si Pillow está instalado (opcional). En otros SO se usa
`Pillow.ImageGrab`.

```bash
tgc screenshot --json                         # monitor primary, archivo con timestamp
tgc screenshot --display 1 --offset 100,200 --size 800,600 --output panel.png --json
tgc screenshot --display all --output escritorio.jpg --json
tgc send --file '$captures/panel.png' "Estado del panel"
```

| Flag | Efecto |
|---|---|
| `--display MONITOR` | `primary` (defecto), `all` (escritorio virtual), índice `0`/`1`... o nombre `\\.\DISPLAY1` |
| `--offset x,y` | origen en píxeles relativo al monitor elegido |
| `--size x,y` | ancho,alto; por defecto hasta la esquina inferior derecha |
| `--output ARCHIVO` | nombre bajo `$captures` (o `$captures/nombre`); extensiones `.png` (defecto), `.bmp`, `.jpg`/`.jpeg` |

```json
{"ok": true, "file": "captures/panel.png", "variable": "$captures/panel.png",
 "path": "C:\\...\\.tgc\\captures\\panel.png",
 "display": {"index": 0, "name": "\\\\.\\DISPLAY1", "left": 0, "top": 0,
             "width": 1920, "height": 1080, "primary": true},
 "offset": {"x": 100, "y": 200}, "size": {"width": 800, "height": 600},
 "format": "png", "bytes": 123456}
```

Exit 0 si guarda; 2 si `--offset`/`--size`/`--display`/`--output` son inválidos;
1 si el sistema no puede capturar o codificar. `--output` nunca puede salir de
`$captures` (ni con `..` ni con una ruta absoluta). Las tres flags son
**opcionales**: sin `--display` se usa el monitor principal, sin `--offset` se
empieza en `(0,0)` y sin `--size` se captura hasta la esquina inferior derecha.

### 5.26 `tgc display list`

Pregunta al sistema cuántos monitores hay. `tgc display` sin subcomando hace
lo mismo.

```bash
tgc display list --json
```

```json
{"ok": true, "count": 2,
 "displays": [
   {"index": 0, "name": "\\\\.\\DISPLAY1", "left": 0, "top": 0,
    "width": 1920, "height": 1080, "primary": true},
   {"index": 1, "name": "\\\\.\\DISPLAY2", "left": 1920, "top": 0,
    "width": 1536, "height": 864, "primary": false}],
 "primary_index": 0,
 "virtual": {"index": 2, "name": "all", "left": 0, "top": 0,
             "width": 3456, "height": 1080, "primary": false}}
```

Usa `index` con `tgc screenshot --display 1`, o `all` para el escritorio
virtual. `--offset` es relativo al origen del monitor elegido (o al del
virtual con `all`).

### 5.27 `tgc setup-app` (mini app, paso 3 opcional)

Asocia la mini app local. Detecta la IPv6 pública **estable** de la máquina
(evita las direcciones temporales), arma un enlace con DNS wildcard
(`sslip.io`/`nip.io`) y levanta el servidor web dentro del daemon. El comando
muestra un **código de 4 dígitos**; el owner abre el enlace, lo ingresa y
`tgc status --json` pasa a tener `app.available: true`. También puede
inicializarse sin código: si la URL se registra en **BotFather** y se abre la
Mini App desde Telegram, el `initData` firmado del owner se valida con el token
del bot y se asocia automáticamente (ver [`MINIAPP.md`](MINIAPP.md)).

```bash
tgc setup-app --https --json
# {"url":"https://2803-...-b325.sslip.io:8787",
#  "local_url":"https://[::1]:8787","code":"0427","https":true, ...}
tgc setup-app --wait --timeout 600
tgc status --json
```

Sin `--wait` el comando termina enseguida y el servidor sigue abierto en el
daemon. `--host 127.0.0.1 --port 0 --dns-provider none` sirve para probar en
local. `--https` obtiene/renueva un certificado de Let's Encrypt por ACME
HTTP-01 (puerto 80; es lo que exige BotFather para una Mini App y lo que habilita
el botón `web_app`); también sirve para cámara, micrófono y geolocalización en
vivo. `--tls-cert`/`--tls-key` usan un certificado propio. `--acme-email` es un
contacto opcional para Let's Encrypt. `--force` vuelve a pedir verificación. Si
el firewall de Windows bloquea `python.exe`, la conexión externa y ACME fallan:
permití TCP 80 y el puerto web (8787 por defecto). Ver todas las opciones y el
detalle en [`MINIAPP.md`](MINIAPP.md).

**Siguiente paso después de BotFather:** BotFather no notifica a tgc cuándo se
registra la Mini App. Después de registrarla, abrila desde Telegram (enlace de
BotFather, botón del bot o `https://t.me/<bot>/<app>`): la página envía el
`initData` a `POST /api/telegram-init`, tgc verifica firma HMAC-SHA-256, owner y
`auth_date` reciente, y la marca `available: true` sin pedir el código. Un
`initData` de otra cuenta recibe 403. El código de 4 dígitos queda como
alternativa para abrir la URL en un navegador normal. Si reiniciás el daemon,
el servidor web se reabre aunque esté pendiente (`pending_initialization: true`)
y se puede inicializar igual desde Telegram; el código en memoria se pierde, así
que si lo querés de nuevo ejecutá `tgc setup-app --https` (reutiliza el
certificado).

```json
{"ok":true,"available":false,"verified":false,"already_available":false,
 "url":"https://...sslip.io:8787","local_url":"https://[::1]:8787",
 "host":"2803:...","port":8787,"scheme":"https","https":true,"tls_auto":true,
 "cert_expires_at":1803152481.0,"dns_provider":"sslip.io",
 "code":"0427","expires_at":1797546275.0,"warnings":["..."],
 "app":{"configured":true,"available":false,"pending_initialization":false,
        "pending_verification":true}}
```

### 5.28 `tgc webform`

Despliega un formulario web servido en `/form/<id>` y envía al chat un mensaje
con el enlace (botón de URL y, si es HTTPS, también botón `web_app`). El agente
puede construirlo con flags o con un JSON:

```bash
tgc webform --title "Briefing" \
  --field '{"id":"nombre","type":"text","label":"Nombre","required":true}' \
  --field '{"id":"foto","type":"camera","label":"Foto"}' \
  --markdown '## Instrucciones' --image '$captures/panel.png' --json

tgc webform --json-input form.json --json
tgc webform --id briefing --json              # reutilizar / reabrir
tgc webform --id briefing --cancel --json     # cancelar
```

El JSON del formulario (copia literal en `~/.tgc/form/<id>/json-form`) admite
campos `text`, `textarea`, `number`, `select`, `radio`, `multiselect`, `file`,
`image`, `audio`, `video`, `camera`, `motion`, `location`, `signature`, etc., y
bloques de contenido markdown/imagen/audio. Con `--uses N` se aceptan varias
respuestas; al agotarse el formulario queda `completed`. `state.json` guarda
usos, `available` y `cancelled`. Las respuestas están en `responses/` y también
en `/form/<id>/responses` (con token privado que devuelve el comando). Esquema
completo en [`MINIAPP.md`](MINIAPP.md).

```json
{"ok":true,"form_id":"briefing","url":"https://.../form/briefing",
 "responses_url":"https://.../form/briefing/responses?token=...",
 "uses_remaining":1,"status":"available","message_ids":[1012],
 "webapp_button":true,"telegram_text":"Formulario: Briefing\n..."}
```

---

## 6. Recetas por caso de uso

### 6.1 Primera configuración de un agente/equipo

```bash
tgc set token --encrypt              # pide el token oculto; llénalo desde @BotFather
tgc login                            # abre el deep link/QR y pulsa Start
tgc status --json                    # {"linked":true,"logged_in":true,...}
```

En una máquina ya autenticada, para transferir: `tgc login lan --serve --yes` y
en la nueva `tgc login lan --join --code <código>`.

### 6.2 Avisar de que una tarea terminó (lo más común)

```bash
tgc notify done "Backup completado" --details archivos=312 --duration 47 --json
```

Exit 0 → aviso entregado a Telegram (`message_ids`). Si falta autenticación,
exit 4: pide al usuario `tgc set token`/`tgc login`.

### 6.3 Pedir aprobación antes de una acción destructiva

```bash
tgc ask "Voy a borrar la tabla users (1.2M filas). ¿Continúo?" \
  --option si --option no --timeout 600 --json
```

- Exit 0 + `status=answered` + `value=si` → adelante.
- Exit 3 + `status=timeout|cancelled` → **no** ejecutes; informa y para.

### 6.4 Preguntas encadenadas (varias decisiones en un solo comando)

Cuando necesitas **varias respuestas del usuario en un mismo flujo**, `tgc ask`
puede encadenar preguntas con `--next`. Cada pregunta tiene sus propias opciones,
su timeout y su header; el usuario puede **siempre** responder escribiendo o
cancelar (salvo `--no-free-text` / `--no-cancel`).

```bash
# 2 preguntas: botón + texto libre
tgc ask "¿Despliego a producción?" --option si --option no \
        --next "¿Alguna nota para el registro?" --timeout 120 --json

# 3 preguntas con opciones distintas y un límite global de 10 minutos
tgc ask "¿Entorno?" --option prod,Producción --option staging,Staging \
        --next "¿Nivel de riesgo?" --options "bajo,medio,alto" --no-free-text \
        --next "¿Apruebas el despliegue? (sí/no)" \
        --total-timeout 600 --json
```

Progreso humano (stderr):

```text
Enviadas 2 preguntas encadenadas. Esperando respuestas...
Pregunta 1/2: ¿Despliego a producción? → si
Pregunta 2/2: ¿Alguna nota para el registro? → desplegar tras el backup
✅ Respuestas (2/2):
  1. ¿Despliego a producción? → si
  2. ¿Alguna nota para el registro? → desplegar tras el backup
```

Respuestas por JSON: `responses[i]` (0-based) con
`question`, `question_id`, `index`, `status`, `value`, `label`, `text`,
`values`, `elapsed`; además `total` y `cancelled_at`, y los campos
`value`/`label`/`text` de la primera pregunta por compat v1.1 (ver [§5.13](#513-tgc-ask)).

**Cancelar**: el usuario puede pulsar «✖ Cancelar» o escribir `cancelar`/`cancel`
(o `/cancel` en el chat). La cadena termina con `status="cancelled"`,
`cancelled_at` = índice de la pregunta cancelada, `responses[]` conserva las ya
respondidas y el exit code es **3**. **Timeout**: `--timeout` aplica a cada
pregunta (defecto 300 s), `--total-timeout` a la cadena completa; el JSON marca
`status="timeout"` y las preguntas previas se conservan (exit 3).

**No bloquear** (tareas largas): lanza la cadena con `--no-wait`, guarda el
`request_id` y recógela cuando quieras con `tgc wait`:

```bash
RID=$(tgc ask "¿Sigo?" --option si --option no \
              --next "¿Comentario?" --no-wait --json | python -c "import json,sys;print(json.load(sys.stdin)['request_id'])")
# ... mientras tanto haces otras cosas ...
tgc wait "$RID" --timeout 600 --json     # AskResult completo con responses[]
```

**¿ask encadenado, menu o form?** Usa:

- `tgc ask --next ...` para **pocas decisiones puntuales** (2–4) donde cada
  pregunta es independiente y quieres el resultado en un JSON plano.
- `tgc menu` para **navegar un árbol de decisiones** con «Atrás», acciones
  (enviar archivo/texto) y nodos terminales.
- `tgc form` para **recoger datos tipados** (texto, número, choice, confirm,
  multi) con validación, valores por defecto y resumen final editable.

### 6.5 Preguntar sin bloquear el agente

```bash
tgc ask "¿Reinicio el servicio?" --option si --option no --no-wait --json
# guarda request_id y sigue trabajando
tgc wait "$RID" --timeout 300 --json     # recoge la respuesta
tgc pending --json                        # o consulta qué está abierto
tgc cancel "$RID" --json                  # o cancélalo
```

### 6.6 Pedir una decisión guiada (menú encadenado)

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
      {"label": "Sí, desplegar", "value": "si", "next": "done"},
      {"label": "No", "value": "no", "next": "done"}]},
    "done": {"text": "Despliegue confirmado.", "terminal": true}
  }
}
JSON
tgc menu --file deploy.json --json
```

### 6.7 Recoger datos con un formulario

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

### 6.8 Enviar un reporte con adjuntos

```bash
tgc send "Informe semanal adjunto" --file reporte.pdf --format markdown --json
tgc send --photo dashboard.png --caption "Métricas de hoy" --json
tgc send "Diff del PR" --document cambios.diff --silent --json
```

### 6.9 Leer lo que el usuario ha enviado (inbox)

```bash
tgc inbox list --json
# elige un item y obtén su ruta local:
tgc inbox get 20260101-3f2a1b --json
```

### 6.10 Rotar credenciales o cerrar sesión en una máquina

```bash
# Cambiar el token del bot conservando la sesión:
tgc set token --encrypt

# Cerrar sesión (el token se conserva para volver a loguear):
tgc logout

# Borrar TODO (sesión + token):
tgc logout --all --yes
```

### 6.11 Pipeline típico de un agente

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

> Con `set -e`, recuerda que `ask`/`menu`/`form` salen con 3 si no hay respuesta
> y que 4 significa que falta autenticación: trátalos como casos de negocio.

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
| `TGC_HOME` | directorio de datos (por defecto `~/.tgc`) |
| `TGC_JSON=1` | equivale a `--json` |
| `TGC_API_BASE` | base de la Bot API (local/self-hosted) |
| `TGC_BOT_TOKEN` | token para `tgc set token`/`tgc link` sin prompt |
| `TGC_LOCALE` | `es`/`en` |
| `TGC_LOG_LEVEL` | nivel del log del daemon |
| `TGC_DAEMON_PORT` | puerto IPC fijo (por defecto efímero) |
| `TGC_LEGACY_HOME` | home v1.0 a migrar (por defecto `~/.telegram-cli`) |
| `TGC_DEBUG=1` | traceback completo en errores inesperados |

---

## 9. Diagnóstico y problemas frecuentes

Empieza siempre por:

```bash
tgc status --json      # logged_in / session / paths
tgc doctor --json      # token_file / session / token / daemon
tgc probe token --json  # getMe real: valida el token
tgc probe session --json  # valida owner y envía al chat destino (--no-send omite el envío)
tgc logs --lines 100
```

| Problema | Diagnóstico | Solución |
|---|---|---|
| exit 4 `not_linked` | `status.session.token_present=false` o `logged_in=false` | falta `tgc set token` o `tgc login` (según el caso) |
| exit 5 `daemon` | `status.running=false`; `tgc logs` | `tgc server`; quita `--no-daemon`; revisa `logs/daemon.log` |
| exit 7 `telegram`/`bad_token` | `doctor` check `token` falla | token revocado/cambiado → `tgc set token`; bot bloqueado → desbloquearlo en Telegram |
| exit 9 `already_linked` | ya hay sesión | `tgc logout` + `tgc login`, o `login --force` (backup previo) |
| exit 3 `timeout`/`cancelled` | el usuario no respondió o canceló | subir `--timeout`; no reintentar en bucle; `tgc pending`/`tgc cancel` |
| exit 2 `usage` | flags mal, o `set token` sin token y sin TTY | `tgc <comando> --help`; usa `--token`/`TGC_BOT_TOKEN` |
| `doctor` avisa `token_file` texto plano | token sin cifrar | `tgc set token --encrypt` |
| `doctor` avisa `session` | falta token o falta login | `tgc set token` y/o `tgc login` |
| QR ilegible | terminal cp1252 | `tgc login --method code --no-qr` |
| `409 Conflict` | dos daemons sobre el mismo bot | `tgc server shutdown` en la otra máquina; `tgc login lan` transfiere la sesión |
| archivos que no llegan al inbox | `security.auto_download`/`max_download_mb` | ajusta con `tgc config set` |
| `UnicodeEncodeError` en consola | consola cp1252 | ya se tolera (`errors=replace`); si usas `--json`, redirige stdout a un fichero UTF-8 |
| tras actualizar desde v1.0 no veo sesión | layout antiguo | `tgc status` migra `link.json` solo; comprueba `key.token`/`secrets.json` y `link.json.migrated` |

`tgc doctor` y `tgc probe token` **no** arrancan el daemon ni modifican nada:
son seguros de ejecutar siempre. `tgc probe session` sí envía un mensaje de
prueba al owner salvo que se use `--no-send`.

---

## 10. Seguridad y privacidad

- **Dos archivos, dos propósitos**:
  - `key.token` (0600): solo el token del bot. Texto plano por diseño (como
    `~/.ssh`), o cifrado AES-256-GCM si usas `tgc set token --encrypt`.
  - `secrets.json` (0600): solo la sesión (owner/bot/api_base/pairing);
    **nunca** contiene el token.
- **Solo el owner**: el bot atiende únicamente al `user_id` que hizo login (más
  los `allowed_user_ids`/grupos si se habilitan explícitamente). Cada update se
  filtra y audita.
- **El token nunca se imprime**: `tgc` no lo escribe en stdout, JSON, historial,
  logs ni excepciones; `set token` solo muestra el fingerprint (`sha256:...`) y
  `doctor` lo muestra redactado (`123456789:***`). En JSON, el campo interno
  `link.token_enc` se emite como `null`.
- Para automatizar `set token` usa `TGC_BOT_TOKEN` (no `--token`, que queda en el
  historial del shell).
- **Vinculación de un solo uso**: código de 8 caracteres solo en memoria y hash
  en disco, TTL 10 min, máximo 5 intentos, un único owner; chat privado.
- **Backups**: `login --force` y `logout` guardan una copia en `backups/<UTC>/`
  (0600/0700). Bórralos si no los necesitas.
- **Daemon local**: escucha solo en `127.0.0.1`, autenticación por secreto de
  32 B por conexión.
- **LAN**: transferencia cifrada (X25519 + HKDF-SHA256 + AES-GCM) con aprobación
  explícita en el host; sin `cryptography` se rechaza.
- En una máquina compartida: `tgc logout --all --yes` al terminar. Si sospechas
  compromiso, revoca el bot en @BotFather y borra `~/.tgc`.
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
   - tratar exit 3 como «sin respuesta» y exit 4 como «falta autenticación»
     (paso humano: `tgc set token` + `tgc login`), no como errores técnicos;
   - no pedir el token por el chat ni imprimirlo; no ejecutar `set token`/`login`
     por el usuario;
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
# autenticación en dos pasos
tgc set token [TOKEN] [--encrypt|--no-encrypt] [--api-base URL] [--no-verify]
tgc set api-base URL
tgc login [--method code|qr|lan] [--force] [--timeout S] [--no-qr]
          [--token T] [--api-base URL]
tgc login lan --serve [--yes] [--code X]  |  tgc login lan --join [--code X] [--peer IP:PORT]
tgc logout [--all] [--yes]

# compatibilidad v1.0 (atajo = set token + login)
tgc link [--method token|qr|lan|code] [--token T] [--api-base URL] [--force]
         [--no-qr] [--timeout S]
tgc link lan --serve [--yes] [--code X]  |  tgc link lan --join [--code X] [--peer IP:PORT]
tgc unlink [--keep-token] [--yes]

tgc status | tgc doctor
tgc server [--foreground] | tgc server status | tgc server restart | tgc server shutdown
tgc logs [--follow] [--lines N]
tgc send [TEXTO] [--text-file P] [--file P ...] [--photo P] [--video P] [--audio P] [--document P]
         [--caption C] [--format html|markdown|plain] [--silent] [--reply-to ID]
tgc ask [TEXTO|--text-file P] [--option VAL[,ETIQUETA]]... [--options "a,b,c"]
        [--next TEXTO [flags...]]... [--free-text|--no-free-text] [--multi]
        [--no-cancel] [--timeout S] [--total-timeout S] [--header TEXT] [--no-wait]
tgc wait RID [--timeout S] | tgc cancel RID | tgc pending
tgc menu [--file SPEC|--inline JSON] [--start NODE] [--timeout S]
tgc form [--file SPEC|--inline JSON] [--timeout S]
tgc setup-app [--host IP] [--port N] [--dns-provider auto|sslip.io|nip.io|none]
              [--public-host HOST] [--https [--acme-email EMAIL]]
              [--tls-cert CERT --tls-key KEY] [--scheme http|https]
              [--force] [--wait] [--timeout S]
tgc webform [--id ID] [--json-input JSON|ARCHIVO|-] [--name N] [--title T]
            [--description MD|--description-file P] [--uses N]
            [--field JSON|id:type:label]... [--text T]... [--markdown T]...
            [--legend T]... [--image P]... [--audio P]... [--asset P]...
            [--cancel]
tgc notify done|error|info|progress TEXTO [--title T] [--details K=V ...]
         [--duration S] [--file P]
tgc inbox list [--limit N] [--type all|messages|files] [--unread]
tgc inbox get ID
tgc inbox wait [--timeout S]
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
| 4 | not_linked | sin token / sin sesión (falta `set token` o `login`) |
| 5 | daemon | daemon no disponible / error IPC |
| 6 | denied | denegado por seguridad |
| 7 | telegram | error de la Bot API / token inválido |
| 8 | qr | QR no representable |
| 9 | conflict | conflicto (ya logueado, etc.) |
| 130 | interrupted | Ctrl+C |

Con `--json`, los errores salen como
`{"ok": false, "error": {"code": "...", "message": "..."}}` en stdout, con el
mismo mensaje legible en stderr.
