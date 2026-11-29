# Informe de pruebas — `telegram-cli` **v1.3**

Fecha de cierre: **2026-11-29** (America/Caracas) · Entorno: **Windows 11** ·
**Python 3.13.9** · **pytest 9.1.1** · **Node.js v24.11.1** (solo para validar
sintaxis de plugins) · `cryptography` 49, `Pillow` 12, `PyYAML` 6 disponibles.
Versión del producto verificada: **1.3.0** (autenticación en dos pasos + cadenas
de preguntas + **modo túnel/watch**).

Este informe usa **evidencia real** de ejecuciones. Regla estricta: **nada de red
externa**, nada de `~/.tgc`/`~/.telegram-cli` reales, y **nunca** configuración
real de DSH/opencode/pi (las instalaciones de plugins van a `tmp_path`/`--dir`).
Toda la Bot API se sustituye por `tests/fake_bot_api.py` (127.0.0.1:0) y cada
test usa su propio `TGC_HOME`.

---

## 1. Cómo ejecutar todo

```powershell
$env:PYTHONIOENCODING = 'utf-8'
python -m pytest -q -p no:cacheprovider          # suite completa (fake, sin red)
python -m pytest -p no:cacheprovider -rs         # + línea resumen y skips
python -m pytest --collect-only -q -p no:cacheprovider   # conteo por archivo
python scripts/demo_offline.py                   # demo de mensajería/menús/forms
python scripts/tunnel_demo.py                    # demo del modo túnel/watch
```

Notas de esta máquina:

- `pyproject.toml` ya trae `addopts = "-q"`; añadir otro `-q` da `-qq` y pytest 9
  **oculta la línea resumen**. Para verla: sin `-q` extra y con `-rs`.
- El sandbox no permite escribir `.pytest_cache`; todos los comandos usan
  `-p no:cacheprovider` (solo warning).
- `tmp_path` y `TGC_HOME` viven bajo `<repo>/.tmp/pytest/…` y se borran al acabar
  cada test. Los plugins de agente se instalan con `--dir`/`--project` a
  `tmp_path` (o al `TGC_HOME` del test); **nunca** a `~/.dsh`, `~/.config` ni
  `~/.pi` reales.
- **No ejecutar dos suites pytest a la vez** sobre el repo: los E2E comparten
  recursos locales (daemons por módulo, puertos UDP de discovery LAN, bridges de
  túnel). Secuencial es determinista.

---

## 2. Resultado literal de la suite (v1.3)

```text
$ python -m pytest -p no:cacheprovider -rs
...
=========================== short test summary info ===========================
SKIPPED [1] tests\test_config.py:122: permisos POSIX
SKIPPED [1] tests\test_config_auth.py:152: permisos POSIX
SKIPPED [1] tests\test_e2e_auth.py:476: permisos POSIX
SKIPPED [1] tests\test_e2e_tunnel.py:168: permisos POSIX
446 passed, 4 skipped in 200.00s (0:03:20)
[exit code: 0]
```

Segunda corrida completa consecutiva (mismo estado; con otros agentes
ejecutando pruebas en paralelo, de ahí los 298 s): `446 passed, 4 skipped`,
`[exit code: 0]`.

- **Total recolectado: 450 tests** (446 PASS + 4 SKIP; 0 FAIL, 0 ERROR).
- `python -m pytest -q -p no:cacheprovider` (comando pedido) → exit code **0**.
- Los 4 SKIP son permisos POSIX `0600/0700` (no aplican en Windows).
- Duración ~200–300 s en Windows (v1.2: ~137–152 s). Subió por los E2E nuevos de
  túnel (bridge real por subproceso), media del túnel, comandos del harness,
  `plug-install` y capturas.

Conteo real por archivo (`--collect-only -q`, suma = 450):

| archivo | tests | | archivo | tests |
|---|---:|---|---|---:|
| `test_fake_bot_api.py` | 23 | | `test_e2e_link.py` | 12 |
| `test_protocol.py` | 32 | | `test_e2e_send.py` | 9 |
| `test_config.py` | 19 | | `test_e2e_ask.py` | 10 |
| `test_config_auth.py` | 18 | | `test_e2e_ask_chain.py` | 22 |
| `test_crypto.py` | 22 | | `test_e2e_menu_form.py` | 7 |
| `test_history.py` | 11 | | `test_e2e_notify_inbox.py` | 10 |
| `test_formats.py` | 43 | | `test_e2e_security.py` | 5 |
| `test_qr.py` | 62 | | `test_e2e_daemon.py` | 6 |
| `test_api.py` | 22 | | `test_e2e_auth.py` | 19 |
| `test_menus.py` | 26 | | `test_e2e_probe.py` | 9 |
| `test_lanpair.py` | 15 | | `test_e2e_screenshot.py` | 13 |
| `test_dsh_plugin.py` | 1 | | `test_e2e_tunnel.py` | **11** |
| | | | `test_e2e_tunnel_commands.py` | **7** |
| | | | `test_e2e_tunnel_media.py` | **5** |
| | | | `test_e2e_plug.py` | **11** |
| | | | **TOTAL** | **450** |

