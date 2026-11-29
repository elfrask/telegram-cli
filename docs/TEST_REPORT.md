# Informe de pruebas — `telegram-cli` **v1.1**

Fecha de cierre: **2026-11-28** (America/Caracas) · Entorno: **Windows 11** ·
**Python 3.13.9** · **pytest 9.1.1** · `cryptography` 49, `Pillow` 12,
`PyYAML` 6 disponibles (el producto **no** los requiere para lo esencial).

Este informe usa **evidencia real** de ejecuciones. La regla de las pruebas es
estricta: **nada de red externa** y **nada de `~/.tgc` / `~/.telegram-cli`
reales**. Toda la Bot API se sustituye por `tests/fake_bot_api.py` (servidor
local en `127.0.0.1:0`) y cada test usa su propio `TGC_HOME` temporal.

---

## 1. Cómo ejecutar todo

```powershell
$env:PYTHONIOENCODING = 'utf-8'
python -m pytest -q -p no:cacheprovider          # suite completa (usa el fake)
python -m pytest -p no:cacheprovider -rs         # + línea resumen y skips
python -m pytest --collect-only -q -p no:cacheprovider   # conteo por archivo
python scripts/demo_offline.py                   # demo reproducible sin red
```

Notas de esta máquina:

- `pyproject.toml` ya trae `addopts = "-q"`; añadir otro `-q` en la línea de
  comandos da `-qq` y **pytest 9 oculta la línea resumen**. Para ver
  `N passed, M skipped in …` hay que ejecutar **sin** `-q` extra (`-rs` ayuda).
- El sandbox de la sesión no permite escribir `.pytest_cache`; por eso todos los
  comandos usan `-p no:cacheprovider` (es solo un warning, no afecta).
- `tests/conftest.py` redirige `tmp_path` a `<repo>/.tmp/pytest/…` porque el
  temp del sistema puede estar bloqueado por el sandbox. El `TGC_HOME` de cada
  test también vive ahí y se borra al terminar.
- No ejecutar **dos suites pytest a la vez** sobre el repo: los E2E comparten
  recursos locales (puertos UDP del pairing LAN, daemons del home compartido por
  módulo). Secuencial es determinista (2/2 corridas verdes).

---

## 2. Resultado literal de la suite (v1.1)

Comando (el mismo que documenta el contrato para v1.1):

```text
$ python -m pytest -p no:cacheprovider -rs
...
=========================== short test summary info ===========================
SKIPPED [1] tests\test_config.py:122: permisos POSIX
SKIPPED [1] tests\test_config_auth.py:152: permisos POSIX
SKIPPED [1] tests\test_e2e_auth.py:476: permisos POSIX
364 passed, 3 skipped in 144.18s (0:02:24)
[exit code: 0]
```

Segunda corrida consecutiva (chequeo de flakes): `364 passed, 3 skipped in
132.97s (0:02:12)`, `[exit code: 0]`.

- **Total recolectado: 367 tests** (364 PASS + 3 SKIP; 0 FAIL, 0 ERROR).
- `python -m pytest -q -p no:cacheprovider` (comando pedido) → exit code **0**;
  el progreso son 6 líneas (`... [100%]`) y con `-qq` no imprime resumen.
- Los 3 SKIP son el mismo caso: permisos POSIX `0600/0700` (en Windows no
  aplican). El código de permisos está implementado y se validará en CI POSIX.
- Duración: ~133–145 s en Windows (v1.0 eran ~80–95 s). El aumento es por los
  19 E2E nuevos de autenticación (cada uno arranca `tgc` como subproceso y
  varios hacen `set token` + `login` completo con pairing real).

Conteo real por archivo (`--collect-only -q`, suma = 367):

| archivo | tests | | archivo | tests |
|---|---:|---|---|---:|
| `test_fake_bot_api.py` | 23 | | `test_e2e_link.py` | 12 |
| `test_protocol.py` | 28 | | `test_e2e_send.py` | 9 |
| `test_config.py` | 19 | | `test_e2e_ask.py` | 10 |
| `test_config_auth.py` | 18 | | `test_e2e_menu_form.py` | 7 |
| `test_crypto.py` | 22 | | `test_e2e_notify_inbox.py` | 10 |
| `test_history.py` | 11 | | `test_e2e_security.py` | 5 |
| `test_formats.py` | 43 | | `test_e2e_daemon.py` | 6 |
| `test_qr.py` | 62 | | `test_e2e_auth.py` | 19 |
| `test_api.py` | 22 | | | |
| `test_menus.py` | 26 | | | |
| `test_lanpair.py` | 15 | | **TOTAL** | **367** |

