# INTERFACES — contrato congelado de `telegram_cli`

> Este documento es la **única fuente de verdad** de las interfaces entre módulos.
> El Lead los fija antes de repartir trabajo. Si un módulo necesita cambiar una
> firma, se avisa al Lead; no se cambia por iniciativa propia.
> Modelos de datos: `telegram_cli/protocol.py` (NO se redefinen en otros módulos).

## 0. Reglas del proyecto

- **Python 3.10+**, **solo stdlib en runtime**. Dependencias opcionales se importan
  dentro de `try/except` y degradan con elegancia:
  - `cryptography` → cifrado real del token y del canal LAN (si falta: token en
    base64 con permisos 0600 + aviso; LAN pairing se rechaza por seguridad).
  - `Pillow` → QR en PNG (si falta: QR ASCII en terminal, que siempre funciona).
  - `PyYAML` → specs de menús/formularios `.yaml` (si falta: `.json`).
  - `rich`/`colorama` → salida bonita (opcional; nunca requerido).
- **Código e identificadores en inglés.** Mensajes al usuario, ayuda del CLI y
  documentación en **español** (con `settings.ui.locale = "es" | "en"`).
- **Nunca** se escribe el token en logs, historial, stdout JSON ni excepciones.
  Todo texto que se loguea pasa por `crypto.redact()`.
- Windows es objetivo de primera clase: consola **cp1252** por defecto. Toda
  salida a stdout/stderr se hace con `cli._write()`/`formats.safe_print()` que
  codifica con `errors="replace"` y nunca lanza `UnicodeEncodeError`. Para QR,
  `qr.pick_charset()` decide `unicode` vs `ascii`.
- Nada de red en tests: la Bot API se sustituye por `tests/fake_bot_api.py` vía
  `TGC_API_BASE`. Los tests NO deben tocar el `~/.tgc` ni el `~/.telegram-cli`
  reales: `TGC_HOME` apunta a un tmp.
- Todo módulo importable sin efectos colaterales (sin sockets/archivos al importar).

## 1. `telegram_cli/config.py` (owner: core)

**Almacenamiento v1.1 (petición del usuario):** el home por defecto pasa a
`~/.tgc` y las credenciales se separan en dos archivos:

* `~/.tgc/key.token` → **token del bot** (lo escribe `tgc set token`).
* `~/.tgc/secrets.json` → **sesión/cuenta de destino** (la escribe `tgc login`;
  es la cuenta a la que llegarán los mensajes). **Nunca** contiene el token.

```python
class ConfigError(Exception): ...

ENV_LEGACY_HOME = "TGC_LEGACY_HOME"  # origen de migración; default ~/.telegram-cli

class Paths:
    def __init__(self, home: str | os.PathLike[str] | None = None): ...
    # atributos (Path): root, token_file (key.token), secrets_file (secrets.json),
    # settings_file, state_file, key_file (clave AES), history_file, inbox_dir,
    # logs_dir, runtime_dir, pairing_dir, lock_file, daemon_info_file, log_file,
    # legacy_link_file (root/link.json), backups_dir (root/backups),
    # captures_dir (root/captures)
    def ensure(self) -> None: ...              # crea dirs (0700 POSIX) idempotente
    def resolve(self, *parts: str) -> Path: ...

def resolve_home(home=None) -> Path            # --home > TGC_HOME > ~/.tgc
def expand_variables(value, paths) -> str      # $captures/$inbox/$home/$logs/...; $$ -> $
def resolve_user_path(value, paths) -> Path    # expand_variables + ~ (relativo al cwd)
def load_link(paths: Paths) -> LinkInfo        # migra legacy; compone token + sesión
def save_link(paths: Paths, link: LinkInfo) -> None   # escribe key.token + secrets.json
def load_token(paths: Paths) -> str | None     # token en claro (descifra si hace falta)
def save_token(paths: Paths, token: str, *, encrypt: bool | None = None,
               api_base: str | None = None) -> dict
        # {"path", "encrypted", "fingerprint", "bytes"} — NO valida en red
def delete_token(paths: Paths) -> bool
def token_fingerprint(token: str) -> str       # "sha256:" + hex[:16]
def load_secrets(paths: Paths) -> dict         # tolerante: corrupto -> {}
def save_secrets(paths: Paths, data: Mapping[str, Any]) -> None
def session_summary(paths: Paths) -> dict
        # {logged_in, bot{...}, owner{...}, method, logged_in_at, api_base,
        #  token_present, token_encrypted, token_file, secrets_file, home}
def migrate_legacy(paths: Paths) -> bool       # idempotente; deja link.json.migrated
def backup_credentials(paths: Paths) -> Path   # backups/<UTC ts>/{key.token,secrets.json}
```

Formato y reglas:

* `key.token`: **texto plano con permisos 0600** por defecto (mismo modelo que
  `~/.ssh` o `~/.aws/credentials`); si el contenido empieza por `{` se interpreta
  como blob cifrado `{"v":1,"alg":"aes-256-gcm","nonce":...,"data":...}` generado
  por `crypto.encrypt_secret`. `save_token(encrypt=None)` conserva el modo actual,
  `True/False` lo fuerza. `tgc doctor` avisa si está en claro (sugiere `--encrypt`).
* `secrets.json` (0600): sesión + pairing en curso, **sin token**:
```json
{"version": 1, "api_base": "https://api.telegram.org",
 "session": {"created_at": 1764, "logged_in_at": 1764,
             "method": "token|code|qr|lan",
             "bot": {"id": 123, "username": "bot", "name": "Bot"},
             "owner": {"user_id": 42, "chat_id": 42, "username": "yo", "first_name": "Yo"},
             "token_fingerprint": "sha256:0123456789ab", "token_encrypted": false},
 "pairing": {"method": "code", "code_hash": "...", "created_at": 0, "expires_at": 0,
             "attempts": 0, "consumed": false}}
```
  `session`/`pairing` son `null` si no existen. `session.owner` es la cuenta que
  recibe los mensajes; `session.bot` describe el bot que los envía.
* `load_link` compone un `LinkInfo` (vista interna compatible: `token_enc` +
  `owner` + `pairing`) a partir de ambos archivos; si faltan y existe el layout
  viejo (`link.json` en el root o en `~/.telegram-cli`/`TGC_LEGACY_HOME`), migra
  automáticamente y renombra el original a `link.json.migrated`.
* Import de `crypto` **perezoso dentro de las funciones** (config ↔ crypto tiene
  ciclo si se hace a nivel de módulo).

Resto del estado bajo `Paths.root`:

| archivo | contenido |
|---|---|
| `key.token` | token del bot (texto plano 0600 o blob cifrado) |
| `secrets.json` | sesión (owner+bot), pairing en curso y `api_base`; nunca el token |
| `settings.json` | `Settings` |
| `state.json` | offset de `getUpdates`, mapa `mensaje->rid`, cola de respuestas pendientes, índice de inbox |
| `key` | clave local 32 B, 0600 (solo si algún secreto va cifrado) |
| `history.jsonl` | `HistoryRecord` por línea (rotación por tamaño) |
| `runtime/daemon.json` | `{pid, host, port, secret, started_at, version}` |
| `inbox/<YYYYMMDD>/` | archivos recibidos del usuario |
| `pairing/` | QR PNG efímeros |
| `captures/<archivo>` | capturas de `tgc screenshot` (png/bmp/jpg) |
| `logs/daemon.log` | log rotativo del daemon |
| `backups/<ts>/` | `key.token`+`secrets.json` copiados por `--force`/`logout` |
| `link.json` | **legacy**: se migra y se renombra `link.json.migrated` |

