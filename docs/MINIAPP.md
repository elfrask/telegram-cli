# Mini app y formularios web

`tgc setup-app` es un **tercer paso opcional** de la autenticación. Publica el
servidor web que ya corre dentro del daemon (polling de Telegram + IPC) en la
IPv6 de la máquina y, con `tgc webform`, permite desplegar formularios HTML
completos con runtime solo stdlib. Con `--https` obtiene automáticamente un
certificado de Let's Encrypt para que la URL sea aceptada por BotFather y por el
botón de mini app de Telegram.

```
tgc set token  →  tgc login  →  [tgc setup-app]  →  tgc webform
```

Sin `setup-app` todo el resto de `tgc` sigue funcionando igual. La mini app no se
abre por defecto: solo existe después de ejecutar `tgc setup-app` y queda
asociada al ingresar el código de 4 dígitos o al abrirla desde Telegram tras
registrar la URL en BotFather.

## 1. Asociar la mini app (`tgc setup-app`)

```bash
tgc setup-app
tgc setup-app --json
tgc setup-app --https --json
tgc setup-app --wait --timeout 600
```

El comando:

1. Detecta una IPv6 **global** asignada a la interfaz (o usa `--host`). Si hay
   direcciones temporales de privacidad, prefiere la dirección **estable**;
   las temporales rotan y romperían el DNS y el certificado.
2. Construye un nombre que el chat puede abrir con DNS wildcard:
   `2001-db8-...-1.sslip.io` (o `nip.io`). Para `127.0.0.1`/`::1` usa
   `localhost`. El nombre se puede reemplazar con `--public-host`.
3. Arranca el servidor web en el puerto indicado (por defecto **8787**; `0`
   elige uno libre).
4. Genera un **código de 4 dígitos** y lo muestra junto con la URL. El código
   solo se guarda hasheado, vence a los 10 minutos y admite 5 intentos.
5. Deja el servidor abierto en el daemon, en la ruta principal `/`, esperando la
   verificación. La página incluye además un script de auto-inicialización para
   cuando se abre dentro de Telegram.
6. Si usás `--https`, antes de arrancar el servidor pide/renueva un certificado
   Let's Encrypt por ACME HTTP-01 (puerto 80) y lo guarda en `~/.tgc/tls/`.

Sin `--wait`, el comando **termina de inmediato** después de mostrar enlace y
código: el agente puede enviárselos al owner y consultar el estado cuando el
owner termine. Con `--wait`, el proceso queda bloqueado hasta que la verificación
ocurre (o vence `--timeout`); en modo `--json` las instrucciones tempranas se
muestran por `stderr` y el JSON final sale por `stdout`.

La página `/` pide el código y, si se abrió desde Telegram, intenta primero la
auto-inicialización con el `initData` firmado:

```
GET  /                    → formulario de verificación
POST /verify              → verifica (form-urlencoded o JSON vía /api/verify)
POST /api/telegram-init   → {init_data} de Telegram WebApp → asocia si es el owner
GET  /healthz             → {ok, available, pending, expires_at}
```

Al verificar (por código o por `initData` de Telegram) se escribe
`~/.tgc/miniapp.json` con `available: true`, `verified_at` y la URL pública. A
partir de ahí:

```bash
tgc status --json
# {..., "app": {
#   "configured": true, "available": true, "usable": true,
#   "url": "https://2803-...-b325.sslip.io:8787",
#   "local_url": "https://[::1]:8787",
#   "server_running": true, "pending_verification": false,
#   "pending_initialization": false,
#   "forms_count": 3, "https": true, "tls_auto": true,
#   "cert_expires_at": 1803...
# }}
```

`usable` es `available` **y** el servidor web está corriendo. `available` sale
de `miniapp.json` y sobrevive a reinicios del daemon. Si el daemon se detiene,
`tgc status` sigue mostrando `available: true` con `server_running: false`.
Si hay una URL configurada pero todavía no está asociada y no hay código
pendiente, `pending_initialization: true`: el servidor puede seguir abierto para
inicializarse al abrirla desde Telegram (ver la sección siguiente).

### Opciones

