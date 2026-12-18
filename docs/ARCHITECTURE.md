# Arquitectura — `telegram-cli`

Documento técnico para quien mantiene el proyecto. El contrato entre módulos está
en [`docs/INTERFACES.md`](INTERFACES.md); el plan de producto en
[`PLAN.md`](../PLAN.md).

## 1. Vista general

```
agente/script ──tgc subcomando──► Client IPC ──NDJSON/TCP──► Daemon ──HTTPS──► Bot API
                                     (efímero)                 (único)            │
                                                                                 ▼
                                                                           tu móvil (owner)
```

El **daemon** es el único proceso que habla con Telegram. Los subcomandos `tgc`
son clientes efímeros: se conectan, piden una operación, imprimen el resultado y
salen. Esto permite concurrencia (dos agentes, `ask` + `send` a la vez) sin
provocar `409 Conflict` de `getUpdates`, y permite que un `ask` sobreviva aunque
el proceso del agente que lo lanzó muera (con `--no-wait` + `tgc wait`).

## 2. Ciclo de vida de un comando

1. `tgc` resuelve `TGC_HOME` (`--home` › env › `~/.tgc`), asegura dirs y migra el
   layout v1.0 (`link.json`) si hiciera falta.
2. Carga `settings.json` y compone las credenciales:
   `key.token` (token del bot) + `secrets.json` (sesión/owner). Si el comando
   requiere sesión y no hay owner → error `not_linked` (exit 4).
3. Se conecta al daemon (`runtime/daemon.json`: host, puerto, secreto). Si no
   está y `actions.auto_start_daemon` (o falta `--no-daemon`) → `spawn_daemon()`
   detached y espera `ping` hasta 20 s.
4. Envía `{"id": "...", "op": "...", "params": {...}}` tras autenticar con la
   primera línea `{"auth": "<secreto>"}`.
5. Consume líneas `{"id","event","data"}` hasta `done`/`error`; imprime humano o
   JSON; traduce errores a exit codes.

### Autenticación en dos pasos (v1.1)

```
tgc set token    ──►  ~/.tgc/key.token      (token del bot; 0600)
                          │  (plano por defecto | blob AES-GCM con --encrypt)
tgc login        ──►  ~/.tgc/secrets.json   (sesión: owner destino + bot + pairing)
                          │  (NUNCA contiene el token, solo su fingerprint)
tgc login --method lan --join  ──►  recibe ambos por canal cifrado X25519/AES-GCM
```

`config.load_link()` es la vista compuesta que consumen daemon y linker
(`LinkInfo` con `token_enc` + `owner` + `pairing`), de modo que el resto del
sistema no cambia entre v1.0 y v1.1. `tgc link` sigue existiendo como atajo que
ejecuta ambos pasos.


## 3. Daemon

Hilos:

| hilo | función |
|---|---|
| principal | `IPCServer.serve_forever()` + señales (SIGINT/SIGTERM) |
| poller | `getUpdates` long-poll con offset persistido, filtro y ruteo |
| sender | cola de envío con reintentos, split de textos, adjuntos |
| conexión IPC | uno por cliente (`ThreadingTCPServer`, `daemon_threads`) |
| timeouts | temporizador por `ask`/`ask_start` pendiente |

Estado en `state.json` (escritura atómica): `update_offset`, `msg_map`
(`chat:mensaje → request_id` para free-text por reply), `asks` pendientes
(persistidas para sobrevivir un reinicio), cola de respuestas de `ask_start`,
índice de `inbox` y **cola `messages[]`** con los mensajes del owner que el agente
lee con `tgc inbox` (tope 200, dedupe por id y persistida en cada captura).
`secrets.json` guarda la sesión (owner=cuenta destino, bot,
método, `api_base`) y el pairing en curso; el token vive en `key.token` (0600,
plano o cifrado); `settings.json` la configuración; la clave local AES vive en
`key` (0600) y solo se crea si hay secretos cifrados.

Ruteo de un update entrante:

```
getUpdates → ¿chat privado? ──no──► ignorar (o grupos si allow_groups)
                     │sí
              ¿es el owner (o allowed_user_ids)? ──no──► ignorar + audit
                     │sí
        ┌────────────┴─────────────┐
   callback_query               message
        │                          │
   data = "tgc:<rid>:<idx>"   /start|/help|/status|/cancel
        │                     reply a un ask → answer
   ¿rid propio (ask)?         ask único con free_text → answer
   sí→ resolver ask           ¿trae adjuntos? → inbox/download
   no→ push a suscriptores    resto → cola `messages[]` (tgc inbox)
                              (menú/formulario lo consume el CLI)
```

