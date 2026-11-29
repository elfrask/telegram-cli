# LINKING — autenticación en dos pasos y vinculación con Telegram (v1.1)

> Ámbito: `telegram_cli/linker.py`, `telegram_cli/qr.py`, `telegram_cli/lanpair.py` y
> el almacenamiento de credenciales de `telegram_cli/config.py`.
> Contrato: [`docs/INTERFACES.md`](INTERFACES.md) §1, §8-10, §12.

`tgc` separa **el token del bot** (paso 1, `tgc set token`) de **la cuenta destino**
(paso 2, `tgc login`). El bot envía los mensajes; el *owner* es el usuario de
Telegram que los recibe y el único que puede interactuar con el daemon.

```
~/.tgc/                     (override: --home DIR > TGC_HOME > ~/.tgc)
├── key.token               # PASO 1: token del bot (texto plano 0600 o blob AES-256-GCM)
├── secrets.json            # PASO 2: sesión {owner, bot, api_base, pairing} SIN token
├── backups/<ts>/           # copia de key.token+secrets.json antes de --force/logout
├── settings.json  state.json  history.jsonl  key
├── runtime/daemon.json  logs/daemon.log
├── inbox/<fecha>/  pairing/
└── link.json.migrated      # layout v1.0 migrado automáticamente
```

## 1. Flujo de dos pasos

### Paso 1 — `tgc set token` (solo el bot)

```powershell
# El token se pide de forma oculta si no se pasa; también vale TGC_BOT_TOKEN.
tgc set token
tgc set token "123456:ABC..." --api-base "https://api.telegram.org"
tgc set token --encrypt          # AES-256-GCM con la clave local (~/.tgc/key, 0600)
tgc set token --no-encrypt       # fuerza texto plano (por defecto)
tgc set token --no-verify        # guarda sin llamar a getMe (offline/CI)
```

* Valida el token con `getMe` (salvo `--no-verify`), escribe `key.token` (0600) y
  el `api_base` en `secrets.json`. **NO crea sesión**: no hay owner todavía.
* Modo del token: **texto plano 0600 por defecto** (mismo modelo que
  `~/.ssh`/`~/.aws/credentials`); `--encrypt` guarda un blob
  `{"v":1,"alg":"aes-256-gcm","nonce":...,"data":...}`. `--encrypt`/`--no-encrypt`
  fuerzan el modo; sin flag se conserva el actual.
* Si no existe `cryptography`, `--encrypt` degrada a texto plano **avisando**.
* Si ya había una sesión de **otro bot**, se conserva pero se emite un warning.
* Salida JSON: `{ok, bot{id,username,name}, token_file, encrypted, fingerprint, warnings}`.
  El token **nunca** se imprime.

### Paso 2 — `tgc login` (la cuenta destino)

```powershell
tgc login                          # método code (defecto): deep link + código + QR
tgc login --method code --no-qr    # terminal sin UTF-8: código a mano
tgc login --method qr              # QR del deep link
tgc login --method lan --join --code ABCD2345      # recibir sesión de otro equipo
tgc login --method lan --serve --yes               # publicar la sesión actual
tgc login --force                  # re-loguear (backup en backups/<ts>/)
```

1. Toma el token de `--token`/`TGC_BOT_TOKEN` o de `key.token`; sin token →
   `not_linked` (exit 4) con la pista `tgc set token`.
2. Valida `getMe` y escribe `api_base` si se pasó `--api-base`.
3. Si ya hay `session.owner` y no `--force` → `already_linked` (exit 9). Con
   `--force` hace **backup en `backups/<ts>/`** (key.token + secrets.json) y
   re-loguea.
4. Genera un **código de un solo uso** de 8 caracteres y muestra deep link
   `https://t.me/<bot>?start=<CODIGO>` + QR + `Código de vinculación: XXXXXXXX`.
5. El usuario envía `/start CODIGO` al bot desde su cuenta (chat privado). Solo
   entonces se escribe `secrets.json → session` con el `owner`, el `bot`, el
   `method`, `logged_in_at`, `token_fingerprint` y `token_encrypted`.
6. `key.token` **no se reescribe** salvo que se pase un token explícito distinto.

`tgc login --method lan` delega en `Linker.link_lan` (ver §3.4): `serve` requiere
sesión (publica token+owner) y `join` recibe y escribe key.token+secrets.json.

### Atajo compat: `tgc link`

```powershell
tgc link --token "123456:ABC..."     # = validate + set token + login
tgc link                             # usa el token ya guardado en key.token
tgc link --method code|qr|lan ...
tgc link --force
```

