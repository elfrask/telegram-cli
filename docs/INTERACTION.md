# INTERACTION — menús encadenados y formularios

> Cómo construir en el móvil flujos guiados con `tgc menu` y `tgc form`.
> Contrato de módulos en [`INTERFACES.md`](INTERFACES.md) §7 y §11; modelos en
> [`telegram_cli/protocol.py`](../telegram_cli/protocol.py) (`MenuSpec`,
> `FormSpec`, `MenuResult`, `FormResult`).

Un **menú** es un árbol de nodos con botones: el usuario navega hasta una hoja y
el CLI devuelve qué eligió. Un **formulario** es una secuencia de preguntas
(texto, número, opción, confirmación o multiselección) con validación y un
resumen final editable. Ambos motores viven **lado CLI**: el daemon solo reenvía
los `callback_query` por su suscripción IPC y responde a Telegram para que el
botón deje de girar.

---

## 1. Cómo se ve en el móvil

### Menú encadenado

```
TGC_BOT
┌──────────────────────────────────────┐
│ ¿Qué quieres hacer?                  │
│                                      │
│ ┌──────────────────────────────────┐ │
│ │ 🚀 Desplegar                     │ │
│ └──────────────────────────────────┘ │
│ ┌──────────────────────────────────┐ │
│ │ Ver estado                       │ │
│ └──────────────────────────────────┘ │
│ ┌───────────────┬──────────────────┐ │
│ │ ✖ Cancelar    │                  │ │
│ └───────────────┴──────────────────┘ │
└──────────────────────────────────────┘
```

Al pulsar **Desplegar**, el **mismo mensaje** se edita (no se envía otro):

```
┌──────────────────────────────────────┐
│ Elige entorno:                       │
│                                      │
│ [ Producción ]                       │
│ [ Staging ]                          │
│ [ « Atrás ]  [ ✖ Cancelar ]          │
└──────────────────────────────────────┘
```

Al confirmar, se entra en el **nodo terminal**: se muestra su texto, se quita el
teclado y el menú termina (no hace falta pulsar nada):

```
✅ Despliegue confirmado.
Te aviso al acabar.
```

### Formulario

```
┌──────────────────────────────────────┐
│ Briefing de proyecto                 │
│ Pregunta 2/5                         │
│ Presupuesto en euros                 │
│ Valor por defecto: 1000              │
│ [⏭️ Omitir] [✔️ Usar por defecto]     │
│ [« Atrás]  [✖ Cancelar]              │
└──────────────────────────────────────┘
        ↑ el usuario responde escribiendo en el chat
```

* Preguntas `text`/`number`: el usuario **escribe** la respuesta como mensaje
  normal (el mensaje del bot se va editando para mostrar la siguiente pregunta).
* Preguntas `choice`/`confirm`/`multi`: se responden **pulsando botones**.
* Si la respuesta no valida, el propio mensaje de la pregunta se edita con el
  aviso (`⚠️ ...`) y se espera de nuevo, sin crear mensajes nuevos.
* Al final: resumen con dos botones, **✅ Confirmar** y **✏️ Corregir** (permite
  volver a una pregunta concreta y reenviarla).

---

## 2. Cómo se ejecuta

```powershell
# Menú desde YAML (requiere PyYAML; si no está, usar .json)
tgc menu --file deploy.yaml

# Menú definido en línea (JSON), empezando por otro nodo y con timeout propio
tgc menu --inline '{"name":"quick","start":"main","nodes":{...}}' --start main --timeout 300

# Formulario
tgc form --file briefing.yaml --timeout 900

# Salida para agentes (JSON en stdout, sin adornos)
tgc menu --file deploy.yaml --json
tgc form --file briefing.yaml --json
```

* `--file` admite `.json` (siempre, stdlib) y `.yaml`/`.yml` (solo si `PyYAML`
  está instalado; si falta, el CLI avisa y recomienda JSON).
* `--inline` recibe el mismo objeto que el archivo, como JSON de una línea.
* `--start NODO` solo aplica a menús; `--timeout SEGUNDOS` pisa el `timeout` del
  spec (0 o negativo no vale).
* El comando se queda esperando hasta que el usuario completa, cancela o expira.
  El resultado principal va a **stdout**; `--json` imprime exactamente un objeto
  JSON con el contrato de §7.

---

## 3. Esquema de un MENÚ

