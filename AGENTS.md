# AGENTS.md — cómo trabajar en este repo

Guía para agentes de IA que mantengan o usen `telegram-cli`.

## Producto en una línea

`tgc` convierte a un agente en un bot de Telegram: mensajes/archivos, preguntas
con espera, menús encadenados, formularios, notificaciones e inbox. Daemon local
con polling + IPC; vinculación de un solo uso por token/QR/LAN/código.

## Documentos que mandan

1. [`docs/INTERFACES.md`](docs/INTERFACES.md) — contrato congelado entre módulos.
2. [`PLAN.md`](PLAN.md) — plan de producto, fases, riesgos y criterios de aceptación.
3. [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — cómo encaja todo y cómo falla.
4. Para usar el CLI desde un agente: [`telegram_cli/skill/SKILL.md`](telegram_cli/skill/SKILL.md).

## Reglas de contribución

- `telegram_cli/protocol.py` es la **interfaz congelada**: no cambiar modelos ni
  constantes sin actualizar `docs/INTERFACES.md` y el resto de módulos.
- Runtime **solo stdlib**. `cryptography`, `Pillow`, `PyYAML`, `rich` son
  opcionales: se importan en `try/except` y deben degradar con un aviso claro.
- Nada de secretos en logs, JSON, historial ni excepciones: todo pasa por
  `crypto.redact()`.
- Windows es primera clase: consola cp1252, sin `os.killpg`, sin rutas POSIX
  asumidas; la salida nunca debe lanzar `UnicodeEncodeError`.
- Código e identificadores en inglés; textos de usuario y docs en español.

## Entorno de desarrollo (Windows, sandbox sin `pip install`)

```powershell
$env:PYTHONIOENCODING = 'utf-8'   # consola cp1252
$env:TGC_HOME = "$PWD\.scratch\home"   # nunca ~/.telegram-cli real en tests
python -m pytest -q                    # suite (usa Bot API falsa, sin red)
python scripts/demo_offline.py         # demo reproducible
python -m telegram_cli --help
```

- `git` del PATH puede estar roto en este entorno: usar
  `C:\Program Files\Git\cmd\git.exe` si hace falta.
- No hay acceso a `pip install`: no añadir dependencias obligatorias.
- Las pruebas de integración levantan `tests/fake_bot_api.py`; no tocan
  `api.telegram.org`. La prueba real es opcional con `TGC_BOT_TOKEN`.

## Mapa de archivos

```
telegram_cli/protocol.py     modelos y constantes (congelado)
telegram_cli/config.py       ~/.telegram-cli, carga/guardado atómico
telegram_cli/crypto.py       cifrado del token, redactado
telegram_cli/api.py          cliente Bot API (stdlib)
telegram_cli/transport.py    IPC NDJSON + spawn del daemon
telegram_cli/daemon.py       polling, asks, inbox, seguridad
telegram_cli/history.py      historial redactado
telegram_cli/qr.py           encoder QR puro Python
telegram_cli/linker.py       token / QR / LAN / código (one-time)
telegram_cli/lanpair.py      descubrimiento UDP + canal X25519/AES-GCM
telegram_cli/menus.py        menús encadenados y formularios
telegram_cli/formats.py      markdown/HTML, plantillas, split
telegram_cli/cli.py          superficie `tgc`
telegram_cli/skill/SKILL.md  skill para agentes
tests/, scripts/, docs/
```

## Verificación antes de dar algo por terminado

```powershell
python -m py_compile telegram_cli/*.py
python -m pytest -q
python -m telegram_cli capabilities --json | ConvertFrom-Json | Out-Null
```

Un cambio no está terminado si la suite E2E contra la Bot API falsa no está en
verde o si el SKILL.md no coincide con los comandos reales.
