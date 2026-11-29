---
name: telegram-cli
description: >
  Convierte al agente en un bot de Telegram usando el CLI `tgc`: envía mensajes,
  archivos, fotos y vídeos; pregunta al usuario y ESPERA su respuesta; ejecuta
  menús encadenados y formularios; envía notificaciones de "tarea terminada";
  lee los archivos que el usuario deja en el inbox; y vincula el bot una sola vez
  por token, QR, LAN o código. Úsala cuando el usuario pida notificaciones o
  avisos por Telegram, aprobar decisiones desde el móvil, preguntar antes de una
  acción destructiva, enviar reportes/logs/diffs/adjuntos, pedir datos con menús
  o formularios, o vincular un bot de Telegram. Triggers: telegram, bot, tgc,
  notifícame, avísame, aviso al móvil, pregunta al usuario, espera respuesta,
  menú de opciones, formulario, envía archivo/reporte/foto, inbox, bandeja de
  entrada, vincular bot, BotFather, chat id, aprobación remota.
---

# telegram-cli (`tgc`) — canal humano para agentes

`tgc` conecta al agente con **el móvil del usuario** por Telegram. El bot solo
atiende al owner (el `user_id` vinculado): no es un bot público.

**Regla de oro:** un agente siempre invoca `tgc` con `--json` y lee **stdout
como un único objeto JSON**. Los mensajes humanos y el progreso van a stderr.
El resultado se decide por el **exit code** y por los campos `ok`/`status`.

## 1. Cuándo usar esta skill

| Necesidad | Comando |
|---|---|
| Avisar de que una tarea terminó (o falló) | `tgc notify done\|error "texto"` |
| Preguntar una decisión y esperar la respuesta | `tgc ask "¿...?" --option si --option no` |
| Preguntar sin bloquear la ejecución | `tgc ask --no-wait` + `tgc wait RID` |
| Enviar informe/log/diff/foto/vídeo | `tgc send "texto" --file reporte.pdf` |
| Decisión guiada de varios pasos (despliegues) | `tgc menu --file spec.json` |
| Recoger datos con validación (briefing, ticket) | `tgc form --file spec.json` |
| Leer archivos que el usuario envía al bot | `tgc inbox list` / `tgc inbox get ID` |
| Ver si el bot está vinculado/operativo | `tgc status --json` / `tgc doctor --json` |
| Vincular el bot (una sola vez) | `tgc link` (lo hace el humano, no el agente) |

No la uses para: chats públicos, grupos, webhooks remotos ni ejecutar shell desde
Telegram (fuera de alcance del producto).

## 2. Setup (una sola vez, lo hace el usuario)