## 2. `telegram_cli/crypto.py` (owner: core)

```python
class CryptoError(Exception): ...
def has_crypto_backend() -> bool
def ensure_key(paths: Paths) -> bytes               # crea/lee clave local 32B, 0600
def encrypt_secret(paths: Paths, plaintext: str) -> dict   # {"v":1,"alg":"aes-256-gcm","nonce":b64,"data":b64}
def decrypt_secret(paths: Paths, blob: Mapping[str, Any]) -> str
def redact(text: str | None) -> str | None          # enmascara tokens 123456:AA...
def random_code(length: int = 8) -> str             # base32 sin ambigüedad (ABCDEFGHJKMNPQRSTUVWXYZ23456789)
def hash_code(code: str) -> str                     # sha256 hex de code.strip().upper()
def constant_time_eq(a: str, b: str) -> bool
def b64e(data: bytes) -> str
def b64d(text: str) -> bytes
```
`decrypt_secret` acepta `alg == "plain-b64"` (fallback sin `cryptography`) y avisa.

## 3. `telegram_cli/api.py` (owner: core)

Cliente **síncrono stdlib** (`urllib.request`) de la Bot API.

```python
class TelegramError(Exception):
    # .code: int|None, .description: str, .method: str|None, .retry_after: float|None
    def is_conflict(self) -> bool    # 409

class TelegramAPI:
    def __init__(self, token: str, *, base_url: str = API_BASE_DEFAULT,
                 timeout: float = 35.0, retries: int = 3): ...
    def get_me(self) -> dict
    def get_updates(self, *, offset: int | None = None, timeout: int = 30,
                    allowed_updates: Sequence[str] = ("message", "callback_query")) -> list[dict]
    def send_message(self, chat_id: int, text: str, *, parse_mode: str | None = None,
                     reply_markup: dict | None = None, disable_notification: bool = False,
                     reply_to_message_id: int | None = None) -> dict
    def edit_message_text(self, chat_id: int, message_id: int, text: str, *,
                          parse_mode=None, reply_markup=None) -> dict
    def edit_message_reply_markup(self, chat_id: int, message_id: int, *, reply_markup) -> dict
    def delete_message(self, chat_id: int, message_id: int) -> bool
    def answer_callback_query(self, callback_query_id: str, *, text: str | None = None,
                              show_alert: bool = False) -> bool
    def send_chat_action(self, chat_id: int, action: str = "typing") -> bool
    def send_media(self, chat_id: int, kind: str, path: Path, *, caption=None, parse_mode=None,
                   reply_to_message_id=None, disable_notification=False,
                   filename: str | None = None) -> dict   # kind in {"photo","video","audio","voice","animation","document"}
    def get_file(self, file_id: str) -> dict
    def download_file(self, file_id: str, dest: Path, *, max_bytes: int | None = None) -> Path
    def set_my_commands(self, commands: list[dict]) -> bool
    def delete_webhook(self, *, drop_pending_updates: bool = True) -> bool
    def get_webhook_info(self) -> dict
```
Requisitos: multipart con streaming desde disco (archivos hasta `max_upload_mb`),
reintentos exponenciales para 429 (`retry_after`)/5xx/red (máx `retries`),
sin reintentar errores 4xx de negocio, `Content-Length` correcto, base_url
configurable (`TGC_API_BASE` o `link.api_base`), y **cero** fugas del token en
mensajes de error (usar `crypto.redact`). Si el envío como `photo/video/...`
falla por formato, degradar a `document` automáticamente en `send_media`.

## 4. `telegram_cli/transport.py` (owner: core)

IPC local: **NDJSON por TCP 127.0.0.1** (funciona igual en Windows/POSIX).

- `DaemonInfo(pid, host, port, secret, started_at, version)` leído de
  `runtime/daemon.json`.
- El cliente autentica con la **primera línea**: `{"auth": "<secret>"}`.
  El servidor cierra la conexión tras 3 auth fallidas (y en cada línea
  malformada). Una conexión = un hilo en el servidor; operaciones concurrentes
  permitidas; `subscribe` mantiene la conexión abierta recibiendo eventos.
- Una petición = `{"id": "<rid>", "op": "<Op>", "params": {...}}` (o `auth` en la
  primera línea). Cada línea de respuesta: `{"id": "<rid>", "event": "<Evt>",
  "data": {...}}`; el último evento es `done` o `error`
  (`data` = `{"code": int, "message": str}` en error).
- Los eventos `accepted`/`progress`/`update`/... son opcionales y llegan antes
  del final. El cliente los recibe en orden.

```python
class TransportError(Exception): ...          # base
class DaemonNotRunning(TransportError): ...
class RemoteError(TransportError):  # .code:int, .message:str, .remote_event:str|None
class AuthError(TransportError): ...

def daemon_info(paths: Paths) -> DaemonInfo | None
def is_alive(paths: Paths) -> bool
def spawn_daemon(paths: Paths, *, wait: float = 20.0) -> DaemonInfo   # detached; log a logs/daemon.log
def stop_daemon(paths: Paths, *, wait: float = 5.0) -> bool

class Client:
    def __init__(self, paths: Paths, *, auto_start: bool = True)
    def call(self, op: str, params: dict | None = None, *, timeout: float = 30.0) -> dict
    def stream(self, op: str, params: dict | None = None, *, timeout: float | None = None) -> Iterator[dict]
    def subscribe(self, *, chat_ids: Sequence[int] | None = None, timeout: float = 5.0) -> "Subscription"
    def close(self) -> None

class Subscription:
    def get(self, timeout: float = 60.0) -> dict | None   # evento "update" o None si timeout
    def close(self) -> None

class Connection:  # el handler recibe esto
    def push(self, event: str, data: dict | None = None) -> None   # thread-safe; para subscribe
    @property def closed(self) -> bool
    @property def subscriptions(self) -> set[int]   # chat_ids suscritos en esta conexión

class IPCServer:
    def __init__(self, handler, secret: str, *, host: str = "127.0.0.1", port: int = 0): ...
    def start(self) -> None
    @property def port(self) -> int
    def serve_forever(self) -> None
    def stop(self) -> None
```
`handler(op, params, conn)` devuelve `dict` (respuesta `done`) o un
`Iterator[dict]` de eventos (cada uno `{"event":..., "data":...}`; puede terminar
con `done`/`error` o cerrarse y el transporte emite `done` con último dict).

## 5. `telegram_cli/history.py` (owner: core)

```python
class History:
    def __init__(self, paths: Paths, *, max_bytes: int = 5_000_000): ...
    def append(self, record: HistoryRecord) -> None   # thread-safe; redacta
    def tail(self, limit: int = 50) -> list[HistoryRecord]
    def clear(self) -> None
```
Rotación: al pasar `max_bytes`, renombrar a `history.jsonl.1` (una generación).

## 6. `telegram_cli/daemon.py` (owner: core)

Proceso único que posee la conexión de polling y todas las operaciones Telegram.

```python
class Daemon:
    def __init__(self, paths: Paths, *, settings: Settings | None = None,
                 link: LinkInfo | None = None, api: TelegramAPI | None = None): ...
    def start(self) -> None          # bind IPC + hilos (poll, worker, timeouts)
    def run_forever(self) -> int     # bloquea hasta shutdown/signal; devuelve exit code
    def request_shutdown(self) -> None
    def status(self) -> DaemonStatus

def run_daemon(paths: Paths) -> int  # entrada usada por cli `tgc serve` / `__daemon`
```

