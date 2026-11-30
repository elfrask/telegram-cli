# AGENTS.md — cómo trabajar en este repo

Guía para agentes de IA que mantengan o usen `telegram-cli`.

## Producto en una línea

`tgc` convierte a un agente en un bot de Telegram: mensajes/archivos, preguntas
con espera, menús encadenados, formularios, notificaciones e inbox. Autenticación
en **dos pasos** (`tgc set token` → `~/.tgc/key.token`, `tgc login` →
`~/.tgc/secrets.json`), daemon local con polling + IPC.

## Documentos que mandan

1. [`docs/INTERFACES.md`](docs/INTERFACES.md) — contrato congelado entre módulos.
2. [`PLAN.md`](PLAN.md) — plan de producto, fases, riesgos y criterios de aceptación.
3. [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — cómo encaja todo y cómo falla.
4. Para usar el CLI desde un agente: [`telegram_cli/skill/SKILL.md`](telegram_cli/skill/SKILL.md).
5. [`docs/RELEASES.md`](docs/RELEASES.md) — releases controladas, EXE de Windows y gates (tags, environments).

## Autenticación y almacenamiento (v1.1)

| Archivo (bajo `~/.tgc`, override `TGC_HOME`) | Contenido | Lo escribe |
|---|---|---|
| `key.token` | token del bot (texto plano 0600; blob AES-GCM si empieza por `{`) | `tgc set token [--encrypt]` |
| `secrets.json` | sesión: `owner` (cuenta destino), `bot`, `api_base`, pairing; **nunca el token** | `tgc login` |
| `settings.json`, `state.json`, `history.jsonl`, `key`, `inbox/`, `logs/`, `runtime/`, `backups/` | configuración/estado | daemon y CLI |

`tgc link` = atajo `set token` + `login`. `tgc logout` borra la sesión y conserva
el token; `--all` borra ambos. El layout v1.0 (`link.json`) se migra solo.

## Reglas de contribución

- `telegram_cli/protocol.py` es la **interfaz congelada**: no cambiar modelos ni
  constantes sin actualizar `docs/INTERFACES.md` y el resto de módulos.
- Runtime **solo stdlib**. `cryptography`, `Pillow`, `PyYAML`, `rich` son
  opcionales: se importan en `try/except` y deben degradar con un aviso claro.
- Nada de secretos en logs, JSON, historial ni excepciones: todo pasa por
  `crypto.redact()`. `secrets.json` no puede contener el token.
- Windows es primera clase: consola cp1252, sin `os.killpg`, sin rutas POSIX
  asumidas; la salida nunca debe lanzar `UnicodeEncodeError`.
- Código e identificadores en inglés; textos de usuario y docs en español.

## Entorno de desarrollo (Windows, sandbox sin `pip install`)

```powershell
$env:PYTHONIOENCODING = 'utf-8'   # consola cp1252
$env:TGC_HOME = "$PWD\.scratch\home"   # nunca ~/.tgc real en tests
python -m pytest -q                    # suite (usa Bot API falsa, sin red)
python scripts/demo_offline.py         # demo reproducible (set token → login → ...)
python -m telegram_cli --help
```

- `git` del PATH puede estar roto en este entorno: usar
  `C:\Program Files\Git\cmd\git.exe` si hace falta.
- No hay acceso a `pip install`: no añadir dependencias obligatorias.
- Las pruebas de integración levantan `tests/fake_bot_api.py`; no tocan
  `api.telegram.org`. La prueba real es opcional con `TGC_BOT_TOKEN`.
- En este sandbox el **onefile** de PyInstaller no se puede ejecutar (el
  bootloader crea `_MEI*` con DACL solo-owner y falla con `Permission denied`);
  para validar el runtime frozen localmente usa `python scripts/build_exe.py
  --onedir` + `python scripts/smoke_exe.py --exe dist/tgc/tgc.exe`. El onefile se
  valida en CI (`windows-latest`), donde no existe esa restricción.

## Mapa de archivos

```
telegram_cli/protocol.py     modelos y constantes (congelado)
telegram_cli/config.py       ~/.tgc, key.token + secrets.json, migración, atomicidad
telegram_cli/crypto.py       cifrado opcional del token, redactado
telegram_cli/api.py          cliente Bot API (stdlib)
telegram_cli/transport.py    IPC NDJSON + spawn del daemon
telegram_cli/daemon.py       polling, asks, inbox, seguridad
telegram_cli/history.py      historial redactado
telegram_cli/qr.py           encoder QR puro Python
telegram_cli/linker.py       set token / login / logout / lan / qr (one-time)
telegram_cli/lanpair.py      descubrimiento UDP + canal X25519/AES-GCM
telegram_cli/menus.py        menús encadenados y formularios
telegram_cli/formats.py      markdown/HTML, plantillas, split
telegram_cli/cli.py          superficie `tgc`
telegram_cli/tunnel.py       túnel/watch: bridge NDJSON, registro, render del espejo, attach
telegram_cli/plug_install.py instala plugins tunnel-* en DSH/opencode/pi
telegram_cli/plugins/        fuentes de los plugins empaquetados (tunnel-dsh/opencode/pi)
telegram_cli/screenshot.py   capturas de pantalla a $captures (GDI/PNG sin deps)
telegram_cli/skill/SKILL.md  skill para agentes
packaging/                   spec/launcher de PyInstaller + requirements de build (solo build)
scripts/build_exe.py         construye dist/tgc.exe (onefile/onedir) local y en CI
scripts/smoke_exe.py         smoke real del EXE frozen (incluye daemon vía __daemon-bootstrap)
scripts/bump_version.py      sincroniza VERSION (protocol.py) y pyproject.toml
.github/workflows/           ci.yml (tests) y release.yml (tag v* / dispatch, con gates)
site/                        submódulo telegram-cli.github.io (landing + docs en Vite)
tests/, scripts/, docs/ (TUNNEL.md = guía del modo túnel, RELEASES.md = releases/EXE)
```

## Verificación antes de dar algo por terminado

```powershell
python -m py_compile telegram_cli/*.py scripts/*.py
python -m pytest -q
python -m telegram_cli capabilities --json | ConvertFrom-Json | Out-Null
python -m telegram_cli set token --no-verify --json   # escribe key.token
python -m telegram_cli status --json
python scripts/tunnel_demo.py                          # demo del modo túnel (sin red)
python -m telegram_cli plug-install tunnel-dsh --dry-run --json
python scripts/build_exe.py --dry-run                  # plan del EXE (no construye)
python scripts/bump_version.py --check                 # VERSION sincronizada
```

Un cambio no está terminado si la suite E2E contra la Bot API falsa no está en
verde o si el SKILL.md no coincide con los comandos reales.