```yaml
# Claves del documento (todas opcionales salvo nodes)
name: deploy                 # nombre para el resultado/CLI
title: Despliegue            # título informativo (el texto visible está en cada nodo)
start: main                  # nodo inicial (debe existir en nodes)
timeout: 1800                # segundos de espera global (default 1800)
allow_back: true             # muestra el botón « Atrás» (default true)
allow_cancel: true           # muestra el botón «✖ Cancelar» (default true)
back_label: "« Atrás"        # texto del botón atrás
cancel_label: "✖ Cancelar"   # texto del botón cancelar

nodes:                       # mapa id_de_nodo -> nodo
  main:
    text: |                  # texto visible; soporta Markdown simple (se pasa a HTML)
      ¿Qué quieres hacer?
    terminal: false          # true = nodo final: al entrar se muestra y el menú termina
    parse_mode: html         # html (default) | plain | markdownv2
    next:                    # destino por valor de opción (atajo del nodo)
      deploy: env
      status: estado
    action:                  # opcional: se ejecuta AL ENTRAR en el nodo
      kind: send_file        # send_file | send_text
    options:                 # botones (uno por fila en el móvil)
      - label: Desplegar    # texto del botón
        value: deploy        # valor devuelto en answers (default: label)
        emoji: 🚀            # prefijo opcional del botón
        style: primary      # decorativo para el agente; Telegram no colorea
        next: env            # destino explícito (gana a node.next)
      - label: Ver estado
        value: status
        next: estado
```

### Campos del nodo

| campo | tipo | descripción |
|---|---|---|
| `text` | str | Texto visible del nodo. Markdown simple → HTML. |
| `options` | lista | Botones. Acepta strings (`- Sí`) o mapas `{label, value, emoji, style, next}`. |
| `next` | mapa | `valor_de_opción -> id_de_nodo`. Se consulta si la opción no trae `next`. |
| `terminal` | bool | Nodo **final**: al entrar se muestra su `text` (tras ejecutar `action`, si la hay) y el menú termina con `status="completed"`; no espera clics. Un nodo **sin `options`** también se trata como final. |
| `action` | mapa | `{"kind": "send_file", "path": "...", "caption": "..."}` o `{"kind": "send_text", "text": "..."}`. Se ejecuta al entrar. |
| `parse_mode` | str | `html` (default), `plain` o `markdownv2`. |

### Cómo se resuelve el destino al pulsar una opción

1. `options[i].next`, si existe.
2. `nodes[n].next[valor_de_la_opción]` (el `value`, o el `label` si no hay `value`).
3. `nodes[n].next[label]`.
4. `nodes[n].next[i]` (índice de la opción como texto).
5. Si la opción no tiene destino, el menú **termina** en el nodo actual con
   `status="completed"`, `answers[nodo] = valor` y un `✅ valor` en el mensaje.
   (Un nodo `terminal: true` o sin `options` termina antes, al entrar: ver arriba.)

El **camino** que devuelve `MenuResult.path` es la pila de nodos recorrida. Con
**« Atrás»** se desapila el nodo actual y se descarta la respuesta del nodo al que
se vuelve (para poder elegir de nuevo). **Cancelar** cierra con
`status="cancelled"` conservando `path` y `answers` parciales.

### Acciones al entrar en un nodo

```yaml
action:
  kind: send_file            # envía un archivo (foto/vídeo/audio/documento por extensión)
  path: ./dist/informe.pdf
  caption: "Informe **final**"
```

```yaml
action:
  kind: send_text            # envía un mensaje aparte al entrar
  text: "Preparando el despliegue…"
```

Si el archivo no existe o el envío falla, el menú **no se rompe**: se sigue
navegando y el error queda en `MenuResult.error` (no fatal).

### Fallback de texto

Además de los botones (para terminales o mensajes escritos), el motor acepta
mensajes de texto del owner:

| texto | efecto |
|---|---|
| `1` … `9` | elige la opción N de la fila correspondiente del nodo actual |
| `atras`, `atrás`, `back`, `volver` | vuelve al nodo anterior |
| `cancelar`, `salir`, `exit` | cancela el menú |

El resto de texto se ignora (el menú no secuestra el chat).

---

## 4. Esquema de un FORMULARIO

