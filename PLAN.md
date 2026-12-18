# Plan de desarrollo — `telegram-cli` (v1.3)

> **Qué es**: un CLI en Python (`tgc`) que convierte a un agente de IA en un bot de
> Telegram capaz de hablar contigo de forma **segura, rápida y privada**: enviar
> reportes, mensajes, archivos, fotos y vídeos; avisar de que ha terminado una
> tarea; preguntar y **esperar tu respuesta**; construir **menús encadenados** y
> **formularios** de varias preguntas con opciones; recibir tus archivos; y,
> opcionalmente, publicar una **mini app** para desplegar formularios web.
>
> **Filosofía**: cero dependencias obligatorias (stdlib), un solo binario/servicio
> local, vinculación **de un solo uso**, y una superficie `--json` estable que
> cualquier agente puede consumir sin adivinar.

---

## 1. Problema y oportunidad

Los agentes (Claude, Codex, asistentes propios, scripts autónomos) ejecutan tareas
largas en terminales, servidores o máquinas headless. Hoy no tienen un canal
**humano** para:

| Necesidad | Situación actual | Con `tgc` |
|---|---|---|
| Avisar de que ha terminado | Te das cuenta al volver a la terminal | Notificación push inmediata en el móvil |
| Preguntar antes de decidir | Bloqueado esperando a que mires | Pregunta con botones y espera la respuesta real |
| Enviar un reporte/archivo/log | Copiar y pegar por correo/chat web | `tgc send --file reporte.pdf` |
| Recibir un archivo tuyo | No hay canal inverso | Inbox con descarga automática |
| Flujos guiados de decisión | Menús ad-hoc o texto plano | Menú encadenado con navegación edición en el mismo mensaje |
| Privacidad | Pegar salidas del agente en chats de terceros | Bot propio, sólo tu `user_id` autorizado, token cifrado |

Telegram es el canal elegido porque: tiene Bot API gratuita y madura, app móvil
con notificaciones reales, inline keyboards (botones), envío de archivos hasta
50 MB (2 GB con Bot API local), y funciona en cualquier red sin abrir puertos.

**No objetivos de la v1.0**: multiinquilino/SaaS, grupos públicos, webhooks
remotos, transcripción de voz, LLM embebido, ejecución de shell desde Telegram.

---

## 2. Personas y casos de uso

1. **Agente autónomo en la terminal del usuario** → avisa al acabar, pregunta
   antes de una acción destructiva, envía el diff/reporte.
2. **Agente en un servidor/VM headless (sin teclado ni pantalla)** → se vincula
   por QR/LAN desde el móvil y reporta a través de Telegram.
3. **Múltiples agentes/scripts** en la misma máquina → todos usan el mismo daemon
   y el mismo bot (cola serializada, sin conflictos de polling).
4. **Humano que quiere un panel de decisiones** → menús encadenados y
   formularios enviados por el agente, con navegación "Atrás"/"Cancelar".

Casos canónicos que el producto debe resolver en menos de una línea de shell:

```bash
tgc notify done "Migración completada" --details filas=1240 --duration 312
tgc ask "¿Despliego a producción?" --option si --option no --timeout 600
tgc send "Informe semanal" --file reporte.pdf --format markdown
tgc menu --file deploy.yaml --json
tgc form --file briefing.yaml --json
tgc setup-app                      # mini app opcional: enlace + código
tgc webform --json-input form.json --json
```

---

## 3. Arquitectura

```
┌─────────────────────┐        IPC local (NDJSON/TCP 127.0.0.1)
│ Agente / script     │  ──────────────────────────────────────────┐
│  `tgc send|ask|...` │  subcomando CLI (efímero)                  │
└─────────────────────┘                                            ▼
                                                     ┌──────────────────────────┐
                                                     │  DAEMON  `tgc serve`     │
   ┌───────────────┐   HTTP(S) Bot API              │  · único getUpdates      │
   │ api.telegram  │◄──────────────────────────────►│  · cola de envío         │
   │ .org / local  │                                │  · registro de asks      │
   └───────────────┘                                │  · inbox y descargas     │
          ▲                                         │  · historial redactado   │
          │ notificaciones / botones                └──────────────────────────┘
   ┌──────┴──────┐                                            ▲
   │ Móvil owner │  inline keyboards, respuestas, archivos     │
   └─────────────┘                                            │
                                                     ┌────────┴─────────┐
                                                     │ state.json, link │
                                                     │ settings, key    │
                                                     └──────────────────┘
```

