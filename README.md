# telegram-cli — convierte a tu agente en un bot de Telegram

`tgc` es un CLI en Python que le da a cualquier agente (Claude, Codex, scripts
autónomos, cron jobs, agentes propios) un canal **seguro, rápido y privado** para
hablar contigo desde Telegram:

- 📨 **Enviar mensajes, reportes, archivos, fotos y vídeos** con un comando.
- ✅ **Avisar de que ha terminado** una tarea (`tgc notify done …`).
- ❓ **Preguntar y esperar tu respuesta** con botones, **encadenando varias
  preguntas en un solo comando** (`tgc ask … --next …`), pudiendo siempre
  responder escribiendo o cancelar el proceso.
- 🧭 **Menús encadenados** con navegación, "Atrás" y "Cancelar" editando el mismo
  mensaje (`tgc menu --file panel.yaml`).
- 📋 **Formularios** de varias preguntas con opciones, validación y resumen
  (`tgc form --file briefing.yaml`).
- 📥 **Recibir tus archivos** en un inbox local (`tgc inbox`).
- 🛰️ **Modo túnel / remoto** (⚠️ experimental, falla a menudo): espeja en Telegram
  una sesión de **DeepSeek Harness, opencode o pi**, háblale desde el móvil y maneja
  el harness con `/models`, `/sessions`, `/compact`, `/commands` o `/h`
  (`tgc tunnel`, `/tgc-tunnel`); en la mayoría de los casos se recomienda usar el
  CLI (`tgc send`, `tgc ask`, `tgc notify`).
- 📸 **Capturas de pantalla**: `tgc screenshot` guarda en `$captures` y se adjunta
  con `tgc send --file '$captures/panel.png'` (GDI en Windows, sin dependencias).
- 🔐 **Autenticación en dos pasos** de un solo uso: `tgc set token` guarda el bot
  en `~/.tgc/key.token` y `tgc login` fija **la cuenta a la que llegarán los
  mensajes** en `~/.tgc/secrets.json` (por token, QR, LAN/p2p en WiFi o código).

Sin dependencias obligatorias (solo Python ≥ 3.10 y stdlib), sin abrir puertos,
sin servidores propios: la Bot API de Telegram hace de puente con tu móvil.

```bash
tgc set token 123456:ABC...           # bot de @BotFather → ~/.tgc/key.token
tgc login                             # te vincula como cuenta destino (una vez)
tgc notify done "Migración completada" --details filas=1240 --duration 312
tgc ask "¿Despliego a producción?" --option si --option no --timeout 600
tgc send "Informe semanal" --file reporte.pdf --format markdown
```

**Versión actual: v1.0.0** (primera release pública) — modo túnel/watch para
DeepSeek Harness, opencode y pi, preguntas encadenadas, autenticación en dos
pasos (`set token` + `login`), capturas de pantalla y plugins instalables con
`tgc plug-install`.

---

## Instalación

```bash
git clone https://github.com/elfrask/telegram-cli.git
cd telegram-cli
python -m venv .venv && . .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e .
tgc --help
```

Opcionales recomendados (el CLI funciona sin ellos):

```bash
pip install -e ".[full]"     # cryptography (cifrado), Pillow (QR PNG), PyYAML, rich
```

| Extra | Para qué | Sin él |
|---|---|---|
| `cryptography` | cifrar el token en reposo y el canal LAN | token en `key.token` en claro con permisos 0600 (avisa) y LAN deshabilitada |
| `Pillow` | QR en PNG (`pairing/qr.png`) | QR ASCII en terminal (siempre funciona) |
| `PyYAML` | specs `.yaml` de menús/formularios | usar `.json` |
| `rich` | colores y tablas | salida ANSI simple |

### Binarios precompilados (Windows, Linux y macOS)