| Flag | Efecto |
|---|---|
| `--host IP` | IP a publicar y enlazar. Por defecto se detecta la IPv6 global. Acepta IPv4 y loopback para pruebas. |
| `--port N` | Puerto web (por defecto 8787; `0` = efímero). |
| `--dns-provider auto\|sslip.io\|nip.io\|none` | DNS wildcard del enlace. `auto` prueba `sslip.io` y cae a `nip.io`. `none` usa la IP literal. |
| `--public-host HOST` | Nombre público explícito (por ejemplo un DNS propio). |
| `--tls-cert CERT --tls-key KEY` | Sirve HTTPS con el certificado/clave PEM. |
| `--https` | Sirve HTTPS; si no pasás `--tls-cert`/`--tls-key`, obtiene o renueva un certificado Let's Encrypt automático. Es lo que necesitás para BotFather y el botón de mini app. |
| `--acme-email EMAIL` | Email opcional para la cuenta Let's Encrypt (solo con `--https` automático). |
| `--scheme http\|https` | Fuerza el esquema. `https` sin certificado propio también usa Let's Encrypt; con `--tls-cert`/`--tls-key` usa el certificado manual. |
| `--force` | Vuelve a verificar aunque la mini app ya esté disponible (código nuevo). |
| `--wait` | Espera la verificación en lugar de volver inmediatamente. |
| `--timeout S` | Límite de espera con `--wait` (600 s por defecto). |

Si se pasan flags de configuración (`--host`, `--port`, `--tls-*`, etc.) y la
mini app ya estaba disponible, se pide una verificación nueva para aplicar los
cambios. Sin flags, la operación es idempotente y devuelve
`already_available: true`.

### HTTPS para BotFather y Telegram

BotFather rechaza URLs `http://` para una Mini App; el botón `web_app` de los
mensajes de `tgc webform` también exige HTTPS. Usá:

```bash
tgc setup-app --https
tgc setup-app --https --json
tgc setup-app --https --acme-email yo@example.com
```

Al usar `--https` sin `--tls-cert`/`--tls-key`, tgc registra una cuenta ACME
(clave ECDSA en `~/.tgc/tls/acme-account.key`), levanta temporalmente un
servidor HTTP-01 en el **puerto 80**, valida el hostname contra Let's Encrypt y
arranca el servidor web con el certificado y la clave guardados en
`~/.tgc/tls/<hostname>/`. Al continuar aceptás los términos de servicio de
Let's Encrypt.

Requisitos y comportamiento:

