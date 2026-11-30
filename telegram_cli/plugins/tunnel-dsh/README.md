# tgc-tunnel-dsh

Plugin [Cordis](https://github.com/deepseek-ai/deepseek-harness) para
**DeepSeek Harness** que añade `/tgc-tunnel`: espeja la sesión actual en tu chat
de Telegram y deja que le escribas instrucciones desde el móvil. Además, desde
Telegram puedes usar comandos del propio harness (`/models`, `/sessions`,
`/compact`, `/commands` y cualquier otro con `/h`).

Lo instala `tgc plug-install tunnel-dsh`, que copia este paquete (ya renderizado)
a `~/.tgc/plugins/tunnel-dsh` y sustituye `__TGC_BIN__` por el ejecutable real de
`tgc`. Ese directorio es el que se **selecciona como bundle** en el perfil:

- **App de escritorio**: Ajustes → Plugins → instalar bundle con esa carpeta (la
  app lo activa en caliente). `dsh plugin add` solo añade la dependencia y no
  selecciona el bundle, así que por sí solo no carga el plugin.
- **Perfil de CLI**: `dsh plugin --profile <perfil> add <dir>` y añade
  `tgc-tunnel-dsh` a `dsh.profile.bundles` en el `package.json` del perfil.

No edites los archivos a mano: `tgc plug-install --force` los vuelve a renderizar.

## Uso

1. Dentro de una sesión de DeepSeek Harness escribe `/tgc-tunnel`.
2. En Telegram aparece `🛰️ Túnel abierto · dsh · sesión …`.
3. Habla desde Telegram (`/tgc-detach`, `/tgc-cancel`, `/tgc-status`).
4. Vuelve a escribir `/tgc-tunnel` (o `/tgc-tunnel off`) para cerrarlo.

### Comandos del harness desde Telegram (v1.4)

| Comando | Qué hace |
|---|---|
| `/models` | lista los modelos disponibles y marca el actual |
| `/models N` | cambia al modelo N de la lista |
| `/models provider/model` | cambia a un modelo concreto |
| `/sessions` | lista las sesiones vivas del harness (estado y cuál espeja el túnel) |
| `/compact` | compacta la conversación actual (si el perfil tiene `compaction-basic`) |
| `/commands` | lista los comandos humanos registrados en el harness |
| `/h <comando>` | ejecuta cualquier comando del harness, p. ej. `/h /goal` |

El daemon muestra «⚡ /models · ejecutando…» y edita ese mensaje con el
resultado. Si el plugin no responde en `TUNNEL_COMMAND_TIMEOUT`, avisa de que
hay que actualizarlo.

### Adjuntos desde Telegram (v1.5)

Puedes mandar **fotos, vídeos, audio/voz y documentos** al chat del túnel:

- El daemon los descarga (hasta 20 MB por archivo, límite de la Bot API) a
  `~/.tgc/inbox/<día>/` y manda al plugin `{"type":"media", files:[...], caption}`.
- El plugin los inyecta en la sesión con `agent.followup(...)`:
  - imágenes (PNG/JPEG/WebP/GIF): bloque `image` nativo del harness (el modelo
    las ve), vía `ctx.get('attachments').saveImages([{data, mediaType, name}])`;
  - vídeo/audio/documentos: bloque `file` (bytes verbatim + ruta de lectura);
  - si el harness no tiene el servicio `attachments`, cae a un mensaje de texto
    con las rutas locales para que el agente las abra con sus herramientas.
- En Telegram aparece el acuse `📎 Recibí: …`.

En sentido agente → Telegram, el túnel espeja las **imágenes de resultados de
herramientas** (p. ej. `read_image`, capturas) y los archivos que el agente
entregue con la herramienta `present` (`media_out` → `sendPhoto`/`sendDocument`);
el agente también puede usar `tgc send --file …` (hasta 48 MB). Si el plugin es
antiguo, el chat avisa de que no soporta adjuntos.

Los eventos (mensajes del usuario, streaming del asistente, herramientas y
estado) viajan como NDJSON a `tgc tunnel bridge` por stdio; los prompts que
llegan de Telegram se aplican con `agent.followup(...)` y el estado busy/idle sale
de `agent/status`. Los comandos viajan como `{"type":"command"}` y vuelven como
`{"type":"command_result"}`. Todo fallo se registra en
`~/.tgc/logs/tunnel-dsh.log` y **nunca** interrumpe al agente.

## Auto-reconnect

El plugin puede reabrir el túnel solo para que no haya que escribir
`/tgc-tunnel` a mano cada vez que se recarga DSH o el bridge se cae.

**Qué se guarda.** Al abrir `/tgc-tunnel` se escribe de forma atómica
`~/.tgc/tunnel-dsh-auto.json` (respeta `TGC_HOME`; permisos `0600` en POSIX y
best-effort en Windows):

```json
{"enabled": true, "agent": "dsh", "session": "…", "cwd": "…", "title": "…", "updated_at": "…"}
```

Solo se recuerda el último túnel abierto (el estado es un fichero por plugin).

**Al cargar/recargar el plugin.** Si existe estado `enabled` con menos de **12 h**
de antigüedad, resuelve esa sesión con el servicio `agents` del harness y la
reabre tras ~2 s. Si la sesión ya no existe en el harness, no hay estado (primer
uso) o el estado caducó, **no abre nada** y lo deja anotado en el log. Un estado
caducado se borra.

**Caída inesperada del bridge.** Si el proceso `tgc tunnel bridge` termina sin
que el usuario lo haya cerrado (daemon caído, timeout, kill), reintenta abrir
hasta **3 veces** con backoff de **1 s, 3 s y 8 s**, para la misma sesión, cwd y
título. El presupuesto se reinicia cuando el bridge vuelve a mandar `ready`;
tras agotar los 3 reintentos no insiste más (sin bucles infinitos).

**Sesión cerrada.** Mientras el túnel está abierto, el plugin comprueba cada
~15 s (con 3 fallos consecutivos, ~45 s) que la sesión siga existiendo en el
servicio `agents`. Si desaparece (cierras la sesión y el harness la descarta),
**cierra el túnel y borra el estado** para no quedar abierto indefinidamente.
Al descargarse el plugin (cerrar/reiniciar DSH) también se cierra el túnel.
`TGC_TUNNEL_SESSION_WATCH_MS` ajusta ese intervalo (avanzado/pruebas).

**Cómo desactivarlo.**

- `/tgc-tunnel off` (o volver a `/tgc-tunnel` para cerrar, o `/tgc-detach`
  desde Telegram) cierra el túnel **y borra el estado**: no se reabre solo.
- `TGC_TUNNEL_AUTO=0` (también `false`/`off`) desactiva *todo* el auto-reopen:
  ni se guarda estado, ni se reabre al recargar, ni se reintenta tras una caída.
- `TGC_TUNNEL_AUTO_DELAY_MS` cambia el delay de reapertura al cargar (avanzado,
  pensado para pruebas).

**Log.** Todo queda en `~/.tgc/logs/tunnel-dsh.log` con líneas
`auto-open: …`, `auto-reconnect: reintento N/3 en Xms` y
`auto-reconnect: agotados 3 reintentos`. El túnel abierto se anuncia igual que
siempre en Telegram (`🛰️ Túnel abierto · dsh · sesión …`).

## Preguntas del agente por Telegram

Con un túnel abierto, el plugin intercepta el waterfall
`user-questions/request` del harness (`ask_user_question` y aprobaciones) y las
envía a Telegram con `tgc ask --json` usando un **timeout de 24 h** por pregunta
y cadena. Las respuestas de botones o texto libre vuelven al agente como el
batch que espera `userQuestions` (`{answers:[{id,selected,custom}]}`).

- Si el harness usa espera *timed* y su ventana expira antes de que respondas,
  el tool devuelve `pending`; cuando llega la respuesta de Telegram se entrega
  como **respuesta tardía** con `ctx.userQuestions.answer(...)`.
- Sin túnel abierto el plugin no intercepta: la pregunta sigue en la UI normal
  del harness (fallback).
- Cancelar en Telegram se traduce en `ASK_CANCELLED`.

## Requisitos

- DeepSeek Harness 0.2+ con el registro de comandos (`commands`), el servicio de
  agentes (`agents`) y los eventos `session/event`, `agent/assistant-stream` y
  `agent/status`. Para `/models` hace falta el servicio `llm`; para `/compact`,
  `compaction` (plugin `compaction-basic`).
- `tgc` vinculado (`tgc set token`, `tgc login`) y el daemon disponible.
- Tras instalar o actualizar el plugin: reinicia o recarga el perfil de DSH (en
  la app de escritorio, la página de Plugins lo hace al vuelo).