Cada release publica binarios autocontenidos (Python + extras incluidos) en
[Releases](https://github.com/elfrask/telegram-cli/releases/latest):

| Plataforma | Asset | Notas |
|---|---|---|
| Windows x64 | `tgc-vX.Y.Z-windows-x64.exe` | SmartScreen puede avisar (sin firmar) |
| Linux x64 | `tgc-vX.Y.Z-linux-x64` | `chmod +x` tras descargar |
| macOS Intel | `tgc-vX.Y.Z-macos-x64` | `chmod +x`; Gatekeeper puede pedir permiso |
| macOS Apple Silicon | `tgc-vX.Y.Z-macos-arm64` | `chmod +x`; Gatekeeper puede pedir permiso |

Descarga el binario y su `.sha256`, verifica el hash y ejecuta `tgc version`
(Windows: `tgc.exe version`). El resto de comandos es idéntico a la instalación
con `pip`.

Los binarios los construye PyInstaller en GitHub Actions (`scripts/build_exe.py`
+ `packaging/tgc.spec`) y **solo se publican con un tag `v*` o un dispatch manual
aprobado**, nunca por push a una rama: ver [`docs/RELEASES.md`](docs/RELEASES.md).

---

## Autenticación (en dos pasos, una sola vez)

`tgc` separa **el bot que envía** del **usuario que recibe**. Son dos archivos
distintos bajo `~/.tgc/` (configurable con `TGC_HOME`):

| Archivo | Qué guarda | Comando |
|---|---|---|
| `~/.tgc/key.token` | **token del bot** (texto plano 0600; opcionalmente cifrado) | `tgc set token` |
| `~/.tgc/secrets.json` | **sesión**: a qué cuenta/usuario llegan los mensajes (owner), bot, método y fecha | `tgc login` |

`secrets.json` **nunca** contiene el token: solo sus metadatos (fingerprint).

### Paso 1 — el bot

Habla con [@BotFather](https://t.me/BotFather), `/newbot`, y copia el token:

```bash
tgc set token                      # pide el token de forma oculta (getpass)
tgc set token 123456:ABC...        # o pásalo directamente
TGC_BOT_TOKEN=123456:ABC tgc set token   # o por entorno (CI/agentes)
```

Se valida con `getMe` y se guarda en `~/.tgc/key.token` (0600). Si quieres
cifrarlo en reposo con AES-256-GCM (requiere `cryptography`):

```bash
tgc set token --encrypt            # guarda un blob cifrado y avisa al resto del CLI
```

### Paso 2 — la cuenta destino (`tgc login`)

```bash
tgc login                          # deep link + QR + código; pulsa Start en el móvil
```

El CLI muestra un QR y un **código de un solo uso** (`Código de vinculación:
ABCD2345`), abre el chat del bot y espera a que envíes `/start ABCD2345` desde
**tu** cuenta. Esa cuenta queda guardada como `session.owner` en `secrets.json`:
es la única que puede interactuar con el agente y la que recibe todo. Caduca en
10 minutos, admite 5 intentos y **no se reutiliza**.

Vías alternativas de login:

```bash
tgc login --method code      # solo código en texto (terminales sin UTF-8)
tgc login --method qr        # QR + URL del deep link (sin teclear nada)
tgc login --method lan       # transferir la sesión desde otro equipo ya logueado
tgc login lan --serve        # (en la máquina origen) publica la sesión con un código
tgc login lan --join         # (en la máquina nueva) recibe token+sesión cifrados
```

> **Un solo uso de verdad**: un segundo `tgc login` sin `--force` falla con exit 9.
> `--force` guarda una copia en `~/.tgc/backups/<fecha>/` y vuelve a empezar.
> `tgc logout` borra la sesión pero **conserva** el token; `tgc logout --all`
> borra también `key.token`.
>
> **Atajo compatible**: `tgc link` = `set token` + `login` en un solo paso (útil
> para automatizar); `tgc link --token …` y `tgc unlink` siguen disponibles.

### Migración desde el layout v1.0 (anterior a la release pública)

Si ya tenías `~/.telegram-cli/link.json` (o un `link.json` dentro de un
`TGC_HOME`), la primera orden de `tgc` lo migra automáticamente a
`key.token` + `secrets.json`, preservando el cifrado y la sesión, y deja el
original como `link.json.migrated`. No hace falta hacer nada.

---

## Comandos

Todo comando admite `--json` (salida machine-readable estable) y `TGC_JSON=1`.
Los mensajes humanos van a stderr; stdout queda limpio para el agente.

| Comando | Qué hace |
|---|---|
| `tgc set token [--encrypt]` | Guarda el token del bot en `key.token` |
| `tgc login [--method code\|qr\|lan]` | Vincula la cuenta destino en `secrets.json` |
| `tgc logout [--all]` | Borra la sesión (conservando el token salvo `--all`) |
| `tgc link` | Atajo: set token + login en un paso |
| `tgc status`, `tgc doctor` | Estado y diagnóstico (sesión, archivos, permisos) |
| `tgc probe token`, `tgc probe session` | Prueba real del token (getMe) y de la sesión (envío al owner; `--no-send` lo omite) |
| `tgc display list` | Monitores detectados (índices/nombres para `--display`) |
| `tgc screenshot [--display N] [--offset x,y] [--size x,y] [--output nombre.png]` | Captura un monitor/región en `~/.tgc/captures` |
| `tgc serve`, `tgc stop`, `tgc logs` | Daemon (se autogestiona) |
| `tgc send TEXTO [--file …] [--photo …]` | Mensaje y/o adjuntos (rutas con variables: `--file '$captures/x.png'`) |
| `tgc ask TEXTO [--option …] [--next …]` | Preguntas y **espera** tus respuestas (varias en un comando; botones, texto libre o cancelar) |
| `tgc wait RID` / `tgc cancel RID` / `tgc pending` | Recuperar/cancelar preguntas |
| `tgc menu --file panel.yaml` | Menú encadenado con botones |
| `tgc form --file briefing.yaml` | Formulario multi-pregunta |
| `tgc notify done\|error\|info\|progress TEXTO` | Notificaciones con plantilla |
| `tgc inbox list\|get ID` | Archivos que tú le mandas al bot |
| `tgc history`, `tgc config`, `tgc commands` | Historial, ajustes, comandos del bot |
| `tgc capabilities --json` | Catálogo de comandos para agentes |
| `tgc skill --install DIR` | Instala el skill para tu agente |
| `tgc plug-install tunnel-dsh\|tunnel-opencode\|tunnel-pi` | Instala el plugin de túnel en tu agente de código |
| `tgc plug-list` | Lista los plugins de túnel instalados |
| `tgc tunnel [AGENTE] [SESIÓN]` | Adjunta al túnel abierto; `list/status/attach/stop` para gestionarlos |

---

## Modo túnel / remoto (watch) — ⚠️ experimental

> **Aviso:** el modo túnel está en **desarrollo temprano** y **no funciona en la
> mayoría de los casos**. Se recomienda usar el CLI (`tgc send`, `tgc ask`,
> `tgc notify`, `tgc menu`, `tgc form`, `tgc inbox`) en lugar del túnel. Lo que
> sigue se documenta para quien quiera probarlo o contribuir.

Convierte tu agente de código en algo que puedes **seguir y pilotar desde el móvil**:
el agente expone la sesión en curso y tú lees lo que hace (streaming del asistente,
herramientas, estado) y le escribes instrucciones normales desde Telegram.

### 1. Instala el plugin de tu agente (una vez)

```bash
tgc plug-install tunnel-dsh        # DeepSeek Harness
tgc plug-install tunnel-opencode   # opencode
tgc plug-install tunnel-pi         # pi coding agent
```

`tgc plug-install` copia el plugin a `~/.tgc/plugins/` (destinos exactos en
[docs/TUNNEL.md](docs/TUNNEL.md)); con `--dry-run` solo muestra qué haría, con
`--project .` lo instala en el proyecto y con `--register` intenta registrarlo en
el perfil de DSH. **En la app de escritorio de DeepSeek Harness** el perfil lo
gestiona la app: instala el paquete como bundle desde **Ajustes → Plugins**
(ruta `~/.tgc/plugins/tunnel-dsh`) o con la herramienta `plugin_manager`
(`install_bundle`); el plugin queda activo en caliente. `dsh plugin add` solo
añade la dependencia y no selecciona el bundle. Después recarga el agente
(opencode: recarga automática; pi: `/reload`).

### 2. Abre el túnel desde el agente

Dentro de la sesión del agente escribe:

```
/tgc-tunnel
```

El plugin arranca el puente, y en tu Telegram aparece:

```
🛰️ Túnel abierto · dsh · sesión 4ad477bc
Escribe aquí para hablar con el agente; /tgc-detach para cerrar.
```

A partir de ahí cada respuesta del agente se espeja (editándose en vivo), cada
herramienta se resume en una línea (`🔧 bash · npm test` → `✅ bash`), y lo que
tú escribas en Telegram llega al agente como un mensaje de usuario más.

### 3. Desde la terminal

```bash
tgc tunnel                     # lista los túneles abiertos
tgc tunnel dsh 4ad477bc        # adjunta: espeja eventos y te deja escribir prompts
tgc tunnel status              # estado y contadores
tgc tunnel stop                # cierra el túnel más reciente (el agente recibe detach)
```

Desde Telegram: `/tgc-status`, `/tgc-cancel` (aborta el trabajo en curso),
`/tgc-detach` (cierra el túnel), `/tgc-help`. Solo el owner puede ver/controlar
la sesión; el puente es efímero y local (stdio + sockets loopback). También puedes
mandar **fotos, vídeos, audio y documentos** (el plugin los inyecta en la sesión;
el daemon los guarda en `~/.tgc/inbox/`), y el agente puede mandarte archivos:
el túnel espeja las imágenes/archivos de los resultados de herramientas y, desde
el propio agente, `tgc send --file …` sigue funcionando.

Además, con el plugin de DSH actualizado puedes manejar el harness desde el
móvil: `/models` (lista y `/models N` cambia de modelo), `/sessions` (sesiones
vivas y cuál espeja el túnel), `/compact` (compacta la conversación), `/commands`
(comandos humanos registrados) y `/h <comando>` para cualquier otro comando del
harness (p. ej. `/h /goal`). El daemon muestra el «ejecutando…» y lo edita con el
resultado.

---

### Preguntar y esperar (lo importante)

Una pregunta suelta:

```bash
tgc ask "¿Despliego a producción?" \
  --option "si,Sí, adelante" \
  --option "no,Mejor no" \
  --timeout 900 --json
```

```json
{"ok":true,"status":"answered","request_id":"ab12cd34","value":"si","label":"Sí, adelante","elapsed":42.1}
```

**Varias preguntas en un solo comando** (como un agente normal): cada `--next`
añade una pregunta con sus propias opciones; si no respondes con un botón, **escribe
la respuesta** (siempre habilitado, `--no-free-text` para desactivarlo) y **cancela**
cuando quieras (botón ✖, `/cancel` o escribiendo `cancelar`):

```bash
tgc ask "¿Despliego a producción?" --option si --option no \
        --next "¿A qué entorno?" --option staging --option production \
        --next "¿Alguna nota para el equipo?" --timeout 900 --json
```

```json
{"ok":true,"status":"answered","request_id":"a1b2c3d4","total":3,
 "responses":[
   {"index":0,"question":"¿Despliego a producción?","status":"answered","value":"si","label":"si"},
   {"index":1,"question":"¿A qué entorno?","status":"answered","value":"production","label":"production"},
   {"index":2,"question":"¿Alguna nota para el equipo?","status":"answered","text":"avisa a soporte"}],
 "value":"si","label":"si"}
```

Cada pregunta se envía como mensaje propio con botones; al responderla se edita ese
mensaje (sin ensuciar el chat) y aparece la siguiente. `--timeout` es por pregunta
y `--total-timeout` acota la cadena entera. Si cancelas a mitad, el JSON devuelve
`status:"cancelled"`, `cancelled_at` y las respuestas ya dadas (exit 3).

Si el agente no puede quedarse esperando: `--no-wait` devuelve un `request_id` y
luego `tgc wait <id>` recupera la respuesta (sobrevive a reinicios del proceso).

### Menús encadenados

```yaml
# panel.yaml
name: deploy
start: main
nodes:
  main:
    text: "*¿Qué hacemos?*"
    options:
      - {label: "🚀 Desplegar", value: deploy}
      - {label: "📊 Estado", value: status}
    next: {deploy: confirm, status: info}
  confirm:
    text: "¿Seguro, a *producción*?"
    options: [{label: "✅ Sí", value: "yes"}, {label: "↩️ Volver", value: "no"}]
    next: {"yes": done, "no": main}
  info:   {text: "Todo en verde.", terminal: true}
  done:   {text: "✅ Lanzado. Te aviso al acabar.", terminal: true}
```

```bash
tgc menu --file panel.yaml --json
# {"ok":true,"status":"completed","path":["main","confirm","done"],"answers":{"main":"deploy","confirm":"yes"}}
```

Los botones editan **el mismo mensaje** (no ensucian el chat) y siempre hay
"Atrás"/"Cancelar". También puedes responder con el número de la opción.

### Formularios

```bash
tgc form --file briefing.yaml --json
# {"ok":true,"status":"completed","responses":{"proyecto":"mi-app","entorno":"staging", ...}}
```

Tipos de pregunta: `text`, `number`, `choice`, `confirm`, `multi` (varias
opciones), con `required`, `validate` (regex), `default`, `help` y resumen final
editable. Ver [`examples/`](examples/).

### Notificar el final de una tarea

```bash
tgc notify done "Backup completado" --details "archivos=1240 tamaño=3.4 GB" --duration 312
tgc notify error "Falló el deploy" --details etapa=migraciones
```

---

## Para agentes de IA

Instala el skill en tu agente:

```bash
tgc skill --print                          # verlo
tgc skill --install ~/.claude/skills/telegram-cli
```

El skill ([`telegram_cli/skill/SKILL.md`](telegram_cli/skill/SKILL.md)) enseña
cuándo avisar, cómo preguntar y esperar, cómo usar menús/formularios, el contrato
JSON y los exit codes. `tgc capabilities --json` da el catálogo completo en
tiempo de ejecución.

Contrato de salida estable: un objeto JSON por comando, exit codes fijos
(`0` ok, `2` uso, `3` timeout, `4` sin sesión/token, `5` daemon, `6` seguridad,
`7` Bot API, `9` conflicto). El token nunca aparece en salidas ni logs.

---

## Seguridad y privacidad

- **Solo tú**: el bot atiende únicamente al `user_id` de la sesión (chat privado;
  grupos desactivados por defecto).
- **Token en `key.token`** con permisos 0600; por defecto en claro (como
  `~/.ssh`/`~/.aws`) y opcionalmente **cifrado AES-256-GCM** con
  `tgc set token --encrypt`. `tgc doctor` avisa si está en claro.
- **`secrets.json` no contiene el token**, solo la sesión y su fingerprint.
- **Daemon solo en loopback**, autenticado con secreto de 32 bytes.
- **Códigos de vinculación** hasheados, TTL 10 min, 5 intentos, un solo uso.
- **LAN cifrada** (X25519 + HKDF + AES-GCM) y con aprobación explícita.
- Los mensajes van por Telegram (cifrado en tránsito TLS); el contenido queda en
  tu chat privado, no en servicios de terceros.

Detalle y modelo de amenaza: [`docs/LINKING.md`](docs/LINKING.md) y
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

---

## Cómo funciona

```
agente ──tgc subcomando──► IPC local ──► DAEMON (único poller) ──► Bot API ──► tu móvil
```

Un daemon mantiene una sola conexión `getUpdates` (Telegram solo permite una por
bot) y expone primitivas por IPC local; los comandos son clientes efímeros y
concurrentes, así que un `ask` puede esperar mientras el agente sigue enviando
mensajes. Estado en `~/.tgc/` (`TGC_HOME`): `key.token`, `secrets.json`,
`settings.json`, `state.json`, `history.jsonl`, `inbox/`, `logs/`, `backups/`.

---

## Tests

```bash
python -m pytest -q                 # 450 tests contra Bot API falsa (sin red): 446 passed, 4 skipped
python scripts/demo_offline.py      # demo general: set token → login → notify → ask → menú → form
python scripts/tunnel_demo.py       # demo del modo túnel: agente simulado + espejo + prompts
TGC_BOT_TOKEN=123:ABC python scripts/e2e_live.py   # prueba real opcional con tu móvil
```

La suite integra CLI + daemon + Bot API falsa en localhost: autenticación en dos
pasos y migración, vinculación one-time, seguridad de owner, envíos, archivos,
preguntas encadenadas (botones, texto libre, cancelar, timeout), menús,
formularios, capturas, inbox, reinicios, **modo túnel** (bridge NDJSON, espejo en
vivo, media desde Telegram, `/tgc-*` y comandos del harness) y **plug-install**;
los plugins se validan además con un harness Node (`tests/js/`). Evidencia en
[`docs/TEST_REPORT.md`](docs/TEST_REPORT.md).

---

## Documentación

- 🌐 Sitio oficial: [elfrask.github.io/telegram-cli-page](https://elfrask.github.io/telegram-cli-page/) — landing, instalación del CLI y de los plugins, prompts «pídeselo a tu agente» y guía del CLI.
- 🚀 [Notas de despliegue](https://elfrask.github.io/telegram-cli-page/deploy-notes/) — infraestructura, pipelines de CI/release y notas de la versión 1.0.0.
- [`PLAN.md`](PLAN.md) — plan de desarrollo, fases, riesgos y criterios.
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — diseño, IPC, fallos y túnel.
- [`docs/INTERFACES.md`](docs/INTERFACES.md) — contrato congelado entre módulos.
- [`docs/LINKING.md`](docs/LINKING.md) — autenticación, archivos y modelo de amenaza.
- [`docs/TUNNEL.md`](docs/TUNNEL.md) — modo túnel/watch: plugins y uso remoto.
- [`docs/INTERACTION.md`](docs/INTERACTION.md) — esquema de menús y formularios.
- [`docs/USAGE.md`](docs/USAGE.md) — guía de uso por casos.
- [`docs/TEST_REPORT.md`](docs/TEST_REPORT.md) — pruebas y resultados.
- [`docs/RELEASES.md`](docs/RELEASES.md) — pipeline de releases, EXE de Windows y controles (tags, environments, aprobaciones).
- [`AGENTS.md`](AGENTS.md) — para agentes que mantengan el repo.

## Licencia

MIT.
