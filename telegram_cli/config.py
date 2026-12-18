"""Estado local de ``telegram-cli`` bajo ``Paths.root`` (layout v1.1).

Almacenamiento separado en dos piezas (peticion del usuario en v1.1):

* ``key.token`` → **token del bot** (lo escribe ``tgc set token``). Texto plano
  con permisos ``0600`` por defecto (mismo modelo que ``~/.ssh`` o
  ``~/.aws/credentials``); si el contenido empieza por ``{`` se interpreta como
  blob cifrado ``{"v":1,"alg":"aes-256-gcm","nonce":...,"data":...}``.
* ``secrets.json`` → **sesion / cuenta de destino** (la escribe ``tgc login``)
  mas ``api_base`` y el pairing en curso. **NUNCA** contiene el token.
* ``key`` → clave local de 32 B (solo si algo va cifrado).
* ``link.json`` → layout **legacy** v1.0; ``migrate_legacy`` lo convierte al
  layout nuevo y lo renombra a ``link.json.migrated`` (idempotente).

``load_link``/``save_link`` siguen existiendo como **vista compuesta** (un
``LinkInfo`` con ``token_enc`` + ``owner`` + ``pairing``) para no tocar los
consumidores internos (daemon/linker/cli), delegando en los archivos nuevos.

Reglas generales:

* ``TGC_HOME`` manda sobre ``~/.tgc`` (los tests siempre usan un tmp). El
  parametro explicito ``home`` manda sobre ambos.
* Escrituras atomicas (``tempfile`` + ``os.replace``) y permisos ``0600``.
* Lectura tolerante: un JSON corrupto no rompe el CLI.
* Import de ``crypto`` **perezoso dentro de funciones** (config <-> crypto tiene
  ciclo si se importa a nivel de modulo).
* Nada de I/O al importarse el modulo.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from types import TracebackType
from typing import Any, Iterator, Mapping

from . import errors
from .protocol import (
    API_BASE_DEFAULT,
    ENV_HOME,
    LinkInfo,
    Owner,
    PairingState,
    Settings,
    from_dict,
    now,
    to_dict,
)

__all__ = [
    "Paths",
    "ConfigError",
    "DEFAULT_HOME_DIRNAME",
    "LEGACY_HOME_DIRNAME",
    "ENV_LEGACY_HOME",
    "resolve_home",
    # v1.4 variables de archivos y capturas
    "expand_variables",
    "resolve_user_path",
    # v1.1 credenciales separadas
    "load_token",
    "save_token",
    "delete_token",
    "token_fingerprint",
    "token_encrypted",
    "load_secrets",
    "save_secrets",
    "session_summary",
    "migrate_legacy",
    "backup_credentials",
    # vista compuesta compatible
    "load_link",
    "save_link",
    # utilidades de estado
    "load_settings",
    "save_settings",
    "load_state",
    "save_state",
    "atomic_write_json",
    "atomic_write_bytes",
    "read_json",
    "file_lock",
    "pid_alive",
    "mkdir_private",
]

log = logging.getLogger(__name__)

# Alias para que ``from telegram_cli.config import ConfigError`` funcione igual
# que la definicion de la seccion 1 del contrato.
ConfigError = errors.ConfigError

DEFAULT_HOME_DIRNAME = ".tgc"
LEGACY_HOME_DIRNAME = ".telegram-cli"
ENV_LEGACY_HOME = "TGC_LEGACY_HOME"

_MISSING = object()
_TOKEN_ENC_ALG = "aes-256-gcm"
_TOKEN_PLAIN_ALG = "plain-b64"


# ---------------------------------------------------------------------------
# Rutas
# ---------------------------------------------------------------------------
def resolve_home(home: str | os.PathLike[str] | None = None) -> Path:
    """Resuelve el home del estado: ``home`` > ``TGC_HOME`` > ``~/.tgc``."""
    if home is not None:
        raw = os.fspath(home)
    else:
        raw = os.environ.get(ENV_HOME) or ""
    if raw:
        return Path(os.path.expandvars(os.path.expanduser(str(raw)))).resolve()
    return Path(os.path.expanduser(f"~/{DEFAULT_HOME_DIRNAME}")).resolve()


def _resolve_legacy_home() -> Path | None:
    """Home legacy de migracion (``TGC_LEGACY_HOME`` o ``~/.telegram-cli``)."""
    raw = os.environ.get(ENV_LEGACY_HOME) or ""
    if raw:
        return Path(os.path.expandvars(os.path.expanduser(str(raw)))).resolve()
    return None


class Paths:
    """Todas las rutas de estado del producto, derivadas de un unico root."""

    def __init__(self, home: str | os.PathLike[str] | None = None) -> None:
        # Se guarda de donde salio el home para decidir si es seguro leer el
        # ``~/.telegram-cli`` real durante la migracion (v1.1).
        self._explicit_home = home is not None
        self._env_home = bool(os.environ.get(ENV_HOME))
        self.root: Path = resolve_home(home)
        # -- credenciales v1.1 -------------------------------------------------
        self.token_file: Path = self.root / "key.token"
        self.secrets_file: Path = self.root / "secrets.json"
        self.legacy_link_file: Path = self.root / "link.json"
        self.backups_dir: Path = self.root / "backups"
        # -- estado general ----------------------------------------------------
        self.settings_file: Path = self.root / "settings.json"
        self.state_file: Path = self.root / "state.json"
        self.key_file: Path = self.root / "key"
        self.history_file: Path = self.root / "history.jsonl"
        self.inbox_dir: Path = self.root / "inbox"
        self.captures_dir: Path = self.root / "captures"
        self.logs_dir: Path = self.root / "logs"
        self.runtime_dir: Path = self.root / "runtime"
        self.pairing_dir: Path = self.root / "pairing"
        self.lock_file: Path = self.root / "tgc.lock"
        self.daemon_info_file: Path = self.runtime_dir / "daemon.json"
        self.log_file: Path = self.logs_dir / "daemon.log"
        # -- mini app (v1.2) ---------------------------------------------------
        self.miniapp_file: Path = self.root / "miniapp.json"
        self.forms_dir: Path = self.root / "form"
        self.tls_dir: Path = self.root / "tls"

    # -- utilidades ---------------------------------------------------------
    def __repr__(self) -> str:  # pragma: no cover - trivial
        return f"Paths(root={str(self.root)!r})"

    def __fspath__(self) -> str:  # pragma: no cover - conveniencia
        return str(self.root)

    def ensure(self) -> None:
        """Crea los directorios necesarios de forma idempotente (0700 POSIX)."""
        dirs = (
            self.root,
            self.inbox_dir,
            self.captures_dir,
            self.logs_dir,
            self.runtime_dir,
            self.pairing_dir,
            self.backups_dir,
            self.forms_dir,
            self.tls_dir,
        )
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


# -- variables de archivos ($captures, $inbox, ...) -------------------------
# Solo se expandsen variables conocidas: un $ desconocido es un error claro,
# nunca un reemplazo silencioso por cadena vacia (evita enviar el archivo
# equivocado). $$ produce un $ literal.
_VARIABLE_TARGETS: dict[str, str] = {
    "captures": "captures_dir",
    "inbox": "inbox_dir",
    "home": "root",
    "logs": "logs_dir",
    "runtime": "runtime_dir",
    "backups": "backups_dir",
    "pairing": "pairing_dir",
}
_VAR_PATTERN = re.compile(
    r"\$\$|\$\{(?P<braced>[A-Za-z_][A-Za-z0-9_]*)\}|\$(?P<bare>[A-Za-z_][A-Za-z0-9_]*)"
)


def expand_variables(value: str | os.PathLike[str], paths: Paths) -> str:
    """Sustituye variables ``$nombre``/``${nombre}`` por rutas de ``paths``.

    Variables disponibles: ``$captures``, ``$inbox``, ``$home``, ``$logs``,
    ``$runtime``, ``$backups`` y ``$pairing``. ``$$`` deja un ``$`` literal.
    Una variable desconocida levanta :class:`ConfigError` con la lista de
    variables validas.
    """
    text = os.fspath(value)

    def replace(match: re.Match[str]) -> str:
        if match.group(0) == "$$":
            return "$"
        name = (match.group("braced") or match.group("bare") or "").lower()
        attribute = _VARIABLE_TARGETS.get(name)
        if attribute is None:
            known = ", ".join("$" + key for key in _VARIABLE_TARGETS)
            raise ConfigError(f"Variable desconocida ${name}. Variables: {known}.")
        return str(getattr(paths, attribute))

    return _VAR_PATTERN.sub(replace, text)


def resolve_user_path(value: str | os.PathLike[str], paths: Paths) -> Path:
    """Resuelve una ruta de usuario: ``$vars``, ``~`` y relativa al cwd."""
    return Path(os.path.expanduser(expand_variables(value, paths)))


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


def _file_mode(path: Path) -> int | None:
    """Permisos del archivo (POSIX) o ``None`` si no aplica/no existe."""
    if os.name != "posix":
        return None
    try:
        import stat

        return stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return None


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
    """Igual que :func:`atomic_write_json` pero para bytes (token/clave)."""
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
# Token del bot (key.token)
# ---------------------------------------------------------------------------
def token_fingerprint(token: str) -> str:
    """Huella estable y no reversible del token: ``sha256:`` + 16 hex."""
    clean = str(token or "").strip()
    digest = hashlib.sha256(clean.encode("utf-8")).hexdigest()[:16]
    return f"sha256:{digest}"


def _read_token_text(paths: Paths) -> str | None:
    """Contenido crudo de ``key.token`` (sin descifrar); ``None`` si no existe."""
    try:
        text = paths.token_file.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ConfigError(f"no se pudo leer {paths.token_file}: {exc.strerror}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(
            f"{paths.token_file} no es texto UTF-8 válido",
            hint="volvé a ejecutar `tgc set token`",
        ) from exc
    text = text.strip()
    return text or None


def _token_blob(text: str) -> dict[str, Any] | None:
    """Si ``text`` parece un blob cifrado JSON, lo devuelve; si no, ``None``."""
    candidate = text.lstrip()
    if not candidate.startswith("{"):
        return None
    try:
        blob = json.loads(candidate)
    except ValueError:
        return None
    return dict(blob) if isinstance(blob, dict) else None


def token_encrypted(paths: Paths) -> bool:
    """``True`` si ``key.token`` es un blob AES-256-GCM (cifrado real)."""
    try:
        text = _read_token_text(paths)
    except ConfigError:
        return False
    if text is None:
        return False
    blob = _token_blob(text)
    return bool(blob and str(blob.get("alg") or "") == _TOKEN_ENC_ALG)


def load_token(paths: Paths) -> str | None:
    """Token del bot en claro (descifra si ``key.token`` es un blob); ``None`` si no hay."""
    text = _read_token_text(paths)
    if text is None:
        return None
    blob = _token_blob(text)
    if blob is None:
        if text.lstrip().startswith("{"):
            raise ConfigError(
                f"{paths.token_file.name} parece un blob cifrado pero es JSON inválido",
                hint="volvé a ejecutar `tgc set token`",
            )
        return text
    from . import crypto  # import perezoso: evita el ciclo config <-> crypto

    try:
        return crypto.decrypt_secret(paths, blob)
    except errors.TgcError as exc:
        raise ConfigError(
            f"no se pudo descifrar {paths.token_file.name}",
            hint="volvé a ejecutar `tgc set token` (o revisá que exista `key`)",
        ) from exc


def save_token(
    paths: Paths,
    token: str,
    *,
    encrypt: bool | None = None,
    api_base: str | None = None,
) -> dict[str, Any]:
    """Guarda el token del bot (atomico, 0600). No valida en red.

    ``encrypt=None`` conserva el modo actual; ``True/False`` lo fuerza. Si se
    pide cifrar pero falta ``cryptography`` se degrada a texto plano avisando.
    ``api_base`` se persiste en ``secrets.json`` sin tocar la sesion.
    """
    if not isinstance(token, str):
        raise ConfigError("el token del bot debe ser texto")
    clean = token.strip()
    if not clean:
        raise ConfigError("el token del bot está vacío")
    paths.ensure()
    current_encrypted = token_encrypted(paths)
    want_encrypt = current_encrypted if encrypt is None else bool(encrypt)
    blob: dict[str, Any] | None = None
    if want_encrypt:
        from . import crypto  # import perezoso

        if not crypto.has_crypto_backend():
            log.warning(
                "se pidió guardar el token cifrado pero falta `cryptography`; "
                "se guarda en texto plano 0600"
            )
            want_encrypt = False
        else:
            try:
                candidate = crypto.encrypt_secret(paths, clean)
            except errors.TgcError as exc:
                raise ConfigError(f"no se pudo cifrar el token: {exc}") from exc
            if isinstance(candidate, dict) and str(candidate.get("alg") or "") == _TOKEN_ENC_ALG:
                blob = candidate
            else:  # pragma: no cover - backend cambiando en caliente
                want_encrypt = False
    if want_encrypt and blob is not None:
        raw = json.dumps(blob, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        atomic_write_bytes(paths.token_file, raw, mode=0o600)
        encrypted = True
    else:
        raw = clean.encode("utf-8")
        atomic_write_bytes(paths.token_file, raw, mode=0o600)
        encrypted = False
    if api_base is not None:
        _update_api_base(paths, str(api_base))
    return {
        "path": str(paths.token_file),
        "encrypted": bool(encrypted),
        "fingerprint": token_fingerprint(clean),
        "bytes": len(raw),
    }


def delete_token(paths: Paths) -> bool:
    """Borra ``key.token``. Devuelve ``True`` si existia."""
    try:
        paths.token_file.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise ConfigError(
            f"no se pudo borrar {paths.token_file}: {exc.strerror}"
        ) from exc


def _update_api_base(paths: Paths, api_base: str) -> None:
    """Persiste ``api_base`` en ``secrets.json`` preservando la sesion."""
    secrets = load_secrets(paths)
    if not secrets:
        secrets = {"version": 1, "session": None, "pairing": None}
    secrets["version"] = int(secrets.get("version") or 1)
    secrets["api_base"] = str(api_base or API_BASE_DEFAULT)
    secrets.setdefault("session", None)
    secrets.setdefault("pairing", None)
    save_secrets(paths, secrets)


# ---------------------------------------------------------------------------
# Sesion / pairing (secrets.json)
# ---------------------------------------------------------------------------
def load_secrets(paths: Paths) -> dict[str, Any]:
    """Lee ``secrets.json`` de forma tolerante: corrupto/ausente -> ``{}``."""
    raw = read_json(paths.secrets_file, default=_MISSING)
    if raw is _MISSING or not isinstance(raw, dict):
        return {}
    return dict(raw)


def save_secrets(paths: Paths, data: Mapping[str, Any]) -> None:
    """Guarda ``secrets.json`` de forma atomica y con permisos ``0600``."""
    if not isinstance(data, Mapping):
        raise ConfigError("save_secrets espera un mapping")
    paths.ensure()
    atomic_write_json(paths.secrets_file, dict(data), mode=0o600)


def _session_owner_dict(owner: Owner) -> dict[str, Any]:
    return {
        "user_id": owner.user_id,
        "chat_id": owner.chat_id,
        "username": owner.username,
        "first_name": owner.first_name,
    }


def _session_bot_dict(
    bot_id: int | None, bot_username: str | None, bot_name: str | None
) -> dict[str, Any]:
    return {"id": bot_id, "username": bot_username, "name": bot_name}


def _session_dict(
    paths: Paths,
    link: LinkInfo,
    *,
    token_text: str | None,
    existing: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Construye ``secrets.session`` a partir de un ``LinkInfo`` (o ``None``)."""
    if link.owner is None:
        return None
    previous = existing if isinstance(existing, Mapping) else {}
    created = 0.0
    try:
        created = float(previous.get("created_at") or 0.0)
    except (TypeError, ValueError):
        created = 0.0
    logged_in = float(link.linked_at or created or now())
    fingerprint = ""
    if token_text:
        fingerprint = token_fingerprint(token_text)
    elif isinstance(previous.get("token_fingerprint"), str):
        fingerprint = str(previous["token_fingerprint"])
    return {
        "created_at": created or logged_in,
        "logged_in_at": logged_in,
        "method": str(link.link_method or previous.get("method") or "token"),
        "bot": _session_bot_dict(link.bot_id, link.bot_username, link.bot_name),
        "owner": _session_owner_dict(link.owner),
        "token_fingerprint": fingerprint,
        "token_encrypted": token_encrypted(paths),
    }


