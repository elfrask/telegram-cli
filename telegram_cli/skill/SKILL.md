---
name: telegram-cli
description: >
  Convierte al agente en un bot de Telegram usando el CLI `tgc`: envía mensajes,
  archivos, fotos y vídeos; pregunta al usuario (una o **varias preguntas
  encadenadas** en un solo comando) y ESPERA su respuesta; ejecuta
  menús encadenados y formularios; envía notificaciones de "tarea terminada";
  **recibe y lee los mensajes del usuario** (incluidas sus respuestas) con el
  servidor local y `tgc inbox`; y autentica en dos pasos (token del bot en
  ~/.tgc/key.token → login de la cuenta destino en ~/.tgc/secrets.json) por
  código, QR o LAN. Tiene un tercer paso opcional (`tgc setup-app`) que asocia
  una mini app para desplegar formularios web complejos con `tgc webform`.
  Úsala cuando el usuario pida notificaciones o avisos por
  Telegram, aprobar decisiones desde el móvil, preguntar antes de una acción
  destructiva, enviar reportes/logs/diffs/adjuntos, pedir datos con menús o
  formularios, formulario web, mini app, webform, setup-app, recibir
  instrucciones desde el chat, configurar el token del bot
  o iniciar sesión. Triggers: telegram, bot, tgc, set token, login, logout,
  notifícame, avísame, aviso al móvil, pregunta al usuario, varias preguntas,
  preguntas encadenadas, espera respuesta, menú de opciones, formulario, envía
  archivo/reporte/foto, inbox, bandeja de entrada, recibir mensajes, responder
  al usuario, servidor, server, restart, shutdown, vincular bot, BotFather,
  chat id, aprobación remota.
---

# telegram-cli (`tgc`) — canal humano para agentes

`tgc` conecta al agente con **el móvil del usuario** por Telegram. El bot solo
atiende al owner (la cuenta que hizo `tgc login`): no es un bot público.

**Regla de oro:** un agente siempre invoca `tgc` con `--json` y lee **stdout
como un único objeto JSON**. Los mensajes humanos y el progreso van a stderr.
El resultado se decide por el **exit code** y por los campos `ok`/`status`.

> **Antes de desistir de `tgc` —o si es la primera vez que lo usás— verificá la
> autenticación con `tgc status --json`.** Las credenciales viven en `~/.tgc`
> (`key.token` + `secrets.json`), **no** en variables de entorno: que no haya
> `TGC_*` configuradas no significa que `tgc` no funcione. Mirá `logged_in` y
> `linked`; si son `true`, seguí usándolo sin preguntar. Solo si son `false`
> pedile al humano `tgc set token` y `tgc login`. No abandones la tarea ni le
> pidas que te recuerde la configuración sin haber ejecutado antes `tgc status`.

**Servidor local:** `tgc` mantiene un servidor (daemon) que hace polling de
Telegram. Se arranca **solo** con el primer comando y encola todo lo que llega
(texto, respuestas, adjuntos) para que el agente lo lea cuando quiera con
`tgc inbox`. No depende de ningún plugin ni de un proceso del agente.

## 1. Cuándo usar esta skill

| Necesidad | Comando |
|---|---|
| Avisar de que una tarea terminó (o falló) | `tgc notify done\|error "texto"` |
| Preguntar una decisión y esperar la respuesta | `tgc ask "¿...?" --option si --option no` |
| Varias decisiones en un solo comando | `tgc ask "¿A?" --option si --option no --next "¿B?" --next "¿C?"` |
| Responder una pregunta con varios mensajes/opciones | botón «Responder con varias respuestas» → «Aceptar y enviar» (el JSON trae `values[]`) |
| Preguntar sin bloquear la ejecución | `tgc ask --no-wait` + `tgc wait RID` |
| Enviar informe/log/diff/foto/vídeo | `tgc send "texto" --file reporte.pdf` |
| Recibir/leer mensajes que escribe el usuario | `tgc inbox list` / `tgc inbox get ID` / `tgc inbox wait` |
| Responder a un mensaje del usuario | `tgc send --reply-to ID "texto"` |
| Saber cuántos monitores hay | `tgc display list --json` (índices para `--display`) |
| Capturar la pantalla y enviarla | `tgc screenshot --output panel.png` + `tgc send --file '$captures/panel.png'` |
| Decisión guiada de varios pasos (despliegues) | `tgc menu --file spec.json` |
| Recoger datos con validación (briefing, ticket) | `tgc form --file spec.json` |
| Desplegar un formulario web avanzado (archivos, cámara, audio, markdown) | `tgc webform --json-input form.json` (ver §4.11) |
| Asociar la mini app local (paso 3 opcional) | `tgc setup-app --https` para Telegram/BotFather (el owner verifica un código de 4 dígitos) |
| Ver si la mini app está disponible | `tgc status --json` → `app.available` / `app.server_running` |
| Ver si el servidor está vivo / reiniciarlo | `tgc server status` / `tgc server restart` |
| Ver si hay token y sesión activos | `tgc status --json` / `tgc doctor --json` (ejecutalo **antes de desistir** o si es tu primera vez con `tgc`) |
| Probar que token y sesión funcionan de verdad | `tgc probe token --json` / `tgc probe session --json` |
| Guardar el token del bot (paso 1) | `tgc set token` (lo hace el humano con TTY) |
| Iniciar sesión / vincular la cuenta (paso 2) | `tgc login` (lo hace el humano con TTY) |
| Cerrar sesión / borrar credenciales | `tgc logout` / `tgc logout --all` |
| Reproducir esta skill | `tgc skill` |

No la uses para: chats públicos, grupos, webhooks remotos ni ejecutar shell desde
Telegram (fuera de alcance del producto).

## 2. Autenticación en dos pasos (setup, lo hace el usuario)

`tgc` separa las credenciales en **dos archivos** dentro de `~/.tgc` (o
`TGC_HOME`/`--home`):