### Operaciones IPC (params → `done.data`)

| op | params | datos |
|---|---|---|
| `ping` | — | `{ok, daemon_version, uptime, linked}` |
| `status` | — | `DaemonStatus.to_dict()` |
| `send` | `{text?, parse_mode?, reply_markup?, disable_notification?, reply_to?, files?: [{path, kind?, caption?}]}` | `{message_ids: [int], sent_at: float}` |
| `edit` | `{message_id, chat_id?, text?, parse_mode?, reply_markup?}` | `{ok: true, message_id}` |
| `delete` | `{message_id, chat_id?}` | `{ok: true}` |
| `answer_callback` | `{callback_query_id, text?, show_alert?}` | `{ok: true}` |
| `typing` | `{chat_id?, action?}` | `{ok: true}` |
| `ask` | `{text?, options?, allow_free_text?, multi?, timeout?, parse_mode?, header?, questions?: [AskQuestion], total_timeout?}` — v1.2: `questions` es la cadena (1..N); si falta, equivale a una única `AskQuestion` con los campos sueltos | stream: `accepted{request_id,message_id,index,total}` → `answered{index,question_id,value,label,text}` por cada pregunta / `timeout` / `cancelled{cancelled_at}` → `done` con `AskResult` (incluye `responses[]` por pregunta) |
| `ask_start` | `{...igual que ask...}` | `{request_id, message_id, total}` (no espera; el resultado de la cadena se recupera con `ask_result`/`tgc wait`) |
| `ask_result` | `{request_id, timeout?}` | stream igual que `ask` (respuesta ya en cola o espera) |
| `cancel` | `{request_id}` | `{ok: true}` cancela la cadena completa |
| `pending` | — | `{items: [{request_id, kind, chat_id, text, created_at, seconds_left}]}` |
| `subscribe` | `{chat_ids?: [int]}` | evento `subscribed` y luego `update` con `InboundMessage`/`CallbackEvent` (`data["kind"] = "message"|"callback"`) |
| `inbox_list` | `{limit?}` | `{items: [...]}` |
| `inbox_get` | `{id}` | `{item}` |
| `history` | `{limit?}` | `{items: [HistoryRecord]}` |
| `set_commands` | `{commands: [{command, description}]}` | `{ok: true}` |
| `shutdown` | — | `{ok: true}` (el daemon termina) |

Reglas del daemon:
- Poll `getUpdates` con offset persistido, `allowed_updates=["message","callback_query"]`,
  al arrancar `delete_webhook(drop_pending_updates=True)` si hay webhook.
- **Solo el owner** puede interactuar (o `security.allowed_user_ids`). Grupos
  rechazados salvo `security.allow_groups`. Cada update se filtra y audita.
- `ask` nativo (v1.2, **cadenas**): recorre `questions` en orden. Para cada una
  envía un mensaje con inline keyboard `tgc:<rid>:<idx>` (opciones 0..N-1) y los
  controles `ASK_INDEX_TEXT=-2` ("✍️ Otra respuesta") y `ASK_INDEX_CANCEL=-1`
  ("✖ Cancelar"); en `multi`, `ASK_INDEX_DONE=-3` ("✅ Listo"). Al responder una
  pregunta se **edita** su mensaje (quitando teclado) y se envía la siguiente.
  `allow_free_text` es **True por defecto**: mientras una pregunta está pendiente,
  un mensaje de texto del owner (sin `/`) es su respuesta libre; con varias
  peticiones abiertas, el *reply* al mensaje de la pregunta desambigua.
  `cancelar`/`cancel`/`/cancel` abortan la cadena. El timeout es por pregunta
  (`AskQuestion.timeout` > `timeout` global > `settings.defaults["ask_timeout"]`);
  `total_timeout` acota la cadena completa. `ask_start` guarda el resultado final
  en cola persistida para `ask_result`/`tgc wait`.
- Callbacks cuyo rid **no** es de un ask propio se reenvían a las conexiones
  suscritas (`conn.push("update", ...)`) y se responde siempre
  `answer_callback_query` para que el cliente de Telegram no gire.
- Envío: cola + worker con reintentos; split de textos largos con
  `formats.split_message`; caption > 1024 truncada.
- Inbox: descarga de archivos entrantes a `inbox/<fecha>/` (si
  `security.auto_download` y tamaño ≤ `max_download_mb`), índice en `state.json`.
- `/start`, `/help`, `/status`, `/cancel` se responden con texto fijo (locale).
- SIGINT/SIGTERM → cancelar asks, cerrar socket, borrar `runtime/daemon.json`.
- Exit codes de `run_daemon`: 0 limpio, `EXIT_NOT_LINKED` si no hay link,
  `EXIT_DAEMON` si ya hay otro daemon/409.

## 6b. Modo túnel / watch (v1.3) — `tgc tunnel`

**Concepto**: un *túnel* es un espejo bidireccional en vivo entre una sesión de
agente de código (DeepSeek Harness, opencode, pi) y el chat de Telegram del
owner. Se abre invocando `/tgc-tunnel` **dentro del agente** (plugin instalado
con `tgc plug-install tunnel-<agente>`): el plugin lanza
`tgc tunnel bridge --agent <a> --session <s>` y habla con él por **NDJSON sobre
stdin/stdout**. El bridge habla con el daemon (`tunnel_open` / `tunnel_event` /
`tunnel_input` / `tunnel_close`), que es quien posee el bot. Así el owner ve lo
que hace el agente en su móvil y puede **escribirle instrucciones** desde
Telegram, que llegan al agente como mensajes de usuario normales.

Módulos nuevos (v1.3):

| archivo | owner | responsabilidad |
|---|---|---|
| `telegram_cli/tunnel.py` | core | bridge stdio, protocolo NDJSON, registro local `~/.tgc/tunnels/`, servidor de control loopback para `tgc tunnel attach`, cliente `Client` para el daemon |
| `telegram_cli/daemon.py` (ampliación) | core | ops `tunnel_*`, render del espejo en Telegram, ruteo de mensajes/slashes del owner, límites y cierre |
| `telegram_cli/plug_install.py` | plugins | instalación de los plugins en DSH/opencode/pi, plantillas con `__TGC_BIN__`, backups, `--dry-run` |
| `telegram_cli/plugins/tunnel-dsh/` | plugins | plugin Cordis (DSH): comando `/tgc-tunnel`, eventos de sesión, `agent.followup` y comandos del harness (`/models`, `/sessions`, `/compact`, `/commands`, `/h`) |
| `telegram_cli/plugins/tunnel-opencode/tgc-tunnel.ts` | plugins | plugin opencode: `command.transform`, `event.subscribe`, `session.prompt` |
| `telegram_cli/plugins/tunnel-pi/tgc-tunnel.ts` | plugins | extensión pi: `registerCommand`, eventos `message_*`/`tool_execution_*`, `sendUserMessage` |
| `docs/TUNNEL.md` | plugins | guía de uso, instalación por agente, protocolo y troubleshooting |

### Ops IPC nuevas (daemon)

