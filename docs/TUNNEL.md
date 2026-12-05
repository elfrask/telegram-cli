# Modo túnel / watch (v1.3) — ⚠️ experimental

> **Aviso:** el modo túnel está en **desarrollo temprano** y **no funciona en la
> mayoría de los casos**. Se recomienda usar el CLI (`tgc send`, `tgc ask`,
> `tgc notify`, `tgc menu`, `tgc form`, `tgc inbox`) en lugar del túnel. Lo que
> sigue se documenta para quien quiera probarlo o contribuir.

`tgc tunnel` convierte una sesión de tu agente de código (**DeepSeek Harness**,
**opencode** o **pi**) en algo que puedes **seguir y pilotar desde el móvil**:
lees en Telegram lo que hace el agente (streaming del asistente, herramientas,
estado) y le escribes instrucciones normales desde el chat.

El contrato técnico completo vive en [`INTERFACES.md`](INTERFACES.md) §6b; esta
guía es la parte práctica: instalación por agente, uso, protocolo y problemas.

---

## Cómo funciona (en 30 segundos)

```
agente (DSH/opencode/pi)
  └─ plugin /tgc-tunnel
       └─ lanza `tgc tunnel bridge --agent <a> --session <s>`   (stdio)
            └─ NDJSON por stdin/stdout
                 └─ daemon `tgc` (polling del bot) ⇄ Telegram (solo el owner)
```

- El plugin es un **envoltorio fino**: si el bridge o el daemon fallan, el
  agente sigue funcionando; el error va al log y, como mucho, se avisa al
  usuario en el chat del agente.
- El bridge es **efímero y local**: vive mientras dura la sesión del agente, y
  el túnel usa los sockets IPC del daemon en loopback. No hay puertos abiertos
  a la red.
- El **daemon** es el único que habla con Telegram. Solo el owner puede ver y
  controlar el túnel.

Requisitos:

1. `tgc set token` + `tgc login` (sesión vinculada).
2. El daemon disponible (`tgc status`, `tgc serve` si hace falta).
3. El plugin instalado **en el agente** con `tgc plug-install tunnel-<agente>`
   y el agente recargado (ver más abajo).

---

## Abrir y cerrar el túnel desde el agente

Dentro de la sesión del agente:

```
/tgc-tunnel
```

- Si no había túnel para esa sesión: lo abre y responde con
  `🛰️ Túnel abierto · <agente> · sesión <id>`.
- Si ya había uno: lo cierra (es un **toggle**). También puedes usar
  `/tgc-tunnel off` para cerrar explícitamente.

En tu Telegram aparece el aviso de apertura:

```
🛰️ Túnel abierto · dsh · sesión 4ad477bc
Escribe aquí para hablar con el agente; /tgc-detach para cerrar.
```

Desde el móvil, mientras hay túnel:

| En Telegram | Qué hace |
|---|---|
| texto normal | llega al agente como un mensaje de usuario (`agent.followup` / `session.prompt` / `sendUserMessage`) |
| `/tgc-detach` | cierra el túnel (el plugin recibe `detach` y mata el bridge) |
| `/tgc-cancel` | cancela el trabajo en curso del agente |
| `/tgc-status` | estado y contadores del túnel |
| `/tgc-help` | ayuda rápida |
| fotos, vídeos, audio y documentos | se descargan a `~/.tgc/inbox/` y el agente los recibe como adjuntos (ver abajo) |

### Adjuntos en el túnel (v1.5)

El owner puede mandar **fotos, vídeos, audio/voz, animaciones y documentos** al
chat del túnel:

1. El daemon descarga el archivo (límite de la Bot API: **20 MB** por archivo;
   `security.max_download_mb` también aplica) a `~/.tgc/inbox/<día>/` y lo indexa
   en `tgc inbox list`.
2. El bridge entrega al plugin `{"type":"media","files":[{path,kind,name,mime,size}],
   "caption":"..."}`; el plugin lo inyecta en la sesión con `agent.followup(...)`
   (bloques nativos de imagen/archivo cuando el harness los soporta; si no, con
   las rutas locales y el caption).
