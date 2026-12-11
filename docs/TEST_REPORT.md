# Informe de pruebas — `telegram-cli` **v1.4 (servidor local + bandeja)**

Fecha de cierre: **2026-12-10** (America/Caracas) · Entorno: **Windows 11** ·
**Python 3.13.9** · **pytest 9.1.1** · `cryptography` 49, `Pillow` 12, `PyYAML` 6
disponibles. Versión del producto verificada: **1.0.0** (servidor local
`tgc server`, bandeja de mensajes `tgc inbox`, `tgc skill`; el modo túnel/watch
ya **no existe**).

Este informe usa **evidencia real** de ejecuciones. Regla estricta: **nada de red
externa**, nada de `~/.tgc`/`~/.telegram-cli` reales. Toda la Bot API se sustituye
por `tests/fake_bot_api.py` (127.0.0.1:0) y cada test usa su propio `TGC_HOME`.

---

## 1. Cómo ejecutar todo

```powershell
$env:PYTHONIOENCODING = 'utf-8'
python -m pytest -q -p no:cacheprovider          # suite completa (fake, sin red)
python -m pytest -p no:cacheprovider -rs         # + línea resumen y skips
python -m pytest --collect-only -q -p no:cacheprovider   # conteo por archivo
python scripts/demo_offline.py                   # demo de mensajería/menús/forms
```

Notas de esta máquina:

- `pyproject.toml` ya trae `addopts = "-q"`; añadir otro `-q` da `-qq` y pytest 9
  **oculta la línea resumen**. Para verla: sin `-q` extra y con `-rs`.
- El sandbox no permite escribir `.pytest_cache`; todos los comandos usan
  `-p no:cacheprovider` (solo warning).
- `tmp_path` y `TGC_HOME` viven bajo `<repo>/.tmp/pytest/…` y se borran al acabar
  cada test; **nunca** se toca el `~/.tgc` real.
- **No ejecutar dos suites pytest a la vez** sobre el repo: los E2E comparten
  recursos locales (daemons por módulo, puertos UDP de discovery LAN). Secuencial
  es determinista.

---

## 2. Composición de la suite (v1.4)

Conteo real por archivo (`python -m pytest --collect-only -q`):

| archivo | tests | | archivo | tests |
|---|---:|---|---|---:|
| `test_fake_bot_api.py` | 23 | | `test_e2e_link.py` | 12 |
| `test_protocol.py` | 32 | | `test_e2e_send.py` | 9 |
| `test_config.py` | 19 | | `test_e2e_ask.py` | 10 |
| `test_config_auth.py` | 18 | | `test_e2e_ask_chain.py` | 22 |
| `test_crypto.py` | 22 | | `test_e2e_menu_form.py` | 8 |
| `test_history.py` | 11 | | `test_e2e_notify_inbox.py` | 10 |
| `test_formats.py` | 43 | | `test_e2e_security.py` | 5 |
| `test_qr.py` | 62 | | `test_e2e_daemon.py` | 6 |
| `test_api.py` | 22 | | `test_e2e_auth.py` | 19 |
| `test_menus.py` | 26 | | `test_e2e_probe.py` | 9 |
| `test_lanpair.py` | 15 | | `test_e2e_screenshot.py` | 13 |
| `test_frozen.py` | 7 | | `test_e2e_server.py` | 8 |
| | | | `test_e2e_skill.py` | 6 |
| | | | **TOTAL** | **437** |

- **Total recolectado: 437 tests** (434 ejecutables + 3 SKIP POSIX).
- **3 SKIP** en Windows (permisos POSIX `0600/0700`): `test_config.py`,
  `test_config_auth.py` y `test_e2e_auth.py`.
- Los demás se ejecutan contra la Bot API falsa en localhost, sin red externa.
- La suite completa tarda ~4–5 min en Windows; se prioriza el determinismo a la
  velocidad y no debe correr en paralelo con otra suite.
- Conteo al cierre de esta ronda: si se añaden tests, se regenera con
  `python -m pytest --collect-only -q -p no:cacheprovider`.

---

## 3. Matriz de pruebas

