# LINKING — vinculación de `tgc` con Telegram

> Ámbito: módulos `telegram_cli/qr.py`, `telegram_cli/linker.py` y
> `telegram_cli/lanpair.py`. Contrato: [`docs/INTERFACES.md`](INTERFACES.md) §8-10.
> El daemon y la Bot API no son de este documento; aquí solo se explica cómo el
> CLI consigue un token y un **owner** (dueño del bot), de un solo uso.

## 1. Las cuatro vías

Todas acaban igual: se guarda `link.json` con el **token cifrado** y el **owner**,
y a partir de ahí el daemon puede arrancar. La diferencia es cómo llega el token
y cómo se confirma el dueño.

### 1.1 Por token (recomendado en el mismo equipo)

```powershell
# El CLI pide el token de forma oculta (getpass) si no se pasa por argumento.
tgc link
# o directamente:
tgc link --method token --token "$env:TGC_BOT_TOKEN"
# o leyendo el token del entorno, sin argumentos:
$env:TGC_BOT_TOKEN = "123456:ABC..." ; tgc link
```

1. `getMe` valida el token (si es inválido: `bad_token`, exit 7).
2. Si ya había un bot vinculado y no se pasa `--force`: `already_linked`
   (exit 9). Con `--force` se copia el `link.json` anterior a `link.bak`.
3. El token se cifra con la clave local (`crypto.encrypt_secret`) y se guarda en
   `link.json` (`token_enc`). **Nunca** se guarda en claro ni se imprime.
4. Se genera un código de vinculación de 8 caracteres y se muestra el deep link
   `https://t.me/<bot>?start=<CODIGO>` + QR ASCII (salvo `--method code`).
5. El usuario abre el enlace/pulsa Start o envía `/start CODIGO` al bot desde su
   cuenta. Solo se acepta en **chat privado**.
6. Al recibirlo, se guarda el `owner` y el código se consume.

### 1.2 Por código manual (terminales sin UTF-8 o sin QR)

```powershell
tgc link --method code --token "123456:ABC..."
```

Igual que la vía token, pero no dibuja el QR: imprime el deep link y la línea
exacta `Código de vinculación: XXXXXXXX` para copiarla a mano.

### 1.3 Por QR + página LAN (el token se pega desde el móvil)

```powershell
tgc link --method qr
```

1. El CLI levanta un servidor HTTP **efímero** en la LAN:
   * ruta secreta de 256 bits: `http://<IP-LAN>:<puerto>/<secreto>`;
   * puerto efímero, escucha en las interfaces locales y publica la IP LAN
     detectada (así funciona igual con varias NIC/VPN);
   * TTL de la página: **600 s**;
   * acepta **un único POST**; después la página responde 410 y el servidor se
     apaga.
2. El usuario abre esa URL en el navegador del móvil (misma WiFi) y pega el
   token del bot. La página **no recibe el token por la URL** y el token nunca
   se escribe en logs.
3. El propio CLI valida el token en ese POST con `getMe`. Si es inválido, la
   página muestra el error y **no se consume** (se puede reintentar).
4. Con el token validado, el CLI muestra el deep link + QR + código y espera al
   owner igual que en la vía token.

La página es HTML+JS sin dependencias externas. Si el navegador está en un
*contexto seguro* (HTTPS o `localhost`) cifra el token con AES-GCM de WebCrypto
usando una clave efímera embebida; en HTTP sobre IP de LAN los navegadores
**no exponen WebCrypto**, así que el POST va en claro dentro de la WiFi. Ver
§4 (modelo de amenaza).

### 1.4 LAN P2P (pasar el link de un equipo a otro)

En el equipo que **ya está vinculado**:

```powershell
tgc link lan --serve --yes            # --yes = aprobar automáticamente
tgc link lan --serve --yes --code ABCD2345
```

* Anuncia por UDP (puerto **45454**, override `TGC_LAN_PORT`) un beacon JSON cada
  2 s, por broadcast y por `127.0.0.1` (tests en loopback).
* Espera una conexión TCP, hace handshake **X25519 + HKDF-SHA256** y frames
  **AES-GCM**; la clave se deriva con el **código de un solo uso** (`psk`), así
  que sin el código no se puede descifrar ni falsificar nada.