Además, `tests/js/tgc-tunnel-harness.mjs` valida el plugin DSH con un `ctx`
Cordis simulado (comandos `/models`, `/sessions`, `/compact`, `/commands`, `/h`,
media y cierre) y `test_dsh_plugin.py` lo ejecuta como test.

---

## 3. Matriz de pruebas

| Área | Archivos / tests representativos | Tests | Resultado | Evidencia |
|---|---|---:|---|---|
| Bot API falsa | getUpdates/offset/long-poll cap 3 s, multipart (photo lista), edición, callbacks, errores inyectados, descarga | 23 | **PASS** | fake aislado |
| Protocolo | serialización, `AskQuestion`/`AskResult` v1.2, LinkInfo/Settings/Menu/Form, constantes `TUNNEL_*` | 32 | **PASS** | |
| Config general | Paths v1.1, JSON atómico, locks, estado, link compuesto | 19 | **PASS** (18+1 SKIP POSIX) | |
| Credenciales | save/load token plano/cifrado, secrets, session_summary, backups, migración legacy | 18 | **PASS** (17+1 SKIP POSIX) | |
| Crypto | AES-GCM/plain-b64, redacción, códigos, b64 | 22 | **PASS** | |
| Historial | append/tail, redacción, rotación, concurrencia | 11 | **PASS** | |
| Formatos | Markdown/HTML, split 4096, caption, plantillas, cp1252 | 43 | **PASS** | |
| QR + decodificador propio | v1–10, ECL, máscaras, capacidad, ASCII+PNG, matrices manipuladas | 62 | **PASS** | §7 |
| Cliente Bot API | getMe, multipart, descarga, reintentos 429/5xx, 4xx/409, sin token en errores | 22 | **PASS** | |
| Menús/forms | motor con cliente IPC falso, navegación, validación, form completo | 26 | **PASS** | |
| LAN pairing | discovery loopback, X25519/AES-GCM, código erróneo, un solo uso | 15 | **PASS** | bug abierto §12 |
| **E2E túnel v1.3** | bridge real NDJSON: ready+hello, assistant stream editado, tools, status, error/note; input owner→prompt sin duplicado; /tgc-status, /tgc-detach, `tunnel stop`, list/status, límite `TUNNEL_MAX_OPEN`, rate limit, evento inválido, EOF, daemon stop, sin sesión; registro 0600 | **11** | **PASS** (10+1 SKIP POSIX) | §7 |
| **E2E plug-install v1.3** | DSH a `--dir` (package/cordis/index.js/README, `__TGC_BIN__`→JSON array), dry-run sin escritura, `--force` con `.bak`, opencode/pi con `--project`, alias dsh, agente desconocido exit 2, `plug-list`, sintaxis JS/TS de los 3 plugins | **10** | **PASS** | §8 |
| E2E screenshot | `tgc screenshot` con `grab_region` simulado y envío `$captures` contra el fake | 9 | **PASS** | aportado por otros owners |
| E2E probe | `tgc probe token|session` (getMe, envío real, sin token en salida) | 9 | **PASS** | aportado por cli |
| E2E cadenas v1.2 | cadena 2/3, "Otra respuesta", cancelar, timeout, total-timeout, no-wait+wait, multi, compat, JSON | 22 | **PASS** | §6 |
| E2E ask v1.1 | opciones, texto libre, timeout, /cancel, pending, concurrencia | 10 | **PASS** | |
| E2E auth v1.1 | set token/login/logout, `--encrypt`, backups, migración, status/doctor | 19 | **PASS** (18+1 SKIP POSIX) | |
| E2E link | deep link/QR, already_linked 9, `--force` backups, one-time, seguridad, unlink | 12 | **PASS** | |
| E2E envío | markdown/plain/silent/reply, documentos/fotos, split | 9 | **PASS** | |
| E2E menú/form | navegación/back mismo mensaje, cancel, timeout, form | 7 | **PASS** | |
| E2E notify/inbox/history | notify 4 tipos+archivo, inbox documento/foto, history redactado | 10 | **PASS** | |
| E2E seguridad | no-owner/grupos ignorados, callback intruso, token solo en key.token | 5 | **PASS** | |
| E2E daemon/IPC | ping/status/history, serve/stop, reinicio sin duplicar, concurrencia | 6 | **PASS** | |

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