def session_summary(paths: Paths) -> dict[str, Any]:
    """Resumen JSON-friendly de la sesion y el token para CLI/doctor."""
    try:
        migrate_legacy(paths)
    except Exception:  # pragma: no cover - la migracion nunca debe romper status
        log.debug("migración legacy falló al resumir la sesión", exc_info=True)
    secrets = load_secrets(paths)
    session = secrets.get("session")
    session = dict(session) if isinstance(session, Mapping) else None
    token_present = False
    encrypted = False
    fingerprint: str | None = None
    try:
        text = _read_token_text(paths)
        token_present = text is not None
        if text is not None:
            blob = _token_blob(text)
            encrypted = bool(blob and str(blob.get("alg") or "") == _TOKEN_ENC_ALG)
            token = load_token(paths)
            fingerprint = token_fingerprint(token) if token else None
    except (ConfigError, errors.TgcError):
        token_present = paths.token_file.is_file()
    bot = session.get("bot") if session else None
    owner = session.get("owner") if session else None
    bot_dict = dict(bot) if isinstance(bot, Mapping) else None
    owner_dict = dict(owner) if isinstance(owner, Mapping) else None
    return {
        "logged_in": bool(session and owner_dict),
        "bot": bot_dict,
        "owner": owner_dict,
        "method": session.get("method") if session else None,
        "logged_in_at": session.get("logged_in_at") if session else None,
        "api_base": str(secrets.get("api_base") or API_BASE_DEFAULT),
        "token_present": bool(token_present),
        "token_encrypted": bool(encrypted),
        "token_fingerprint": fingerprint,
        "token_mode": _file_mode(paths.token_file),
        "token_file": str(paths.token_file),
        "secrets_file": str(paths.secrets_file),
        "home": str(paths.root),
    }


