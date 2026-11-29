"""Estado local de ``telegram-cli`` bajo ``Paths.root``.

Reglas que implementa este modulo:

* ``TGC_HOME`` manda sobre ``~/.telegram-cli`` (los tests siempre usan un tmp).
* Escrituras atomicas (``tempfile`` + ``os.replace``) para no dejar JSON a
  medias si el proceso muere; permisos ``0600`` en ``link.json``,
  ``settings.json`` y ``key`` (en POSIX).
* Lectura tolerante: un JSON corrupto no rompe el CLI, devuelve el default.
* Lock de instancia unica con ``msvcrt`` (Windows) o ``fcntl`` (POSIX).

Nada de este modulo hace I/O al importarse.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from pathlib import Path
from types import TracebackType
from typing import Any, Iterator

from . import errors
from .protocol import ENV_HOME, LinkInfo, Settings

__all__ = [
    "Paths",
    "ConfigError",
    "resolve_home",
    "load_link",
    "save_link",
    "load_settings",
    "save_settings",
    "load_state",
    "save_state",
    "atomic_write_json",
    "read_json",
    "file_lock",
    "pid_alive",
]

log = logging.getLogger(__name__)

# Alias para que ``from telegram_cli.config import ConfigError`` funcione igual
# que la definicion de la seccion 1 del contrato.
ConfigError = errors.ConfigError

DEFAULT_HOME_DIRNAME = ".telegram-cli"
_MISSING = object()


# ---------------------------------------------------------------------------
# Rutas
# ---------------------------------------------------------------------------
def resolve_home(home: str | os.PathLike[str] | None = None) -> Path:
    """Resuelve el home del estado: ``TGC_HOME`` > ``~/.telegram-cli``.

    Un ``home`` explicito tiene prioridad sobre el entorno (util para tests).
    """
    if home is not None:
        raw = os.fspath(home)
    else:
        raw = os.environ.get(ENV_HOME) or ""
    if raw:
        return Path(os.path.expandvars(os.path.expanduser(str(raw)))).resolve()
    return Path(os.path.expanduser(f"~/{DEFAULT_HOME_DIRNAME}")).resolve()


class Paths:
    """Todas las rutas de estado del producto, derivadas de un unico root."""

    def __init__(self, home: str | os.PathLike[str] | None = None) -> None:
        self.root: Path = resolve_home(home)
        self.link_file: Path = self.root / "link.json"
        self.settings_file: Path = self.root / "settings.json"
        self.state_file: Path = self.root / "state.json"
        self.key_file: Path = self.root / "key"
        self.history_file: Path = self.root / "history.jsonl"
        self.inbox_dir: Path = self.root / "inbox"
        self.logs_dir: Path = self.root / "logs"
        self.runtime_dir: Path = self.root / "runtime"
        self.pairing_dir: Path = self.root / "pairing"
        self.lock_file: Path = self.root / "tgc.lock"
        self.daemon_info_file: Path = self.runtime_dir / "daemon.json"
        self.log_file: Path = self.logs_dir / "daemon.log"
        self.link_backup_file: Path = self.root / "link.bak"

    # -- utilidades ---------------------------------------------------------
    def __repr__(self) -> str:  # pragma: no cover - trivial
        return f"Paths(root={str(self.root)!r})"

    def __fspath__(self) -> str:  # pragma: no cover - conveniencia
        return str(self.root)

    def ensure(self) -> None:
        """Crea los directorios necesarios de forma idempotente.

        En POSIX los directorios propios se crean con permisos ``0700`` (el
        contenido incluye el token cifrado y la clave local).
        """
        dirs = (self.root, self.inbox_dir, self.logs_dir, self.runtime_dir, self.pairing_dir)
        for directory in dirs:
            mkdir_private(directory)

    def resolve(self, *parts: str | os.PathLike[str]) -> Path:
        """Resuelve un path relativo al home (o devuelve el absoluto tal cual)."""
        if not parts:
            return self.root
        first = parts[0]
        joined = Path(first, *parts[1:]) if len(parts) > 1 else Path(first)
        if joined.is_absolute():
            return joined
        return self.root / joined


def mkdir_private(path: Path, *, mode: int = 0o700) -> Path:
    """Crea ``path`` (y padres) con permisos privados cuando el SO lo permite."""
    path.mkdir(parents=True, exist_ok=True)
    _chmod_best_effort(path, mode)
    return path


def _chmod_best_effort(path: Path, mode: int) -> None:
    if os.name != "posix":
        # En Windows los permisos POSIX no aplican; no forzamos nada.
        return
    try:
        os.chmod(path, mode)
    except OSError:  # pragma: no cover - FS exoticos
        log.debug("no se pudo ajustar permisos de %s", path)


# ---------------------------------------------------------------------------
# JSON atomico y tolerante
# ---------------------------------------------------------------------------
def _replace_with_retry(tmp_path: Path, target: Path, *, attempts: int = 5) -> None:
    """``os.replace`` con reintentos cortos (antivirus/indexado en Windows)."""
    last_error: OSError | None = None
    for attempt in range(attempts):
        try:
            os.replace(tmp_path, target)
            return
        except OSError as exc:  # pragma: no cover - depende del SO
            last_error = exc
            time.sleep(0.02 * (attempt + 1))
    if last_error is not None:
        raise last_error


def atomic_write_json(path: Path, data: object, *, mode: int = 0o600) -> None:
    """Escribe ``data`` como JSON UTF-8 de forma atomica y con permisos privados."""
    path = Path(path)
    mkdir_private(path.parent)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2, sort_keys=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        _chmod_best_effort(tmp_path, mode)
        _replace_with_retry(tmp_path, path)
        _chmod_best_effort(path, mode)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def atomic_write_bytes(path: Path, data: bytes, *, mode: int = 0o600) -> None:
    """Igual que :func:`atomic_write_json` pero para bytes (clave local)."""
    path = Path(path)
    mkdir_private(path.parent)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        _chmod_best_effort(tmp_path, mode)
        _replace_with_retry(tmp_path, path)
        _chmod_best_effort(path, mode)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def read_json(path: Path, default: Any = None) -> Any:
    """Lee un JSON; devuelve ``default`` si falta, esta corrupto o no es legible."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError, UnicodeDecodeError):
        return default