## 7. Modo túnel/watch (v1.3): evidencia y cobertura

### 7.1 Qué se prueba (bridge real como subproceso)

Los E2E arrancan `python -m telegram_cli tunnel bridge --agent dsh --session …`
con stdin/stdout por **NDJSON** (igual que un plugin real), contra un daemon real
y la Bot API falsa:

1. `ready` con `tunnel_id`, `chat_id`, `agent`, `session`, `control_port`; el
   **registro local** `~/.tgc/tunnels/<id>.json` existe (0600 POSIX).
2. `hello`, `assistant_start/delta/end`: el móvil recibe **un** mensaje `🤖`
   por `id`, **editado** durante el stream (throttle) y con el texto final
   reconciliado; no se crea un mensaje por delta.
3. `tool_start` → mensaje `🔧 <nombre> · <summary>`; `tool_end` → **edita la
   misma línea** a `✅/❌`; `status busy/idle` reutiliza el mensaje de estado
   (⏳/💤); `error` → `⚠️`; `note` → texto HTML escapado.
4. Owner escribe por Telegram → aparece `{"type":"prompt","id":…,"text":…}` en
   el stdout del bridge (input del agente) y **no** se duplica como mensaje del
   bot (el daemon solo lo encola para `tunnel_input`).
5. `/tgc-status` responde estado por Telegram (no llega al bridge como prompt);
   `/tgc-detach` y `tgc tunnel stop <id>` envían `detach` al bridge y este sale
   **0**.
6. `tgc tunnel list/status --json` leen el registro mientras el bridge corre.
7. Límites (IPC directo): `tunnel_open` rechaza al superar `TUNNEL_MAX_OPEN`;
   `tunnel_event` con evento inválido devuelve `error` sin tumbar el daemon;
   rate limit descarta eventos (`dropped > 0`) por encima de
   `TUNNEL_EVENT_RATE_PER_MIN`; EOF del stdin cierra el túnel; `tgc stop` manda
   `detach` al bridge; sin sesión el bridge no abre túnel (exit 4/5 con mensaje
   claro).

### 7.2 Evidencia literal (demo `python scripts/tunnel_demo.py`, exit 0)

```text
📱 móvil  │ ⏳ Trabajando…
📱 móvil  │ 🔧 bash · python -m pytest -q
📱 móvil  │ 🤖 Reviso la suite… hay 428 tests en verde.
📱 móvil  │ (editado) 🤖 Reviso la suite… hay 428 tests en verde.
📱 móvil  │ (editado) ✅ bash · exit 0 · 428 passed
📱 móvil  │ Podés pedirme otra cosa desde el móvil.

📱 móvil  │ escribo: Corré también los tests de lint, por favor
🖥  agente │ prompt recibido del owner: Corré también los tests de lint, por favor
📱 móvil  │ 🧑 Tú (en el agente): Corré también los tests de lint, por favor
📱 móvil  │ 🤖 Hecho: lint en verde (0 errores).
📱 móvil  │ (editado) 💤 Esperando tu instrucción

📱 móvil  │ escribo: /tgc-status
📱 móvil  │ 🛰️ Túnel dsh · sesión demo-… Estado: 💤 esperando instrucción Eventos: 13 · espejados: 10
🖥  agente │ el daemon responde /tgc-status (el bridge no lo recibe como prompt)
📱 móvil  │ escribo: /tgc-detach
🖥  agente │ bridge recibió detach (detach solicitado desde Telegram) → exit 0
📱 móvil  │ 🔌 Túnel cerrado · dsh · sesión demo-… Motivo: detach solicitado desde Telegram
```

El bridge no espeja el texto del owner por sí mismo: el daemon lo encola y el
"agente" lo recibe como `prompt`; el mensaje `🧑 Tú (en el agente)` del ejemplo
lo emite el propio agente al procesar ese prompt (evita duplicado).

---

## 8. `plug-install` / `plug-list` (v1.3)

Todo con `--dir`/`--project` temporales y `--no-register` (nunca configs reales).

