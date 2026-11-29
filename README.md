# telegram-cli — convierte a tu agente en un bot de Telegram

`tgc` es un CLI en Python que le da a cualquier agente (Claude, Codex, scripts
autónomos, cron jobs, agentes propios) un canal **seguro, rápido y privado** para
hablar contigo desde Telegram:

- 📨 **Enviar mensajes, reportes, archivos, fotos y vídeos** con un comando.
- ✅ **Avisar de que ha terminado** una tarea (`tgc notify done …`).
- ❓ **Preguntar y esperar tu respuesta** con botones (`tgc ask …`), incluso
  durante horas, sin bloquear su propia terminal.
- 🧭 **Menús encadenados** con navegación, "Atrás" y "Cancelar" editando el mismo
  mensaje (`tgc menu --file panel.yaml`).
- 📋 **Formularios** de varias preguntas con opciones, validación y resumen
  (`tgc form --file briefing.yaml`).
- 📥 **Recibir tus archivos** en un inbox local (`tgc inbox`).
- 🔗 **Vinculación de un solo uso** por **token**, **QR**, **LAN/p2p en WiFi** o
  **código manual**, con el token cifrado en disco.

Sin dependencias obligatorias (solo Python ≥ 3.10 y stdlib), sin abrir puertos,
sin servidores propios: la Bot API de Telegram hace de puente con tu móvil.

```bash
tgc notify done "Migración completada" --details filas=1240 --duration 312
tgc ask "¿Despliego a producción?" --option si --option no --timeout 600
tgc send "Informe semanal" --file reporte.pdf --format markdown
```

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
| `cryptography` | token cifrado AES-256-GCM y canal LAN cifrado | token en base64 con permisos 0600 (avisa) y LAN deshabilitada |
| `Pillow` | QR en PNG (`pairing/qr.png`) | QR ASCII en terminal (siempre funciona) |
| `PyYAML` | specs `.yaml` de menús/formularios | usar `.json` |
| `rich` | colores y tablas | salida ANSI simple |

---

## Vinculación (una sola vez)

