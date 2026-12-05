---
name: telegram-cli
description: >
  Convierte al agente en un bot de Telegram usando el CLI `tgc`: envía mensajes,
  archivos, fotos y vídeos; pregunta al usuario (una o **varias preguntas
  encadenadas** en un solo comando) y ESPERA su respuesta; ejecuta
  menús encadenados y formularios; envía notificaciones de "tarea terminada";
  lee los archivos que el usuario deja en el inbox; **espeja en Telegram una
  sesión de agente en vivo (modo túnel/watch)**; y autentica en dos pasos
  (token del bot en ~/.tgc/key.token → login de la cuenta destino en
  ~/.tgc/secrets.json) por código, QR o LAN. Úsala cuando el usuario pida
  notificaciones o avisos por Telegram, aprobar decisiones desde el móvil,
  preguntar antes de una acción destructiva, enviar reportes/logs/diffs/adjuntos,
  pedir datos con menús o formularios, configurar el token del bot, iniciar
  sesión, o seguir/escribir a una sesión de agente desde el móvil. Triggers:
  telegram, bot, tgc, set token, login, logout, notifícame, avísame, aviso al
  móvil, pregunta al usuario, varias preguntas, preguntas encadenadas, espera
  respuesta, menú de opciones, formulario, envía archivo/reporte/foto, inbox,
  bandeja de entrada, vincular bot, BotFather, chat id, aprobación remota,
  túnel, tunnel, watch, espejar sesión, /tgc-tunnel, plug-install, DSH,
  opencode, pi.
---

# telegram-cli (`tgc`) — canal humano para agentes

`tgc` conecta al agente con **el móvil del usuario** por Telegram. El bot solo
atiende al owner (la cuenta que hizo `tgc login`): no es un bot público.

**Regla de oro:** un agente siempre invoca `tgc` con `--json` y lee **stdout
como un único objeto JSON**. Los mensajes humanos y el progreso van a stderr.
El resultado se decide por el **exit code** y por los campos `ok`/`status`.

## 1. Cuándo usar esta skill

| Necesidad | Comando |
|---|---|
| Avisar de que una tarea terminó (o falló) | `tgc notify done\|error "texto"` |
| Preguntar una decisión y esperar la respuesta | `tgc ask "¿...?" --option si --option no` |
| Varias decisiones en un solo comando | `tgc ask "¿A?" --option si --option no --next "¿B?" --next "¿C?"` |
| Preguntar sin bloquear la ejecución | `tgc ask --no-wait` + `tgc wait RID` |
| Enviar informe/log/diff/foto/vídeo | `tgc send "texto" --file reporte.pdf` |
| Saber cuántos monitores hay | `tgc display list --json` (índices para `--display`) |
| Capturar la pantalla y enviarla | `tgc screenshot --output panel.png` + `tgc send --file '$captures/panel.png'` |
| Decisión guiada de varios pasos (despliegues) | `tgc menu --file spec.json` |
| Recoger datos con validación (briefing, ticket) | `tgc form --file spec.json` |
| Leer archivos que el usuario envía al bot | `tgc inbox list` / `tgc inbox get ID` |
| Espejar en el móvil la sesión del agente (túnel; ⚠️ experimental, falla a menudo) | `tgc plug-install tunnel-<agente>` + `/tgc-tunnel` dentro del agente |
| Ver/entrar/salir de túneles abiertos | `tgc tunnel list` / `tgc tunnel attach` / `tgc tunnel stop` |
| Ver si hay token y sesión activos | `tgc status --json` / `tgc doctor --json` |
| Probar que token y sesión funcionan de verdad | `tgc probe token --json` / `tgc probe session --json` |
| Guardar el token del bot (paso 1) | `tgc set token` (lo hace el humano con TTY) |
| Iniciar sesión / vincular la cuenta (paso 2) | `tgc login` (lo hace el humano con TTY) |
| Cerrar sesión / borrar credenciales | `tgc logout` / `tgc logout --all` |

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
                     #  "session":{...},"paths":{"home","token_file","secrets_file"}}