```yaml
name: briefing               # nombre del resultado
title: Briefing de proyecto  # cabecera de cada pregunta
timeout: 900                 # segundos (default 1800)
summary: true                # muestra resumen editable al final (default true)
allow_back: true             # botón « Atrás» (default true)
allow_cancel: true           # botón «✖ Cancelar» (default true)

questions:                   # orden = orden de las preguntas
  - id: project              # id único (sale como clave en responses; default q1, q2…)
    text: Nombre del proyecto
    type: text               # text | number | choice | confirm | multi
    required: true           # obligatorio (default true)
    validate: "[A-Za-z0-9 _-]{2,40}"   # regex opcional (fullmatch)
    default: "Apolo"         # valor sugerido (botón «✔️ Usar por defecto»)
    help: Solo letras, números y guiones.
    placeholder: "ej: Apolo"
  - id: budget
    text: Presupuesto en euros
    type: number
    required: true
    default: "1000"
  - id: env
    text: Entorno de destino
    type: choice
    options:
      - label: Desarrollo
        value: dev
      - label: Producción
        value: prod
  - id: notify
    text: ¿Notificar al equipo?
    type: confirm            # sin options = Sí/No automáticos
  - id: tags
    text: Plataformas
    type: multi
    options: [ios, android, web]
    required: false
```

### Tipos de pregunta

| tipo | entrada | respuesta en `responses` |
|---|---|---|
| `text` | mensaje de texto | el texto tal cual (sin espacios sobrantes) |
| `number` | mensaje de texto con número (`42`, `3.5`, `-7`, coma decimal aceptada) | número normalizado (`"42"`, `"3.5"`) |
| `choice` | botones (o `1`..`9` por texto) | `value` de la opción elegida |
| `confirm` | botones **Sí/No** (o `sí`, `no`, `1`, `2` por texto) | `"si"` o `"no"` |
| `multi` | botones con casilla; **✅ Listo** confirma | valores elegidos unidos por `", "` en orden de opción (`"ios, web"`) |

### Validación y reintentos

* `required: true`: una respuesta vacía muestra `⚠️ Este campo es obligatorio.`
  y se repite la pregunta. En `multi` obligatorio hay que marcar al menos una
  opción antes de pulsar **✅ Listo**.
* `validate` se aplica con `re.fullmatch` (el patrón debe casar **todo** el
  valor). Si no casa, el mensaje de la pregunta se edita con
  `⚠️ El valor no cumple el formato esperado: <patrón>` y se vuelve a esperar.
  Una regex inválida en el spec es un error de configuración (`MenuError`).
* `default`: se muestra en la pregunta y como botón **✔️ Usar por defecto**.
  Las preguntas `required: false` añaden **⏭️ Omitir** (respuesta `""`).
* `help`/`placeholder`: pistas en cursiva dentro de la pregunta.
* Progreso siempre visible: `Pregunta i/n`.

### Resumen final

Con `summary: true` (default) al responder la última pregunta se muestra el
resumen con **✅ Confirmar** y **✏️ Corregir**:

```
📋 Briefing de proyecto
• Nombre del proyecto: Apolo
• Presupuesto en euros: 2500
• Entorno de destino: prod
• ¿Notificar al equipo?: si

¿Todo correcto?
[✅ Confirmar]  [✏️ Corregir]  [✖ Cancelar]
```

**Corregir** muestra un selector de preguntas (1..n); al elegir una, se vuelve a
ella con su valor actual visible y, al responder, se regresa al resumen. Con
`summary: false` el formulario termina en cuanto se responde la última pregunta.

**Atrás** descarta la respuesta de la pregunta anterior y la repite. **Cancelar**
(o `cancelar` por texto) cierra con `status="cancelled"` conservando
`responses` parciales.

### Historial

`FormResult.history` deja traza de lo ocurrido para auditoría/agente:

```json
[
  {"event": "answered", "question": "project", "value": "Apolo", "at": 1730000000.1},
  {"event": "back", "question": "env", "at": 1730000010.2},
  {"event": "confirmed", "at": 1730000020.3}
]
```

Eventos: `answered`, `back`, `confirmed`, `cancelled`.

---

## 5. Ejemplo completo: menú de despliegue encadenado

Listo para copiar como `deploy.yaml` (`tgc menu --file deploy.yaml`):