---

## 3. Matriz de pruebas

| Área | Archivos / tests representativos | Tests | Resultado | Evidencia |
|---|---|---:|---|---|
| Bot API falsa (aislada) | `test_fake_bot_api.py`: getUpdates offset/long-poll/cap 3 s, multipart, edición, callbacks, `inject_error` (400/409/429/500), descarga de archivos | 23 | **PASS** | Ejecuta el fake sin producto: valida el contrato HTTP usado por los E2E |
| Modelos/pr otocolo | `test_protocol.py`: serialización, LinkInfo/Settings/MenuSpec/FormSpec/InboundMessage, exit codes | 28 | **PASS** | 0 fallos |
| Config general | `test_config.py`: Paths v1.1, JSON atómico, locks, estado, `save_link`/`load_link` compuestos, tolerancia a corrupción | 19 | **PASS** (18 PASS + 1 SKIP POSIX) | `link_roundtrip` valida token en `key.token`, sesión en `secrets.json` y que el token no está en secrets |
| Config v1.1 credenciales | `test_config_auth.py`: `save_token` plano/cifrado, `delete_token`, fingerprint, `secrets`, `session_summary` (11 claves + fingerprint/mode), `backup_credentials`, `migrate_legacy` idempotente | 18 | **PASS** (17 PASS + 1 SKIP POSIX) | `test_save_token_plain_by_default`, `test_save_token_encrypted_blob_roundtrip`, `test_migrate_legacy_link_json` |
| Crypto | `test_crypto.py`: AES-GCM/plain-b64, redacción de tokens, códigos, b64 | 22 | **PASS** | Token nunca en logs/blob en claro |
| Historial | `test_history.py`: append/tail, redacción, rotación, concurrencia | 11 | **PASS** | Sin tokens en `history.jsonl` |
| Formatos | `test_formats.py`: Markdown/HTML, split 4096, caption 1024, plantillas, salida segura cp1252 | 43 | **PASS** | |
| QR + decodificador independiente | `test_qr.py` + `qr_decoder.py`: roundtrip v1–v10, ECL L/M/Q/H, máscaras 0–7, capacidad exacta, ASCII y PNG, detección de matrices manipuladas | 62 | **PASS** | Ver §7 (decodificador propio BCH/RS) |
| Cliente Bot API | `test_api.py`: getMe, envíos, multipart grande (~200 KB), descarga y `max_bytes`, reintentos 429/5xx, 4xx sin reintento, 409 no reintentado, token no filtrado | 22 | **PASS** | |
| Menús/forms (motor) | `test_menus.py`: cliente IPC falso, navegación/back, timeout/cancel, validación de specs, acciones, formulario completo | 26 | **PASS** | |
| LAN pairing | `test_lanpair.py`: discovery loopback, handshake X25519+HKDF+AES-GCM, código erróneo, 3 intentos, aprobación, un solo uso | 15 | **PASS** | Bug conocido §11 |
| **E2E autenticación v1.1** | `test_e2e_auth.py`: `set token` (plano/`--encrypt`/inválido/`--no-verify`/sin token/env), `set api-base`, `login` (sin token, código, exit 9, `--force`+backup, free `--method code`), `logout` (conserva token / `--all`), `unlink` compat, migración v1.0 y `TGC_LEGACY_HOME`, `status`/`doctor`, permisos POSIX | 19 | **PASS** (18 PASS + 1 SKIP POSIX) | Ver §4, §5 y §8 |
| E2E link (compat) | `test_e2e_link.py`: link token + deep link + QR, `--method code`, `TGC_BOT_TOKEN`, already_linked exit 9, `--force`→`backups/<ts>/`, código de un solo uso, chat privado, usuario sin código, token inválido exit 7, unlink+status | 12 | **PASS** | Sin `link.json`; token en `key.token`, sesión en `secrets.json` |
| E2E envío | `test_e2e_send.py`: Markdown→HTML, plano/silent/reply, documento/photo, múltiples archivos, split >4096, exit 4/2 | 9 | **PASS** | Mensajes y bytes verificados en el fake |
| E2E ask | `test_e2e_ask.py`: opciones por callback, texto libre por reply, único ask pendiente, timeout exit 3, `/cancel`, `--no-wait`+`wait`+`pending`, multi, 2 asks concurrentes sin cruzarse | 10 | **PASS** | |
| E2E menú/form | `test_e2e_menu_form.py`: navegación/back editando el mismo mensaje, cancel, timeout, formulario con validación+resumen, mismatch de spec | 7 | **PASS** | |
| E2E notify/inbox/history | `test_e2e_notify_inbox.py`: notify 4 tipos+details+duración+archivo, inbox documento/foto descargados y `inbox get`, history redactado | 10 | **PASS** | |
| E2E seguridad | `test_e2e_security.py`: no-owner y grupos ignorados, callback de intruso rechazado, comandos de owner, token solo en `key.token`, `secrets.json` sin token, `--encrypt` sin token en claro en NINGÚN archivo | 5 | **PASS** | `_scan_for_token` recorre todo el home |
| E2E daemon/IPC | `test_e2e_daemon.py`: ping/status/history por IPC directo, serve idempotente+stop, reinicio conservando offset sin duplicar, comandos concurrentes, ask+send concurrentes, pending en status | 6 | **PASS** | |