tgc doctor --json    # {"ok":true,"healthy":true,"checks":[token_file, session, token, ...]}
tgc probe token --json     # {"valid":true,"bot":{...},"fingerprint":"sha256:..."} · 7 si el token falla
tgc probe session --json   # valida owner + envía mensaje de prueba; --no-send lo omite
```

`probe session` **sí escribe en Telegram**: envía un mensaje de prueba al owner.
Usa `--no-send` si solo quieres comprobar la sesión sin molestar al usuario.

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
| 0 | — | OK (o `ask` respondida / menú completado) | leer el JSON |
| 1 | `error` | error genérico | leer `error.message` |
| 2 | `usage` | argumentos inválidos (p. ej. `set token` sin token y sin TTY) | corregir la invocación (`tgc <cmd> --help`) |
| 3 | `timeout` | sin respuesta o **cancelado por el usuario** | mirar `status`; no reintentar en bucle |
| 4 | `not_linked` | sin token / sin sesión (falta `set token` o `login`) | pedir al usuario el paso que falte |
| 5 | `daemon` | daemon no disponible / IPC | `tgc serve` o quitar `--no-daemon` |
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

Resultado de `tgc ask` (v1.2, simple o cadena) / `tgc wait`:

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

El daemon guarda la respuesta aunque el proceso del agente muera. `tgc pending`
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
```

```json
{"ok": true, "message_ids": [55, 56], "sent_at": 1764000000.0}
```

`--file`/`--photo`/`--video`/`--audio`/`--document` son repetibles. `--format`:
`plain` (por defecto, literal), `markdown` (se convierte a HTML de Telegram) o
`html` (tu texto ya es HTML válido). `--silent` evita el aviso push;
`--reply-to ID` responde a un mensaje concreto.

### 4.8 Leer el inbox (archivos que manda el usuario)

```bash
tgc inbox list --limit 20 --json
# -> {"ok":true,"items":[{"id":"20260101-3f2a1b","name":"datos.xlsx",
#     "kind":"document","size":18432,"path":"C:\\...\\inbox\\...", ...}],"count":1}

tgc inbox get 20260101-3f2a1b --json
# -> {"ok":true,"item":{...}}
```

El daemon descarga automáticamente los archivos entrantes del owner a
`<home>/inbox/<fecha>/` y los indexa. Usa `item.path` para leerlos.

### 4.9 Historial y diagnóstico