```yaml
name: deploy
title: Despliegue
start: main
timeout: 1800
back_label: "« Atrás"
cancel_label: "✖ Cancelar"

nodes:
  main:
    text: |
      **¿Qué quieres hacer?**
      Elige una opción para continuar.
    options:
      - { label: Desplegar, value: deploy, emoji: "🚀", next: env }
      - { label: Ver estado, value: status, next: estado }
      - { label: Cancelar operación, value: cancel, next: cancelado }

  env:
    text: |
      Elige **entorno** de destino:
    options:
      - { label: Producción, value: prod, emoji: "🟢", next: confirm }
      - { label: Staging, value: staging, emoji: "🟡", next: confirm }

  confirm:
    text: |
      Vas a desplegar en **{entorno}**.
      ¿Confirmas?
    options:
      - { label: "Sí, desplegar", value: si, emoji: "✅", next: done }
      - { label: "No, volver", value: no, emoji: "✖", next: main }

  done:
    text: |
      ✅ **Despliegue confirmado.**
      Te aviso al acabar.
    terminal: true

  estado:
    text: |
      **Servicio**: operativo
      **Versión**: 1.4.2
      **Último despliegue**: hace 2 h
    terminal: true

  cancelado:
    text: Operación cancelada.
    terminal: true
```

Resultado con `--json` al elegir Desplegar → Producción → Sí (el nodo `done`
se muestra y termina solo):

```json
{
  "status": "completed",
  "menu": "deploy",
  "path": ["main", "env", "confirm", "done"],
  "answers": {"main": "deploy", "env": "prod", "confirm": "si"},
  "final_node": "done",
  "message_id": 42,
  "elapsed": 12.5,
  "error": null,
  "ok": true
}
```

### Variante con acción al entrar en el nodo

```yaml
  env:
    text: Elige entorno:
    action:
      kind: send_text
      text: "Consultando entornos disponibles…"
    options: [...]

  confirm:
    text: |
      ¿Confirmas el despliegue?
      Te dejo el informe adjunto.
    action:
      kind: send_file
      path: ./dist/informe.pdf
      caption: "Informe de **pre-despliegue**"
    options:
      - { label: Sí, value: si, next: done }
      - { label: No, value: no, next: main }

  done:
    text: |
      ✅ Despliegue confirmado.
      Te aviso cuando termine.
    terminal: true
```

Los nodos con `terminal: true` (o sin `options`) son **pantallas finales**:
muestran su texto, ejecutan su `action` si tienen y cierran el menú sin esperar
ningún click. Para confirmar usa un nodo normal con opciones cuyo `next` apunte
al nodo final (`done`/`cancelado`).

El texto del nodo `{entorno}` del ejemplo es literal: el motor no interpola
variables. Para personalizar, genera el spec en el agente (o crea un nodo por
combinación) y usa `MenuResult.answers` para saber qué se eligió.

---

## 6. Ejemplo completo: formulario de briefing de proyecto

Listo para copiar como `briefing.yaml` (`tgc form --file briefing.yaml`):

```yaml
name: briefing
title: Briefing de proyecto
timeout: 1800
summary: true

questions:
  - id: project
    text: ¿Cómo se llama el proyecto?
    type: text
    required: true
    validate: "[A-Za-z0-9ÁÉÍÓÚáéíóúÑñ _-]{2,40}"
    placeholder: "ej: Apolo"
    help: Solo letras, números, espacios, guiones y guiones bajos.

  - id: goal
    text: ¿Cuál es el objetivo principal?
    type: text
    required: true
    validate: ".{10,500}"
    help: Entre 10 y 500 caracteres.

  - id: budget
    text: Presupuesto estimado (EUR)
    type: number
    required: true
    default: "1000"

  - id: stack
    text: Stack principal
    type: choice
    required: true
    options:
      - { label: Python, value: python }
      - { label: Node.js, value: node }
      - { label: Go, value: go }
      - { label: Otro, value: otro }

  - id: deadline
    text: ¿Hay fecha límite?
    type: confirm
    required: true

  - id: platforms
    text: ¿En qué plataformas se usará?
    type: multi
    required: false
    options: [web, ios, android, desktop]

  - id: notes
    text: Notas adicionales (opcional)
    type: text
    required: false
    help: Puedes omitirla con el botón ⏭️ Omitir.
```

Resultado esperado con `--json`:

```json
{
  "status": "completed",
  "form": "briefing",
  "responses": {
    "project": "Apolo",
    "goal": "Asistente de soporte interno para el equipo de datos",
    "budget": "2500",
    "stack": "python",
    "deadline": "si",
    "platforms": "web, ios",
    "notes": ""
  },
  "started_at": 1730000000.0,
  "elapsed": 85.3,
  "message_id": 17,
  "history": [
    {"event": "answered", "question": "project", "value": "Apolo", "at": 1730000000.5},
    {"event": "confirmed", "at": 1730000085.2}
  ],
  "error": null,
  "ok": true
}
```

---

## 7. Equivalente JSON e inline

