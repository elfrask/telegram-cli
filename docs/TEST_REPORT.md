# Informe de pruebas — `telegram-cli` **v1.2**

Fecha de cierre: **2026-11-28/29** (America/Caracas) · Entorno: **Windows 11** ·
**Python 3.13.9** · **pytest 9.1.1** · `cryptography` 49, `Pillow` 12,
`PyYAML` 6 disponibles (el producto **no** los requiere para lo esencial).
Versión del producto verificada: **1.2.0** (autenticación en dos pasos + cadenas
de preguntas).

Este informe usa **evidencia real** de ejecuciones. La regla de las pruebas es
estricta: **nada de red externa** y nada de `~/.tgc` / `~/.telegram-cli` reales.
Toda la Bot API se sustituye por `tests/fake_bot_api.py` (servidor local en
`127.0.0.1:0`) y cada test usa su propio `TGC_HOME` temporal.

---

## 1. Cómo ejecutar todo

```powershell
$env:PYTHONIOENCODING = 'utf-8'
python -m pytest -q -p no:cacheprovider          # suite completa (fake, sin red)
python -m pytest -p no:cacheprovider -rs         # + línea resumen y skips
python -m pytest --collect-only -q -p no:cacheprovider   # conteo por archivo
python scripts/demo_offline.py                   # demo reproducible sin red
```

Notas de esta máquina:

- `pyproject.toml` ya trae `addopts = "-q"`; añadir otro `-q` da `-qq` y
  **pytest 9 oculta la línea resumen**. Para el resumen literal: sin `-q` extra y
  con `-rs`.
- El sandbox de la sesión no deja escribir `.pytest_cache`; por eso todos los
  comandos usan `-p no:cacheprovider` (solo warning, no afecta).
- `tests/conftest.py` redirige `tmp_path` a `<repo>/.tmp/pytest/…` y usa
  `TGC_HOME` bajo ese tmp, borrado al terminar cada test.
- **No ejecutar dos suites pytest en paralelo** sobre el repo: los E2E comparten
  recursos locales (puertos UDP de discovery LAN, daemons del home compartido por
  módulo). Secuencial es determinista (2/2 corridas completas verdes).

---

## 2. Resultado literal de la suite (v1.2)

Comando con línea resumen:

```text
$ python -m pytest -p no:cacheprovider -rs
...
=========================== short test summary info ===========================
SKIPPED [1] tests\test_config.py:122: permisos POSIX
SKIPPED [1] tests\test_config_auth.py:152: permisos POSIX
SKIPPED [1] tests\test_e2e_auth.py:476: permisos POSIX
399 passed, 3 skipped in 137.14s (0:02:17)
[exit code: 0]
```

Segunda y tercera corridas consecutivas (chequeo de flakes):
`399 passed, 3 skipped in 152.06s (0:02:32)` y
`399 passed, 3 skipped in 126.97s (0:02:06)`, `[exit code: 0]` en ambas.

- **Total recolectado: 402 tests** (399 PASS + 3 SKIP; 0 FAIL, 0 ERROR).
- `python -m pytest -q -p no:cacheprovider` (comando pedido) → exit code **0**;
  con `-qq` no imprime resumen, solo el progreso.
- Los 3 SKIP son el mismo caso: permisos POSIX `0600/0700` (no aplican en
  Windows). El código de permisos está implementado y se validará en CI POSIX.
- Duración ~137–152 s en Windows (v1.1: ~113–145 s). El aumento es por los 22 E2E
  nuevos de cadenas (cada uno arranca `tgc` como subproceso y espera preguntas).

Conteo real por archivo (`--collect-only -q`, suma = 402):