```bash
tgc history --limit 20 --json                      # historial redactado (sin token)
tgc status --json                                  # daemon + autenticación
tgc doctor --json                                  # {"healthy":true|false,"checks":[...]}
tgc probe token --json                             # getMe real (sin imprimir el token)
tgc probe session --json                          # sesión + envío al owner (--no-send omite el envío)
tgc logs --lines 100                               # log del daemon (a stdout)
tgc serve                                          # arranca el daemon (idempotente)
tgc stop                                           # lo para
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

## 5. Modo túnel / remoto (watch) — ⚠️ experimental

> **Aviso:** el modo túnel está en **desarrollo temprano** y **no funciona en la
> mayoría de los casos**. Se recomienda usar el CLI (`tgc send`, `tgc ask`,
> `tgc notify`, `tgc menu`, `tgc form`, `tgc inbox`) en lugar del túnel. No lo
> instales ni lo abras salvo que el humano lo pida explícitamente.

**Qué es.** Un *túnel* es un espejo **bidireccional en vivo** entre una sesión de
agente de código (DeepSeek Harness/DSH, opencode o pi) y el chat de Telegram del
owner: en el móvil ves el streaming del asistente, las herramientas y el estado,
y puedes **escribirle instrucciones** que llegan al agente como mensajes de
usuario. Se abre con **`/tgc-tunnel` dentro del agente** (necesita el plugin).

**Cuándo usarlo**: tareas largas del agente, seguir el progreso desde el móvil,
dar instrucciones/cancelar sin volver a la terminal. Para avisos puntuales sigue
usando `notify`/`send`; para decisiones puntuales, `ask`.

**Instalación (una vez por agente).** El agente no se instala solo: lo decide el
humano. Si el usuario lo pide, ejecuta (con `--json` si eres un agente):

```bash
tgc plug-install tunnel-dsh --json          # DSH (añade --register para registrarlo)
tgc plug-install tunnel-opencode --json     # opencode (global; --project . para el proyecto)
tgc plug-install tunnel-pi --json           # pi
tgc plug-list --json                        # comprobar qué hay instalado
```

- DSH necesita que el paquete quede **seleccionado como bundle** en el perfil: en
  la app de escritorio, instálalo desde **Ajustes → Plugins** (o con la
  herramienta `plugin_manager`, `install_bundle`) apuntando a
  `~/.tgc/plugins/tunnel-dsh`; en un perfil de CLI, `dsh plugin --profile <perfil>
  add <dir>` **más** añadir `tgc-tunnel-dsh` a `dsh.profile.bundles`. `--register`
  hace el `add` y verifica el bundle (si no está seleccionado, exit **7** con
  instrucciones). Después recarga/reinicia DSH. opencode recarga el plugin; pi con
  `/reload`.
- `--dir DEST` fuerza un destino (útil para pruebas; nunca toca las rutas reales),
  `--dry-run` solo muestra lo que haría, `--force` sobreescribe con backup `.bak`.
- Aliases admitidos: `dsh`, `opencode`, `pi`.

**Abrir y usar el túnel**

```bash
# dentro del agente:
/tgc-tunnel

