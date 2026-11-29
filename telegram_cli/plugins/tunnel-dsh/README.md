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

## Requisitos

- DeepSeek Harness 0.2+ con el registro de comandos (`commands`), el servicio de
  agentes (`agents`) y los eventos `session/event`, `agent/assistant-stream` y
  `agent/status`. Para `/models` hace falta el servicio `llm`; para `/compact`,
  `compaction` (plugin `compaction-basic`).
- `tgc` vinculado (`tgc set token`, `tgc login`) y el daemon disponible.
- Tras instalar o actualizar el plugin: reinicia o recarga el perfil de DSH (en
  la app de escritorio, la página de Plugins lo hace al vuelo).