| archivo | tests | | archivo | tests |
|---|---:|---|---|---:|
| `test_fake_bot_api.py` | 23 | | `test_e2e_link.py` | 12 |
| `test_protocol.py` | 32 | | `test_e2e_send.py` | 9 |
| `test_config.py` | 19 | | `test_e2e_ask.py` | 10 |
| `test_config_auth.py` | 18 | | `test_e2e_ask_chain.py` | **22** |
| `test_crypto.py` | 22 | | `test_e2e_menu_form.py` | 7 |
| `test_history.py` | 11 | | `test_e2e_notify_inbox.py` | 10 |
| `test_formats.py` | 43 | | `test_e2e_security.py` | 5 |
| `test_qr.py` | 62 | | `test_e2e_daemon.py` | 6 |
| `test_api.py` | 22 | | `test_e2e_auth.py` | 19 |
| `test_menus.py` | 26 | | `test_e2e_probe.py` | 9 |
| `test_lanpair.py` | 15 | | **TOTAL** | **402** |

`test_e2e_probe.py` (9) cubre `tgc probe token|session` (comando v1.2 aportado
por el owner de `cli`); se mantiene y pasa en la suite.

---

## 3. Matriz de pruebas

| Área | Archivos / tests representativos | Tests | Resultado | Evidencia |
|---|---|---:|---|---|
| Bot API falsa (aislada) | `test_fake_bot_api.py`: getUpdates offset/long-poll/cap 3 s, multipart (photo como lista), edición, callbacks, `inject_error` (400/409/429/500), descarga | 23 | **PASS** | Ejecuta el fake sin producto |
| Modelos/protocolo v1.2 | `test_protocol.py`: serialización, `AskQuestion` (defaults con `allow_free_text=True`, options dict/str, timeout/header), `AskResult` v1.2 con `responses[]` anidados y `cancelled_at`, constantes `ASK_INDEX_*`, LinkInfo/Settings/MenuSpec/FormSpec | 32 | **PASS** | Añadidos 4 tests v1.2 |
| Config general | `test_config.py`: Paths v1.1 (token_file/secrets_file/backups), JSON atómico, locks, estado, `save_link`/`load_link` compuestos | 19 | **PASS** (18 + 1 SKIP POSIX) | |
| Config credenciales | `test_config_auth.py`: `save_token` plano/cifrado, fingerprint, `secrets`, `session_summary` (11 claves), `backup_credentials`, migración legacy idempotente | 18 | **PASS** (17 + 1 SKIP POSIX) | |
| Crypto | `test_crypto.py`: AES-GCM/plain-b64, redacción de tokens, códigos, b64 | 22 | **PASS** | Token nunca en logs/blob claro |
| Historial | `test_history.py`: append/tail, redacción, rotación, concurrencia | 11 | **PASS** | |
| Formatos | `test_formats.py`: Markdown/HTML, split 4096, caption 1024, plantillas, salida cp1252 | 43 | **PASS** | |
| QR + decodificador propio | `test_qr.py` + `qr_decoder.py`: v1–v10, ECL L/M/Q/H, máscaras 0–7, capacidad exacta, ASCII+PNG, detección de matrices manipuladas | 62 | **PASS** | §7 |
| Cliente Bot API | `test_api.py`: getMe, multipart ~200 KB, descarga/`max_bytes`, reintentos 429/5xx, 4xx/409 sin reintento, token no filtrado | 22 | **PASS** | |
| Menús/forms (motor) | `test_menus.py`: cliente IPC falso, navegación/back, timeout/cancel, validación, formulario completo | 26 | **PASS** | |
| LAN pairing | `test_lanpair.py`: discovery loopback, X25519+HKDF+AES-GCM, código erróneo, 3 intentos, aprobación, un solo uso | 15 | **PASS** | Bug conocido §11 |
| **E2E cadenas de preguntas v1.2** | `test_e2e_ask_chain.py`: cadena 2 (botón+texto), cadena 3 orden estricto, "Otra respuesta", cancelar botón/texto/`/cancel`, `--no-free-text`, `--no-cancel`, timeout por pregunta, `--total-timeout`, `--no-wait`+`wait`, multi, compat v1.1, esquema JSON, flags inválidos | **22** | **PASS** | §6 (JSON real) |
| E2E ask v1.1 (compat) | `test_e2e_ask.py`: opciones, texto libre por reply, único pendiente, timeout 3, `/cancel`, `--no-wait`+`wait`+`pending`, multi, 2 asks concurrentes | 10 | **PASS** | Adaptado a botones nuevos por defecto |
| E2E auth v1.1/v1.2 | `test_e2e_auth.py`: set token/login/logout, `--encrypt`, backups, migración, status/doctor, permisos | 19 | **PASS** (18 + 1 SKIP POSIX) | |
| E2E probe | `test_e2e_probe.py`: `tgc probe token|session` (getMe, envío real, sin token en salida) | 9 | **PASS** | Aportado por cli |
| E2E link | `test_e2e_link.py`: deep link+QR, `--method code`, env token, already_linked 9, `--force`→`backups/<ts>/`, un solo uso, chat privado, no-owner, token inválido 7, unlink+status | 12 | **PASS** | |
| E2E envío | `test_e2e_send.py`: Markdown→HTML, plano/silent/reply, documento/photo, múltiples, split >4096, exit 2/4 | 9 | **PASS** | |
| E2E menú/form | `test_e2e_menu_form.py`: navegación/back en el mismo mensaje, cancel, timeout, form validación+resumen, mismatch spec | 7 | **PASS** | |
| E2E notify/inbox/history | `test_e2e_notify_inbox.py`: 4 tipos+details+duración+archivo, inbox documento/foto descargados, history redactado | 10 | **PASS** | |
| E2E seguridad | `test_e2e_security.py`: no-owner/grupos ignorados, callback de intruso rechazado, comandos del owner, token solo en `key.token` (con `--encrypt` en ningún archivo) | 5 | **PASS** | |
| E2E daemon/IPC | `test_e2e_daemon.py`: ping/status/history IPC, serve idempotente/stop, reinicio conservando offset sin duplicar, concurrencia CLI y ask+send | 6 | **PASS** | |