Mantiene los flags y el JSON de v1.0 (`logged_in`, `owner`, `deep_link`,
`pairing_code`, `qr_ascii`, `url`, …), pero escribe en el layout v1.1.

### Cerrar sesión

```powershell
tgc logout                 # para el daemon, backup y borra SOLO la sesión (owner)
tgc logout --all           # ídem + borra key.token  (= tgc unlink)
tgc unlink                 # compat: = logout --all
tgc unlink --keep-token    # compat: = logout
```

`logout` es idempotente: sin sesión devuelve `{logged_out:false}` sin error.
Siempre intenta backup previo en `backups/<ts>/` (global o por sesión).

## 2. Qué se persiste y qué no

| se guarda | dónde | notas |
|---|---|---|
| token del bot | `key.token` | **plano 0600** por defecto; blob AES-256-GCM con `--encrypt` |
| clave local 32 B | `key` | 0600, solo si algo va cifrado |
| sesión | `secrets.json → session` | `owner{user_id,chat_id,username,first_name}` + `bot{id,username,name}` + `method` + `logged_in_at` + `api_base` + `token_fingerprint` + `token_encrypted` |
| pairing en curso | `secrets.json → pairing` | **solo** `code_hash` (sha256), `expires_at`, `attempts`, `method`, `consumed` |
| backup | `backups/<UTC ts>/` | `key.token` + `secrets.json`, 0600 |
| offset del `/start` | `state.json → update_offset` | el daemon no reprocesa la confirmación |
| QR PNG efímero | `pairing/tgc-qr-*.png` | se limpia solo (>24 h) |

**Nunca se persiste ni se loguea:** el token dentro de `secrets.json` (solo el
fingerprint), el código de pairing en claro (solo el hash), el secreto de la
página LAN, las claves X25519 efímeras ni el `psk` del canal LAN. Todo texto
logueable pasa por `crypto.redact()`.

## 3. Las cuatro vías de login

Todas acaban igual: sesión escrita en `secrets.json` (owner + bot, sin token).
Todas son de **un solo uso** y aceptan `/start CODE`, `/link CODE` o un mensaje
que contenga el código, **solo en chat privado** y nunca de un bot.

### 3.1 Código / deep link (por defecto)

`tgc login` (o `tgc login --method code`). El código son 8 caracteres del
alfabeto sin ambigüedad (`ABCDEFGHJKMNPQRSTUVWXYZ23456789`), TTL
`settings.security.pairing_ttl` (600 s) y máximo
`settings.security.pairing_max_attempts` intentos (5). Al agotarse o caducar, el
pairing queda anulado. Un `/start` sin código no gasta intentos.

### 3.2 QR del deep link

`tgc login --method qr` (o `--no-qr` para no dibujarlo). El QR codifica el deep
link; el código se muestra igualmente para copiarlo.

### 3.3 Página LAN desde el móvil (`Linker.link_qr`, API)

> Nota v1.1: el CLI de dos pasos ya no expone el flujo de la página LAN (el token
> entra por `tgc set token`). `Linker.link_qr(...)` se mantiene por compatibilidad
> e integraciones: captura el token desde el móvil, lo guarda en `key.token` y
> hace login. `tgc link --method qr` muestra solo el QR del deep link.

`Linker(paths).link_qr(api_base=None, force=False, timeout=None, on_pairing=...)`

1. Levanta un servidor HTTP **efímero** en la LAN: ruta con **secreto de
   256 bits**, puerto efímero, TTL **600 s**, **un único POST**, y se apaga al
   usarse. La URL se entrega en el `on_pairing` provisional antes de esperar.
2. El usuario abre esa URL en el móvil (misma WiFi) y pega el token; la página lo
   valida con `getMe` en ese POST. Un token inválido **no consume** la página.
3. Tras validarlo, guarda `key.token` + `api_base`, muestra el deep link + QR +
   código y espera al owner como en §3.1.
4. La página de éxito muestra el enlace al bot y el `/start CODIGO`.

Es HTML+JS sin dependencias externas. En un *contexto seguro* (HTTPS/localhost)
el navegador cifra el token con AES-GCM de WebCrypto; en HTTP sobre IP de LAN los
navegadores **no exponen WebCrypto** y el POST va en claro dentro de la WiFi (ver
§4).

### 3.4 LAN P2P (`tgc login lan --serve|--join`)

En el equipo que **ya tiene sesión**:

```powershell
tgc login lan --serve --yes            # --yes = aprobar automáticamente
tgc login lan --serve --yes --code ABCD2345
```