| Área | Archivos / tests representativos | Tests | Resultado | Evidencia |
|---|---|---:|---|---|
| Bot API falsa | getUpdates/offset/long-poll cap 3 s, multipart (photo lista), edición, callbacks, errores inyectados, descarga | 23 | **PASS** | fake aislado |
| Protocolo | serialización, `AskQuestion`/`AskResult` v1.2, LinkInfo/Settings/Menu/Form, constantes | 32 | **PASS** | |
| Config general | Paths v1.1, JSON atómico, locks, estado, link compuesto | 19 | **PASS** (18+1 SKIP POSIX) | |
| Credenciales | save/load token plano/cifrado, secrets, session_summary, backups, migración legacy | 18 | **PASS** (17+1 SKIP POSIX) | |
| Crypto | AES-GCM/plain-b64, redacción, códigos, b64 | 22 | **PASS** | |
| Historial | append/tail, redacción, rotación, concurrencia | 11 | **PASS** | |
| Formatos | Markdown/HTML, split 4096, caption, plantillas, cp1252 | 43 | **PASS** | |
| QR + decodificador propio | v1–10, ECL, máscaras, capacidad, ASCII+PNG, matrices manipuladas | 62 | **PASS** | §6 |
| Cliente Bot API | getMe, multipart, descarga, reintentos 429/5xx, 4xx/409, sin token en errores | 22 | **PASS** | |
| Menús/forms | motor con cliente IPC falso, navegación, validación, form completo | 26 | **PASS** | |
| LAN pairing | discovery loopback, X25519/AES-GCM, código erróneo, un solo uso | 15 | **PASS** | bug abierto §10 |
| E2E screenshot | `tgc screenshot` con `grab_region` simulado y envío `$captures` contra el fake | 13 | **PASS** | aportado por otros owners |
| E2E probe | `tgc probe token\|session` (getMe, envío real, sin token en salida) | 9 | **PASS** | aportado por cli |
| E2E cadenas v1.2 | cadena 2/3, "Otra respuesta", cancelar, timeout, total-timeout, no-wait+wait, multi, compat, JSON | 22 | **PASS** | §4 |
| E2E ask v1.1 | opciones, texto libre, timeout, /cancel, pending, concurrencia | 10 | **PASS** | |
| E2E auth v1.1 | set token/login/logout, `--encrypt`, backups, migración, status/doctor | 19 | **PASS** (18+1 SKIP POSIX) | |
| E2E link | deep link/QR, already_linked 9, `--force` backups, one-time, seguridad, unlink | 12 | **PASS** | |
| E2E envío | markdown/plain/silent/reply, documentos/fotos, split | 9 | **PASS** | |
| E2E menú/form | navegación/back mismo mensaje, cancel, timeout, form, spec `--file` (regresión) | 8 | **PASS** | |
| E2E notify/inbox/history | notify 4 tipos+archivo, inbox documento/foto, history redactado | 10 | **PASS** | |
| E2E servidor/bandeja (v1.4) | `server` idempotente, `status`, restart sin perder cola, recepción tras reinicio, mensajes con `reply_to`, adjuntos con caption, `inbox wait` (mensaje en vivo y timeout), shutdown | 8 | **PASS** | `test_e2e_server.py` |
| Skill/CLI (v1.4) | `skill` imprime el SKILL.md completo, `--json` con `content`, `--install DIR`, `--help` sin túnel y sin alias ocultos, capabilities con `server`/`inbox wait`/`skill` | 6 | **PASS** | `test_e2e_skill.py` |
| E2E seguridad | no-owner/grupos ignorados, callback intruso, token solo en key.token | 5 | **PASS** | |
| E2E daemon/IPC | ping/status/history, `server`/`shutdown`, reinicio sin duplicar, concurrencia | 6 | **PASS** | |
| Contrato frozen | `__daemon-bootstrap` (argv exacto, spawn del EXE), flag interno oculto | 7 | **PASS** | `test_frozen.py` |

---

## 4. Cadenas de preguntas (v1.2) — resumen

`todo` se mantiene verde (22 tests). Cambios clave: `tgc ask Q --next Q2 …` encadena;
texto libre **por defecto**; botones "✍️ Otra respuesta" (`-2`), "✖ Cancelar"
(`-1`) y "✅ Listo" (`-3` en multi); timeout por pregunta + `--total-timeout`;
JSON `AskResult` con `responses[]`/`cancelled_at`; exit 0/3/1/4.
Evidencia literal completa (answered/cancelled/timeout/`--no-wait`+`wait`) en el
historial de la ronda v1.2 y en `tests/test_e2e_ask_chain.py`.

---

## 5. Autenticación en dos pasos (v1.1) — resumen

`set token` (plano 0600 por defecto / `--encrypt` AES-GCM), `login` (código +
deep link + QR; ya logueado → 9; `--force` → backup `backups/<ts>/`), `logout`
(conserva token / `--all`), `link`/`unlink` compat. `secrets.json` nunca contiene
el token; migración automática `link.json` → `key.token`+`secrets.json`+
`link.json.migrated` (idempotente, `TGC_LEGACY_HOME`). `doctor` avisa si el token
está en claro. Evidencia y casos en `test_e2e_auth.py`/`test_config_auth.py`.

---

## 6. QR: verificación con decodificador independiente

`tests/qr_decoder.py` (no importa el encoder) re-deriva formato BCH(15,5) en sus
dos copias, versión BCH(18,6), mapa de función, lectura zigzag, desentrelazado,
síndromes Reed-Solomon (GF(256), `0x11D`) y segmentos byte UTF-8. 62 tests:
v1–10, ECL L/M/Q/H, máscaras 0–7, capacidad exacta, ASCII y PNG, matrices
manipuladas. Aceptación humana: escanear el QR con el móvil y comprobar que el
código del deep link coincide con el terminal; 73 QR de referencia externos
verificados por el owner de `link`.