Siempre se responde `answerCallbackQuery` (aunque sea vacío) para que el botón
del móvil deje de girar, incluso si el emisor ya no está escuchando.

### Preguntas encadenadas (v1.2)

`tgc ask` puede llevar una **secuencia** de preguntas (`--next …`) en una sola
operación del daemon. El registro de asks guarda la cadena completa (preguntas,
índice actual, respuestas y buffers de multi), de modo que:

- el daemon envía la pregunta `i/n` como mensaje propio con teclado (opciones +
  "✍️ Otra respuesta" + "✖ Cancelar"; en multi también "✅ Listo");
- al responderse, **edita ese mensaje** (sin teclado, mostrando la elección) y
  envía la siguiente; no hay carrera entre preguntas porque todo ocurre en el
  hilo del poller y con un único registro por `request_id`;
- **siempre** se admite texto libre: cualquier mensaje del owner (sin `/`)
  mientras hay una pregunta pendiente es su respuesta; `cancelar`/`cancel` o
  `/cancel` abortan la cadena conservando lo ya respondido;
- timeout por pregunta (`AskQuestion.timeout` > global) y `total_timeout` de
  cadena; `ask_start`/`ask_result` guardan el resultado final completo en
  `state.json` para `tgc wait`.

El resultado (`AskResult`) incluye `responses[]` con una entrada por pregunta y
mantiene los campos `value/label/text` de la primera para compatibilidad con
scripts de una sola pregunta.

### Servidor local y recepción de mensajes (v1.4)

El daemon es el **servidor local** del producto y se arranca solo con el primer
comando (`transport.spawn_daemon`); `tgc server` lo arranca explícitamente,
`tgc server status` consulta su estado, `tgc server restart` lo para y lo vuelve
a arrancar conservando `state.json` (cola de mensajes, asks y `update_offset`) y
`tgc server shutdown` lo apaga. Los alias `tgc serve`/`tgc stop` se mantienen.

Lo que llega y **no** consume un comando del bot ni un `ask`/`menu` pendiente se
guarda en la cola `messages[]` de `state.json` (texto/caption, adjuntos ya
descargados y contexto de `reply_to` resuelto contra el historial). El agente la
lee con `tgc inbox list/get/wait`; `message_wait` es un long-poll que bloquea en
una `Condition` sobre `state_lock` (tope 1 h) y devuelve el mensaje más antiguo
sin leer. Así la recepción **no depende de ningún proceso del agente**: si el
agente no está, los mensajes esperan en la cola persistida.

### Mini app y formularios web (v1.2)

`tgc setup-app` es un tercer paso **opcional** de la autenticación. El daemon
detecta la IPv6 global **estable** de la máquina (descarta las temporales de
privacidad), construye un nombre wildcard
(`2001-db8-...-1.sslip.io` o `nip.io`) y levanta dentro del mismo proceso un
servidor HTTP(S) (`telegram_cli/miniapp.py`). El servidor sirve la página `/`
con un código de 4 dígitos (TTL 10 min, 5 intentos) y, al verificarlo, escribe
`available: true` en `~/.tgc/miniapp.json`. En los arranques posteriores del
daemon, la mini app se levanta sola si estaba disponible.

```
owner ──HTTP(S)──► MiniAppServer (daemon) ──► /form/<id>
                        │                         │
                   / (código)                webform.deploy_form/submit_response
                        │                         │
                ~/.tgc/miniapp.json        ~/.tgc/form/<id>/...
```

Los formularios se crean con `tgc webform` (flags o `--json-input`) y se
guardan bajo `~/.tgc/form/<id>/` (`json-form`, `manifest.json`, `state.json`,
`access.json`, `assets/`, `responses/`). El servidor sirve la página HTML, el
JSON, el estado y los assets; `/responses/*` exige un token privado por
formulario. Las respuestas se validan en el servidor, se guardan con
`submission_id` idempotente y descuentan usos de forma atómica. El navegador
mantiene un borrador local, reintenta el envío con el mismo id y consulta
`state.json` para detectar cierre/cancelación. El daemon aloja el servidor, pero
el mensaje con el enlace al chat lo envía la CLI mediante `Op.SEND`, después de
crear el formulario.

El puerto web se publica en la IPv6; el firewall/router debe permitirlo. HTTPS
es opcional con certificado manual (`--tls-cert`/`--tls-key`) y automático con
`--https`: `telegram_cli/acme.py` implementa ACME v2 HTTP-01 contra Let's
Encrypt, levanta un servidor temporal en el puerto 80, valida el hostname y
guarda la cadena y la clave en `~/.tgc/tls/<host>/`. El daemon renueva al
arrancar y desde un hilo `tgc-app-renew` cada 12 h cuando quedan <=20 días. HTTPS
es lo que acepta BotFather para una Mini App (botón `web_app`) y habilita
captura en vivo de cámara/micrófono y geolocalización; con HTTP esos campos usan
archivo/manual. En Windows, una regla *Block* explícita para `python.exe` impide
el puerto 80 (ACME) y el web aunque existan reglas *Allow*.