| op | params | resultado |
|---|---|---|
| `tunnel_open` | `{agent, session, title?, cwd?, meta?, capabilities?: [str]}` | `{tunnel_id, chat_id, notice_message_id, limits}` — envía el aviso "🛰️ Túnel abierto…" al owner. Rechaza si ya hay `TUNNEL_MAX_OPEN` o no hay sesión (exit 4). `capabilities` incluye `"commands"`/`"media"` si el bridge soporta comandos/adjuntos |
| `tunnel_event` | `{tunnel_id, event: {type, ...}}` | `{ok, mirrored?: int, dropped?: int, error?}` — renderiza el evento (ver abajo). Nunca lanza por un evento inválido: devuelve `error` |
| `tunnel_input` | `{tunnel_id, timeout?}` | `{items: [{text, ts, from_username?}] | [{kind:"command", id, line, ts}] | [{kind:"media", id, files:[{path,kind,name,mime,size}], caption, errors?, ts}], closed?: bool}` — long-poll de hasta `TUNNEL_INPUT_TIMEOUT` con los mensajes/comandos/adjuntos del owner para esa sesión |
| `tunnel_close` | `{tunnel_id, reason?}` | `{ok, closed: bool, mirrored: int}` — edita/envía "🔌 Túnel cerrado" |
| `tunnel_list` | — | `{items: [{tunnel_id, agent, session, title, cwd, started_at, last_event_at, events, mirrored, chat_id}]}` |

Todos los ops solo aceptan llamadas del daemon local (IPC autenticado) y el
`tunnel_id` es un id corto generado por el daemon. El enrutado de mensajes del
owner mientras hay túnel abierto:

- Texto normal del owner (sin `/`, sin ser reply a un `ask`/menú) → se encola
  como input del **túnel más reciente abierto** en ese chat y **no** se espeja
  desde el daemon (el agente lo emitirá como `user_message`; así se evita el
  duplicado). Si no hay túnel abierto, sigue el flujo normal del daemon.
- Slashes reconocidos mientras hay túnel: `/tgc-detach` (cierra el túnel más
  reciente), `/tgc-status` (responde estado), `/tgc-cancel` (envía `cancel` al
  agente), `/tgc-help`. Los comandos del bot (`/start`, `/help`, `/status`,
  `/cancel`) siguen su flujo normal.
- **Comandos del harness (v1.4)**: cualquier otro slash del owner se encola como
  `{kind:"command", id, line}` para el túnel más reciente y el daemon publica un
  mensaje `⚡ <line> · ejecutando…`; el plugin responde con `command_result` y el
  daemon edita ese mensaje. Si el bridge no anunció la capability `commands`, se
  responde un aviso (plugin antiguo). `TUNNEL_COMMAND_TIMEOUT` (90 s) marca como
  «sin respuesta» un comando que no vuelve. `/h <línea>` reenvía comandos
  arbitrarios del harness.
- **Adjuntos (v1.5)**: fotos/vídeos/audio/documentos del owner se descargan con
  `api.download_file` a `~/.tgc/inbox/<día>/` (límite `security.max_download_mb`
  y el máximo de la Bot API, `TUNNEL_MEDIA_MAX_MB` = 20 MB), se indexan en el
  inbox y se encolan como `{kind:"media", files:[...]}` para el túnel más
  reciente. El daemon no espeja el archivo (lo hace el plugin en el agente). Si
  el bridge no anunció la capability `media`, responde un aviso. Los adjuntos no
  consumen un `ask` pendiente.
- Adjuntos/fotos del owner **fuera** de un túnel: comportamiento normal del
  daemon (inbox si `security.auto_download`).

### Protocolo bridge ↔ plugin (NDJSON, UTF-8, una línea = un mensaje)

Plugin → `tgc tunnel bridge` (stdin):

```
{"type":"hello","agent":"dsh|opencode|pi","session":"<id>","title":"...","cwd":"...","capabilities":{"input":true,"cancel":true,"commands":true,"media":true}}
{"type":"user_message","text":"..."}                    # prompt escrito por el humano en el agente
{"type":"assistant_start","id":"a1"}
{"type":"assistant_delta","id":"a1","text":"..."}       # append incremental
{"type":"assistant_end","id":"a1","text":"..."}         # texto final (reconcilia)
{"type":"tool_start","id":"t1","name":"bash","summary":"npm test"}
{"type":"tool_end","id":"t1","ok":true,"summary":"exit 0"}
{"type":"status","state":"busy|idle|error"}
{"type":"command_result","id":"c1","ok":true,"text":"..."}  # respuesta a un comando del harness
{"type":"media_out","path":"C:\\tmp\\grafico.png","kind":"image|file|video|audio","caption":"..."}  # adjunto del agente
{"type":"error","message":"..."}
{"type":"note","text":"..."}
{"type":"bye","reason":"..."}
```

Bridge → plugin (stdout):

```
{"type":"ready","tunnel_id":"ab12cd34","chat_id":42,"agent":"dsh","session":"...","capabilities":["commands","media"]}
{"type":"prompt","id":"p1","text":"..."}    # mensaje del owner en Telegram
{"type":"command","id":"c1","line":"/models"}   # comando del harness a ejecutar en el agente
{"type":"media","id":"m1","files":[{"path":"...","kind":"photo|video|audio|voice|animation|document","name":"...","mime":"...","size":1}],"caption":"..."}  # adjuntos descargados
{"type":"cancel","id":"c1"}                  # /tgc-cancel
{"type":"detach"}                            # /tgc-detach, `tgc tunnel stop` o cierre del daemon
{"type":"closed","reason":"..."}             # el bridge termina
```

El bridge escribe también logs a `~/.tgc/logs/tunnel-<agente>-<session>.log`.
Al cerrar stdin (agente sale) o al recibir `detach`, cierra el túnel y sale 0.
El registro local (`~/.tgc/tunnels/<tunnel_id>.json`, 0600) contiene
`{tunnel_id, agent, session, pid, control_port, control_secret, started_at}` y
permite a `tgc tunnel` listar/adjuntar sin pasar por Telegram.

### Render del espejo en Telegram (daemon)

- Aviso de apertura: `🛰️ Túnel abierto · <agente> · sesión <id>` + hint
  "escribe aquí para hablar con el agente; `/tgc-detach` para cerrar".
- `user_message` → `🧑 **Tú (en el agente):** <texto>` (markdown→HTML).
- `assistant_start/delta/end` → un mensaje por `id`, **editado** mientras llega
  el stream (máx. 1 edición cada `TUNNEL_EDIT_INTERVAL`), prefijo `🤖`, texto
  convertido a HTML, truncado a `TUNNEL_MAX_MIRROR_CHARS`, split si hace falta.
- `tool_start` → línea `🔧 <nombre> · <summary>`; `tool_end` edita la misma
  línea a `✅/❌ <nombre> · <summary>` (sin summary = solo el nombre).
- `status` → mensaje de estado reutilizado por túnel: `⏳ Trabajando…` /
  `💤 Esperando tu instrucción` (solo en transiciones).
- `error` → `⚠️ <mensaje>`; `note` → texto tal cual (HTML escapado).
- `command_result` → edita el mensaje `⚡ <line> · ejecutando…` de ese `id` con
  `✅`/`⚠️` + texto (partido en varios mensajes si supera `MAX_MESSAGE_LEN`). Sin
  `id` conocido se envía como mensaje nuevo.
- `media_out` → envía el archivo con `api.send_media` (`sendPhoto`,
  `sendDocument`, `sendVideo`/`sendAudio` según `kind`; `image`→photo,
  `file`→document) con caption; rechaza rutas inexistentes, archivos por encima
  de `TUNNEL_MEDIA_SEND_MAX_MB` (48 MB) y errores de la Bot API, avisando en el
  chat.