- **DSH** (`tunnel-dsh`): copia `package.json`, `index.js`, `cordis.patch.yml` y
  `README.md`; sustituye `__TGC_BIN__` por un **array JSON válido** (p. ej.
  `["C:\\…\\python.exe","-m","telegram_cli"]`); sin `--register` imprime el
  comando exacto `dsh plugin --profile … add …` + hint de recarga.
- **opencode** (`--project`): `<proyecto>/.opencode/plugins/tgc-tunnel.js`.
- **pi** (`--project`): `<proyecto>/.pi/extensions/tgc-tunnel/index.ts`.
- `--dry-run`: devuelve los destinos planeados/instrucciones y **no escribe**.
- `--force`: backup `.bak` antes de sobrescribir (sin `--force`, conflicto).
- Alias aceptados (`dsh`→`tunnel-dsh`, `opencode`, `pi`); agente desconocido →
  **exit 2**; `plug-list --json` lista instalaciones (registro
  `~/.tgc/plugins/installs.json`, 0600).

Evidencia literal (fragmento real de `--json` con `--dir` temporal):

```json
{"ok": true, "agent": "tunnel-dsh",
 "files": ["…\\dsh\\package.json", "…\\dsh\\index.js",
           "…\\dsh\\cordis.patch.yml", "…\\dsh\\README.md"],
 "registered": false, "restart_required": true,
 "warnings": [],
 "instructions": ["Regístralo en DSH (opcional): \"…\\dsh.cmd\" plugin --profile desktop add …",
                  "Reinicia o recarga el perfil de DeepSeek Harness …"]}
```

```json
{"ok": true, "agent": "tunnel-opencode",
 "files": ["…\\proyecto\\.opencode\\plugins\\tgc-tunnel.js"], …}
```

Validación de los **3 plugins empaquetados** (`telegram_cli/plugins/`): existen,
contienen el placeholder `__TGC_BIN__` y su sintaxis JS/TS pasa
`node --check` (JS) y `node --experimental-strip-types --check` (TS) con
Node v24.11.1. No se ejecutan dentro de DSH/opencode/pi reales (ver
limitaciones): los plugins se validan por sintaxis, instalación y contrato, y el
bridge se prueba de extremo a extremo hablando el mismo NDJSON.

---

## 9. Migración v1.0 → v1.1 (sigue cubierta)

`link.json` v1.0 → `key.token` + `secrets.json` + `link.json.migrated`,
idempotente; `TGC_LEGACY_HOME`; la sesión migrada envía con el daemon. Tests:
`test_e2e_auth.py::test_migration_*`, `test_config_auth.py::test_migrate_legacy_*`.

---

## 10. Cobertura por archivo

Ver §2 (24 archivos de test, 432 tests). Novedades v1.3: `test_e2e_tunnel.py`
(11), `test_e2e_plug.py` (10), más `test_e2e_screenshot.py` (9) y
`test_e2e_probe.py` (9) de otros owners. Se actualizó `tests/conftest.py`
(helpers v1.1), `tests/test_protocol.py` (v1.2) y `tests/test_e2e_ask.py`
(botones v1.2). No se modificaron módulos de producto desde tests.

---

## 11. Limitaciones

1. **Sin red real ni móvil**: Bot API falsa en todos los tests; `scripts/e2e_live.py`
   (opcional con `TGC_BOT_TOKEN`) no se ejecutó. Límites reales de Telegram
   (>20 MB, 429, long-poll 30 s) no probados (fake capa a 3 s).
2. **Plugins de agentes reales no ejecutados**: DSH/opencode/pi no están
   instalados en este entorno; se valida sintaxis JS/TS, contenido, sustitución
   de `__TGC_BIN__`, destinos de instalación y que el **bridge** (que es el
   contrato real) funciona de punta a punta. La integración dentro de cada
   agente (eventos de sesión propietarios) es responsabilidad de los plugins y
   queda para prueba manual en cada agente.
3. **`tgc tunnel attach` interactivo** no tiene E2E dedicado: se cubren
   `list`/`status`/`stop` y el servidor de control se ejerce desde el bridge;
   el espejo/tecleo interactivo de `attach` se documenta como prueba manual.
4. **Idle close** (`TUNNEL_IDLE_CLOSE`, 4 h) no se testea (se acepta el límite de
   rate/open; idle se deja documentado). Adjuntos del owner → rechazo con texto
   claro: implementado, sin E2E específico en esta ronda.