BotFather no expone a tgc ninguna API ni aviso cuando se registra la Mini App.
La inicialización posterior ocurre al abrir la URL desde Telegram: el cliente
agrega al hash `tgWebAppData` con `initData` firmado por Telegram. La página
(`INIT_JS`) lo envía a `POST /api/telegram-init`; el servidor valida el
HMAC-SHA-256 oficial con el token del bot, exige que `user.id` sea el owner y
`auth_date` reciente, y marca `available: true` sin usar el código de 4 dígitos.
El daemon inyecta el token (descifrado en memoria) y el owner en cada
`MiniAppServer`. Las páginas de formulario ya desplegadas incluyen el mismo
script cuando la app no está asociada, así que abrir su botón `web_app` también
la inicializa. Al reiniciar, el servidor web se abre si `miniapp.json` está
configurado aunque no esté disponible, para que esa auto-inicialización siga
funcionando; el código de 4 dígitos es solo en memoria y se usa como respaldo
desde un navegador normal.

## 4. Protocolo IPC
- NDJSON UTF-8, una línea = un mensaje, máximo 1 MiB.
- Primera línea del cliente: `{"auth":"<secreto>"}`. 3 fallos → cierre.
- Petición: `{"id":"<rid>","op":"<Op>","params":{...}}`.
- Eventos: `{"id":"<rid>","event":"accepted|sent|update|progress|answer|timeout|cancelled|subscribed","data":{...}}`.
- Fin: `{"id":"<rid>","event":"done","data":{...}}` o
  `{"id":"<rid>","event":"error","data":{"code":5,"message":"..."}}`.
- `subscribe` mantiene la conexión abierta y recibe `update` (mensajes/callbacks
  del chat) y `ping` cada 20 s; es la base de los motores de menú/formulario que
  corren en el proceso CLI.
- El puerto es efímero y se publica en `runtime/daemon.json` tras el bind; si el
  archivo está huérfano (PID muerto) se descarta.

Ejemplo de sesión (`ask`):

```
C: {"auth":"…"}
C: {"id":"r1","op":"ask","params":{"text":"¿Desplegar?","options":[{"label":"Sí","value":"si"},{"label":"No","value":"no"}],"timeout":600}}
S: {"id":"r1","event":"accepted","data":{"request_id":"ab12cd34","message_id":42}}
   … el owner pulsa «Sí» …
S: {"id":"r1","event":"answer","data":{"value":"si","text":"Sí","by_username":"yo"}}
S: {"id":"r1","event":"done","data":{"status":"answered","value":"si","elapsed":3.2}}
```

## 5. Autenticación (máquina de estados v1.1)

```
sin_token ──set token──► token_guardado ──login──► logueado
                              │                     │
                              │                     ├──logout────► token_guardado
                              │                     └──logout --all──► sin_token
                              ├──login --method lan --join──► logueado (token+sesión cifrados)
                              └──login --force──► backup/ ──► logueado de nuevo
```

`set token` solo escribe `key.token`; `login` solo escribe `secrets.json`.
`setup-app` es un paso posterior **opcional**: no cambia las credenciales de
Telegram, solo agrega `~/.tgc/miniapp.json` tras verificar el código. El
login usa el mismo pairing one-time que la v1.0 (código hasheado, TTL, intentos,
solo chat privado) y fija `session.owner` = cuenta destino. `link` ejecuta ambos
pasos (compatibilidad).

## 6. Seguridad

