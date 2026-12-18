"""Superficie de línea de comandos ``tgc``.

Convierte a un agente de IA en un bot de Telegram: envia mensajes, archivos,
fotos y videos; pregunta y espera la respuesta; ejecuta menus encadenados y
formularios; notifica el fin de una tarea; consulta el inbox; y vincula el bot
una sola vez por token, QR, LAN o codigo.

Reglas de la superficie (ver ``docs/INTERFACES.md`` §12):

* ``--json`` (o ``TGC_JSON=1``) escribe **solo** el JSON de resultado en stdout;
  los mensajes humanos y el progreso van a stderr.
* Sin ``--json`` el resultado principal tambien va a stdout (los agentes leen
  stdout), en espanol y con colores ANSI solo si stdout es TTY.
* Los exit codes son los de :mod:`telegram_cli.protocol` (``EXIT_*``).
* Ningun comando imprime el token; ``doctor`` lo muestra redactado.
* Este modulo no tiene efectos colaterales al importarse: los modulos internos
  se importan dentro de cada comando.
"""

from __future__ import annotations

import argparse
import dataclasses
import getpass
import importlib
import importlib.resources
import inspect
import json
import os
import platform
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from .protocol import (
    API_BASE_DEFAULT,
    DEFAULT_ASK_TIMEOUT,
    DEFAULT_FORM_TIMEOUT,
    DEFAULT_LINK_TIMEOUT,
    DEFAULT_MENU_TIMEOUT,
    ENV_API_BASE,
    ENV_HOME,
    ENV_JSON,
    ENV_LOCALE,
    EXIT_CODES,
    EXIT_CONFLICT,
    EXIT_DAEMON,
    EXIT_DENIED,
    EXIT_ERROR,
    EXIT_NOT_LINKED,
    EXIT_OK,
    EXIT_QR,
    EXIT_TELEGRAM,
    EXIT_TIMEOUT,
    EXIT_USAGE,
    MESSAGE_WAIT_DEFAULT,
    MESSAGE_WAIT_MAX,
    AskOption,
    AskResult,
    FormResult,
    MenuResult,
    Op,
    VERSION,
    from_dict,
)

__all__ = ["main", "build_parser", "VERSION"]

APP_NAME = "tgc"

_TRUTHY = {"1", "true", "yes", "y", "on", "si", "sí", "enable", "enabled"}
_FALSY = {"0", "false", "no", "n", "off", "", "disable", "disabled"}

_ANSI: dict[str, str] = {
    "reset": "\x1b[0m",
    "bold": "\x1b[1m",
    "dim": "\x1b[2m",
    "red": "\x1b[31m",
    "green": "\x1b[32m",
    "yellow": "\x1b[33m",
    "blue": "\x1b[34m",
    "magenta": "\x1b[35m",
    "cyan": "\x1b[36m",
    "grey": "\x1b[90m",
}

_NOTIFY_TITLES: dict[str, dict[str, str]] = {
    "es": {
        "done": "Tarea completada",
        "error": "Error",
        "info": "Información",
        "progress": "En progreso",
    },
    "en": {
        "done": "Task completed",
        "error": "Error",
        "info": "Information",
        "progress": "In progress",
    },
}

_DEFAULT_BOT_COMMANDS: dict[str, list[dict[str, str]]] = {
    "es": [
        {"command": "start", "description": "Iniciar y ver el estado del bot"},
        {"command": "help", "description": "Ayuda y comandos disponibles"},
        {"command": "status", "description": "Estado de la vinculacion y del daemon"},
        {"command": "cancel", "description": "Cancelar la pregunta o menu pendiente"},
    ],
    "en": [
        {"command": "start", "description": "Start and see the bot status"},
        {"command": "help", "description": "Help and available commands"},
        {"command": "status", "description": "Link and daemon status"},
        {"command": "cancel", "description": "Cancel the pending question or menu"},
    ],
}

_DESCRIPTION = (
    "tgc convierte a un agente en un bot de Telegram: envia mensajes, archivos,\n"
    "preguntas que esperan respuesta, menus encadenados, formularios y\n"
    "notificaciones; y recibe lo que el usuario responde. Autenticacion en dos\n"
    "pasos: `tgc set token` guarda el token del bot (key.token) y `tgc login`\n"
    "vincula tu cuenta (secrets.json); `tgc setup-app` es un tercer paso opcional\n"
    "que publica una mini app para formularios web. El servidor local se arranca\n"
    "solo y encola los mensajes entrantes; el agente los lee con `tgc inbox`."
)

_EPILOG = """\
ejemplos:
  tgc set token                                        guarda el token del bot oculto
  tgc login                                            vincula tu cuenta (codigo + QR)
  tgc setup-app                                        mini app opcional: enlace + codigo de 4 digitos
  tgc webform --title "Briefing" --field nombre:text:Nombre --json
  tgc login lan --join --code ABCDEFGH                 recibe la sesion de otro equipo
  tgc screenshot --display 0 --size 1280,720 --output panel.png
  tgc send --file '$captures/panel.png' 'Estado del panel'
  tgc notify done "Migracion completada" --duration 312
  tgc ask "¿Despliego a produccion?" --option si --option no --timeout 600
  tgc send "Informe semanal" --file reporte.pdf --format markdown
  tgc menu --file deploy.json --json
  tgc logout --all                                     cierra sesion y borra el token
  tgc link                                             atajo v1.0: set token + login

para agentes:
  Si es la primera vez que usas tgc, o antes de dar por hecho que no esta
  configurado, ejecuta `tgc status --json`. Las credenciales viven en ~/.tgc
  (key.token + secrets.json), NO en variables de entorno: que no haya TGC_*
  configuradas no significa que tgc no funcione. Mira linked/logged_in; si son
  true, segui usandolo. Solo si son false pedile al humano `tgc set token` y
  `tgc login`.

salida:
  Con --json (o TGC_JSON=1) stdout lleva SOLO el JSON de resultado y los
  mensajes humanos van a stderr. Codigos de salida: 0 ok, 1 error, 2 uso,
  3 timeout, 4 no autenticado, 5 daemon, 6 denegado, 7 Telegram, 8 QR, 9 conflicto.
"""


# ---------------------------------------------------------------------------
# Errores controlados
# ---------------------------------------------------------------------------
class UsageError(Exception):
    """Argumentos invalidos (exit code 2)."""


class CliError(Exception):
    """Error controlado con codigo estable y exit code propio."""

    def __init__(self, code: str, message: str, exit_code: int = EXIT_ERROR) -> None:
        super().__init__(message)
        self.code = str(code or "error")
        self.message = str(message)
        self.exit_code = int(exit_code)


class _Parser(argparse.ArgumentParser):
    """ArgumentParser que no mata el proceso: los errores se capturan arriba."""

    def error(self, message: str) -> None:  # type: ignore[override]
        raise UsageError(message)