---

## 4. Almacenamiento (v1.1): `key.token` + `secrets.json`

| archivo (bajo `~/.tgc`, override `TGC_HOME`) | contenido | permisos |
|---|---|---|
| `key.token` | **solo el token**: texto plano por defecto; blob JSON AES-256-GCM si empieza por `{` | `0600` POSIX |
| `secrets.json` | sesión: `owner` (cuenta destino), `bot`, `api_base`, pairing; **nunca el token** | `0600` POSIX |
| `backups/<UTC ts>/` | copia de `key.token`+`secrets.json` antes de `--force`/`logout` | dir privado |
| `link.json.migrated` | backup del layout v1.0 tras migrar | |

Invariantes verificados: token plano solo en `key.token`; con `--encrypt` no
aparece en claro en ningún archivo y daemon/login lo descifran; `secrets.json`
solo lleva `token_fingerprint` (`sha256:<16hex>`) y `token_encrypted`; sin sesión
no se opera (send/ask → exit 4); permisos POSIX `0600/0700` (SKIP Windows);
`backups/<ts>/` con ambos archivos; migración automática idempotente desde
`link.json` (con `TGC_LEGACY_HOME` opcional) dejando `link.json.migrated`.

Evidencia literal central (detalle completo en la ronda v1.1 del historial):

```text
$ tgc set token <TOKEN> --json
{"ok": true, "bot": {...}, "token_file": "…\\key.token", "encrypted": false,
 "fingerprint": "sha256:…", "warnings": ["… TEXTO PLANO …"]}

$ tgc status --json   # tras login
{"ok": true, "running": false, "linked": true, "logged_in": true,
 "session": {"logged_in": true, "bot": {...}, "owner": {"user_id": 424242, ...},
             "method": "code", "token_present": true, "token_encrypted": false, …},
 "paths": {"home": "…", "token_file": "…\\key.token", "secrets_file": "…\\secrets.json"}, …}

$ tgc logout --yes --json
{"ok": true, "logged_out": true, "token_removed": false, "backup": "…\\backups\\<ts>"}
$ tgc logout --all --yes --json
{"ok": true, "logged_out": true, "token_removed": true, "backup": "…\\backups\\<ts>"}
```