- Límites: `TUNNEL_MAX_OPEN` túneles, `TUNNEL_EVENT_RATE_PER_MIN` eventos por
  minuto (el resto se descarta devolviendo `dropped`), `TUNNEL_IDLE_CLOSE` de
  inactividad, `TUNNEL_COMMAND_TIMEOUT` por comando, `TUNNEL_MEDIA_MAX_MB` de
  descarga y `TUNNEL_MEDIA_SEND_MAX_MB` de subida, y cierre de todos los túneles
  al parar el daemon.

### Contrato de los plugins (por agente)

Los tres plugins son envoltorios finos sobre el bridge y comparten forma:

1. Registran un comando/​extensión **`/tgc-tunnel`** que arranca el bridge en
   segundo plano con `agent` y `session` actuales, y responde al usuario.
2. Reenvían los eventos de la sesión (mensajes del usuario, streaming del
   asistente, herramientas, estado, errores) al stdin del bridge.
3. Leen las líneas del stdout del bridge y las aplican al agente: `prompt` →
   mensaje de usuario; `cancel` → cancelar el trabajo; `detach` → parar.
4. Resolución del ejecutable `tgc`: la instalación sustituye el placeholder
   `__TGC_BIN__` por un array JSON con el binario + args (p. ej.
   `["C:\\...\\python.exe","-m","telegram_cli"]`), de modo que el plugin no
   depende del PATH.
5. Si el bridge muere, el comando lo reporta y el agente sigue normal; nunca
   bloquean el trabajo del agente. Todo va a `~/.tgc/logs/tunnel-<agente>.log`.

APIs reales usadas (verificadas contra su documentación oficial):

- **DSH** (Cordis): `export const inject=[...]`, `export function apply(ctx)`;
  `ctx.commands.register({name:'tgc-tunnel', description, handler:({agent, rawInput})=>...})`;
  eventos `session/event` y `agent/assistant-stream` vía `ctx.on(...)`/`agent.ctx.on(...)`;
  input con `agent.followup({content:[{type:'text',text}], source:{kind:'user'}})` y
  `agent.steer(...)`; cancelar con `agent.cancel(cause)`.
- **opencode** (plugin v2): `Plugin.define({id, setup(ctx)})`;
  `ctx.command.transform(e=>e.add({name,description,execute:async({sessionID})=>...}))`;
  `ctx.event.subscribe({types:[...]})`; `ctx.session.prompt({sessionID, text, delivery})`.
- **pi** (extensión TS): `export default function(pi: ExtensionAPI)`;
  `pi.registerCommand('tgc-tunnel',{description,handler})`; `pi.on('message_start'|'message_update'|'message_end'|'tool_execution_start'|'tool_execution_end',...)`;
  `pi.sendUserMessage(text, options?)`; `pi.exec(...)` si hiciera falta.

## 7. `telegram_cli/formats.py` (owner: interact)

```python
def escape_html(text: str) -> str
def markdown_to_html(text: str) -> str            # **b**, *i*, `code`, ```bloque```, [t](url), listas
def markdown_to_plain(text: str) -> str
def prepare_text(text: str, parse_mode: str | None = "html") -> tuple[str, str | None]
def split_message(text: str, limit: int = MAX_MESSAGE_LEN) -> list[str]   # corta en párrafos/fences
def split_caption(text: str) -> str
def detect_media_kind(path: Path | str) -> MediaKind
def human_bytes(n: int) -> str
def human_duration(seconds: float) -> str        # "1m 23s"
def safe_filename(name: str) -> str
def truncate(text: str, limit: int) -> str
def inline_keyboard(rows: list[list[dict]]) -> dict
def callback_data(rid: str, idx: int) -> str      # "tgc:<rid>:<idx>", ≤64 B
def parse_callback_data(data: str | None) -> tuple[str, int | None] | None
def progress_bar(percent: float, width: int = 10) -> str
def template(settings: Settings, name: str, **fields) -> str   # con DEFAULT_TEMPLATES es/en
def notify_message(settings: Settings, kind: str, title: str, *, body: str | None = None,
                   details: dict | None = None, duration: float | None = None) -> str
def safe_write(stream, text: str) -> None        # nunca UnicodeEncodeError
```
Plantillas por defecto (kind): `done`, `error`, `info`, `progress`, `start`,
`ask`, `menu`, `cancelled`, `conflict`. Override vía `settings.templates`.

## 8. `telegram_cli/qr.py` (owner: link)

Encoder QR **puro Python** (byte mode UTF-8, versiones 1–10, ECC L/M/Q/H, masking).

```python
class QRError(Exception): ...
@dataclass
class QRCode:
    text: str; version: int; ecl: str; mask: int; size: int
    modules: list[list[bool]]        # [fila][col], True = módulo oscuro

def encode(text: str, *, ecl: str = "M", version: int | None = None,
           mask: int | None = None) -> QRCode
def render_ascii(qr: QRCode, *, charset: str = "auto", border: int = 2, invert: bool = False) -> str
def render_png(qr: QRCode, path: Path, *, scale: int = 8, border: int = 4) -> Path   # Pillow opcional
def pick_charset(stream=None) -> str              # "unicode" | "ascii"
def has_pillow() -> bool
```
`render_ascii` con `charset="unicode"` usa bloques `██`/`▀▄`; con `ascii` usa
`##`/`  ` (ancho 2 por módulo). `border=2` mínimo. Si el texto no cabe en la
versión pedida → `QRError`. **Debe ser correcto de verdad** (se valida con un
decodificador independiente en tests).

## 9. `telegram_cli/linker.py` (owner: link)

Orquesta las 4 vías de vinculación **de un solo uso**. Mientras vincula, el
daemon debe estar parado (se hace `stop_daemon` si corre) porque el linker hace
su propio `getUpdates`.