| archivo | contenido | lo escribe |
|---|---|---|
| `key.token` | **token del bot** (texto plano 0600; blob AES-256-GCM si empieza por `{`) | `tgc set token` |
| `secrets.json` | **sesión**: cuenta destino (owner), bot, api_base; **nunca el token** | `tgc login` |

Pasos (idealmente en una terminal con TTY; el agente no debe pedir ni imprimir
el token):

```bash
# 1) guardar el token del bot (oculto si no se pasa como argumento/env)
tgc set token
tgc set token --encrypt                  # token cifrado AES-256-GCM en key.token
tgc set token --api-base http://127.0.0.1:8081   # Bot API local

# 2) iniciar sesión: vincula TU cuenta de Telegram como owner
tgc login                                # código de un solo uso + deep link + QR
tgc login --method qr                    # QR del deep link
tgc login lan --join --code ABCD2345     # recibir la sesión desde otro equipo
tgc login lan --serve --yes              # publicar esta sesión para transferirla
```

Durante `tgc login`, el CLI imprime a **stderr** el enlace `t.me`, la línea exacta
`Código de vinculación: ABCD2345` y el QR ASCII, y espera a que el usuario pulse
*Start* o envíe `/start ABCD2345` al bot. El código es de **un solo uso** y caduca
(10 min por defecto).

```bash
# atajo compatible v1.0: set token (si hay --token/env) + login en un solo paso
tgc link
tgc link --method code --token 123456:ABC...
```

Cerrar sesión:

```bash
tgc logout          # cierra la sesión (borra secrets.json) y CONSERVA key.token
tgc logout --all    # borra también key.token (equivale a `tgc unlink`)
tgc unlink --yes            # = logout --all
tgc unlink --keep-token     # = logout
```

**Lo que el agente NO debe hacer:** pedir el token por el chat, imprimirlo,
pegarlo en logs ni ejecutar `set token`/`login` por el usuario (requieren TTY y
decisión humana). Si falta autenticación, exit **4**: pide al usuario que ejecute
`tgc set token` y `tgc login` (o `tgc link`).

Verificación rápida:

```bash
tgc version --json
tgc status --json    # {"ok":true,"running":true,"linked":true,"logged_in":true,
                     #  "session":{...},"paths":{"home","token_file","secrets_file"},
                     #  "daemon":{"pid","port","unread_messages",...}}
tgc doctor --json    # {"ok":true,"healthy":true,"checks":[token_file, session, token, ...]}
tgc probe token --json     # {"valid":true,"bot":{...},"fingerprint":"sha256:..."} · 7 si el token falla
tgc probe session --json   # valida owner + envía mensaje de prueba; --no-send lo omite
```

`probe session` **sí escribe en Telegram**: envía un mensaje de prueba al owner.
Usa `--no-send` si solo quieres comprobar la sesión sin molestar al usuario.

### 2.1 Mini app: tercer paso opcional

Después de `tgc login` se puede asociar una mini app local (no es obligatoria):

```bash
tgc setup-app --https --json   # IPv6 estable + HTTPS Let's Encrypt + código de 4 dígitos
```

Guardá `url` y `code` del JSON y **mostráselos al owner**. El owner puede abrir
la URL en un navegador e ingresar el código, o registrarla en BotFather y abrir
la Mini App desde Telegram: en ese caso Telegram adjunta `initData` firmado y
tgc la asocia sola con `available:true` (ver §4.11). BotFather no avisa a tgc
del registro; la inicialización automática ocurre al abrir la app desde
Telegram. Después consultá `tgc status --json` (`app.available`,
`app.pending_initialization` y `app.server_running`).
Sin `--wait`, `setup-app` vuelve enseguida y el servidor sigue abierto en el
daemon; con `--wait` queda esperando la verificación. **BotFather exige HTTPS**:
usá `--https`, que obtiene/renueva un certificado de Let's Encrypt por ACME
HTTP-01 (necesita el puerto 80 accesible y acepta sus términos). Para flags y
detalles ver §4.11 y `tgc setup-app --help`.

## 3. Contrato JSON y exit codes

Con `--json` (o `TGC_JSON=1`) stdout contiene **solo** el JSON de resultado:

```json
{"ok": true}
```

En error:

```json
{"ok": false, "error": {"code": "not_linked", "message": "No hay token del bot guardado. Ejecuta `tgc set token` primero..."}}
```

Códigos de salida estables (`EXIT_*`):

| Exit | `error.code` típico | Significado | Qué hacer |
|---|---|---|---|
| 0 | — | OK (o `ask` respondida / menú completado / mensaje recibido) | leer el JSON |
| 1 | `error` | error genérico | leer `error.message` |
| 2 | `usage` | argumentos inválidos (p. ej. `set token` sin token y sin TTY) | corregir la invocación (`tgc <cmd> --help`) |
| 3 | `timeout` | sin respuesta, cancelado por el usuario o **`inbox wait` sin mensajes** | mirar `status`/`timed_out`; no reintentar en bucle |
| 4 | `not_linked` | sin token / sin sesión (falta `set token` o `login`) | pedir al usuario el paso que falte |
| 5 | `daemon` | servidor no disponible / IPC | `tgc server`; quitar `--no-daemon` |
| 6 | `denied` | seguridad: no es el owner / LAN sin aprobar | no insistir; pedir al owner |
| 7 | `telegram` | error de la Bot API (token revocado, chat bloqueado) | `tgc doctor`; el usuario revisa el token |
| 8 | `qr` | QR no representable | usar `--method code` / `--no-qr` |
| 9 | `conflict` | ya hay sesión iniciada / conflicto | `--force` solo si el usuario lo pide |
| 130 | `interrupted` | Ctrl+C | operación interrumpida |

Resultado de la autenticación (JSON):