* Beacon UDP cada 2 s (puerto **45454**, override `TGC_LAN_PORT`) por broadcast y
  por `127.0.0.1` (tests).
* TCP con handshake **X25519 + HKDF-SHA256** (salt = nonces, `info=tgc-lan-pair`,
  `psk` = código de un solo uso) y frames **AES-GCM**. Sin `cryptography` el canal
  se rechaza (`LanPairError("crypto")`): **nunca** se transfiere en claro.
* Aprobación explícita en el terminal (o `--yes`), 3 intentos de código, timeouts
  de 5 s. Tras transferir, el host **no debe** arrancar su daemon (409).
* El `join` escribe token+sesión en el layout v1.1 y `tgc link lan join` (compat)
  hace lo mismo.

En el equipo nuevo:

```powershell
tgc login lan --join --code ABCD2345
tgc login lan --join --code ABCD2345 --peer 192.168.1.42:51234   # si UDP está bloqueado
```

## 4. Modelo de amenaza y límites

**Token en reposo (cambio v1.1)**

* Por defecto `key.token` es **texto plano con permisos 0600**: protege contra
  otros usuarios del sistema, no contra root/administrador ni contra un backup
  del disco. **Recomendado `tgc set token --encrypt`**: AES-256-GCM con una clave
  local de 32 B en `~/.tgc/key` (0600). `tgc doctor` avisa si está en claro.
* Sin `cryptography`, `--encrypt` degrada a texto plano con un warning claro.
* `secrets.json` **nunca** contiene el token: solo `token_fingerprint` y
  `token_encrypted`; sirve para diagnóstico y para detectar desincronizaciones.
* Los backups de `backups/<ts>/` heredan el modo del token (si estaba cifrado,
  queda cifrado con la misma clave local).

**Códigos de pairing**

* Un solo uso, TTL corto, solo se persiste el hash sha256, comparación en tiempo
  constante y límite de intentos: no sirven para autenticarse después del login
  (el daemon solo acepta al `owner`/`allowed_user_ids`).
* Un pairing a medias no deja sesión: `secrets.json.session` sigue `null`.

**Página HTTP LAN (`link --method qr`)**

* Asume **LAN de confianza**: no hay TLS. Mitigaciones: secreto 256 bits en la
  ruta, un único POST, TTL 600 s, `Cache-Control: no-store`,
  `Referrer-Policy: no-referrer`, sin logs y apagado al usarse.
* El token viaja en el cuerpo del POST; en HTTP sobre IP de LAN puede ir en claro
  (WebCrypto no existe fuera de contexto seguro). No usarla en redes públicas;
  en ese caso preferir `set token` local o `login lan` (cifrado extremo a extremo).
* La URL con el secreto no se loguea; si se filtra mientras la página vive, un
  atacante en la LAN podría intentar el primer POST (un token inválido no consume
  la página).

**Canal LAN P2P (`login lan`)**

* Confidencialidad e integridad: X25519 + HKDF-SHA256 + AES-GCM con AAD; sin
  `cryptography` se rechaza (cero fallback en claro).
* Huella (sha256 del `instance_id`) en beacon y handshake; no es PKI: un atacante
  activo puede suplantar un beacon, pero sin el código de un solo uso no puede
  completar el canal ni descifrar la sesión/token.
* Aprobación humana en el host; tras transferir debe pararse su daemon (409).

**Un solo poller por bot**

Telegram solo permite un `getUpdates` a la vez: si el daemon corre durante el
login, `getUpdates` devuelve **409**. El linker detiene el daemon antes de su
propio polling (`stop_daemon_if_running`) y traduce el 409 a
`LinkError("conflict")`.

## 5. Migración desde v1.0 y recuperación

**Migración automática** (idempotente, al primer comando):

* Origen: `link.json` en el home actual, o `~/.telegram-cli/link.json` si
  `TGC_LEGACY_HOME` está definido (o si el home no es explícito). Los tests con
  `TGC_HOME` **nunca** leen el `~/.telegram-cli` real.
* `token_enc` → `key.token` preservando el cifrado (AES se mantiene; `plain-b64`
  pasa a texto plano); `owner/bot/api_base/pairing` → `secrets.json`.
* El original se renombra a `link.json.migrated`. Si ya hay `key.token` o
  `secrets.json`, no se toca nada.

**Recuperación**

```powershell
tgc status --json        # logged_in, session, token_present, token_encrypted, paths
tgc doctor --json        # permisos/modo del token, sesión, home
tgc set token --encrypt  # rotar token y cifrarlo (conserva la sesión; luego login)
tgc login --force        # re-loguear (backup en backups/<ts>/)
tgc logout --all         # borrar sesión y token (nuevo setup desde cero)
```