---

## 7. Migración v1.0 → v1.1 (sigue cubierta)

`link.json` v1.0 → `key.token` + `secrets.json` + `link.json.migrated`,
idempotente; `TGC_LEGACY_HOME`; la sesión migrada envía con el daemon. Tests:
`test_e2e_auth.py::test_migration_*`, `test_config_auth.py::test_migrate_legacy_*`.

---

## 8. Cobertura por archivo

Ver §2 (25 archivos de test, 437 tests). En esta ronda se añadieron
`test_e2e_server.py` (8: lifecycle del servidor y bandeja de mensajes) y
`test_e2e_skill.py` (6: skill completa, ayuda/capabilities). Se actualizó
`tests/test_frozen.py` (sin `plug_install`) y `scripts/smoke_exe.py` (usa
`server`/`server shutdown`/`skill`/`inbox list`). No se modificaron módulos de
producto desde tests.

---

## 9. Limitaciones

1. **Sin red real ni móvil**: Bot API falsa en todos los tests; `scripts/e2e_live.py`
   (opcional con `TGC_BOT_TOKEN`) no se ejecutó. Límites reales de Telegram
   (>20 MB, 429, long-poll 30 s) no probados (fake capa a 3 s).
2. **Permisos POSIX** `0600/0700` no verificables en Windows: 3 SKIP.
3. **Screenshot** (aportado): captura real depende del escritorio; el test simula
   `grab_region` y sólo el envío de `$captures` va por la Bot API falsa.
4. **`inbox wait` en tests**: el mensaje en vivo se envía con el fake ~0,6 s
   después de arrancar el CLI (margen para que se suscriba); no se prueba con la
   Bot API real.
5. **Duración**: ~4–5 min (Windows); se prioriza determinismo a velocidad.

---

## 10. Bugs y hallazgos

| # | Módulo | Severidad | Estado | Descripción / reproducción |
|---|---|---|---|---|
| 1 | `daemon.py` (ask cadenas) | **Alta (bloqueo)** | Corregido v1.2 | Driver sin `args=(chain,)`: al responder Q1 el hilo moría (`TypeError`) y la cadena no avanzaba. Cubierto por la suite de cadenas. |
| 2 | `daemon.py` (ask cadenas) | **Alta (carrera)** | Corregido v1.2 | `_finalize_chain` publicaba `done` antes de los eventos terminales → con cancelación/timeout inmediatos el CLI salía 1 con `status:"pending"`. Cubierto con 3 corridas verdes de la suite. |
| 3 | `daemon.py` (ask cadenas) | Media | Corregido v1.2 | Timeout del driver en bucle infinito (`continue` sin procesar estado) y `--no-free-text` ignorado. |
| 4 | `cli.py` | Alta (bloqueo) | Corregido v1.1 | `tgc set token` sin argumento con `stdin=DEVNULL` colgaba en `getpass` (Windows `NUL` da `isatty()==True`). Regresión cubierta con pipe y DEVNULL. |
| 5 | `lanpair.py` | Baja | Abierto (v1.0) | Tras consumir el código, la conexión siguiente puede devolver `protocol: conexión LAN cortada` en vez de `denied` (RST al denegar antes de leer `hello`). Nunca entrega payload; test tolera ambos. |
| 6 | `menus.py` | Baja (mal uso API) | Abierto | `MenuEngine/FormEngine` con spec de tipo inválido → `AttributeError` en la ruta de error en vez de `status="error"`. No afecta al CLI. |
| 7 | `formats.py` | Baja | Limitación | Markdown anidado no soportado (`**a *b* c**`). |
| 8 | `protocol.py` | Baja | Limitación | `protocol.from_dict(Owner, None)` lanza `TypeError` (campos obligatorios); `Owner.from_dict` sí maneja `None`. |
| 9 | Infra de tests | Informativo | Abierto | Flakes solo con **varias suites pytest en paralelo** sobre el repo (daemons/homes compartidos por módulo, puertos UDP). Secuencial: verde. No ejecutar dos suites a la vez. |

---

## 11. Cambios respecto al informe v1.3

- **Cuantía**: la suite recolecta **437 tests** (434 ejecutables + 3 SKIP POSIX).
  Nuevos en la ronda: `test_e2e_server.py` (8) y `test_e2e_skill.py` (6).
- **Producto**: se eliminó por completo el modo túnel/watch y sus plugins; se
  añadió el **servidor local** (`tgc server`, `server restart`, `server shutdown`,
  `server status`), la **cola de mensajes del owner** (`tgc inbox list/get/wait`
  con `reply_to` y adjuntos) y `tgc skill` completo (sin túnel).
- **Evidencia**: §2 (composición de la suite), §3 (matriz, filas v1.4) y §6 (QR
  con decodificador independiente).