```json
{"ok": true, "logged_in": true, "method": "code", "bot_username": "mi_bot",
 "owner": {"user_id": 42, "chat_id": 42, "username": "yo", "first_name": "Yo"},
 "token_file": "C:\\Users\\yo\\.tgc\\key.token",
 "secrets_file": "C:\\Users\\yo\\.tgc\\secrets.json",
 "deep_link": "https://t.me/mi_bot?start=ABCD2345",
 "pairing_code": "ABCD2345", "qr_ascii": "██...", "url": null, "warnings": []}
```

`tgc set token --json` devuelve
`{"ok":true,"bot":{"id","username","name"},"token_file":...,"encrypted":bool,"fingerprint":"sha256:...","warnings":[]}`
(el token **nunca** aparece: solo el fingerprint).

Resultado de `tgc ask` (simple o cadena) / `tgc wait`:

```json
{"ok": true, "status": "answered", "request_id": "a1b2c3d4", "total": 2,
 "cancelled_at": null,
 "responses": [
   {"question": "¿Despliego?", "question_id": "q1", "index": 0,
    "status": "answered", "value": "si", "label": "si", "text": null,
    "values": [], "elapsed": 9.1},
   {"question": "¿Notas?", "question_id": "q2", "index": 1,
    "status": "answered", "value": "ok", "label": null, "text": "ok",
    "values": [], "elapsed": 12.0}],
 "value": "si", "label": "si", "text": null, "values": [],
 "elapsed": 21.1}
```

`status` global: `answered` (todas), `cancelled`, `timeout`, `error`. `responses[]`
es 0-based (`responses[i].index == i`); `cancelled_at` = índice de la pregunta
cancelada. Los campos raíz `value`/`label`/`text`/`values` son un **compat v1.1**
de la primera pregunta.

Resultado de `tgc inbox` (ver §5): cada mensaje del owner es

```json
{"ok": true, "timed_out": false,
 "item": {"id": "msg-42-1003", "type": "message", "kind": "message",
          "message_id": 1003, "chat_id": 42, "text": "hola",
          "files": [], "reply_to": {"message_id": 55, "text": "...", "direction": "out"},
          "received_at": 1764000000.0, "from_username": "yo", "read": false}}
```

Reglas de parseo: **stdout es JSON puro**; nunca mezcles stdout y stderr. Si
`ok` es `false`, lee `error.code` antes que el mensaje. `ask`/`wait` con `status`
`timeout` o `cancelled` salen con **3** pero el JSON es válido y lo distingue
(las respuestas ya dadas vienen en `responses[]`).

## 4. Recetas copy-paste

### 4.1 Avisar de que la tarea terminó (o falló)

```bash
tgc notify done "Migración completada" --details filas=1240 --duration 312 --json
```

```json
{"ok": true, "kind": "done", "message_ids": [42], "sent_at": 1764000000.0}
```

Con adjunto (log, captura, diff):

```bash
tgc notify done "Build terminado" --file build.log --details rama=main --json
tgc notify error "El deploy falló" --title "Deploy roto" --details fase=migrate --file error.log --json
tgc notify progress "Desplegando 3/5" --duration 45 --json
```

Tipos: `done`, `error`, `info`, `progress`. `--details K=V` es repetible;
`--duration` va en segundos (se muestra en formato humano); `--file` adjunta un
archivo con el texto como pie. Títulos por defecto: «Tarea completada», «Error»,
«Información», «En progreso».

### 4.2 Preguntar y esperar respuesta (bloqueante)

```bash
tgc ask "¿Despliego a producción?" --option si --option no --timeout 600 --json
```

```json
{"ok": true, "status": "answered", "request_id": "a1b2c3d4",
 "value": "si", "label": "si", "text": null, "elapsed": 12.4}
```

- `--option VAL` crea un botón etiqueta=valor=`VAL`.
- `--option VAL,Etiqueta` separa valor y texto mostrado (p. ej. `prod,Producción`).
- `--options "a,b,c"` atajo para varias opciones simples.
- **El texto libre está ACTIVO por defecto**: el usuario puede responder
  escribiendo aunque haya botones (`--free-text` se acepta por compat pero es
  no-op; `--no-free-text` lo desactiva).
- `--multi` permite elegir varias (llegará `values`).
- `--no-cancel` quita el botón «✖ Cancelar» (el texto `cancelar`/`/cancel` sigue
  cancelando por seguridad).