```python
class LinkError(Exception):
    code: str    # "not_linked" | "already_linked" | "bad_token" | "timeout" | "conflict" | "denied" | "lan"

@dataclass
class LinkResult:
    ok: bool; link: LinkInfo; method: str
    bot_username: str | None = None
    deep_link: str | None = None
    qr_ascii: str | None = None
    qr_png: str | None = None
    pairing_code: str | None = None
    url: str | None = None          # página LAN one-time (método qr)
    message: str = ""
    warnings: list[str] = field(default_factory=list)
    # v1.1 (almacenamiento separado token/sesión)
    logged_in: bool = False
    token_file: str | None = None
    secrets_file: str | None = None
    session: dict[str, Any] | None = None

class Linker:
    def __init__(self, paths: Paths, *, settings: Settings | None = None,
                 api_factory: Callable[[str], TelegramAPI] | None = None): ...
    def validate_token(self, token: str, *, api_base: str | None = None) -> dict   # getMe
    def link_with_token(self, token: str, *, api_base=None, method="token",
                        force=False, pair_timeout=None, render_qr=True,
                        on_pairing: Callable[[LinkResult], None] | None = None) -> LinkResult
    # -- v1.1: autenticación en dos pasos ---------------------------------
    def set_token(self, token: str, *, encrypt: bool | None = None, api_base: str | None = None,
                  verify: bool = True) -> dict
        # valida getMe (salvo verify=False), escribe ~/.tgc/key.token (0600) y
        # api_base; devuelve {token_file, encrypted, fingerprint, bot{id,username,name},
        # warnings[]}. No crea sesión: eso es login().
        # Si había sesión de otro bot: se conserva pero se avisa (warning).
    def login(self, *, token: str | None = None, method: str = "code", force: bool = False,
              timeout: float | None = None, render_qr: bool = True,
              on_pairing: Callable[[LinkResult], None] | None = None) -> LinkResult
        # Requiere token (arg o key.token; si no hay -> LinkError("not_linked")).
        # Valida getMe y guarda bot info. Si ya hay session.owner y no force ->
        # LinkError("already_linked"). Pairing (código 8 chars, TTL, intentos) +
        # on_pairing(provisional) + wait_for_owner + escribe secrets.json[sesión].
        # method="lan" delega en link_lan (transferencia completa desde otro equipo).
        # Nunca reescribe key.token salvo que se pase token explícito distinto.
    def logout(self, *, delete_token: bool = False) -> dict
        # para el daemon, borra session (owner+bot/api_base se conservan? no:
        # session=null) y con delete_token=True también key.token; backup previo en
        # backups/<ts>/. devuelve {logged_out, token_removed, backup}.
    def current_session(self) -> dict
        # = config.session_summary(paths) + {"linked": bool}
    # -- vías de vinculación existentes (compat) --------------------------
    def begin_pairing(self, link: LinkInfo, *, method: str, ttl: float | None = None) -> PairingState
    def pairing_deep_link(self, link: LinkInfo, code: str) -> str
    def render_pairing(self, result: LinkResult, *, charset: str = "auto") -> LinkResult  # añade qr_ascii/png
    def wait_for_owner(self, api: TelegramAPI, link: LinkInfo, pairing: PairingState,
                       *, timeout: float, on_tick: Callable[[float], None] | None = None) -> Owner
    def link_qr(self, *, token: str | None = None, api_base=None, force=False,
                timeout=None, on_pairing: Callable[[LinkResult], None] | None = None) -> LinkResult
    # token por página LAN + QR; `on_pairing` se invoca con un LinkResult
    # provisional (pairing_code, deep_link, qr_ascii, qr_png, bot_username,
    # message, url) ANTES de wait_for_owner, para que el CLI pueda imprimir el
    # código/QR/URL mientras espera. Es obligatorio soportarlo en ambos métodos.
    def link_lan(self, *, role: Literal["serve", "join"], code=None, peer=None,
                 timeout=None, auto_approve=False) -> LinkResult
    def unlink(self, *, keep_token: bool = False) -> None
    def rotate_token(self, new_token: str) -> None
    def require_linked(self) -> LinkInfo               # LinkError("not_linked")
```
Comportamiento:
- `link_with_token`: valida `getMe`; ya vinculado sin `force` → `LinkError("already_linked")`
  (exit 9); con `force` guarda `link.bak`. Guarda token cifrado con
  `crypto.encrypt_secret`; luego `begin_pairing` + `wait_for_owner`.
- Código de vinculación: 8 chars `crypto.random_code()`, solo se persiste el hash,
  TTL `security.pairing_ttl` (600 s), máx. `pairing_max_attempts` intentos,
  un solo uso. Se acepta `/start <code>`, `/link <code>` o un mensaje cuyo texto
  contenga el código, **solo en chat privado**.
- Deep link: `https://t.me/<bot>?start=<code>`; QR del deep link.
- `link_qr`: sirve una página HTML de un solo uso en la LAN (HTTP, puerto
  efímero, secreto en la URL, TTL 600 s) donde el usuario pega el token desde el
  móvil; al recibirlo el CLI valida, sigue con `wait_for_owner` y muestra el
  deep link. Sin TLS: solo LAN de confianza; se documenta y el token se cifra en
  el POST con la clave efímera de la página.
- `link_lan`: `serve` publica el link actual por `lanpair` (requiere aprobación
  explícita en el host y código de un solo uso) y `join` descubre el peer,
  recibe `{token, api_base, owner, bot_username}` cifrado X25519+AES-GCM y escribe
  `key.token` + `secrets.json`. Tras transferir, el host queda "transferido" (no
  debe correr su daemon: 409).
- `unlink`: borra owner+token (o solo owner con `keep_token`) y para el daemon.
- `rotate_token`: valida y reemplaza solo el token, conserva owner.

## 10. `telegram_cli/lanpair.py` (owner: link)

P2P en LAN con **descubrimiento UDP + transferencia cifrada**.

```python
DISCOVERY_PORT = 45454   # override TGC_LAN_PORT
@dataclass
class Peer:
    instance_id: str; name: str; host: str; port: int; fingerprint: str; version: str; last_seen: float

@dataclass
class PairPayload:
    token: str; api_base: str = API_BASE_DEFAULT
    bot_username: str | None = None; bot_id: int | None = None
    owner: dict | None = None; source: str = "lan"

class LanPairError(Exception): ...     # .code: "no_peer" | "no_code" | "denied" | "crypto" | "timeout" | "protocol"

def discover(*, timeout: float = 5.0) -> list[Peer]
class PairHost:
    def __init__(self, *, name: str, instance_id: str | None = None,
                 on_approve: Callable[[Peer], bool] | None = None,
                 code: str | None = None): ...
    def start(self) -> int              # UDP beacon + TCP listener; devuelve puerto TCP
    def stop(self) -> None
    def wait_payload(self, timeout: float) -> PairPayload | None
    def serve_once(self) -> PairPayload | None
class PairClient:
    def __init__(self, peer: Peer, code: str, *, timeout: float = 30.0): ...
    def fetch(self) -> PairPayload
```
Protocolo: UDP broadcast `TGC1 {json}` cada 2 s en `DISCOVERY_PORT` (y a
`127.0.0.1` para tests locales). TCP: NDJSON con handshake
`{t:"hello", v, instance_id, nonce, pub}` → `{t:"hello", nonce, pub}` → clave
`HKDF-SHA256(X25519(priv,pub), salt=nonce_a||nonce_b, info=b"tgc-lan-pair", psk=code)`;
frames `{t:"data", n, c}` con AES-GCM; `{t:"denied"}`, `{t:"ok"}`. Timeouts de
5 s por frame, 3 intentos de código. Sin `cryptography` → `LanPairError("crypto")`
con mensaje claro (nunca en claro).

## 11. `telegram_cli/menus.py` (owner: interact)

Motores **lado CLI** sobre un `transport.Client` (los callbacks los reenvía el
daemon por `subscribe`).

```python
class MenuError(Exception): ...
def load_spec(path: Path) -> dict                        # .json / .yaml (PyYAML opcional)
def menu_from_dict(data: dict) -> MenuSpec               # delega en MenuSpec.from_dict
def form_from_dict(data: dict) -> FormSpec               # delega en FormSpec.from_dict
def detect_spec_kind(data: dict) -> Literal["menu", "form"]

class MenuEngine:
    def __init__(self, client: Client, spec: MenuSpec, *, chat_id: int | None = None,
                 timeout: float | None = None): ...
    def run(self) -> MenuResult

class FormEngine:
    def __init__(self, client: Client, spec: FormSpec, *, chat_id: int | None = None,
                 timeout: float | None = None): ...
    def run(self) -> FormResult
```
Comportamiento de `MenuEngine`: envía nodo inicial (texto + inline keyboard con
`tgc:<rid>:<idx>`), se suscribe a updates del chat, **edita el mismo mensaje** al
navegar (no spamea), soporta `back` (pila de nodos), `cancel`, timeout, y
`action` (`{"kind":"send_file","path":...}`, `{"kind":"send_text","text":...}`)
al entrar en un nodo. Devuelve `MenuResult` con `path`, `answers` (por id de
opción) y `final_node`. `FormEngine`: preguntas secuenciales
(`text|number|choice|confirm|multi`), validación regex, `required`, `default`,
resumen final editable, navegación `back`/`cancel`, `FormResult.responses` por
id de pregunta. Los callbacks deben responderse siempre con `answer_callback`
para evitar el spinner en el móvil.