Necesitas un bot de Telegram: habla con [@BotFather](https://t.me/BotFather),
`/newbot`, y copia el token. Después elige **una** vía:

### 1) Token (terminal normal)

```bash
tgc link                      # pide el token sin mostrarlo
```

Valida el token, te muestra un **QR con el deep link**, lo abres en el móvil y
pulsas *Start*. Ese chat queda vinculado como único dueño (owner). Para siempre:
`~/.telegram-cli/link.json` guarda el token cifrado y el owner.

### 2) QR (terminal headless, sin pegar el token)

```bash
tgc link --method qr
```

El CLI sirve una página de **un solo uso en tu WiFi** y pinta un QR. Lo escaneas
con el móvil, pegas el token en la página (se transfiere a tu máquina), y luego
escaneas el deep link para confirmar el owner. Solo LAN, solo una vez, caduca en
10 minutos.

![QR de ejemplo generado por el encoder propio](docs/qr-demo.png)

> El QR lo genera `telegram_cli/qr.py` en Python puro (sin dependencias): se puede
> validar con cualquier móvil. La imagen de ejemplo es
> `https://t.me/tu_bot?start=DEMO2345`.

### 3) LAN / p2p en WiFi (ya tienes el bot vinculado en otra máquina)

```bash
# En la máquina que YA tiene el bot vinculado:
tgc link lan --serve           # muestra un código de un solo uso y espera

# En el agente/máquina nueva, misma WiFi:
tgc link lan --join            # descubre el host y pide el código
```

La transferencia va cifrada con **X25519 + HKDF-SHA256 + AES-GCM** (el código
hace de PSK) y requiere tu aprobación en la máquina origen. Al terminar, la
instancia origen suelta el bot (un bot = un solo poller, por diseño).

### 4) Código manual (sin QR, SSH raro)

```bash
tgc link --method code        # imprime un código de 8 caracteres
```

Escríbelo en el chat del bot (`/start CODIGO`). Caduca en 10 minutos, 5 intentos,
un solo uso.

> **Un solo uso de verdad**: un segundo `tgc link` sin `--force` falla con exit 9.
> `tgc unlink` borra la vinculación; para rotar el token de @BotFather re-vincula
> con `tgc link --token NUEVO --force` (guarda `link.bak` y conserva el flujo de
> confirmación del owner).

---

## Comandos

Todo comando admite `--json` (salida machine-readable estable) y `TGC_JSON=1`.
Los mensajes humanos van a stderr; stdout queda limpio para el agente.

| Comando | Qué hace |
|---|---|
| `tgc link [--method token\|qr\|lan\|code]` | Vincula el bot (una vez) |
| `tgc unlink`, `tgc status`, `tgc doctor` | Estado, desvinculación, diagnóstico |
| `tgc serve`, `tgc stop`, `tgc logs` | Daemon (se autogestiona) |
| `tgc send TEXTO [--file …] [--photo …]` | Mensaje y/o adjuntos |
| `tgc ask TEXTO [--option …] [--free-text]` | Pregunta y **espera** la respuesta |
| `tgc wait RID` / `tgc cancel RID` / `tgc pending` | Recuperar/cancelar preguntas |
| `tgc menu --file panel.yaml` | Menú encadenado con botones |
| `tgc form --file briefing.yaml` | Formulario multi-pregunta |
| `tgc notify done\|error\|info\|progress TEXTO` | Notificaciones con plantilla |
| `tgc inbox list\|get ID` | Archivos que tú le mandas al bot |
| `tgc history`, `tgc config`, `tgc commands` | Historial, ajustes, comandos del bot |
| `tgc capabilities --json` | Catálogo de comandos para agentes |
| `tgc skill --install DIR` | Instala el skill para tu agente |

### Preguntar y esperar (lo importante)

```bash
tgc ask "¿Despliego a producción?" \
  --option "si,Sí, adelante" \
  --option "no,Mejor no" \
  --free-text \
  --timeout 900 --json
```

```json
{"ok":true,"status":"answered","request_id":"ab12cd34","value":"si","label":"Sí, adelante","elapsed":42.1}
```

Si no respondes a tiempo: `{"status":"timeout"}` y exit code `3`. Si el agente
no puede quedarse esperando: `--no-wait` devuelve un `request_id` y luego
`tgc wait <id>` recupera la respuesta (sobrevive a reinicios del proceso).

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
    options: [{label: "✅ Sí", value: yes}, {label: "↩️ Volver", value: no}]
    next: {yes: done, no: main}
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
(`0` ok, `2` uso, `3` timeout, `4` sin vincular, `5` daemon, `6` seguridad,
`7` Bot API, `9` conflicto). El token nunca aparece en salidas ni logs.

---

## Seguridad y privacidad

- **Solo tú**: el bot atiende únicamente al `user_id` del owner (chat privado;
  grupos desactivados por defecto).
- **Token cifrado** en reposo (AES-256-GCM con clave local 0600) y **redactado**
  en logs, historial y errores.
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
mensajes. Estado en `~/.telegram-cli/` (`TGC_HOME`): `link.json`,
`settings.json`, `state.json`, `history.jsonl`, `inbox/`, `logs/`.

---

## Tests

```bash
python -m pytest -q                 # suite completa contra una Bot API falsa (sin red)
python scripts/demo_offline.py      # demo reproducible: link → notify → ask → menú → form
TGC_BOT_TOKEN=123:ABC python scripts/e2e_live.py   # prueba real opcional con tu móvil
```

La suite integra CLI + daemon + Bot API falsa en localhost: vinculación one-time,
seguridad de owner, envíos, archivos, preguntas (callback, texto, timeout),
menús, formularios, inbox y reinicios. Evidencia en
[`docs/TEST_REPORT.md`](docs/TEST_REPORT.md).

---

## Documentación

- [`PLAN.md`](PLAN.md) — plan de desarrollo, fases, riesgos y criterios.
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — diseño, IPC, fallos.
- [`docs/LINKING.md`](docs/LINKING.md) — las 4 vías de vinculación y su modelo de amenaza.
- [`docs/INTERACTION.md`](docs/INTERACTION.md) — esquema de menús y formularios.
- [`docs/USAGE.md`](docs/USAGE.md) — guía de uso por casos.
- [`docs/TEST_REPORT.md`](docs/TEST_REPORT.md) — pruebas y resultados.
- [`AGENTS.md`](AGENTS.md) — para agentes que mantengan el repo.

## Licencia

MIT.