# ---------------------------------------------------------------------------
# E/S tolerante a consolas cp1252
# ---------------------------------------------------------------------------
def _reconfigure_stdio() -> None:
    """Fuerza UTF-8 tolerante en stdin/stdout/stderr (Windows cp1252)."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, OSError, ValueError, TypeError):
            continue


def _write(stream: Any, text: str | None) -> None:
    """Escribe en ``stream`` sin lanzar ``UnicodeEncodeError`` ni BrokenPipe."""
    if not text:
        return
    data = str(text)
    try:
        stream.write(data)
    except UnicodeEncodeError:
        encoding = getattr(stream, "encoding", None) or "utf-8"
        try:
            fallback = data.encode(encoding, errors="replace").decode(encoding, errors="replace")
        except (LookupError, TypeError):
            fallback = data.encode("ascii", errors="replace").decode("ascii")
        try:
            stream.write(fallback)
        except (UnicodeEncodeError, OSError, ValueError):
            return
    except (BrokenPipeError, OSError, ValueError):
        return
    try:
        stream.flush()
    except (BrokenPipeError, OSError, ValueError):
        pass


def _out(text: str | None = "") -> None:
    _write(sys.stdout, text)


def _err(text: str | None = "") -> None:
    _write(sys.stderr, text)


def _out_line(text: str = "") -> None:
    _write(sys.stdout, text + "\n")


def _err_line(text: str = "") -> None:
    _write(sys.stderr, text + "\n")


def _env_truthy(name: str) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return False
    return raw.strip().lower() in _TRUTHY


def _redact(text: Any) -> str:
    """Enmascara tokens conocidos en textos de error (si crypto esta)."""
    value = str(text)
    try:
        from .crypto import redact

        result = redact(value)
        return str(result) if result is not None else value
    except Exception:
        return value


def _json_default(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (set, frozenset, tuple)):
        return list(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _json_dumps(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, default=_json_default)


def _write_json(payload: Any) -> None:
    _write(sys.stdout, _json_dumps(payload) + "\n")


def _obj_dict(obj: Any) -> dict[str, Any]:
    """Convierte un dataclass/dict/objeto en un dict JSON-serializable plano."""
    if obj is None:
        return {}
    if isinstance(obj, Mapping):
        return dict(obj)
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    to_dict = getattr(obj, "to_dict", None)
    if callable(to_dict):
        try:
            result = to_dict()
            if isinstance(result, Mapping):
                return dict(result)
        except Exception:
            pass
    try:
        return dict(vars(obj))
    except (TypeError, ValueError):
        return {"value": obj}


def _optional_module(name: str) -> Any:
    try:
        return importlib.import_module(f".{name}", __package__)
    except Exception:
        return None


def _require_module(name: str) -> Any:
    module = _optional_module(name)
    if module is None:
        raise CliError(
            "internal",
            f"El modulo interno '{name}' no esta disponible en esta instalacion. "
            "Reinstala telegram-cli o revisa la instalacion del paquete.",
            EXIT_ERROR,
        )
    return module


# ---------------------------------------------------------------------------
# Contexto de ejecucion
# ---------------------------------------------------------------------------
class _Ctx:
    """Estado compartido por los handlers: argumentos, modo JSON y salida."""

    def __init__(self, args: argparse.Namespace, *, json_mode: bool) -> None:
        self.args = args
        self.json_mode = bool(json_mode)
        self.no_color = bool(getattr(args, "no_color", False))
        self._paths: Any = None
        self._settings: Any = None
        self._colors_pref: bool | None = None
        self._link_shown: dict[str, bool] = {}

    # -- estado perezoso ---------------------------------------------------
    @property
    def paths(self) -> Any:
        if self._paths is None:
            config = _require_module("config")
            try:
                paths = config.Paths(getattr(self.args, "home", None))
            except TypeError:
                paths = config.Paths()
            try:
                paths.ensure()
            except OSError as exc:
                raise CliError(
                    "home",
                    f"No se pudo preparar el directorio de datos ({exc}).",
                    EXIT_ERROR,
                ) from exc
            self._paths = paths
        return self._paths

    @property
    def settings(self) -> Any:
        if self._settings is None:
            config = _require_module("config")
            try:
                settings = config.load_settings(self.paths)
            except Exception as exc:  # config corrupta -> defaults, avisando
                _err_line(f"Aviso: no se pudo leer la configuracion ({_redact(exc)}); uso valores por defecto.")
                protocol = _require_module("protocol")
                settings = protocol.Settings()
            locale = getattr(self.args, "locale", None) or os.environ.get(ENV_LOCALE)
            if locale:
                try:
                    settings.ui.locale = str(locale).strip().lower()[:2]
                except Exception:
                    pass
            self._settings = settings
        return self._settings

    @property
    def auto_start(self) -> bool:
        if getattr(self.args, "no_daemon", False):
            return False
        try:
            return bool(self.settings.actions.auto_start_daemon)
        except Exception:
            return True

    @property
    def locale(self) -> str:
        value = getattr(self.args, "locale", None) or os.environ.get(ENV_LOCALE) or "es"
        return "en" if str(value).strip().lower().startswith("en") else "es"

    # -- color / progreso --------------------------------------------------
    def use_color(self, stream: Any = None) -> bool:
        if self.no_color:
            return False
        if os.environ.get("NO_COLOR") or os.environ.get("TGC_NO_COLOR"):
            return False
        target = stream if stream is not None else sys.stdout
        try:
            if not target.isatty():
                return False
        except Exception:
            return False
        if self._colors_pref is None:
            try:
                self._colors_pref = bool(self.settings.ui.colors)
            except Exception:
                self._colors_pref = True
        return bool(self._colors_pref)

    def paint(self, text: str, color: str, *, stream: Any = None) -> str:
        if not self.use_color(stream):
            return text
        return f"{_ANSI.get(color, '')}{text}{_ANSI['reset']}"

    def progress(self, text: str) -> None:
        """Mensaje humano/progreso: SIEMPRE a stderr (stdout queda limpio)."""
        _err_line(text)


def _paint(ctx: _Ctx, text: str, color: str, *, stream: Any = None) -> str:
    return ctx.paint(text, color, stream=stream)


def _emit(ctx: _Ctx, payload: Mapping[str, Any], human: Any = None) -> None:
    """Emite el resultado: JSON unico a stdout o salida humana a stdout."""
    if ctx.json_mode:
        _write_json(payload)
        return
    if callable(human):
        human()
    elif human is not None:
        _out_line(str(human))


def _emit_error(ctx: _Ctx, code: str, message: str, exit_code: int) -> int:
    """Error: JSON a stdout (si --json) + mensaje legible SIEMPRE a stderr."""
    text = _redact(message)
    if ctx.json_mode:
        _write_json({"ok": False, "error": {"code": str(code), "message": text}})
    _err_line(f"{_paint(ctx, '✖', 'red', stream=sys.stderr)} {text}")
    return int(exit_code)


# ---------------------------------------------------------------------------
# Clasificacion de excepciones -> (code, message, exit_code)
# ---------------------------------------------------------------------------
_LINK_ERROR_EXITS: dict[str, int] = {
    "not_linked": EXIT_NOT_LINKED,
    "already_linked": EXIT_CONFLICT,
    "bad_token": EXIT_TELEGRAM,
    "timeout": EXIT_TIMEOUT,
    "conflict": EXIT_CONFLICT,
    "denied": EXIT_DENIED,
    "lan": EXIT_ERROR,
}

_LAN_ERROR_EXITS: dict[str, int] = {
    "no_peer": EXIT_ERROR,
    "no_code": EXIT_ERROR,
    "denied": EXIT_DENIED,
    "crypto": EXIT_ERROR,
    "timeout": EXIT_TIMEOUT,
    "protocol": EXIT_ERROR,
}


def _remote_exit(raw: Any) -> int:
    if isinstance(raw, bool):
        return EXIT_DAEMON
    if isinstance(raw, int) and raw in EXIT_CODES:
        return raw
    if isinstance(raw, str):
        names = {name: code for code, name in EXIT_CODES.items()}
        if raw in names:
            return names[raw]
        if raw in _LINK_ERROR_EXITS:
            return _LINK_ERROR_EXITS[raw]
    return EXIT_DAEMON


def _remote_code(raw: Any) -> str:
    if isinstance(raw, bool):
        return "daemon"
    if isinstance(raw, int):
        return EXIT_CODES.get(raw, "daemon")
    return str(raw or "daemon")


def _classify(exc: BaseException) -> tuple[str, str, int]:
    """Traduce una excepcion del producto a (codigo, mensaje, exit code)."""
    # Enlaces y vinculacion
    linker = _optional_module("linker")
    if linker is not None:
        link_error = getattr(linker, "LinkError", None)
        if link_error is not None and isinstance(exc, link_error):
            code = str(getattr(exc, "code", None) or "link_error")
            message = getattr(exc, "message", None) or str(exc) or "Error de vinculacion"
            return code, str(message), _LINK_ERROR_EXITS.get(code, EXIT_ERROR)
    # Transporte / daemon
    transport = _optional_module("transport")
    if transport is not None:
        remote_error = getattr(transport, "RemoteError", None)
        if remote_error is not None and isinstance(exc, remote_error):
            raw = getattr(exc, "code", None)
            message = getattr(exc, "message", None) or str(exc) or "Error del daemon"
            return _remote_code(raw), str(message), _remote_exit(raw)
        auth_error = getattr(transport, "AuthError", None)
        daemon_not_running = getattr(transport, "DaemonNotRunning", None)
        transport_error = getattr(transport, "TransportError", None)
        if isinstance(exc, auth_error) if auth_error is not None else False:
            return "daemon", "No se pudo autenticar con el daemon local.", EXIT_DAEMON
        if isinstance(exc, daemon_not_running) if daemon_not_running is not None else False:
            return (
                "daemon",
                "El daemon no esta en ejecucion y el auto-arranque esta desactivado "
                "(o fallo). Quita --no-daemon o ejecuta `tgc serve`.",
                EXIT_DAEMON,
            )
        if transport_error is not None and isinstance(exc, transport_error):
            return "daemon", f"Error de comunicacion con el daemon: {exc}", EXIT_DAEMON
    # Bot API
    api = _optional_module("api")
    if api is not None:
        telegram_error = getattr(api, "TelegramError", None)
        if telegram_error is not None and isinstance(exc, telegram_error):
            is_conflict = bool(getattr(exc, "is_conflict", lambda: False)())
            description = getattr(exc, "description", None) or str(exc) or "error de Telegram"
            code = getattr(exc, "code", None)
            suffix = f" (codigo {code})" if code is not None else ""
            if is_conflict:
                return "conflict", f"Conflicto con Telegram: {description}{suffix}", EXIT_CONFLICT
            return "telegram", f"Telegram rechazo la operacion: {description}{suffix}", EXIT_TELEGRAM
    # QR
    qr = _optional_module("qr")
    if qr is not None:
        qr_error = getattr(qr, "QRError", None)
        if qr_error is not None and isinstance(exc, qr_error):
            return "qr", f"No se pudo generar el QR: {exc}", EXIT_QR
    # LAN
    lanpair = _optional_module("lanpair")
    if lanpair is not None:
        lan_error = getattr(lanpair, "LanPairError", None)
        if lan_error is not None and isinstance(exc, lan_error):
            code = str(getattr(exc, "code", None) or "lan")
            return code, f"Error de vinculacion LAN: {exc}", _LAN_ERROR_EXITS.get(code, EXIT_ERROR)
    # Config / crypto
    config = _optional_module("config")
    if config is not None:
        config_error = getattr(config, "ConfigError", None)
        if config_error is not None and isinstance(exc, config_error):
            return "config", f"Error de configuracion: {exc}", EXIT_ERROR
    crypto = _optional_module("crypto")
    if crypto is not None:
        crypto_error = getattr(crypto, "CryptoError", None)
        if crypto_error is not None and isinstance(exc, crypto_error):
            return "crypto", f"Error de cifrado: {exc}", EXIT_ERROR
    # Menus / formularios
    menus = _optional_module("menus")
    if menus is not None:
        menu_error = getattr(menus, "MenuError", None)
        if menu_error is not None and isinstance(exc, menu_error):
            return "menu", str(exc) or "Error del menu o formulario", EXIT_ERROR
    # Errores estandar
    if isinstance(exc, TimeoutError):
        return "timeout", "Tiempo de espera agotado.", EXIT_TIMEOUT
    if isinstance(exc, FileNotFoundError):
        return "not_found", f"No se encontro el archivo: {exc}", EXIT_USAGE
    if isinstance(exc, PermissionError):
        return "permission", f"Permiso denegado: {exc}", EXIT_ERROR
    if isinstance(exc, (ConnectionError,)):
        return "network", f"Error de red: {exc}", EXIT_ERROR
    if isinstance(exc, KeyboardInterrupt):
        return "interrupted", "Operacion interrumpida por el usuario.", 130
    name = type(exc).__name__
    message = str(exc) or name
    if isinstance(exc, ImportError):
        return "internal", f"Falta un modulo interno: {message}", EXIT_ERROR
    return "error", f"{name}: {message}", EXIT_ERROR


def _is_link_error(exc: BaseException, code: str | None = None) -> bool:
    linker = _optional_module("linker")
    if linker is None:
        return False
    link_error = getattr(linker, "LinkError", None)
    if link_error is None or not isinstance(exc, link_error):
        return False
    if code is None:
        return True
    return str(getattr(exc, "code", None) or "") == code


# ---------------------------------------------------------------------------
# Helpers de producto
# ---------------------------------------------------------------------------
def _require_linked(ctx: _Ctx) -> Any:
    config = _require_module("config")
    link = config.load_link(ctx.paths)
    if not getattr(link, "is_linked", False):
        raise CliError(
            "not_linked",
            "No hay ninguna sesion iniciada. Ejecuta `tgc set token` y luego "
            "`tgc login` (o el atajo `tgc link`).",
            EXIT_NOT_LINKED,
        )
    return link


def _new_client(ctx: _Ctx) -> Any:
    transport = _require_module("transport")
    return transport.Client(ctx.paths, auto_start=ctx.auto_start)


def _new_linker(ctx: _Ctx) -> Any:
    linker_mod = _require_module("linker")
    try:
        return linker_mod.Linker(ctx.paths, settings=ctx.settings)
    except TypeError:
        return linker_mod.Linker(ctx.paths)


def _param_names(obj: Any, method_name: str) -> set[str] | None:
    try:
        signature = inspect.signature(getattr(obj, method_name))
    except (AttributeError, TypeError, ValueError):
        return None
    return set(signature.parameters)


def _request_timeout(ctx: _Ctx, default: float = 35.0) -> float:
    try:
        value = float(ctx.settings.actions.request_timeout)
        return value if value > 0 else default
    except Exception:
        return default


def _is_transport_failure(exc: BaseException) -> bool:
    transport = _optional_module("transport")
    if transport is None:
        return False
    remote_error = getattr(transport, "RemoteError", None)
    auth_error = getattr(transport, "AuthError", None)
    transport_error = getattr(transport, "TransportError", None)
    if remote_error is not None and isinstance(exc, remote_error):
        return False
    if auth_error is not None and isinstance(exc, auth_error):
        return False
    return bool(transport_error is not None and isinstance(exc, transport_error))


def _ipc_call(
    ctx: _Ctx,
    op: str,
    params: Mapping[str, Any] | None = None,
    *,
    timeout: float = 30.0,
    retries: int = 1,
) -> dict[str, Any]:
    """Llama una operacion IPC; reconecta una vez si el daemon se cayo."""
    transport = _require_module("transport")
    attempt = 0
    while True:
        client = None
        try:
            client = transport.Client(ctx.paths, auto_start=ctx.auto_start)
            result = client.call(op, dict(params or {}), timeout=timeout)
            if isinstance(result, Mapping):
                return dict(result)
            return {"result": result}
        except Exception as exc:
            if attempt < retries and _is_transport_failure(exc):
                attempt += 1
                ctx.progress("Reconectando con el daemon...")
                time.sleep(0.4)
                continue
            raise
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass


def _ipc_stream_events(
    ctx: _Ctx,
    op: str,
    params: Mapping[str, Any] | None = None,
    *,
    timeout: float | None = None,
    retries: int = 1,
) -> list[dict[str, Any]]:
    """Consume un stream IPC y devuelve la lista de eventos (con un reintento)."""
    transport = _require_module("transport")
    attempt = 0
    while True:
        client = None
        events: list[dict[str, Any]] = []
        try:
            client = transport.Client(ctx.paths, auto_start=ctx.auto_start)
            stream = client.stream(op, dict(params or {}), timeout=timeout)
            for event in stream:
                if isinstance(event, Mapping):
                    events.append(dict(event))
            return events
        except Exception as exc:
            if attempt < retries and not events and _is_transport_failure(exc):
                attempt += 1
                ctx.progress("Reconectando con el daemon...")
                time.sleep(0.4)
                continue
            raise
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass


def _result_from_events(events: Iterable[Mapping[str, Any]], result_cls: type) -> Any:
    """Extrae el resultado final (AskResult) de los eventos de un stream."""
    accepted: dict[str, Any] = {}
    answered: list[dict[str, Any]] = []
    last: dict[str, Any] = {}
    final: dict[str, Any] | None = None
    for event in events:
        if not isinstance(event, Mapping):
            continue
        name = str(event.get("event") or "")
        data = event.get("data")
        data = dict(data) if isinstance(data, Mapping) else {}
        if name == "accepted":
            accepted = data
        elif name == "answered":
            answered.append(data)
        elif name in ("answer", "timeout", "cancelled", "progress"):
            if name != "progress":
                last = data
        elif name == "done":
            final = data
        elif name == "error":
            raw_code = data.get("code")
            message = str(data.get("message") or "error del daemon")
            raise CliError(_remote_code(raw_code), message, _remote_exit(raw_code))
    data = final if final else last
    if not data:
        raise CliError("daemon", "El daemon no devolvio ningun resultado.", EXIT_DAEMON)
    # Algunos daemons envuelven el resultado en "result".
    if "result" in data and isinstance(data["result"], Mapping) and "status" not in data:
        data = dict(data["result"])
    result = from_dict(result_cls, data)
    # Normaliza responses[] a instancias del dataclass (from_dict generico deja
    # los dicts tal cual; necesitamos atributos para el compat de la primera).
    raw_responses = getattr(result, "responses", None)
    if raw_responses:
        normalized: list[Any] = []
        for item in raw_responses:
            if isinstance(item, Mapping):
                try:
                    normalized.append(result_cls.from_dict(dict(item)))
                except Exception:
                    continue
            else:
                normalized.append(item)
        result.responses = normalized
    if not getattr(result, "request_id", "") and accepted.get("request_id"):
        result.request_id = str(accepted["request_id"])
    if getattr(result, "message_id", None) is None and accepted.get("message_id") is not None:
        result.message_id = accepted["message_id"]
    if not getattr(result, "started_at", 0.0) and accepted.get("started_at"):
        result.started_at = float(accepted["started_at"])
    # Fallback v1.2: si el `done` no trae `responses[]`, reconstruirlas desde los
    # eventos `answered` (una por pregunta).
    if not getattr(result, "responses", None) and answered:
        responses: list[Any] = []
        for index, item in enumerate(answered):
            payload = dict(item)
            payload.setdefault("status", "answered")
            payload.setdefault("index", index)
            try:
                responses.append(result_cls.from_dict(payload))
            except Exception:
                continue
        result.responses = responses
        if getattr(result, "total", None) is None:
            total_hint = answered[-1].get("total") or len(responses)
            try:
                result.total = int(total_hint)
            except (TypeError, ValueError):
                result.total = len(responses)
    responses = getattr(result, "responses", None) or []
    if responses:
        first = responses[0]
        if getattr(result, "total", None) is None:
            result.total = len(responses)
        for attr in ("value", "label", "text"):
            if getattr(result, attr, None) is None and getattr(first, attr, None) is not None:
                setattr(result, attr, getattr(first, attr))
        if not getattr(result, "values", None) and getattr(first, "values", None):
            result.values = list(first.values)
    try:
        if (
            getattr(result, "elapsed", None) is None
            and getattr(result, "answered_at", None)
            and getattr(result, "started_at", 0.0)
        ):
            result.elapsed = float(result.answered_at) - float(result.started_at)
    except (TypeError, ValueError):
        pass
    return result


def _ask_response_lines(payload: Mapping[str, Any]) -> list[str]:
    """Líneas humanas de ``responses[]`` (una por pregunta respondida)."""
    responses = payload.get("responses") or []
    lines: list[str] = []
    for index, response in enumerate(responses):
        if not isinstance(response, Mapping):
            continue
        question = str(response.get("question") or response.get("question_id") or "")
        question = question or f"Pregunta {index + 1}"
        status = str(response.get("status") or "answered")
        if status == "answered":
            shown = _ask_display(response)
        elif status == "timeout":
            shown = "⌛ sin respuesta"
        elif status == "cancelled":
            shown = "✖ cancelada"
        else:
            shown = status
        lines.append(f"  {index + 1}. {question} → {shown}")
    return lines


def _emit_ask_result(ctx: _Ctx, result: Any) -> int:
    payload = _obj_dict(result)
    status = str(payload.get("status") or "error")
    payload["ok"] = status == "answered"
    # Esquema estable de responses[]: solo las claves documentadas en el contrato.
    responses: list[dict[str, Any]] = []
    for item in payload.get("responses") or []:
        if not isinstance(item, Mapping):
            continue
        values = item.get("values")
        responses.append(
            {
                "question": item.get("question"),
                "question_id": item.get("question_id"),
                "index": item.get("index"),
                "status": item.get("status") or "answered",
                "value": item.get("value"),
                "label": item.get("label"),
                "text": item.get("text"),
                "values": list(values) if isinstance(values, (list, tuple)) else [],
                "elapsed": item.get("elapsed"),
            }
        )
    payload["responses"] = responses
    total = payload.get("total")
    try:
        total_int = int(total) if total is not None else len(responses)
    except (TypeError, ValueError):
        total_int = len(responses)
    if total_int:
        payload["total"] = total_int
    chained = total_int > 1 or len(responses) > 1
    response_lines = _ask_response_lines(payload)

    def human() -> None:
        elapsed = payload.get("elapsed")
        suffix = f" ({float(elapsed):.1f} s)" if elapsed else ""
        if status == "answered":
            if chained:
                shown_total = total_int or len(responses)
                _out_line(
                    f"{_paint(ctx, '✅', 'green')} Respuestas "
                    f"({len(responses)}/{shown_total}){suffix}:"
                )
                for line in response_lines:
                    _out_line(line)
            else:
                _out_line(
                    f"{_paint(ctx, '✅', 'green')} Respuesta: {_ask_display(payload)}{suffix}"
                )
        elif status == "cancelled":
            if chained:
                if response_lines:
                    _out_line(
                        f"{_paint(ctx, '✖', 'yellow')} Respuestas hasta cancelar "
                        f"({len(response_lines)}/{total_int or '?'}):"
                    )
                    for line in response_lines:
                        _out_line(line)
                cancelled_at = payload.get("cancelled_at")
                try:
                    where = int(cancelled_at) + 1 if cancelled_at is not None else None
                except (TypeError, ValueError):
                    where = None
                if where is not None:
                    _out_line(
                        f"{_paint(ctx, '✖', 'yellow')} Cadena cancelada en la pregunta {where}."
                    )
                else:
                    _out_line(f"{_paint(ctx, '✖', 'yellow')} Cadena cancelada por el usuario.")
            else:
                _out_line(f"{_paint(ctx, '✖', 'yellow')} Pregunta cancelada por el usuario.")
        elif status == "timeout":
            if chained:
                if response_lines:
                    _out_line(
                        f"{_paint(ctx, '⌛', 'yellow')} Respuestas hasta el timeout "
                        f"({len(response_lines)}/{total_int or '?'}):"
                    )
                    for line in response_lines:
                        _out_line(line)
                index = payload.get("index")
                try:
                    where = int(index) + 1 if index is not None else None
                except (TypeError, ValueError):
                    where = None
                if where is not None:
                    _out_line(f"{_paint(ctx, '⌛', 'yellow')} Sin respuesta en la pregunta {where} (timeout).")
                else:
                    _out_line(f"{_paint(ctx, '⌛', 'yellow')} Sin respuesta (timeout).")
            else:
                _out_line(f"{_paint(ctx, '⌛', 'yellow')} Sin respuesta (timeout).")
        else:
            _out_line(f"{_paint(ctx, '✖', 'red')} Error: {payload.get('error') or 'desconocido'}")

    _emit(ctx, payload, human)
    if status == "answered":
        return EXIT_OK
    if status in ("timeout", "cancelled"):
        return EXIT_TIMEOUT
    return EXIT_ERROR


def _emit_interaction_result(ctx: _Ctx, result: Any, kind: str) -> int:
    payload = _obj_dict(result)
    status = str(payload.get("status") or "error")
    payload["ok"] = status == "completed"
    elapsed = payload.get("elapsed")
    suffix = f" ({float(elapsed):.1f} s)" if elapsed else ""

    def human() -> None:
        if kind == "menu":
            if status == "completed":
                path = payload.get("path") or []
                _out_line(f"{_paint(ctx, '✅', 'green')} Menu completado{suffix}")
                if path:
                    _out_line(f"  Ruta: {' → '.join(str(item) for item in path)}")
                answers = payload.get("answers") or {}
                for key, value in answers.items():
                    _out_line(f"  · {key}: {value}")
            elif status == "timeout":
                _out_line(f"{_paint(ctx, '⌛', 'yellow')} Menu sin respuesta (timeout).")
            elif status == "cancelled":
                _out_line(f"{_paint(ctx, '✖', 'yellow')} Menu cancelado por el usuario.")
            else:
                _out_line(f"{_paint(ctx, '✖', 'red')} Error del menu: {payload.get('error') or 'desconocido'}")
        else:
            if status == "completed":
                responses = payload.get("responses") or {}
                _out_line(
                    f"{_paint(ctx, '✅', 'green')} Formulario completado"
                    f" ({len(responses)} respuestas{suffix})"
                )
                for key, value in responses.items():
                    _out_line(f"  · {key}: {value}")
            elif status == "timeout":
                _out_line(f"{_paint(ctx, '⌛', 'yellow')} Formulario sin respuesta (timeout).")
            elif status == "cancelled":
                _out_line(f"{_paint(ctx, '✖', 'yellow')} Formulario cancelado por el usuario.")
            else:
                _out_line(f"{_paint(ctx, '✖', 'red')} Error del formulario: {payload.get('error') or 'desconocido'}")

    _emit(ctx, payload, human)
    if status == "completed":
        return EXIT_OK
    if status in ("timeout", "cancelled"):
        return EXIT_TIMEOUT
    return EXIT_ERROR


def _prepare_text(fmt: str, text: str) -> tuple[str, str | None]:
    """Prepara el texto segun --format html|markdown|plain.

    * ``plain``: se envia tal cual, sin parse mode.
    * ``markdown``: se convierte a HTML de Telegram (parse_mode HTML).
    * ``html``: el usuario aporta HTML valido; se envia tal cual con parse_mode HTML.
    """
    mode = (fmt or "plain").strip().lower()
    if mode == "plain":
        return text, None
    if mode == "markdown":
        formats = _require_module("formats")
        prepared, parse_mode = formats.prepare_text(text, "markdown")
        return str(prepared), parse_mode
    if mode == "html":
        return text, "HTML"
    raise UsageError(f"Formato desconocido: {fmt!r} (usa html, markdown o plain)")


def _detect_media_kind(path: Path) -> str | None:
    formats = _optional_module("formats")
    if formats is None:
        return None
    try:
        return str(formats.detect_media_kind(path))
    except Exception:
        return None


def _human_bytes(value: Any) -> str:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return str(value)
    formats = _optional_module("formats")
    if formats is not None:
        try:
            return str(formats.human_bytes(number))
        except Exception:
            pass
    units = ("B", "KB", "MB", "GB")
    size = float(number)
    for unit in units:
        if size < 1024 or unit == units[-1]:
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{number} B"


def _format_ts(value: Any) -> str:
    try:
        ts = float(value)
    except (TypeError, ValueError):
        return "?"
    if ts <= 0:
        return "?"
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))
    except (OSError, ValueError):
        return "?"


def _format_seconds(value: Any) -> str:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return str(value)
    if seconds < 0:
        seconds = 0.0
    if seconds < 60:
        return f"{seconds:.0f}s"
    minutes, rest = divmod(int(seconds), 60)
    if minutes < 60:
        return f"{minutes}m {rest:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


def _clip(text: Any, limit: int = 90) -> str:
    value = str(text)
    value = value.replace("\r", " ").replace("\n", " ")
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 3)] + "..."


def _best_effort_home(home: str | None = None) -> str:
    if home:
        return str(Path(home).expanduser().resolve())
    env_home = os.environ.get(ENV_HOME)
    if env_home:
        return str(Path(env_home).expanduser().resolve())
    config = _optional_module("config")
    if config is not None:
        try:
            return str(config.resolve_home(None))
        except Exception:
            pass
    return str((Path.home() / ".tgc").resolve())


# ---------------------------------------------------------------------------
# Catalogo de comandos (fuente unica de parser + capabilities + skill)
# ---------------------------------------------------------------------------
_META: dict[str, dict[str, Any]] = {
    "set": {
        "summary": "Autenticacion (paso 1): configura el token del bot o la API base",
        "description": (
            "Configura las credenciales del bot en dos pasos separados: el token\n"
            "del bot (key.token) y la sesion/cuenta destino (secrets.json, via\n"
            "`tgc login`). `tgc set` nunca inicia sesion ni envia mensajes."
        ),
        "usage": "tgc set token [TOKEN] | tgc set api-base URL",
        "examples": ["tgc set token", "tgc set token --encrypt", "tgc set api-base http://127.0.0.1:8081"],
        "json_output": {"ok": "siempre true", "subcommands": "token | api-base"},
    },
    "set token": {
        "summary": "Guarda el token del bot en ~/.tgc/key.token (paso 1)",
        "description": (
            "Valida el token con getMe (salvo --no-verify) y lo guarda en\n"
            "<home>/key.token con permisos 0600. Por defecto conserva el modo de\n"
            "cifrado actual; --encrypt/--no-encrypt lo fuerzan. Nunca inicia sesion:\n"
            "para eso usa `tgc login`."
        ),
        "usage": "tgc set token [TOKEN] [--encrypt|--no-encrypt] [--api-base URL] [--no-verify]",
        "examples": [
            "tgc set token",
            "TGC_BOT_TOKEN=123:abc tgc set token --json",
            "tgc set token --encrypt --api-base http://127.0.0.1:8081",
            "tgc set token 123456:ABC --no-verify",
        ],
        "json_output": {
            "ok": "siempre true",
            "bot": "bot validado {id, username, name}",
            "token_file": "ruta de key.token",
            "encrypted": "si el token quedo cifrado (AES-256-GCM)",
            "fingerprint": "sha256:... (nunca el token)",
            "warnings": "avisos no fatales",
        },
    },
    "set api-base": {
        "summary": "Guarda la base de la Bot API (Bot API local)",
        "description": "Guarda `api_base` en secrets.json sin tocar el token ni la sesion.",
        "usage": "tgc set api-base URL",
        "examples": ["tgc set api-base https://api.telegram.org", "tgc set api-base http://127.0.0.1:8081 --json"],
        "json_output": {"ok": "siempre true", "api_base": "URL guardada", "secrets_file": "ruta de secrets.json"},
    },
    "login": {
        "summary": "Autenticacion (paso 2): vincula la cuenta destino (owner)",
        "description": (
            "Inicia sesion con el token guardado y vincula tu cuenta de Telegram\n"
            "(owner) mediante un codigo de un solo uso, deep link y QR ASCII.\n"
            "Requiere `tgc set token` previo. Guarda el owner en secrets.json."
        ),
        "usage": "tgc login [--method code|qr|lan] [--force] [--timeout S] [--no-qr] [--token T] [--api-base URL]",
        "examples": [
            "tgc login",
            "tgc login --method qr",
            "tgc login --force",
            "tgc login lan --join --code ABCDEFGH",
            "tgc login lan --serve --yes",
        ],
        "json_output": {
            "ok": "true si la sesion quedo iniciada",
            "logged_in": "sesion activa (owner + token)",
            "owner": "cuenta destino {user_id, chat_id, username, first_name}",
            "bot_username": "bot que envia los mensajes",
            "method": "code|qr|lan",
            "token_file": "ruta de key.token",
            "secrets_file": "ruta de secrets.json",
            "deep_link": "https://t.me/<bot>?start=<codigo>",
            "pairing_code": "codigo de vinculacion de 8 caracteres",
            "qr_ascii": "QR ASCII del deep link",
            "url": "URL de la pagina LAN (si aplica)",
            "warnings": "avisos no fatales",
        },
    },
    "logout": {
        "summary": "Cierra la sesion (conserva el token; --all borra también el token)",
        "description": (
            "Para el daemon y borra la sesion (owner) conservando key.token.\n"
            "Con --all borra tambien el token (equivale a `tgc unlink`).\n"
            "Hace backup en backups/<ts>/ antes de borrar."
        ),
        "usage": "tgc logout [--all] [--yes]",
        "examples": ["tgc logout --yes", "tgc logout --all --yes", "tgc logout --json"],
        "json_output": {
            "ok": "siempre true",
            "logged_out": "si habia sesion y se cerro",
            "token_removed": "si se borro key.token (--all)",
            "backup": "ruta del backup (o null)",
        },
    },
    "setup-app": {
        "summary": "Mini app (paso 3 opcional): genera enlace, código de 4 dígitos y levanta el servidor web",
        "description": (
            "Tercer paso opcional de la autenticación. Publica la IPv6 global de\n"
            "esta máquina con un nombre sslip.io/nip.io (legible por el chat),\n"
            "arranca el servidor web dentro del daemon y muestra un código de 4\n"
            "dígitos. El owner abre el enlace, ingresa el código y tgc marca la\n"
            "mini app como disponible en ~/.tgc/miniapp.json. Sin --wait el comando\n"
            "termina inmediatamente (el servidor sigue abierto en el daemon);\n"
            "consultá `tgc status --json` para ver si ya quedó disponible.\n"
            "También podés inicializarla automáticamente: después de registrar la\n"
            "URL en BotFather, abrí la mini app desde Telegram; el initData firmado\n"
            "del owner se valida con el token del bot y la marca available=true sin\n"
            "necesidad de ingresar el código (el código sigue funcionando desde un\n"
            "navegador). BotFather no avisa a tgc del registro; la inicialización\n"
            "ocurre al abrir la mini app desde Telegram después de registrarla.\n"
            "Con --https obtiene/renueva un certificado de Let's Encrypt por HTTP-01\n"
            "(necesita el puerto 80 y acepta sus términos) para que BotFather y el\n"
            "botón mini app de Telegram acepten la URL; sin --https podés pasar\n"
            "--tls-cert/--tls-key con un certificado propio."
        ),
        "usage": (
            "tgc setup-app [--host IP] [--port N] [--dns-provider auto|sslip.io|nip.io|none] "
            "[--public-host HOST] [--https [--acme-email EMAIL] | "
            "--tls-cert CERT --tls-key KEY] [--scheme http|https] [--force] [--wait] "
            "[--timeout S]"
        ),
        "examples": [
            "tgc setup-app",
            "tgc setup-app --https",
            "tgc setup-app --wait --timeout 600",
            "tgc setup-app --host 127.0.0.1 --port 0 --dns-provider none",
            "tgc setup-app --https --acme-email yo@example.com",
            "tgc setup-app --force --scheme https --tls-cert cert.pem --tls-key key.pem",
        ],
        "json_output": {
            "ok": "true si se inició la asociación",
            "available": "true cuando la mini app ya está verificada",
            "verified": "igual que available",
            "already_available": "true si ya estaba asociada y no se pidió --force",
            "url": "enlace público (sslip.io/nip.io o --public-host)",
            "local_url": "enlace local para verificar desde esta máquina",
            "host": "IP publicada",
            "port": "puerto web real",
            "scheme": "http|https",
            "https": "true si la URL es HTTPS",
            "tls_auto": "true si el certificado lo gestiona tgc con Let's Encrypt",
            "cert_expires_at": "timestamp de vencimiento del certificado TLS automático",
            "dns_provider": "sslip.io|nip.io|none|custom",
            "code": "código de 4 dígitos mientras falta verificar",
            "expires_at": "timestamp en que vence el código",
            "warnings": "avisos no fatales (firewall, DNS, TLS/HTTP)",
            "app": "estado completo de la mini app (igual que en tgc status)",
        },
    },
    "link": {
        "summary": "Atajo compat: set token + login en un paso",
        "description": (
            "Atajo de la v1.0: guarda el token indicado (o usa key.token ya\n"
            "guardado) e inicia sesion. Equivale a `tgc set token` + `tgc login`.\n"
            "Para el flujo en dos pasos usa los comandos `set`/`login`."
        ),
        "usage": "tgc link [--method token|qr|lan|code] [--token T] [--api-base URL] [--force] [--no-qr] [--timeout S]",
        "examples": [
            "tgc link",
            "tgc link --method code",
            "tgc link --method qr",
            "tgc link lan --serve --yes",
            "tgc link lan --join --code ABCDEFGH",
            "TGC_BOT_TOKEN=123:abc tgc link --json",
        ],
        "json_output": {
            "ok": "true si la vinculacion se completo",
            "logged_in": "sesion iniciada",
            "method": "token|qr|lan|code",
            "bot_username": "usuario del bot (sin @)",
            "owner": "owner de Telegram {user_id, username, first_name}",
            "deep_link": "https://t.me/<bot>?start=<codigo>",
            "pairing_code": "codigo de vinculacion de 8 caracteres",
            "qr_ascii": "QR en ASCII (null si no aplica)",
            "qr_png": "ruta del QR PNG (opcional)",
            "url": "URL de la pagina LAN one-time (solo --method qr)",
            "token_file": "ruta de key.token",
            "secrets_file": "ruta de secrets.json",
            "warnings": "avisos no fatales",
        },
    },
    "unlink": {
        "summary": "Compat: cierra sesion y borra el token (logout --all)",
        "description": "Equivale a `tgc logout --all`; con --keep-token equivale a `tgc logout`. Para el daemon.",
        "usage": "tgc unlink [--keep-token] [--yes]",
        "examples": ["tgc unlink --yes", "tgc unlink --keep-token --yes"],
        "json_output": {
            "ok": "siempre true",
            "unlinked": "si habia algo que borrar (sesion o token)",
            "kept_token": "si se conservo el token",
            "logged_out": "si habia sesion",
            "token_removed": "si se borro key.token",
            "backup": "ruta del backup (o null)",
        },
    },
    "status": {
        "summary": "Estado del daemon y de la autenticacion",
        "description": (
            "Consulta el daemon y la autenticacion; si no esta en ejecucion informa\n"
            "'sin daemon' sin fallar (exit 0). Para agentes: si es la primera vez que\n"
            "usas tgc o antes de dar por hecho que no esta configurado, ejecuta\n"
            "`tgc status --json`: las credenciales viven en ~/.tgc y no en variables\n"
            "de entorno (mirar linked/logged_in)."
        ),
        "usage": "tgc status",
        "examples": ["tgc status", "tgc status --json"],
        "json_output": {
            "ok": "siempre true",
            "running": "daemon en ejecucion",
            "linked": "sesion iniciada (owner + token)",
            "logged_in": "igual que linked (sesion en secrets.json)",
            "session": "resumen: bot, owner, method, logged_in_at, api_base, token_present, token_encrypted...",
            "app": "estado de la mini app: configured, available, usable, pending_initialization, url, scheme, https, tls_auto, cert_expires_at, server_running, pending_verification, forms_count...",
            "paths": "{home, token_file, secrets_file}",
            "daemon": "DaemonStatus (running, pid, port, uptime, bot_username, owner_username, pending...)",
            "home": "directorio de datos",
        },
    },
    "doctor": {
        "summary": "Diagnostico de la instalacion",
        "description": (
            "Comprueba python, home y permisos, cifrado, vinculacion, token (getMe\n"
            "redactado), daemon, QR, dependencias opcionales y api_base. Siempre\n"
            "sale 0: la salud se expone en el campo 'healthy'."
        ),
        "usage": "tgc doctor",
        "examples": ["tgc doctor", "tgc doctor --json"],
        "json_output": {
            "ok": "siempre true",
            "healthy": "false si alguna comprobacion falla",
            "checks": "lista [{name, status: ok|warn|fail, detail, hint?}]",
            "home": "directorio de datos",
            "version": "version de tgc",
        },
    },
    "probe": {
        "summary": "Pruebas de autenticacion: token del bot y sesion del owner",
        "description": (
            "Comprueba que las credenciales funcionan de verdad contra la Bot API.\n"
            "`probe token` valida key.token con getMe; `probe session` valida\n"
            "secrets.json y envia un mensaje de prueba al owner (salvo --no-send)."
        ),
        "usage": "tgc probe token | tgc probe session [--no-send]",
        "examples": [
            "tgc probe token --json",
            "tgc probe session --json",
            "tgc probe session --no-send --json",
        ],
        "json_output": {"ok": "siempre true", "subcommands": "token | session"},
    },
    "probe token": {
        "summary": "Valida el token guardado con getMe (nunca imprime el token)",
        "description": (
            "Lee <home>/key.token (descifrandolo si hace falta) y llama a getMe\n"
            "en la api_base guardada. Devuelve el bot, el fingerprint y la latencia.\n"
            "Sale 4 sin token y 7 si la Bot API lo rechaza. No arranca el daemon."
        ),
        "usage": "tgc probe token",
        "examples": ["tgc probe token", "tgc probe token --json"],
        "json_output": {
            "ok": "true si el token es valido",
            "valid": "true",
            "bot": "{id, username, name} devuelto por getMe",
            "fingerprint": "sha256:... (nunca el token)",
            "encrypted": "si key.token esta cifrado",
            "api_base": "Bot API usada",
            "elapsed_ms": "latencia de getMe",
        },
    },
    "probe session": {
        "summary": "Valida la sesion (owner) y prueba el envio al chat destino",
        "description": (
            "Comprueba secrets.json (owner + bot), valida el token con getMe y\n"
            "comprueba que el bot de la sesion coincide con el token. Por defecto\n"
            "envia un mensaje de prueba al owner; --no-send omite ese envio.\n"
            "Sale 4 sin sesion, 7 si la Bot API falla y 1 si token y sesion no coinciden."
        ),
        "usage": "tgc probe session [--no-send]",
        "examples": [
            "tgc probe session",
            "tgc probe session --json",
            "tgc probe session --no-send --json",
        ],
        "json_output": {
            "ok": "true si la sesion es valida",
            "valid": "true",
            "sent": "si se envio el mensaje de prueba",
            "message_id": "id del mensaje (null con --no-send)",
            "chat_id": "chat destino del owner",
            "owner": "{user_id, chat_id, username}",
            "bot": "{id, username, name}",
            "method": "metodo de login",
            "elapsed_ms": "latencia total de la prueba",
        },
    },
    "server": {
        "summary": "Servidor local (daemon): arranca y muestra su estado",
        "description": (
            "El servidor es el proceso local que hace polling de Telegram y encola\n"
            "todo lo que llega (mensajes, respuestas, archivos) para que el agente lo\n"
            "lea con `tgc inbox`. Se arranca solo con cualquier comando; `tgc server`\n"
            "lo arranca explícitamente y es idempotente. Sin subcomando arranca/estado;\n"
            "con `--foreground` corre en primer plano."
        ),
        "usage": "tgc server [--foreground] | tgc server status | tgc server restart | tgc server shutdown",
        "examples": [
            "tgc server",
            "tgc server status --json",
            "tgc server restart --json",
            "tgc server shutdown",
            "tgc server --foreground",
        ],
        "json_output": {
            "start": "{ok, started, already_running, pid, port, version, home}",
            "status": "{ok, running, pid, port, uptime, unread_messages, daemon}",
            "restart": "{ok, restarted, was_running, stopped, pid, port, version, home}",
            "shutdown": "{ok, stopped, was_running, pid}",
        },
    },
    "server status": {
        "summary": "Estado del servidor (daemon) y de la cola de mensajes",
        "usage": "tgc server status",
        "examples": ["tgc server status", "tgc server status --json"],
        "json_output": {
            "ok": "siempre true",
            "running": "si el servidor esta en ejecucion",
            "pid": "pid del servidor",
            "port": "puerto IPC loopback",
            "uptime": "segundos en ejecucion",
            "unread_messages": "mensajes del owner sin leer",
            "daemon": "payload completo del daemon",
        },
    },
    "server restart": {
        "summary": "Reinicia el servidor de forma segura (conserva la cola y el offset)",
        "description": (
            "Para el servidor y lo vuelve a arrancar. El estado (cola de mensajes,\n"
            "preguntas pendientes y offset de Telegram) se conserva en state.json, así\n"
            "que no se pierden mensajes ni se reprocesan updates."
        ),
        "usage": "tgc server restart",
        "examples": ["tgc server restart", "tgc server restart --json"],
        "json_output": {
            "ok": "siempre true",
            "restarted": "si se reinicio",
            "was_running": "si estaba en ejecucion antes",
            "stopped": "si se detuvo el proceso anterior",
            "pid": "pid nuevo",
            "port": "puerto nuevo",
            "version": "version del servidor",
            "home": "directorio de datos",
        },
    },
    "server shutdown": {
        "summary": "Apaga el servidor (la cola queda guardada en disco)",
        "usage": "tgc server shutdown",
        "examples": ["tgc server shutdown", "tgc server shutdown --json"],
        "json_output": {"ok": "siempre true", "stopped": "si habia servidor y se paro", "was_running": "si estaba en ejecucion", "pid": "pid del proceso detenido"},
    },
    "logs": {
        "summary": "Muestra el log del daemon",
        "description": "Imprime las ultimas lineas de logs/daemon.log; con --follow lo sigue.",
        "usage": "tgc logs [--follow] [--lines N]",
        "examples": ["tgc logs", "tgc logs --lines 200", "tgc logs --follow"],
        "json_output": {
            "ok": "siempre true",
            "path": "ruta del log",
            "lines": "lineas (array) sin --follow",
            "follow": "si esta siguiendo el fichero",
            "exists": "si el fichero existia",
        },
    },
    "send": {
        "summary": "Envia un mensaje y/o archivos",
        "description": "Envia texto, archivos, fotos, videos, audio o documentos al owner.",
        "usage": "tgc send [TEXTO] [--text-file P] [--file P ...] [--photo P] [--video P] [--audio P] [--document P] [--caption C] [--format html|markdown|plain] [--silent] [--reply-to ID]",
        "examples": [
            "tgc send 'Despliegue terminado'",
            "tgc send 'Informe semanal' --file reporte.pdf --format markdown",
            "tgc send --photo captura.png --caption 'Estado de la UI'",
            "tgc send --json 'Hola'",
        ],
        "json_output": {
            "ok": "siempre true",
            "message_ids": "ids de los mensajes enviados",
            "sent_at": "timestamp unix del envio",
        },
    },
    "display": {
        "summary": "Lista los monitores disponibles (para --display)",
        "description": (
            "Pregunta al sistema cuantos monitores hay y devuelve su indice,\n"
            "nombre, rectangulo y cual es el principal. Tambien incluye el\n"
            "escritorio virtual (`all`). `tgc display` sin subcomando hace lo mismo."
        ),
        "usage": "tgc display list",
        "examples": ["tgc display list --json", "tgc display --json"],
        "json_output": {
            "ok": "siempre true",
            "count": "numero de monitores",
            "displays": "[{index, name, left, top, width, height, primary}]",
            "primary_index": "indice del monitor principal",
            "virtual": "rectangulo que cubre todos los monitores",
        },
    },
    "display list": {
        "summary": "Muestra la lista de monitores detectados",
        "description": "Alias explicito de `tgc display`.",
        "usage": "tgc display list",
        "examples": ["tgc display list --json"],
        "json_output": {"ok": "siempre true", "count": "numero de monitores"},
    },
    "screenshot": {
        "summary": "Captura un monitor (o una region) y la guarda en $captures",
        "description": (
            "Captura el monitor principal por defecto. --display elige primary, all\n"
            "(escritorio virtual), un indice (0, 1...) o un nombre de dispositivo;\n"
            "--offset y --size recortan una region en pixeles.\n"
            "El archivo se guarda bajo <home>/captures y se puede usar luego con\n"
            "--file '$captures/nombre.png'. `tgc display list` muestra los\n"
            "indices validos. Las tres flags son opcionales: primary, (0,0) y\n"
            "el resto del monitor. Sin dependencias: GDI en Windows y PNG/BMP\n"
            "con stdlib; JPEG requiere Pillow (opcional)."
        ),
        "usage": "tgc screenshot [--display primary|all|N] [--offset x,y] [--size x,y] [--output nombre.png]",
        "examples": [
            "tgc screenshot --json",
            "tgc screenshot --display 1 --offset 100,200 --size 800,600 --output panel.png --json",
            "tgc send --file '$captures/panel.png' 'Estado del panel'",
        ],
        "json_output": {
            "ok": "siempre true",
            "file": "ruta relativa captures/<archivo>",
            "variable": "$captures/<archivo> para usar en --file",
            "path": "ruta absoluta del archivo guardado",
            "display": "monitor usado {index, name, left, top, width, height, primary}",
            "offset": "{x, y} aplicado",
            "size": "{width, height} capturado",
            "format": "png|bmp|jpg",
            "bytes": "tamano del archivo",
        },
    },
    "ask": {
        "summary": "Pregunta al owner (una o varias encadenadas) y espera respuesta",
        "description": (
            "Envia una o varias preguntas con botones inline y espera las respuestas.\n"
            "Cada --next TEXTO encadena otra pregunta; las flags siguientes\n"
            "(--option/--options/--free-text/--no-free-text/--multi/--timeout/\n"
            "--header) aplican a esa pregunta. El texto libre esta ACTIVO por defecto\n"
            "y cada pregunta tiene 'Otra respuesta' y 'Cancelar' (--no-cancel los quita).\n"
            "Cada pregunta tambien ofrece 'Responder con varias respuestas': junta\n"
            "varios mensajes/opciones (editando el mismo mensaje) y los envia todos\n"
            "juntos al tocar 'Aceptar y enviar'; 'Volver a modo seleccion o respuesta\n"
            "unica' descarta las respuestas juntadas (con aviso si habia alguna).\n"
            "Se puede responder citando la pregunta o, si hay una sola abierta,\n"
            "citando cualquier otro mensaje del chat; tambien vale el caption.\n"
            "Con --text-file ARCHIVO se lee el texto de la primera pregunta de un\n"
            "archivo UTF-8 (util para preguntas multilinea y leyendas).\n"
            "Devuelve status answered|timeout|cancelled y responses[] con una entrada\n"
            "por pregunta. Con --no-wait devuelve request_id (recuperable con `tgc wait`)."
        ),
        "usage": (
            "tgc ask [TEXTO|--text-file ARCHIVO] [--option VAL[,ETIQUETA]]... [--options 'a,b,c'] "
            "[--next TEXTO [flags...]]... [--free-text|--no-free-text] [--multi] "
            "[--no-cancel] [--timeout S] [--total-timeout S] [--header T] [--no-wait]"
        ),
        "examples": [
            "tgc ask '¿Despliego a produccion?' --option si --option no --timeout 600",
            "tgc ask '¿Entorno?' --option prod,Produccion --option staging,Staging --next '¿Nombre del release?' --no-free-text",
            "tgc ask '¿Despliego?' --option si --option no --next '¿Aviso al equipo?' --options 'si,no' --next '¿Notas?'",
            "tgc ask '¿Sigo?' --option si --option no --next '¿Comentario? (texto libre)' --total-timeout 300",
            "tgc ask --json '¿Sigo?' --option si --option no --no-wait",
            "tgc ask --text-file pregunta.txt --option si --option no --timeout 86400",
        ],
        "json_output": {
            "ok": "true solo si status=answered (todas respondidas)",
            "status": "answered|timeout|cancelled|error|pending",
            "request_id": "id de la cadena",
            "total": "numero de preguntas",
            "responses": "[] una por pregunta {question,question_id,index,status,value,label,text,values,elapsed}",
            "cancelled_at": "indice (0-based) de la pregunta cancelada, o null",
            "value": "compat v1.1: valor de la primera pregunta",
            "label": "compat v1.1: etiqueta de la primera pregunta",
            "text": "compat v1.1: texto libre de la primera pregunta",
            "values": "valores multi de la primera pregunta; en modo respuestas multiples trae TODAS las respuestas en orden",
            "elapsed": "segundos hasta terminar la cadena",
            "questions": "solo con --no-wait: [{text,index,id}]",
        },
    },
    "wait": {
        "summary": "Espera el resultado de un ask (simple o cadena) lanzado con --no-wait",
        "description": (
            "Recupera el AskResult completo de un request_id, esperando si hace\n"
            "falta. Para cadenas imprime todas las respuestas y devuelve el mismo\n"
            "JSON que `tgc ask` (con responses[])."
        ),
        "usage": "tgc wait RID [--timeout S]",
        "examples": ["tgc wait a1b2c3d4", "tgc wait a1b2c3d4 --timeout 120 --json"],
        "json_output": {
            "ok": "true solo si status=answered",
            "status": "answered|timeout|cancelled|error",
            "request_id": "id",
            "total": "numero de preguntas",
            "responses": "[] una por pregunta",
            "cancelled_at": "indice cancelado o null",
            "value": "compat: primera pregunta",
            "label": "compat: primera pregunta",
            "text": "compat: primera pregunta",
            "elapsed": "segundos",
        },
    },
    "cancel": {
        "summary": "Cancela una pregunta pendiente",
        "description": "Cancela una pregunta identificada por request_id.",
        "usage": "tgc cancel RID",
        "examples": ["tgc cancel a1b2c3d4", "tgc cancel a1b2c3d4 --json"],
        "json_output": {"ok": "siempre true", "request_id": "id cancelado", "cancelled": "true"},
    },
    "pending": {
        "summary": "Lista las preguntas pendientes",
        "description": "Muestra las preguntas/menus abiertos que esperan respuesta.",
        "usage": "tgc pending",
        "examples": ["tgc pending", "tgc pending --json"],
        "json_output": {"ok": "siempre true", "items": "lista [{request_id, kind, chat_id, text, created_at, seconds_left}]", "count": "numero de items"},
    },
    "menu": {
        "summary": "Envia un menu encadenado y espera la navegacion",
        "description": "Ejecuta un menu declarado en JSON/YAML editando el mismo mensaje al navegar.",
        "usage": "tgc menu [--file SPEC|--inline JSON] [--start NODE] [--timeout S]",
        "examples": [
            "tgc menu --file deploy.json --json",
            "tgc menu --file deploy.yaml --start main --timeout 900",
            "tgc menu --inline '{\"nodes\":{\"main\":{\"text\":\"Hola\",\"options\":[\"si\"],\"terminal\":true}}}'",
        ],
        "json_output": {"ok": "true si status=completed", "status": "completed|cancelled|timeout|error", "menu": "nombre", "path": "nodos recorridos", "answers": "respuestas por id de opcion", "final_node": "nodo final", "elapsed": "segundos", "error": "detalle si fallo"},
    },
    "form": {
        "summary": "Envia un formulario y espera las respuestas",
        "description": "Ejecuta preguntas secuenciales tipadas (text, number, choice, confirm, multi) con validacion.",
        "usage": "tgc form [--file SPEC|--inline JSON] [--timeout S]",
        "examples": ["tgc form --file briefing.yaml --json", "tgc form --file briefing.json"],
        "json_output": {"ok": "true si status=completed", "status": "completed|cancelled|timeout|error", "form": "nombre", "responses": "respuestas por id de pregunta", "elapsed": "segundos", "error": "detalle si fallo"},
    },
    "webform": {
        "summary": "Despliega un formulario web avanzado y envía el enlace por Telegram",
        "description": (
            "Crea o reutiliza un formulario servido por la mini app en\n"
            "/form/<id>. Acepta una definición JSON (--json-input, preferida para\n"
            "no gastar tokens) o flags de construcción (--field, --markdown,\n"
            "--text, --legend, --image, --audio). Campos: text, textarea, number,\n"
            "email, url, tel, password, select, radio, multiselect, checkbox,\n"
            "date, time, datetime-local, range, rating, color, file(s), image(s),\n"
            "audio, video, camera, motion, location y signature. Cada formulario\n"
            "vive en ~/.tgc/form/<id>/ con json-form, manifest.json, state.json,\n"
            "responses/ y assets/. Por defecto es de un solo uso. Con --id se\n"
            "reutiliza o se reabre un formulario cancelado/agotado. Al crear,\n"
            "actualizar o reutilizar envía al chat un botón de URL (y uno de mini\n"
            "app si el enlace es HTTPS)."
        ),
        "usage": (
            "tgc webform [--id ID] [--json-input JSON|ARCHIVO|-] [--name N] [--title T] "
            "[--description MD|--description-file P] [--uses N] [--field JSON|id:type:label]... "
            "[--markdown T]... [--text T]... [--legend T]... [--image P]... [--audio P]... "
            "[--asset P]... [--cancel]"
        ),
        "examples": [
            "tgc webform --title 'Briefing' --field nombre:text:Nombre --field foto:camera:Foto --json",
            "tgc webform --title 'Detalles' --markdown '## Instrucciones' --image '$captures/panel.png'",
            "tgc webform --json-input form.json",
            "tgc webform --json-input - < form.json",
            "tgc webform --id encuesta --uses 3",
            "tgc webform --id encuesta --cancel",
        ],
        "json_output": {
            "ok": "siempre true",
            "form_id": "id del formulario (uuid o --id)",
            "name": "nombre lógico",
            "title": "título visible",
            "url": "enlace público /form/<id>",
            "local_url": "enlace local",
            "json_url": "ruta /form/<id>/json-form",
            "manifest_url": "ruta /form/<id>/manifest.json",
            "state_url": "ruta /form/<id>/state.json",
            "responses_url": "ruta /form/<id>/responses con token privado",
            "form_dir": "directorio del formulario en ~/.tgc/form/<id>",
            "uses_remaining": "usos disponibles en el ciclo actual",
            "uses_used": "usos usados en el ciclo actual",
            "status": "available|cancelled|completed",
            "created|updated|reused|reopened": "banderas de la operación",
            "message_ids": "ids del mensaje/enlace enviado a Telegram",
            "sent_at": "timestamp del envío",
            "webapp_button": "true si se incluyó botón de mini app (HTTPS)",
            "telegram_text": "texto del mensaje enviado",
            "action": "create|update|reuse|cancel",
        },
    },
    "notify": {
        "summary": "Notificacion 'tarea terminada' (done/error/info/progress)",
        "description": "Compone y envia una notificacion con plantilla, titulo, detalles K=V, duracion y adjunto opcional.",
        "usage": "tgc notify done|error|info|progress TEXTO [--title T] [--details K=V ...] [--duration S] [--file P]",
        "examples": [
            "tgc notify done 'Migracion completada' --details filas=1240 --duration 312",
            "tgc notify error 'Fallo el build' --details log=build.log --file build.log",
            "tgc notify info 'Despliegue en curso'",
        ],
        "json_output": {"ok": "siempre true", "kind": "done|error|info|progress", "message_ids": "ids enviados", "sent_at": "timestamp unix"},
    },
    "inbox": {
        "summary": "Bandeja de entrada: mensajes y archivos del owner",
        "description": (
            "El servidor local encola los mensajes del owner (texto, respuestas a\n"
            "mensajes y adjuntos) para que el agente los lea; los archivos se\n"
            "descargan a `~/.tgc/inbox/`."
        ),
    },
    "inbox list": {
        "summary": "Lista mensajes y archivos recibidos (con --unread solo sin leer)",
        "usage": "tgc inbox list [--limit N] [--type all|messages|files] [--unread]",
        "examples": [
            "tgc inbox list",
            "tgc inbox list --unread --json",
            "tgc inbox list --type messages --limit 50",
        ],
        "json_output": {"ok": "siempre true", "items": "mensajes (type=message) y archivos (type=file)", "count": "numero", "unread": "mensajes sin leer"},
    },
    "inbox get": {
        "summary": "Lee un mensaje o archivo de la bandeja (marca el mensaje como leído)",
        "usage": "tgc inbox get ID",
        "examples": ["tgc inbox get msg-123-42", "tgc inbox get 20260101-3f2a1b --json"],
        "json_output": {"ok": "siempre true", "item": "entrada de la bandeja", "read": "true si era un mensaje y se marco leido"},
    },
    "inbox wait": {
        "summary": "Espera el próximo mensaje sin leer del owner (long-poll)",
        "description": (
            "Bloquea hasta que llegue un mensaje del owner (o hasta --timeout) y lo\n"
            "devuelve marcado como leído. Primero consume lo que ya estaba en la cola.\n"
            "Con timeout devuelve exit 3 y `timed_out: true`."
        ),
        "usage": "tgc inbox wait [--timeout S]",
        "examples": [
            "tgc inbox wait --timeout 120 --json",
            "tgc inbox wait --timeout 600",
        ],
        "json_output": {
            "ok": "siempre true",
            "timed_out": "true si vencio el timeout sin mensajes",
            "item": "mensaje recibido (o null)",
        },
    },
    "history": {
        "summary": "Historial de mensajes y operaciones",
        "description": "Muestra el historial redactado (entradas y salidas).",
        "usage": "tgc history [--limit N]",
        "examples": ["tgc history --limit 20", "tgc history --json"],
        "json_output": {"ok": "siempre true", "items": "HistoryRecord[]", "count": "numero"},
    },
    "config": {"summary": "Configuracion (show/get/set)", "description": "Lee o modifica settings.json con claves punteadas (security.*, ui.*, actions.*, defaults.*, templates.*)."},
    "config show": {
        "summary": "Muestra la configuracion completa",
        "usage": "tgc config show",
        "examples": ["tgc config show", "tgc config show --json"],
        "json_output": {"ok": "siempre true", "settings": "objeto Settings completo", "home": "directorio de datos"},
    },
    "config get": {
        "summary": "Lee una clave de configuracion",
        "usage": "tgc config get CLAVE",
        "examples": ["tgc config get ui.locale", "tgc config get security.allow_groups"],
        "json_output": {"ok": "siempre true", "key": "clave pedida", "value": "valor actual"},
    },
    "config set": {
        "summary": "Modifica una clave de configuracion",
        "usage": "tgc config set CLAVE VALOR",
        "examples": ["tgc config set ui.locale en", "tgc config set security.allow_groups true", "tgc config set defaults.ask_timeout 600"],
        "json_output": {"ok": "siempre true", "key": "clave", "value": "valor guardado", "settings_file": "ruta de settings.json"},
    },
    "commands": {
        "summary": "Publica los comandos del bot en Telegram (setMyCommands)",
        "description": "Sincroniza la lista de comandos /start /help /status /cancel con setMyCommands.",
        "usage": "tgc commands",
        "examples": ["tgc commands", "tgc commands --json"],
        "json_output": {"ok": "siempre true", "commands": "lista publicada", "count": "numero"},
    },
    "capabilities": {
        "summary": "Catalogo machine-readable del CLI",
        "description": "Devuelve comandos, argumentos, ejemplos, esquemas JSON y exit codes para que un agente descubra el CLI.",
        "usage": "tgc capabilities",
        "examples": ["tgc capabilities --json"],
        "json_output": {"ok": "siempre true", "name": "tgc", "version": "version", "global_options": "opciones globales", "commands": "catalogo de comandos", "exit_codes": "codigos de salida", "env": "variables de entorno"},
    },
    "skill": {
        "summary": "Imprime la skill completa del agente (o la instala con --install)",
        "description": (
            "Imprime por stdout el SKILL.md completo, pensado para que un agente\n"
            "aprenda a usar el CLI (`tgc send/ask/notify`, servidor, bandeja de\n"
            "entrada y modo JSON). Con --install DIR copia DIR/SKILL.md y con --json\n"
            "devuelve el contenido en `content`."
        ),
        "usage": "tgc skill [--print|--install DIR]",
        "examples": ["tgc skill", "tgc skill --print", "tgc skill --install .claude/skills/telegram-cli"],
        "json_output": {"ok": "siempre true", "installed": "si se instalo", "path": "ruta del SKILL.md", "content": "contenido (sin --install)"},
    },
    "version": {
        "summary": "Muestra version, Python y home",
        "usage": "tgc version",
        "examples": ["tgc version", "tgc version --json"],
        "json_output": {"ok": "siempre true", "version": "version de tgc", "python": "version de Python", "platform": "plataforma", "home": "directorio de datos"},
    },
}

# Orden estable para help/capabilities (hoja por hoja).
_LEAF_ORDER: list[str] = [
    "set",
    "login",
    "logout",
    "setup-app",
    "link",
    "unlink",
    "status",
    "doctor",
    "probe",
    "server",
    "logs",
    "send",
    "display",
    "screenshot",
    "ask",
    "wait",
    "cancel",
    "pending",
    "menu",
    "form",
    "webform",
    "notify",
    "inbox list",
    "inbox get",
    "inbox wait",
    "history",
    "config show",
    "config get",
    "config set",
    "commands",
    "capabilities",
    "skill",
    "version",
]

_EXIT_DESCRIPTIONS: dict[int, str] = {
    EXIT_OK: "ok",
    EXIT_ERROR: "error generico",
    EXIT_USAGE: "argumentos invalidos",
    EXIT_TIMEOUT: "timeout o cancelado por el usuario",
    EXIT_NOT_LINKED: "sin vinculacion",
    EXIT_DAEMON: "daemon no disponible / error IPC",
    EXIT_DENIED: "denegado por seguridad",
    EXIT_TELEGRAM: "error de la Bot API",
    EXIT_QR: "QR no representable",
    EXIT_CONFLICT: "conflicto (ya vinculado, etc.)",
}

_GLOBAL_DESTS: set[str] = {"json", "home", "no_color", "no_daemon", "locale"}

_ENV_DOCS: dict[str, str] = {
    ENV_HOME: "directorio de datos (por defecto ~/.tgc)",
    ENV_JSON: "1 equivale a --json",
    ENV_API_BASE: "base de la Bot API (por defecto https://api.telegram.org)",
    ENV_LOCALE: "idioma de plantillas: es|en",
    "TGC_BOT_TOKEN": "token del bot para `tgc set token`/`tgc link` sin prompt",
    "TGC_LEGACY_HOME": "home v1.0 a migrar (por defecto ~/.telegram-cli)",
    "TGC_LOG_LEVEL": "nivel de log del daemon: debug|info|warning|error",
    "TGC_APP_HOST": "IP por defecto para `tgc setup-app` (alternativa a --host)",
    "TGC_ACME_DIRECTORY": "directorio ACME (por defecto Let's Encrypt producción; staging para pruebas)",
    "TGC_ACME_EMAIL": "email opcional de la cuenta Let's Encrypt para HTTPS automático",
}

_REGISTRY: dict[str, argparse.ArgumentParser] = {}
_COMMON_PARSER: argparse.ArgumentParser | None = None


def _common_parent() -> argparse.ArgumentParser:
    """Opciones globales compartidas por el parser raiz y cada subcomando."""
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="salida JSON por stdout (solo el resultado); TGC_JSON=1 equivale",
    )
    parent.add_argument(
        "--home",
        metavar="DIR",
        default=argparse.SUPPRESS,
        help="directorio de datos (por defecto TGC_HOME o ~/.tgc)",
    )
    parent.add_argument(
        "--no-color",
        action="store_true",
        default=argparse.SUPPRESS,
        help="sin colores ANSI",
    )
    parent.add_argument(
        "--no-daemon",
        action="store_true",
        default=argparse.SUPPRESS,
        help="no arrancar el daemon automaticamente",
    )
    parent.add_argument(
        "--locale",
        choices=["es", "en"],
        default=argparse.SUPPRESS,
        help="idioma de los textos (es|en)",
    )
    return parent


def _localize_parser(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """Titulos de ayuda en espanol (argparse usa gettext del sistema)."""
    try:
        parser._optionals.title = "opciones"  # noqa: SLF001 - cosmético
        parser._positionals.title = "argumentos"  # noqa: SLF001
    except Exception:
        pass
    for action in parser._actions:  # noqa: SLF001
        if isinstance(action, argparse._HelpAction):
            action.help = "muestra esta ayuda y sale"
        elif isinstance(action, argparse._SubParsersAction):
            action.title = "comandos"
    return parser


def _add_sub(
    subparsers: Any,
    name: str,
    parents: list[argparse.ArgumentParser],
    *,
    parser_name: str | None = None,
    register: bool = True,
    hidden: bool = False,
) -> argparse.ArgumentParser:
    meta = _META.get(name, {})
    summary = meta.get("summary") or ""
    description = meta.get("description") or summary or None
    extra: dict[str, Any] = {}
    if not hidden:
        extra["help"] = summary
    parser = _localize_parser(
        subparsers.add_parser(
            parser_name or name,
            description=description,
            parents=parents,
            formatter_class=argparse.RawDescriptionHelpFormatter,
            epilog=(_examples_epilog(name)),
            **extra,
        )
    )
    if register:
        _REGISTRY[name] = parser
    return parser


def _examples_epilog(name: str) -> str | None:
    examples = _META.get(name, {}).get("examples") or []
    if not examples:
        return None
    lines = ["ejemplos:"]
    lines.extend(f"  {example}" for example in examples)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Parser de preguntas encadenadas (v1.2): --next agrupa flags por pregunta
# ---------------------------------------------------------------------------
def _new_ask_question(text: str = "") -> dict[str, Any]:
    return {
        "text": text,
        "options": [],
        "allow_free_text": True,
        "multi": False,
        "timeout": None,
        "header": None,
    }


def _ask_state(namespace: argparse.Namespace) -> dict[str, Any]:
    state = getattr(namespace, "_ask_state", None)
    if not isinstance(state, dict):
        state = {"questions": []}
        setattr(namespace, "_ask_state", state)
    return state


def _ask_questions(namespace: argparse.Namespace) -> list[dict[str, Any]]:
    return _ask_state(namespace)["questions"]


def _ask_current_question(namespace: argparse.Namespace) -> dict[str, Any]:
    questions = _ask_questions(namespace)
    if not questions:
        questions.append(_new_ask_question())
    return questions[-1]


class _AskTextAction(argparse.Action):
    """Posicional ``TEXTO``: texto de la primera pregunta."""

    def __call__(self, parser, namespace, values, option_string=None):  # type: ignore[override]
        if values is None:
            return
        text = str(values).strip()
        if not text:
            raise argparse.ArgumentError(self, "el texto de la pregunta no puede estar vacio")
        questions = _ask_questions(namespace)
        if not questions:
            questions.append(_new_ask_question(text))
            return
        if not questions[0].get("text"):
            questions[0]["text"] = text
            return
        raise argparse.ArgumentError(self, "has indicado dos veces el texto de la primera pregunta")


class _AskTextFileAction(argparse.Action):
    """``--text-file ARCHIVO``: texto de la primera pregunta desde UTF-8."""

    def __call__(self, parser, namespace, values, option_string=None):  # type: ignore[override]
        raw = str(values or "").strip()
        if not raw:
            raise argparse.ArgumentError(self, "--text-file requiere un archivo")
        path = Path(raw).expanduser()
        try:
            text = path.read_text(encoding="utf-8-sig").strip()
        except OSError as exc:
            raise argparse.ArgumentError(
                self, f"no se pudo leer --text-file {raw}: {exc.strerror or exc}"
            ) from None
        if not text:
            raise argparse.ArgumentError(
                self, f"el archivo de --text-file esta vacio: {raw}"
            )
        questions = _ask_questions(namespace)
        if not questions:
            questions.append(_new_ask_question(text))
            return
        if questions[0].get("text"):
            raise argparse.ArgumentError(
                self, "has indicado dos veces el texto de la primera pregunta"
            )
        questions[0]["text"] = text


class _AskNextAction(argparse.Action):
    """``--next TEXTO``: añade otra pregunta a la cadena."""

    def __call__(self, parser, namespace, values, option_string=None):  # type: ignore[override]
        text = str(values or "").strip()
        if not text:
            raise argparse.ArgumentError(
                self, "--next requiere el texto de la siguiente pregunta"
            )
        questions = _ask_questions(namespace)
        if not questions or not questions[-1].get("text"):
            raise argparse.ArgumentError(
                self,
                "--next necesita una pregunta anterior con texto (tgc ask TEXTO --next TEXTO)",
            )
        questions.append(_new_ask_question(text))


class _AskOptionAction(argparse.Action):
    """``--option VAL[,ETIQUETA]``: opción de la pregunta actual."""

    def __call__(self, parser, namespace, values, option_string=None):  # type: ignore[override]
        raw = str(values or "").strip()
        if not raw:
            raise argparse.ArgumentError(self, "--option requiere un valor")
        if "," in raw:
            value, label = raw.split(",", 1)
            value = value.strip()
            label = label.strip() or value
        else:
            value = label = raw
        if not value:
            raise argparse.ArgumentError(self, "--option tiene un valor vacio")
        question = _ask_current_question(namespace)
        question["options"].append({"label": label, "value": value})


class _AskOptionsAction(argparse.Action):
    """``--options "a,b,c"``: opciones simples de la pregunta actual."""

    def __call__(self, parser, namespace, values, option_string=None):  # type: ignore[override]
        pieces = [piece.strip() for piece in str(values or "").split(",") if piece.strip()]
        if not pieces:
            raise argparse.ArgumentError(self, "--options requiere al menos una opcion")
        question = _ask_current_question(namespace)
        for piece in pieces:
            question["options"].append({"label": piece, "value": piece})


class _AskFlagAction(argparse.Action):
    """Flag booleano que se aplica a la pregunta actual (--free-text, --multi)."""

    def __init__(self, option_strings, dest, *, field: str = "", value: bool = True, **kwargs):
        self._ask_field = field
        self._ask_value = value
        kwargs.setdefault("nargs", 0)
        kwargs.setdefault("default", argparse.SUPPRESS)
        super().__init__(option_strings, dest, **kwargs)

    def __call__(self, parser, namespace, values, option_string=None):  # type: ignore[override]
        question = _ask_current_question(namespace)
        question[self._ask_field] = self._ask_value


class _AskTimeoutAction(argparse.Action):
    """``--timeout S`` por pregunta."""

    def __call__(self, parser, namespace, values, option_string=None):  # type: ignore[override]
        try:
            timeout = float(values)
        except (TypeError, ValueError) as exc:
            raise argparse.ArgumentError(self, "timeout invalido") from exc
        if timeout <= 0:
            raise argparse.ArgumentError(self, "el timeout debe ser mayor que 0")
        question = _ask_current_question(namespace)
        question["timeout"] = timeout


class _AskHeaderAction(argparse.Action):
    """``--header TEXTO`` por pregunta."""

    def __call__(self, parser, namespace, values, option_string=None):  # type: ignore[override]
        question = _ask_current_question(namespace)
        text = str(values or "").strip()
        question["header"] = text or None


def _asked_questions_payload(args: argparse.Namespace) -> list[dict[str, Any]]:
    """Valida el estado del parser y devuelve los dicts ``AskQuestion``."""
    questions = _ask_questions(args)
    if not questions:
        raise UsageError("Falta la pregunta: usa `tgc ask TEXTO` (o encadena con --next).")
    no_cancel = bool(getattr(args, "no_cancel", False))
    payload: list[dict[str, Any]] = []
    for index, question in enumerate(questions):
        text = str(question.get("text") or "").strip()
        if not text:
            raise UsageError(f"La pregunta {index + 1} no tiene texto.")
        options = [dict(option) for option in question.get("options") or []]
        if question.get("multi") and not options:
            raise UsageError(
                f"--multi requiere al menos una opcion en la pregunta {index + 1}."
            )
        item: dict[str, Any] = {
            "id": str(question.get("id") or f"q{index + 1}"),
            "text": text,
            "options": options,
            "allow_free_text": bool(question.get("allow_free_text", True)),
            "multi": bool(question.get("multi", False)),
            "allow_cancel": not no_cancel,
        }
        if question.get("timeout") is not None:
            item["timeout"] = float(question["timeout"])
        if question.get("header"):
            item["header"] = str(question["header"])
        payload.append(item)
    return payload


def _ask_display(data: Mapping[str, Any]) -> str:
    """Texto legible de una respuesta (label/text/values)."""
    values = data.get("values")
    if isinstance(values, (list, tuple)) and values:
        return ", ".join(str(item) for item in values)
    label = data.get("label")
    text = data.get("text")
    if label and text and str(label) != str(text):
        return f"{label} — {text}"
    return str(label or text or data.get("value") or "")


def _ask_progress(ctx: _Ctx, event: Mapping[str, Any], questions: list[dict[str, Any]] | None) -> None:
    """Progreso humano de una cadena (una línea por respuesta a stderr)."""
    name = str(event.get("event") or "")
    data = event.get("data")
    if not isinstance(data, Mapping):
        return
    total = data.get("total")
    index = data.get("index")
    try:
        total_int = int(total) if total is not None else (len(questions) if questions else 0)
    except (TypeError, ValueError):
        total_int = 0
    if total_int <= 1:
        return
    try:
        index_int = int(index) if index is not None else 0
    except (TypeError, ValueError):
        index_int = 0
    if name == "answered":
        question_text = ""
        if questions and 0 <= index_int < len(questions):
            question_text = str(questions[index_int].get("text") or "")
        question_text = question_text or str(data.get("question") or "")
        ctx.progress(
            f"Pregunta {index_int + 1}/{total_int}: {question_text} → {_ask_display(data)}"
        )
    elif name == "timeout":
        ctx.progress(f"⌛ Sin respuesta en la pregunta {index_int + 1}/{total_int}.")
    elif name == "cancelled":
        cancelled_at = data.get("cancelled_at")
        try:
            cancelled_index = int(cancelled_at) if cancelled_at is not None else index_int
        except (TypeError, ValueError):
            cancelled_index = index_int
        ctx.progress(f"✖ Cadena cancelada en la pregunta {cancelled_index + 1}/{total_int}.")


def _ask_stream_events(
    ctx: _Ctx,
    op: str,
    params: Mapping[str, Any] | None = None,
    *,
    timeout: float | None = None,
    questions: list[dict[str, Any]] | None = None,
    progress: bool = True,
    retries: int = 1,
) -> list[dict[str, Any]]:
    """Consume el stream de un ask mostrando el progreso de cada pregunta."""
    transport = _require_module("transport")
    attempt = 0
    while True:
        client = None
        events: list[dict[str, Any]] = []
        try:
            client = transport.Client(ctx.paths, auto_start=ctx.auto_start)
            stream = client.stream(op, dict(params or {}), timeout=timeout)
            for event in stream:
                if not isinstance(event, Mapping):
                    continue
                item = dict(event)
                events.append(item)
                if progress:
                    _ask_progress(ctx, item, questions)
            return events
        except Exception as exc:
            if attempt < retries and not events and _is_transport_failure(exc):
                attempt += 1
                ctx.progress("Reconectando con el daemon...")
                time.sleep(0.4)
                continue
            raise
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass


def build_parser() -> argparse.ArgumentParser:
    """Construye el parser argparse completo (sin efectos colaterales)."""
    global _COMMON_PARSER
    _REGISTRY.clear()
    common = _common_parent()
    _COMMON_PARSER = common

    parser = _localize_parser(
        _Parser(
            prog=APP_NAME,
            description=_DESCRIPTION,
            epilog=_EPILOG,
            formatter_class=argparse.RawDescriptionHelpFormatter,
            parents=[common],
        )
    )
    subparsers = parser.add_subparsers(
        dest="command",
        title="comandos",
        metavar="COMANDO",
        parser_class=_Parser,
    )

    parents = [common]

    # -- autenticacion en dos pasos (v1.1) --------------------------------
    set_cmd = _add_sub(subparsers, "set", parents)
    set_sub = set_cmd.add_subparsers(
        dest="set_command", title="subcomandos", metavar="SUBCOMANDO", parser_class=_Parser
    )
    set_token = _add_sub(set_sub, "set token", parents, parser_name="token")
    set_token.add_argument(
        "token",
        nargs="?",
        metavar="TOKEN",
        help="token del bot (si falta se usa TGC_BOT_TOKEN o se pide oculto)",
    )
    token_mode = set_token.add_mutually_exclusive_group()
    token_mode.add_argument(
        "--encrypt",
        action="store_true",
        help="guardar el token cifrado (AES-256-GCM; requiere cryptography)",
    )
    token_mode.add_argument(
        "--no-encrypt",
        action="store_true",
        help="guardar el token en texto plano con permisos 0600",
    )
    set_token.add_argument(
        "--api-base",
        metavar="URL",
        help="base de la Bot API a guardar junto al token (p. ej. Bot API local)",
    )
    set_token.add_argument(
        "--no-verify",
        action="store_true",
        help="no validar el token con getMe (util sin red; se validara al hacer login)",
    )
    set_api = _add_sub(set_sub, "set api-base", parents, parser_name="api-base")
    set_api.add_argument("url", metavar="URL", help="base de la Bot API (http(s)://...)")

    login = _add_sub(subparsers, "login", parents)
    login.add_argument(
        "method_pos",
        nargs="?",
        choices=["code", "qr", "lan"],
        metavar="METODO",
        help="metodo: code|qr|lan (alternativa a --method; p.ej. `tgc login lan --join`)",
    )
    login.add_argument("--method", choices=["code", "qr", "lan"], help="metodo de login (por defecto code)")
    login.add_argument("--token", metavar="TOKEN", help="token del bot (si falta usa key.token o TGC_BOT_TOKEN)")
    login.add_argument("--api-base", metavar="URL", help="base de la Bot API (se guarda antes de login)")
    login.add_argument("--force", action="store_true", help="re-loguear aunque ya haya una sesion (backup previo)")
    login.add_argument("--no-qr", action="store_true", help="no mostrar el QR ASCII")
    login.add_argument(
        "--timeout",
        type=float,
        metavar="S",
        help=f"segundos de espera para confirmar (por defecto {int(DEFAULT_LINK_TIMEOUT)})",
    )
    login_lan = login.add_mutually_exclusive_group()
    login_lan.add_argument("--serve", action="store_true", help="(LAN) publicar esta sesion para otro equipo")
    login_lan.add_argument("--join", action="store_true", help="(LAN) recibir la sesion de otro equipo")
    login.add_argument("--yes", action="store_true", help="(LAN) aprobar automaticamente la transferencia")
    login.add_argument("--code", metavar="CODIGO", help="(LAN) codigo de un solo uso del otro equipo")
    login.add_argument("--peer", metavar="IP:PUERTO", help="(LAN join) peer concreto, sin descubrimiento UDP")

    logout = _add_sub(subparsers, "logout", parents)
    logout.add_argument("--all", action="store_true", help="borrar tambien key.token (sesion + token)")
    logout.add_argument("--yes", action="store_true", help="no pedir confirmacion")

    # -- mini app: tercer paso opcional de la autenticacion ----------------
    setup_app = _add_sub(subparsers, "setup-app", parents)
    setup_app.add_argument(
        "--host",
        metavar="IP",
        help="IP a publicar/enlazar (por defecto se detecta la IPv6 pública global)",
    )
    setup_app.add_argument(
        "--port",
        type=int,
        metavar="N",
        help=f"puerto web de tgc (por defecto {8787}; 0 elige uno libre)",
    )
    setup_app.add_argument(
        "--dns-provider",
        choices=["auto", "sslip.io", "nip.io", "none"],
        help="DNS wildcard para el enlace (por defecto auto: sslip.io o nip.io)",
    )
    setup_app.add_argument(
        "--public-host",
        metavar="HOST",
        help="nombre público explícito (reemplaza al DNS wildcard)",
    )
    setup_app.add_argument("--tls-cert", metavar="CERT", help="certificado PEM para servir HTTPS")
    setup_app.add_argument("--tls-key", metavar="KEY", help="clave PEM para servir HTTPS")
    setup_app.add_argument(
        "--scheme",
        choices=["http", "https"],
        help="esquema del enlace; https sin --tls-cert/--tls-key usa Let's Encrypt automático",
    )
    setup_app.add_argument(
        "--https",
        action="store_true",
        help=(
            "servir HTTPS; si no pasás --tls-cert/--tls-key obtiene un certificado "
            "automático de Let's Encrypt (HTTP-01, aceptando sus términos). "
            "Necesario para el botón mini app de Telegram/BotFather."
        ),
    )
    setup_app.add_argument(
        "--acme-email",
        metavar="EMAIL",
        help="email opcional para la cuenta de Let's Encrypt",
    )
    setup_app.add_argument(
        "--force",
        action="store_true",
        help="volver a asociar la mini app con un código nuevo aunque ya esté disponible",
    )
    setup_app.add_argument(
        "--wait",
        action="store_true",
        help="quedarse esperando hasta que el código sea verificado",
    )
    setup_app.add_argument(
        "--timeout",
        type=float,
        metavar="S",
        help="segundos máximos de espera con --wait (por defecto 600)",
    )

    # -- vinculacion (compat v1.0 = set token + login) ---------------------
    link = _add_sub(subparsers, "link", parents)
    link.add_argument(
        "method_pos",
        nargs="?",
        choices=["token", "qr", "lan", "code"],
        metavar="METODO",
        help="metodo: token|qr|lan|code (alternativa a --method; p.ej. `tgc link lan --join`)",
    )
    link.add_argument("--method", choices=["token", "qr", "lan", "code"], help="metodo de vinculacion (por defecto token)")
    link.add_argument("--token", metavar="TOKEN", help="token del bot (si falta se pide oculto o se usa TGC_BOT_TOKEN)")
    link.add_argument("--api-base", metavar="URL", help="base de la Bot API (por defecto la guardada o TGC_API_BASE)")
    link.add_argument("--force", action="store_true", help="re-loguear aunque ya haya sesion (guarda backup en backups/)")
    link.add_argument("--no-qr", action="store_true", help="no mostrar el QR ASCII")
    link.add_argument("--timeout", type=float, metavar="S", help=f"segundos de espera para confirmar (por defecto {int(DEFAULT_LINK_TIMEOUT)})")
    lan_group = link.add_mutually_exclusive_group()
    lan_group.add_argument("--serve", action="store_true", help="(LAN) publicar este bot para otro equipo")
    lan_group.add_argument("--join", action="store_true", help="(LAN) recibir la vinculacion de otro equipo")
    link.add_argument("--yes", action="store_true", help="(LAN) aprobar automaticamente la transferencia")
    link.add_argument("--code", metavar="CODIGO", help="(LAN) codigo de un solo uso del otro equipo")
    link.add_argument("--peer", metavar="IP:PUERTO", help="(LAN join) peer concreto, sin descubrimiento UDP")

    unlink = _add_sub(subparsers, "unlink", parents)
    unlink.add_argument("--keep-token", action="store_true", help="conservar el token y borrar solo el owner")
    unlink.add_argument("--yes", action="store_true", help="no pedir confirmacion")

    _add_sub(subparsers, "status", parents)
    _add_sub(subparsers, "doctor", parents)
    probe = _add_sub(subparsers, "probe", parents)
    probe_sub = probe.add_subparsers(
        dest="probe_command", title="subcomandos", metavar="SUBCOMANDO", parser_class=_Parser
    )
    _add_sub(probe_sub, "probe token", parents, parser_name="token")
    probe_session = _add_sub(probe_sub, "probe session", parents, parser_name="session")
    probe_session.add_argument(
        "--no-send",
        action="store_true",
        help="validar la sesion sin enviar el mensaje de prueba al owner",
    )

    # v1.4: servidor local (daemon). `serve`/`stop` quedan como alias ocultos.
    server = _add_sub(subparsers, "server", parents)
    server.add_argument("--foreground", action="store_true", help="ejecutar en primer plano (logs en la terminal)")
    server_sub = server.add_subparsers(
        dest="server_command", title="subcomandos", metavar="SUBCOMANDO", parser_class=_Parser
    )
    _add_sub(server_sub, "server status", parents, parser_name="status")
    _add_sub(server_sub, "server restart", parents, parser_name="restart")
    _add_sub(server_sub, "server shutdown", parents, parser_name="shutdown")
    _add_sub(subparsers, "serve", parents, hidden=True)
    _add_sub(subparsers, "stop", parents, hidden=True)
    logs = _add_sub(subparsers, "logs", parents)
    logs.add_argument("--follow", action="store_true", help="seguir el log en tiempo real")
    logs.add_argument("--lines", type=int, default=50, metavar="N", help="numero de lineas (por defecto 50)")

    # -- envios ------------------------------------------------------------
    send = _add_sub(subparsers, "send", parents)
    send.add_argument("text", nargs="?", help="texto del mensaje (opcional si envias archivos)")
    send.add_argument(
        "--text-file",
        metavar="ARCHIVO",
        help="lee el texto del mensaje de un archivo UTF-8 (util para multilinea)",
    )
    send.add_argument("--file", action="append", default=[], metavar="P", help="archivo a enviar (repetible; tipo autodetectado)")
    send.add_argument("--photo", action="append", default=[], metavar="P", help="foto (repetible)")
    send.add_argument("--video", action="append", default=[], metavar="P", help="video (repetible)")
    send.add_argument("--audio", action="append", default=[], metavar="P", help="audio (repetible)")
    send.add_argument("--document", action="append", default=[], metavar="P", help="documento (repetible)")
    send.add_argument("--caption", metavar="C", help="pie de foto del primer archivo")
    send.add_argument("--format", choices=["html", "markdown", "plain"], default="plain", help="formato del texto (por defecto plain)")
    send.add_argument("--silent", action="store_true", help="enviar sin notificacion push")
    send.add_argument("--reply-to", type=int, metavar="ID", help="responder a un mensaje")

    # -- capturas y variables de archivos ---------------------------------
    screenshot = _add_sub(subparsers, "screenshot", parents)
    screenshot.add_argument(
        "--display", metavar="MONITOR", default="primary",
        help="primary (defecto), all (escritorio virtual), indice 0..N o nombre",
    )
    screenshot.add_argument("--offset", metavar="x,y", help="origen relativo al monitor")
    screenshot.add_argument("--size", metavar="x,y", help="ancho,alto en pixeles")
    screenshot.add_argument(
        "--output", metavar="ARCHIVO",
        help="nombre bajo $captures (.png/.bmp/.jpg; .png por defecto)",
    )

    display = _add_sub(subparsers, "display", parents)
    display_sub = display.add_subparsers(
        dest="display_command", title="subcomandos", metavar="SUBCOMANDO", parser_class=_Parser
    )
    _add_sub(display_sub, "display list", parents, parser_name="list")

    # -- preguntas ---------------------------------------------------------
    ask = _add_sub(subparsers, "ask", parents)
    ask.add_argument(
        "text",
        nargs="?",
        action=_AskTextAction,
        metavar="TEXTO",
        help="texto de la pregunta (la primera; usa --next para encadenar mas)",
    )
    ask.add_argument(
        "--text-file",
        action=_AskTextFileAction,
        dest="ask_text_file",
        metavar="ARCHIVO",
        help="lee el texto de la primera pregunta de un archivo UTF-8 (multilinea)",
    )
    ask.add_argument(
        "--option",
        action=_AskOptionAction,
        dest="ask_option",
        metavar="VAL[,ETIQUETA]",
        help="opcion del boton de la pregunta actual (repetible)",
    )
    ask.add_argument(
        "--options",
        action=_AskOptionsAction,
        dest="ask_options",
        metavar="a,b,c",
        help="lista de opciones de la pregunta actual separadas por comas",
    )
    ask.add_argument(
        "--next",
        action=_AskNextAction,
        dest="ask_next",
        metavar="TEXTO",
        help="encadena otra pregunta; las flags siguientes aplican a ella",
    )
    ask.add_argument(
        "--free-text",
        action=_AskFlagAction,
        field="allow_free_text",
        value=True,
        dest="ask_free_text",
        help="permitir respuesta escrita (ya es el comportamiento por defecto)",
    )
    ask.add_argument(
        "--no-free-text",
        action=_AskFlagAction,
        field="allow_free_text",
        value=False,
        dest="ask_no_free_text",
        help="solo permitir responder con las opciones",
    )
    ask.add_argument(
        "--multi",
        action=_AskFlagAction,
        field="multi",
        value=True,
        dest="ask_multi",
        help="permitir elegir varias opciones (boton Listo)",
    )
    ask.add_argument(
        "--timeout",
        action=_AskTimeoutAction,
        dest="ask_timeout",
        type=float,
        metavar="S",
        help=f"timeout de la pregunta actual (por defecto {int(DEFAULT_ASK_TIMEOUT)} s)",
    )
    ask.add_argument(
        "--header",
        action=_AskHeaderAction,
        dest="ask_header",
        metavar="T",
        help="texto de cabecera de la pregunta actual",
    )
    ask.add_argument(
        "--no-cancel",
        action="store_true",
        help="no mostrar el boton Cancelar en ninguna pregunta",
    )
    ask.add_argument(
        "--total-timeout",
        type=float,
        metavar="S",
        help="timeout maximo de toda la cadena de preguntas",
    )
    ask.add_argument("--no-wait", action="store_true", help="no esperar: imprime request_id y sale")

    wait = _add_sub(subparsers, "wait", parents)
    wait.add_argument("rid", metavar="RID", help="request_id de la pregunta")
    wait.add_argument("--timeout", type=float, metavar="S", help="segundos maximos de espera")

    cancel = _add_sub(subparsers, "cancel", parents)
    cancel.add_argument("rid", metavar="RID", help="request_id a cancelar")

    _add_sub(subparsers, "pending", parents)

    # -- interaccion -------------------------------------------------------
    menu = _add_sub(subparsers, "menu", parents)
    menu_source = menu.add_mutually_exclusive_group(required=False)
    menu_source.add_argument("--file", metavar="SPEC", help="spec JSON/YAML del menu")
    menu_source.add_argument("--inline", metavar="JSON", help="spec del menu en JSON inline")
    menu.add_argument("--start", metavar="NODO", help="nodo inicial (por defecto el del spec)")
    menu.add_argument("--timeout", type=float, metavar="S", help=f"segundos de espera (por defecto {int(DEFAULT_MENU_TIMEOUT)})")

    form = _add_sub(subparsers, "form", parents)
    form_source = form.add_mutually_exclusive_group(required=False)
    form_source.add_argument("--file", metavar="SPEC", help="spec JSON/YAML del formulario")
    form_source.add_argument("--inline", metavar="JSON", help="spec del formulario en JSON inline")
    form.add_argument("--timeout", type=float, metavar="S", help=f"segundos de espera (por defecto {int(DEFAULT_FORM_TIMEOUT)})")

    # -- formularios web desplegados por la mini app -----------------------
    webform = _add_sub(subparsers, "webform", parents)
    webform.add_argument(
        "--id",
        dest="form_id",
        metavar="ID",
        help="id del formulario; si ya existe lo reutiliza y lo reabre si hace falta",
    )
    webform.add_argument(
        "--json-input",
        metavar="JSON|ARCHIVO",
        help="definición del formulario: JSON inline, ruta de archivo o '-' (stdin)",
    )
    webform.add_argument("--name", metavar="NOMBRE", help="nombre lógico del formulario")
    webform.add_argument("--title", metavar="TITULO", help="título visible")
    webform.add_argument("--description", metavar="TEXTO", help="descripción markdown")
    webform.add_argument(
        "--description-file",
        metavar="ARCHIVO",
        help="lee la descripción markdown de un archivo UTF-8",
    )
    webform.add_argument(
        "--uses",
        type=int,
        metavar="N",
        help="usos permitidos (por defecto 1; 0 = ilimitados)",
    )
    webform.add_argument(
        "--field",
        action="append",
        default=[],
        metavar="JSON|id:type:label",
        help="campo del formulario (objeto JSON o atajo id:type:label; repetible)",
    )
    webform.add_argument(
        "--text",
        dest="blocks_text",
        action="append",
        default=[],
        metavar="TEXTO",
        help="bloque de texto plano adjunto al formulario (repetible)",
    )
    webform.add_argument(
        "--markdown",
        action="append",
        default=[],
        metavar="TEXTO",
        help="bloque markdown adjunto al formulario (repetible)",
    )
    webform.add_argument(
        "--legend",
        action="append",
        default=[],
        metavar="TEXTO",
        help="leyenda o nota adjunta al formulario (repetible)",
    )
    webform.add_argument(
        "--image",
        action="append",
        default=[],
        metavar="ARCHIVO",
        help="adjunta una imagen al formulario (repetible)",
    )
    webform.add_argument(
        "--audio",
        action="append",
        default=[],
        metavar="ARCHIVO",
        help="adjunta un audio al formulario (repetible)",
    )
    webform.add_argument(
        "--asset",
        action="append",
        default=[],
        metavar="ARCHIVO",
        help="archivo para referencias asset://NOMBRE del JSON (repetible)",
    )
    webform.add_argument(
        "--cancel",
        action="store_true",
        help="cancela el formulario existente indicado con --id",
    )

    notify = _add_sub(subparsers, "notify", parents)
    notify.add_argument("kind", choices=["done", "error", "info", "progress"], help="tipo de notificacion")
    notify.add_argument("text", help="cuerpo de la notificacion")
    notify.add_argument("--title", metavar="T", help="titulo (por defecto segun el tipo)")
    notify.add_argument("--details", action="append", default=[], metavar="K=V", help="detalle clave=valor (repetible)")
    notify.add_argument("--duration", type=float, metavar="S", help="duracion de la tarea en segundos")
    notify.add_argument("--file", metavar="P", help="archivo adjunto")

    # -- inbox / historial -------------------------------------------------
    inbox = _add_sub(subparsers, "inbox", parents)
    inbox_sub = inbox.add_subparsers(dest="inbox_command", title="subcomandos", metavar="SUBCOMANDO", parser_class=_Parser)
    inbox_list = _add_sub(inbox_sub, "inbox list", parents, parser_name="list")
    inbox_list.add_argument("--limit", type=int, default=20, metavar="N", help="maximo de entradas (por defecto 20)")
    inbox_list.add_argument(
        "--type",
        choices=["all", "messages", "files"],
        default="all",
        help="que listar: mensajes, archivos o todo (por defecto all)",
    )
    inbox_list.add_argument("--unread", action="store_true", help="solo mensajes sin leer")
    inbox_get = _add_sub(inbox_sub, "inbox get", parents, parser_name="get")
    inbox_get.add_argument("id", metavar="ID", help="id del mensaje o archivo en la bandeja")
    inbox_wait = _add_sub(inbox_sub, "inbox wait", parents, parser_name="wait")
    inbox_wait.add_argument(
        "--timeout",
        type=float,
        metavar="S",
        help=f"segundos de espera (por defecto {int(MESSAGE_WAIT_DEFAULT)}; maximo {int(MESSAGE_WAIT_MAX)})",
    )

    history = _add_sub(subparsers, "history", parents)
    history.add_argument("--limit", type=int, default=50, metavar="N", help="maximo de entradas (por defecto 50)")

    # -- configuracion -----------------------------------------------------
    config_cmd = _add_sub(subparsers, "config", parents)
    config_sub = config_cmd.add_subparsers(dest="config_command", title="subcomandos", metavar="SUBCOMANDO", parser_class=_Parser)
    _add_sub(config_sub, "config show", parents, parser_name="show")
    config_get = _add_sub(config_sub, "config get", parents, parser_name="get")
    config_get.add_argument("key", metavar="CLAVE", help="clave punteada (security.*, ui.*, actions.*, defaults.*, templates.*)")
    config_set = _add_sub(config_sub, "config set", parents, parser_name="set")
    config_set.add_argument("key", metavar="CLAVE", help="clave punteada")
    config_set.add_argument("value", metavar="VALOR", help="nuevo valor (JSON, true/false, numero o texto)")

    _add_sub(subparsers, "commands", parents)
    _add_sub(subparsers, "capabilities", parents)

    skill = _add_sub(subparsers, "skill", parents)
    skill_group = skill.add_mutually_exclusive_group()
    skill_group.add_argument("--print", dest="print_skill", action="store_true", help="imprimir el SKILL.md (por defecto)")
    skill_group.add_argument("--install", metavar="DIR", help="copiar el SKILL.md a DIR/SKILL.md")

    _add_sub(subparsers, "version", parents)

    return parser


# ---------------------------------------------------------------------------
# Capacidades (introspeccion del parser + metadatos)
# ---------------------------------------------------------------------------
def _type_name(action: argparse.Action) -> str:
    if isinstance(action, (argparse._StoreTrueAction, argparse._StoreFalseAction, argparse._StoreConstAction)):
        return "boolean"
    if isinstance(action, argparse._AppendAction):
        return "list"
    if isinstance(action, argparse._CountAction):
        return "integer"
    action_type = getattr(action, "type", None)
    if action_type is not None:
        name = getattr(action_type, "__name__", None)
        if name in ("int", "float", "str"):
            return name
        return str(name or "string")
    return "string"


def _describe_actions(parser: argparse.ArgumentParser) -> list[dict[str, Any]]:
    described: list[dict[str, Any]] = []
    for action in parser._actions:  # noqa: SLF001 - introspeccion deliberada
        if isinstance(action, (argparse._HelpAction, argparse._SubParsersAction)):
            continue
        entry: dict[str, Any] = {
            "flags": list(action.option_strings),
            "dest": action.dest,
            "required": bool(getattr(action, "required", False)),
            "positional": not action.option_strings,
            "type": _type_name(action),
            "repeatable": isinstance(action, (argparse._AppendAction, argparse._CountAction)),
            "help": (action.help or "").strip(),
        }
        if action.choices:
            entry["choices"] = [str(choice) for choice in action.choices]
        nargs = getattr(action, "nargs", None)
        if nargs not in (None, "?", 0):
            entry["nargs"] = nargs if isinstance(nargs, int) else str(nargs)
        if action.dest in _GLOBAL_DESTS:
            entry["global"] = True
        default = getattr(action, "default", None)
        if default is not argparse.SUPPRESS and default not in (None, False) and not isinstance(default, list):
            entry["default"] = default
        described.append(entry)
    return described


def _describe_subcommands(names: list[str]) -> list[dict[str, Any]]:
    """Describe subcomandos anidados (p. ej. ``set token`` / ``set api-base``)."""
    described: list[dict[str, Any]] = []
    for name in names:
        parser = _REGISTRY.get(name)
        if parser is None:
            continue
        meta = _META.get(name, {})
        short = name.split(" ", 1)[-1]
        described.append(
            {
                "command": name,
                "name": f"{APP_NAME} {name}",
                "subcommand": short,
                "summary": meta.get("summary") or (parser.description or ""),
                "usage": meta.get("usage") or parser.format_usage().removeprefix("usage: ").strip(),
                "options": [
                    option
                    for option in _describe_actions(parser)
                    if not option.get("global")
                ],
                "examples": list(meta.get("examples") or []),
                "json_output": dict(meta.get("json_output") or {}),
            }
        )
    return described


def _capabilities_payload() -> dict[str, Any]:
    global_options = _describe_actions(_COMMON_PARSER or _common_parent())
    commands: list[dict[str, Any]] = []
    for name in _LEAF_ORDER:
        parser = _REGISTRY.get(name)
        if parser is None:
            continue
        meta = _META.get(name, {})
        entry: dict[str, Any] = {
            "name": f"{APP_NAME} {name}",
            "command": name,
            "summary": meta.get("summary") or (parser.description or ""),
            "usage": meta.get("usage") or parser.format_usage().removeprefix("usage: ").strip(),
            # Las opciones globales se documentan una sola vez en
            # ``global_options``; repetirlas en cada comando infla el JSON.
            "options": [
                option
                for option in _describe_actions(parser)
                if not option.get("global")
            ],
            "examples": list(meta.get("examples") or []),
            "json_output": dict(meta.get("json_output") or {}),
        }
        if name == "set":
            entry["subcommands"] = _describe_subcommands(["set token", "set api-base"])
        elif name == "server":
            entry["subcommands"] = _describe_subcommands(
                ["server status", "server restart", "server shutdown"]
            )
        if name == "probe":
            entry["subcommands"] = _describe_subcommands(["probe token", "probe session"])
        if name == "display":
            entry["subcommands"] = _describe_subcommands(["display list"])
        commands.append(entry)
    exit_codes = [
        {"code": code, "name": name, "description": _EXIT_DESCRIPTIONS.get(code, "")}
        for code, name in sorted(EXIT_CODES.items())
    ]
    command_names = [entry["command"] for entry in commands]
    return {
        "ok": True,
        "name": APP_NAME,
        "version": VERSION,
        "description": _DESCRIPTION,
        "command_names": command_names,
        "count": len(commands),
        "json": {
            "enabled_by": ["--json", f"{ENV_JSON}=1"],
            "stdout": "SOLO el objeto JSON de resultado",
            "stderr": "mensajes humanos y progreso",
            "error_shape": {"ok": False, "error": {"code": "string", "message": "string"}},
        },
        "global_options": global_options,
        "commands": commands,
        "exit_codes": exit_codes,
        "exit_code_map": {str(code): name for code, name in sorted(EXIT_CODES.items())},
        "env": dict(_ENV_DOCS),
        "notes": [
            "Todos los comandos aceptan --json y las opciones globales.",
            "En modo JSON el progreso y los mensajes legibles van a stderr.",
            "Nunca se imprime el token; doctor lo muestra redactado.",
            "Con TGC_HOME se aisla el directorio de datos (util en tests).",
            "El servidor local (daemon) se arranca solo con cualquier comando; "
            "`tgc server` lo arranca/consulta, `tgc server restart` lo reinicia sin "
            "perder la cola y `tgc server shutdown` lo apaga.",
            "Los mensajes del owner (texto, respuestas y adjuntos) quedan en una cola "
            "local; el agente los recibe con `tgc inbox list`, `tgc inbox get ID` o "
            "`tgc inbox wait`.",
            "La mini app es un paso 3 opcional: `tgc setup-app --https` obtiene "
            "un certificado Let's Encrypt (HTTP-01, puerto 80), genera enlace + "
            "código de 4 dígitos y `tgc webform` despliega formularios HTML en "
            "/form/<id>; consultá `tgc status --json` → `app`.",
            "Agentes: si es la primera vez que usas tgc o antes de asumir que no esta "
            "configurado, ejecuta `tgc status --json`. Las credenciales viven en "
            "~/.tgc (key.token + secrets.json), no en variables de entorno: la "
            "ausencia de TGC_* no significa que tgc no funcione; mira linked/logged_in.",
        ],
    }


# ---------------------------------------------------------------------------
# Comandos: informacion
# ---------------------------------------------------------------------------
def _cmd_version(ctx: _Ctx, args: argparse.Namespace) -> int:
    home = _best_effort_home(getattr(args, "home", None))
    payload = {
        "ok": True,
        "version": VERSION,
        "python": platform.python_version(),
        "platform": sys.platform,
        "home": home,
    }

    def human() -> None:
        _out_line(f"{_paint(ctx, APP_NAME, 'bold')} {VERSION}")
        _out_line(f"Python {payload['python']} ({payload['platform']})")
        _out_line(f"Home: {home}")

    _emit(ctx, payload, human)
    return EXIT_OK


def _cmd_capabilities(ctx: _Ctx, args: argparse.Namespace) -> int:
    build_parser()  # refresca el registro de parsers
    payload = _capabilities_payload()

    def human() -> None:
        _out_line(f"{_paint(ctx, APP_NAME, 'bold')} {VERSION} — capacidades")
        _out_line("")
        _out_line(_paint(ctx, "Opciones globales:", "bold"))
        for option in payload["global_options"]:
            flags = ", ".join(option["flags"]) or option["dest"]
            _out_line(f"  {flags:<22} {option['help']}")
        _out_line("")
        _out_line(_paint(ctx, "Comandos:", "bold"))
        for command in payload["commands"]:
            _out_line(f"  {command['command']:<15} {command['summary']}")
        _out_line("")
        _out_line(_paint(ctx, "Codigos de salida:", "bold"))
        for item in payload["exit_codes"]:
            _out_line(f"  {item['code']} {item['name']:<10} {item['description']}")
        _out_line("")
        _out_line("JSON completo para agentes: tgc capabilities --json")

    _emit(ctx, payload, human)
    return EXIT_OK


def _skill_resource() -> Any:
    try:
        base = importlib.resources.files("telegram_cli")
        return base.joinpath("skill", "SKILL.md")
    except Exception:
        return None


def _skill_path() -> Path:
    resource = _skill_resource()
    if resource is not None:
        try:
            path = Path(str(resource))
            if path.is_file():
                return path
        except Exception:
            pass
    return Path(__file__).resolve().parent / "skill" / "SKILL.md"


def _read_skill_md() -> str:
    resource = _skill_resource()
    if resource is not None:
        try:
            if resource.is_file():
                return str(resource.read_text(encoding="utf-8"))
        except Exception:
            pass
    path = _skill_path()
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CliError(
            "skill",
            f"No se encontro el SKILL.md empaquetado ({path}): {exc}",
            EXIT_ERROR,
        ) from exc


def _cmd_skill(ctx: _Ctx, args: argparse.Namespace) -> int:
    content = _read_skill_md()
    install_dir = getattr(args, "install", None)
    if install_dir:
        directory = Path(str(install_dir)).expanduser()
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise CliError("skill", f"No se pudo crear el directorio {directory}: {exc}", EXIT_ERROR) from exc
        destination = directory / "SKILL.md"
        try:
            destination.write_text(content, encoding="utf-8")
        except OSError as exc:
            raise CliError("skill", f"No se pudo escribir {destination}: {exc}", EXIT_ERROR) from exc
        payload = {
            "ok": True,
            "installed": True,
            "path": str(destination),
            "bytes": len(content.encode("utf-8")),
        }
        _emit(ctx, payload, f"Skill instalada en: {destination}")
        return EXIT_OK

    payload = {
        "ok": True,
        "installed": False,
        "path": str(_skill_path()),
        "content": content,
    }
    if ctx.json_mode:
        _write_json(payload)
    else:
        _write(sys.stdout, content if content.endswith("\n") else content + "\n")
    return EXIT_OK


# ---------------------------------------------------------------------------
# Comandos: vinculacion
# ---------------------------------------------------------------------------
class _Countdown(threading.Thread):
    """Cuenta atras discreta en stderr mientras se espera al owner."""

    def __init__(self, ctx: _Ctx, total: float | None) -> None:
        super().__init__(name="tgc-countdown", daemon=True)
        self._ctx = ctx
        self._total = max(1, int(total)) if total else None
        self._stop_event = threading.Event()
        self._tgc_started = False
        self._tty = False

    def start(self) -> None:  # type: ignore[override]
        if self._tgc_started:
            return
        self._tgc_started = True
        try:
            self._tty = bool(sys.stderr.isatty())
        except Exception:
            self._tty = False
        if not self._tty:
            _err_line(f"Esperando confirmacion del owner (hasta {self._total or int(DEFAULT_LINK_TIMEOUT)} s)...")
            return
        super().start()

    def run(self) -> None:
        started = time.monotonic()
        total = self._total or int(DEFAULT_LINK_TIMEOUT)
        while not self._stop_event.wait(1.0):
            left = max(0, int(total - (time.monotonic() - started)))
            _write(sys.stderr, f"\r  ⏳ Esperando confirmacion... {left:3d} s ")
            if left <= 0:
                break
        _write(sys.stderr, "\r" + " " * 48 + "\r")

    def stop(self) -> None:
        if not self._tgc_started:
            return
        self._stop_event.set()
        if self._tty and self.is_alive():
            self.join(timeout=1.5)


def _merge_pairing_capture(result: Any, captured: Mapping[str, Any]) -> Any:
    """Completa el LinkResult final con datos del provisional si faltan.

    El linker consume el codigo al vincular y puede devolver el resultado final
    con ``pairing_code=None``; el contrato del CLI (§12) pide incluir el codigo
    usado en el JSON (ya consumido: un solo uso). Solo rellenamos huecos.
    """
    for key, value in captured.items():
        if value in (None, "", [], {}):
            continue
        if getattr(result, key, None) in (None, "", [], {}):
            try:
                setattr(result, key, value)
            except Exception:
                pass
    return result


def _link_timeout(ctx: _Ctx, args: argparse.Namespace) -> float:
    if getattr(args, "timeout", None) is not None:
        value = float(args.timeout)
        if value <= 0:
            raise UsageError("--timeout debe ser mayor que 0.")
        return value
    try:
        return float(ctx.settings.default("link_timeout", DEFAULT_LINK_TIMEOUT))
    except Exception:
        return float(DEFAULT_LINK_TIMEOUT)


def _render_qr_ascii(text: str) -> str | None:
    qr = _optional_module("qr")
    if qr is None:
        return None
    try:
        code = qr.encode(text)
        try:
            charset = qr.pick_charset(sys.stderr)
        except Exception:
            charset = "ascii"
        return str(qr.render_ascii(code, charset=charset))
    except Exception:
        return None


def _show_link_instructions(
    ctx: _Ctx,
    result: Any,
    timeout: float | None,
    *,
    render_qr: bool = True,
) -> None:
    """Instrucciones humanas de vinculacion SIEMPRE a stderr (nunca stdout).

    Se puede llamar varias veces durante el flujo (el metodo QR avisa primero con
    la URL de la pagina y despues con el deep link); cada llamada imprime solo lo
    que aun no se ha mostrado.
    """
    shown = ctx._link_shown
    try:
        payload = _obj_dict(result)
        link = payload.get("link") if isinstance(payload.get("link"), Mapping) else {}
        bot = payload.get("bot_username") or link.get("bot_username")
        code = payload.get("pairing_code")
        deep = payload.get("deep_link")
        if not deep and bot and code:
            deep = f"https://t.me/{bot}?start={code}"
        url = payload.get("url")
        message = payload.get("message")

        lines: list[str] = []
        if not shown.get("header"):
            lines.append("")
            lines.append(_paint(ctx, "─" * 62, "dim", stream=sys.stderr))
            lines.append(_paint(ctx, "Vincula tu cuenta de Telegram (solo una vez)", "bold", stream=sys.stderr))
            if bot:
                lines.append(f"  Bot: @{bot}")
            shown["header"] = True
        if url and not shown.get("url"):
            lines.append("  • Abre esta URL en el navegador del movil (misma WiFi) y pega ahi el token:")
            lines.append(f"     {url}")
            lines.append("     El token se transfiere cifrado; nunca se muestra en pantalla.")
            shown["url"] = True
        if deep and not shown.get("deep"):
            lines.append("  • O abre este enlace en el movil y pulsa Start:")
            lines.append(f"     {deep}")
            shown["deep"] = True
        if code and not shown.get("code"):
            lines.append("  • O envia al bot este mensaje:")
            lines.append(f"     /start {code}")
            lines.append("")
            # Formato EXACTO que parsean los tests y documenta la skill.
            lines.append(f"Código de vinculación: {code}")
            shown["code"] = True
        if code and timeout and not shown.get("ttl"):
            lines.append(_paint(ctx, f"  Caduca en {int(timeout)} s y es de un solo uso.", "dim", stream=sys.stderr))
            shown["ttl"] = True
        if message and not shown.get("message"):
            lines.append(_paint(ctx, f"  {message}", "dim", stream=sys.stderr))
            shown["message"] = True
        if lines:
            _write(sys.stderr, "\n".join(lines) + "\n")

        if render_qr and deep and not shown.get("qr"):
            shown["qr"] = True
            qr_ascii = payload.get("qr_ascii") or getattr(result, "qr_ascii", None)
            if not qr_ascii:
                qr_ascii = _render_qr_ascii(str(deep))
                try:
                    setattr(result, "qr_ascii", qr_ascii)
                except Exception:
                    pass
            if qr_ascii:
                _write(sys.stderr, str(qr_ascii).rstrip("\n") + "\n")
            else:
                qr_png = payload.get("qr_png") or getattr(result, "qr_png", None)
                if qr_png:
                    _err_line(f"QR en imagen: {qr_png}")
                else:
                    _err_line("Aviso: no se pudo dibujar el QR; usa el enlace o el codigo de arriba.")
    except Exception as exc:  # nunca romper la vinculacion por un fallo de impresion
        try:
            fallback_code = _obj_dict(result).get("pairing_code")
            if fallback_code and not shown.get("code"):
                shown["code"] = True
                _err_line(f"Código de vinculación: {fallback_code}")
        except Exception:
            pass
        _err_line(f"Aviso: no se pudieron mostrar todas las instrucciones ({_redact(exc)}).")


def _paths_info(ctx: _Ctx) -> dict[str, str]:
    """Rutas de credenciales v1.1 (home, key.token, secrets.json)."""
    paths = ctx.paths
    root = Path(paths.root)
    token_file = Path(getattr(paths, "token_file", None) or (root / "key.token"))
    secrets_file = Path(getattr(paths, "secrets_file", None) or (root / "secrets.json"))
    return {
        "home": str(root),
        "token_file": str(token_file),
        "secrets_file": str(secrets_file),
    }


def _session_summary(ctx: _Ctx) -> dict[str, Any]:
    """Resumen tolerante de la sesion (secrets.json) via config.session_summary."""
    config = _optional_module("config")
    fn = getattr(config, "session_summary", None) if config is not None else None
    if not callable(fn):
        return {}
    try:
        data = fn(ctx.paths)
    except Exception:
        return {}
    return dict(data) if isinstance(data, Mapping) else {}


def _load_saved_token(ctx: _Ctx) -> str | None:
    """Token guardado en key.token (descifrado si hace falta), o None."""
    config = _optional_module("config")
    fn = getattr(config, "load_token", None) if config is not None else None
    if not callable(fn):
        return None
    try:
        token = fn(ctx.paths)
    except Exception:
        return None
    text = str(token).strip() if token else ""
    return text or None


def _validate_api_base(url: Any) -> str:
    from urllib.parse import urlparse

    text = str(url or "").strip()
    if not text:
        raise UsageError("Falta la URL de la Bot API.")
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise UsageError(f"URL de Bot API invalida: {text!r} (debe ser http(s)://host[:puerto])")
    return text


def _save_api_base(ctx: _Ctx, url: Any) -> dict[str, Any]:
    """Guarda api_base en secrets.json sin tocar token ni sesion."""
    value = _validate_api_base(url)
    config = _require_module("config")
    load = getattr(config, "load_secrets", None)
    save = getattr(config, "save_secrets", None)
    if not callable(load) or not callable(save):
        raise CliError(
            "internal",
            "config no soporta secrets.json (actualiza telegram-cli a v1.1).",
            EXIT_ERROR,
        )
    paths = ctx.paths
    try:
        data = dict(load(paths) or {})
        data["version"] = data.get("version", 1)
        data["api_base"] = value
        save(paths, data)
    except Exception as exc:
        raise CliError("config", f"No se pudo guardar la API base: {_redact(exc)}", EXIT_ERROR) from exc
    return {"api_base": value, "secrets_file": _paths_info(ctx)["secrets_file"]}


def _patch_session_method(ctx: _Ctx, method: str) -> None:
    """Compat v1.0: refleja el metodo pedido en la sesion guardada."""
    config = _optional_module("config")
    load = getattr(config, "load_secrets", None) if config is not None else None
    save = getattr(config, "save_secrets", None) if config is not None else None
    if not callable(load) or not callable(save):
        return
    try:
        paths = ctx.paths
        data = dict(load(paths) or {})
        session = data.get("session")
        if not isinstance(session, Mapping):
            return
        if session.get("method") == method:
            return
        updated = dict(session)
        updated["method"] = method
        data["session"] = updated
        save(paths, data)
    except Exception:
        return


def _stdin_has_console() -> bool:
    """``True`` solo si stdin es una consola interactiva de verdad.

    En Windows, ``subprocess.DEVNULL`` (NUL) tambien devuelve ``isatty()==True``
    porque es un dispositivo de caracteres; ``getpass`` usaria ``msvcrt.getwch``
    y se quedaria bloqueado esperando una tecla. Comprobamos el modo de consola
    con ``GetConsoleMode`` para no colgarnos nunca sin TTY real.
    """
    try:
        if sys.stdin is None or not sys.stdin.isatty():
            return False
    except Exception:
        return False
    if os.name != "nt":
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.GetStdHandle(-10)  # STD_INPUT_HANDLE
        mode = ctypes.c_uint()
        return bool(kernel32.GetConsoleMode(handle, ctypes.byref(mode)))
    except Exception:
        # Sin ctypes (raro en Windows) no arriesgamos un bloqueo: asumimos que
        # hay consola solo si isatty lo dijo, y getpass podria colgar; por eso
        # preferimos devolver False y pedir --token/TGC_BOT_TOKEN.
        return False


def _prompt_token(ctx: _Ctx, prompt: str = "Token del bot (@BotFather), no se mostrara: ") -> str:
    if not _stdin_has_console():
        raise UsageError(
            "Falta el token: usa --token TOKEN o TGC_BOT_TOKEN (no hay TTY para "
            "pedirlo de forma oculta)."
        )
    try:
        token = getpass.getpass(prompt).strip()
    except (EOFError, KeyboardInterrupt) as exc:
        raise CliError("cancelled", "Entrada del token cancelada.", EXIT_ERROR) from exc
    if not token:
        raise UsageError("El token esta vacio.")
    return token


def _call_linker(linker: Any, method_name: str, *args: Any, **kwargs: Any) -> Any:
    """Invoca un metodo del linker filtrando kwargs no soportados (compat)."""
    fn = getattr(linker, method_name, None)
    if not callable(fn):
        raise CliError(
            "internal",
            f"El linker no implementa `{method_name}` (actualiza telegram-cli a v1.1).",
            EXIT_ERROR,
        )
    params = _param_names(linker, method_name)
    if params is None:
        return fn(*args, **kwargs)
    accepted = {key: value for key, value in kwargs.items() if key in params}
    return fn(*args, **accepted)


def _linker_auth(ctx: _Ctx, *required: str) -> Any:
    linker = _new_linker(ctx)
    missing = [name for name in required if not callable(getattr(linker, name, None))]
    if missing:
        raise CliError(
            "internal",
            "El linker no soporta la autenticacion en dos pasos "
            f"(faltan: {', '.join(missing)}); actualiza telegram-cli a v1.1.",
            EXIT_ERROR,
        )
    return linker


def _perform_login(
    ctx: _Ctx,
    *,
    method: str,
    token: str | None,
    force: bool,
    timeout: float,
    render_qr: bool,
    api_base: str | None = None,
) -> Any:
    """Ejecuta Linker.login con instrucciones incrementales en stderr."""
    linker = _linker_auth(ctx, "login")
    countdown = _Countdown(ctx, timeout)
    captured: dict[str, Any] = {}

    def on_pairing(provisional: Any) -> None:
        info = _obj_dict(provisional)
        for key in ("pairing_code", "deep_link", "qr_ascii", "qr_png", "url", "bot_username"):
            if info.get(key):
                captured.setdefault(key, info[key])
        _show_link_instructions(ctx, provisional, timeout, render_qr=render_qr)
        countdown.start()

    kwargs: dict[str, Any] = {
        "token": token,
        "method": method,
        "force": bool(force),
        "timeout": timeout,
        "render_qr": bool(render_qr),
        "on_pairing": on_pairing,
    }
    if api_base:
        kwargs["api_base"] = api_base
    try:
        try:
            result = _call_linker(linker, "login", **kwargs)
        except TypeError as exc:
            text = str(exc)
            if "on_pairing" not in text and "unexpected keyword" not in text:
                raise
            ctx.progress("Aviso: linker sin soporte de on_pairing; instrucciones al terminar.")
            kwargs.pop("on_pairing", None)
            result = _call_linker(linker, "login", **kwargs)
            _show_link_instructions(ctx, result, timeout, render_qr=render_qr)
    finally:
        countdown.stop()
    _merge_pairing_capture(result, captured)
    return result


def _finish_auth(
    ctx: _Ctx,
    result: Any,
    *,
    kind: str,
    method_override: str | None = None,
) -> int:
    """Emite el resultado de login/link (JSON estable + humano en español)."""
    if method_override:
        try:
            setattr(result, "method", method_override)
        except Exception:
            pass
        link_obj = getattr(result, "link", None)
        if link_obj is not None:
            try:
                setattr(link_obj, "link_method", method_override)
            except Exception:
                pass
        if kind == "link" and method_override in ("token", "code"):
            _patch_session_method(ctx, method_override)

    payload = _link_payload(result)
    info = _paths_info(ctx)
    session = _session_summary(ctx)
    if payload.get("logged_in") is None:
        payload["logged_in"] = bool(session.get("logged_in", True))
    if not payload.get("token_file"):
        payload["token_file"] = info["token_file"]
    if not payload.get("secrets_file"):
        payload["secrets_file"] = info["secrets_file"]
    if not payload.get("session"):
        payload["session"] = session or None
    if method_override:
        payload["method"] = method_override

    bot_info = (session.get("bot") or {}) if isinstance(session.get("bot"), Mapping) else {}

    def human() -> None:
        bot = payload.get("bot_username") or bot_info.get("username") or "bot"
        if kind == "link":
            _out_line(f"{_paint(ctx, '✅', 'green')} Vinculacion completada con @{bot}")
        else:
            _out_line(f"{_paint(ctx, '✅', 'green')} Sesion iniciada con @{bot}")
        owner = payload.get("owner") or {}
        if isinstance(owner, Mapping) and owner:
            who = f"@{owner.get('username')}" if owner.get("username") else str(owner.get("user_id") or "?")
            _out_line(f"  Owner: {who}")
        _out_line(f"  Metodo: {payload.get('method') or 'code'}")
        _out_line(f"  Token: {info['token_file']}")
        _out_line(f"  Sesion: {info['secrets_file']}")

    _emit(ctx, payload, human)
    for warning in payload.get("warnings") or []:
        if warning:
            ctx.progress(f"Aviso: {warning}")
    return EXIT_OK


def _cmd_set(ctx: _Ctx, args: argparse.Namespace) -> int:
    subcommand = getattr(args, "set_command", None)
    if subcommand == "token":
        return _cmd_set_token(ctx, args)
    if subcommand == "api-base":
        return _cmd_set_api_base(ctx, args)
    raise UsageError("`tgc set` requiere un subcomando: token o api-base.")


def _cmd_set_token(ctx: _Ctx, args: argparse.Namespace) -> int:
    linker = _linker_auth(ctx, "set_token")
    token = (getattr(args, "token", None) or os.environ.get("TGC_BOT_TOKEN") or "").strip()
    if not token:
        token = _prompt_token(ctx)
    if getattr(args, "encrypt", False):
        encrypt: bool | None = True
    elif getattr(args, "no_encrypt", False):
        encrypt = False
    else:
        encrypt = None
    api_base = getattr(args, "api_base", None) or None
    result = _call_linker(
        linker,
        "set_token",
        token,
        encrypt=encrypt,
        api_base=api_base,
        verify=not bool(getattr(args, "no_verify", False)),
    )
    result = dict(result or {})
    info = _paths_info(ctx)
    payload = {
        "ok": True,
        "bot": result.get("bot") or {},
        "token_file": result.get("token_file") or info["token_file"],
        "encrypted": bool(result.get("encrypted")),
        "fingerprint": result.get("fingerprint"),
        "warnings": list(result.get("warnings") or []),
    }
    bot = payload["bot"] if isinstance(payload["bot"], Mapping) else {}

    def human() -> None:
        _out_line(f"{_paint(ctx, '✅', 'green')} Token guardado en {payload['token_file']}")
        if bot:
            name = bot.get("name") or ""
            extra = f" ({name})" if name else ""
            _out_line(f"  Bot: @{bot.get('username') or '?'}{extra} · id {bot.get('id') or '?'}")
        mode = "cifrado AES-256-GCM" if payload["encrypted"] else "texto plano 0600"
        _out_line(f"  Modo: {mode}")
        if payload.get("fingerprint"):
            _out_line(f"  Fingerprint: {payload['fingerprint']}")
        _out_line(f"  Siguiente paso: {_paint(ctx, 'tgc login', 'bold')} (vincula tu cuenta)")

    _emit(ctx, payload, human)
    for warning in payload.get("warnings") or []:
        if warning:
            ctx.progress(f"Aviso: {warning}")
    return EXIT_OK


def _cmd_set_api_base(ctx: _Ctx, args: argparse.Namespace) -> int:
    saved = _save_api_base(ctx, args.url)
    payload = {"ok": True, **saved}

    def human() -> None:
        _out_line(f"{_paint(ctx, '✅', 'green')} API base guardada: {payload['api_base']}")
        _out_line(f"  Archivo: {payload['secrets_file']}")
        _out_line("  Se aplica al reiniciar el daemon (`tgc stop` y el siguiente comando lo arranca).")

    _emit(ctx, payload, human)
    return EXIT_OK


def _cmd_login(ctx: _Ctx, args: argparse.Namespace) -> int:
    method_pos = getattr(args, "method_pos", None)
    method_flag = getattr(args, "method", None)
    if method_pos and method_flag and method_pos != method_flag:
        raise UsageError(f"Metodo contradictorio: posicional {method_pos!r} y --method {method_flag!r}.")
    method = method_flag or method_pos or "code"

    if method == "lan":
        if args.serve and args.join:
            raise UsageError("Usa solo uno de --serve o --join.")
        if not args.serve and not args.join:
            raise UsageError("`tgc login lan` requiere --serve o --join.")
        return _cmd_link_lan(ctx, args, "serve" if args.serve else "join", kind="login")
    if args.serve or args.join:
        raise UsageError("--serve y --join solo se usan con `tgc login lan`.")

    api_base = getattr(args, "api_base", None) or None
    if api_base:
        _save_api_base(ctx, api_base)
    token = (getattr(args, "token", None) or os.environ.get("TGC_BOT_TOKEN") or "").strip() or None
    if token is None and _load_saved_token(ctx) is None:
        raise CliError(
            "not_linked",
            "No hay token del bot guardado. Ejecuta `tgc set token` primero "
            "(o pasa --token / TGC_BOT_TOKEN).",
            EXIT_NOT_LINKED,
        )
    timeout = _link_timeout(ctx, args)
    result = _perform_login(
        ctx,
        method=method,
        token=token,
        force=bool(args.force),
        timeout=timeout,
        render_qr=not bool(args.no_qr),
        api_base=api_base,
    )
    return _finish_auth(ctx, result, kind="login")


def _cmd_logout(ctx: _Ctx, args: argparse.Namespace) -> int:
    linker = _linker_auth(ctx, "logout")
    delete_token = bool(getattr(args, "all", False))
    if not args.yes:
        suffix = "Tambien se borrara el token. " if delete_token else "El token se conserva. "
        if not _confirm(ctx, f"¿Cerrar la sesion? {suffix}[s/N] "):
            raise CliError("cancelled", "Operacion cancelada por el usuario.", EXIT_ERROR)
    result = dict(_call_linker(linker, "logout", delete_token=delete_token) or {})
    payload = {
        "ok": True,
        "logged_out": bool(result.get("logged_out")),
        "token_removed": bool(result.get("token_removed")),
        "backup": result.get("backup"),
    }
    info = _paths_info(ctx)

    def human() -> None:
        if payload["logged_out"]:
            _out_line(f"{_paint(ctx, '✅', 'green')} Sesion cerrada.")
        else:
            _out_line("No habia ninguna sesion activa.")
        if payload["token_removed"]:
            _out_line(f"  Token eliminado ({info['token_file']}).")
        else:
            _out_line(f"  El token se conserva en {info['token_file']} (usa --all para borrarlo).")
        if payload.get("backup"):
            _out_line(f"  Backup: {payload['backup']}")

    _emit(ctx, payload, human)
    return EXIT_OK


def _link_payload(result: Any) -> dict[str, Any]:
    payload = _obj_dict(result)
    payload.setdefault("ok", True)
    payload["ok"] = bool(payload.get("ok", True))
    link = payload.get("link")
    if isinstance(link, Mapping):
        owner = link.get("owner")
        if isinstance(owner, Mapping) and owner:
            payload.setdefault(
                "owner",
                {
                    "user_id": owner.get("user_id") or owner.get("id"),
                    "username": owner.get("username"),
                    "first_name": owner.get("first_name"),
                },
            )
        if not payload.get("bot_username"):
            payload["bot_username"] = link.get("bot_username")
        # Seguridad: `token_enc` es un blob interno (en modo plain-b64 decodifica
        # al token). Nunca debe salir en stdout/JSON.
        if "token_enc" in link:
            sanitized = dict(link)
            sanitized["token_enc"] = None
            payload["link"] = sanitized
    payload.setdefault("method", None)
    payload.setdefault("pairing_code", None)
    payload.setdefault("deep_link", None)
    payload.setdefault("warnings", [])
    return payload


def _cmd_link(ctx: _Ctx, args: argparse.Namespace) -> int:
    """Compat v1.0: atajo ``set token`` + ``login`` en un solo comando."""
    method_pos = getattr(args, "method_pos", None)
    method_flag = getattr(args, "method", None)
    if method_pos and method_flag and method_pos != method_flag:
        raise UsageError(f"Metodo contradictorio: posicional {method_pos!r} y --method {method_flag!r}.")
    method = method_flag or method_pos or "token"

    if method == "lan":
        if args.serve and args.join:
            raise UsageError("Usa solo uno de --serve o --join.")
        if not args.serve and not args.join:
            raise UsageError("`tgc link lan` requiere --serve o --join.")
        return _cmd_link_lan(ctx, args, "serve" if args.serve else "join")
    if args.serve or args.join:
        raise UsageError("--serve y --join solo se usan con `tgc link lan`.")

    linker = _linker_auth(ctx, "set_token", "login")
    token = (getattr(args, "token", None) or os.environ.get("TGC_BOT_TOKEN") or "").strip()
    explicit = bool(token)
    if not token:
        stored = _load_saved_token(ctx)
        if stored:
            token = stored
        else:
            token = _prompt_token(ctx)
            explicit = True
    api_base = getattr(args, "api_base", None) or None

    if explicit:
        # set token (valida getMe; si falla no se guarda) y luego login lee key.token
        _call_linker(
            linker,
            "set_token",
            token,
            encrypt=None,
            api_base=api_base,
            verify=True,
        )
    elif api_base:
        _save_api_base(ctx, api_base)

    login_method = "code" if method in ("token", "code") else method
    timeout = _link_timeout(ctx, args)
    render_qr = method != "code" and not bool(args.no_qr)
    try:
        result = _perform_login(
            ctx,
            method=login_method,
            token=None if explicit else token,
            force=bool(args.force),
            timeout=timeout,
            render_qr=render_qr,
            api_base=api_base,
        )
    except Exception as exc:
        if _is_link_error(exc, "already_linked"):
            # Compat v1.0: el mensaje menciona "vinculado".
            raise CliError(
                "already_linked",
                "ya hay un bot vinculado/una sesion iniciada; usa --force para volver a vincular.",
                EXIT_CONFLICT,
            ) from exc
        raise
    return _finish_auth(ctx, result, kind="link", method_override=method)


def _cmd_link_lan(ctx: _Ctx, args: argparse.Namespace, role: str, *, kind: str = "link") -> int:
    timeout = _link_timeout(ctx, args)
    linker = _new_linker(ctx)
    if role == "serve" and not args.yes and not _stdin_has_console():
        raise CliError(
            "denied",
            "Publicar la sesion por LAN requiere aprobacion explicita: usa --yes.",
            EXIT_DENIED,
        )
    result = _call_linker(
        linker,
        "link_lan",
        role=role,
        code=getattr(args, "code", None),
        peer=getattr(args, "peer", None),
        timeout=timeout,
        auto_approve=bool(args.yes),
    )
    payload = _link_payload(result)
    info = _paths_info(ctx)
    session = _session_summary(ctx)
    if payload.get("logged_in") is None:
        payload["logged_in"] = bool(session.get("logged_in", kind == "login" and role == "join"))
    if not payload.get("token_file"):
        payload["token_file"] = info["token_file"]
    if not payload.get("secrets_file"):
        payload["secrets_file"] = info["secrets_file"]
    if not payload.get("session"):
        payload["session"] = session or None
    if kind == "link":
        payload.setdefault("method", "lan")
    command = "link" if kind == "link" else "login"

    def human() -> None:
        if role == "serve":
            if kind == "link":
                _out_line(f"{_paint(ctx, '✅', 'green')} Link publicado para transferencia LAN.")
            else:
                _out_line(f"{_paint(ctx, '✅', 'green')} Sesion publicada para transferencia LAN.")
            code = payload.get("pairing_code")
            if code:
                _out_line(f"  Código de vinculación: {code}")
                _out_line(f"  En el otro equipo: tgc {command} lan --join --code {code}")
            else:
                _out_line(f"  En el otro equipo: tgc {command} lan --join --code <CODIGO>")
        else:
            if kind == "link":
                _out_line(f"{_paint(ctx, '✅', 'green')} Vinculacion recibida por LAN.")
            else:
                _out_line(f"{_paint(ctx, '✅', 'green')} Sesion recibida por LAN.")
            bot = payload.get("bot_username") or (payload.get("session") or {}).get("bot", {}).get("username")
            if bot:
                _out_line(f"  Bot: @{bot}")
            owner = payload.get("owner") or {}
            if isinstance(owner, Mapping) and owner.get("username"):
                _out_line(f"  Owner: @{owner['username']}")
        for warning in payload.get("warnings") or []:
            if warning:
                ctx.progress(f"Aviso: {warning}")

    _emit(ctx, payload, human)
    return EXIT_OK


def _confirm(ctx: _Ctx, prompt: str) -> bool:
    if not _stdin_has_console():
        ctx.progress("Sin TTY para confirmar: continuando (equivalente a --yes).")
        return True
    try:
        answer = input(prompt).strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    return answer in _TRUTHY


def _cmd_unlink(ctx: _Ctx, args: argparse.Namespace) -> int:
    """Compat v1.0: ``unlink`` = ``logout --all``; ``--keep-token`` = ``logout``."""
    linker = _linker_auth(ctx, "logout")
    keep_token = bool(args.keep_token)
    if not args.yes and not _confirm(
        ctx,
        "¿Cerrar la sesion y borrar el token? [s/N] " if not keep_token else "¿Cerrar la sesion? [s/N] ",
    ):
        raise CliError("cancelled", "Operacion cancelada por el usuario.", EXIT_ERROR)
    try:
        result = dict(_call_linker(linker, "logout", delete_token=not keep_token) or {})
    except Exception as exc:
        if _is_link_error(exc, "not_linked"):
            result = {"logged_out": False, "token_removed": False, "backup": None}
        else:
            raise
    logged_out = bool(result.get("logged_out"))
    token_removed = bool(result.get("token_removed"))
    unlinked = logged_out or token_removed
    payload = {
        "ok": True,
        "unlinked": unlinked,
        "kept_token": keep_token,
        "logged_out": logged_out,
        "token_removed": token_removed,
        "backup": result.get("backup"),
    }

    def human() -> None:
        if unlinked:
            _out_line(f"{_paint(ctx, '✅', 'green')} Vinculacion eliminada.")
            if keep_token:
                _out_line("  El token se conservo; solo se borro la sesion.")
            elif result.get("backup"):
                _out_line(f"  Backup: {result['backup']}")
        else:
            _out_line("No habia ninguna vinculacion que eliminar.")

    _emit(ctx, payload, human)
    return EXIT_OK


# ---------------------------------------------------------------------------
# Comandos: estado y daemon
# ---------------------------------------------------------------------------
def _cmd_status(ctx: _Ctx, args: argparse.Namespace) -> int:
    config = _require_module("config")
    transport = _require_module("transport")
    paths = ctx.paths
    link = config.load_link(paths)
    running = False
    status_data: dict[str, Any] | None = None
    info = None
    try:
        info = transport.daemon_info(paths)
        if info is not None:
            running = bool(transport.is_alive(paths))
    except Exception:
        running = False
    if running:
        try:
            data = _ipc_call(ctx, Op.STATUS, {}, timeout=5.0, retries=0)
            if isinstance(data, Mapping):
                status_data = dict(data)
        except Exception as exc:
            # El daemon sigue vivo aunque la op status falle: no lo damos por caido.
            ctx.progress(f"Aviso: no se pudo consultar el estado del daemon ({_redact(exc)}).")
    if status_data is None:
        status_data = _status_from_disk(link, paths)
    status_data["running"] = bool(running)
    status_data.setdefault("linked", bool(getattr(link, "is_linked", False)))
    session = _session_summary(ctx)
    logged_in = bool(session.get("logged_in", status_data.get("linked", getattr(link, "is_linked", False))))
    paths_info = _paths_info(ctx)
    app_info: dict[str, Any] | None = None
    if isinstance(status_data.get("app"), Mapping):
        app_info = dict(status_data["app"])
    else:
        miniapp = _optional_module("miniapp")
        if miniapp is not None:
            try:
                app_info = miniapp.summarize(paths, server_running=running)
            except Exception as exc:
                app_info = {
                    "configured": False,
                    "available": False,
                    "last_error": _redact(exc),
                }
    if app_info is None:
        app_info = {}
    payload = {
        "ok": True,
        "running": bool(running),
        "linked": bool(status_data.get("linked", getattr(link, "is_linked", False))),
        "logged_in": logged_in,
        "session": session or None,
        "app": app_info,
        "paths": paths_info,
        "daemon": status_data,
        "home": str(paths.root),
    }

    def human() -> None:
        if running:
            pid = payload["daemon"].get("pid")
            port = payload["daemon"].get("port")
            uptime = payload["daemon"].get("uptime")
            uptime_txt = f", uptime {_format_seconds(uptime)}" if uptime else ""
            _out_line(
                f"{_paint(ctx, '●', 'green')} Daemon: en ejecucion "
                f"(pid {pid}, puerto {port}{uptime_txt})"
            )
        else:
            _out_line(f"{_paint(ctx, '○', 'grey')} Daemon: sin daemon")
        if logged_in:
            bot = session.get("bot_username") or payload["daemon"].get("bot_username")
            bot = bot or (session.get("bot") or {}).get("username")
            owner = session.get("owner") or {}
            owner_name = owner.get("username") if isinstance(owner, Mapping) else None
            owner_name = owner_name or payload["daemon"].get("owner_username")
            detail = f"si — @{bot}" if bot else "si"
            if owner_name:
                detail += f" (owner @{owner_name})"
            method = session.get("method")
            if method:
                detail += f" · login: {method}"
            _out_line(f"  Logueado: {detail}")
        else:
            token_present = bool(session.get("token_present"))
            detail = "no"
            if token_present:
                detail += " (hay token guardado pero falta `tgc login`)"
            _out_line(f"  Logueado: {detail}")
        app = payload.get("app") or {}
        if app.get("available"):
            if app.get("server_running"):
                _out_line(f"  Mini app: disponible — {app.get('url')}")
            else:
                _out_line(
                    f"  Mini app: configurada — {app.get('url')} "
                    "(servidor web detenido; se inicia con `tgc server`)"
                )
        elif app.get("pending_verification"):
            _out_line(f"  Mini app: verificación pendiente — {app.get('url')}")
        elif app.get("configured") and app.get("server_running"):
            _out_line(
                f"  Mini app: pendiente de inicialización — {app.get('url')} "
                "(abrí desde Telegram tras registrarla en BotFather, o ejecutá `tgc setup-app --https`)"
            )
        else:
            _out_line("  Mini app: no asociada (opcional: `tgc setup-app`)")
        pending = payload["daemon"].get("pending")
        if pending:
            _out_line(f"  Preguntas pendientes: {pending}")
        unread = payload["daemon"].get("unread_messages")
        if unread:
            _out_line(f"  Mensajes sin leer: {unread}")
        _out_line(f"  Home: {payload['home']}")
        _out_line(f"  Token: {paths_info['token_file']}")
        _out_line(f"  Sesion: {paths_info['secrets_file']}")
        if not running:
            _out_line(_paint(ctx, "  Pista: `tgc server` lo arranca (o cualquier comando lo auto-arranca).", "dim"))

    _emit(ctx, payload, human)
    return EXIT_OK


def _status_from_disk(link: Any, paths: Any) -> dict[str, Any]:
    protocol = _require_module("protocol")
    base = dataclasses.asdict(protocol.DaemonStatus.from_dict({}))
    owner = getattr(link, "owner", None)
    base.update(
        {
            "running": False,
            "linked": bool(getattr(link, "is_linked", False)),
            "version": VERSION,
            "bot_username": getattr(link, "bot_username", None),
            "owner_username": getattr(owner, "username", None) if owner else None,
            "owner_user_id": getattr(owner, "user_id", None) if owner else None,
            "chat_id": getattr(owner, "chat_id", None) if owner else None,
            "api_base": getattr(link, "api_base", API_BASE_DEFAULT) or API_BASE_DEFAULT,
            "home": str(paths.root),
        }
    )
    return base


def _cmd_doctor(ctx: _Ctx, args: argparse.Namespace) -> int:
    paths = ctx.paths
    checks: list[dict[str, Any]] = []

    def add(name: str, status: str, detail: str, hint: str | None = None) -> None:
        entry: dict[str, Any] = {"name": name, "status": status, "detail": _redact(detail)}
        if hint:
            entry["hint"] = hint
        checks.append(entry)

    # Python
    python_ok = sys.version_info >= (3, 10)
    add(
        "python",
        "ok" if python_ok else "fail",
        f"{platform.python_version()} ({sys.executable})",
        None if python_ok else "Se requiere Python 3.10 o superior.",
    )

    # Home y permisos
    try:
        paths.ensure()
        probe = Path(paths.root) / f".tgc-doctor-{os.getpid()}"
        probe.write_text("ok", encoding="utf-8")
        try:
            probe.unlink()
        except OSError:
            pass
        add("home", "ok", f"{paths.root} (escritura OK)")
    except Exception as exc:
        add("home", "fail", f"{paths.root}: {_redact(exc)}", "Revisa permisos del directorio o usa --home.")

    # Cifrado del token
    crypto = _optional_module("crypto")
    if crypto is None:
        add("crypto", "fail", "modulo crypto no disponible")
    else:
        try:
            has_backend = bool(crypto.has_crypto_backend())
        except Exception:
            has_backend = False
        if has_backend:
            key_file = getattr(paths, "key_file", None)
            key_exists = bool(key_file and Path(key_file).exists())
            detail = "cryptography disponible"
            detail += " · clave local presente" if key_exists else " · la clave local se creara al primer uso"
            add("crypto", "ok", detail)
        else:
            add(
                "crypto",
                "warn",
                "sin cryptography: --encrypt no disponible (token en texto plano 0600) y LAN deshabilitada",
                "Instala telegram-cli[crypto] para cifrado real.",
            )

    # Credenciales v1.1: key.token (token del bot) + secrets.json (sesion)
    link = None
    session: dict[str, Any] = {}
    config = _optional_module("config")
    if config is None:
        add("token_file", "fail", "modulo config no disponible")
        add("session", "fail", "modulo config no disponible")
    else:
        try:
            link = config.load_link(paths)
        except Exception as exc:
            add("session", "fail", f"no se pudo leer la sesion: {_redact(exc)}")
            link = None
        session = _session_summary(ctx)
        token_info = _paths_info(ctx)
        token_path = Path(token_info["token_file"])

        # key.token: existe / permisos / cifrado
        exists = False
        try:
            exists = token_path.is_file()
        except OSError:
            exists = False
        if not exists:
            add("token_file", "warn", f"no existe {token_path}", "Ejecuta `tgc set token`.")
        else:
            encrypted = bool(session.get("token_encrypted"))
            if not encrypted:
                try:
                    first = token_path.read_text(encoding="utf-8", errors="replace").lstrip()[:1]
                    encrypted = first == "{"
                except OSError:
                    encrypted = False
            detail = str(token_path)
            detail += " · cifrado AES-256-GCM" if encrypted else " · texto plano 0600"
            perms_ok = True
            if os.name == "posix":
                try:
                    mode = token_path.stat().st_mode & 0o777
                    perms_ok = (mode & 0o077) == 0
                    detail += f" · permisos {oct(mode)[2:]}"
                except OSError:
                    perms_ok = False
            add(
                "token_file",
                "ok" if (encrypted and perms_ok) else "warn",
                detail,
                None
                if encrypted and perms_ok
                else (
                    "Sugerencia: `tgc set token --encrypt` para cifrar el token."
                    if not encrypted
                    else "Ajusta permisos a 0600: chmod 600 key.token"
                ),
            )

        # secrets.json: sesion (owner) valida
        if session.get("logged_in"):
            bot = session.get("bot") or {}
            owner = session.get("owner") or {}
            if owner.get("username"):
                who = f"@{owner.get('username')}"
            else:
                who = str(owner.get("user_id") or "?")
            method = session.get("method") or "?"
            add(
                "session",
                "ok",
                f"sesion iniciada: @{bot.get('username') or '?'} (owner {who}, metodo {method}) "
                f"· api_base {session.get('api_base') or API_BASE_DEFAULT}",
            )
        elif session.get("token_present"):
            add(
                "session",
                "warn",
                "token guardado pero sin sesion (owner)",
                "Ejecuta `tgc login` para vincular tu cuenta.",
            )
        else:
            add(
                "session",
                "warn",
                "sin token ni sesion",
                "Ejecuta `tgc set token` y luego `tgc login` (o `tgc link`).",
            )

    # Token (getMe redactado) si hay token guardado
    if not bool(session.get("token_present")):
        add("token", "warn", "sin token (no autenticado)")
    else:
        try:
            token = _load_saved_token(ctx) or ""
            if not token:
                raise CliError("not_linked", "el token guardado esta vacio", EXIT_NOT_LINKED)
            api = _require_module("api")
            api_base = (
                session.get("api_base")
                or (getattr(link, "api_base", None) if link is not None else None)
                or API_BASE_DEFAULT
            )
            client = api.TelegramAPI(token, base_url=api_base, timeout=10.0, retries=1)
            me = client.get_me() or {}
            username = me.get("username") if isinstance(me, Mapping) else None
            add("token", "ok", f"getMe OK: @{username or '?'} (token {_redact(token)})")
        except Exception as exc:
            api_module = _optional_module("api")
            telegram_error = getattr(api_module, "TelegramError", None) if api_module else None
            code = getattr(exc, "code", None)
            hard_fail = bool(telegram_error is not None and isinstance(exc, telegram_error) and code in (401, 404))
            add(
                "token",
                "fail" if hard_fail else "warn",
                f"getMe fallo: {_redact(exc)}",
                "Revisa el token: `tgc set token` (y `tgc login --force`)."
                if hard_fail
                else "Puede ser un problema de red o del api_base.",
            )

    # Daemon
    transport = _optional_module("transport")
    if transport is None:
        add("daemon", "fail", "modulo transport no disponible")
    else:
        try:
            info = transport.daemon_info(paths)
            if info is not None and transport.is_alive(paths):
                add(
                    "daemon",
                    "ok",
                    f"en ejecucion (pid {getattr(info, 'pid', '?')}, "
                    f"puerto {getattr(info, 'port', '?')}, version {getattr(info, 'version', '?')})",
                )
            else:
                add(
                    "daemon",
                    "warn",
                    "sin daemon (se auto-arranca al usar un comando)",
                    "`tgc serve` lo arranca explicitamente.",
                )
        except Exception as exc:
            add("daemon", "warn", f"no se pudo comprobar: {_redact(exc)}")

    # Mini app (tercer paso opcional)
    miniapp = _optional_module("miniapp")
    if miniapp is None:
        add("miniapp", "warn", "modulo miniapp no disponible")
    else:
        try:
            app = miniapp.load_config(paths)
            if app.available:
                add(
                    "miniapp",
                    "ok",
                    f"disponible en {app.public_url or '(sin url)'}"
                    + (f" · puerto {app.port}" if app.port else ""),
                )
            elif app.host:
                add(
                    "miniapp",
                    "warn",
                    "configurada pero pendiente de verificación",
                    "Abrí el enlace de `tgc setup-app` e ingresá el código, o ejecutalo de nuevo.",
                )
            else:
                add(
                    "miniapp",
                    "warn",
                    "no asociada (paso opcional)",
                    "Ejecutá `tgc setup-app` si querés desplegar formularios web.",
                )
        except Exception as exc:
            add("miniapp", "warn", f"no se pudo comprobar: {_redact(exc)}")

    # QR
    qr_module = _optional_module("qr")
    if qr_module is None:
        add("qr", "warn", "encoder QR no disponible", "El QR ASCII podria no funcionar.")
    else:
        try:
            charset = str(qr_module.pick_charset(sys.stdout))
        except Exception:
            charset = "?"
        try:
            pillow = bool(qr_module.has_pillow())
        except Exception:
            pillow = False
        add(
            "qr",
            "ok",
            f"encoder QR disponible · charset {charset} · PNG {'si' if pillow else 'no (Pillow opcional)'}",
        )

    # Dependencias opcionales
    available: list[str] = []
    missing: list[str] = []
    for module_name, label in (("yaml", "PyYAML"), ("rich", "rich")):
        if _optional_module(module_name) is not None:
            available.append(label)
        else:
            missing.append(label)
    status = "ok" if not missing else "warn"
    detail = f"disponibles: {', '.join(available) or 'ninguna'}"
    if missing:
        detail += f" · faltan: {', '.join(missing)}"
    add("optional", status, detail, None if not missing else "Opcionales: no afectan a lo esencial.")

    # api_base
    base = (
        os.environ.get(ENV_API_BASE)
        or (getattr(link, "api_base", None) if link is not None else None)
        or API_BASE_DEFAULT
    )
    secure = str(base).startswith("https://") or str(base).startswith(("http://127.0.0.1", "http://localhost"))
    add(
        "api_base",
        "ok" if secure else "warn",
        str(base),
        None if secure else "Sin TLS: usa solo en una LAN de confianza.",
    )

    healthy = not any(check["status"] == "fail" for check in checks)
    payload = {"ok": True, "healthy": healthy, "checks": checks, "home": str(paths.root), "version": VERSION}

    def human() -> None:
        _out_line(f"{_paint(ctx, 'tgc doctor', 'bold')} — diagnostico de la instalacion")
        for check in checks:
            status = check["status"]
            label = {"ok": " OK  ", "warn": "AVISO", "fail": "FALLO"}.get(status, status.upper())
            color = {"ok": "green", "warn": "yellow", "fail": "red"}.get(status, "grey")
            _out_line(f"  [{_paint(ctx, label, color)}] {check['name']}: {check['detail']}")
            if check.get("hint"):
                _out_line(f"          → {check['hint']}")
        fails = sum(1 for check in checks if check["status"] == "fail")
        warns = sum(1 for check in checks if check["status"] == "warn")
        if healthy:
            summary = f"saludable ({fails} fallos, {warns} avisos)"
        else:
            summary = f"con problemas ({fails} fallos, {warns} avisos)"
        _out_line("")
        _out_line(f"Resultado: {_paint(ctx, summary, 'green' if healthy else 'red')}")

    _emit(ctx, payload, human)
    return EXIT_OK


# ---------------------------------------------------------------------------
# Comandos: pruebas de credenciales (probe)
# ---------------------------------------------------------------------------
def _probe_api_base(ctx: _Ctx, session: Mapping[str, Any]) -> str:
    """api_base efectiva para probe: entorno > secrets.json > link > default."""
    link = None
    config = _optional_module("config")
    if config is not None:
        try:
            link = config.load_link(ctx.paths)
        except Exception:
            link = None
    return (
        str(os.environ.get(ENV_API_BASE) or "").strip()
        or str(session.get("api_base") or "").strip()
        or str(getattr(link, "api_base", None) or "").strip()
        or API_BASE_DEFAULT
    )


def _probe_client(ctx: _Ctx, token: str, api_base: str) -> Any:
    api = _require_module("api")
    return api.TelegramAPI(token, base_url=api_base, timeout=10.0, retries=1)


def _probe_bot(me: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": me.get("id"),
        "username": me.get("username"),
        "name": me.get("first_name"),
    }


def _cmd_probe(ctx: _Ctx, args: argparse.Namespace) -> int:
    subcommand = getattr(args, "probe_command", None)
    if subcommand == "token":
        return _cmd_probe_token(ctx, args)
    if subcommand == "session":
        return _cmd_probe_session(ctx, args)
    raise UsageError("`tgc probe` requiere un subcomando: token o session.")


def _cmd_probe_token(ctx: _Ctx, args: argparse.Namespace) -> int:
    session = _session_summary(ctx)
    token = _load_saved_token(ctx)
    if not token:
        raise CliError(
            "not_linked",
            "No hay token del bot guardado. Ejecuta `tgc set token` antes de probarlo.",
            EXIT_NOT_LINKED,
        )
    api_base = _probe_api_base(ctx, session)
    started = time.monotonic()
    try:
        me = _probe_client(ctx, token, api_base).get_me() or {}
    except Exception as exc:
        raise CliError(
            "telegram",
            f"getMe fallo con {api_base}: {_redact(exc)}",
            EXIT_TELEGRAM,
        ) from exc
    elapsed_ms = int(round((time.monotonic() - started) * 1000))
    if not isinstance(me, Mapping) or not me.get("id"):
        raise CliError("telegram", "getMe no devolvio un bot valido.", EXIT_TELEGRAM)

    fingerprint = session.get("token_fingerprint")
    if not fingerprint:
        config = _optional_module("config")
        fn = getattr(config, "token_fingerprint", None) if config is not None else None
        if callable(fn):
            try:
                fingerprint = fn(token)
            except Exception:
                fingerprint = None
    info = _paths_info(ctx)
    payload = {
        "ok": True,
        "valid": True,
        "kind": "token",
        "bot": _probe_bot(me),
        "fingerprint": fingerprint,
        "encrypted": bool(session.get("token_encrypted")),
        "api_base": api_base,
        "token_file": info["token_file"],
        "elapsed_ms": elapsed_ms,
    }

    def human() -> None:
        bot = payload["bot"]
        username = bot.get("username") or "?"
        _out_line(f"{_paint(ctx, '✅', 'green')} Token valido: @{username} (id {bot.get('id') or '?'})")
        _out_line(f"  Fingerprint: {fingerprint or '?'}")
        _out_line(f"  Bot API: {api_base} · getMe {elapsed_ms} ms")

    _emit(ctx, payload, human)
    return EXIT_OK


def _cmd_probe_session(ctx: _Ctx, args: argparse.Namespace) -> int:
    session = _session_summary(ctx)
    owner = session.get("owner")
    if not session.get("logged_in") or not isinstance(owner, Mapping) or not owner.get("chat_id"):
        raise CliError(
            "not_linked",
            "No hay sesion iniciada con owner. Ejecuta `tgc login` (o `tgc link`).",
            EXIT_NOT_LINKED,
        )
    token = _load_saved_token(ctx)
    if not token or not session.get("token_present"):
        raise CliError(
            "not_linked",
            "Falta el token del bot guardado. Ejecuta `tgc set token`.",
            EXIT_NOT_LINKED,
        )
    try:
        chat_id = int(owner["chat_id"])
    except (TypeError, ValueError) as exc:
        raise CliError(
            "not_linked",
            "La sesion no tiene un chat_id de owner valido; ejecuta `tgc login --force`.",
            EXIT_NOT_LINKED,
        ) from exc

    api_base = _probe_api_base(ctx, session)
    client = _probe_client(ctx, token, api_base)
    started = time.monotonic()
    try:
        me = client.get_me() or {}
    except Exception as exc:
        raise CliError(
            "telegram",
            f"getMe fallo con {api_base}: {_redact(exc)}",
            EXIT_TELEGRAM,
        ) from exc
    if not isinstance(me, Mapping) or not me.get("id"):
        raise CliError("telegram", "getMe no devolvio un bot valido.", EXIT_TELEGRAM)

    bot = _probe_bot(me)
    saved_bot = session.get("bot") if isinstance(session.get("bot"), Mapping) else {}
    saved_id = saved_bot.get("id")
    saved_username = saved_bot.get("username")
    same_id = not saved_id or str(saved_id) == str(me.get("id"))
    same_username = not saved_username or str(saved_username).lower() == str(me.get("username") or "").lower()
    if not (same_id and same_username):
        raise CliError(
            "session",
            "El bot de la sesion no coincide con el token guardado; ejecuta `tgc login --force`.",
            EXIT_ERROR,
        )

    sent = False
    message_id = None
    if not getattr(args, "no_send", False):
        try:
            message = client.send_message(
                chat_id, "tgc probe session: prueba de sesion"
            )
        except Exception as exc:
            raise CliError(
                "telegram",
                f"La sesion no pudo enviar al owner (chat {chat_id}): {_redact(exc)}",
                EXIT_TELEGRAM,
            ) from exc
        sent = True
        message_id = message.get("message_id") if isinstance(message, Mapping) else None
    elapsed_ms = int(round((time.monotonic() - started) * 1000))
    payload: dict[str, Any] = {
        "ok": True,
        "valid": True,
        "kind": "session",
        "sent": sent,
        "message_id": message_id,
        "chat_id": chat_id,
        "owner": {
            "user_id": owner.get("user_id"),
            "chat_id": chat_id,
            "username": owner.get("username"),
        },
        "bot": bot,
        "method": session.get("method"),
        "logged_in_at": session.get("logged_in_at"),
        "token_fingerprint": session.get("token_fingerprint"),
        "api_base": api_base,
        "elapsed_ms": elapsed_ms,
    }

    def human() -> None:
        target = f"@{owner.get('username')}" if owner.get("username") else f"chat {chat_id}"
        _out_line(
            f"{_paint(ctx, '✅', 'green')} Sesion valida: @{bot.get('username') or '?'} → {target}"
        )
        _out_line(f"  Metodo: {payload['method'] or '?'} · api_base {api_base}")
        if sent:
            _out_line(f"  Mensaje de prueba enviado (id {message_id}).")
        else:
            _out_line("  Sin envio (--no-send): token y sesion coinciden.")

    _emit(ctx, payload, human)
    return EXIT_OK


def _server_state(ctx: _Ctx) -> tuple[bool, Any]:
    """``(vivo, DaemonInfo|None)`` del servidor local (daemon)."""
    transport = _require_module("transport")
    info = None
    try:
        info = transport.daemon_info(ctx.paths)
        alive = bool(info is not None and transport.is_alive(ctx.paths))
    except Exception:
        alive = False
    return alive, info


def _server_payload(ctx: _Ctx, payload: dict[str, Any], info: Any = None) -> dict[str, Any]:
    payload.setdefault("pid", getattr(info, "pid", None))
    payload.setdefault("port", getattr(info, "port", None))
    payload.setdefault("version", getattr(info, "version", None))
    payload.setdefault("home", str(ctx.paths.root))
    return payload


def _cmd_server(ctx: _Ctx, args: argparse.Namespace) -> int:
    """``tgc server``: arranca (o muestra estado) y despacha subcomandos."""
    subcommand = getattr(args, "server_command", None)
    if subcommand == "status":
        return _cmd_server_status(ctx, args)
    if subcommand == "restart":
        return _cmd_server_restart(ctx, args)
    if subcommand == "shutdown":
        return _cmd_server_shutdown(ctx, args)
    return _cmd_server_start(ctx, args)


def _cmd_server_start(ctx: _Ctx, args: argparse.Namespace) -> int:
    paths = ctx.paths
    if getattr(args, "foreground", False):
        daemon_module = _optional_module("daemon")
        if daemon_module is None:
            raise CliError("daemon", "El modulo daemon no esta disponible.", EXIT_DAEMON)
        ctx.progress("Servidor en primer plano (Ctrl+C para detenerlo)...")
        if ctx.json_mode:
            _write_json(
                {"ok": True, "event": "started", "foreground": True, "pid": os.getpid()}
            )
        code = int(daemon_module.run_daemon(paths) or 0)
        if ctx.json_mode:
            _write_json({"ok": True, "event": "stopped", "foreground": True, "exit_code": code})
        return code

    transport = _require_module("transport")
    alive, info = _server_state(ctx)
    if alive:
        payload = _server_payload(
            ctx,
            {
                "ok": True,
                "started": False,
                "already_running": True,
                "unread_messages": _server_unread(ctx),
            },
            info,
        )
        _emit(
            ctx,
            payload,
            f"{_paint(ctx, '●', 'green')} El servidor ya estaba en ejecucion "
            f"(pid {payload['pid']}, puerto {payload['port']}).",
        )
        return EXIT_OK
    ctx.progress("Arrancando servidor...")
    spawned = transport.spawn_daemon(paths, wait=20.0)
    payload = _server_payload(
        ctx,
        {
            "ok": True,
            "started": True,
            "already_running": False,
            "unread_messages": _server_unread(ctx),
        },
        spawned,
    )
    _emit(
        ctx,
        payload,
        f"{_paint(ctx, '✅', 'green')} Servidor iniciado "
        f"(pid {payload['pid']}, puerto {payload['port']}).",
    )
    return EXIT_OK


def _server_unread(ctx: _Ctx) -> int | None:
    """Mensajes sin leer según el servidor (``None`` si no responde)."""
    try:
        data = _ipc_call(ctx, Op.STATUS, {}, timeout=5.0, retries=0)
    except Exception:
        return None
    try:
        return int(data.get("unread_messages") or 0)
    except (TypeError, ValueError):
        return None


def _cmd_server_status(ctx: _Ctx, args: argparse.Namespace) -> int:  # noqa: ARG001
    alive, info = _server_state(ctx)
    data: dict[str, Any] | None = None
    if alive:
        try:
            data = _ipc_call(ctx, Op.STATUS, {}, timeout=5.0, retries=0)
        except Exception as exc:
            ctx.progress(f"Aviso: no se pudo consultar el estado ({_redact(exc)}).")
    payload = _server_payload(
        ctx,
        {
            "ok": True,
            "running": bool(alive),
            "pid": getattr(info, "pid", None),
            "port": getattr(info, "port", None),
            "version": getattr(info, "version", None),
            "uptime": None,
            "unread_messages": None,
            "home": str(ctx.paths.root),
            "daemon": data,
        },
        info,
    )
    if isinstance(data, Mapping):
        payload["uptime"] = data.get("uptime")
        try:
            payload["unread_messages"] = int(data.get("unread_messages") or 0)
        except (TypeError, ValueError):
            payload["unread_messages"] = None

    def human() -> None:
        if not payload["running"]:
            _out_line(f"{_paint(ctx, '○', 'grey')} Servidor: detenido.")
            _out_line(
                _paint(ctx, "  Pista: `tgc server` lo arranca (o cualquier comando lo auto-arranca).", "dim")
            )
            return
        uptime = payload.get("uptime")
        uptime_txt = f", uptime {_format_seconds(uptime)}" if uptime else ""
        _out_line(
            f"{_paint(ctx, '●', 'green')} Servidor: en ejecucion "
            f"(pid {payload['pid']}, puerto {payload['port']}{uptime_txt})"
        )
        unread = payload.get("unread_messages")
        _out_line(f"  Mensajes sin leer: {unread if unread is not None else '?'}")
        _out_line(f"  Home: {payload['home']}")

    _emit(ctx, payload, human)
    return EXIT_OK


def _cmd_server_restart(ctx: _Ctx, args: argparse.Namespace) -> int:  # noqa: ARG001
    transport = _require_module("transport")
    alive, _info = _server_state(ctx)
    stopped = False
    if alive:
        ctx.progress("Deteniendo servidor...")
        stopped = bool(transport.stop_daemon(ctx.paths, wait=10.0))
    ctx.progress("Arrancando servidor...")
    spawned = transport.spawn_daemon(ctx.paths, wait=20.0)
    payload = _server_payload(
        ctx,
        {
            "ok": True,
            "restarted": True,
            "was_running": bool(alive),
            "stopped": bool(stopped),
            "unread_messages": _server_unread(ctx),
        },
        spawned,
    )

    def human() -> None:
        if not payload["restarted"]:
            _out_line("No se pudo reiniciar el servidor.")
            return
        _out_line(
            f"{_paint(ctx, '✅', 'green')} Servidor reiniciado "
            f"(pid {payload['pid']}, puerto {payload['port']})."
        )
        if payload["was_running"] and not payload["stopped"]:
            _out_line(
                _paint(
                    ctx,
                    "  Aviso: no se pudo confirmar el cierre del servidor anterior; "
                    "revisa `tgc server status`.",
                    "yellow",
                )
            )

    _emit(ctx, payload, human)
    return EXIT_OK if payload["restarted"] else EXIT_DAEMON


def _cmd_server_shutdown(ctx: _Ctx, args: argparse.Namespace) -> int:  # noqa: ARG001
    transport = _require_module("transport")
    alive, info = _server_state(ctx)
    result = bool(transport.stop_daemon(ctx.paths, wait=5.0))
    payload = _server_payload(
        ctx,
        {
            "ok": True,
            "stopped": bool(alive and result),
            "was_running": bool(alive),
        },
        info,
    )

    def human() -> None:
        if payload["stopped"]:
            _out_line(f"{_paint(ctx, '✅', 'green')} Servidor detenido.")
        elif payload["was_running"]:
            _out_line("Aviso: el servidor estaba en ejecucion pero no se pudo detener.")
        else:
            _out_line("No habia ningun servidor en ejecucion.")

    _emit(ctx, payload, human)
    return EXIT_OK


# Alias compat (v1.3): `tgc serve` arranca, `tgc stop` apaga.
def _cmd_serve(ctx: _Ctx, args: argparse.Namespace) -> int:
    return _cmd_server_start(ctx, args)


def _cmd_stop(ctx: _Ctx, args: argparse.Namespace) -> int:
    return _cmd_server_shutdown(ctx, args)


def _cmd_logs(ctx: _Ctx, args: argparse.Namespace) -> int:
    path = Path(ctx.paths.log_file)
    limit = max(1, int(getattr(args, "lines", 50) or 50))
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        exists = True
    except FileNotFoundError:
        text = ""
        exists = False
    except OSError as exc:
        raise CliError("logs", f"No se pudo leer el log {path}: {exc}", EXIT_ERROR) from exc
    lines = text.splitlines()[-limit:] if text else []
    if args.follow:
        return _follow_logs(ctx, path, lines)
    payload = {"ok": True, "path": str(path), "lines": lines, "follow": False, "exists": exists}

    def human() -> None:
        if not exists:
            _out_line("Aun no hay logs (el daemon no se ha ejecutado).")
            return
        if not lines:
            _out_line("(log vacio)")
            return
        for line in lines:
            _out_line(line)

    _emit(ctx, payload, human)
    return EXIT_OK


def _follow_logs(ctx: _Ctx, path: Path, initial: list[str]) -> int:
    if ctx.json_mode:
        _write_json({"ok": True, "path": str(path), "lines": initial, "follow": True, "event": "following"})
    else:
        for line in initial:
            _out_line(line)
        ctx.progress("Siguiendo el log (Ctrl+C para salir)...")
    try:
        while not path.exists():
            time.sleep(0.3)
        handle = open(path, "r", encoding="utf-8", errors="replace")  # noqa: SIM115 - se cierra abajo
    except (OSError, KeyboardInterrupt):
        return EXIT_OK
    try:
        handle.seek(0, os.SEEK_END)
        while True:
            line = handle.readline()
            if not line:
                try:
                    time.sleep(0.3)
                except KeyboardInterrupt:
                    break
                continue
            clean = line.rstrip("\n")
            if ctx.json_mode:
                _write_json({"ok": True, "event": "line", "line": clean, "path": str(path)})
            else:
                _out_line(clean)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            handle.close()
        except Exception:
            pass
    return EXIT_OK


# ---------------------------------------------------------------------------
# Comandos: capturas y variables de archivos
# ---------------------------------------------------------------------------
def _resolve_user_path(ctx: _Ctx, raw: str) -> Path:
    """Resuelve ``$captures/archivo`` (y demas variables) en una ruta real."""
    config = _require_module("config")
    errors_mod = _require_module("errors")
    try:
        return config.resolve_user_path(raw, ctx.paths)
    except errors_mod.ConfigError as exc:
        raise UsageError(str(exc)) from exc


def _cmd_display(ctx: _Ctx, args: argparse.Namespace) -> int:
    subcommand = getattr(args, "display_command", None)
    if subcommand not in (None, "list"):
        raise UsageError("`tgc display` solo admite el subcomando list.")
    screenshot = _require_module("screenshot")
    errors_mod = _require_module("errors")
    try:
        payload = screenshot.describe_displays()
    except errors_mod.UsageError as exc:
        raise UsageError(str(exc)) from exc
    except errors_mod.TgcError as exc:
        raise CliError("display", exc.message, int(exc.exit_code)) from exc

    def human() -> None:
        _out_line(f"Monitores detectados ({payload['count']}):")
        for item in payload["displays"]:
            marker = " [principal]" if item.get("primary") else ""
            _out_line(
                f"  {item.get('index')}: {item.get('name') or '?'} — "
                f"{item.get('width')}x{item.get('height')} @ "
                f"({item.get('left')},{item.get('top')}){marker}"
            )
        virtual = payload["virtual"]
        _out_line(
            f"  all: escritorio virtual {virtual['width']}x{virtual['height']} "
            f"@ ({virtual['left']},{virtual['top']})"
        )

    _emit(ctx, payload, human)
    return EXIT_OK


def _cmd_screenshot(ctx: _Ctx, args: argparse.Namespace) -> int:
    screenshot = _require_module("screenshot")
    errors_mod = _require_module("errors")
    offset_raw = getattr(args, "offset", None)
    size_raw = getattr(args, "size", None)
    offset = screenshot.parse_pair(offset_raw, "offset") if offset_raw else None
    size = screenshot.parse_pair(size_raw, "size") if size_raw else None
    try:
        data = screenshot.capture(
            ctx.paths,
            display=getattr(args, "display", None),
            offset=offset,
            size=size,
            output=getattr(args, "output", None),
        )
    except errors_mod.UsageError as exc:
        raise UsageError(str(exc)) from exc
    except errors_mod.TgcError as exc:
        raise CliError("capture", exc.message, int(exc.exit_code)) from exc
    payload = dict(data)
    payload["ok"] = True

    def human() -> None:
        display = payload["display"]
        _out_line(
            f"{_paint(ctx, '✅', 'green')} Captura guardada: {payload['variable']} "
            f"({payload['size']['width']}x{payload['size']['height']}, "
            f"{payload['format']}, {_human_bytes(payload['bytes'])})"
        )
        _out_line(f"  Monitor: {display.get('name') or '?'} (index {display.get('index')})")
        _out_line(f"  Enviar con: tgc send --file '{payload['variable']}")

    _emit(ctx, payload, human)
    return EXIT_OK


# ---------------------------------------------------------------------------
# Comandos: envios
# ---------------------------------------------------------------------------
def _build_files(ctx: _Ctx, args: argparse.Namespace) -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = []
    specs: list[tuple[str, str | None]] = []
    for raw in getattr(args, "file", []) or []:
        specs.append((str(raw), None))
    for attr, kind in (("photo", "photo"), ("video", "video"), ("audio", "audio"), ("document", "document")):
        for raw in getattr(args, attr, []) or []:
            specs.append((str(raw), kind))
    for raw, kind in specs:
        candidate = _resolve_user_path(ctx, raw)
        if not candidate.is_file():
            raise UsageError(f"Archivo no encontrado: {raw}")
        entry: dict[str, Any] = {"path": str(candidate.resolve())}
        resolved_kind = kind or _detect_media_kind(candidate)
        if resolved_kind:
            entry["kind"] = resolved_kind
        files.append(entry)
    caption = getattr(args, "caption", None)
    if caption:
        if not files:
            raise UsageError("--caption requiere al menos un archivo.")
        files[0]["caption"] = caption
    return files


def _cmd_send(ctx: _Ctx, args: argparse.Namespace) -> int:
    files = _build_files(ctx, args)
    text = getattr(args, "text", None)
    text_file = getattr(args, "text_file", None)
    if text_file:
        if text:
            raise UsageError("Usa TEXTO o --text-file, no ambos.")
        path = _resolve_user_path(ctx, str(text_file))
        if not path.is_file():
            raise UsageError(f"No existe el archivo de texto: {text_file}")
        try:
            text = path.read_text(encoding="utf-8-sig")
        except OSError as exc:
            raise UsageError(
                f"No se pudo leer el archivo de texto {text_file}: {exc.strerror or exc}"
            ) from None
        if not text.strip():
            raise UsageError(f"El archivo de texto esta vacio: {text_file}")
    if not text and not files:
        raise UsageError(
            "Nada que enviar: escribe un texto o usa --file/--photo/--video/--audio/--document."
        )
    _require_linked(ctx)
    params: dict[str, Any] = {}
    if text:
        prepared, parse_mode = _prepare_text(getattr(args, "format", "plain"), text)
        params["text"] = prepared
        if parse_mode:
            params["parse_mode"] = parse_mode
    if files:
        params["files"] = files
    if getattr(args, "silent", False):
        params["disable_notification"] = True
    if getattr(args, "reply_to", None) is not None:
        params["reply_to"] = int(args.reply_to)
    ctx.progress("Enviando...")
    data = _ipc_call(ctx, Op.SEND, params, timeout=max(120.0, _request_timeout(ctx) * 2))
    message_ids = data.get("message_ids")
    if not isinstance(message_ids, list):
        single = data.get("message_id")
        message_ids = [single] if single is not None else []
    payload = {
        "ok": True,
        "message_ids": message_ids,
        "sent_at": data.get("sent_at"),
    }

    def human() -> None:
        count = len(message_ids)
        ids = ", ".join(str(item) for item in message_ids) if message_ids else "?"
        suffix = "s" if count != 1 else ""
        _out_line(f"{_paint(ctx, '✅', 'green')} Enviado ({count} mensaje{suffix}; ids {ids}).")

    _emit(ctx, payload, human)
    return EXIT_OK


def _cmd_ask(ctx: _Ctx, args: argparse.Namespace) -> int:
    questions = _asked_questions_payload(args)
    default_timeout = float(ctx.settings.default("ask_timeout", DEFAULT_ASK_TIMEOUT))
    if default_timeout <= 0:
        default_timeout = float(DEFAULT_ASK_TIMEOUT)
    total_timeout = getattr(args, "total_timeout", None)
    if total_timeout is not None:
        total_timeout = float(total_timeout)
        if total_timeout <= 0:
            raise UsageError("--total-timeout debe ser mayor que 0.")
    _require_linked(ctx)
    total = len(questions)
    allow_cancel = not bool(getattr(args, "no_cancel", False))
    first = questions[0]
    params: dict[str, Any] = {
        "questions": questions,
        "timeout": default_timeout,
        "allow_cancel": allow_cancel,
        # Compat: primera pregunta tambien en campos sueltos (daemons v1.1).
        "text": first["text"],
        "options": first["options"],
        "allow_free_text": first["allow_free_text"],
        "multi": first["multi"],
    }
    if first.get("header"):
        params["header"] = first["header"]
    if total_timeout is not None:
        params["total_timeout"] = total_timeout

    if getattr(args, "no_wait", False):
        data = _ipc_call(ctx, Op.ASK_START, params, timeout=30.0)
        try:
            reported_total = int(data.get("total") or total)
        except (TypeError, ValueError):
            reported_total = total
        payload = {
            "ok": True,
            "status": "pending",
            "request_id": data.get("request_id"),
            "message_id": data.get("message_id"),
            "total": reported_total,
            "questions": [
                {"text": question["text"], "index": index, "id": question["id"]}
                for index, question in enumerate(questions)
            ],
        }

        def human() -> None:
            if reported_total > 1:
                _out_line(
                    f"{_paint(ctx, '✅', 'green')} {reported_total} preguntas enviadas: "
                    f"{payload['request_id']}"
                )
            else:
                _out_line(
                    f"{_paint(ctx, '✅', 'green')} Pregunta enviada: {payload['request_id']}"
                )
            _out_line(f"  Recoge las respuestas con: tgc wait {payload['request_id']}")
            _out_line("  (tambien puedes verlas con `tgc pending`)")

        _emit(ctx, payload, human)
        return EXIT_OK

    if total > 1:
        ctx.progress(f"Enviadas {total} preguntas encadenadas. Esperando respuestas...")
    else:
        ctx.progress("Pregunta enviada. Esperando respuesta...")
    if total_timeout is not None:
        stream_timeout: float | None = total_timeout + 30.0
    elif total == 1:
        stream_timeout = default_timeout + 30.0
    else:
        stream_timeout = None
    events = _ask_stream_events(
        ctx,
        Op.ASK,
        params,
        timeout=stream_timeout,
        questions=questions,
        progress=total > 1,
    )
    result = _result_from_events(events, AskResult)
    if getattr(result, "total", None) is None:
        result.total = total
    return _emit_ask_result(ctx, result)


def _cmd_wait(ctx: _Ctx, args: argparse.Namespace) -> int:
    _require_linked(ctx)
    params: dict[str, Any] = {"request_id": args.rid}
    wait_timeout: float | None = None
    if getattr(args, "timeout", None) is not None:
        wait_timeout = float(args.timeout)
        if wait_timeout <= 0:
            raise UsageError("--timeout debe ser mayor que 0.")
        params["timeout"] = wait_timeout
    ctx.progress(f"Esperando la respuesta de {args.rid}...")
    events = _ask_stream_events(
        ctx,
        Op.ASK_RESULT,
        params,
        timeout=(wait_timeout + 30.0) if wait_timeout else None,
        questions=None,
        progress=True,
    )
    result = _result_from_events(events, AskResult)
    return _emit_ask_result(ctx, result)


def _cmd_cancel(ctx: _Ctx, args: argparse.Namespace) -> int:
    _require_linked(ctx)
    _ipc_call(ctx, Op.CANCEL, {"request_id": args.rid}, timeout=15.0)
    payload = {"ok": True, "request_id": args.rid, "cancelled": True}

    def human() -> None:
        _out_line(f"{_paint(ctx, '✅', 'green')} Pregunta cancelada: {args.rid}")

    _emit(ctx, payload, human)
    return EXIT_OK


def _cmd_pending(ctx: _Ctx, args: argparse.Namespace) -> int:
    _require_linked(ctx)
    data = _ipc_call(ctx, Op.PENDING, {}, timeout=15.0)
    items = data.get("items")
    if not isinstance(items, list):
        items = []
    payload = {"ok": True, "items": items, "count": len(items)}

    def human() -> None:
        if not items:
            _out_line("No hay preguntas pendientes.")
            return
        _out_line(f"Preguntas pendientes ({len(items)}):")
        for item in items:
            if not isinstance(item, Mapping):
                _out_line(f"  · {item}")
                continue
            rid = item.get("request_id") or "?"
            kind = item.get("kind") or "ask"
            text = _clip(item.get("text") or "", 60)
            left = item.get("seconds_left")
            left_txt = f" · quedan {_format_seconds(left)}" if left is not None else ""
            _out_line(f"  · {rid} ({kind}) — {text}{left_txt}")

    _emit(ctx, payload, human)
    return EXIT_OK


# ---------------------------------------------------------------------------
# Comandos: menus y formularios
# ---------------------------------------------------------------------------
def _load_spec(ctx: _Ctx, args: argparse.Namespace) -> Any:
    menus = _require_module("menus")
    file_arg = getattr(args, "file", None)
    inline_arg = getattr(args, "inline", None)
    if bool(file_arg) == bool(inline_arg):
        raise UsageError("Usa exactamente uno de --file SPEC o --inline JSON.")
    if file_arg:
        path = _resolve_user_path(ctx, str(file_arg))
        if not path.is_file():
            raise UsageError(f"No existe el archivo de spec: {file_arg}")
        try:
            return menus.load_spec(path)
        except Exception as exc:
            raise CliError("spec", f"No se pudo leer el spec {path}: {_redact(exc)}", EXIT_ERROR) from exc
    try:
        data = json.loads(str(inline_arg))
    except json.JSONDecodeError as exc:
        raise UsageError(f"--inline no es JSON valido: {exc}") from exc
    if not isinstance(data, Mapping):
        raise UsageError("--inline debe ser un objeto JSON.")
    return dict(data)


def _spec_kind(data: Any) -> str:
    if isinstance(data, Mapping):
        menus = _optional_module("menus")
        if menus is not None:
            try:
                return str(menus.detect_spec_kind(dict(data)))
            except Exception:
                pass
        return "form" if "questions" in data else "menu"
    name = type(data).__name__.lower()
    return "form" if "form" in name else "menu"


def _menu_spec_from(menus: Any, data: Any) -> Any:
    if isinstance(data, Mapping):
        return menus.menu_from_dict(dict(data))
    return data


def _form_spec_from(menus: Any, data: Any) -> Any:
    if isinstance(data, Mapping):
        return menus.form_from_dict(dict(data))
    return data


def _cmd_menu(ctx: _Ctx, args: argparse.Namespace) -> int:
    menus = _require_module("menus")
    data = _load_spec(ctx, args)
    if _spec_kind(data) != "menu":
        raise UsageError("Ese spec es un formulario; usa `tgc form`.")
    try:
        spec = _menu_spec_from(menus, data)
    except Exception as exc:
        raise CliError("spec", f"Spec de menu invalido: {_redact(exc)}", EXIT_ERROR) from exc
    start = getattr(args, "start", None)
    if start:
        nodes = getattr(spec, "nodes", {}) or {}
        if start not in nodes:
            raise UsageError(
                f"--start {start!r} no existe en el menu (nodos: {', '.join(sorted(map(str, nodes))) or 'ninguno'})."
            )
        spec.start = str(start)
    timeout = (
        float(args.timeout)
        if getattr(args, "timeout", None) is not None
        else float(getattr(spec, "timeout", DEFAULT_MENU_TIMEOUT) or DEFAULT_MENU_TIMEOUT)
    )
    if timeout <= 0:
        raise UsageError("--timeout debe ser mayor que 0.")
    _require_linked(ctx)
    ctx.progress(f"Enviando menu '{getattr(spec, 'name', 'menu')}'...")
    client = _new_client(ctx)
    try:
        engine = menus.MenuEngine(client, spec, timeout=timeout)
        result = engine.run()
    finally:
        try:
            client.close()
        except Exception:
            pass
    return _emit_interaction_result(ctx, result, "menu")


def _cmd_form(ctx: _Ctx, args: argparse.Namespace) -> int:
    menus = _require_module("menus")
    data = _load_spec(ctx, args)
    if _spec_kind(data) != "form":
        raise UsageError("Ese spec es un menu; usa `tgc menu`.")
    try:
        spec = _form_spec_from(menus, data)
    except Exception as exc:
        raise CliError("spec", f"Spec de formulario invalido: {_redact(exc)}", EXIT_ERROR) from exc
    timeout = (
        float(args.timeout)
        if getattr(args, "timeout", None) is not None
        else float(getattr(spec, "timeout", DEFAULT_FORM_TIMEOUT) or DEFAULT_FORM_TIMEOUT)
    )
    if timeout <= 0:
        raise UsageError("--timeout debe ser mayor que 0.")
    _require_linked(ctx)
    ctx.progress(f"Enviando formulario '{getattr(spec, 'name', 'form')}'...")
    client = _new_client(ctx)
    try:
        engine = menus.FormEngine(client, spec, timeout=timeout)
        result = engine.run()
    finally:
        try:
            client.close()
        except Exception:
            pass
    return _emit_interaction_result(ctx, result, "form")


# ---------------------------------------------------------------------------
# Comandos: mini app y formularios web
# ---------------------------------------------------------------------------
def _setup_app_instructions(payload: Mapping[str, Any], *, early: bool = False) -> list[str]:
    lines: list[str] = []
    url = payload.get("url")
    local_url = payload.get("local_url")
    if payload.get("available"):
        lines.append(f"Mini app disponible: {url}")
        if local_url:
            lines.append(f"  URL local: {local_url}")
        return lines
    lines.append("Mini app pendiente de verificación")
    if url:
        lines.append(f"  URL: {url}")
    if local_url:
        lines.append(f"  URL local: {local_url}")
    code = payload.get("code")
    if code:
        lines.append(f"  Código de 4 dígitos: {code}")
    if url and str(url).startswith("https://"):
        lines.append(
            "  BotFather: registrá esa URL y abrí la mini app desde Telegram; "
            "también se inicializa automáticamente con tu cuenta."
        )
    if early:
        lines.append("  Abrí la URL e ingresá el código para asociarla.")
        lines.append("  El servidor sigue abierto aunque cierres este comando; consultá `tgc status`.")
    return lines


def _print_setup_instructions(ctx: _Ctx, payload: Mapping[str, Any], *, early: bool = False) -> None:
    lines = _setup_app_instructions(payload, early=early)
    if ctx.json_mode:
        # En --json el stdout queda reservado para el objeto final; el agente
        # que usa --wait igualmente ve el enlace/código por stderr.
        for line in lines:
            ctx.progress(line)
        return
    for line in lines:
        _out_line(line)


def _cmd_setup_app(ctx: _Ctx, args: argparse.Namespace) -> int:
    _require_linked(ctx)
    params: dict[str, Any] = {}
    for attr, key in (
        ("host", "host"),
        ("port", "port"),
        ("dns_provider", "dns_provider"),
        ("public_host", "public_host"),
        ("tls_cert", "tls_cert"),
        ("tls_key", "tls_key"),
        ("scheme", "scheme"),
    ):
        value = getattr(args, attr, None)
        if value not in (None, ""):
            params[key] = value
    if bool(params.get("tls_cert")) != bool(params.get("tls_key")):
        raise UsageError("Para HTTPS indicá --tls-cert y --tls-key juntos.")
    tls_pair = bool(params.get("tls_cert")) and bool(params.get("tls_key"))
    if getattr(args, "https", False):
        if params.get("scheme") == "http":
            raise UsageError("--https no se combina con --scheme http.")
        params["scheme"] = "https"
        if not tls_pair:
            params["auto_tls"] = True
    acme_email = getattr(args, "acme_email", None)
    if acme_email:
        if not params.get("auto_tls"):
            raise UsageError(
                "--acme-email solo se usa con HTTPS automático (`tgc setup-app --https`)."
            )
        email = str(acme_email).strip()
        if "@" not in email or any(ch.isspace() for ch in email):
            raise UsageError("--acme-email no parece un email válido.")
        params["acme_email"] = email
    if getattr(args, "force", False):
        params["force"] = True
    timeout_value = getattr(args, "timeout", None)
    wait = bool(getattr(args, "wait", False))
    if timeout_value is not None and not wait:
        raise UsageError("--timeout solo se usa junto con --wait.")
    if timeout_value is not None:
        timeout_value = float(timeout_value)
        if timeout_value <= 0:
            raise UsageError("--timeout debe ser mayor que 0.")
    ctx.progress("Preparando la mini app...")
    data = _ipc_call(ctx, Op.APP_SETUP, params, timeout=240.0)
    if wait and not data.get("available"):
        _print_setup_instructions(ctx, data, early=True)
        wait_timeout = timeout_value if timeout_value is not None else 600.0
        result = _ipc_call(
            ctx,
            Op.APP_WAIT,
            {"timeout": wait_timeout},
            timeout=wait_timeout + 15.0,
            retries=0,
        )
        if not result.get("verified"):
            message = str(
                result.get("message")
                or "No se verificó la mini app a tiempo. Volvé a ejecutar `tgc setup-app`."
            )
            raise CliError("timeout", message, EXIT_TIMEOUT)
        result["waited"] = True
        data = result
    elif wait:
        data["waited"] = False

    def human() -> None:
        lines = _setup_app_instructions(data, early=not data.get("available"))
        for line in lines:
            _out_line(line)
        warnings = data.get("warnings")
        if isinstance(warnings, list):
            for warning in warnings:
                _out_line(f"  Aviso: {warning}")
        if data.get("available"):
            _out_line("  Los formularios se despliegan con `tgc webform`.")

    _emit(ctx, data, human)
    return EXIT_OK


def _webform_field_from_arg(raw: str) -> dict[str, Any]:
    text = str(raw).strip()
    if text.startswith("{"):
        try:
            value = json.loads(text)
        except ValueError as exc:
            raise UsageError(f"--field no es un JSON válido: {exc}") from None
        if not isinstance(value, dict):
            raise UsageError("--field en JSON debe ser un objeto.")
        return value
    parts = text.split(":", 2)
    if len(parts) < 2 or not parts[0].strip() or not parts[1].strip():
        raise UsageError(
            "--field espera un objeto JSON o el atajo id:type:label (por ejemplo nombre:text:Nombre)."
        )
    field: dict[str, Any] = {"id": parts[0].strip(), "type": parts[1].strip()}
    if len(parts) == 3 and parts[2].strip():
        field["label"] = parts[2].strip()
    return field


def _webform_read_json_input(
    ctx: _Ctx, raw: str
) -> tuple[Path, Any, bool]:
    """Devuelve ``(archivo_json, spec, temporal)`` para pasarlo por IPC."""
    runtime = Path(ctx.paths.runtime_dir)
    runtime.mkdir(parents=True, exist_ok=True)
    temp: Path | None = None
    text: str | None = None
    source: Path | None = None
    if raw == "-":
        try:
            text = sys.stdin.read()
        except (OSError, UnicodeError) as exc:
            raise UsageError(f"No se pudo leer el JSON de stdin: {_redact(exc)}") from None
    else:
        stripped = raw.strip()
        if stripped.startswith(("{", "[")):
            text = raw
        else:
            candidate_raw = raw[1:] if raw.startswith("@") else raw
            candidate = _resolve_user_path(ctx, candidate_raw)
            if candidate.is_file():
                source = candidate
                try:
                    text = candidate.read_text(encoding="utf-8-sig")
                except OSError as exc:
                    raise UsageError(f"No se pudo leer {candidate}: {_redact(exc)}") from None
            else:
                raise UsageError(
                    f"El JSON de --json-input no existe o no es válido: {raw!r}. "
                    "Pasá JSON inline, una ruta de archivo o '-' para stdin."
                )
    if text is None or not str(text).strip():
        raise UsageError("El JSON de --json-input está vacío.")
    try:
        parsed = json.loads(str(text))
    except ValueError as exc:
        raise UsageError(f"El JSON de --json-input no es válido: {exc}") from None
    if not isinstance(parsed, (dict, list)):
        raise UsageError("El JSON de --json-input debe ser un objeto o una lista de campos.")
    if source is not None:
        return source.resolve(), parsed, False
    temp = runtime / f"webform-input-{os.getpid()}-{time.time_ns()}.json"
    try:
        temp.write_text(str(text), encoding="utf-8")
    except OSError as exc:
        raise UsageError(f"No se pudo preparar el JSON para el servidor: {_redact(exc)}") from None
    return temp.resolve(), parsed, True


def _webform_path_arg(ctx: _Ctx, raw: Any, *, label: str) -> str:
    path = _resolve_user_path(ctx, str(raw))
    if not path.is_file():
        raise UsageError(f"{label} no encontrado: {raw}")
    return str(path.resolve())


def _webform_send_to_chat(
    ctx: _Ctx, info: Mapping[str, Any]
) -> tuple[dict[str, Any], dict[str, Any], bool]:
    webform = _require_module("webform")
    text = webform.telegram_form_message(info)
    markup = webform.telegram_form_markup(info)
    ctx.progress("Enviando el enlace del formulario al chat...")
    try:
        sent = _ipc_call(
            ctx,
            Op.SEND,
            {"text": text, "reply_markup": markup},
            timeout=max(120.0, _request_timeout(ctx) * 2.0),
        )
    except Exception as exc:
        raise CliError(
            "telegram",
            f"El formulario {info.get('form_id')} se creó ({info.get('url')}), "
            f"pero no se pudo enviar al chat: {_redact(exc)}. "
            f"Reintentá con `tgc webform --id {info.get('form_id')}`.",
            EXIT_TELEGRAM,
        ) from exc
    message_ids = sent.get("message_ids")
    if not isinstance(message_ids, list):
        single = sent.get("message_id")
        message_ids = [single] if single is not None else []
    result = dict(info)
    result.update(
        {
            "sent": True,
            "sent_at": sent.get("sent_at"),
            "message_ids": message_ids,
            "message_id": message_ids[-1] if message_ids else None,
            "telegram_text": text,
            "webapp_button": any(
                isinstance(button, Mapping) and "web_app" in button
                for row in markup.get("inline_keyboard", [])
                for button in row
            ),
        }
    )
    return result, markup, bool(result["webapp_button"])


def _cmd_webform(ctx: _Ctx, args: argparse.Namespace) -> int:
    _require_linked(ctx)
    form_id = getattr(args, "form_id", None)
    json_input = getattr(args, "json_input", None)
    cancel = bool(getattr(args, "cancel", False))
    field_args = list(getattr(args, "field", []) or [])
    markdown_blocks = list(getattr(args, "markdown", []) or [])
    text_blocks = list(getattr(args, "blocks_text", []) or [])
    legend_blocks = list(getattr(args, "legend", []) or [])
    image_args = list(getattr(args, "image", []) or [])
    audio_args = list(getattr(args, "audio", []) or [])
    asset_args = list(getattr(args, "asset", []) or [])
    description = getattr(args, "description", None)
    description_file = getattr(args, "description_file", None)
    name = getattr(args, "name", None)
    title = getattr(args, "title", None)
    uses = getattr(args, "uses", None)
    spec_flags = bool(
        field_args
        or markdown_blocks
        or text_blocks
        or legend_blocks
        or image_args
        or audio_args
        or description is not None
        or description_file is not None
        or name is not None
        or title is not None
    )

    if cancel:
        if not form_id:
            raise UsageError("--cancel requiere --id del formulario.")
        if json_input is not None or spec_flags or uses is not None or asset_args:
            raise UsageError("--cancel no se combina con la definición ni con --uses/--asset.")
        ctx.progress(f"Cancelando formulario {form_id}...")
        info = _ipc_call(
            ctx,
            Op.WEBFORM,
            {"action": "cancel", "id": str(form_id)},
            timeout=60.0,
        )

        def human_cancel() -> None:
            _out_line(f"Formulario cancelado: {info.get('form_id')}")
            _out_line(f"  URL: {info.get('url')}")

        _emit(ctx, info, human_cancel)
        return EXIT_OK

    if json_input is not None:
        if field_args or markdown_blocks or text_blocks or legend_blocks or image_args or audio_args:
            raise UsageError(
                "No combines --json-input con --field/--markdown/--text/--legend/--image/--audio; "
                "esos bloques van dentro del JSON."
            )
        if description_file is not None:
            raise UsageError(
                "Con --json-input la descripción va dentro del JSON o con --description."
            )
        if description is not None and description_file is not None:
            raise UsageError("Usá --description o --description-file, no ambos.")
    elif description is not None and description_file is not None:
        raise UsageError("Usá --description o --description-file, no ambos.")

    params: dict[str, Any] = {}
    temp_path: Path | None = None
    try:
        if json_input is not None:
            json_path, _parsed, is_temp = _webform_read_json_input(ctx, str(json_input))
            temp_path = json_path if is_temp else None
            params["action"] = "create"
            params["spec_path"] = str(json_path)
            if form_id:
                params["id"] = str(form_id)
            if name is not None:
                params["name"] = str(name)
            if title is not None:
                params["title"] = str(title)
            if description is not None:
                params["description"] = str(description)
            if uses is not None:
                params["uses"] = uses
        elif spec_flags:
            if description_file is not None:
                path = _resolve_user_path(ctx, str(description_file))
                if not path.is_file():
                    raise UsageError(f"No existe la descripción: {description_file}")
                try:
                    description = path.read_text(encoding="utf-8-sig")
                except OSError as exc:
                    raise UsageError(
                        f"No se pudo leer la descripción: {_redact(exc)}"
                    ) from None
            spec: dict[str, Any] = {}
            if name is not None:
                spec["name"] = str(name)
            if title is not None:
                spec["title"] = str(title)
            if description is not None:
                spec["description"] = str(description)
            if uses is not None:
                spec["max_uses"] = uses
            fields = [_webform_field_from_arg(value) for value in field_args]
            if fields:
                spec["fields"] = fields
            content: list[dict[str, str]] = []
            for value in text_blocks:
                content.append({"type": "text", "text": str(value)})
            for value in markdown_blocks:
                content.append({"type": "markdown", "text": str(value)})
            for value in legend_blocks:
                content.append({"type": "legend", "text": str(value)})
            if content:
                spec["content"] = content
            params["action"] = "create"
            params["spec"] = spec
            if form_id:
                params["id"] = str(form_id)
            media: list[dict[str, str]] = []
            for value in image_args:
                media.append(
                    {"kind": "image", "path": _webform_path_arg(ctx, value, label="Imagen")}
                )
            for value in audio_args:
                media.append(
                    {"kind": "audio", "path": _webform_path_arg(ctx, value, label="Audio")}
                )
            if media:
                params["media_files"] = media
        else:
            if not form_id:
                raise UsageError(
                    "Indicá --id de un formulario existente o construí uno con "
                    "--json-input/--field/--markdown/--image/... ."
                )
            params["action"] = "reuse"
            params["id"] = str(form_id)
            if uses is not None:
                params["uses"] = uses

        if asset_args:
            assets: list[dict[str, str]] = []
            for value in asset_args:
                path_text = _webform_path_arg(ctx, value, label="Asset")
                assets.append({"name": Path(path_text).name, "path": path_text})
            params["asset_files"] = assets

        ctx.progress("Desplegando el formulario web...")
        info = _ipc_call(ctx, Op.WEBFORM, params, timeout=90.0)
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink()
            except OSError:
                pass

    result, _markup, webapp_button = _webform_send_to_chat(ctx, info)

    def human() -> None:
        action = result.get("action") or "create"
        if action == "update":
            lead = "Formulario actualizado y reabierto"
        elif result.get("reused"):
            lead = "Formulario reutilizado" + (" (reabierto)" if result.get("reopened") else "")
        else:
            lead = "Formulario desplegado"
        _out_line(f"{_paint(ctx, '✅', 'green')} {lead}: {result.get('form_id')}")
        _out_line(f"  URL: {result.get('url')}")
        if result.get("local_url"):
            _out_line(f"  URL local: {result.get('local_url')}")
        state = result.get("state") if isinstance(result.get("state"), Mapping) else {}
        if state.get("max_uses") == 0:
            _out_line("  Usos: ilimitados")
        else:
            _out_line(
                f"  Usos disponibles: {state.get('uses_remaining')} de {state.get('max_uses')}"
            )
        _out_line(f"  JSON: {result.get('json_url')}")
        _out_line(f"  Respuestas: {result.get('responses_url')}")
        _out_line(f"  Directorio: {result.get('form_dir')}")
        ids = result.get("message_ids") or []
        _out_line(
            f"  Enviado a Telegram: {len(ids)} mensaje(s)"
            + (f" (id {ids[-1]})" if ids else "")
            + (" · botón de mini app incluido" if webapp_button else "")
        )
        if result.get("reopened"):
            _out_line("  El ciclo de usos se reinició y las respuestas anteriores se conservan.")

    _emit(ctx, result, human)
    return EXIT_OK


# ---------------------------------------------------------------------------
# Comandos: notificaciones, inbox, historial
# ---------------------------------------------------------------------------
def _cmd_notify(ctx: _Ctx, args: argparse.Namespace) -> int:
    formats = _require_module("formats")
    kind = str(args.kind)
    title = getattr(args, "title", None) or _NOTIFY_TITLES[ctx.locale].get(kind, kind)
    details: dict[str, Any] = {}
    for raw in getattr(args, "details", []) or []:
        text = str(raw)
        if "=" not in text:
            raise UsageError(f"--details espera K=V; recibido {text!r}.")
        key, value = text.split("=", 1)
        key = key.strip()
        if not key:
            raise UsageError(f"--details tiene una clave vacia: {text!r}.")
        details[key] = value.strip()
    duration = getattr(args, "duration", None)
    attach: Path | None = None
    file_arg = getattr(args, "file", None)
    if file_arg:
        attach = _resolve_user_path(ctx, str(file_arg))
        if not attach.is_file():
            raise UsageError(f"Archivo adjunto no encontrado: {file_arg}")
    _require_linked(ctx)
    try:
        message = formats.notify_message(
            ctx.settings,
            kind,
            title,
            body=args.text,
            details=details or None,
            duration=duration,
        )
    except Exception as exc:
        raise CliError("format", f"No se pudo componer la notificacion: {_redact(exc)}", EXIT_ERROR) from exc
    params: dict[str, Any] = {"text": message}
    if attach is not None:
        params["files"] = [
            {"path": str(attach.resolve()), "kind": _detect_media_kind(attach) or "document"}
        ]
    ctx.progress("Enviando notificacion...")
    data = _ipc_call(ctx, Op.SEND, params, timeout=max(120.0, _request_timeout(ctx) * 2))
    message_ids = data.get("message_ids")
    if not isinstance(message_ids, list):
        single = data.get("message_id")
        message_ids = [single] if single is not None else []
    payload = {
        "ok": True,
        "kind": kind,
        "message_ids": message_ids,
        "sent_at": data.get("sent_at"),
    }

    def human() -> None:
        _out_line(
            f"{_paint(ctx, '✅', 'green')} Notificacion '{kind}' enviada "
            f"({len(message_ids)} mensaje(s))."
        )

    _emit(ctx, payload, human)
    return EXIT_OK


def _cmd_inbox(ctx: _Ctx, args: argparse.Namespace) -> int:
    subcommand = getattr(args, "inbox_command", None)
    if subcommand == "list":
        return _cmd_inbox_list(ctx, args)
    if subcommand == "get":
        return _cmd_inbox_get(ctx, args)
    if subcommand == "wait":
        return _cmd_inbox_wait(ctx, args)
    raise UsageError("`tgc inbox` requiere un subcomando: list, get o wait.")


def _cmd_inbox_list(ctx: _Ctx, args: argparse.Namespace) -> int:
    _require_linked(ctx)
    limit = max(1, min(200, int(getattr(args, "limit", 20) or 20)))
    params: dict[str, Any] = {
        "limit": limit,
        "type": str(getattr(args, "type", "all") or "all"),
    }
    if getattr(args, "unread", False):
        params["unread"] = True
    data = _ipc_call(ctx, Op.INBOX_LIST, params, timeout=20.0)
    items = data.get("items") if isinstance(data.get("items"), list) else []
    messages = [item for item in items if isinstance(item, Mapping) and item.get("type") == "message"]
    files = [item for item in items if not (isinstance(item, Mapping) and item.get("type") == "message")]
    payload = {
        "ok": True,
        "items": items,
        "count": int(data.get("count") or len(items)),
        "unread": int(data.get("unread") or 0),
        "messages": len(messages),
        "files": len(files),
    }

    def human() -> None:
        if not items:
            _out_line("La bandeja de entrada esta vacia.")
            return
        if messages:
            _out_line(f"Mensajes recibidos ({len(messages)}):")
            for item in messages:
                _out_line(f"  {_format_inbox_item(item)}")
        if files:
            _out_line(f"Archivos recibidos ({len(files)}):")
            for item in files:
                _out_line(f"  {_format_inbox_item(item)}")
        if payload["unread"]:
            _out_line(_paint(ctx, f"  {payload['unread']} mensaje(s) sin leer.", "dim"))

    _emit(ctx, payload, human)
    return EXIT_OK


def _cmd_inbox_get(ctx: _Ctx, args: argparse.Namespace) -> int:
    _require_linked(ctx)
    data = _ipc_call(ctx, Op.INBOX_GET, {"id": args.id}, timeout=20.0)
    item = data.get("item")
    if not isinstance(item, Mapping):
        item = data if isinstance(data, Mapping) else {}
    payload = {"ok": True, "item": item, "read": bool(data.get("read"))}

    def human() -> None:
        _out_line(_format_inbox_item(item))
        text = str(item.get("text") or "")
        if text:
            _out_line("")
            _out_line(text)
        reply = item.get("reply_to")
        if isinstance(reply, Mapping):
            target = reply.get("text") or f"mensaje {reply.get('message_id')}"
            _out_line(_paint(ctx, f"  responde a: {_clip(str(target), 60)}", "dim"))
        for attached in item.get("files") or []:  # type: ignore[union-attr]
            if not isinstance(attached, Mapping):
                continue
            where = attached.get("path") or attached.get("download_error") or "(no descargado)"
            _out_line(f"  adjunto: {attached.get('name') or attached.get('kind') or '?'} → {where}")
        if payload["read"]:
            _out_line(_paint(ctx, "  (mensaje marcado como leido)", "dim"))
        if not text and item.get("type") != "message":
            for key in ("path", "file_name", "mime_type", "file_size", "received_at", "ts"):
                if item.get(key) not in (None, ""):
                    _out_line(f"  {key}: {item[key]}")

    _emit(ctx, payload, human)
    return EXIT_OK


def _cmd_inbox_wait(ctx: _Ctx, args: argparse.Namespace) -> int:
    _require_linked(ctx)
    params: dict[str, Any] = {}
    raw_timeout = getattr(args, "timeout", None)
    if raw_timeout is not None:
        try:
            timeout = float(raw_timeout)
        except (TypeError, ValueError):
            raise UsageError("--timeout invalido.") from None
        if timeout <= 0:
            raise UsageError("--timeout debe ser mayor que 0.")
        params["timeout"] = min(timeout, MESSAGE_WAIT_MAX)
    effective = float(params.get("timeout") or MESSAGE_WAIT_DEFAULT)
    ctx.progress(f"Esperando mensajes del owner (hasta {int(effective)} s)...")
    data = _ipc_call(ctx, Op.MESSAGE_WAIT, params, timeout=effective + 30.0)
    item = data.get("item")
    timed_out = bool(data.get("timed_out")) or not isinstance(item, Mapping)
    payload = {
        "ok": True,
        "timed_out": timed_out,
        "item": dict(item) if isinstance(item, Mapping) else None,
    }

    def human() -> None:
        if timed_out:
            _out_line(
                f"{_paint(ctx, '⌛', 'yellow')} Sin mensajes nuevos (timeout de {int(effective)} s)."
            )
            return
        message = payload["item"] or {}
        _out_line(f"{_paint(ctx, '📨', 'green')} Mensaje del owner:")
        _out_line(f"  {_format_inbox_item(message)}")
        text = str(message.get("text") or "")
        if text:
            _out_line("")
            _out_line(text)
        reply = message.get("reply_to")
        if isinstance(reply, Mapping):
            target = reply.get("text") or f"mensaje {reply.get('message_id')}"
            _out_line(_paint(ctx, f"  responde a: {_clip(str(target), 60)}", "dim"))
        for attached in message.get("files") or []:
            if not isinstance(attached, Mapping):
                continue
            where = attached.get("path") or attached.get("download_error") or "(no descargado)"
            _out_line(f"  adjunto: {attached.get('name') or attached.get('kind') or '?'} → {where}")

    _emit(ctx, payload, human)
    return EXIT_TIMEOUT if timed_out else EXIT_OK


def _format_inbox_item(item: Any) -> str:
    if not isinstance(item, Mapping):
        return str(item)
    ident = item.get("id")
    prefix = f"[{ident}] " if ident else ""
    when = _format_ts(item.get("received_at") or item.get("ts") or item.get("created_at"))
    if str(item.get("type") or "") == "message" or item.get("kind") == "message":
        text = str(item.get("text") or "").replace("\n", " ").strip()
        clip = _clip(text, 80) if text else "(sin texto)"
        attachments = item.get("files") or []
        extra = f" · {len(attachments)} adjunto(s)" if attachments else ""
        unread = " · sin leer" if item.get("unread") else ""
        reply = item.get("reply_to")
        reply_txt = ""
        if isinstance(reply, Mapping):
            target = reply.get("text") or f"mensaje {reply.get('message_id')}"
            reply_txt = f" · responde a: {_clip(str(target), 40)}"
        return f"{prefix}💬 {clip}{extra}{reply_txt}{unread} — {when}"
    name = item.get("file_name") or item.get("name") or item.get("id") or "?"
    kind = item.get("kind") or "file"
    size = item.get("file_size") or item.get("size")
    size_txt = f", {_human_bytes(size)}" if size else ""
    return f"{prefix}{name} ({kind}{size_txt}) — {when}"


def _cmd_history(ctx: _Ctx, args: argparse.Namespace) -> int:
    _require_linked(ctx)
    limit = max(1, int(getattr(args, "limit", 50) or 50))
    data = _ipc_call(ctx, Op.HISTORY, {"limit": limit}, timeout=20.0)
    items = data.get("items")
    if not isinstance(items, list):
        items = []
    payload = {"ok": True, "items": items, "count": len(items)}

    def human() -> None:
        if not items:
            _out_line("El historial esta vacio.")
            return
        for record in items:
            if not isinstance(record, Mapping):
                _out_line(f"  {record}")
                continue
            direction = "←" if str(record.get("direction") or "out") == "in" else "→"
            kind = record.get("kind") or "message"
            text = record.get("text") or record.get("file_path") or ""
            _out_line(
                f"  {_format_ts(record.get('ts'))} {direction} {kind}: {_clip(text)}"
                + (f" [error: {_redact(record.get('error'))}]" if record.get("error") else "")
            )

    _emit(ctx, payload, human)
    return EXIT_OK


# ---------------------------------------------------------------------------
# Comandos: config, commands
# ---------------------------------------------------------------------------
_CONFIG_SECTIONS = ("security", "ui", "actions")


def _settings_field_types() -> dict[str, Any]:
    protocol = _require_module("protocol")
    return {
        "security": protocol.SecuritySettings,
        "ui": protocol.UISettings,
        "actions": protocol.ActionsSettings,
    }


def _get_setting(settings: Any, key: str) -> Any:
    data = settings.to_dict()
    node: Any = data
    for part in key.split("."):
        if not part:
            raise UsageError("Clave de configuracion vacia.")
        if isinstance(node, Mapping) and part in node:
            node = node[part]
        else:
            raise UsageError(f"Clave de configuracion desconocida: {key}")
    return node


def _coerce_value(raw: str, *, target_type: str | None = None, current: Any = None) -> Any:
    text = str(raw)
    lowered = text.strip().lower()
    if target_type == "bool":
        if lowered in _TRUTHY:
            return True
        if lowered in _FALSY:
            return False
        raise UsageError(f"Valor booleano invalido: {raw!r} (usa true/false).")
    if target_type == "int":
        try:
            return int(text.strip())
        except ValueError as exc:
            raise UsageError(f"Valor entero invalido: {raw!r}") from exc
    if target_type == "float":
        try:
            return float(text.strip())
        except ValueError as exc:
            raise UsageError(f"Valor numerico invalido: {raw!r}") from exc
    if target_type == "list_int":
        values: list[Any]
        stripped = text.strip()
        if stripped.startswith("["):
            try:
                values = list(json.loads(stripped))
            except json.JSONDecodeError as exc:
                raise UsageError(f"Lista JSON invalida: {raw!r}") from exc
        else:
            values = [piece for piece in stripped.split(",") if piece.strip()]
        try:
            return [int(value) for value in values]
        except (TypeError, ValueError) as exc:
            raise UsageError(f"Lista de enteros invalida: {raw!r}") from exc
    # Sin tipo declarado: inferir por el valor actual o por JSON.
    if isinstance(current, bool):
        return _coerce_value(raw, target_type="bool")
    if isinstance(current, int):
        return _coerce_value(raw, target_type="int")
    if isinstance(current, float):
        return _coerce_value(raw, target_type="float")
    if isinstance(current, str):
        return text
    if isinstance(current, list):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return parsed
        except json.JSONDecodeError:
            pass
        return [piece.strip() for piece in text.split(",") if piece.strip()]
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def _set_setting(settings: Any, key: str, raw: str) -> Any:
    parts = key.split(".")
    root = parts[0]
    if root == "log_level":
        if len(parts) != 1:
            raise UsageError("log_level no admite subclaves.")
        level = str(raw).strip().lower()
        if level not in ("debug", "info", "warning", "error", "critical"):
            raise UsageError("log_level debe ser debug|info|warning|error|critical.")
        settings.log_level = level
        return level
    if root == "defaults":
        if len(parts) < 2:
            raise UsageError("Usa defaults.<nombre> (ej. defaults.ask_timeout).")
        name = ".".join(parts[1:])
        value = _coerce_value(raw)
        settings.defaults[name] = value
        return value
    if root == "templates":
        if len(parts) < 2:
            raise UsageError("Usa templates.<nombre> (ej. templates.done).")
        name = ".".join(parts[1:])
        settings.templates[name] = str(raw)
        return str(raw)
    sections = _settings_field_types()
    if root in sections:
        if len(parts) != 2:
            raise UsageError(f"Usa {root}.<campo>.")
        field_name = parts[1]
        cls = sections[root]
        fields = {field.name: field for field in dataclasses.fields(cls)}
        if field_name not in fields:
            valid = ", ".join(sorted(fields))
            raise UsageError(f"Clave desconocida {root}.{field_name} (validas: {valid}).")
        section = getattr(settings, root)
        annotation = fields[field_name].type
        annotation_text = str(annotation)
        if "bool" in annotation_text:
            target = "bool"
        elif "list[int]" in annotation_text:
            target = "list_int"
        elif "float" in annotation_text:
            target = "float"
        elif "int" in annotation_text:
            target = "int"
        elif "str" in annotation_text:
            target = "str"
        else:
            target = None
        if target == "str":
            value: Any = str(raw)
        else:
            value = _coerce_value(raw, target_type=target, current=getattr(section, field_name))
        setattr(section, field_name, value)
        return value
    raise UsageError(f"Clave de configuracion desconocida: {key}")


def _cmd_config(ctx: _Ctx, args: argparse.Namespace) -> int:
    subcommand = getattr(args, "config_command", None)
    if subcommand == "show":
        return _cmd_config_show(ctx, args)
    if subcommand == "get":
        return _cmd_config_get(ctx, args)
    if subcommand == "set":
        return _cmd_config_set(ctx, args)
    raise UsageError("`tgc config` requiere un subcomando: show, get o set.")


def _cmd_config_show(ctx: _Ctx, args: argparse.Namespace) -> int:
    paths = ctx.paths
    settings = ctx.settings
    payload = {"ok": True, "settings": settings.to_dict(), "home": str(paths.root)}

    def human() -> None:
        _out_line(_paint(ctx, f"Configuracion de {paths.root}", "bold"))
        _out_line(_json_dumps({"version": 1, **settings.to_dict()}))

    _emit(ctx, payload, human)
    return EXIT_OK


def _cmd_config_get(ctx: _Ctx, args: argparse.Namespace) -> int:
    value = _get_setting(ctx.settings, args.key)
    payload = {"ok": True, "key": args.key, "value": value}

    def human() -> None:
        if isinstance(value, (dict, list)):
            _out_line(_json_dumps(value))
        elif isinstance(value, bool):
            _out_line("true" if value else "false")
        else:
            _out_line(str(value))

    _emit(ctx, payload, human)
    return EXIT_OK


def _cmd_config_set(ctx: _Ctx, args: argparse.Namespace) -> int:
    config = _require_module("config")
    paths = ctx.paths
    settings = ctx.settings
    value = _set_setting(settings, args.key, args.value)
    try:
        config.save_settings(paths, settings)
    except Exception as exc:
        raise CliError("config", f"No se pudo guardar la configuracion: {_redact(exc)}", EXIT_ERROR) from exc
    payload = {
        "ok": True,
        "key": args.key,
        "value": value,
        "settings_file": str(paths.settings_file),
    }

    def human() -> None:
        shown = _json_dumps(value) if isinstance(value, (dict, list)) else str(value).lower() if isinstance(value, bool) else str(value)
        _out_line(f"{_paint(ctx, '✅', 'green')} {args.key} = {shown}")

    _emit(ctx, payload, human)
    return EXIT_OK


def _cmd_commands(ctx: _Ctx, args: argparse.Namespace) -> int:
    _require_linked(ctx)
    commands = _DEFAULT_BOT_COMMANDS.get(ctx.locale, _DEFAULT_BOT_COMMANDS["es"])
    ctx.progress("Publicando comandos del bot...")
    _ipc_call(ctx, Op.SET_COMMANDS, {"commands": commands}, timeout=20.0)
    payload = {"ok": True, "commands": commands, "count": len(commands)}

    def human() -> None:
        _out_line(f"{_paint(ctx, '✅', 'green')} Comandos del bot actualizados ({len(commands)}):")
        for item in commands:
            _out_line(f"  /{item['command']} — {item['description']}")

    _emit(ctx, payload, human)
    return EXIT_OK


# ---------------------------------------------------------------------------
# Dispatch y main
# ---------------------------------------------------------------------------
_HANDLERS: dict[str, Callable[[_Ctx, argparse.Namespace], int]] = {
    "set": _cmd_set,
    "login": _cmd_login,
    "logout": _cmd_logout,
    "setup-app": _cmd_setup_app,
    "link": _cmd_link,
    "unlink": _cmd_unlink,
    "status": _cmd_status,
    "doctor": _cmd_doctor,
    "probe": _cmd_probe,
    "server": _cmd_server,
    "serve": _cmd_serve,
    "stop": _cmd_stop,
    "logs": _cmd_logs,
    "send": _cmd_send,
    "screenshot": _cmd_screenshot,
    "display": _cmd_display,
    "ask": _cmd_ask,
    "wait": _cmd_wait,
    "cancel": _cmd_cancel,
    "pending": _cmd_pending,
    "menu": _cmd_menu,
    "form": _cmd_form,
    "webform": _cmd_webform,
    "notify": _cmd_notify,
    "inbox": _cmd_inbox,
    "history": _cmd_history,
    "config": _cmd_config,
    "commands": _cmd_commands,
    "capabilities": _cmd_capabilities,
    "skill": _cmd_skill,
    "version": _cmd_version,
}


def _resolve_handler(args: argparse.Namespace) -> Callable[[_Ctx, argparse.Namespace], int]:
    command = getattr(args, "command", None)
    if not command:
        raise UsageError("Falta un comando. Usa `tgc --help` para ver los disponibles.")
    if command == "inbox" and not getattr(args, "inbox_command", None):
        raise UsageError("`tgc inbox` requiere un subcomando: list, get o wait.")
    if command == "set" and not getattr(args, "set_command", None):
        raise UsageError("`tgc set` requiere un subcomando: token o api-base.")
    if command == "config" and not getattr(args, "config_command", None):
        raise UsageError("`tgc config` requiere un subcomando: show, get o set.")
    if command == "probe" and not getattr(args, "probe_command", None):
        raise UsageError("`tgc probe` requiere un subcomando: token o session.")
    handler = _HANDLERS.get(str(command))
    if handler is None:
        raise UsageError(f"Comando desconocido: {command}")
    return handler


def _scan_argv(raw: Sequence[str]) -> dict[str, Any]:
    """Detecta opciones globales incluso cuando argparse aun no ha parseado."""
    found: dict[str, Any] = {
        "json": False,
        "no_color": False,
        "no_daemon": False,
        "home": None,
        "locale": None,
    }
    flags = {"--json": "json", "--no-color": "no_color", "--no-daemon": "no_daemon"}
    index = 0
    while index < len(raw):
        token = str(raw[index])
        name, sep, inline_value = token.partition("=")
        if name in flags:
            found[flags[name]] = True
        elif name == "--home":
            if sep:
                found["home"] = inline_value
            elif index + 1 < len(raw):
                found["home"] = str(raw[index + 1])
                index += 1
        elif name == "--locale":
            if sep:
                found["locale"] = inline_value
            elif index + 1 < len(raw):
                found["locale"] = str(raw[index + 1])
                index += 1
        index += 1
    return found


def _error_ctx(raw: Sequence[str]) -> _Ctx:
    scanned = _scan_argv(raw)
    json_mode = bool(scanned["json"]) or _env_truthy(ENV_JSON)
    args = argparse.Namespace(
        home=scanned["home"],
        locale=scanned["locale"],
        no_color=bool(scanned["no_color"]),
        no_daemon=bool(scanned["no_daemon"]),
    )
    return _Ctx(args, json_mode=json_mode)


# Flag interno de arranque del daemon congelado. Debe coincidir con
# ``transport.DAEMON_BOOTSTRAP_ARG`` (lo verifica ``tests/test_frozen.py``).
# No se registra en argparse a proposito: es el contrato interno CLI <-> EXE,
# no un comando para personas ni agentes, y por eso no aparece en ``--help``
# ni en ``capabilities``.
DAEMON_BOOTSTRAP_ARG = "__daemon-bootstrap"


def _is_daemon_bootstrap(raw: Sequence[str]) -> bool:
    """¿Este argv es el relanzamiento interno del daemon (solo el flag)?"""
    return len(raw) == 1 and raw[0] == DAEMON_BOOTSTRAP_ARG


def _run_daemon_bootstrap() -> int:
    """Entra como daemon en el proceso actual (solo lo usa el EXE congelado).

    Imports perezosos: el camino normal del CLI no paga el import del daemon y
    aqui no hace falta parser ni superficie publica.
    """
    from .config import Paths
    from .daemon import run_daemon

    return int(run_daemon(Paths()) or 0)


def main(argv: Sequence[str] | None = None) -> int:
    """Punto de entrada ``tgc`` / ``python -m telegram_cli``."""
    _reconfigure_stdio()
    raw = [str(item) for item in (list(argv) if argv is not None else sys.argv[1:])]
    if _is_daemon_bootstrap(raw):
        # Antes de argparse: el EXE congelado se relanza a si mismo como daemon
        # (ver transport._daemon_command y docs/RELEASES.md).
        return _run_daemon_bootstrap()
    try:
        parser = build_parser()
        args = parser.parse_args(raw)
    except UsageError as exc:
        ctx = _error_ctx(raw)
        code = _emit_error(ctx, "usage", str(exc), EXIT_USAGE)
        _err_line("Pista: usa `tgc --help` para ver los comandos y opciones.")
        return code
    except SystemExit as exc:  # --help / --version de argparse
        try:
            return int(exc.code or 0)
        except (TypeError, ValueError):
            return EXIT_OK

    json_mode = bool(getattr(args, "json", False)) or _env_truthy(ENV_JSON)
    ctx = _Ctx(args, json_mode=json_mode)

    if not getattr(args, "command", None):
        if ctx.json_mode:
            return _emit_error(ctx, "usage", "Falta un comando. Usa `tgc --help`.", EXIT_USAGE)
        parser.print_help()
        _out_line()
        return EXIT_OK

    try:
        handler = _resolve_handler(args)
        code = handler(ctx, args)
        try:
            return int(code)
        except (TypeError, ValueError):
            return EXIT_OK
    except KeyboardInterrupt:
        if ctx.json_mode:
            _write_json({"ok": False, "error": {"code": "interrupted", "message": "Operacion interrumpida por el usuario."}})
        _err_line("Operacion interrumpida por el usuario.")
        return 130
    except UsageError as exc:
        code = _emit_error(ctx, "usage", str(exc), EXIT_USAGE)
        _err_line("Pista: usa `tgc --help` para ver los comandos y opciones.")
        return code
    except CliError as exc:
        return _emit_error(ctx, exc.code, exc.message, exc.exit_code)
    except BrokenPipeError:
        return EXIT_OK
    except Exception as exc:  # noqa: BLE001 - frontera del CLI
        if _env_truthy("TGC_DEBUG"):
            traceback.print_exc()
        mapped_code, message, exit_code = _classify(exc)
        return _emit_error(ctx, mapped_code, message, exit_code)
    finally:
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.flush()
            except (BrokenPipeError, OSError, ValueError):
                pass


if __name__ == "__main__":  # pragma: no cover - ejecucion directa
    raise SystemExit(main())
