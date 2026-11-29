# Modo túnel / watch (v1.3)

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
| adjuntos/fotos | **rechazados** en v1.3 (solo texto) |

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
| `--register` | **solo DSH**: registra el paquete en el perfil con `dsh plugin add` |
| `--json` | salida estable `{ok, agent, files[], registered, restart_required, warnings[], instructions[]}` |

`tgc plug-list` lista lo instalado (lee
`~/.tgc/plugins/installs.json` y verifica que los archivos sigan en disco).

### Destinos exactos

| Agente | Global | Proyecto (`--project DIR`) |
|---|---|---|
| **DSH** | `~/.tgc/plugins/tunnel-dsh/` (paquete: `package.json`, `index.js`, `cordis.patch.yml`, `README.md`) | — (usa `--dir` para otra ruta) |
| **opencode** | `~/.config/opencode/plugins/tgc-tunnel.ts` | `<proyecto>/.opencode/plugins/tgc-tunnel.ts` |
| **pi** | `~/.pi/agent/extensions/tgc-tunnel/index.ts` | `<proyecto>/.pi/extensions/tgc-tunnel/index.ts` |

En `~/.tgc` se respeta `TGC_HOME`. El plugin **no depende del PATH**: el
instalador sustituye el placeholder `__TGC_BIN__` por el argv real
(`["C:\\...\\tgc.exe"]`) o, si no encuentra `tgc`, por
`["<python>", "-m", "telegram_cli"]`. Los logs van a
`~/.tgc/logs/tunnel-<agente>.log`.

> DSH: el paquete **siempre** queda también en `~/.tgc/plugins/tunnel-dsh`
> (fuente que registra `dsh plugin add`). Con `--dir` se copia además al destino
> indicado y es ese destino el que se registra.

### Recargar el agente después de instalar

| Agente | Qué hacer |
|---|---|
| **DSH** | Reinicia/reload del perfil (`dsh --profile <perfil>`). El plugin nuevo no aparece hasta reiniciar |
| **opencode** | Los plugins se recargan en caliente; si no aparece el comando, `opencode service restart` |
| **pi** | `/reload` dentro de pi |

### DSH: registro en el perfil

Sin `--register` el paquete queda copiado y `tgc plug-install` imprime el
comando exacto que debes ejecutar:

```bash
dsh plugin --profile desktop add ~/.tgc/plugins/tunnel-dsh
```

Con `--register` se ejecuta automáticamente (perfil `DSH_PROFILE`, por defecto
`desktop`; el instalador usa el `dsh` del runtime de DSH si existe, si no el del
PATH). Si el registro falla, **el paquete ya está copiado**: `tgc plug-install`
sale con exit 7 y devuelve las instrucciones manuales. El comando aparece dentro
del agente tras reiniciar el perfil.

Para desinstalar un plugin ya registrado:

```bash
dsh plugin --profile desktop remove tgc-tunnel-dsh
rm -rf ~/.tgc/plugins/tunnel-dsh
tgc plug-list   # ya no aparece
```

(opencode/pi: borra el archivo/directorio indicado en la tabla de destinos).

---

## Protocolo bridge ↔ plugin (resumen)

NDJSON sobre stdin/stdout, UTF-8, una línea = un mensaje. El **stdout del
bridge es solo protocolo** (los logs van a stderr/archivo).

Plugin → `tgc tunnel bridge` (stdin):

```json
{"type":"hello","agent":"dsh","session":"<id>","title":"...","cwd":"...","capabilities":{"input":true,"cancel":true}}
{"type":"user_message","text":"..."}
{"type":"assistant_start","id":"a1"}
{"type":"assistant_delta","id":"a1","text":"..."}
{"type":"assistant_end","id":"a1","text":"..."}
{"type":"tool_start","id":"t1","name":"bash","summary":"npm test"}
{"type":"tool_end","id":"t1","ok":true,"summary":"exit 0"}
{"type":"status","state":"busy|idle|error"}
{"type":"error","message":"..."}
{"type":"note","text":"..."}
{"type":"bye","reason":"..."}
```

Bridge → plugin (stdout):

```json
{"type":"ready","tunnel_id":"ab12cd34","chat_id":42,"agent":"dsh","session":"..."}
{"type":"prompt","id":"p1","text":"..."}
{"type":"cancel","id":"c1"}
{"type":"detach"}
{"type":"closed","reason":"..."}
```

Al recibir `detach` (o al cerrarse stdin porque el agente termina) el plugin
cierra el túnel y el bridge sale 0. El daemon renderiza lo recibido (con límites:
`TUNNEL_MAX_OPEN` = 3 túneles, `TUNNEL_EVENT_RATE_PER_MIN` = 180 eventos/min,
texto truncado a `TUNNEL_MAX_MIRROR_CHARS`, cierre por inactividad a las 4 h).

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
- Desde Telegram en v1.3 **solo se acepta texto**; los adjuntos se rechazan con
  un mensaje claro (evita descargas no supervisadas).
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

- **DSH**: el plugin no se carga hasta reiniciar/reload del perfil. Comprueba
  que el paquete está registrado:
  `dsh plugin --profile desktop add ~/.tgc/plugins/tunnel-dsh` y reinicia.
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
- El daemon se reinició: los túneles se cierran con él (vuelve a ejecutar
  `/tgc-tunnel`).
- Inactividad > 4 h (`TUNNEL_IDLE_CLOSE`) o límite de túneles abiertos.
- La sesión del agente se cambió/cerró (nuevo chat, `/new`, `exit`).

### En Telegram no llegan los eventos

- ¿Está el túnel abierto y es el **más reciente** en ese chat? El texto normal
  del owner va al túnel más reciente.
- ¿Superaste `TUNNEL_EVENT_RATE_PER_MIN`? Los eventos descartados se cuentan
  como `dropped`.
- En opencode/pi, algunos eventos dependen de la versión del agente: si faltan
  herramientas o estados, actualiza el agente y reinstala el plugin.

### Windows

- Si `tgc` se resuelve como `.cmd`, los plugins lo lanzan a través de
  `cmd.exe` (necesario en Windows); el resto de casos van directos.
- Rutas con espacios: el plugin pasa argv como array (sin concatenar), salvo el
  caso `.cmd`. Si ves errores raros, instala `tgc` como `.exe` (pip/uv crean un
  lanzador `.exe`) y reinstala el plugin.

### DSH: `--register` falla (exit 7)

El paquete quedó copiado; ejecuta a mano el comando de las instrucciones y
reinicia el perfil. Si usas otro perfil, exporta `DSH_PROFILE=<perfil>` (o
pásalo en el comando).

---

## Limitaciones de la v1.3

- **Solo texto desde Telegram**: fotos, documentos y notas de voz se rechazan.
- **Una sesión por túnel**: un túnel espeja una sesión concreta del agente; para
  otra sesión, abre otro túnel (hasta `TUNNEL_MAX_OPEN` = 3 por daemon).
- **DSH requiere reiniciar/reload** el perfil para cargar el plugin.
- **El agente debe estar vivo**: si cierras la sesión, el túnel se cierra.
- El render es de solo lectura por parte del agente: Telegram edita mensajes en
  vivo, pero no reproduce historial previo a la apertura. El agente ve los
  prompts de Telegram como mensajes de usuario normales.
- `tgc tunnel attach` es una vista de terminal; no sustituye al chat de
  Telegram para adjuntos.
- Los límites (3 túneles, 180 eventos/min, 4 h de inactividad, 12 000 chars por
  turno) están en `telegram_cli/protocol.py` (`TUNNEL_*`).
