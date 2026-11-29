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
índice de `inbox`. `secrets.json` guarda la sesión (owner=cuenta destino, bot,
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
   no→ push a suscriptores    (menú/formulario lo consume el CLI)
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

`set token` solo escribe `key.token`; `login` solo escribe `secrets.json`. El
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
| Túnel | solo owner; bridge stdio efímero + socket de control loopback con secreto 0600; registro en `tunnels/` 0600; logs redactados |

Lo que **no** cubre la v1.3: malware con tu sesión de usuario (podría leer
`key.token` si no está cifrado), teléfono comprometido, servidores de Telegram, y
LAN hostil (el método `qr` usa HTTP en LAN: úsalo sólo en redes de confianza;
`lan` sí va cifrado). Los plugins de agente se ejecutan con tus permisos: instala
solo los que vengan de fuentes de confianza.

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
| Túnel: bridge/agente muere | El bridge cierra el túnel (aviso en Telegram) y termina; el agente sigue normal |
| Túnel: daemon se reinicia | Los túneles se cierran con aviso; el plugin puede reabrir con `/tgc-tunnel` |
| Túnel: plugin no instalado | `/tgc-tunnel` no existe en el agente; se resuelve con `tgc plug-install tunnel-<agente>` y recarga |
| Túnel: evento inválido/rate | `tunnel_event` responde `error`/`dropped` sin romper el espejo |
| Consola cp1252 | Escritura tolerante + QR ASCII; nunca `UnicodeEncodeError` |
| Sin Pillow/PyYAML/cryptography | Degradación avisada, funcionalidad principal intacta |

## 7b. Túnel / watch (v1.3)

```
agente (DSH | opencode | pi)
  /tgc-tunnel
      │  (plugin instalado con `tgc plug-install tunnel-<agente>`)
      ▼
  tgc tunnel bridge --agent A --session S      ← stdio NDJSON (eventos ↕ prompts)
      │   ├── socket de control loopback  → `tgc tunnel attach` (terminal)
      │   └── IPC → daemon → Bot API → tu Telegram
      ▼
  ~/.tgc/tunnels/<id>.json   (pid, control_port, secret; 0600)
  ~/.tgc/logs/tunnel-<agente>-<session>.log
```

El plugin vive dentro del agente y traduce su API nativa (eventos de sesión,
streaming del asistente, herramientas) al protocolo NDJSON del bridge; a la
inversa, los mensajes que escribes en Telegram llegan al bridge (`prompt`) y el
plugin los inyecta como mensaje de usuario (`followup`/`session.prompt`/
`sendUserMessage`). El daemon centraliza el render en Telegram y el ruteo de
respuestas, así que el plugin no necesita token ni hablar con la Bot API.

Reglas de diseño: el bridge es efímero (nace y muere con la sesión), el plugin
nunca bloquea al agente (todo en segundo plano y a prueba de fallos), el espejo
se edita en lugar de spamear mensajes nuevos, y el único chat que ve/controla la
sesión es el del owner.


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