## 12. `telegram_cli/cli.py` + `__main__.py` (owner: cli)

Superficie `tgc` (argparse). Reglas:
- `--json` (o `TGC_JSON=1`) imprime **solo JSON** en stdout con esquema estable.
  Sin `--json`, salida humana por stdout/stderr pero el **resultado principal va
  a stdout** (los agentes leen stdout).
- Exit codes de `protocol.EXIT_*`. Semántica: `ask`/`menu`/`form` → 0 si se
  obtuvo respuesta/terminó, **3 si timeout o cancelado por el usuario** (el JSON
  distingue `status`), 1 si error. `status` no auto-arranca el daemon y sale 0
  con `running=false`; `doctor` sale 0 siempre (salud en `healthy`); `serve`
  idempotente 0; `link` ya vinculado sin `--force` → 9; `--no-daemon` en una
  operación que lo necesita → 5.
- Ningún comando imprime el token; `doctor` lo muestra redactado.
- `tgc capabilities --json` devuelve el catálogo de comandos (fuente de verdad
  para el SKILL.md).
- `tgc skill [--print|--install DIR]` imprime/instala `skill/SKILL.md`.
- Auto-start del daemon vía `transport.spawn_daemon` salvo `--no-daemon`.

Comandos (nombres y flags congelados):

```
# --- autenticación en dos pasos (v1.1) ---
tgc set token [TOKEN] [--encrypt|--no-encrypt] [--api-base URL] [--no-verify] [--json]
tgc set api-base URL [--json]
tgc login [--method code|qr|lan] [--force] [--timeout S] [--no-qr]
         [--token T] [--api-base URL] [--json]
tgc login lan --serve [--yes] [--code X] | tgc login lan --join [--code X] [--peer IP:PORT]
tgc logout [--all] [--yes] [--json]     # --all borra también key.token

# --- compatibilidad con v1.0 (atajo: set token + login en un paso) ---
tgc link [--method token|qr|lan|code] [--token T] [--api-base URL] [--force]
         [--no-qr] [--timeout S] [--json]
tgc link lan --serve [--yes] [--code X]   |   tgc link lan --join [--code X] [--peer IP:PORT]
tgc unlink [--keep-token] [--yes] [--json]   # = logout --all / logout

tgc status [--json]          tgc doctor [--json]
tgc probe token [--json]     tgc probe session [--no-send] [--json]
tgc serve [--foreground]     tgc stop [--json]     tgc logs [--follow] [--lines N]
tgc send TEXT [--file P ...] [--photo P] [--video P] [--audio P] [--document P]
             [--caption C] [--format html|markdown|plain] [--silent] [--reply-to ID]
             [--json]
tgc screenshot [--display primary|all|N] [--offset x,y] [--size x,y]
              [--output nombre.png|bmp|jpg] [--json]
tgc display list [--json]             # cuenta/rects de monitores; `tgc display` = list
tgc ask [TEXTO] [--option VAL[,ETIQUETA]]... [--options "a,b,c"]
        [--next TEXTO [--option ...] [--options ...] [--free-text|--no-free-text]
         [--multi] [--timeout S] [--header T]]...
        [--free-text|--no-free-text] [--multi] [--no-cancel]
        [--timeout S] [--total-timeout S] [--header TEXT] [--no-wait] [--json]
tgc wait RID [--timeout S] [--json]
tgc cancel RID [--json]      tgc pending [--json]
tgc menu [--file SPEC|--inline JSON] [--start NODE] [--timeout S] [--json]
tgc form [--file SPEC|--inline JSON] [--timeout S] [--json]
tgc notify done|error|info|progress TEXT [--title T] [--details K=V ...]
           [--duration S] [--file P] [--json]
tgc inbox list [--limit N] [--json]    tgc inbox get ID [--json]
tgc history [--limit N] [--json]       tgc config show|get KEY|set KEY VALUE [--json]
tgc commands [--json]  # setMyCommands
tgc capabilities [--json]   tgc skill [--print|--install DIR]   tgc version [--json]

# --- v1.3: túnel / watch ---
tgc tunnel [AGENTE] [SESION] [--json]      # sin args: lista; con agente+sesión: adjunta
tgc tunnel list [--json]                   # túneles abiertos (registro local)
tgc tunnel status [ID|AGENTE] [--json]
tgc tunnel attach [ID] [--json]            # terminal: espeja eventos y permite escribir prompts
tgc tunnel stop [ID] [--json]              # cierra túnel (y avisa al agente)
tgc tunnel bridge --agent A --session S [--title T] [--cwd DIR] [--json]   # lo usan los plugins
tgc plug-install tunnel-dsh|tunnel-opencode|tunnel-pi [--dir DEST] [--project DIR]
                [--register|--no-register] [--force] [--dry-run] [--json]
tgc plug-list [--json]
```

Semántica v1.3 (`tunnel` / `plug-install`):
- `tgc tunnel` sin argumentos = `tunnel list`; con `AGENTE [SESION]` = adjunta al
  túnel abierto para esa sesión (buscando en el registro local); `attach` es
  explícito y además permite teclear prompts (stdin → `prompt` del bridge).
- `tgc tunnel stop [ID]` cierra el túnel elegido (o el más reciente) y avisa al
  agente por el bridge (`detach`).
- `tgc tunnel bridge` es la entrada que usan los plugins: habla NDJSON por
  stdin/stdout, registra el túnel en `~/.tgc/tunnels/` y atiende el control
  local. Es invisible para el usuario salvo por los logs.
- `tgc plug-install tunnel-<agente>` copia el plugin empaquetado a
  `~/.tgc/plugins/` y lo instala en el agente: DSH deja el paquete en
  `~/.tgc/plugins/tunnel-dsh` y, con `--register`, ejecuta `dsh plugin --profile
  <DSH_PROFILE|desktop> add <dir>` y comprueba que el perfil lo seleccione en
  `dsh.profile.bundles`; si no (caso de la app de escritorio, que gestiona el
  perfil), sale con exit 7 e indica instalarlo como bundle desde Ajustes →
  Plugins o con `plugin_manager`. opencode en `~/.config/opencode/plugins/` (o
  `<proyecto>/.opencode/plugins/` con `--project`), pi en
  `~/.pi/agent/extensions/tgc-tunnel/index.ts` (o `<proyecto>/.pi/extensions/`).
  Sustituye `__TGC_BIN__` por el binario real, hace backup `.bak` si pisa algo y
  con `--dry-run` solo muestra los destinos. `tgc plug-list` lista lo instalado.
- Los plugins requieren recargar el agente (DSH: reiniciar/reload; opencode:
  recarga automática o `opencode service restart`; pi: `/reload`).
- Exit codes: `tunnel` sin túneles → 0 con lista vacía; adjuntar sesión sin
  túnel → 4; daemon caído → 5; `plug-install` con agente desconocido → 2;
  `--register` que falle (dsh no disponible) → 7 con instrucciones manuales.


Semántica v1.2 (`ask` encadenado):
- **Cadena en un solo comando**: cada `--next TEXTO` añade otra pregunta; las
  opciones (`--option/--options`), `--free-text/--no-free-text`, `--multi`,
  `--timeout` y `--header` que siguen a un `--next` aplican a esa pregunta (los
  que van antes del primer `--next` aplican a la primera). Sin `--next` el
  comportamiento es el `ask` de una sola pregunta de siempre.