3. En Telegram queda un acuse (`📎 Recibí: …`).

En sentido agente → Telegram, el plugin espeja las **imágenes/archivos que
aparezcan en resultados de herramientas o mensajes del asistente** (`media_out`
→ `sendPhoto`/`sendDocument`/…), y el agente siempre puede mandar archivos con
`tgc send --file …` (límite de subida: 48 MB). Si el plugin es antiguo, el chat
avisa de que no soporta adjuntos.

### Comandos del harness desde Telegram (v1.4)

Con el plugin de DSH actualizado, cualquier slash que no sea del bot se ejecuta
en el harness a través del puente:

| Comando | Qué hace |
|---|---|
| `/models` | lista los modelos disponibles y marca el actual |
| `/models N` / `/models provider/model` | cambia el modelo de la sesión |
| `/sessions` | lista las sesiones vivas (estado, título/cwd y cuál espeja el túnel) |
| `/compact` | compacta la conversación (si el perfil tiene `compaction-basic`) |
| `/commands` | lista los comandos humanos registrados en el harness |
| `/h <comando>` | ejecuta cualquier otro comando del harness (`/h /goal`, `/h /plan …`) |

El daemon publica un mensaje `⚡ /models · ejecutando…` y lo **edita** con el
resultado (`✅`/`⚠️`). `/start`, `/help`, `/status` y `/cancel` siguen siendo del
bot. Si el plugin es antiguo (sin capability `commands`), el daemon avisa en vez
de quedarse esperando; un resultado que no llega en `TUNNEL_COMMAND_TIMEOUT`
(90 s) marca el mensaje como «sin respuesta».

La conversación que ya existía en el agente se espeja en Telegram: mensajes del
usuario, streaming del asistente (el mismo mensaje se edita en vivo), resumen de
herramientas (`🔧 bash · npm test` → `✅ bash`) y transiciones de estado
(`⏳ Trabajando…` / `💤 Esperando tu instrucción`).

---

## Desde la terminal

```bash
tgc tunnel                       # = tgc tunnel list: túneles abiertos (registro local)
tgc tunnel dsh 4ad477bc          # adjunta al túnel de esa sesión
tgc tunnel list --json           # lista machine-readable
tgc tunnel status [ID|AGENTE]    # estado y contadores
tgc tunnel attach [ID]           # espeja eventos y permite teclear prompts
tgc tunnel stop [ID]             # cierra el túnel (el agente recibe detach)
```

- `tgc tunnel` sin argumentos lista; con `AGENTE [SESION]` adjunta.
- `attach` es explícito y permite escribir prompts desde el teclado.
- `exit codes`: lista vacía → 0; adjuntar sesión sin túnel → 4; daemon caído → 5.

El registro de túneles vive en `~/.tgc/tunnels/<tunnel_id>.json` (0600) con
`{tunnel_id, agent, session, pid, control_port, control_secret, started_at}`.
Nunca contiene el token del bot.

---

## Instalación del plugin por agente

```bash
tgc plug-install tunnel-dsh        # DeepSeek Harness
tgc plug-install tunnel-opencode   # opencode
tgc plug-install tunnel-pi         # pi
# alias: dsh / opencode / pi
```

Flags:

| Flag | Efecto |
|---|---|
| `--dry-run` | no escribe nada; muestra rutas y siguientes pasos |
| `--force` | sobrescribe y deja backup `.bak` de cada archivo pisado |
| `--project DIR` | instala en el proyecto (opencode/pi) en vez de global |
| `--dir DEST` | fuerza el destino exacto (no combinable con `--project`) |
| `--register` | **solo DSH**: ejecuta `dsh plugin add` y verifica que el perfil seleccione el bundle (si no, exit 7 con instrucciones) |
| `--json` | salida estable `{ok, agent, files[], registered, restart_required, warnings[], instructions[]}` |