5. **Túnel con teléfono real** (QR/login LAN) fuera del test automático: LAN
   pairing solo loopback; `link_qr`/`login --method qr` requieren navegador/móvil.
6. **Permisos POSIX** `0600/0700` no verificables en Windows: 4 SKIP.
7. **Screenshot** (aportado): captura real depende del escritorio; el test simula
   `grab_region` y sólo el envío de `$captures` va por la Bot API falsa.
8. **Duración** ~239 s (432 tests, Windows). El túnel arranca subprocesos reales;
   se prioriza determinismo a velocidad.

---

## 12. Bugs y hallazgos

| # | Módulo | Severidad | Estado | Descripción / reproducción |
|---|---|---|---|---|
| 1 | `daemon.py` (ask cadenas) | **Alta (bloqueo)** | Corregido v1.2 | Driver sin `args=(chain,)`: al responder Q1 el hilo moría (`TypeError`) y la cadena no avanzaba. Cubierto por la suite de cadenas. |
| 2 | `daemon.py` (ask cadenas) | **Alta (carrera)** | Corregido v1.2 | `_finalize_chain` publicaba `done` antes de los eventos terminales → con cancelación/timeout inmediatos el CLI salía 1 con `status:"pending"`. Cubierto con 3 corridas verdes de la suite. |
| 3 | `daemon.py` (ask cadenas) | Media | Corregido v1.2 | Timeout del driver en bucle infinito (`continue` sin procesar estado) y `--no-free-text` ignorado. |
| 4 | `cli.py` | Alta (bloqueo) | Corregido v1.1 | `tgc set token` sin argumento con `stdin=DEVNULL` colgaba en `getpass` (Windows `NUL` da `isatty()==True`). Regresión cubierta con pipe y DEVNULL. |
| 5 | `tunnel.py` | Baja (contrato) | **Abierto/documentado** | Bridge **sin link** devuelve exit **5** (daemon no arrancó) en vez del **4** que el contrato asocia a "sin sesión" en `tunnel_open`. Ambos son rechazos seguros y con mensaje claro; se aceptan 4/5 en el test y se reporta la ambigüedad. |
| 6 | `docs`/plugins | Baja (documental) | **Abierto** | `docs/INTERFACES.md` §6b nombra `tunnel-opencode/tgc-tunnel.ts`, pero el paquete y la instalación usan `tgc-tunnel.js` (JS con JSDoc). El test acepta `.js|.ts`; conviene alinear la doc. |
| 7 | `lanpair.py` | Baja | Abierto (v1.0) | Tras consumir el código, la conexión siguiente puede devolver `protocol: conexión LAN cortada` en vez de `denied` (RST al denegar antes de leer `hello`). Nunca entrega payload; test tolera ambos. |
| 8 | `menus.py` | Baja (mal uso API) | Abierto | `MenuEngine/FormEngine` con spec de tipo inválido → `AttributeError` en la ruta de error en vez de `status="error"`. No afecta al CLI. |
| 9 | `formats.py` | Baja | Limitación | Markdown anidado no soportado (`**a *b* c**`). |
| 10 | `protocol.py` | Baja | Limitación | `protocol.from_dict(Owner, None)` lanza `TypeError` (campos obligatorios); `Owner.from_dict` sí maneja `None`. |
| 11 | Infra de tests | Informativo | Abierto | Flakes solo con **varias suites pytest en paralelo** sobre el repo (daemons/homes compartidos por módulo, puertos UDP, bridges). Secuencial: verde. No ejecutar dos suites a la vez. |

---

## 13. Cambios respecto al informe v1.2

- **Cuantía**: 402 → **432** tests (428 PASS + 4 SKIP). Nuevos:
  `test_e2e_tunnel.py` (11), `test_e2e_plug.py` (10), `test_e2e_screenshot.py`
  (9, aportado) y `test_e2e_probe.py` (9, aportado por cli).
- **Producto v1.3**: modo **túnel/watch** (`tgc tunnel` list/status/attach/stop/
  bridge con protocolo NDJSON), plugins para DSH/opencode/pi, `tgc plug-install`
  / `tgc plug-list`, `tgc probe` y `tgc screenshot`.
- **Demo nueva**: `python scripts/tunnel_demo.py` (FakeBot + bridge real + agente
  simulado; transcripción móvil/agente, sin red ni teléfono).
- **Evidencia**: §2 (suite real), §7 (espejo y prompts reales), §8 (instalación
  en temp y validación de plugins).