**Por qué un daemon**: Telegram permite **una sola** conexión `getUpdates` por
bot. Si cada comando hiciera polling, dos comandos concurrentes (`ask` + `send`)
provocarían `409 Conflict` y respuestas perdidas. El daemon centraliza el polling
y expone primitivas por IPC; los comandos son clientes efímeros y concurrentes.

**Por qué IPC TCP en loopback** (y no sockets Unix): funciona igual en Windows,
macOS y Linux; autenticado con un secreto de 32 B y bind sólo a `127.0.0.1`.

### Capas

| Capa | Módulos | Responsabilidad |
|---|---|---|
| Modelo | `protocol.py` | Dataclasses, límites, exit codes, nombres de ops/eventos |
| Persistencia | `config.py`, `crypto.py`, `history.py` | `~/.telegram-cli`, escrituras atómicas, cifrado del token, historial redactado |
| Red Telegram | `api.py` | Bot API stdlib: multipart, long-poll, reintentos 429/5xx |
| Transporte | `transport.py` | IPC NDJSON, auth, suscripciones, arranque/parada del daemon |
| Orquestación | `daemon.py` | Polling, ruteo, asks, inbox, seguridad, señales |
| Interacción | `menus.py`, `formats.py` | Menús/formularios lado CLI, markdown/HTML, plantillas |
| Vinculación | `linker.py`, `qr.py`, `lanpair.py` | token / QR / LAN-p2p / código, one-time |
| Superficie | `cli.py` | Comandos, `--json`, exit codes, capabilities, skill |

---

## 4. Superficie de comandos (contrato estable)

Todo comando acepta `--json` (o `TGC_JSON=1`) y devuelve **un** objeto JSON en
stdout; los mensajes humanos van a stderr. Exit codes estables:

| Código | Significado |
|---|---|
| 0 | OK |
| 1 | Error genérico |
| 2 | Uso/argumentos inválidos |
| 3 | Pregunta/menú sin respuesta (timeout) |
| 4 | No vinculado |
| 5 | Daemon no disponible / error IPC |
| 6 | Denegado por seguridad (no es el owner) |
| 7 | Error de la Bot API |
| 8 | QR no representable |
| 9 | Conflicto (ya vinculado, etc.) |

```
tgc link [--method token|qr|lan|code] [--token T] [--force] [--no-qr]
tgc link lan --serve | --join [--code X] [--peer IP:PORT]
tgc unlink [--keep-token] [--yes]
tgc status | doctor
tgc serve | stop | logs
tgc send TEXTO [--file P ...] [--photo P] [--video P] [--document P] [--caption C]
tgc ask TEXTO [--option VAL[,LABEL]]... [--free-text] [--multi] [--timeout S] [--no-wait]
tgc wait RID | tgc cancel RID | tgc pending
tgc menu [--file SPEC|--inline JSON] [--start NODE]
tgc form [--file SPEC|--inline JSON]
tgc setup-app [--host IP] [--port N] [--dns-provider auto|sslip.io|nip.io|none]
              [--public-host HOST] [--https [--acme-email EMAIL]]
              [--tls-cert CERT --tls-key KEY] [--scheme http|https]
              [--force] [--wait] [--timeout S]
tgc webform [--id ID] [--json-input JSON|ARCHIVO|-] [--uses N]
            [--field JSON|id:type:label]... [--markdown T]... [--image P]...
            [--audio P]... [--asset P]... [--cancel]
tgc notify done|error|info|progress TEXTO [--title T] [--details K=V] [--file P]
tgc inbox list|get ID
tgc history [--limit N]
tgc config show|get|set
tgc commands
tgc capabilities --json
tgc skill [--print|--install DIR]
```

Salidas JSON principales (esquema v1): `LinkResult`, `AskResult`, `MenuResult`,
`FormResult`, `SendResult`, `DaemonStatus`, `Capabilities`, `Error`.

---

## 5. Vinculación: 4 vías, una sola vez