`tgc doctor --json` marca `token_file` como `warn` con hint
``Sugerencia: `tgc set token --encrypt``` si el token está en claro; con
`--encrypt` el check queda OK.

---

## 5. Autenticación en dos pasos (v1.1): exit codes verificados

| Caso | Exit | Test |
|---|---:|---|
| `set token` válido (plano por defecto) / `--encrypt` / `--no-verify` / env | 0 | `test_set_token_*` |
| `set api-base` sin token | 0 | `test_set_api_base_persists_without_token` |
| Token rechazado por getMe en `set token` | **7** | `test_set_token_invalid_exits_7` |
| `set token` sin token ni TTY (pipe y DEVNULL) | **2** | `test_set_token_without_argument_or_env_exits_2` |
| `login` sin token guardado | **4** | `test_login_without_token_exits_4` |
| `login` con `/start CODE` (código/deep link + sesión) | 0 | `test_login_code_creates_session_without_token` |
| Segundo `login` sin `--force` | **9** | `test_login_already_logged_exit_9_and_force_backup` |
| `login --force` → backup `backups/<ts>/` + re-login | 0 | idem |
| `logout` conserva token / `logout --all` borra ambos | 0 | `test_logout_*` |
| `link` compat = set token + login; `unlink` = logout [--all] | 0 | `test_link_compat…`, `test_unlink_all_and_keep_token` |
| `status --json` con `logged_in/session/paths`; `doctor` token+sesión | 0 | `test_status_and_doctor_expose_auth_state` |

---

## 6. Cadenas de preguntas (v1.2): evidencia y cobertura

### 6.1 Superficie

```text
tgc ask [TEXTO] [--option VAL[,ETIQUETA]]... [--options "a,b,c"]
        [--next TEXTO [--option ...] [--free-text|--no-free-text] [--multi]
         [--timeout S] [--header T]]...
        [--free-text|--no-free-text] [--multi] [--no-cancel]
        [--timeout S] [--total-timeout S] [--header TEXT] [--no-wait] [--json]
```

- Cada `--next TEXTO` añade pregunta; las flags posteriores aplican a esa
  pregunta. Sin `--next` es el ask de una sola pregunta de siempre.
- `allow_free_text=True` **por defecto** en todas: el owner puede responder
  escribiendo (y además con los botones). `--no-free-text` restringe a botones.
- Cada pregunta muestra **"✍️ Otra respuesta"** (callback idx `-2`) y
  **"✖ Cancelar"** (idx `-1`) salvo `--no-cancel`; `multi` añade
  **"✅ Listo"** (idx `-3`).
- `--timeout` es por pregunta; `--total-timeout` acota la cadena completa.
- `cancelar`/`cancel`/`/cancel` abortan la cadena completa.
- Salida JSON `AskResult` v1.2: `responses[]` por pregunta
  (`question/question_id/index/status/value/label/text/values/elapsed`),
  `total`, `cancelled_at`, compat de la primera pregunta en la raíz
  (`value/label/text/values/elapsed`) y `ok`.
- Exit: **0** todas respondidas · **3** cancelada o timeout · **1** error ·
  **4** sin sesión.

Evidencia del markup real de la Pregunta 1 (opciones + controles):

```json
{"inline_keyboard": [
  [{"text": "Producción", "callback_data": "tgc:lmqsjb:0"}],
  [{"text": "Staging", "callback_data": "tgc:lmqsjb:1"}],
  [{"text": "✍️ Otra respuesta", "callback_data": "tgc:lmqsjb:-2"}],
  [{"text": "✖ Cancelar", "callback_data": "tgc:lmqsjb:-1"}]]}
```