# ---------------------------------------------------------------------------
# link / settings / state
# ---------------------------------------------------------------------------
def load_link(paths: Paths) -> LinkInfo:
    """Carga ``link.json``; cualquier problema devuelve un ``LinkInfo`` vacio."""
    raw = read_json(paths.link_file, default=_MISSING)
    if raw is _MISSING or not isinstance(raw, dict):
        return LinkInfo()
    try:
        return LinkInfo.from_dict(raw)
    except (TypeError, ValueError) as exc:  # pragma: no cover - defensivo
        log.warning("link.json corrupto, se ignora: %s", exc)
        return LinkInfo()


def save_link(paths: Paths, link: LinkInfo) -> None:
    """Guarda ``link.json`` de forma atomica y con permisos ``0600``."""
    atomic_write_json(paths.link_file, link.to_dict(), mode=0o600)


def load_settings(paths: Paths) -> Settings:
    """Carga ``settings.json`` tolerando corrupcion."""
    raw = read_json(paths.settings_file, default=_MISSING)
    if raw is _MISSING or not isinstance(raw, dict):
        return Settings()
    try:
        return Settings.from_dict(raw)
    except (TypeError, ValueError) as exc:  # pragma: no cover - defensivo
        log.warning("settings.json corrupto, se usa el default: %s", exc)
        return Settings()


def save_settings(paths: Paths, settings: Settings) -> None:
    """Guarda ``settings.json`` de forma atomica y con permisos ``0600``."""
    atomic_write_json(paths.settings_file, settings.to_dict(), mode=0o600)


_STATE_DEFAULTS: dict[str, Any] = {
    "update_offset": 0,
    "msg_map": {},
    "asks": {},
    "inbox": [],
    "last_update_at": None,
}