---

## 4. Almacenamiento nuevo (v1.1): `key.token` + `secrets.json`

Layout bajo `~/.tgc` (override `TGC_HOME`), validado por
`test_config.py::test_paths_layout` y `test_config_auth.py::test_paths_v11_layout`:

| archivo | contenido | permisos |
|---|---|---|
| `key.token` | **solo el token** del bot. Texto plano por defecto; si empieza por `{` es blob JSON AES-256-GCM | `0600` POSIX |
| `secrets.json` | sesión: `owner` (cuenta destino), `bot`, `api_base`, pairing; **nunca el token** | `0600` POSIX |
| `backups/<UTC ts>/` | copia de `key.token`+`secrets.json` antes de `--force`/`logout` | dir privado |
| `link.json.migrated` | backup del layout v1.0 tras migrar | |
| `key` | clave local AES (solo si algo va cifrado) | `0600` POSIX |

Invariantes comprobados:

1. **Token plano por defecto** (`set token`): `key.token` contiene el token
   literal, sin `{`, y `secrets.json` no lo contiene ni contiene un patrón
   `123456:AA…` (`test_e2e_auth.py::test_set_token_plain_default`,
   `test_e2e_security.py::test_token_and_secrets_never_appear_in_files`).
2. **`--encrypt`**: `key.token` empieza por `{` con `alg="aes-256-gcm"`; el
   token no aparece en claro en **ningún** archivo del home; `login` y el daemon
   lo descifran y envían correctamente
   (`test_set_token_encrypted_and_daemon_uses_it`).
3. **`secrets.json` jamás lleva el token**, solo `token_fingerprint`
   `sha256:<16hex>` y `token_encrypted`
   (`test_login_code_creates_session_without_token`).
4. **Sin sesión no se opera**: tras `set token` la sesión es `null` y `send`
   sale 4 hasta que se hace `login` (probado en `test_logout_keeps_token…`).
5. **Permisos POSIX**: `key.token` y `secrets.json` `0600`; home y `backups/`
   `0700` (`test_credentials_permissions_posix`; SKIP en Windows).

Evidencia literal (corrida real contra el fake):

```text
$ tgc set token <TOKEN> --api-base http://127.0.0.1:57027 --json
{"ok": true, "bot": {"id": 123456789, "username": "tgc_fake_bot", "name": "TGC Fake Bot"},
 "token_file": "…\\home\\key.token", "encrypted": false,
 "fingerprint": "sha256:86142783810d57f8",
 "warnings": ["el token se guarda en TEXTO PLANO (0600); usa `tgc set token --encrypt` …"]}

$ tgc status --json          # antes del login
{"ok": true, "running": false, "linked": false, "logged_in": false,
 "session": {"logged_in": false, "bot": null, "owner": null, "method": null,
             "token_present": true, "token_encrypted": false,
             "token_fingerprint": "sha256:86142783810d57f8", …},
 "paths": {"home": "…", "token_file": "…\\key.token", "secrets_file": "…\\secrets.json"}, …}
```