| Vía | Cuándo usarla | Cómo funciona | Seguridad |
|---|---|---|---|
| `token` | Tienes terminal y teclado | Pegas el token de @BotFather (oculto). `getMe` lo valida; el CLI muestra deep link + QR; pulsas *Start* y el chat se vincula al owner. | Token cifrado en reposo (AES-256-GCM); jamás en logs; código de un solo uso |
| `qr` | Terminal headless o incómoda para pegar el token | El CLI sirve una página de un solo uso en la WiFi local; escaneas el QR con el móvil, pegas el token allí y se transfiere; luego escaneas el deep link para confirmar el owner | URL con secreto de 256 bits, un solo POST, TTL 10 min, bind a la LAN; sin salir a Internet |
| `lan` (p2p) | Ya tienes el bot vinculado en otra máquina/agente de la misma WiFi | `tgc link lan --serve` publica por UDP broadcast; `tgc link lan --join` descubre, pide el código de un solo uso y recibe el token por un canal **X25519 + HKDF-SHA256 + AES-GCM** (aprobación explícita en el host) | ECDH efímero + código como PSK; nunca en claro; sin `cryptography` se rechaza |
| `code` (manual) | Sin QR posible (terminal sin UTF-8, SSH raro) | El CLI imprime un código de 8 caracteres y el enlace `t.me`; lo escribes en el chat | Código hasheado, TTL 10 min, máx. 5 intentos, un solo uso |

**Regla de un solo uso**: `link.json` sólo puede contener un `owner` activo. Un
segundo intento sin `--force` falla con exit 9; `--force` guarda `link.bak` antes
de re-vincular; `unlink` borra owner+token (o sólo owner con `--keep-token`).

**Modelo de amenaza** (resumen): el adversario relevante es otro proceso/usuario
local o un vecino de WiFi. Mitigaciones: token cifrado y `000600`; daemon sólo en
loopback con secreto; sólo el `user_id` del owner es atendido; códigos hasheados,
TTL e intentos limitados; historial redactado; jamás se imprime el token. Fuera
de alcance: malware con acceso a tu sesión de usuario (puede leer la clave local),
compromiso del servidor de Telegram, teléfono perdido (revoca con @BotFather).

---

## 6. Preguntas, menús y formularios (la parte "agente")

- **`ask`**: mensaje + botones inline. Espera bloqueando hasta respuesta/timeout.
  Soporta `--free-text` (respuesta por reply), `--multi` (varias opciones),
  `--no-wait` (devuelve `request_id`, recuperable con `tgc wait`). El agente recibe
  un JSON con `status`, `value`, `label`, `text`, `elapsed`.
- **`menu`**: grafo de nodos declarado en YAML/JSON. Al navegar se **edita el mismo
  mensaje** (no ensucia el chat), con "Atrás"/"Cancelar", `next` encadenado,
  acciones (`send_file`, `send_text`) y nodos terminales.
- **`form`**: preguntas secuenciales tipadas (`text|number|choice|confirm|multi`),
  validación por regex, obligatoriedad, valores por defecto, resumen final
  editable y navegación atrás. Devuelve `responses` por `id` de pregunta.
- **`notify`**: plantillas por tipo (`done/error/info/progress`) con duración,
  detalles clave-valor y adjuntos; el `notify done` es el "he terminado" por
  defecto.
- **Inbox**: lo que tú envías al bot (documentos, fotos, vídeos) se descarga a
  `~/.telegram-cli/inbox/<fecha>/` y se indexa; el agente lo consulta con
  `tgc inbox list|get`.

---

## 7. Fases de desarrollo y criterios de aceptación

El trabajo se organizó en 6 fases con dueños de archivo disjuntos (5
desarrolladores en paralelo + Lead). Estado final al cierre de la entrega:
**ver §10**.

| Fase | Entregable | Criterio de aceptación (verificado) |
|---|---|---|
| **F0 — Núcleo** | `protocol`, `config`, `crypto`, `api`, `history`, `transport` | Import sin efectos; token cifrado en disco (no aparece en `link.json` en claro); multipart correcto contra Bot API falsa; IPC autenticado rechaza secretos inválidos |
| **F1 — Daemon** | `daemon` | Un solo poller; envíos concurrentes serializados; asks resueltos por callback y por reply; timeout/cancel; offset persistido sin duplicados; 409 gestionado; inbox descarga; SIGINT limpia |
| **F2 — Preguntas y envíos** | `ask`, `send`, `notify`, primitivas de `cli` | `tgc send` (texto, markdown, archivo, foto, vídeo) llega a la Bot API; `ask` con opciones y free-text devuelve JSON correcto y exit 0/3 |
| **F3 — Menús y formularios** | `menus`, `formats` | Menú encadenado de 3+ nodos con back/cancel editando el mismo mensaje; formulario con validación y resumen; plantillas es/en |
| **F4 — Vinculación** | `linker`, `qr`, `lanpair` | 4 vías probadas; QR válido (decodificador independiente + escaneo manual); one-time/force/unlink/rotate; LAN cifrada host↔join en loopback |
| **F5 — Superficie agente** | `cli`, `SKILL.md` | `--json` estable; exit codes; `capabilities --json`; skill con recetas que funcionan sin editar |
| **F6 — QA y demo** | `tests`, `demo_offline`, `e2e_live` | Suite E2E verde contra Bot API falsa; demo reproducible; reporte con evidencia real |

