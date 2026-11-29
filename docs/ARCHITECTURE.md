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

1. `tgc` resuelve `TGC_HOME` (`--home` › env › `~/.telegram-cli`), asegura dirs.
2. Carga `settings.json` y `link.json`. Si el comando requiere vinculación y no
   hay owner → error `not_linked` (exit 4).
3. Se conecta al daemon (`runtime/daemon.json`: host, puerto, secreto). Si no
   está y `actions.auto_start_daemon` (o falta `--no-daemon`) → `spawn_daemon()`
   detached y espera `ping` hasta 20 s.
4. Envía `{"id": "...", "op": "...", "params": {...}}` tras autenticar con la
   primera línea `{"auth": "<secreto>"}`.
5. Consume líneas `{"id","event","data"}` hasta `done`/`error`; imprime humano o
   JSON; traduce errores a exit codes.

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
índice de `inbox`. `link.json` guarda el owner y el token cifrado;
`settings.json` la configuración; la clave local vive en `key` (0600).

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

## 5. Vinculación (máquina de estados)

```
sin_link ──token──► token_guardado ──pairing──► vinculado
   │                    │                        │
   │                    └──timeout──► token_guardado (reintentar pairing)
   ├──qr (LAN)──────────┘
   ├──lan join ─────────► (payload cifrado) ──► vinculado
   └──code ─────────────► pairing ──► vinculado
vinculado ──unlink──► sin_link     vinculado ──rotate-token──► vinculado
```

Mientras se vincula, el daemon se detiene: el linker hace su propio `getUpdates`
para recibir `/start <código>`. Sólo se persiste el **hash** del código; el
owner se fija con el primer chat privado que lo presenta correctamente.

## 6. Seguridad

| Elemento | Protección |
|---|---|
| Token del bot | AES-256-GCM con clave local 0600 (`key`), o `plain-b64` con aviso si falta `cryptography` |
| Daemon | bind `127.0.0.1` + secreto de 32 B por sesión IPC |
| Autorización | sólo `owner.user_id` (y `security.allowed_user_ids`); grupos off por defecto |
| Códigos de vinculación | hash SHA-256, TTL 10 min, 5 intentos, un solo uso |
| LAN pairing | X25519 efímero + HKDF-SHA256 (código como PSK) + AES-GCM; sin `cryptography` se rechaza |
| Logs/historial | `crypto.redact()` enmascara tokens antes de escribir |
| Archivos | límite de subida (`max_upload_mb`, 50 MB API pública) y descarga (`max_download_mb`), nombres saneados |
| URI de QR (método `qr`) | secreto de 256 bits en la URL, single-use, TTL, sólo LAN |

Lo que **no** cubre la v1.0: malware con tu sesión de usuario, teléfono
comprometido, servidores de Telegram, y LAN hostil (el método `qr` usa HTTP en
LAN: úsalo sólo en redes de confianza; `lan` sí va cifrado).

## 7. Fallos y recuperación

| Escenario | Comportamiento |
|---|---|
| Daemon caído | El CLI lo relanza (salvo `--no-daemon`) y reintenta una vez |
| Daemon doble | Lock de instancia + `409` → exit `EXIT_DAEMON` con mensaje claro |
| Token revocado | `getMe` falla → exit 7 y `doctor` sugiere `tgc link --method token` |
| Mensaje muy largo | `formats.split_message` corta en párrafos/fences |
| Markdown inválido | Se reenvía como texto plano (fallback) |
| Foto/vídeo con formato raro | `api.send_media` degrada a `document` |
| `ask` sin respuesta | Timeout → `AskResult(status="timeout")`, exit 3 |
| Reinicio con asks abiertos | Se restauran desde `state.json`; si expiraron se cancelan |
| Consola cp1252 | Escritura tolerante + QR ASCII; nunca `UnicodeEncodeError` |
| Sin Pillow/PyYAML/cryptography | Degradación avisada, funcionalidad principal intacta |

## 8. Puntos de extensión

- **Nueva vía de vinculación**: implementar el flujo en `linker.py` y, si es de
  red, el transporte en `lanpair.py`; el resto (owner binding, one-time,
  `link.json`) se reutiliza.
- **Nuevo tipo de pregunta**: `protocol.FormQuestion.type` + render en
  `menus.FormEngine` (la validación es declarativa por regex).
- **Nuevas plantillas de notificación**: `settings.templates` o
  `formats.DEFAULT_TEMPLATES`.
- **Bot API local** (archivos hasta 2 GB): `tgc link --api-base http://127.0.0.1:8081`
  o `settings`/`link.api_base`; el cliente ya es agnóstico de la base.
- **Nuevos comandos**: `cli.py` (parser + `capabilities`) y actualizar
  `telegram_cli/skill/SKILL.md`.