* Requiere **aprobación explícita** en el terminal del host (o `--yes`); el
  código se muestra antes de esperar al otro equipo.
* 3 intentos de código, timeouts de 5 s por frame. Sin `cryptography` el canal
  LAN se rechaza (`LanPairError("crypto")`): **nunca** se transfiere en claro.
* Tras transferir, el host **no debe** volver a arrancar su daemon: dos pollers
  del mismo bot hacen que Telegram devuelva **409** (`tgc stop`).

En el equipo nuevo:

```powershell
tgc link lan --join --code ABCD2345
# si el descubrimiento UDP no llega (firewall, VLANs):
tgc link lan --join --code ABCD2345 --peer 192.168.1.42:51234
```

1. Descubre peers por UDP y elige (si hay varios y hay TTY, pregunta; si no,
   hay que pasar `--peer IP:PUERTO`).
2. Recibe `{token, api_base, owner, bot_username, bot_id}` cifrado, valida el
   token con `getMe` y escribe su propio `link.json` cifrando el token con la
   clave local de **este** equipo.
3. Si este equipo ya tenía un bot vinculado: `already_linked` (usar
   `tgc unlink` antes).

## 2. Qué se persiste y qué no

Bajo `TGC_HOME` (por defecto `~/.telegram-cli`, en Windows `%USERPROFILE%\.telegram-cli`):

| se guarda | dónde | notas |
|---|---|---|
| token **cifrado** | `link.json → token_enc` | AES-256-GCM con la clave local; sin `cryptography` cae a base64 0600 con warning |
| clave local 32 B | `key` | 0600, se crea al primer uso |
| bot + owner | `link.json` | `bot_id`, `bot_username`, `bot_name`, `api_base`, `linked_at`, `link_method`, `owner{user_id, chat_id, username, first_name, ...}` |
| pairing en curso | `link.json → pairing` | **solo** `code_hash` (sha256), `expires_at`, `attempts`, `method` |
| backup de relink | `link.bak` | solo con `--force` |
| offset del `/start` | `state.json → update_offset` | para que el daemon no reprocese la confirmación |
| QR PNG efímero | `pairing/tgc-qr-*.png` | se limpia solo (>24 h) |

**Nunca se persiste ni se loguea:** el token en claro, el código de vinculación en
claro, el secreto de la página LAN, las claves X25519 efímeras ni el `psk` del
canal LAN. Todo texto logueable pasa por `crypto.redact()`.

## 3. Semántica de un solo uso

* El código de vinculación son **8 caracteres** de un alfabeto sin ambigüedad
  (`ABCDEFGHJKMNPQRSTUVWXYZ23456789`), generados con `secrets`.
* En disco solo queda su **hash sha256**; la comparación es en tiempo constante
  (`crypto.constant_time_eq(crypto.hash_code(candidato), code_hash)`).
* TTL `settings.security.pairing_ttl` (600 s por defecto). Al caducar se borra
  el `pairing` del `link.json`.
* Máximo `settings.security.pairing_max_attempts` intentos (5 por defecto). Al
  agotarse, el código queda anulado y la vinculación falla con `denied`.
* Solo cuenta como intento un mensaje que contenga un token de 8 caracteres;
  un `/start` suelto no gasta intentos.
* Se acepta `/start CODE`, `/link CODE` o cualquier mensaje que contenga el
  código, **solo en chat privado** y **nunca** de un bot.
* Al éxito: el pairing se elimina del `link.json` (consumido), se guarda el
  owner y se envía un mensaje de bienvenida (mejor esfuerzo).
* `link_qr` consume además el **POST** de la página: la URL secreta sirve una
  sola vez; el código de pairing también es de un solo uso.
* `link_lan` consume el código del canal P2P y el host deja de aceptar
  conexiones tras la transferencia.

## 4. Modelo de amenaza y límites

**En reposo**

* El token se cifra con AES-256-GCM y una clave local de 32 B en `key` (0600 en
  POSIX; en Windows, ACL del perfil de usuario). Quien lea `link.json` sin la
  clave no obtiene el token.
* Sin `cryptography` el token se guarda en base64 con permisos 0600 y se avisa
  en el resultado; el QR y la vinculación siguen funcionando. Para cifrado real:
  `pip install "telegram-cli[crypto]"`.