**Definition of Done de la v1.0**: `python -m pytest` verde; demo offline que
muestra vinculación→notify→ask→menú→form→archivo; `README`, `PLAN`, `USAGE`,
`LINKING`, `INTERACTION`, `TEST_REPORT`; skill listo para agentes; sin secretos en
el repo; commit inicial en `master`.

---

## 8. Estrategia de pruebas

```
        ▲  E2E real (opcional, `scripts/e2e_live.py` con tu bot)
       ╱ ╲   ── 1 bot de verdad, verificación manual del QR con el móvil
      ╱───╲  Integración: CLI (subproceso) + daemon + Bot API FALSA en local
     ╱─────╲  ── flujos completos: link, send, ask, menú, form, inbox, reinicio
    ╱───────╲ Unitarios: protocol, config, crypto, formats, qr, menus, lanpair
   ╱─────────╲ ── rápidos, sin red, sin disco real del usuario
```

- **Bot API falsa** (`tests/fake_bot_api.py`): servidor stdlib que implementa los
  métodos usados, `getUpdates` con offset/long-poll, multipart, descargas y
  **inyección de errores** (429/409/5xx). Permite probar flujos completos sin
  token ni móvil, de forma determinista.
- **Aislamiento**: cada test usa `TGC_HOME` temporal y `TGC_API_BASE` al fake;
  jamás toca el `~/.telegram-cli` real.
- **QR**: se valida con un decodificador independiente en tests (estructura,
  formato, ECC, payload) y, como prueba final humana, escaneándolo con el móvil.
- **Demo** reproducible para humanos (`scripts/demo_offline.py`) con transcripción.
- **E2E real** opcional con `TGC_BOT_TOKEN` para la aceptación final del usuario.

---

## 9. Riesgos y mitigaciones

| Riesgo | Impacto | Mitigación |
|---|---|---|
| `getUpdates` único por bot → 409 si dos procesos | Pérdida de mensajes | Daemon único + lock de instancia + mensaje de error claro + `link lan` transfiere la titularidad |
| Token filtrado en logs/salida | Secuestro del bot | Cifrado en reposo, `crypto.redact` en todo log/JSON, tests que buscan el token en artefactos |
| Consola Windows cp1252 | Crash con emojis/QR | Escritura UTF-8 tolerante + QR ASCII de reserva |
| Sin `cryptography`/Pillow/PyYAML | Menos seguridad/QR PNG/specs YAML | Degradación explícita y avisada; JSON siempre disponible; QR ASCII siempre |
| Bot API limita 50 MB (2 GB local) | Archivos grandes fallan | Detección previa + mensaje claro + soporte `api_base` de Bot API local |
| Móvil pierde la respuesta / cierra la app | Pregunta colgada | Timeout configurable, `tgc pending`, `tgc cancel`, `/cancel` desde el chat |
| Reinicio del proceso | Respuestas duplicadas/perdidas | `update_id` persistido, cola de respuestas de `ask_start` en `state.json` |
| Dependencia de una red | Vinculación/uso offline | Funciona en LAN; pruebas 100 % offline con Bot API falsa |
| Cambio de contrato entre módulos | Integración rota | `protocol.py` + `docs/INTERFACES.md` congelados; Lead integra y revisa |

---

## 10. Roadmap posterior

### v1.1 — Autenticación en dos pasos (implementada en esta entrega)

Petición explícita del usuario: separar **el bot** de **la cuenta que recibe** y
guardarlos en archivos distintos.

- `tgc set token [--encrypt] [--api-base URL]` → escribe `~/.tgc/key.token`
  (token del bot; texto plano 0600 por defecto, AES-256-GCM opcional). Valida con
  `getMe` salvo `--no-verify`.