El usuario necesita un token de [@BotFather](https://t.me/BotFather). Después,
**una** de estas vías (idealmente en una terminal con TTY):

```bash
tgc link                     # token oculto + deep link + código + QR ASCII
tgc link --method code       # sin QR (terminales sin UTF-8)
tgc link --method qr         # terminal headless: página LAN donde pegar el token
tgc link lan --serve --yes   # publicar para transferir a otra máquina
tgc link lan --join          # recibir la vinculación en esta máquina
```

Mientras vincula, `tgc` imprime a **stderr** el enlace `t.me`, una línea
exactamente con `Código de vinculación: ABCD2345` y el QR ASCII, y espera a que el
usuario pulse *Start* o envíe `/start ABCD2345` al bot. Es de **un solo uso** y
caduca (10 min por defecto). El agente no debe intentar adivinar ni reutilizar el
código ni pedir el token por el chat.

Verificación rápida:

```bash
tgc version --json
tgc status --json          # {"ok":true,"running":true,"linked":true,...}
tgc doctor --json          # {"ok":true,"healthy":true,"checks":[...]}
```

Si `linked` es `false` o un comando sale con **4**, el bot aún no está vinculado:
pide al usuario que ejecute `tgc link`. No es un fallo del agente.

## 3. Contrato JSON y exit codes

Con `--json` (o `TGC_JSON=1`) stdout contiene **solo** el JSON de resultado:

```json
{"ok": true}
```

En error:

```json
{"ok": false, "error": {"code": "not_linked", "message": "No hay ninguna vinculacion. Ejecuta `tgc link`..."}}
```

Códigos de salida estables (`EXIT_*`):

| Exit | `error.code` típico | Significado | Qué hacer |
|---|---|---|---|
| 0 | — | OK (o `ask` respondida / menú completado) | leer el JSON |
| 1 | `error` | error genérico | leer `error.message` |
| 2 | `usage` | argumentos inválidos | corregir la invocación (`tgc <cmd> --help`) |
| 3 | `timeout` | sin respuesta o **cancelado por el usuario** | mirar `status` (`timeout` vs `cancelled`); no reintentar en bucle |
| 4 | `not_linked` | bot sin vincular | pedir `tgc link` al usuario |
| 5 | `daemon` | daemon no disponible / IPC | `tgc serve` o quitar `--no-daemon` |
| 6 | `denied` | seguridad: no es el owner / LAN sin aprobar | no insistir; pedir al owner |
| 7 | `telegram` | error de la Bot API (token revocado, chat bloqueado) | avisar; revisar `tgc doctor` |
| 8 | `qr` | QR no representable | usar `--method code` |
| 9 | `conflict` | ya vinculado / conflicto | usar `--force` solo si el usuario lo pide |
| 130 | `interrupted` | Ctrl+C | operación interrumpida |

Reglas de parseo: **stdout es JSON puro**; nunca mezcles stdout y stderr. Si
`ok` es `false`, lee `error.code` antes que el mensaje (el mensaje es para
humanos). `ask`/`wait` con `status` `timeout` o `cancelled` salen con **3** pero
el JSON es válido y lo distingue.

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
archivo con el texto como pie.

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
- `--free-text` permite responder escribiendo (reply al mensaje del bot).
- `--multi` permite elegir varias (llegará `values`).
- `--header "TEXTO"` añade contexto encima de la pregunta.
- `--timeout S` (por defecto 300 s). Sin opciones, la pregunta es de texto libre.

Interpretación: exit **0** + `status=answered` → usar `value` (o `text` si es
texto libre). Exit **3** con `status=timeout` → el usuario no contestó; con
`status=cancelled` → el usuario pulsó Cancelar. No reintentes en bucle: informa
y sigue con un valor por defecto o pregunta más tarde.

### 4.3 Preguntar sin bloquear (tareas largas)

```bash
tgc ask "¿Sigo con el borrado?" --option si --option no --no-wait --json
# -> {"ok":true,"status":"pending","request_id":"a1b2c3d4","message_id":43}

# más tarde (recupera la respuesta ya dada o espera):
tgc wait a1b2c3d4 --timeout 300 --json
```

El daemon guarda la respuesta aunque el proceso del agente muera. `tgc pending`
lista los `request_id` abiertos y `tgc cancel a1b2c3d4` los cancela.

### 4.4 Menú encadenado (decisión guiada)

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
 "path": ["main", "confirm", "done"], "answers": {"main": "prod"},
 "final_node": "done", "elapsed": 21.0}
```

El bot edita **el mismo mensaje** al navegar (no spamea el chat), con botones
*« Atrás* y *✖ Cancelar*. Exit 0 = completado; 3 = timeout/cancelado.

### 4.5 Formulario (recoger datos)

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

### 4.6 Enviar reporte + archivo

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

### 4.7 Leer el inbox (archivos que manda el usuario)

```bash
tgc inbox list --limit 20 --json
# -> {"ok":true,"items":[{"id":"20260101-3f2a1b","file_name":"datos.xlsx",
#     "kind":"document","file_size":18432,"local_path":"C:\\...\\inbox\\...", ...}],"count":1}