`tgc plug-list` lista lo instalado (lee
`~/.tgc/plugins/installs.json` y verifica que los archivos sigan en disco).

### Destinos exactos

| Agente | Global | Proyecto (`--project DIR`) |
|---|---|---|
| **DSH** | `~/.tgc/plugins/tunnel-dsh/` (paquete: `package.json`, `index.js`, `cordis.patch.yml`, `README.md`, `icon.svg`, `locale/{en,es}.json`) | — (usa `--dir` para otra ruta) |
| **opencode** | `~/.config/opencode/plugins/tgc-tunnel.ts` | `<proyecto>/.opencode/plugins/tgc-tunnel.ts` |
| **pi** | `~/.pi/agent/extensions/tgc-tunnel/index.ts` | `<proyecto>/.pi/extensions/tgc-tunnel/index.ts` |

En `~/.tgc` se respeta `TGC_HOME`. El plugin **no depende del PATH**: el
instalador sustituye el placeholder `__TGC_BIN__` por el argv real
(`["C:\\...\\tgc.exe"]`) o, si no encuentra `tgc`, por
`["<python>", "-m", "telegram_cli"]`. Los logs van a
`~/.tgc/logs/tunnel-<agente>.log`.

> DSH: el paquete **siempre** queda en `~/.tgc/plugins/tunnel-dsh` (da igual el
> destino: es la fuente que se registra como bundle). Con `--dir` se copia además
> al destino indicado y es ese destino el que se registra.

### Recargar el agente después de instalar

| Agente | Qué hacer |
|---|---|
| **DSH (app de escritorio)** | Instala el paquete como bundle en **Ajustes → Plugins**; la app lo activa en caliente. Si no aparece, reinicia DeepSeek Harness |
| **DSH (perfil de CLI)** | Reinicia/reload del perfil (`dsh --profile <perfil>`). El plugin nuevo no aparece hasta reiniciar |
| **opencode** | Los plugins se recargan en caliente; si no aparece el comando, `opencode service restart` |
| **pi** | `/reload` dentro de pi |

### DSH: registro en el perfil

DSH solo carga un plugin cuando el paquete está **instalado y seleccionado como
bundle** en el perfil (`dsh.profile.bundles` de su `package.json`).

**App de escritorio (perfil `desktop`)** — la app es la dueña del perfil:

1. `tgc plug-install tunnel-dsh` deja el paquete en `~/.tgc/plugins/tunnel-dsh`.
2. En DeepSeek Harness: **Ajustes → Plugins → instalar bundle** y elige esa
   carpeta (o pide a un agente que use la herramienta `plugin_manager` con
   `install_bundle` y ese destino).
3. El plugin se activa en caliente; `/tgc-tunnel` aparece en el menú de comandos.

> `dsh plugin --profile desktop add ~/.tgc/plugins/tunnel-dsh` **no basta**: el
> CLI solo añade la dependencia a `package.json`, no selecciona el bundle, así
> que DSH no carga el plugin. Por eso `tgc plug-install --register` verifica
> `dsh.profile.bundles` y, si no está seleccionado, sale con exit 7 e indica
> cómo terminar la instalación en la app.

**Perfil gestionado por CLI** (otro `DSH_PROFILE`): tras `dsh plugin add`, añade
el nombre del paquete (`tgc-tunnel-dsh`) a `dsh.profile.bundles` en el
`package.json` del perfil, o usa `plugin_manager` / la página de Plugins.

El instalador usa el perfil `DSH_PROFILE` (por defecto `desktop`) y localiza el
`dsh` del runtime de DSH si existe; si no, el del PATH. Si el registro falla,
**el paquete ya está copiado**: `tgc plug-install` sale con exit 7 y devuelve las
instrucciones manuales.

Para desinstalar un plugin ya registrado:

1. En **Ajustes → Plugins**, desinstala el bundle `tgc-tunnel-dsh` (o usa
   `plugin_manager` con `remove_bundle`).
2. `rm -rf ~/.tgc/plugins/tunnel-dsh`.
3. `tgc plug-list` (ya no aparece).