`secrets.json` real tras `login --method code` (sin token):

```json
{"version": 1,
 "session": {"created_at": 1795922728.57, "logged_in_at": 1795922728.57,
  "method": "code",
  "bot": {"id": 123456789, "username": "tgc_fake_bot", "name": "TGC Fake Bot"},
  "owner": {"user_id": 424242, "chat_id": 424242, "username": "owner_test",
            "first_name": "Owner"},
  "token_fingerprint": "sha256:86142783810d57f8", "token_encrypted": false},
 "pairing": null, "api_base": "http://127.0.0.1:57027"}
```

`tgc doctor --json` (extracto de checks reales):

```json
[{"name": "token_file", "status": "warn",
  "detail": "…\\key.token · texto plano 0600",
  "hint": "Sugerencia: `tgc set token --encrypt` para cifrar el token."},
 {"name": "session", "status": "ok",
  "detail": "sesion iniciada: @tgc_fake_bot (owner @owner_test, metodo code) · api_base …"},
 {"name": "token", "status": "ok", "detail": "getMe OK: @tgc_fake_bot (token 123456789:***)"}]
```

`logout` / `logout --all` (idempotentes, backup previo):

```text
$ tgc logout --yes --json
{"ok": true, "logged_out": true, "token_removed": false,
 "backup": "…\\backups\\20261129T032531Z"}
# key.token sigue existiendo; secrets.json.session = null

$ tgc logout --all --yes --json
{"ok": true, "logged_out": true, "token_removed": true,
 "backup": "…\\backups\\20261129T032532Z"}
# key.token ya no existe
```

`login --method code` imprime (por **stderr**, stdout solo JSON con `--json`):
deep link `https://t.me/<bot>?start=XXXXXXXX`, la línea exacta
`Código de vinculación: XXXXXXXX`, instrucciones y QR ASCII.
`--force` crea `backups/<ts>/` con `key.token` + `secrets.json` y re-loguea
(`test_login_already_logged_exit_9_and_force_backup`,
`test_e2e_link.py::test_already_linked_exit_9_and_force`).

---

## 5. Autenticación en dos pasos: casos cubiertos (exit codes reales)

| Caso | Comando | Exit | Test |
|---|---|---:|---|
| Guardar token válido (plano 0600) | `tgc set token <T> --json` | 0 | `test_set_token_plain_default` |
| Guardar token cifrado AES-GCM | `tgc set token <T> --encrypt` | 0 | `test_set_token_encrypted_and_daemon_uses_it` |
| `set api-base` sin token | `tgc set api-base URL` | 0 | `test_set_api_base_persists_without_token` |
| Token rechazado por getMe | `tgc set token 999:WRONG` | **7** | `test_set_token_invalid_exits_7` |
| `--no-verify` no valida y escribe | `tgc set token <X> --no-verify` | 0 | `test_set_token_no_verify_writes_without_network` |
| Sin token ni TTY (pipe/EOF y DEVNULL) | `tgc set token --json` | **2** | `test_set_token_without_argument_or_env_exits_2` |
| Token desde `TGC_BOT_TOKEN` | `tgc set token` (env) | 0 | `test_set_token_reads_env_token` |
| Login sin token guardado | `tgc login` | **4** (+ pista `tgc set token`) | `test_login_without_token_exits_4` |
| Login con `/start CODE` | `tgc login` | 0 | `test_login_code_creates_session_without_token` |
| Segundo login sin `--force` | `tgc login` | **9** (sesión intacta) | `test_login_already_logged_exit_9_and_force_backup` |
| `--force` → backup + re-login | `tgc login --force` | 0 | idem |
| `--method code` muestra código/deep link | `tgc login --method code` | 0 | `test_login_method_code_prints_code` |
| `logout` conserva token y borra sesión | `tgc logout --yes` | 0 | `test_logout_keeps_token_and_clears_session` |
| `logout --all` borra también el token | `tgc logout --all --yes` | 0 | `test_logout_all_removes_token` |
| Compat `link` = set token + login | `tgc link --token T` | 0 | `test_link_compat_creates_token_and_session` |
| Compat `unlink --keep-token` = logout | `tgc unlink --keep-token --yes` | 0 | `test_unlink_all_and_keep_token` |
| Compat `unlink` = logout `--all` | `tgc unlink --yes` | 0 | idem |
| `status --json` con auth | `tgc status --json` | 0 | `test_status_and_doctor_expose_auth_state` |
| `doctor --json` token/sesión | `tgc doctor --json` | 0 | idem |