El YAML es azúcar: el motor consume el mismo objeto. Un spec JSON mínimo:

```json
{
  "name": "quick",
  "start": "main",
  "nodes": {
    "main": {
      "text": "¿Continuar?",
      "options": [
        {"label": "Sí", "value": "si", "next": "fin"},
        {"label": "No", "value": "no", "next": "fin"}
      ]
    },
    "fin": {"text": "Hecho.", "terminal": true}
  }
}
```

```powershell
tgc menu --inline '{"name":"quick","start":"main","nodes":{"main":{"text":"¿Continuar?","options":[{"label":"Sí","value":"si","next":"fin"},{"label":"No","value":"no","next":"fin"}]},"fin":{"text":"Hecho.","terminal":true}}}' --json
```

Al pulsar **Sí** se muestra `Hecho.` y el comando termina con
`path: ["main","fin"]`, `answers: {"main":"si"}`, `final_node: "fin"` y exit 0.

Para formularios, `tgc form --inline '{...}'` con la clave `questions`.

---

## 8. Contrato JSON de salida

### `MenuResult` (`tgc menu --json`)

| campo | tipo | descripción |
|---|---|---|
| `status` | `"completed" \| "cancelled" \| "timeout" \| "error"` | Resultado global. |
| `menu` | str | `MenuSpec.name`. |
| `path` | lista[str] | Pila de nodos recorrida (incluye el nodo final si se completó). |
| `answers` | mapa | `id_de_nodo -> valor de la opción elegida` en cada paso. |
| `final_node` | str \| null | Último nodo visitado. |
| `message_id` | int \| null | Mensaje del bot editado (identifica la interacción en el chat). |
| `elapsed` | float | Segundos desde el envío hasta el cierre. |
| `error` | str \| null | Error fatal (`status="error"`) o aviso no fatal de una acción. |
| `ok` | bool | `true` solo si `status == "completed"` (lo añade el CLI). |

### `FormResult` (`tgc form --json`)

| campo | tipo | descripción |
|---|---|---|
| `status` | `"completed" \| "cancelled" \| "timeout" \| "error"` | Resultado global. |
| `form` | str | `FormSpec.name`. |
| `responses` | mapa | `id_de_pregunta -> respuesta` (string; las numéricas normalizadas y las `multi` unidas por `", "`). |
| `started_at` | float | `time.time()` del inicio. |
| `elapsed` | float | Segundos hasta el cierre. |
| `message_id` | int \| null | Mensaje del bot editado. |
| `history` | lista[dict] | Traza de eventos (ver §4). |
| `error` | str \| null | Error fatal, si lo hubo. |
| `ok` | bool | `true` solo si `status == "completed"`. |

---

## 9. Errores y códigos de salida

Los problemas de **configuración** se detectan antes de enviar nada y se
reportan como error de CLI (exit `1`, mensaje claro en stderr):

| situación | mensaje (resumen) |
|---|---|
| archivo inexistente | `No existe la especificacion: <ruta>` |
| JSON/YAML mal formado | `JSON invalido en <ruta>: linea N, columna M: …` / `YAML invalido en …` |
| `.yaml` sin PyYAML | `PyYAML no esta instalado: usa un archivo .json o instala el extra 'yaml'` |
| `start` inexistente | `menu.start 'x' no existe en nodes (...)` |
| `next` a nodo inexistente | `El nodo 'a' apunta a 'b', que no existe en nodes` |
| acción desconocida / sin datos | `Accion desconocida en el nodo 'x': 'foo' (usa send_file o send_text)` |
| formulario sin preguntas | `El formulario no tiene preguntas` |
| tipo de pregunta desconocido | `Tipo de pregunta desconocido 'foo' (usa text, number, choice, confirm o multi)` |
| `choice`/`multi` sin `options` | `La pregunta 'x' de tipo 'choice' necesita 'options'` |
| `validate` regex inválida | `Expresion 'validate' invalida en 'x': …` |
| `id` de pregunta duplicado | `Id de pregunta duplicado en el formulario: 'x'` |
| spec que no es menú/formulario | `No se puede detectar el tipo de especificacion: incluye 'nodes' o 'questions'` |

Códigos de salida (`protocol.EXIT_*`):

| exit | cuándo |
|---|---|
| `0` | `status == "completed"` |
| `1` | `status == "error"` (spec inválido, mensaje no editable, fallo del daemon/cliente) |
| `2` | argumentos inválidos del CLI (`--file` + `--inline`, `--start` inexistente, `--timeout <= 0`) |
| `3` | `status == "timeout"` (también `cancelled`: el usuario no completó) |
| `4` | no hay vinculación (`tgc link` primero) |