Con `--no-free-text` (sin opciones) el markup de esa pregunta queda solo con
"Otra respuesta" y "Cancelar"; pulsar "Otra respuesta" habilita el siguiente
texto como respuesta (probado en `test_chain_other_answer_button_accepts_text`).

### 6.2 Cadena de 2: botón + texto libre (JSON real, exit 0)

```json
{"status": "answered", "request_id": "lmqsjb", "value": "prod",
 "label": "Producción", "text": null, "values": [],
 "question": "E1 ¿Entorno?", "index": 0, "total": 2, "cancelled_at": null,
 "responses": [
  {"question": "E1 ¿Entorno?", "question_id": "q1", "index": 0, "status": "answered",
   "value": "prod", "label": "Producción", "text": null, "values": []},
  {"question": "E2 ¿Nombre del release?", "question_id": "q2", "index": 1,
   "status": "answered", "value": "v1.2.0", "label": null, "text": "v1.2.0",
   "values": []}],
 "ok": true}
```

stderr humano por pregunta (no se parsea en tests, pero se verificó):

```text
Pregunta 1/2: E1 ¿Entorno? → Producción
Pregunta 2/2: E2 ¿Nombre del release? → v1.2.0
```

### 6.3 Cancelar en la Pregunta 2 con botón (exit 3, conserva la Q1)

```json
{"status": "cancelled", "cancelled_at": 1, "value": "si", "label": "Sí",
 "total": 2, "responses": [
  {"question": "C1 ¿Seguimos?", "index": 0, "status": "answered",
   "value": "si", "label": "Sí", "values": []}],
 "error": "cancelada por el usuario", "ok": false}
```

Cancelar en la Pregunta 1 (botón/texto/`/cancel`) → `cancelled_at=0` y
`responses=[]` (`test_chain_cancel_at_first_question_has_no_responses`,
`test_chain_cancel_with_slash_cancel`).

### 6.4 Timeout de la Pregunta 2 (exit 3, respuestas previas conservadas)

```json
{"status": "timeout", "total": 2, "cancelled_at": null,
 "responses": [
  {"question": "T1 ¿Primera?", "index": 0, "status": "answered", "value": "si"},
  {"question": "T2 ¿Sin respuesta?", "index": 1, "status": "timeout",
   "value": null, "elapsed": 1.01}]}
```

`--total-timeout` corta la cadena completa con el mismo esquema
(`test_chain_total_timeout_cuts_remaining`).

### 6.5 `--no-wait` + `tgc wait`

```json
$ tgc ask … --no-wait --json
{"ok": true, "status": "pending", "request_id": "ed88pg", "message_id": 1022,
 "total": 2, "questions": [{"text": "W1 ¿Nombre?", "index": 0, "id": "q1"},
                           {"text": "W2 ¿Comentario?", "index": 1, "id": "q2"}]}

$ tgc wait ed88pg --json    # exit 0
{"status": "answered", "total": 2, "request_id": "ed88pg",
 "responses": [{"index": 0, "value": "ana", "status": "answered"},
               {"index": 1, "text": "todo ok", "status": "answered"}], "ok": true}
```

### 6.6 Casos cubiertos (mapeo a tests)