- `--header "TEXTO"` añade contexto encima de la pregunta.
- `--timeout S` (por defecto 300 s). Sin opciones, la pregunta es de texto libre.
- `--next TEXTO` encadena otra pregunta (ver [4.3](#43-varias-decisiones-en-un-solo-comando-ask-encadenado)).
- `--total-timeout S` acota toda la cadena.
- `--text-file ARCHIVO` lee el texto de la primera pregunta de un archivo
  UTF-8 (útil para preguntas multilínea o con leyendas; no lo combines con el
  `TEXTO` posicional).
- **«Responder con varias respuestas»**: cada pregunta trae ese botón. La
  pregunta pasa a estado *respuestas múltiples*; el menú cambia a
  *Aceptar y enviar* / *Volver a modo selección o respuesta única*. Mientras
  tanto el usuario puede mandar varios mensajes y marcar opciones; todo se ve
  editando el mismo mensaje (tgc no manda mensajes extra). Al aceptar, el JSON
  trae todas las respuestas en `values[]`, en orden. Si se vuelve con al menos
  una respuesta se avisa y se confirma el descarte.
- **Responder citando mensajes**: si hay una sola pregunta abierta, el usuario
  puede responder citando *cualquier* otro mensaje del chat (no solo el de la
  pregunta); también cuenta el caption de una foto/documento. Con varias
  preguntas abiertas, citar el mensaje de la pregunta desambigua.

Interpretación: exit **0** + `status=answered` → usar `value` (o `text` si es
texto libre). Exit **3** con `status=timeout` → el usuario no contestó; con
`status=cancelled` → el usuario pulsó Cancelar/escribió `cancelar`. No reintentes
en bucle: informa y sigue con un valor por defecto o pregunta más tarde.

### 4.3 Varias decisiones en un solo comando (ask encadenado)

Cada `--next TEXTO` añade una pregunta; las flags que van **después** de cada
`--next` aplican a esa pregunta (las de antes del primer `--next` a la primera).
El usuario puede **responder escribiendo o cancelar** en cualquier pregunta.

```bash
tgc ask "¿Despliego a producción?" --option si --option no \
        --next "¿Aviso al equipo?" --options "si,no" --no-free-text \
        --next "¿Notas para el registro?" --timeout 120 \
        --total-timeout 600 --json
```

```json
{"ok": true, "status": "answered", "request_id": "a1b2c3d4", "total": 3,
 "responses": [
   {"question": "¿Despliego a producción?", "index": 0, "status": "answered",
    "value": "si", "label": "si", "text": null, "values": []},
   {"question": "¿Aviso al equipo?", "index": 1, "status": "answered",
    "value": "si", "label": "si", "text": null, "values": []},
   {"question": "¿Notas para el registro?", "index": 2, "status": "answered",
    "value": "desplegar el viernes", "label": null,
    "text": "desplegar el viernes", "values": []}],
 "cancelled_at": null, "value": "si", "label": "si", "text": null,
 "elapsed": 33.2}
```

- `responses[i]` (0-based) trae `question`, `question_id`, `index`, `status`,
  `value`, `label`, `text`, `values`, `elapsed`; el orden es el de la cadena.
- **Cancelar** (botón «✖ Cancelar» o escribir `cancelar`/`cancel`/`/cancel`):
  exit **3**, `status="cancelled"`, `cancelled_at` = índice cancelado y
  `responses[]` conserva las preguntas ya respondidas.
- **Timeout**: `--timeout` por pregunta y `--total-timeout` global → exit **3**,
  `status="timeout"`; las respuestas previas se conservan.
- Sin bloquear: `--no-wait` devuelve `request_id` y `total`; luego
  `tgc wait RID --json` devuelve el mismo `AskResult` completo.
- ¿ask encadenado o menu/form? ask `--next` para 2–4 decisiones puntuales;
  `tgc menu` para navegar un árbol con «Atrás»/acciones; `tgc form` para datos
  tipados con validación y resumen.

### 4.4 Preguntar sin bloquear (tareas largas)

```bash
tgc ask "¿Sigo con el borrado?" --option si --option no --no-wait --json
# -> {"ok":true,"status":"pending","request_id":"a1b2c3d4","message_id":43}

# más tarde (recupera la respuesta ya dada o espera):
tgc wait a1b2c3d4 --timeout 300 --json
```

El servidor guarda la respuesta aunque el proceso del agente muera. `tgc pending`
lista los `request_id` abiertos y `tgc cancel a1b2c3d4` los cancela.

### 4.5 Menú encadenado (decisión guiada)

Crea un spec JSON (o YAML si PyYAML está instalado) y ejecútalo:

```json
{
  "name": "deploy",
  "title": "Despliegue",
  "start": "main",
  "nodes": {
    "main": {
      "text": "¿Qué entorno?",
      "options": [
        {"label": "Producción", "value": "prod", "next": "confirm"},
        {"label": "Staging", "value": "staging", "next": "confirm"}
      ]
    },
    "confirm": {
      "text": "¿Confirmas el despliegue?",
      "options": [
        {"label": "Sí, adelante", "value": "si", "next": "done"},
        {"label": "No", "value": "no", "next": "done"}
      ]
    },
    "done": {"text": "Despliegue confirmado.", "terminal": true}
  }
}
```

```bash
tgc menu --file deploy.json --json
tgc menu --file deploy.json --start main --timeout 900 --json
```

```json
{"ok": true, "status": "completed", "menu": "deploy",
 "path": ["main", "confirm", "done"], "answers": {"main": "prod", "confirm": "si"},
 "final_node": "done", "elapsed": 21.0}
```

El bot edita **el mismo mensaje** al navegar (no spamea el chat), con botones
*« Atrás* y *✖ Cancelar*. Exit 0 = completado; 3 = timeout/cancelado.

### 4.6 Formulario (recoger datos)

```json
{
  "name": "briefing",
  "title": "Briefing del proyecto",
  "questions": [
    {"id": "nombre", "text": "¿Nombre del proyecto?", "type": "text"},
    {"id": "presupuesto", "text": "¿Presupuesto? (EUR)", "type": "number",
     "validate": "^[0-9]+$"},
    {"id": "prioridad", "text": "Prioridad", "type": "choice",
     "options": ["Alta", "Media", "Baja"]},
    {"id": "urgente", "text": "¿Es urgente?", "type": "confirm"},
    {"id": "stack", "text": "Stack", "type": "multi",
     "options": ["Python", "Node", "Go"], "required": false}
  ]
}
```

```bash
tgc form --file briefing.json --json
```

```json
{"ok": true, "status": "completed", "form": "briefing",
 "responses": {"nombre": "Atlas", "presupuesto": "12000",
               "prioridad": "Alta", "urgente": "si", "stack": "Python, Node"},
 "elapsed": 44.2}
```

Tipos: `text`, `number`, `choice`, `confirm`, `multi`. Cada pregunta admite
`required`, `validate` (regex), `default`, `help`, `placeholder`. Hay resumen
final editable, « Atrás y Cancelar.

### 4.7 Enviar reporte + archivo

```bash
tgc send "Informe semanal" --file reporte.pdf --format markdown --json
tgc send --photo captura.png --caption "Estado de la UI" --json
tgc send --video demo.mp4 --silent --json
tgc send "Log del fallo" --document error.log --reply-to 42 --json
tgc send --text-file informe.md --format markdown --json
```

```json
{"ok": true, "message_ids": [55, 56], "sent_at": 1764000000.0}
```

`--file`/`--photo`/`--video`/`--audio`/`--document` son repetibles. `--format`:
`plain` (por defecto, literal), `markdown` (se convierte a HTML de Telegram) o
`html` (tu texto ya es HTML válido). `--silent` evita el aviso push;
`--reply-to ID` responde a un mensaje concreto. `--text-file ARCHIVO` lee el
texto del mensaje de un archivo UTF-8 (útil para multilínea; no lo combines con
el `TEXTO` posicional).

> En Windows, si `tgc` se invoca mediante un wrapper `.cmd`/`.bat`, los
> argumentos con saltos de línea se cortan en el primer salto. Para textos
> multilínea usá `--text-file` (o mandá un `.md` como documento).

### 4.8 Recibir mensajes del usuario (bandeja de entrada)

El servidor local encola **todos** los mensajes del owner que no sean comandos
del bot ni respuestas a un `ask`/`menu` pendiente: texto, captions, adjuntos y
**respuestas a mensajes** (con el contexto del mensaje respondido).

```bash
tgc inbox list --json                  # mensajes + archivos, más reciente primero
tgc inbox list --unread --json         # solo mensajes sin leer
tgc inbox list --type messages --limit 50 --json
# -> {"ok":true,"items":[{"id":"msg-42-1003","type":"message","text":"hola",
#     "files":[],"reply_to":null,"unread":true,...}],"count":1,"unread":1}

tgc inbox get msg-42-1003 --json       # lee uno y lo marca leído
# -> {"ok":true,"read":true,"item":{...}}

tgc inbox wait --timeout 300 --json    # bloquea hasta el próximo mensaje sin leer
# -> {"ok":true,"timed_out":false,"item":{...}}      (exit 0)
# -> {"ok":true,"timed_out":true,"item":null}        (exit 3 si vence --timeout)
```

Campos clave de un mensaje:

- `text`: texto o caption (vacío si es solo un adjunto).
- `files[]`: `{kind, name, mime, size, path, download_error}`; `path` apunta al
  archivo descargado en `<home>/inbox/<fecha>/` (los archivos también aparecen en
  `tgc inbox list` como `type:"file"`).
- `reply_to`: `{message_id, text, direction}` cuando el usuario respondió a un
  mensaje concreto (por ejemplo, a un `tgc send` tuyo); úsalo para dar contexto a
  tu respuesta.
- `read`/`unread`: estado. `inbox get` y `inbox wait` marcan leído; `inbox list`
  solo lista.

Patrón recomendado para un agente que espera instrucciones:

```bash
# entre pasos del trabajo, sin bloquear demasiado:
tgc inbox list --unread --json
# o espera activa acotada mientras no hay nada que hacer:
tgc inbox wait --timeout 300 --json
```

La cola se guarda en `state.json` (hasta 200 mensajes): **sobrevive a reinicios**
del servidor y del agente. No se pierde lo que llega mientras trabajas.

### 4.9 Historial y diagnóstico

```bash
tgc history --limit 20 --json                      # historial redactado (sin token)
tgc status --json                                  # servidor + autenticación + unread_messages
tgc doctor --json                                  # {"healthy":true|false,"checks":[...]}
tgc probe token --json                             # getMe real (sin imprimir el token)
tgc probe session --json                          # sesión + envío al owner (--no-send omite el envío)
tgc logs --lines 100                               # log del servidor (a stdout)
tgc server                                         # arranca/consulta el servidor (idempotente)
tgc server status --json                           # running/pid/port/uptime/unread_messages
tgc server restart --json                          # reinicio seguro (conserva cola y offset)
tgc server shutdown --json                         # lo apaga (la cola queda en disco)
```

### 4.10 Capturas y variables de archivos

```bash
tgc display list --json                 # count/displays/primary_index/virtual
tgc screenshot --json                   # primary, offset 0,0, size = monitor completo
tgc screenshot --display 1 --offset 100,200 --size 800,600 --output panel.png --json
# -> {"ok":true,"variable":"$captures/panel.png","size":{"width":800,"height":600},...}
tgc send --file '$captures/panel.png' 'Estado del panel' --json
```

`tgc screenshot` guarda en `<home>/captures` y devuelve `variable` para usarla
en `--file` (cita con comillas simples: si no, tu shell expande `$captures`).
Las tres flags son opcionales: `--display` admite `primary` (defecto), `all`,
un índice de `display list` o el nombre del monitor; `--offset x,y` (defecto
`0,0`) y `--size x,y` (defecto: hasta la esquina inferior derecha) recortan la
región. Extensiones:
`.png` (defecto, sin dependencias), `.bmp` (sin dependencias) y `.jpg`
(requiere Pillow). Sin escritorio, el comando falla con un mensaje claro.

Las mismas variables sirven en `--file/--photo/--video/--audio/--document`,
en el `--file` de `notify` y en specs: `$captures`, `$inbox`, `$home`, `$logs`,
`$runtime`, `$backups`, `$pairing` (o `${nombre}`; `$$` = `$` literal).
Una variable desconocida es exit 2, no una ruta vacía.

### 4.11 Mini app y formularios web

La mini app es el **tercer paso opcional**. Publica el servidor web del daemon
en la IPv6 de esta máquina con un nombre `sslip.io`/`nip.io` que el chat puede
abrir. El agente arranca la asociación y entrega enlace + código al owner:

```bash
tgc setup-app --https --json
# {"ok":true,"available":false,"url":"https://2803-...-b325.sslip.io:8787",
#  "local_url":"https://[::1]:8787","code":"0427","https":true,"tls_auto":true,...}
tgc setup-app --wait --timeout 600     # alternativa bloqueante
tgc status --json                      # app.available debe pasar a true
```

Sin `--wait` el comando vuelve enseguida y el servidor sigue abierto en el
daemon; el owner debe abrir la URL e ingresar el código de 4 dígitos, **o**
registrarla en BotFather y abrirla desde Telegram. En este último caso la
página envía el `initData` firmado a `POST /api/telegram-init`; tgc valida la
firma con el token del bot, que la cuenta sea el owner y que `auth_date` sea
reciente, y marca `available: true` sin código. BotFather no expone API ni
aviso de registro: no intentes detectar el momento del alta; la inicialización
sucede al primer abierto desde Telegram. El código de 4 dígitos vence en 10
minutos, admite 5 intentos y es el respaldo para navegadores. Para usar la mini app en local:
`tgc setup-app --host 127.0.0.1 --port 0 --dns-provider none`. Con
`--https` se obtiene un certificado automático de Let's Encrypt (puerto 80;
firewall debe permitir TCP 80 y el puerto web; en Windows evitá una regla
*Block* para `python.exe`). Sin `--https`, `--tls-cert CERT --tls-key KEY` usa
un certificado propio; HTTPS también es necesario para cámara, micrófono y
geolocalización en vivo. El certificado se guarda en `~/.tgc/tls/` y el daemon
lo renueva solo.

Si reiniciás el daemon antes de que el owner la abra, el servidor web se vuelve
a abrir aunque no esté disponible (`app.pending_initialization: true`) y la
auto-inicialización desde Telegram sigue funcionando; el código en memoria se
pierde y, si se necesita, se regenera con `tgc setup-app --https` (el
certificado vigente se reutiliza). Las páginas de formulario ya desplegadas
también incluyen ese script cuando la app no está asociada: abrir el botón
`web_app` de un formulario desde Telegram también la inicializa.

Una vez `app.available` es `true`, desplegá un formulario. **Preferí
`--json-input`** (un archivo o JSON inline) para no gastar tokens:

```bash
tgc webform --json-input form.json --json
tgc webform --title "Briefing" \
  --field '{"id":"nombre","type":"text","label":"Nombre","required":true}' \
  --field '{"id":"foto","type":"camera","label":"Foto","mode":"photo"}' \
  --field '{"id":"temas","type":"multiselect","label":"Temas","options":["A","B"]}' \
  --markdown '## Instrucciones' --image '$captures/panel.png' --json
```

Esquema mínimo de `form.json`:

```json
{
  "name": "briefing",
  "title": "Briefing del proyecto",
  "description": "Markdown introductorio",
  "uses": 1,
  "content": [
    {"type": "markdown", "text": "## Antes de empezar"},
    {"type": "legend", "text": "Nota breve"},
    {"type": "image", "src": "asset://logo.png"},
    {"type": "audio", "src": "https://ejemplo.test/audio.mp3"}
  ],
  "fields": [
    {"id": "nombre", "type": "text", "label": "Nombre", "required": true},
    {"id": "edad", "type": "number", "label": "Edad", "min": 0, "max": 120},
    {"id": "temas", "type": "multiselect", "label": "Temas", "options": ["A", "B"]},
    {"id": "bio", "type": "textarea", "label": "Bio", "max_length": 2000},
    {"id": "foto", "type": "image", "label": "Foto", "max_mb": 10}
  ]
}
```

Tipos de campo: `text`, `textarea`, `number`, `email`, `url`, `tel`,
`password`, `select`, `radio`, `multiselect`, `checkbox`, `date`, `time`,
`datetime-local`, `range`, `rating`, `color`, `file`, `image`, `audio`, `video`,
`camera`, `motion`, `location` y `signature`. Alias: `files`, `images`,
`photo`, `voice`, `movement`, `choice`, `multi`. `uses`/`max_uses` es el número de
respuestas; `0` = ilimitadas. Cada campo admite `required`, `help`,
`placeholder`, `default`, `options` (objetos `{label,value}` o strings),
`max_length`, `pattern`, `min`, `max`, `step`, `multiple`, `max_files`,
`max_mb`, `accept`. `content` admite `markdown`, `text`, `legend`, `heading`,
`divider`, `image`, `audio` y `video`; `src` puede ser `asset://NOMBRE`
(adjuntalo con `--asset PATH`), `http(s)://...` o `/form/<id>/...`.

La respuesta JSON del despliegue incluye `form_id`, `url`,
`responses_url` (con token privado), `json_url`, `manifest_url`, `state_url`,
`uses_remaining`, `status`, `reused`, `reopened`, `message_ids`,
`telegram_text` y `webapp_button`. Al crear, actualizar o reutilizar **se envía
siempre el enlace al chat** con un botón de URL; si es HTTPS, también un botón
`web_app` de mini app. `--cancel` no envía enlace.

Reutilizar, reabrir, cancelar:

```bash
tgc webform --id briefing --json            # reutiliza; si estaba agotado/cancelado, reabre
tgc webform --id briefing --uses 5 --json   # nuevo ciclo con 5 usos
tgc webform --id briefing --cancel --json
```

Archivos y rutas:

- `~/.tgc/form/<id>/json-form` (copia literal del JSON si usaste
  `--json-input`), `manifest.json` (`version`, `id`, `name`), `state.json`
  (`available`, `cancelled`, `status`, `uses_remaining`, `uses_used`),
  `responses/` y `assets/`.
- HTTP público: `/form/<id>`, `/form/<id>/json-form`, `/form/<id>/manifest.json`,
  `/form/<id>/state.json`, `/form/<id>/assets/*`.
- HTTP con token (`responses_url` lo trae): `/form/<id>/responses`,
  `/form/<id>/responses/<rid>`, respuestas y archivos. Sin token: 403.
- `POST /form/<id>/submit` acepta el JSON de la página y respuestas vía API; los
  archivos van en base64 (`data:...`). `submission_id` es idempotente.

Las respuestas se pueden leer de `~/.tgc/form/<id>/responses/` o por HTTP. El
formulario reconecta: guarda borrador en `localStorage`, reintenta con el mismo
`submission_id` y consulta `state.json` periódicamente. Un formulario agotado o
cancelado muestra su estado cerrado; reabrilo con `tgc webform --id <id>`.

## 5. Servidor local (daemon) y recepción

**Qué es.** El *servidor* es el proceso local que hace **polling de Telegram**,
atiende comandos del bot (`/start`, `/help`, `/status`, `/cancel`), gestiona las
preguntas/menús abiertos y **encola los mensajes del owner** para el agente. Es
el único proceso que habla con la Bot API.

**No necesitas arrancarlo a mano:** cualquier comando `tgc` lo auto-arranca si no
está corriendo. `tgc server` solo lo arranca explícitamente (idempotente) y
muestra el estado. No hace falta ningún plugin ni proceso extra del agente.

```bash
tgc server                      # arranca si hace falta + estado (JSON: started/already_running)
tgc server --foreground         # primer plano (logs en la terminal; Ctrl+C lo para)
tgc server status --json        # {"ok":true,"running":true,"pid":123,"port":54321,
                                #  "uptime":12.3,"unread_messages":0,"daemon":{...}}
tgc server restart --json       # {"ok":true,"restarted":true,"was_running":true,
                                #  "stopped":true,"pid":124,"port":54322,...}
tgc server shutdown --json      # {"ok":true,"stopped":true,"was_running":true,"pid":124}
```

- **`restart` es seguro**: para el proceso y lo vuelve a arrancar conservando
  `state.json` (cola de mensajes, preguntas pendientes y `update_offset`), así
  que no se pierden mensajes ni se reprocesan updates. Úsalo tras actualizar el
  CLI/EXE.
- **`shutdown` guarda la cola en disco**; un `tgc server` posterior la recupera.
- `serve` y `stop` siguen existiendo como alias compatibles de arranque/apagado.
- Si el servidor no está vinculado, exit **4**: el humano debe hacer `tgc login`.
- El servidor escucha IPC solo en `127.0.0.1` con secreto; su estado vive en
  `<home>/runtime/daemon.json` y los datos en `state.json`.

Si la mini app está asociada, este mismo daemon sirve el servidor web en `/` y
`/form/<id>` (ver §4.11). `tgc status --json` reporta `app.available` y
`app.server_running`; el servidor web se apaga y se vuelve a levantar junto con
el daemon. Con HTTPS automático (`--https`) el daemon también renueva el
certificado Let's Encrypt; el puerto 80 debe seguir permitido en el firewall.

**Comandos del bot que el usuario puede escribir en Telegram** (no llegan al
agente): `/start`, `/help`, `/status`, `/cancel`. Cualquier otra cosa (texto,
fotos, documentos, respuestas) se encola en la bandeja (§4.8).

**Diferencias con un `ask`:** `ask`/`menu`/`form` son interacciones que el agente
inicia y queda esperando; la bandeja es para mensajes libres que el usuario
manda cuando quiere. Ambos conviven: una respuesta a un `ask` pendiente se
entrega al `ask`, no a la bandeja.

## 6. Buenas prácticas

1. **Siempre `--json`.** Nunca parsees la salida humana; stdout es JSON puro.
2. **Comprueba el exit code y `ok`/`status`.** `ask` respondida = 0 +
   `status=answered`; 3 = sin respuesta o cancelado; `inbox wait` = 3 solo si
   venció el timeout (`timed_out:true`).
3. **Timeouts explícitos** en `ask`/`wait`/`menu`/`form`/`inbox wait` si la tarea
   corre en un agente con presupuesto de tiempo (`--timeout`).
4. **Revisa la bandeja entre pasos** si el usuario puede escribirte
   (`tgc inbox list --unread`); en esperas activas usa `inbox wait --timeout 300`
   y no un bucle sin timeout.
5. **No spamees:** como máximo una notificación `done`/`error` por tarea y agrupa
   detalles en `--details` o en un `--file`.
6. **Encadena con criterio.** Para 2–4 decisiones puntuales usa
   `tgc ask "Q1" --next "Q2" ...` (un solo comando y un solo JSON con
   `responses[]`); para árboles con «Atrás»/acciones usa `menu`; para datos
   tipados con validación usa `form`. No lances 10 `ask` sueltos.
7. **Siempre se puede escribir o cancelar** (por defecto): no asumas que el
   usuario solo pulsa botones; una respuesta puede llegar como `text`. `--no-free-text`
   o `--no-cancel` solo si el flujo lo exige.
8. **Silencio cuando corresponda:** `--silent` para envíos de baja prioridad.
9. **Autenticación = paso humano.** El agente no ejecuta `set token`/`login`
   (requieren TTY y el token) ni pide el token por el chat; si falta, exit 4.
10. **Reutiliza el servidor:** no lo reinicies si `status` dice `running:true`; los
    comandos lo auto-arrancan salvo `--no-daemon`. Tras actualizar, `tgc server restart`.
11. **No dejes servidores colgando en tests:** usa `--no-daemon` o
    `tgc server shutdown` al terminar; aísla con `TGC_HOME` y `TGC_API_BASE`.
12. **Consulta la skill instalada** con `tgc skill` (o `tgc skill --print`) si
    necesitas la versión empaquetada de este documento.
13. **Mini app opcional:** solo si `tgc status --json` muestra
    `app.available: true` podés usar `tgc webform`. Si no, ofrecé
    `tgc setup-app --https` (BotFather exige HTTPS) y pasale al owner el enlace
    y el código de 4 dígitos; si lo registra en BotFather, que abra la Mini App
    desde Telegram y se inicializa sola. Para datos estructurados, archivos,
    imágenes, cámara o audio, preferí un
    formulario web con `--json-input`; leé las respuestas desde
    `~/.tgc/form/<id>/responses/` o con el `responses_url` (token privado: no lo
    mandes al chat).

## 7. Seguridad

- **Dos archivos separados:** `key.token` guarda solo el token del bot (texto
  plano 0600 por defecto, ampliable a AES-256-GCM con `tgc set token --encrypt`);
  `secrets.json` guarda solo la sesión (owner/bot/api_base) y **nunca el token**.
- **Solo el owner** de Telegram puede interactuar; el resto de usuarios/grupos se
  ignora (salvo `security.allowed_user_ids` / `allow_groups`).
- **Nunca imprimas ni pegues el token.** `tgc` solo muestra el fingerprint
  (`sha256:...`); `doctor` lo muestra redactado. Para automatizar `set token` usa
  `TGC_BOT_TOKEN` (no `--token`, que queda en el historial del shell).
- El servidor escucha solo en `127.0.0.1` con secreto; los códigos de vinculación
  son de un solo uso, hasheados, con TTL e intentos limitados.
- La mini app es opcional y solo se publica si ejecutás `tgc setup-app`. Su
  código de 4 dígitos vence en 10 min y admite 5 intentos; las rutas
  `/responses*` exigen un token privado que no se envía al chat. El puerto web
  queda expuesto en la IPv6/IP indicada, así que controlá el firewall. Con
  `--https` se acepta Let's Encrypt (HTTP-01) y el daemon renueva el
  certificado; el puerto 80 debe estar accesible.
- En una máquina compartida: `tgc logout --all --yes` al terminar (borra sesión y
  token). Revoca el bot con @BotFather si sospechas compromiso.
- No envíes secretos por Telegram; el canal es el chat contigo, pero el teléfono
  puede perderse.

## 8. Errores comunes y solución

| Síntoma | Causa probable | Solución |
|---|---|---|
| exit 4, `error.code=not_linked` | falta token (`set token`) o sesión (`login`) | pedir al usuario el paso que falte (`tgc set token` / `tgc login`); `tgc status` dice cuál |
| exit 5, `error.code=daemon` | servidor caído o `--no-daemon` | `tgc server`; quita `--no-daemon`; revisa `tgc logs` |
| exit 3, `status=timeout` | el usuario no respondió a tiempo (en una pregunta o en `--total-timeout`) | informar; mirar `responses[]` (las previas se conservan); subir `--timeout`; no reintentar en bucle |
| exit 3, `status=cancelled` | el usuario canceló (botón, `cancelar` o `/cancel`) | no insistir; `cancelled_at` dice en qué pregunta; usar `responses[]` previas o un default |
| exit 3, `timed_out:true` | `tgc inbox wait` venció sin mensajes nuevos | normal; seguir trabajando y reintentar `wait` más tarde o usar `inbox list --unread` |
| `inbox list` vacío | aún no llegó nada, o ya lo marcaste leído | `--unread` filtra sin leer; lo leído sigue listable sin `--unread` |
| exit 7, `error.code=telegram` / `bad_token` | token revocado o inválido, bot bloqueado | el usuario revisa @BotFather y repite `tgc set token`; `tgc doctor --json` |
| exit 9, `error.code=already_linked` | ya hay sesión iniciada | `tgc logout` y `tgc login`, o `login --force` si el usuario lo pide |
| exit 6, `error.code=denied` | no es el owner / LAN sin aprobación | pedir al owner; `tgc login lan --serve --yes` en el host |
| exit 8, `error.code=qr` | terminal no representa el QR | `tgc login --method code --no-qr` |
| exit 2, `error.code=usage` | flags/posicionales mal, o `set token` sin token y sin TTY | `tgc <comando> --help`; usa `--token`/`TGC_BOT_TOKEN` |
| `server restart` avisa `stopped:false` | no se pudo confirmar el cierre del proceso anterior | `tgc server status`; si sigue vivo, `tgc server shutdown` y arrancarlo de nuevo; revisa `tgc logs` |
| `doctor` avisa `token_file` en texto plano | token sin cifrar | `tgc set token --encrypt` |
| `doctor` dice `session` sin token o sin sesión | falta un paso de la autenticación | `tgc set token` y/o `tgc login` |
| JSON inválido en stdout | se mezcló salida humana | usa `--json` y lee solo stdout; stderr es para humanos |
| `config` no cambia nada | clave desconocida | `tgc config show --json` y usa claves punteadas existentes |
| spec de menú/form inválido | JSON/YAML mal formado o `--start` inexistente | validar con `--inline` o revisar `nodes`/`questions` |
| `webform` falla con «La mini app no está asociada» | falta el paso 3 o no se verificó | ejecutá `tgc setup-app`, mostrale enlace + código al owner y luego `tgc status --json` |
| BotFather rechaza la URL o el botón `web_app` no aparece | la mini app está en HTTP | reiniciá con `tgc setup-app --https` (Let's Encrypt; puerto 80 y firewall) |
| `app.available:false` y `app.pending_initialization:true` | La URL está configurada pero aún no se abrió desde Telegram ni se ingresó el código | pedile al owner que abra la Mini App desde Telegram tras registrarla en BotFather, o ejecutá `tgc setup-app --https` para un código nuevo y que lo ingrese en el navegador |
| `--https` falla con «Timeout during connect (likely firewall problem)» | Let's Encrypt no alcanza el puerto 80 | permití TCP 80 en firewall/router; en Windows deshabilitá una regla *Block* de Python y creá reglas de entrada para 80 y el puerto web |
| `setup-app` no encuentra IPv6 | la interfaz no tiene IPv6 global | revisar la red del proveedor, o usar `--host` (para pruebas locales: `--host 127.0.0.1`) |
| cámara/micrófono/ubicación no funcionan en el formulario | el enlace es HTTP (contexto no seguro) | servir con `--https` (Let's Encrypt) o `--tls-cert`/`--tls-key`, o abrir desde `localhost`; mientras tanto usar los campos de archivo/manuales |
| `webform` creó el formulario pero falló el envío al chat | Telegram/Bot API no respondió | reintentar `tgc webform --id <id>`; las respuestas previas y el estado se conservan |

Para descubrir la superficie completa de forma machine-readable:

```bash
tgc capabilities --json
```

Devuelve el catálogo completo de comandos (`set` con `token`/`api-base`,
`probe` con `token`/`session`, `screenshot`, `server` con
`status/restart/shutdown`, `inbox` con `list/get/wait`, `setup-app`, `webform`,
`skill`, `login` y `logout`), argumentos, ejemplos, esquemas de salida y exit
codes. Si algo no
coincide con esta skill, **manda `tgc capabilities --json`** (es la fuente real
del parser).