En `status="timeout"` y `status="cancelled"` el resultado JSON conserva
`path`/`answers` o `responses` parciales y el mensaje del móvil queda sin teclado.
Si el daemon se cae o la conexión IPC se rompe a mitad, `status="error"` con
`error` descriptivo (el motor no deja el proceso colgado).

---

## 10. Garantías de comportamiento (lo que el motor hace por ti)

1. **Sin clics perdidos**: la suscripción a los updates del chat se crea *antes*
   de enviar el mensaje inicial.
2. **Un solo mensaje**: navegar, validar y corregir edita el mismo mensaje; no
   se inunda el chat. Si Telegram ya no permite editar (mensaje borrado o >48 h)
   se reenvía como mensaje nuevo y el motor sigue.
3. **Sin spinner**: todo `callback_query` se responde siempre con
   `answerCallbackQuery` (aunque sea de otro motor o ya estuviera respondido).
4. **Solo el owner**: el daemon valida seguridad; el motor además filtra por
   `chat_id`/`is_owner`, ignorando updates de otros chats o usuarios.
5. **Timeout global**: al expirar se edita el mensaje con aviso, se quita el
   teclado y se devuelve `status="timeout"`.
6. **Teclado limpio**: al completar/cancelar/caducar el mensaje final se edita
   con `reply_markup: {"inline_keyboard": []}`.
7. **Tolerante a mensajes ya editados**: el error de Telegram
   `message is not modified` se ignora.
8. **Acciones no bloqueantes**: un `send_file`/`send_text` que falla se reporta
   en `error` pero no aborta la navegación.
9. **Formularios a prueba de errores**: la respuesta inválida se señala en el
   mismo mensaje y se reintenta; nada se da por bueno sin validar.

---

## 11. Límites y notas técnicas

* Texto de nodos/preguntas: se envía con `parse_mode="HTML"` tras convertir
  Markdown simple (`**negrita**`, `*cursiva*`, `~~tachado~~`, `` `code` ``,
  bloques ```` ``` ````, listas, `[enlace](https://…)`). El texto del usuario se
  escapa siempre: es imposible inyectar HTML.
* `callback_data` interno: `tgc:<rid>:<idx>` (≤ 64 bytes). Los índices negativos
  están reservados para botones de navegación/confirmación; no los generes a mano.
* Un botón por fila para que se pulse bien en el móvil; los botones de
  navegación van en una fila aparte.
* Un menú/formulario por chat y proceso: el `rid` es único por ejecución; si dos
  motores escuchan el mismo chat, cada uno filtra por su `rid`.
* El motor no interpreta `{{variables}}` ni ejecuta comandos: la lógica vive en
  el agente. Ejecuta el comando, lee el JSON y actúa.
* `tgc status` muestra el `chat_id` del owner; `MenuResult.message_id` identifica
  el mensaje del bot que se editó durante la interacción.

---

## 12. Consejos para diseñar flujos con un agente IA

* **Pocas opciones por nodo** (3–5). Más de 6 se vuelve incómodo en el móvil.
* **Un menú para decidir, un formulario para recoger datos**: no mezcles ambos
  en un único spec.
* Usa un nodo `terminal: true` (sin opciones) como pantalla final del flujo y
  revisa `answers` para saber exactamente qué se eligió.
* Marca `required: false` + `default` en formularios largos para que el usuario
  pueda avanzar rápido y corregir después con **✏️ Corregir**.
* Valida en el spec lo que sea mecánico (regex) y deja la lógica de negocio al
  agente tras leer el resultado.
* Prefiere `timeout` corto (2–10 min) en confirmaciones sensibles para que un
  botón olvidado no quede activo horas.
* Si necesitas personalizar el texto con datos previos, genera el spec al vuelo
  en `--inline` con los valores ya incrustados.

---

## Referencias

* [`docs/INTERFACES.md`](INTERFACES.md) — §7 `formats`, §11 `menus`, §6 daemon.
* [`telegram_cli/menus.py`](../telegram_cli/menus.py) — `MenuEngine`, `FormEngine`.
* [`telegram_cli/formats.py`](../telegram_cli/formats.py) — Markdown/HTML, split,
  teclados y plantillas.
* [`telegram_cli/protocol.py`](../telegram_cli/protocol.py) — modelos y constantes.