- `tgc login [--method code|qr|lan] [--force]` → fija la **cuenta destino**
  (owner) en `~/.tgc/secrets.json` (`session.owner` + `session.bot` +
  `token_fingerprint`). Nunca guarda el token. Pairing one-time de 8 caracteres
  con TTL 10 min e intentos limitados; `--force` guarda backup en `backups/<ts>/`.
- `tgc logout [--all]` → borra la sesión (conservando el token); `--all` borra
  también `key.token`.
- `tgc link`/`unlink` quedan como atajos compatibles.
- Home por defecto `~/.tgc`; migración automática del layout v1.0 (`link.json`)
  conservando token cifrado/sesión y dejando `link.json.migrated`.
- `status`/`doctor` exponen `logged_in`, `session`, `paths` y avisan si el token
  está en claro.

### v1.2 — Preguntas encadenadas (implementada en esta entrega)

Petición explícita del usuario: un agente casi nunca hace una sola pregunta; debe
poder **encadenar varias en un solo comando**, cada una con sus opciones, y
**siempre** dejar la puerta abierta a responder escribiendo o cancelar.

- `tgc ask "Q1" --option a --option b --next "Q2" --option c --next "Q3"`
  recorre la cadena en una única operación del daemon (sin carreras ni preguntas
  perdidas entre comandos).
- Cada pregunta: mensaje propio con botones + "✍️ Otra respuesta" + "✖ Cancelar";
  **texto libre habilitado por defecto** (`--no-free-text` lo desactiva), botón
  de cancelar siempre salvo `--no-cancel`, y `cancelar`/`cancel`/`/cancel` desde
  el chat. En `--multi`, "✅ Listo" cierra la selección.
- Al responderse, el mensaje de esa pregunta se edita (sin teclado) y aparece la
  siguiente. `--timeout` por pregunta, `--total-timeout` para la cadena.
- Resultado JSON con `responses[]` (una por pregunta) y campos de compatibilidad
  con la primera; `cancelled_at` y respuestas parciales si se cancela.
- Exit codes: 0 todas respondidas; 3 cancelada/timeout; 1 error; 4 sin sesión.

- **v1.4**: Bot API local (2 GB), `progress` editable con barra en el mismo
  mensaje, `tgc notify --progress-id`, plantillas personalizables por proyecto,
  `--quiet-hours`, comandos propios declarados por el agente (`tgc commands`).
- **v1.5**: múltiples sesiones/owners autorizados, grupos con menciones, reenvío
  de archivos grandes por trozos, cifrado E2E opcional de adjuntos.
- **v2.0**: modo webhook (servidor público TLS), transporte multiplataforma P2P
  (sin depender de LAN), panel TUI, integración como *tool* MCP/nativa para
  frameworks de agentes.

### Mini app y formularios web (tercer paso opcional)

Petición explícita del usuario: sumar una **mini app local** que el agente pueda
usar para desplegar formularios e interfaces web más ricas.

- `tgc setup-app` lee la IPv6 pública **estable** de la máquina, arma un enlace con
  `sslip.io`/`nip.io`, levanta el servidor web dentro del daemon y muestra un
  código de 4 dígitos. El owner ingresa el código en `/`; al verificarse,
  `~/.tgc/miniapp.json` queda `available: true`. `tgc status --json` expone
  `app` (available, usable, url, server_running, forms_count).
- `tgc webform` crea/reutiliza formularios HTML en `/form/<id>` a partir de JSON
  (`--json-input`) o flags; envía al chat el enlace con botón de URL y, si es
  HTTPS, botón `web_app`. Soporta campos de texto, números, selectores,
  multiselectores, archivos, imágenes, audio, video, cámara, movimiento,
  ubicación, firma y contenido markdown/imágenes/audio.
- Estados por formulario en `~/.tgc/form/<id>/`: `json-form`, `manifest.json`,
  `state.json` (usos, available, cancelled), `responses/`, `assets/` y token
  privado para `/responses/*`. `--id` reabre un formulario cancelado/agotado y
  conserva las respuestas; `submission_id` hace idempotente el envío y el
  navegador reconecta con borrador local y polling de `state.json`.