* Los códigos de vinculación son de un solo uso, cortos TTL, hasheados y con
  límite de intentos: no sirven para autenticarse *después* de vincular (el
  daemon solo acepta al `owner`/`allowed_user_ids`).
* Si se filtra `link.bak`, contiene el token cifrado con la misma clave local.

**Página HTTP LAN (`--method qr`)**

* Asume **LAN de confianza**: no hay TLS. Mitigaciones: secreto de 256 bits en la
  ruta (no adivinable), un único POST, TTL 600 s, `Cache-Control: no-store`,
  `Referrer-Policy: no-referrer`, sin logs y apagado del servidor al usarla.
* El token viaja en el cuerpo del POST. En un *contexto seguro* el navegador lo
  cifra con AES-GCM (clave efímera de la página); en HTTP sobre IP de LAN el
  navegador no ofrece WebCrypto y el POST va en claro: un sniffer en la misma
  WiFi podría leerlo durante esa ventana. Por eso: no usarla en redes públicas/
  compartidas, y en ese caso preferir el método token o `link lan` (cifrado).
* La URL con el secreto no se escribe en logs; si se filtra la URL mientras la
  página está viva, un atacante en la LAN podría intentar un POST (el servidor
  solo acepta el primero; un token inválido no consume la página).

**Canal LAN P2P (`link lan`)**

* Confidencialidad e integridad: X25519 + HKDF-SHA256 (`salt` = nonces, `info` =
  `tgc-lan-pair`, `psk` = código) + AES-GCM con AAD. Sin `cryptography` se
  rechaza: nunca hay fallback en claro.
* Autenticidad del peer: huella (sha256 del `instance_id`) anunciada en el
  beacon y repetida en el handshake; el cliente rechaza si no coincide. No es
  una PKI: un atacante *activo* en la LAN podría suplantar el beacon, pero sin
  el código de un solo uso no puede completar el canal ni descifrar el payload.
* El host exige aprobación humana (o `--yes`) y transfiere el token cifrado;
  después debe **detener su daemon** para no duplicar el polling.
* Ambos equipos están en la misma WiFi: el descubrimiento por broadcast UDP es
  visible para la LAN (solo anuncia nombre, puerto y huella; nunca el token).

**Un solo poller por bot**

Telegram solo permite un `getUpdates` a la vez: si el daemon sigue corriendo
durante la vinculación, `getUpdates` devuelve **409 Conflict**. El linker
detiene el daemon si está vivo antes de su propio polling (`stop_daemon_if_running`)
y traduce el 409 a `LinkError("conflict")`. Tras un `link lan --serve` el equipo
origen recibe el aviso de no volver a arrancar el daemon (409).

## 5. Recuperación

```powershell
tgc status --json          # ¿hay link? ¿daemon?
tgc doctor --json          # diagnóstico (token redactado)
tgc unlink --keep-token --yes   # borra solo el owner, conserva el token
tgc unlink --yes                # borra owner + token (+ para el daemon)
tgc link --force --token "123456:ABC..."   # revincular desde cero (guarda link.bak)
```

* **Código caducado o fallido:** volver a ejecutar `tgc link` (genera código
  nuevo). Un pairing a medias queda sin efecto: `link.json` conserva el token
  cifrado pero sin owner y `is_linked` es falso.
* **Token rotado en @BotFather:** `Linker.rotate_token(nuevo)` valida con `getMe`,
  exige que sea el mismo bot y conserva el owner; a nivel CLI, el equivalente
  operativo es `tgc link --force ...` (revincular completo). Tras rotar hay que
  reiniciar el daemon (`tgc stop` + siguiente comando).
* **Clave local perdida/cambiada:** el token guardado no se puede descifrar
  (`not_linked` con hint); hay que revincular.
* **`already_linked` al relinkar:** usar `--force` (guarda `link.bak`) o
  `tgc unlink` primero.
* **409 conflict:** `tgc stop` y reintentar.
* **LAN: no aparece el peer:** misma WiFi, firewall permitiendo UDP 45454 y TCP
  efímero, `TGC_LAN_PORT` igual en ambos, o `--peer IP:PUERTO`.