---

## 6. E2E funcional (v1.0 conservado, actualizado a v1.1)

Los 59 E2E de interacción siguen verdes con el almacenamiento nuevo (el
`conftest` compone la vista `link_data()` desde `key.token` + `secrets.json`; ya
no lee `link.json` salvo en el test de migración):

- **link/one-time/seguridad**: link token + deep link + QR, `--method code`,
  `TGC_BOT_TOKEN`, already_linked 9, `--force` → `backups/<ts>/`, código de un
  solo uso, solo chat privado, usuario sin código ignorado, token inválido 7.
- **envío**: Markdown→HTML, plano/silent/reply, documento/foto/múltiple,
  split >4096, exit 2/4.
- **ask**: opciones por callback, free-text por reply y único pendiente,
  timeout 3, `/cancel`, `--no-wait`/`wait`/`pending`, multi, concurrencia sin
  cruce.
- **menú/form**: navegación con edición del mismo mensaje, back, cancel,
  timeout, validación+resumen.
- **notify/inbox/history**: 4 tipos con details/duración/archivo, descarga de
  documento y foto al `inbox/`, `inbox get`, historial redactado.
- **seguridad**: no-owner/grupos ignorados, callback de intruso → “No
  autorizado” sin resolver el ask, comandos del owner, token solo en
  `key.token` (y con `--encrypt` en ninguno).
- **daemon/IPC**: ping/status/history directos, serve idempotente/stop,
  reinicio conservando offset sin duplicar, concurrencia CLI y ask+send.

---

## 7. QR: verificación con decodificador independiente

El encoder QR (`telegram_cli/qr.py`, versiones 1–10, ECL L/M/Q/H, máscaras 0–7)
se valida con un **decodificador propio** en `tests/qr_decoder.py` que **no
importa** el encoder y re-deriva desde la matriz:

- información de formato **BCH(15,5)** en sus **dos copias** (generador `0x537`,
  máscara `0x5412`): verifica ECL y máscara;
- información de versión **BCH(18,6)** (`0x1F25`) para v≥7;
- mapa de módulos de función (finder/separador/timing/alignment/formato/versión);
- lectura en zigzag, desentrelazado por bloques y **síndromes Reed-Solomon**
  (GF(256), primitivo `0x11D`) → ECC correcto;
- segmentos byte UTF-8 → texto exacto.

Cobertura (`tests/test_qr.py`, 62 tests): roundtrip de payloads ASCII/UTF-8/
emoji/deep-link/vacío, todas las ECL, todas las máscaras, versiones 1–10,
capacidad exacta (+1 byte → `QRError`), roundtrip desde render ASCII
(`charset="ascii"`) y desde **PNG** (píxeles vía Pillow), y detección de
matrices manipuladas (módulo de datos, formato y versión). El decodificador
**detecta** errores de ECC por síndromes, no los corrige (no hace falta: el
encoder debe producir 0 síndromes); no cubre versiones > 10 porque el encoder
tampoco.

Evidencia complementaria del owner de `link` (fuera de la suite): **73 QR de
referencia** externos decodificados a mano/offline con su propio script
`.scratch/link/*` (no hay red en el repo; referencias guardadas en disco).

**Aceptación humana con el móvil**: con `tgc login --method code` (o
`tgc link`), en el stderr aparecen el deep link `https://t.me/<bot>?start=CODE`
y el QR ASCII. Escanear el QR con la cámara del móvil, pulsar “Start” y
comprobar que el código impreso en el terminal coincide con el del enlace. Para
PNG: `tgc login --method qr` genera el PNG en `pairing/`; abrirlo y escanearlo.
La automatización verifica el contenido del QR por decodificador propio; el
escaneo físico es el único paso manual y queda fuera de la suite.

---

## 8. Migración v1.0 → v1.1 (link.json)