def backup_credentials(paths: Paths) -> Path:
    """Copia token+sesion a ``backups/<UTC ts>/`` y devuelve el directorio."""
    paths.ensure()
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    destination = paths.backups_dir / stamp
    counter = 1
    while destination.exists():
        destination = paths.backups_dir / f"{stamp}-{counter}"
        counter += 1
    mkdir_private(destination)
    copied = False
    for source in (paths.token_file, paths.secrets_file):
        try:
            if not source.is_file():
                continue
            target = destination / source.name
            shutil.copyfile(source, target)
            _chmod_best_effort(target, 0o600)
            copied = True
        except OSError as exc:  # pragma: no cover - permisos/disco
            log.warning("no se pudo respaldar %s: %s", source, exc)
    if copied:
        log.info("credenciales respaldadas en %s", destination)
    return destination


# ---------------------------------------------------------------------------
# Migracion v1.0 -> v1.1
# ---------------------------------------------------------------------------
def _legacy_sources(paths: Paths) -> list[tuple[Paths, Path]]:
    """Pares (paths_de_origen, link.json) candidatos a migrar, en orden."""
    sources: list[tuple[Paths, Path]] = []
    try:
        if paths.legacy_link_file.is_file():
            sources.append((paths, paths.legacy_link_file))
    except OSError:  # pragma: no cover - FS raro
        pass
    override = _resolve_legacy_home()
    legacy_root: Path | None = override
    if legacy_root is None and not paths._explicit_home and not paths._env_home:
        legacy_root = Path(os.path.expanduser(f"~/{LEGACY_HOME_DIRNAME}")).resolve()
    if legacy_root is not None and legacy_root != paths.root:
        legacy_paths = Paths(legacy_root)
        try:
            if legacy_paths.legacy_link_file.is_file():
                sources.append((legacy_paths, legacy_paths.legacy_link_file))
        except OSError:  # pragma: no cover
            pass
    return sources