| # | Caso | Test |
|---|---|---|
| 1 | Cadena 2: Q1 por botón + Q2 por texto (default) | `test_chain_two_button_then_free_text` |
| 2 | Cadena 3 con opciones distintas y orden estricto (Q2 no antes de Q1) | `test_chain_three_distinct_options` |
| 3 | "✍️ Otra respuesta" habilita texto con `--no-free-text` | `test_chain_other_answer_button_accepts_text` |
| 4 | Cancelar con botón en Q2 (conserva Q1) | `test_chain_cancel_button_keeps_previous_answers` |
| 5 | Cancelar escribiendo "cancelar" y con `/cancel` | `test_chain_cancel_by_typing_cancelar`, `test_chain_cancel_with_slash_cancel` |
| 6 | `--no-free-text`: texto ignorado (pista), luego botón | `test_no_free_text_ignores_typed_message` |
| 7 | `--no-cancel`: markup sin botón cancelar | `test_no_cancel_flag_removes_cancel_button` |
| 8 | Timeout en Q2 con `--timeout 1` (Q1 conservada, responses[1].timeout) | `test_chain_timeout_on_second_question` |
| 9 | `--total-timeout` corta la cadena | `test_chain_total_timeout_cuts_remaining` |
| 10 | `--no-wait` + `tgc wait` devuelve todas | `test_chain_no_wait_then_wait` |
| 11 | multi: opciones acumuladas + "✅ Listo" → `values` | `test_chain_multi_question` |
| 12 | Compat v1.1 single-question + `--free-text` explícito; texto libre por defecto | `test_single_question_compat_v11`, `test_single_question_accepts_free_text_by_default` |
| 13 | Esquema JSON estable + cancelar sin respuestas | `test_chain_json_schema`, `test_chain_cancel_at_first_question_has_no_responses` |
| 14 | Sin sesión → exit 4 | `test_ask_chain_without_session_exits_4` |
| 15 | Flags inválidas (`--timeout 0`, `--total-timeout 0/-2`, `--next` sin texto/pregunta) → exit 2 | `test_ask_chain_invalid_timeouts_exit_2` (5 parametrizados) |

---

## 7. QR: verificación con decodificador independiente

El encoder QR (`telegram_cli/qr.py`, v1–10, ECL L/M/Q/H, máscaras 0–7) se valida
con un **decodificador propio** (`tests/qr_decoder.py`) que **no importa** el
encoder y re-deriva desde la matriz: formato BCH(15,5) en sus dos copias
(generador `0x537`, máscara `0x5412`), versión BCH(18,6) para v≥7 (`0x1F25`),
mapa de módulos de función, lectura zigzag + desentrelazado, **síndromes
Reed-Solomon** (GF(256), primitivo `0x11D`) y segmentos byte UTF-8.
62 tests: roundtrip ASCII/UTF-8/emoji/deep-link/vacío, todas las ECL y máscaras,
versiones 1–10, capacidad exacta (+1 → `QRError`), render ASCII y **PNG**
(píxeles), y detección de matrices manipuladas (datos, formato, versión).
Aceptación humana: escanear el QR con el móvil y comprobar que el código del
deep link `https://t.me/<bot>?start=<CODE>` coincide con el del terminal;
evidencia complementaria del owner de `link`: 73 QR de referencia externos.

---

## 8. Migración v1.0 → v1.1 (sigue cubierta)

`test_e2e_auth.py::test_migration_from_legacy_link_json` y
`test_migration_from_tgc_legacy_home_override`:
`link.json` v1.0 (con `token_enc` AES-GCM, owner y bot) → `key.token` +
`secrets.json` + `link.json.migrated`, idempotente; con `TGC_LEGACY_HOME` desde
otro directorio; la sesión migrada funciona con el daemon (`tgc send`).
Unitario equivalente en `test_config_auth.py::test_migrate_legacy_link_json`.
Sin `TGC_LEGACY_HOME` y con `TGC_HOME` explícito **no** se lee el
`~/.telegram-cli` real.

---

## 9. Cobertura por archivo

Ver tabla de §2 (20 archivos, 402 tests). Novedades v1.2:

- **nuevo** `tests/test_e2e_ask_chain.py` (22).
- **ampliado** `tests/test_protocol.py` (+4: `AskQuestion`, `AskResult` v1.2,
  constantes `ASK_INDEX_*`) → 32.
- **adaptado** `tests/test_e2e_ask.py` a los botones nuevos por defecto
  (opciones al inicio + "Otra respuesta"/"Cancelar"); sigue verde.