| Elemento | Protección |
|---|---|
| Token del bot | `key.token` 0600; por defecto en claro (como `~/.ssh`) y opcionalmente AES-256-GCM (`tgc set token --encrypt`); `doctor` avisa si está en claro |
| Sesión | `secrets.json` 0600: owner/bot/fingerprint; **nunca** el token |
| Daemon | bind `127.0.0.1` + secreto de 32 B por sesión IPC |
| Autorización | sólo `owner.user_id` (y `security.allowed_user_ids`); grupos off por defecto |
| Códigos de vinculación | hash SHA-256, TTL 10 min, 5 intentos, un solo uso |
| LAN pairing | X25519 efímero + HKDF-SHA256 (código como PSK) + AES-GCM; sin `cryptography` se rechaza |
| Logs/historial | `crypto.redact()` enmascara tokens antes de escribir |
| Archivos | límite de subida (`max_upload_mb`, 50 MB API pública) y descarga (`max_download_mb`), nombres saneados |
| URI de QR (método `qr`) | secreto de 256 bits en la URL, single-use, TTL, sólo LAN |
| Backups | `backups/<ts>/{key.token,secrets.json}` con 0600 en `--force`/`logout` |
| Mini app | Código de 4 dígitos hasheado, TTL 10 min, 5 intentos; `miniapp.json` solo guarda `available`/URL; el puerto se abre solo tras `setup-app` |
| HTTPS automático | Cuenta, clave y certificado ACME se guardan con 0600; `--https` implica aceptar los términos de Let's Encrypt; HTTP-01 requiere el puerto 80 accesible |
| Auto-inicialización Telegram | `initData` se valida con HMAC-SHA-256 y el token del bot; solo el owner; `auth_date` dentro de 1 h; nunca se registra el `initData` |
| Formularios web | `/responses/*` exige token 256 bits; markdown/HTML escapados; assets con `asset://`, `http(s)` o `/form/...`; archivos con nombre saneado y tope de MB |

Lo que **no** cubre el producto: malware con tu sesión de usuario (podría leer
`key.token` si no está cifrado), teléfono comprometido, servidores de Telegram, y
LAN hostil (el método `qr` usa HTTP en LAN: úsalo sólo en redes de confianza;
`lan` sí va cifrado).

## 7. Fallos y recuperación

| Escenario | Comportamiento |
|---|---|
| Daemon caído | El CLI lo relanza (salvo `--no-daemon`) y reintenta una vez |
| Daemon doble | Lock de instancia + `409` → exit `EXIT_DAEMON` con mensaje claro |
| Falta el token | `login` → exit 4 con pista `tgc set token`; `send`/`ask` → exit 4 |
| Token revocado | `getMe` falla → exit 7 y `doctor` sugiere `tgc set token` de nuevo |
| Ya logueado | `login` → exit 9; `--force` hace backup y re-loguea |
| `key.token` en claro | Aviso en `doctor`; `tgc set token --encrypt` lo cifra |
| `link.json` de v1.0 | Migración automática a `key.token`+`secrets.json`; original a `link.json.migrated` |
| Mensaje muy largo | `formats.split_message` corta en párrafos/fences |
| Markdown inválido | Se reenvía como texto plano (fallback) |
| Foto/vídeo con formato raro | `api.send_media` degrada a `document` |
| `ask` sin respuesta | Timeout → `AskResult(status="timeout")`, exit 3 |
| Reinicio con asks abiertos | Se restauran desde `state.json`; si expiraron se cancelan |
| Consola cp1252 | Escritura tolerante + QR ASCII; nunca `UnicodeEncodeError` |
| Sin Pillow/PyYAML/cryptography | Degradación avisada, funcionalidad principal intacta |
| Mini app no verificada | `app.available:false`; `webform` falla con salida clara y pista `tgc setup-app` |
| Puerto web ocupado o IPv6 ausente | `setup-app` falla con mensaje; no tumba el daemon ni el polling |
| Mini app reiniciada | Se vuelve a abrir el servidor con la misma config; los formularios y respuestas viven en disco |
| Formulario agotado/cancelado | `state.json` en `completed`/`cancelled`; `tgc webform --id` reinicia el ciclo conservando respuestas |
| Puertos 80/8787 bloqueados por firewall | `--https` falla en HTTP-01 (`timeout during connect`) o el enlace no es accesible desde internet; `warnings` y el error indican permitir TCP 80/8787 y revisar reglas *Block* de Python |
| Certificado ACME por vencer | El daemon lo renueva al arrancar y cada 12 h cuando quedan <=20 días; si falla, conserva el vigente y avisa |

## 8. Puntos de extensión

- **Nueva vía de autenticación**: implementar el flujo en `linker.py` y, si es de
  red, el transporte en `lanpair.py`; el resto (owner binding, one-time,
  `key.token`/`secrets.json`) se reutiliza.
- **Nuevo tipo de pregunta**: `protocol.FormQuestion.type` + render en
  `menus.FormEngine` (la validación es declarativa por regex).
- **Nuevas plantillas de notificación**: `settings.templates` o
  `formats.DEFAULT_TEMPLATES`.
- **Bot API local** (archivos hasta 2 GB): `tgc set token --api-base http://127.0.0.1:8081`
  o `tgc link --api-base …`; el cliente ya es agnóstico de la base.
- **Nuevos comandos**: `cli.py` (parser + `capabilities`) y actualizar
  `telegram_cli/skill/SKILL.md`.