def migrate_legacy(paths: Paths) -> bool:
    """Migra el layout v1.0 (``link.json``) al nuevo; idempotente.

    Devuelve ``True`` si migro algo. El original queda como
    ``link.json.migrated``. Si ya existe ``key.token`` o ``secrets.json`` no
    toca nada.
    """
    try:
        if paths.token_file.exists() or paths.secrets_file.exists():
            return False
    except OSError:  # pragma: no cover
        return False
    for source_paths, legacy_file in _legacy_sources(paths):
        try:
            if _migrate_from(source_paths, legacy_file, paths):
                return True
        except Exception:  # pragma: no cover - migracion best effort
            log.warning("no se pudo migrar %s", legacy_file, exc_info=True)
    return False


def _migrate_from(source_paths: Paths, legacy_file: Path, paths: Paths) -> bool:
    """Migra un unico ``link.json`` legacy. Devuelve ``True`` si lo hizo."""
    raw = read_json(legacy_file, default=_MISSING)
    if raw is _MISSING or not isinstance(raw, dict):
        return False
    try:
        old = LinkInfo.from_dict(raw)
    except (TypeError, ValueError):  # pragma: no cover - defensivo
        return False
    if not (
        old.has_token
        or old.owner is not None
        or old.pairing is not None
        or old.bot_id is not None
        or old.bot_username
    ):
        return False
    paths.ensure()
    token_text: str | None = None
    preserved_blob: dict[str, Any] | None = None
    from . import crypto  # import perezoso

    if isinstance(old.token_enc, Mapping) and old.token_enc:
        blob = dict(old.token_enc)
        algorithm = str(blob.get("alg") or "")
        try:
            token_text = crypto.decrypt_secret(source_paths, blob)
        except errors.TgcError as exc:
            log.warning("migración: no se pudo descifrar el token legacy: %s", exc)
            if algorithm == _TOKEN_ENC_ALG and blob.get("nonce") and blob.get("data"):
                preserved_blob = blob
        else:
            if algorithm == _TOKEN_ENC_ALG and crypto.has_crypto_backend():
                save_token(paths, token_text, encrypt=True)
            else:
                save_token(paths, token_text, encrypt=False)
    if preserved_blob is not None:
        # Se conserva el ciphertext tal cual; si la clave estaba en el home
        # legacy y el nuevo no tiene, se copia para que siga siendo legible.
        atomic_write_bytes(
            paths.token_file,
            json.dumps(preserved_blob, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            ),
            mode=0o600,
        )
        try:
            if (
                source_paths.key_file != paths.key_file
                and source_paths.key_file.is_file()
                and not paths.key_file.exists()
            ):
                atomic_write_bytes(
                    paths.key_file, source_paths.key_file.read_bytes(), mode=0o600
                )
        except OSError:  # pragma: no cover
            log.debug("no se pudo copiar la clave local legacy", exc_info=True)
    session: dict[str, Any] | None = None
    if old.owner is not None:
        logged_in = float(old.linked_at or now())
        session = {
            "created_at": logged_in,
            "logged_in_at": logged_in,
            "method": str(old.link_method or "token"),
            "bot": _session_bot_dict(old.bot_id, old.bot_username, old.bot_name),
            "owner": _session_owner_dict(old.owner),
            "token_fingerprint": token_fingerprint(token_text) if token_text else "",
            "token_encrypted": token_encrypted(paths),
        }
    pairing = to_dict(old.pairing) if old.pairing is not None else None
    save_secrets(
        paths,
        {
            "version": 1,
            "api_base": str(old.api_base or API_BASE_DEFAULT),
            "session": session,
            "pairing": pairing,
        },
    )
    migrated_name = legacy_file.with_name(legacy_file.name + ".migrated")
    try:
        os.replace(legacy_file, migrated_name)
    except OSError as exc:  # pragma: no cover
        log.warning("no se pudo renombrar %s: %s", legacy_file, exc)
    log.info("migrado layout v1.0 -> v1.1 desde %s", legacy_file)
    return True