- **Siempre se puede escribir o cancelar**: `allow_free_text` es **True por
  defecto** (el usuario puede responder con texto en cualquier pregunta, además
  de con los botones) y cada pregunta incluye "✍️ Otra respuesta" y "✖ Cancelar"
  (`--no-cancel` los quita explícitamente). `cancelar`/`cancel`/`/cancel`
  también cancelan la cadena. `--no-free-text` restringe a las opciones.
- Cada pregunta se envía en su propio mensaje; al responderse se **edita** ese
  mensaje (quitando el teclado) y se envía la siguiente. `--multi` acumula
  opciones y cierra con "✅ Listo". El timeout es **por pregunta** (`--timeout`,
  por defecto 300 s) y `--total-timeout` acota la cadena completa.
- **JSON** (`AskResult` v1.2): `responses[]` con una entrada por pregunta
  (`question`, `question_id`, `index`, `status`, `value`, `label`, `text`,
  `values`, `elapsed`); campos de compatibilidad con la primera pregunta
  (`value`/`label`/`text`/`elapsed`) para scripts v1.1. `status` global:
  `answered` (todas), `cancelled`, `timeout`, `error`; `cancelled_at` = índice
  de la pregunta cancelada. `--no-wait` + `tgc wait` devuelven el mismo objeto.
- **Exit codes**: 0 si se respondieron todas; **3** si se canceló o venció alguna
  (el JSON distingue); 1 error; 4 sin sesión.

Semántica v1.1 (`set`/`login`/`logout`):
- `tgc set token` escribe **solo** el token en `~/.tgc/key.token` (0600) y, si se
  indica, `api_base` en `secrets.json`. Sin argumento: `TGC_BOT_TOKEN` o prompt
  oculto (`getpass`). Valida con `getMe` salvo `--no-verify`; token rechazado →
  exit 7. Modo de cifrado: conserva el actual; `--encrypt` guarda blob
  AES-256-GCM y `--no-encrypt` texto plano.
- `tgc login` exige token (`key.token` o `--token`): sin token → exit 4 con la
  pista `tgc set token`. Ya logueado sin `--force` → exit 9; con `--force` hace
  backup en `backups/<ts>/` y re-loguea. `--method code` (default) muestra
  deep link + código + QR ASCII; `--method qr` solo URL/QR del deep link;
  `--method lan` transfiere la sesión desde otro equipo. Guarda en
  `secrets.json → session` el owner (cuenta destino) y el bot; **nunca el token**.
- `tgc logout` para el daemon y borra la sesión conservando `key.token`;
  `--all` borra también el token. `tgc unlink` = `logout --all`;
  `tgc unlink --keep-token` = `logout`.
- `tgc link` queda como atajo compat: `set token` (si se pasa `--token`) +
  `login`; sin `--token` usa `key.token` ya guardado.
- `status --json` añade `logged_in` y `session` (resumen de `secrets.json`) y
  `paths` (`home`, `token_file`, `secrets_file`). `doctor` comprueba `key.token`
  (existe, permisos, cifrado) y `secrets.json` (sesión válida).
- `probe token` lee `key.token`, llama a `getMe` y devuelve `{valid, bot,
  fingerprint, encrypted, api_base, elapsed_ms}`: 0 si el token sirve, 4 si no
  hay token y 7 si la Bot API lo rechaza. `probe session` valida `secrets.json`,
  comprueba que el bot coincide con el token y envía un mensaje de prueba al
  owner (omitido con `--no-send`): 0 si funciona, 4 si falta token/sesión,
  7 si la Bot API falla y 1 si token y sesión no coinciden. Ninguno arranca el
  daemon ni imprime el token (solo el fingerprint).
- Los argumentos de archivo (`--file`, `--photo`, `--video`, `--audio`,
  `--document`, `--file` de `notify` y specs de menú/form) aceptan variables:
  `$captures`, `$inbox`, `$home`, `$logs`, `$runtime`, `$backups` y `$pairing`
  (también `${nombre}`; `$$` produce un `$` literal). Una variable desconocida
  es exit 2 con error `usage`, nunca una ruta vacía. En la shell hay que citar
  el valor: `--file '$captures/panel.png'`. `tgc display list` devuelve
  `{count, displays[{index,name,left,top,width,height,primary}], primary_index,
  virtual}` para elegir `--display`. En `tgc screenshot` las tres flags son
  opcionales: `primary`, `(0,0)` y el resto del monitor por defecto. Guarda
  siempre dentro de `$captures` y devuelve `variable` para reutilizarla;
  requiere Windows/GDI o Pillow opcional en otros SO (PNG/BMP sin
  dependencias, JPEG con Pillow).
- Ningún comando imprime el token; `set token` solo muestra el fingerprint.

`tgc link --method code` = `token` + mostrar solo el código (sin QR), útil en
terminales sin UTF-8. Default `--method token`; si hay `TGC_BOT_TOKEN` en el
entorno se usa sin preguntar. El prompt interactivo del token **oculta la
entrada** (`getpass`).

## 13. `tests/` + `scripts/` (owner: tests)

- `tests/fake_bot_api.py`: servidor HTTP local (stdlib) que implementa la Bot
  API usada: `getMe`, `getUpdates` (long-poll con condición, offset, timeout),
  `sendMessage`, `editMessageText`, `editMessageReplyMarkup`, `deleteMessage`,
  `answerCallbackQuery`, `sendChatAction`, `sendDocument/Photo/Video/Audio/Voice`,
  `getFile`, `setMyCommands`, `deleteWebhook`, `getWebhookInfo`. Control desde
  tests: `FakeBot` con `.token`, `.base_url`, `.send_text()`, `.click(data)`,
  `.send_document(bytes, name)`, `.wait_sent(predicate, timeout)`, `.sent`,
  `.inject_error(method, code)`, `.close()`.
- Tests: unitarios (crypto/config/history/formats/menus/qr/lanpair) e
  integración E2E lanzando `python -m telegram_cli` como subproceso con
  `TGC_HOME` y `TGC_API_BASE` del fake. Deben cubrir: link token+deep-link,
  one-time/already_linked, seguridad de owner, send texto/archivo, ask con
  opciones y con texto libre, timeout, cancel, menú encadenado con back,
  formulario, notify, inbox, IPC concurrente, recuperación tras reinicio.
- `scripts/demo_offline.py`: demo reproducible (fake bot + "usuario" simulado)
  que imprime la transcripción completa.
- `scripts/e2e_live.py`: prueba real opcional con `TGC_BOT_TOKEN` (se salta si
  falta), documentada en el README.

## 14. Propiedad de archivos (evitar conflictos de escritura)

| owner | archivos |
|---|---|
| Lead | `protocol.py`, `__init__.py`, `pyproject.toml`, `.gitignore`, `AGENTS.md`, `PLAN.md`, `docs/ARCHITECTURE.md`, `README.md` |
| core | `errors.py`, `config.py`, `crypto.py`, `api.py`, `history.py`, `transport.py`, `daemon.py`, **`tunnel.py`** |
| link | `qr.py`, `linker.py`, `lanpair.py`, `docs/LINKING.md` |
| interact | `formats.py`, `menus.py`, `docs/INTERACTION.md` |
| cli | `cli.py`, `__main__.py`, `telegram_cli/skill/SKILL.md`, `docs/USAGE.md` |
| plugins | `plug_install.py`, `telegram_cli/plugins/**`, `docs/TUNNEL.md` |
| tests | `tests/**`, `scripts/**`, `docs/TEST_REPORT.md` |

Nadie escribe fuera de su lista. `README.md` lo escribe el Lead al final.