- `tgc setup-app --https` obtiene/renueva un certificado Let's Encrypt por ACME
  HTTP-01 (puerto 80) y habilita URLs HTTPS para BotFather y el botón `web_app`;
  también sirve para captura en vivo de cámara/micrófono y geolocalización. Se
  puede usar un certificado propio con `--tls-cert`/`--tls-key`. HTTP sigue
  siendo válido para formularios con carga de archivos.
- Después de registrar la URL en BotFather, tgc no recibe aviso (BotFather no
  expone API para eso). Al abrir la Mini App desde Telegram, el `initData`
  firmado se valida en `POST /api/telegram-init` (HMAC-SHA-256 con el token del
  bot, owner y `auth_date` reciente) y la app se marca `available: true` sola.
  El código de 4 dígitos queda como respaldo para navegadores; si el daemon se
  reinicia, el servidor web se reabre configurado aunque esté pendiente.

---

## 11. Estado de la entrega y evidencia

_(Cerrado por el Lead con datos reales; evidencia completa en
[`docs/TEST_REPORT.md`](docs/TEST_REPORT.md).)_

**Estado: entrega verificada en este entorno (Windows, Python 3.13).**

| Comprobación | Resultado |
|---|---|
| Suite completa (unitaria + E2E con Bot API falsa) | **verde, 0 fallos** (corridas completas) |
| Demo reproducible (`python scripts/demo_offline.py`) | **PASS 7/7**: autenticación en dos pasos → notify → **ask encadenado** → menú → formulario → archivo → inbox |
| `tgc ask` encadenado (v1.2) | PASS: 3 preguntas botón/texto/botón con `responses[]`, cancelar por botón y por texto conservando respuestas, "Otra respuesta", `--no-free-text`, multi, timeout por pregunta/`--total-timeout`, `--no-wait`+`wait` |
| Autenticación en dos pasos (`set token` + `login`) | PASS: `key.token` 0600 (plano o `--encrypt` AES-GCM), `secrets.json` con owner/bot **sin token**, `--force` con backup, `logout`/`logout --all`, `login` ya logueado → exit 9, sin token → exit 4, token inválido → exit 7 |
| Migración v1.0 → v1.1 | PASS: `link.json` → `key.token`+`secrets.json` + `link.json.migrated`, idempotente, cifrado preservado |
| Vinculación por código/QR/LAN (ahora login) | PASS: código one-time, QR del deep link, LAN p2p serve/join loopback (X25519+AES-GCM) |
| QR propio vs decodificador independiente + 73 referencias externas | 1788 comprobaciones, 0 fallos |
| `--json` + exit codes + `capabilities` + `skill` | PASS (`version` 1.3.0) |
| Capturas (`tgc screenshot`) | PASS: GDI/PNG sin dependencias, variables `$captures` en `--file`, E2E con Bot API falsa |
| Consola Windows cp1252 sin `PYTHONIOENCODING`; stdin DEVNULL sin TTY | Sin crashes; `set token` sin token → exit 2 en <1 s (bug de `getpass` corregido) |
| Token en claro en los archivos del home | **No** con `--encrypt` (test explícito); por defecto plano 0600 y `doctor` avisa |
| Prueba real contra `api.telegram.org` | Opcional (`scripts/e2e_live.py`); no ejecutada aquí por no haber token, sin red externa en la suite |

Módulos: `protocol`, `config`, `crypto`, `api`, `history`, `transport`,
`daemon`, `qr`, `lanpair`, `linker`, `formats`, `menus`, `cli`, `screenshot`.
Sin dependencias obligatorias fuera de stdlib.

Riesgos residuales conocidos: token en claro por defecto (recomendado `--encrypt`;
un backup de `key.token` copia el token tal cual), página LAN del método QR en
HTTP (mitigada y documentada), descubrimiento LAN dependiente de UDP broadcast
(fallback `--peer`), inbox síncrono en el hilo de polling, un único poller por bot
(409), sin prueba real de Telegram en este entorno (hay script para hacerla con
token propio). Bugs abiertos de baja severidad: carrera `denied`/`protocol` en
lanpair y `menus` con spec de tipo inválido. `ask` encadenado:
máximo 25 preguntas y 12 opciones por pregunta; `--no-cancel` solo oculta el botón
(texto `cancelar`/`/cancel` siguen cancelando); sin `--total-timeout` una cadena
puede durar N×`--timeout`; si el CLI se desconecta se cancela la cadena (las de
`--no-wait` siguen para `tgc wait`).