* **Código caducado/fallido:** repetir `tgc login` (código nuevo).
* **`already_linked` al loguear:** `--force` (backup) o `tgc logout` primero.
* **Token rotado en @BotFather:** `tgc set token` + `tgc login --force`; o
  `Linker.rotate_token(nuevo)` (API, conserva owner si es el mismo bot).
* **Clave local perdida/cambiada:** `key.token` cifrado no se puede descifrar
  (`not_linked` con pista); repetir `tgc set token [--encrypt]` + `tgc login`.
* **409 conflict:** `tgc stop` y reintentar.
* **LAN sin peer:** misma WiFi, UDP 45454 libre, `TGC_LAN_PORT` igual, o `--peer`.

Exit codes (`protocol.EXIT_*`): `already_linked`/`conflict` → 9, `bad_token` → 7,
`timeout` → 3, `denied` → 6, `not_linked` → 4, `lan` → 1.

## 6. QR: codificador propio y cómo se valida

`telegram_cli/qr.py` implementa un codificador QR **puro Python** (sin `qrcode`
ni `segno`): modo byte UTF-8, versiones 1-10, ECC L/M/Q/H, Reed-Solomon sobre
GF(256) (0x11D), BCH de format/version, finder/timing/alignment, módulo oscuro y
las 8 máscaras con penalización ISO/IEC 18004. `render_ascii` usa medios bloques
Unicode (`▀▄█`, 1 módulo × 2 filas) o ASCII puro (`##`/`  `, 2 columnas por
módulo); `pick_charset()` degrada a ASCII en consolas cp1252. `render_png` usa
Pillow si está instalado; si falta lanza `QRError` claro y queda el QR ASCII.

**Método de validación independiente** (`.scratch/link/`, ignorado por git):

1. **Decodificador propio** (`qrdecode.py`) sin reutilizar el encoder: tablas RS
   estáticas del estándar, GF(256)/BCH reimplementados, lectura de format/version
   por fuerza bruta, desenmascarado, lectura zigzag, desentrelazado, síndromes RS
   = 0, patrones estructurales, bits de resto a cero y parseo de segmentos.
2. **Round-trip** `encode → decode`: payloads variados (deep links, UTF-8 con
   emoji, 1..271 bytes) × ECL L/M/Q/H × versiones 1-10 × máscaras 0-7.
3. **Contraste externo**: 93 SVG exactos de goQR.me (matriz módulo a módulo) que
   fuerzan cada versión 1-10 y cada ECL. El decoder propio los decodifica
   correctamente y, para los 70 que usan **modo byte puro**, la matriz del encoder
   es **idéntica módulo a módulo** a la referencia con la misma versión/ECL/máscara.
   Las 22 fronteras de capacidad confirman las tablas (versión mínima elegida).
4. **Negativos**: corrupción de módulos (formato/datos) rompe la decodificación;
   textos que no caben y parámetros inválidos → `QRError`.
5. **PNG**: `render_png` → decodificación del PNG (detección de rejilla/escala) →
   mismo texto; también se prueba el fallback sin Pillow.
6. **cp1252**: sin `PYTHONIOENCODING`, `pick_charset()` → `ascii` y salida ASCII
   pura (sin `UnicodeEncodeError`).

Última ejecución: **1788 checks, 0 fallos** (60 estructurales, 1707 round-trips,
73 referencias externas, negativos y PNG). La suite del repo (`tests/test_qr.py`,
con su propio decodificador) también pasa.

La vinculación v1.1 se valida además con:
`tests/test_e2e_link.py` (compat link), `tests/test_e2e_auth.py` (set/login/logout,
migración) y el smoke propio `.scratch/link/test_auth_v11.py` (145 checks, 0 fallos:
set token plano/cifrado, no-verify, warnings de otro bot, login code/force/backups,
logout/--all, on_pairing que falla sin abortar, timeout/intentos/grupo, link_qr,
link_lan serve/join, rotación y migración legacy).

## 7. Reproducir la validación (solo desarrollo)

```powershell
$env:PYTHONIOENCODING = 'utf-8'
python .scratch/link/validate_qr.py        # encoder QR + referencias externas
python .scratch/link/test_lanpair.py       # canal LAN en 127.0.0.1
python .scratch/link/test_auth_v11.py      # set token / login / logout / LAN (fake API)
python .scratch/link/probe_cli_v11.py      # CLI real: set token → login → logout
```