- **incluido** `tests/test_e2e_probe.py` (9, aportado por cli) para
  `tgc probe token|session`.

No se modificó ningún módulo de producto desde tests.

---

## 10. Limitaciones

1. **Sin prueba contra `api.telegram.org` real**: todo contra el fake. La prueba
   real opcional (`scripts/e2e_live.py`, requiere `TGC_BOT_TOKEN` + móvil) no se
   ejecutó en esta sesión. Tampoco límites reales de Telegram (>20 MB, 429
   reales, long-poll 30 s; el fake capa a 3 s).
2. **Token en texto plano por defecto** (decisión de producto). `doctor` avisa y
   recomienda `tgc set token --encrypt`; con `--encrypt` el token no aparece en
   claro en ningún archivo (test explícito). Riesgo residual: un backup de
   `key.token` copia el token tal cual.
3. **Permisos POSIX** (`0600/0700`) no verificables en Windows: 3 SKIP.
4. **LAN pairing solo en loopback**; `link_qr`/`login --method qr` y aprobación
   interactiva por TTY no tienen E2E (requieren navegador/móvil/2 máquinas).
5. **Cadenas v1.2**: cobertura por CLI/JSON, no se comparan los textos humanos de
   progreso (stderr) salvo que el JSON sea la fuente de verdad; `multi` se prueba
   en una cadena de una pregunta (no mezclando multi + preguntas simples en la
   misma cadena); `--header` no se verifica visualmente; cancelación durante un
   `multi` sin responder no se prueba. Límite de 25 preguntas por cadena
   (implementación) no se estresa a propósito.
6. **Migración legacy**: si el `link.json` cifrado perdió su clave local de
   origen, el ciphertext se conserva pero el token no es legible hasta
   re-loguear/`set token` (best-effort del contrato).
7. **Comandos sin E2E dedicada**: `config show/get/set`, `commands`,
   `capabilities`, `skill`, `version`, `logs --follow`, `serve --foreground` solo
   tienen smoke/manual o cobertura indirecta.
8. **Duración** ~137–152 s (Windows, 402 tests); se prioriza determinismo sobre
   velocidad (homes aislados en auth y cadenas).

---

## 11. Bugs y hallazgos