# desde la terminal del agente/scripts:
tgc tunnel                     # lista túneles abiertos (registro local)
tgc tunnel status [ID|AGENTE]  # estado del daemon + túnel concreto (o todos)
tgc tunnel dsh [SESION]        # adjunta: espeja eventos y permite escribir prompts
tgc tunnel attach [ID]         # adjunto explícito; con --json emite NDJSON
tgc tunnel stop [ID]           # cierra el túnel (o el más reciente) y avisa al agente
```

**Qué puede hacer el humano desde Telegram** mientras el túnel está abierto:

- Escribir texto normal → se convierte en **prompt** del agente (no se duplica).
- `/tgc-status` (estado), `/tgc-cancel` (cancelar el trabajo), `/tgc-detach`
  (cerrar el túnel), `/tgc-help`.
- **Comandos del harness (v1.4, plugin DSH actualizado)**: cualquier slash que no
  sea del bot se ejecuta en la sesión del agente vía `command`/`command_result`.
  Destacan `/models` (lista; `/models N` o `/models provider/model` cambia),
  `/sessions` (sesiones vivas y cuál espeja el túnel), `/compact` (si el perfil
  tiene `compaction-basic`), `/commands` (comandos humanos registrados) y
  `/h <comando>` para cualquier otro (`/h /goal`, `/h /plan …`).
- **Adjuntos (v1.5, plugin DSH actualizado)**: fotos, vídeos, audio/voz y
  documentos del owner se descargan a `~/.tgc/inbox/<día>/` (quedan en
  `tgc inbox list`) y el plugin los inyecta en la sesión como contenido (imagen/
  archivo) con el caption. En sentido agente → Telegram se espejan las imágenes/
  archivos de los resultados de herramientas (`media_out` → `sendPhoto`/
  `sendDocument`/…), y el agente siempre puede usar `tgc send --file …`.
  Límites: descarga 20 MB (Bot API), subida 48 MB; si el plugin es antiguo el
  chat avisa de que no soporta adjuntos.

**JSON / exit codes**

- `tgc tunnel list --json` → `{"ok":true,"items":[...],"count":N}`.
- `tgc tunnel status --json` → `{"ok":true,"daemon":{...},"tunnels":[...],"count":N,"tunnel":...}`.
- `tgc tunnel attach --json` → **NDJSON**, una línea `{"ok":true,"event":{...}}`
  por evento y al final `{"ok":true,"closed":true,"tunnel_id":...}`.
- `tgc tunnel stop --json` → `{"ok":true,"stopped":true,"tunnel_id":...}`.
- Exit: 0 lista/estado/attach normal; **4** túnel no encontrado; **5** daemon
  caído; **2** agente desconocido en `plug-install`; **7** fallo de registro DSH.

**Limitaciones**: un túnel por sesión de agente; solo texto desde Telegram;
requiere el plugin instalado + recarga del agente y el daemon vivo; hay límites
de túneles simultáneos y de eventos por minuto. Los comandos del harness
necesitan el plugin DSH ≥1.4 (si es anterior, el daemon avisa). El agente **no
debe instalar el plugin ni abrir túneles por su cuenta**: lo pide el humano; el
agente puede consultar `tgc tunnel list/status` y cerrar con `stop` si se lo
piden.

## 6. Buenas prácticas

1. **Siempre `--json`.** Nunca parsees la salida humana; stdout es JSON puro.
2. **Comprueba el exit code y `ok`/`status`.** `ask` respondida = 0 +
   `status=answered`; 3 = sin respuesta o cancelado.
3. **Timeouts explícitos** en `ask`/`wait`/`menu`/`form` si la tarea corre en un
   agente con presupuesto de tiempo (`--timeout`).
4. **No spamees:** como máximo una notificación `done`/`error` por tarea y agrupa
   detalles en `--details` o en un `--file`.
5. **Encadena con criterio.** Para 2–4 decisiones puntuales usa
   `tgc ask "Q1" --next "Q2" ...` (un solo comando y un solo JSON con
   `responses[]`); para árboles con «Atrás»/acciones usa `menu`; para datos
   tipados con validación usa `form`. No lances 10 `ask` sueltos.
6. **Siempre se puede escribir o cancelar** (por defecto): no asumas que el
   usuario solo pulsa botones; una respuesta puede llegar como `text`. `--no-free-text`
   o `--no-cancel` solo si el flujo lo exige.
7. **Silencio cuando corresponda:** `--silent` para envíos de baja prioridad.
8. **Autenticación = paso humano.** El agente no ejecuta `set token`/`login`
   (requieren TTY y el token) ni pide el token por el chat; si falta, exit 4.
9. **Reutiliza el daemon:** no lances `tgc serve` si ya está en marcha (`status`
   dice `running:true`); los comandos lo auto-arrancan salvo `--no-daemon`.
10. **No dejes daemons colgando en tests:** usa `--no-daemon` o `tgc stop` al
    terminar; aísla con `TGC_HOME` y `TGC_API_BASE`.
11. **Consulta la skill instalada** con `tgc skill --print` si necesitas la
    versión empaquetada de este documento.

## 7. Seguridad

- **Dos archivos separados:** `key.token` guarda solo el token del bot (texto
  plano 0600 por defecto, ampliable a AES-256-GCM con `tgc set token --encrypt`);
  `secrets.json` guarda solo la sesión (owner/bot/api_base) y **nunca el token**.
- **Solo el owner** de Telegram puede interactuar; el resto de usuarios/grupos se
  ignora (salvo `security.allowed_user_ids` / `allow_groups`).
- **Nunca imprimas ni pegues el token.** `tgc` solo muestra el fingerprint
  (`sha256:...`); `doctor` lo muestra redactado. Para automatizar `set token` usa
  `TGC_BOT_TOKEN` (no `--token`, que queda en el historial del shell).
- El daemon escucha solo en `127.0.0.1` con secreto; los códigos de vinculación
  son de un solo uso, hasheados, con TTL e intentos limitados.
- En una máquina compartida: `tgc logout --all --yes` al terminar (borra sesión y
  token). Revoca el bot con @BotFather si sospechas compromiso.
- No envíes secretos por Telegram; el canal es el chat contigo, pero el teléfono
  puede perderse.

## 8. Errores comunes y solución

| Síntoma | Causa probable | Solución |
|---|---|---|
| exit 4, `error.code=not_linked` | falta token (`set token`) o sesión (`login`) | pedir al usuario el paso que falte (`tgc set token` / `tgc login`); `tgc status` dice cuál |
| exit 5, `error.code=daemon` | daemon caído o `--no-daemon` | `tgc serve`; quita `--no-daemon`; revisa `tgc logs` |
| exit 3, `status=timeout` | el usuario no respondió a tiempo (en una pregunta o en `--total-timeout`) | informar; mirar `responses[]` (las previas se conservan); subir `--timeout`; no reintentar en bucle |
| exit 3, `status=cancelled` | el usuario canceló (botón, `cancelar` o `/cancel`) | no insistir; `cancelled_at` dice en qué pregunta; usar `responses[]` previas o un default |
| exit 7, `error.code=telegram` / `bad_token` | token revocado o inválido, bot bloqueado | el usuario revisa @BotFather y repite `tgc set token`; `tgc doctor --json` |
| exit 9, `error.code=already_linked` | ya hay sesión iniciada | `tgc logout` y `tgc login`, o `login --force` si el usuario lo pide |
| exit 6, `error.code=denied` | no es el owner / LAN sin aprobación | pedir al owner; `tgc login lan --serve --yes` en el host |
| exit 8, `error.code=qr` | terminal no representa el QR | `tgc login --method code --no-qr` |
| exit 2, `error.code=usage` | flags/posicionales mal, o `set token` sin token y sin TTY | `tgc <comando> --help`; usa `--token`/`TGC_BOT_TOKEN` |
| tunnel/status/attach → exit 4 | no hay túnel abierto para ese agente/sesión | abre `/tgc-tunnel` dentro del agente y `tgc tunnel list` |
| tunnel → exit 5 | daemon caído (los túneles lo necesitan) | `tgc serve` |
| plug-install → exit 2 | agente desconocido o combinación de flags inválida | usa `tunnel-dsh|tunnel-opencode|tunnel-pi` (o dsh/opencode/pi) y revisa `--help` |
| plug-install → exit 7 | `--register` de DSH no pudo dejar el paquete como bundle (sin CLI `dsh`, o perfil gestionado por la app de escritorio) | los archivos están copiados; sigue `instructions` (Ajustes → Plugins / `plugin_manager install_bundle`) y reinicia o recarga DSH |
| `/tgc-tunnel` no existe en el agente | plugin no instalado, no seleccionado como bundle o agente sin recargar | `tgc plug-install tunnel-<agente>`, selecciona el bundle en DSH y reinicia/recarga el agente |
| `tgc tunnel list` vacío tras abrir | bridge cerró (link/daemon) o sesión distinta | `tgc status`; revisa `~/.tgc/logs/tunnel-<agente>-<sesión>.log` |
| `doctor` avisa `token_file` en texto plano | token sin cifrar | `tgc set token --encrypt` |
| `doctor` dice `session` sin token o sin sesión | falta un paso de la autenticación | `tgc set token` y/o `tgc login` |
| JSON inválido en stdout | se mezcló salida humana | usa `--json` y lee solo stdout; stderr es para humanos |
| `config` no cambia nada | clave desconocida | `tgc config show --json` y usa claves punteadas existentes |
| spec de menú/form inválido | JSON/YAML mal formado o `--start` inexistente | validar con `--inline` o revisar `nodes`/`questions` |

Para descubrir la superficie completa de forma machine-readable:

```bash
tgc capabilities --json
```

Devuelve el catálogo completo de comandos (`set` con `token`/`api-base`,
`probe` con `token`/`session`, `screenshot`, `tunnel` con
`list/status/attach/stop/bridge`, `plug-install`, `plug-list`, `login` y
`logout`), argumentos, ejemplos, esquemas de salida y exit codes. Si algo no coincide con esta skill,
**manda `tgc capabilities --json`** (es la fuente real del parser).