(opencode/pi: borra el archivo/directorio indicado en la tabla de destinos).

---

## Protocolo bridge ↔ plugin (resumen)

NDJSON sobre stdin/stdout, UTF-8, una línea = un mensaje. El **stdout del
bridge es solo protocolo** (los logs van a stderr/archivo).

Plugin → `tgc tunnel bridge` (stdin):

```json
{"type":"hello","agent":"dsh","session":"<id>","title":"...","cwd":"...","capabilities":{"input":true,"cancel":true,"commands":true,"media":true}}
{"type":"user_message","text":"..."}
{"type":"assistant_start","id":"a1"}
{"type":"assistant_delta","id":"a1","text":"..."}
{"type":"assistant_end","id":"a1","text":"..."}
{"type":"tool_start","id":"t1","name":"bash","summary":"npm test"}
{"type":"tool_end","id":"t1","ok":true,"summary":"exit 0"}
{"type":"status","state":"busy|idle|error"}
{"type":"command_result","id":"c1","ok":true,"text":"resultado del comando"}
{"type":"media_out","path":"C:\\\\tmp\\\\grafico.png","kind":"image","caption":"opcional"}
{"type":"error","message":"..."}
{"type":"note","text":"..."}
{"type":"bye","reason":"..."}
```

Bridge → plugin (stdout):

```json
{"type":"ready","tunnel_id":"ab12cd34","chat_id":42,"agent":"dsh","session":"...","capabilities":["commands","media"]}
{"type":"prompt","id":"p1","text":"..."}
{"type":"command","id":"c1","line":"/models"}
{"type":"media","id":"m1","files":[{"path":"C:\\\\...\\\\inbox\\\\x.png","kind":"photo","name":"x.png","mime":"image/png","size":1234}],"caption":"..."}
{"type":"cancel","id":"c1"}
{"type":"detach"}
{"type":"closed","reason":"..."}
```

Los comandos del harness viajan como `command` (línea completa, podada) y
vuelven como `command_result` con el mismo `id`; el daemon edita el mensaje
pendiente. Los adjuntos del owner llegan como `media` (con rutas locales ya
descargadas) y los del agente como `media_out` (el daemon los envía con
`sendPhoto`/`sendVideo`/`sendAudio`/`sendDocument`). Si el bridge no anuncia la
capability correspondiente (`commands`/`media`), el daemon avisa en vez de
quedarse esperando.

Al recibir `detach` (o al cerrarse stdin porque el agente termina) el plugin
cierra el túnel y el bridge sale 0. El daemon renderiza lo recibido (con límites:
`TUNNEL_MAX_OPEN` = 3 túneles, `TUNNEL_EVENT_RATE_PER_MIN` = 180 eventos/min,
texto truncado a `TUNNEL_MAX_MIRROR_CHARS`, cierre por inactividad a las 4 h y
`TUNNEL_COMMAND_TIMEOUT` = 90 s por comando).

---

## Seguridad

- **Solo el owner** puede ver/escribir en el túnel. Grupos rechazados salvo
  `security.allow_groups`; cualquier otro usuario se ignora y se audita.
- El canal plugin↔bridge es **stdio del propio proceso**; bridge↔daemon usa el
  IPC local autenticado (loopback). No se abre ningún puerto a la red.
- El túnel es **efímero**: se cierra al terminar el agente, al hacer
  `/tgc-detach`, con `tgc tunnel stop` o al parar el daemon. `TUNNEL_IDLE_CLOSE`
  cierra túneles abandonados.
- **Nunca se imprime ni se registra el token**; los logs de túnel no incluyen
  secretos. Los plugins registran solo metadatos (sesión, ids de evento,
  resumen de herramientas).
- **Adjuntos**: desde Telegram se aceptan fotos, vídeos, audio/voz y documentos
  de hasta 20 MB (límite de la Bot API); se descargan a `~/.tgc/inbox/` y solo el
  owner puede mandarlos. El agente puede devolver archivos con `media_out` o
  `tgc send` (hasta 48 MB por archivo).