# ---------------------------------------------------------------------------
# Vista compuesta LinkInfo (compatibilidad con daemon/linker/cli)
# ---------------------------------------------------------------------------
def load_link(paths: Paths) -> LinkInfo:
    """Carga la vista compuesta ``token_enc`` + sesion + pairing.

    Migra el layout v1.0 automaticamente. Es tolerante: ante corrupcion
    devuelve un ``LinkInfo`` vacio (o parcial) sin romper el CLI.
    """
    try:
        migrate_legacy(paths)
    except Exception:  # pragma: no cover - la migracion nunca debe romper
        log.debug("migración legacy falló al cargar el link", exc_info=True)
    secrets = load_secrets(paths)
    token_enc: dict[str, Any] | None = None
    try:
        text = _read_token_text(paths)
    except ConfigError as exc:
        log.warning("key.token ilegible: %s", exc)
        text = None
    if text is not None:
        blob = _token_blob(text)
        if blob is not None:
            token_enc = blob
        elif text.lstrip().startswith("{"):
            log.warning("key.token corrupto (JSON inválido); se ignora el token")
        else:
            from . import crypto  # import perezoso

            token_enc = {
                "v": 1,
                "alg": _TOKEN_PLAIN_ALG,
                "data": crypto.b64e(text.encode("utf-8")),
            }
    pairing_value = secrets.get("pairing")
    pairing: PairingState | None = None
    if isinstance(pairing_value, Mapping):
        try:
            pairing = from_dict(PairingState, pairing_value)
        except (TypeError, ValueError):  # pragma: no cover - defensivo
            pairing = None
    link = LinkInfo(
        version=1,
        api_base=str(secrets.get("api_base") or API_BASE_DEFAULT),
        token_enc=token_enc,
        pairing=pairing,
    )
    session = secrets.get("session")
    if isinstance(session, Mapping):
        owner_value = session.get("owner")
        if isinstance(owner_value, Mapping):
            try:
                link.owner = Owner.from_dict(owner_value)
            except (TypeError, ValueError):  # pragma: no cover
                link.owner = None
        bot_value = session.get("bot")
        if isinstance(bot_value, Mapping):
            try:
                raw_id = bot_value.get("id")
                link.bot_id = int(raw_id) if raw_id is not None else None
            except (TypeError, ValueError):  # pragma: no cover
                link.bot_id = None
            username = bot_value.get("username")
            name = bot_value.get("name")
            link.bot_username = str(username) if username else None
            link.bot_name = str(name) if name else None
        try:
            linked_at = session.get("logged_in_at") or session.get("created_at")
            link.linked_at = float(linked_at) if linked_at else None
        except (TypeError, ValueError):  # pragma: no cover
            link.linked_at = None
        method = session.get("method")
        link.link_method = str(method) if method else None
    return link