tgc inbox get 20260101-3f2a1b --json
# -> {"ok":true,"item":{...}}
```

El daemon descarga automáticamente los archivos entrantes del owner a
`<home>/inbox/<fecha>/` y los indexa. Usa `item.local_path` para leerlos.

### 4.8 Historial y diagnóstico

```bash
tgc history --limit 20 --json                      # historial redactado (sin token)
tgc status --json                                  # daemon + vinculación
tgc doctor --json                                  # {"healthy":true|false,"checks":[...]}
tgc logs --lines 100                               # log del daemon (a stdout)
tgc serve                                          # arranca el daemon (idempotente)
tgc stop                                           # lo para
```

## 5. Buenas prácticas

1. **Siempre `--json`.** Nunca parsees la salida humana; stdout es JSON puro.
2. **Comprueba el exit code y `ok`/`status`.** `ask` respondida = 0 +
   `status=answered`; 3 = sin respuesta o cancelado.
3. **Timeouts explícitos** en `ask`/`wait`/`menu`/`form` si la tarea corre en un
   agente con presupuesto de tiempo (`--timeout`).
4. **No spamees:** como máximo una notificación `done`/`error` por tarea y agrupa
   detalles en `--details` o en un `--file`.
5. **Una pregunta = una decisión.** No encadenes 5 `ask` seguidos: usa `menu` o
   `form`.
6. **Silencio cuando corresponda:** `--silent` para envíos de baja prioridad.
7. **Nunca vincules desde el agente** ni pidas el token por el chat: es un paso
   humano (`tgc link`). Si falta vinculación, exit 4.
8. **Reutiliza el daemon:** no lances `tgc serve` si ya está en marcha (`status`
   dice `running:true`); los comandos lo auto-arrancan salvo `--no-daemon`.
9. **No dejes daemons colgando en tests:** usa `--no-daemon` o `tgc stop` al
   terminar; aísla con `TGC_HOME` y `TGC_API_BASE`.
10. **Consulta la skill instalada** con `tgc skill --print` si necesitas la
    versión empaquetada de este documento.

## 6. Seguridad

- **Solo el owner** de Telegram puede interactuar; el resto de usuarios/grupos se
  ignora (salvo `security.allowed_user_ids` / `allow_groups`).
- **Nunca imprimas ni pegues el token.** `tgc` nunca lo escribe en stdout, JSON,
  logs, historial ni excepciones; `doctor` solo muestra una versión redactada.
  Para automatizar el link usa la variable de entorno `TGC_BOT_TOKEN`, no la
  línea de comandos (queda en el historial del shell).
- El token se guarda cifrado (AES-256-GCM con `cryptography`; fallback base64
  con permisos 0600 y aviso) en `<home>/link.json`. El daemon escucha solo en
  `127.0.0.1` con secreto; los códigos de vinculación son de un solo uso,
  hasheados, con TTL e intentos limitados.
- En una máquina compartida: `tgc unlink --yes` al terminar (o
  `--keep-token` para conservar solo el token). Revoca el bot con @BotFather si
  sospechas compromiso.
- No envíes secretos por Telegram; el canal es el chat contigo, pero el teléfono
  puede perderse.

## 7. Errores comunes y solución

| Síntoma | Causa probable | Solución |
|---|---|---|
| exit 4, `error.code=not_linked` | bot sin vincular | el usuario ejecuta `tgc link` (una vez) |
| exit 5, `error.code=daemon` | daemon caído o `--no-daemon` | `tgc serve`; quita `--no-daemon`; revisa `tgc logs` |
| exit 3, `status=timeout` | el usuario no respondió a tiempo | informar; subir `--timeout`; no reintentar en bucle |
| exit 3, `status=cancelled` | el usuario canceló | no insistir; preguntar luego o usar un default |
| exit 7, `error.code=telegram` | token revocado, bot bloqueado, mensaje inválido | `tgc doctor --json`; el usuario revisa @BotFather / desbloquea el bot |
| exit 9, `error.code=conflict` / `already_linked` | ya hay owner vinculado | `--force` solo si el usuario lo pide (guarda `link.bak`) |
| exit 6, `error.code=denied` | no es el owner / LAN sin aprobación | pedir al owner; `tgc link lan --serve --yes` en el host |
| exit 8, `error.code=qr` | terminal no representa el QR | `tgc link --method code` |
| exit 2, `error.code=usage` | flags/posicionales mal | `tgc <comando> --help`; revisa esta skill |
| JSON inválido en stdout | se mezcló salida humana | usa `--json` y lee solo stdout; stderr es para humanos |
| `config` no cambia nada | clave desconocida | `tgc config show --json` y usa claves punteadas existentes |
| spec de menú/form inválido | JSON/YAML mal formado o `--start` inexistente | validar con `--inline` o revisar `nodes`/`questions` |

Para descubrir la superficie completa de forma machine-readable:

```bash
tgc capabilities --json
```

Devuelve comandos, argumentos, ejemplos, esquemas de salida y exit codes. Si algo
no coincide con esta skill, **manda `tgc capabilities --json`** (es la fuente real
del parser).