Escenario cubierto (`test_e2e_auth.py::test_migration_from_legacy_link_json` y
`test_migration_from_tgc_legacy_home_override`; unitario en
`test_config_auth.py::test_migrate_legacy_link_json`):

1. Home con layout v1.0: `link.json` (`LinkInfo` v1 con `token_enc` AES-GCM,
   `owner`, `bot_username`, `api_base`) + `key` local.
2. Cualquier comando que cargue credenciales (`tgc status`/`doctor`/`send`, y
   también `linker.set_token/login`) dispara `config.migrate_legacy`.
3. Resultado: `key.token` (token descifrado, cifrado re-cifrado con la clave del
   home nuevo o texto plano para `plain-b64`), `secrets.json` con
   `session.owner` + `session.bot` (nunca token) y el original renombrado a
   `link.json.migrated`.
4. **Idempotente**: si ya existe `key.token` o `secrets.json` no toca nada; una
   segunda pasada no duplica archivos ni backups.
5. `TGC_LEGACY_HOME` permite migrar desde otro directorio (p. ej.
   `~/.telegram-cli`); también se renombra allí a `link.json.migrated`.
6. Sin `TGC_LEGACY_HOME` y con `TGC_HOME` explícito **no** se lee el
   `~/.telegram-cli` real (los tests siempre definen `TGC_HOME` → aislamiento).

Verificación literal: tras `status --json` en el test, `key.token` descifra al
token del fake, `secrets.json` contiene owner `424242`/bot `tgc_fake_bot` y no
contiene el token, `link.json` desaparece y existe `link.json.migrated`;
después, `tgc send` funciona con la sesión migrada (probado).

---

## 9. Cobertura por archivo

Ver tabla de §2. Los archivos nuevos/actualizados en v1.1 son:

- **nuevos**: `tests/test_config_auth.py` (18), `tests/test_e2e_auth.py` (19).
- **actualizados**: `tests/conftest.py` (helpers `token_file`/`secrets_file`/
  `token_raw`/`token_plain`/`token_blob`/`secrets_data`/`session_data`/
  `link_data` compuesto, `set_token`/`login`/`logout`, `backup_dirs`,
  `run(devnull_stdin=…)`), `test_config.py` (Paths v1.1 y `save_link`
  compuesto), `test_e2e_link.py` (token en `key.token`, sesión en
  `secrets.json`, `--force` → `backups/<ts>/`), `test_e2e_security.py` (token
  solo en `key.token`; con `--encrypt` en ningún archivo).

Todo el código de producto era **ajeno** (core/link/cli/interact); los tests no
modifican módulos del producto.

---

## 10. Limitaciones

1. **Sin prueba contra `api.telegram.org` real**: la suite usa siempre el fake.
   `scripts/e2e_live.py` (requiere `TGC_BOT_TOKEN` + móvil) sigue siendo la
   prueba real opcional y no se ejecutó en esta sesión. Tampoco se probaron
   límites reales de Telegram (archivos >20 MB, 429 reales, long-poll de 30 s;
   el fake capa el long-poll a 3 s por velocidad).
2. **Token en texto plano por defecto** (decisión de producto: mismo modelo que
   `~/.ssh`). `tgc doctor` avisa con `status="warn"` y recomienda
   `tgc set token --encrypt`; con `--encrypt` el token no aparece en claro en
   ningún archivo del home (test explícito). Riesgo residual documentado: un
   backup de `key.token` copia el token tal cual.
3. **Permisos POSIX no verificables en Windows**: los 3 tests de `0600/0700`
   quedan SKIP; la lógica existe y se ejercitará en POSIX.
4. **LAN pairing solo en loopback** (descubrimiento UDP + TCP en `127.0.0.1`,
   con `TGC_LAN_PORT` propio); no se probó en dos máquinas reales ni el broadcast
   entre interfaces. `link_qr` (página LAN) y `login --method qr` no tienen E2E
   automatizado (requieren navegador/móvil); la página es HTTP sin TLS y el
   token viaja cifrado con clave efímera (documentado en `docs/LINKING.md`).
5. **Rutas TTY no automatizadas**: prompt interactivo bien resuelto (getpass) y
   aprobación interactiva de `link lan --serve`; sí se cubre el caso sin TTY
   (pipe y DEVNULL → exit 2/0 sin colgar).