- El plugin ejecuta `tgc` con el entorno del agente: instálalo solo desde este
  repositorio y revisa el argv sustituido (`__TGC_BIN__`) si tienes dudas.

---

## Troubleshooting

Comprueba siempre primero:

```bash
tgc status                 # daemon/sesión
tgc tunnel list            # ¿hay túnel registrado?
tgc logs --lines 80        # daemon
```

y los logs del plugin: `~/.tgc/logs/tunnel-dsh.log`,
`tunnel-opencode.log`, `tunnel-pi.log` (activa `TGC_TUNNEL_DEBUG=1` para verlos
también por stderr).

### El comando `/tgc-tunnel` no aparece

- **DSH (app de escritorio)**: el paquete debe estar **seleccionado como bundle**
  en el perfil (`dsh.profile.bundles`). Instálalo desde **Ajustes → Plugins**
  apuntando a `~/.tgc/plugins/tunnel-dsh` (o con `plugin_manager` →
  `install_bundle`); `dsh plugin add` por sí solo no lo activa. Si acabas de
  activarlo y no aparece, reinicia DeepSeek Harness.
- **DSH (perfil de CLI)**: reinicia/reload del perfil y revisa que
  `tgc-tunnel-dsh` esté en `dsh.profile.bundles`.
- **opencode**: revisa que el archivo esté en `~/.config/opencode/plugins/` (o
  `<proyecto>/.opencode/plugins/`) y reinicia el servicio.
- **pi**: revisa `~/.pi/agent/extensions/tgc-tunnel/index.ts` y ejecuta
  `/reload`.
- `tgc plug-list` te dice ruta y origen de lo instalado.

### `/tgc-tunnel` responde "No se pudo abrir el túnel"

- `tgc` no está vinculado → `tgc login`.
- El daemon no está disponible → `tgc status` / `tgc serve`.
- El agente no encuentra el binario → reinstala el plugin (`--force`) para
  refrescar `__TGC_BIN__`.
- Mira el log del plugin para el error exacto (`ENOENT`, timeout, etc.).

### El túnel se cierra solo

- El bridge murió: revisa `~/.tgc/logs/tunnel-<agente>-<sesión>.log`.
- **Watchdog del daemon**: si el proceso del agente muere de golpe (crash, kill,
  cierre del harness) el bridge no puede avisar. El daemon comprueba su PID cada
  ≤10 s, cierra el túnel y avisa al chat con
  `Motivo: el agente se desconectó (bridge terminado)`.
- **Timeouts transitorios**: `tunnel_event`/`tunnel_input` se reintentan (hasta 3
  veces con backoff) antes de cerrar; un timeout puntual del daemon ya no tumba
  el túnel.
- El daemon se reinició/apagó: verás `Motivo: el daemon se está apagando` o
  `daemon no disponible` (los cierres ordenados no se auto-reabren).
- Inactividad > 4 h (`TUNNEL_IDLE_CLOSE`) o límite de túneles abiertos.
- La sesión del agente se cambió/cerró (nuevo chat, `/new`, `exit`).

#### Auto-reconnect del plugin DSH

El plugin de DeepSeek Harness recuerda el túnel abierto en
`~/.tgc/tunnel-dsh-auto.json` (0600):

- si el bridge cae de forma inesperada, reintenta abrirlo hasta **3 veces**
  (backoff 1 s / 3 s / 8 s) con la misma sesión, cwd y título;
- al **recargar/reiniciar DSH**, reabre el túnel automáticamente si el estado
  tiene menos de 12 h **y la misma sesión (`session-…`) sigue existiendo**. Si
  DSH arranca con una sesión distinta, no se reabre: hay que abrirlo a mano;
- el túnel se cierra cuando lo pides tú (`/tgc-tunnel off` o el toggle), cuando
  se descarga/cierra el plugin (cerrar o reiniciar DSH), cuando **desaparece la
  sesión** del túnel (el plugin la vigila cada ~15 s), cuando termina la sesión
  del agente o por inactividad del daemon (4 h). No queda abierto “para siempre”.