def load_state(paths: Paths) -> dict[str, Any]:
    """Carga ``state.json`` garantizando las claves conocidas y sus tipos."""
    raw = read_json(paths.state_file, default=None)
    state: dict[str, Any] = {}
    if isinstance(raw, dict):
        state = dict(raw)
    for key, default in _STATE_DEFAULTS.items():
        if key not in state:
            state[key] = dict(default) if isinstance(default, dict) else (
                list(default) if isinstance(default, list) else default
            )
    # Normalizacion defensiva de tipos.
    try:
        state["update_offset"] = int(state.get("update_offset") or 0)
    except (TypeError, ValueError):
        state["update_offset"] = 0
    for key in ("msg_map", "asks"):
        if not isinstance(state.get(key), dict):
            state[key] = {}
    if not isinstance(state.get("inbox"), list):
        state["inbox"] = []
    last = state.get("last_update_at")
    if last is not None:
        try:
            state["last_update_at"] = float(last)
        except (TypeError, ValueError):
            state["last_update_at"] = None
    return state


def save_state(paths: Paths, state: dict[str, Any]) -> None:
    """Guarda ``state.json`` de forma atomica y con permisos ``0600``."""
    atomic_write_json(paths.state_file, state, mode=0o600)


# ---------------------------------------------------------------------------
# Lock de instancia y deteccion de procesos
# ---------------------------------------------------------------------------
class _FileLock:
    """Lock exclusivo entre procesos sobre ``Paths.lock_file``."""

    def __init__(self, path: Path, timeout: float = 0.0) -> None:
        self.path = Path(path)
        self.timeout = max(0.0, float(timeout))
        self._handle: Any = None
        self._locked = False

    def __enter__(self) -> "_FileLock":
        mkdir_private(self.path.parent)
        self._handle = open(self.path, "a+b")
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                self._acquire()
            except OSError:
                if time.monotonic() >= deadline:
                    self._close_handle()
                    raise errors.ConfigError(
                        f"ya hay otro proceso usando {self.path.parent} "
                        f"(lock ocupado: {self.path.name})",
                        hint="si estás seguro de que no hay otro `tgc` corriendo, "
                        "borrá el archivo de lock",
                    )
                time.sleep(0.05)
                continue
            self._locked = True
            return self

    def _acquire(self) -> None:
        handle = self._handle
        if handle is None:  # pragma: no cover - defensivo
            raise OSError("lock sin archivo")
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            if os.fstat(handle.fileno()).st_size == 0:
                handle.write(b"\0")
                handle.flush()
                handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _release(self) -> None:
        handle = self._handle
        if handle is None or not self._locked:
            return
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:  # pragma: no cover - el SO ya lo libero
            pass
        finally:
            self._locked = False

    def _close_handle(self) -> None:
        if self._handle is not None:
            try:
                self._handle.close()
            except OSError:  # pragma: no cover
                pass
            self._handle = None

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool:
        self._release()
        self._close_handle()
        return False


def file_lock(paths: Paths, *, timeout: float = 0.0) -> _FileLock:
    """Devuelve un context manager con lock exclusivo del home.

    Por defecto es no bloqueante: si otro proceso lo tiene se lanza
    :class:`ConfigError` de inmediato. ``timeout`` permite esperar un poco.
    """
    return _FileLock(paths.lock_file, timeout=timeout)


def pid_alive(pid: int | None) -> bool:
    """``True`` si el proceso ``pid`` sigue vivo (best effort, sin senales)."""
    if pid is None:
        return False
    try:
        value = int(pid)
    except (TypeError, ValueError):
        return False
    if value <= 0:
        return False
    if value == os.getpid():
        return True
    if os.name == "nt":
        return _pid_alive_windows(value)
    try:
        os.kill(value, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _pid_alive_windows(pid: int) -> bool:
    """Deteccion de proceso en Windows via ``kernel32`` (sin matarlo)."""
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        process_query_limited_information = 0x1000
        still_active = 259
        handle = kernel32.OpenProcess(
            process_query_limited_information, False, int(pid)
        )
        if not handle:
            # ERROR_ACCESS_DENIED = el proceso existe pero no lo podemos abrir.
            return ctypes.get_last_error() == 5
        try:
            exit_code = wintypes.DWORD()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == still_active
            return True
        finally:
            kernel32.CloseHandle(handle)
    except Exception:  # pragma: no cover - sin ctypes/kernel32
        return False


def iter_lock_holders(paths: Paths) -> Iterator[int]:  # pragma: no cover - reservado
    """Compatibilidad futura: el lock no guarda el pid del tenedor."""
    yield from ()