def save_link(paths: Paths, link: LinkInfo) -> None:
    """Escribe ``key.token`` + ``secrets.json`` desde un ``LinkInfo`` compuesto.

    Mantiene la compatibilidad con daemon/linker/cli v1.0: si el ``token_enc``
    es un blob AES-GCM se conserva tal cual (misma clave); si es ``plain-b64``
    (o cualquier otro formato) se descifra y se guarda como texto plano.
    """
    if not isinstance(link, LinkInfo):
        raise TypeError("save_link espera un LinkInfo")
    paths.ensure()
    token_text: str | None = None
    blob = link.token_enc if isinstance(link.token_enc, Mapping) else None
    if blob:
        algorithm = str(blob.get("alg") or "")
        if algorithm == _TOKEN_ENC_ALG and blob.get("nonce") and blob.get("data"):
            # Conserva el ciphertext: mismo home => misma clave local.
            raw = json.dumps(dict(blob), ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            )
            atomic_write_bytes(paths.token_file, raw, mode=0o600)
        else:
            from . import crypto  # import perezoso

            try:
                token_text = crypto.decrypt_secret(paths, blob)
            except errors.TgcError as exc:
                log.warning("save_link no pudo descifrar token_enc: %s", exc)
                token_text = None
            if token_text:
                save_token(paths, token_text, encrypt=False)
    if token_text is None:
        try:
            token_text = load_token(paths)
        except (ConfigError, errors.TgcError):  # pragma: no cover - defensivo
            token_text = None
    existing = load_secrets(paths)
    previous_session = existing.get("session") if isinstance(existing, Mapping) else None
    secrets = dict(existing) if existing else {}
    secrets["version"] = int(secrets.get("version") or 1)
    secrets.setdefault("api_base", str(link.api_base or API_BASE_DEFAULT))
    if link.api_base:
        secrets["api_base"] = str(link.api_base)
    secrets["session"] = _session_dict(
        paths,
        link,
        token_text=token_text,
        existing=previous_session if isinstance(previous_session, Mapping) else None,
    )
    secrets["pairing"] = to_dict(link.pairing) if link.pairing is not None else None
    save_secrets(paths, secrets)


# ---------------------------------------------------------------------------
# settings / state
# ---------------------------------------------------------------------------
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