- El **puerto TCP 80** debe estar libre y accesible desde internet durante la
  emisión/renovación (Let's Encrypt lo consulta directamente).
- El firewall debe permitir el **puerto 80** y el puerto web de tgc (por defecto
  **8787**). En Windows, además, no debe existir una regla de bloqueo explícita
  para `python.exe`: si alguna vez rechazaste el aviso del firewall, se crea una
  regla `Python` de tipo *Block* que impide la conexión aunque agregues reglas
  *Allow*. Deshabilitala desde *Firewall de Windows Defender con seguridad
  avanzada* y creá reglas de entrada para TCP 80 y 8787.
- El hostname debe ser un nombre DNS (por ejemplo
  `2803-...-b325.sslip.io`); no se puede usar una IP literal ni `localhost`.
- El certificado se renueva automáticamente mientras el daemon está corriendo
  (revisión cada 12 h; renueva cuando faltan 20 días o menos). También se
  comprueba al arrancar el daemon.
- `--https` con `--tls-cert`/`--tls-key` usa tu certificado manual. `--scheme
  https` sin certificado también activa Let's Encrypt. `--scheme http` conserva
  el modo HTTP.
- `--force` solo fuerza una nueva verificación; si el certificado todavía es
  válido por más del margen de renovación, se reutiliza.
- Para probar la emisión sin gastar certificados de producción se puede apuntar
  `TGC_ACME_DIRECTORY` al directorio *staging* de Let's Encrypt. El certificado
  resultante no es de confianza para Telegram.

Con HTTPS, Telegram recibe un botón `web_app` además del botón de URL. Podés
registrar la URL en BotFather como Mini App (`/newapp` o `/setmenubutton` en
BotFather requieren que empiece con `https://`).

### Inicializar después de registrar la mini app en BotFather

BotFather no expone a los bots ninguna API ni notificación sobre el registro de
su Mini App: tgc **no puede enterarse** en el instante en que la registrás. La
inicialización ocurre **después, al abrir la mini app desde Telegram**:

1. `tgc setup-app --https --json` genera la URL y el código; la URL queda fija
   mientras dure la configuración.
2. En BotFather registrá esa URL (`/newapp`, `/setmenubutton` o la sección de
   Mini App del bot), con el título y la foto que quieras.
3. Abrí la mini app desde Telegram: el enlace que devuelve BotFather, el botón
   de menú/perfil del bot o `https://t.me/<bot>/<app>`. Telegram le agrega a la
   página el `initData` firmado con el token del bot.
4. La propia página envía ese `initData` a `POST /api/telegram-init`; tgc
   valida la firma HMAC-SHA-256, que `user.id` sea el owner y que `auth_date`
   sea reciente. Si todo coincide, marca `available: true` y recarga la página
   como *Mini app asociada*, **sin pedir el código**.
5. `tgc status --json` mostrará `app.available: true` y ya podés usar
   `tgc webform`.

Detalles:

- Si abrís la URL en un navegador común no hay `initData`; en ese caso se usa el
  código de 4 dígitos de `tgc setup-app`. El código sigue siendo el método de
  respaldo y para pruebas locales.
- El código de 4 dígitos vive en memoria y no sobrevive a un reinicio del
  daemon. Tras reiniciar, el servidor web se vuelve a abrir aunque la app no
  esté asociada (`pending_initialization: true`), para que al abrirla desde
  Telegram se inicialice igual. Si preferís el código, volvé a ejecutar
  `tgc setup-app --https` (reutiliza el certificado vigente).
- Las páginas `/form/<id>` también incluyen el script de auto-inicialización
  cuando la app aún no está asociada: abrir desde Telegram el botón `web_app`
  de un formulario ya desplegado (por ejemplo tras forzar una verificación
  nueva) también completa la asociación sin código.
- Si el `initData` es de otra cuenta de Telegram, el servidor responde 403 y no
  asocia la mini app. Si la firma no coincide o `auth_date` tiene más de una
  hora, responde 401.
- Esta auto-inicialización funciona también si la URL usa HTTP, pero BotFather
  exige HTTPS para registrarla.

**Cámara/micrófono/geolocalización.** El navegador solo permite
`getUserMedia` y geolocalización en un contexto seguro (HTTPS o `localhost`).
Con HTTP esos campos usan carga de archivo (o coordenadas manuales) como
alternativa. Con `--https` funcionan en vivo.

Cada verificación exitosa crea un token de acceso a respuestas por formulario
en su `access.json`; las rutas `/responses/*` no son públicas.

## 2. Desplegar formularios (`tgc webform`)

La forma recomendada es un JSON (ahorra tokens en el agente):

```bash
tgc webform --json-input form.json --json
tgc webform --json-input - < form.json
tgc webform --json-input '{"title":"Encuesta","fields":[{"id":"nota","type":"textarea","label":"Nota"}]}'

# También con flags de construcción
tgc webform --title "Briefing" \
  --description "Contanos **qué** necesitás." \
  --field nombre:text:Nombre \
  --field '{"id":"temas","type":"multiselect","label":"Temas","options":["A","B"]}' \
  --field foto:camera:Foto \
  --markdown '## Instrucciones' \
  --legend 'Se guarda en tu máquina.' \
  --image '$captures/panel.png' \
  --audio nota.mp3 \
  --uses 3 \
  --id briefing-2026 \
  --json
```

Hay un ejemplo completo en [`examples/webform.json`](../examples/webform.json).

Cada ejecución (salvo `--cancel`) **envía al chat** un mensaje con el enlace
`<base>/form/<id>` y un botón de URL. Si el enlace es HTTPS agrega además un
botón `web_app` para abrirlo como mini app de Telegram. Sin `--id`, el id es un
UUID v4.

### Flags

| Flag | Efecto |
|---|---|
| `--json-input JSON\|ARCHIVO\|-` | Definición completa. Si es archivo, se **copia literalmente** en `json-form` (salvo overrides). |
| `--id ID` | Id del formulario. Si ya existe se reutiliza y se reabre si está cancelado/agotado. |
| `--name N`, `--title T` | Nombre lógico y título visible. |
| `--description MD`, `--description-file P` | Descripción markdown (introducción). |
| `--uses N` | Respuestas aceptadas por ciclo. Por defecto 1; `0` = ilimitadas. |
| `--field JSON\|id:type:label` | Campo; repetible. En JSON acepta todas las opciones. |
| `--text T`, `--markdown T`, `--legend T` | Bloques adjuntos al formulario; repetibles. |
| `--image P`, `--audio P` | Adjunta y sirve el archivo dentro del formulario; repetibles. |
| `--asset P` | Archivo para resolver referencias `asset://NOMBRE` del JSON. |
| `--cancel` | Cancela un formulario existente (`--id` requerido). No envía enlace. |

`--json-input` no se combina con `--field`, `--markdown`, `--text`, `--legend`,
`--image` ni `--audio`; en su lugar se usan las claves del JSON. `--name`,
`--title`, `--description`, `--uses` y `--id` sí se pueden usar como overrides.

### Usos, reutilización y reapertura

- Un formulario nace `available` y por defecto admite **1 uso**.
- Cada respuesta válida descuenta un uso. Al agotarlos, `state.json` queda con
  `status: "completed"` y `available: false`.
- Si está cancelado, `available: false` y `status: "cancelled"`.
- `tgc webform --id <id>` **reutiliza** el formulario y, si estaba cancelado o
  agotado, lo **reabre**: reinicia `uses_used`/`uses_remaining` para un ciclo
  nuevo, conserva todas las respuestas anteriores y vuelve a enviar el enlace
  al chat.
- `tgc webform --id <id> --uses N` cambia el máximo y reinicia el ciclo.
- `tgc webform --id <id> --cancel` lo cancela.
- Con `--json-input` o flags y un `--id` existente se **actualiza** la
  definición (y se reinicia el ciclo), preservando respuestas y assets viejos.

## 3. Esquema JSON

```json
{
  "version": 1,
  "id": "opcional",
  "name": "briefing",
  "title": "Briefing del proyecto",
  "description": "Markdown de introducción **con** énfasis.",
  "lang": "es",
  "uses": 1,
  "submit_label": "Enviar",
  "success_message": "¡Gracias!",
  "closed_message": "Este formulario ya no está disponible.",
  "theme": { "accent": "#0f766e", "mode": "auto" },
  "reconnect": { "autosave": true, "poll_ms": 6000 },
  "content": [
    { "type": "markdown", "text": "## Antes de empezar\n\nLeé con atención." },
    { "type": "legend", "text": "Una nota breve." },
    { "type": "image", "src": "asset://logo.png", "caption": "Logo" },
    { "type": "audio", "src": "https://ejemplo.test/audio.mp3", "caption": "Audio" }
  ],
  "fields": [
    { "id": "nombre", "type": "text", "label": "Nombre", "required": true },
    {
      "id": "temas",
      "type": "multiselect",
      "label": "Temas",
      "options": [
        { "label": "Diseño", "value": "diseno" },
        { "label": "Código", "value": "codigo" }
      ]
    }
  ]
}
```

También se acepta `"questions"` como alias de `"fields"`, y una lista directa
de campos como JSON raíz.

### Tipos de campo

| `type` | Comportamiento |
|---|---|
| `text`, `textarea`, `email`, `url`, `tel`, `password` | Texto. `textarea` admite `rows`; todos `min_length`, `max_length`, `pattern`. |
| `number` | `min`, `max`, `step`. |
| `select`, `radio` | Una opción de `options`. |
| `multiselect` | Varias opciones de `options`. |
| `checkbox` | Booleano; con `required: true` debe marcarse. |
| `date`, `time`, `datetime-local` | Controles nativos. |
| `range`, `rating` | Rango numérico / valoración de estrellas. `min`, `max`, `step`. |
| `color` | Color hexadecimal. |
| `file`, `image`, `audio`, `video` | Carga de archivos (`multiple`, `max_files`, `max_mb`, `accept`). `audio` admite `mode: record|upload|both` y `max_seconds`. |
| `camera` | Cámara en vivo si el navegador y HTTPS lo permiten; si no, archivo/cámara del sistema. `mode: photo|video|both`, `facing`. |
| `motion` | Captura de movimiento (`DeviceMotionEvent`) o video de respaldo. `mode: sensor|video|both`, `duration_ms`. |
| `location` | Geolocalización o latitud/longitud manual. |
| `signature` | Firma dibujada en canvas (se guarda PNG). |

Alias habituales: `string`→`text`, `longtext`→`textarea`, `dropdown`/`choice`→
`select`, `multi`→`multiselect`, `files`→`file` múltiple, `images`→`image`
múltiple, `photo`→`image`, `voice`/`record`→`audio`, `movement`→`motion`,
`geolocation`→`location`. Un `type` desconocido o un campo sin `id` se rechaza.

### Bloques de contenido

`content` admite:

- `markdown`: texto markdown seguro (se escapa el HTML).
- `text`: párrafo plano.
- `legend` (alias `callout`/`note`): nota destacada.
- `heading`: título (`level` 2–4).
- `divider`: línea separadora.
- `image`, `audio`, `video`: `src` puede ser `asset://NOMBRE`,
  `http(s)://...` o `/form/<id>/...`; `caption`, `alt` y `title` son opcionales.

Las imágenes y audios adjuntos con `--image`/`--audio` se copian a
`~/.tgc/form/<id>/assets/` y se sirven en `/form/<id>/assets/<archivo>`. Para
referencias `asset://` en JSON hay que pasar el archivo con `--asset`; si falta,
el despliegue se rechaza antes de dejar un formulario a medias.

### Validación de respuestas

El servidor valida tipos, obligatoriedad, opciones, rangos, longitudes,
`pattern`, cantidad de archivos y tamaño por archivo. Un error devuelve
`422` con `{"ok": false, "errors": {"campo": "mensaje"}}` y el formulario
muestra los errores por campo y un resumen.

Las respuestas viajan como JSON:

```json
{
  "submission_id": "uuid-del-cliente",
  "client_id": "uuid-del-navegador",
  "started_at": 1797545675000,
  "values": {
    "nombre": "Ana",
    "foto": [
      {
        "name": "foto.jpg",
        "type": "image/jpeg",
        "data": "data:image/jpeg;base64,..."
      }
    ]
  }
}
```

`submission_id` es idempotente: reintentar el mismo envío tras una caída de red
no consume otro uso ni duplica la respuesta. El navegador guarda el borrador en
`localStorage` (debounce 1,2 s), reintenta con el mismo id y vuelve a consultar
`state.json` cada pocos segundos para detectar cancelaciones o falta de usos.

## 4. Archivos y rutas

Asociación y HTTPS automático:

```
~/.tgc/miniapp.json              # available, URL, TLS, verified_at...
~/.tgc/tls/
├── acme-account.key             # clave ECDSA de la cuenta Let's Encrypt (0600)
└── <hostname>/
    ├── fullchain.pem            # cadena del certificado (0600)
    ├── privkey.pem              # clave privada del certificado (0600)
    └── meta.json                # emisión, vencimiento, orden/cuenta ACME
```

Por cada formulario:

```
~/.tgc/form/<id>/
├── json-form              # copia literal del JSON (o generado por flags)
├── manifest.json          # {version, id, name, title, fechas, field_count...}
├── state.json             # available, cancelled, status, usos...
├── access.json            # token privado de /responses/*
├── assets/                # imágenes/audios adjuntos
└── responses/
    ├── <submission_id>.json
    └── <submission_id>/files/<campo>/<NN-archivo>
```

Rutas HTTP (todas públicas salvo indicación):

| Ruta | Uso |
|---|---|
| `GET /` | Asociación/verificación o estado de la mini app. |
| `POST /verify` (o `/api/verify`) | Ingresar el código de 4 dígitos. |
| `GET /form/<id>` | Página del formulario o su estado cerrado. |
| `GET /form/<id>/json-form` | JSON guardado (copia literal). |
| `GET /form/<id>/manifest.json` | `{version, id, name, ...}`. |
| `GET /form/<id>/state.json` | Usos disponibles, `available`, `cancelled`, `status`. |
| `GET /form/<id>/assets/<archivo>` | Recursos adjuntos al formulario. |
| `POST /form/<id>/submit` | Enviar una respuesta (JSON). |
| `GET /form/<id>/responses?token=...` | Listar respuestas (requiere token). |
| `GET /form/<id>/responses/<rid>?token=...` | Respuesta completa (requiere token). |
| `GET /form/<id>/responses/<rid>/files/<campo>/<archivo>?token=...` | Archivo subido (requiere token). |

`tgc webform` devuelve `responses_url` ya con el token, además de `json_url`,
`manifest_url` y `state_url`. El token se puede pasar también como cabecera
`X-TGC-Token` o `Authorization: Bearer ...`. Sin token, `/responses*` responde
`403`. Los formularios se pueden leer directamente desde el sistema de archivos.

`manifest.json`:

```json
{
  "version": 1,
  "tgc_version": "1.1.0",
  "id": "briefing",
  "name": "briefing",
  "title": "Briefing",
  "created_at": 1797545675.0,
  "updated_at": 1797545675.0,
  "max_uses": 1,
  "field_count": 7,
  "form_version": 1797545675.0
}
```

`state.json`:

```json
{
  "version": 1,
  "id": "briefing",
  "status": "available",
  "available": true,
  "cancelled": false,
  "max_uses": 2,
  "uses_remaining": 2,
  "uses_used": 0,
  "total_responses": 0,
  "created_at": 1797545675.0,
  "updated_at": 1797545675.0,
  "reopened_at": null,
  "reopen_count": 0
}
```

Con `max_uses: 0` (ilimitado), `uses_remaining` es `null`. `total_responses`
cuenta todas las respuestas guardadas, incluso las de ciclos anteriores.

## 5. Flujo típico del agente

```bash
# Una sola vez (paso 3 opcional). --https es lo que acepta BotFather.
tgc setup-app --https --json
# → guardar url (y code como respaldo), mostrárselos al owner.
# El owner registra la URL en BotFather y ABRE la mini app desde Telegram
# (se inicializa sola con initData); o abre la URL en un navegador e ingresa code.
# Cuando el owner confirme o tgc lo detecte:
tgc status --json   # verificar app.available == true

# Cada formulario
tgc webform --json-input form.json --id encuesta-1 --json

# Cuando llegue una respuesta
cat ~/.tgc/form/encuesta-1/state.json
cat ~/.tgc/form/encuesta-1/responses/<rid>.json

# Reutilizar / reabrir
tgc webform --id encuesta-1 --json

# Cancelar
tgc webform --id encuesta-1 --cancel --json
```

## 6. Seguridad y límites

- El código de verificación tiene **4 dígitos** (requisito del producto), TTL
  de 10 minutos y 5 intentos; no es un secreto de alta entropía. No compartas el
  código fuera del owner.
- La auto-inicialización desde Telegram valida el `initData` oficial con
  HMAC-SHA-256 y el token del bot (que nunca sale del daemon), exige que
  `user.id` sea el owner y rechaza `auth_date` con más de 1 hora o del futuro.
  El `initData` no se registra en logs. Un `initData` de otra cuenta recibe 403.
  El servidor web puede permanecer abierto aunque la app no esté inicializada;
  la página de asociación solo muestra el formulario de código/estado.
- Las rutas `/responses*` requieren el token privado de `access.json`. El token
  no se envía al chat ni se incluye en el HTML público.
- El servidor web corre en el daemon y enlaza `::` para IPv6 (o la IP/IPv4
  indicada). El firewall/router debe permitir el puerto; `setup-app` avisa en
  `warnings`. En Windows, revisá que no haya una regla de bloqueo explícita para
  `python.exe` y agregá reglas de entrada para TCP 80 (ACME) y el puerto web.
- HTTP no es un contexto seguro: la captura en vivo de cámara/audio/ubicación
  requiere HTTPS (o `localhost`). Con HTTP los campos usan archivos o entradas
  manuales.
- HTTPS automático usa Let's Encrypt (ACME v2 HTTP-01). Al pedirlo con `--https`
  aceptás sus términos de servicio; el puerto 80 se usa de forma transitoria
  durante la emisión/renovación. La clave privada de la cuenta y la del
  certificado se guardan con permisos 0600.
- El JSON de formularios se valida antes de servir; el markdown se renderiza
  escapando HTML y los `src` solo aceptan `asset://`, `http(s)` o `/form/...`.
- El cuerpo JSON total admite hasta el doble de `security.max_upload_mb` (por el
  base64) y cada archivo queda acotado por `min(max_mb del campo,
  security.max_upload_mb)`.
- Esta entrega cubre el despliegue de **formularios web** y su API; el servidor
  de la mini app es la base para futuras rutas de aplicaciones o proxy.