6. **Migración**: si el `link.json` legacy estaba cifrado y falta la clave local
   del home de origen, el ciphertext se conserva pero el token no es legible
   hasta re-loguear/`set token` (comportamiento best-effort del contrato).
7. **Comandos sin cobertura E2E dedicada**: `doctor`/`status` sí (auth), pero
   `config show/get/set`, `commands`, `capabilities`, `skill`, `version`,
   `logs --follow` y `serve --foreground` solo tienen smoke manual o cobertura
   indirecta.
8. **Duración**: ~133–145 s (Windows, 367 tests). Objetivo original de v1.0 era
   < 120 s; v1.1 añade 19 E2E de auth con homes aislados. Se prioriza
   determinismo sobre velocidad; no se comparten homes entre tests de auth a
   propósito.

---

## 11. Bugs y hallazgos

| # | Módulo | Severidad | Estado | Descripción / reproducción |
|---|---|---|---|---|
| 1 | `cli.py` | Alta (bloqueo) | **Corregido durante v1.1** | `tgc set token` sin argumento con `stdin=DEVNULL` (caso agente) **colgaba** en `getpass` en Windows (`NUL` da `isatty()==True`). Fix de cli: `_stdin_has_console()` con `GetConsoleMode` y `UsageError` exit 2 antes de getpass. Regresión cubierta en `test_set_token_without_argument_or_env_exits_2` (pipe y DEVNULL, sin timeout). Verificado: exit 2 en ~0.5 s. |
| 2 | `lanpair.py` | Baja | **Abierto** (conocido v1.0) | Tras consumir el código, la siguiente conexión puede devolver `protocol: conexión LAN cortada` en vez de `denied` (el host deniega antes de leer el `hello` → RST en Windows). Nunca entrega payload. Repro: emparejar correcto y repetir `PairClient(peer, MISMO_CODIGO).fetch()` en bucle. El E2E acepta `{denied, protocol}` y está documentado. |
| 3 | `menus.py` | Baja (mal uso de API) | **Abierto** | `MenuEngine(client, object())`/`FormEngine(...)`: `_validate()` lanza `MenuError`, pero la ruta de error llama a `_result()` → `self.spec.name` → `AttributeError` en vez de devolver `status="error"`. No afecta al CLI (siempre pasa specs válidos). |
| 4 | `formats.py` | Baja | Limitación documentada | Markdown anidado no soportado: `markdown_to_html("**a *b* c**")` → `'*<i>a </i>b<i> c</i>*'`. El contrato no promete anidamiento. |
| 5 | `protocol.py` | Baja | Limitación documentada | `protocol.from_dict(Owner, None)` lanza `TypeError` (Owner tiene campos obligatorios y el helper hace `cls()`); `Owner.from_dict` sí maneja `None`. No afecta al producto. |
| 6 | Infra de tests | Informativo | **Abierto** | Flakes solo con **varias suites pytest en paralelo** sobre el repo (recursos locales compartidos: puertos UDP de discovery, CPU/GIL). Secuencial: 2/2 corridas completas verdes. Recomendación: no ejecutar dos pytest a la vez. |
| 7 | Tests v1.1 (míos) | Informativo | Corregido | El primer barrido v1.1 destapó 3 tests v1.0 que asumían `link.json`/`link.bak`; se actualizaron a `key.token`+`secrets.json`+`backups/<ts>/`. También un archivo de test quedó doble-codificado al parchearlo con PowerShell; detectado y reescrito en UTF-8. |

---

## 12. Cambios respecto al informe v1.0

- **Cuantía**: 330 → **367** tests (364 PASS + 3 SKIP); nuevos
  `test_config_auth.py` (18) y `test_e2e_auth.py` (19).
- **Almacenamiento**: `link.json` v1.0 → `key.token` + `secrets.json`; backups a
  `backups/<ts>/` (ya no `link.bak`); migración automática con
  `link.json.migrated`.
- **Superficie**: `tgc set token` / `tgc login` / `tgc logout` (+ `set api-base`)
  y compatibilidad total de `tgc link`/`tgc unlink`.
- **Seguridad verificada**: el token solo está en `key.token` cuando el modo es
  texto plano; `secrets.json`, historial, logs y estado nunca lo contienen; con
  `--encrypt` no aparece en claro en ningún archivo.