* **LAN: `crypto`:** instalar el extra `cryptography` (sin él no se permite LAN).

Exit codes de vinculación (`protocol.EXIT_*`): `already_linked`/`conflict` → 9,
`bad_token` → 7, `timeout` → 3, `denied` → 6, `lan` → 1, `not_linked` → 4.

## 6. QR: codificador propio y cómo se valida

`telegram_cli/qr.py` implementa un codificador QR **puro Python** (sin `qrcode`
ni `segno`): modo byte UTF-8, versiones 1-10, ECC L/M/Q/H, Reed-Solomon sobre
GF(256) (polinomio 0x11D), BCH de format/version, finder/timing/alignment,
módulo oscuro y las 8 máscaras con penalización ISO/IEC 18004. `render_ascii`
usa medios bloques Unicode (`▀▄█`, 1 módulo × 2 filas) o ASCII puro (`##`/`  `,
2 columnas por módulo); `pick_charset()` degrada a ASCII cuando la consola no
puede representar los bloques (p. ej. cp1252 en Windows). `render_png` usa
Pillow si está instalado; si falta lanza `QRError` con un mensaje que recuerda
que el QR ASCII siempre funciona.

**Método de validación (independiente, en `.scratch/link/`):**

1. **Decodificador propio** (`qrdecode.py`), escrito sin reutilizar el encoder:
   tablas de bloques RS estáticas del estándar, GF(256) y BCH reimplementados,
   lectura de format/version info por fuerza bruta, desenmascarado, lectura en
   zigzag, desentrelazado, verificación de **síndromes RS = 0**, comprobación de
   patrones estructurales (finder/separadores/timing/alignment/módulo oscuro),
   bits de resto a cero y parseo de segmentos (numeric/alnum/byte/ECI).
2. **Round-trip**: `encode → decode` con decenas de payloads (deep links, UTF-8
   con emoji, textos de 1..271 bytes, saltos de línea) × ECL L/M/Q/H ×
   versiones 1-10 × máscaras 0-7. **1707 round-trips OK**.
3. **Contraste con matrices externas**: se descargaron 93 QR en SVG exacto de
   goQR.me (matriz módulo a módulo, sin ambigüedad de píxeles) para payloads que
   fuerzan cada versión 1-10 y cada ECL. El decodificador propio las decodifica
   correctamente (texto, versión, ECL y máscara) y, para las 70 que usan **modo
   byte puro**, la matriz generada por nuestro encoder es **idéntica módulo a
   módulo** a la de referencia con la misma versión/ECL/máscara. Las 3 restantes
   usan segmentación mixta (alfanumérico+byte) de la referencia: el payload
   decodifica igual, pero la matriz no tiene por qué coincidir (el encoder
   siempre usa un único segmento byte, que es el contrato).
   Además las 22 versiones/ECL de frontera confirman las tablas de capacidad:
   la versión mínima elegida por el encoder coincide con la de la referencia.
4. **Negativos**: corromper un módulo de formato o de datos rompe la
   decodificación (RS/síndromes) en ≥25/30 corrupciones aleatorias; texto que no
   cabe, versión/ECL/máscara inválidas → `QRError`.
5. **PNG**: `render_png` (Pillow) → decodificar el PNG con el decodificador
   propio (detección de rejilla y escala) devuelve el mismo texto. También se
   comprueba el fallback cuando `PIL` no está disponible.
6. **Consola cp1252**: sin `PYTHONIOENCODING`, `pick_charset()` devuelve `ascii`
   y la salida es ASCII puro (sin `UnicodeEncodeError`).

Resultado de la última ejecución (`python .scratch/link/validate_qr.py`):
**1788 checks, 0 fallos** (60 estructurales, 1707 round-trips, 73 referencias
externas, negativos y PNG). La suite del repo (`tests/test_qr.py`, con su propio
decodificador independiente) también pasa en verde.

Para reproducir la validación (solo desarrollo, `.scratch/` está ignorado):

```powershell
$env:PYTHONIOENCODING = 'utf-8'
python .scratch/link/validate_qr.py      # encoder QR + referencias externas
python .scratch/link/test_lanpair.py     # canal LAN en 127.0.0.1
python .scratch/link/test_linker.py      # token/QR/LAN contra la Bot API falsa
```