| # | Módulo | Severidad | Estado | Descripción / reproducción |
|---|---|---|---|---|
| 1 | `daemon.py` | **Alta (bloqueo)** | **Corregido durante v1.2** | El hilo driver de la cadena se lanzaba sin `args=(chain,)`: al responder la Pregunta 1, moría con `TypeError: Daemon._run_ask_chain() missing 1 required positional argument: 'chain'` y la cadena nunca avanzaba (CLI colgado hasta timeout). Repro: `tgc ask Q1 --option a,A --next Q2`, pulsar A; log del daemon con el traceback. Fix: `args=(chain,)`. |
| 2 | `daemon.py` | **Alta (carrera)** | **Corregido durante v1.2** | `_finalize_chain` marcaba `chain.done=True` **antes** de anexar los eventos terminales (`cancelled/timeout/done`); si se cancelaba/expiraba justo tras la Q1, `_op_ask` despertaba con `events` vacío y retornaba sin `done` explícito → el transporte emitía `done` con el último dict (`accepted`, sin `status`) → CLI salía **1** con `AskResult status:"pending"` (~1/3 de las veces). Repro: mandar `/cancel` inmediatamente al ver la Pregunta 1; stream real `['accepted','done']` con `done.data==accepted.data`. Fix: emitir eventos terminales y `done_event` antes de marcar `done` (y/o `done` explícito en `_op_ask` si ya está done). |
| 3 | `daemon.py` | Media | **Corregido durante v1.2** | `--no-free-text` no se respetaba (el texto se aceptaba igual). Detectado por el Lead con sonda independiente; cubierto por `test_no_free_text_ignores_typed_message` y por el flujo "Otra respuesta" con `--no-free-text`. |
| 4 | `cli.py` | Alta (bloqueo) | **Corregido durante v1.1** | `tgc set token` sin argumento con `stdin=DEVNULL` colgaba en `getpass` (Windows: `NUL` da `isatty()==True`). Fix con `GetConsoleMode` y `UsageError` exit 2; regresión cubierta con pipe y DEVNULL (`test_set_token_without_argument_or_env_exits_2`). |
| 5 | `lanpair.py` | Baja | **Abierto** (conocido v1.0) | Tras consumir el código, la siguiente conexión puede devolver `protocol: conexión LAN cortada` en vez de `denied` (host deniega antes de leer `hello` → RST en Windows; nunca entrega payload). El E2E acepta `{denied, protocol}`. |
| 6 | `menus.py` | Baja (mal uso de API) | **Abierto** | `MenuEngine/FormEngine` con un objeto que no es su spec: `_validate()` lanza `MenuError` pero la ruta de error accede a `self.spec.name` → `AttributeError` en vez de devolver `status="error"`. No afecta al CLI. |
| 7 | `formats.py` | Baja | Limitación documentada | Markdown anidado no soportado: `markdown_to_html("**a *b* c**")` produce marcas cruzadas. |
| 8 | `protocol.py` | Baja | Limitación documentada | `protocol.from_dict(Owner, None)` lanza `TypeError` (campos obligatorios + `cls()`); `Owner.from_dict` sí maneja `None`. |
| 9 | Infra de tests | Informativo | **Abierto** | Flakes solo con **varias suites pytest en paralelo** sobre el repo (recursos locales compartidos: puertos UDP de discovery, daemons de homes compartidos por módulo, CPU). Secuencial: 2/2 corridas completas verdes. |
| 10 | Tests v1.2 (míos) | Informativo | Corregido | Un archivo de test v1.1 quedó doble-codificado en UTF-8 por un parche con PowerShell; detectado y reescrito limpio. |

Otros fixes verificados durante v1.2 (reportados por el Lead/core y cubiertos por
la suite; sin entrada propia en la tabla para no duplicar):

- **`daemon.py`: timeout en bucle infinito** — el driver de la cadena hacía
  `continue` al vencer el deadline sin procesar el estado `timeout`, por lo que
  `--timeout`/`--total-timeout` podían no finalizar. Corregido: solo entra a
  timeout con `slot.status=="pending"` y el siguiente ciclo finaliza.
  Cubierto por `test_chain_timeout_on_second_question` y
  `test_chain_total_timeout_cuts_remaining`.
- **`transport.py`: aislamiento de streams** — `Connection.all_updates=False`
  por defecto y `push` solo a conexiones suscritas: los streams `ask` ya no
  reciben eventos `update`/`ping` intercalados (antes el `update` del texto podía
  llegar al stream antes que el `answered`). Sin regresión en los E2E de
  subscribe/menú/form/daemon.

---

## 12. Cambios respecto al informe v1.1

- **Cuantía**: 367 → **402** tests (399 PASS + 3 SKIP); nuevo
  `test_e2e_ask_chain.py` (22), `test_protocol.py` +4 (32) y
  `test_e2e_probe.py` (9, aportado por cli).
- **Producto**: `ask` ahora es una **cadena** (`--next`) con texto libre por
  defecto, controles "Otra respuesta"/"Cancelar"/"Listo", timeout por pregunta y
  `--total-timeout`; JSON `AskResult` v1.2 con `responses[]` y `cancelled_at`;
  compat total con el ask de una pregunta v1.1.
- **Bugs corregidos en v1.2** (con tests de regresión): driver de cadena sin
  `args`, carrera al finalizar/cancelar, timeout del driver en bucle infinito,
  `--no-free-text` ignorado y aislamiento de streams en `transport.py`
  (`all_updates=False`).
- **Evidencia**: §2 (dos corridas), §6 (JSON real de cadena, cancelación, timeout,
  `--no-wait`+`wait`).