- `/tgc-tunnel off` (o el toggle) borra el estado y desactiva el auto-reopen;
- `TGC_TUNNEL_AUTO=0` desactiva todo el auto-reconnect; `TGC_TUNNEL_AUTO_DELAY_MS`
  ajusta el delay de auto-open (por defecto 2000 ms).

Los cierres pedidos por el humano (`/tgc-detach`, `tgc tunnel stop`) **no** se
auto-reabren; los fallos, timeouts y reinicios sí.

### Preguntas del agente por Telegram (v1.6)

Con el túnel abierto, el plugin de DSH intercepta `ask_user_question` (y las
aprobaciones que usan el waterfall `user-questions/request`) y las pregunta por
Telegram con `tgc ask`, con **timeout alto (24 h)**. Puedes responder con los
botones o escribiendo; la respuesta vuelve al agente como el batch que espera
`userQuestions`.

- Si la espera *timed* del harness expira antes, el tool queda `pending` y, al
  responder en Telegram, se entrega como respuesta tardía.
- Si no hay túnel abierto, no se intercepta: la pregunta sigue en la UI normal.
- Cancelar en Telegram se traduce en `ASK_CANCELLED`.

### En Telegram no llegan los eventos

- ¿Está el túnel abierto y es el **más reciente** en ese chat? El texto normal
  del owner va al túnel más reciente.
- ¿Superaste `TUNNEL_EVENT_RATE_PER_MIN`? Los eventos descartados se cuentan
  como `dropped`.
- En opencode/pi, algunos eventos dependen de la versión del agente: si faltan
  herramientas o estados, actualiza el agente y reinstala el plugin.

### Windows

- Si `tgc` se resuelve como `.cmd`, los plugins lo lanzan a través de `cmd.exe`
  (necesario en Windows); el resto de casos van directos. Las rutas/argumentos
  se pasan como argv (Node los cita), no como una línea concatenada.
- Rutas con espacios: el plugin pasa argv como array (sin concatenar), salvo el
  caso `.cmd`. Si ves errores raros, instala `tgc` como `.exe` (pip/uv crean un
  lanzador `.exe`) y reinstala el plugin.
- Los plugins lanzan el `tgc.cmd` de Windows a través de `cmd.exe /d /c` con
  argv citado: títulos de sesión y workspaces con espacios ya no se parten en
  argumentos sueltos (`unrecognized arguments`).

### DSH: `--register` falla (exit 7)

El paquete quedó copiado; ejecuta a mano el comando de las instrucciones y
reinicia el perfil. Si usas otro perfil, exporta `DSH_PROFILE=<perfil>` (o
pásalo en el comando).

---

## Limitaciones de la v1.5

- **Adjuntos**: descarga máxima 20 MB por archivo (límite de la Bot API para
  bots); la subida desde el agente admite hasta 48 MB. `tgc tunnel attach` no
  sirve para mandar adjuntos (solo espeja eventos y prompts de texto).
- **Una sesión por túnel**: un túnel espeja una sesión concreta del agente; para
  otra sesión, abre otro túnel (hasta `TUNNEL_MAX_OPEN` = 3 por daemon).
- **DSH requiere reiniciar/reload** el perfil para cargar el plugin.
- **El agente debe estar vivo**: si cierras la sesión, el túnel se cierra. Con
  el plugin DSH, el auto-reconnect lo reabre al recargar el plugin si estaba
  activo (<12 h); en opencode/pi hay que ejecutar el comando del plugin.
- El render es de solo lectura por parte del agente: Telegram edita mensajes en
  vivo, pero no reproduce historial previo a la apertura. El agente ve los
  prompts de Telegram como mensajes de usuario normales.
- Los límites (3 túneles, 180 eventos/min, 4 h de inactividad, 12 000 chars por
  turno, 20 MB de descarga, 48 MB de subida) están en
  `telegram_cli/protocol.py` (`TUNNEL_*`).
