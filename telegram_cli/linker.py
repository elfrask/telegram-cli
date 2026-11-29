"""Vinculacion/autenticacion del bot con el CLI (v1.1, dos pasos).

Almacenamiento (bajo ``~/.tgc``, override ``TGC_HOME``):

* ``key.token``: token del bot en **texto plano 0600** por defecto o blob
  AES-256-GCM (``{"v":1,"alg":"aes-256-gcm",...}``) si se usa ``--encrypt``.
  Lo escribe ``set_token`` (``tgc set token``).
* ``secrets.json``: sesion (``owner`` = cuenta destino + ``bot`` + ``api_base`` +
  pairing en curso); **nunca** contiene el token. Lo escribe ``login`` (``tgc
  login``) y ``logout`` lo borra.

Flujo de dos pasos: ``tgc set token`` → ``tgc login``. ``tgc link`` es el atajo
compat v1.0 (valida + guarda token + login en una sola llamada).

Vias de login, todas de un solo uso:

1. ``token``/``code``: codigo de 8 caracteres y deep link por Telegram.
2. ``qr``: pagina HTTP efimera en la LAN (secreto de 256 bits en la URL, un
   unico POST, TTL 600 s) para pegar el token desde el movil; luego deep link+QR.
3. ``lan``: transferencia P2P ``serve``/``join`` con :mod:`telegram_cli.lanpair`
   (X25519 + HKDF + AES-GCM, aprobacion explicita en el host).

En todas, el codigo de pairing es de 8 caracteres generados con ``secrets``; solo
se persiste su ``sha256`` (nunca el codigo en claro) con TTL
``settings.security.pairing_ttl`` y maximo ``pairing_max_attempts`` intentos. El
owner se detecta con un ``getUpdates`` propio (el daemon debe estar parado):
se acepta ``/start CODE``, ``/link CODE`` o cualquier mensaje que contenga el
codigo, **solo en chat privado**.

Notas de seguridad:

* El token no aparece nunca en logs, mensajes ni excepciones (``crypto.redact``).
* ``secrets.json`` se escribe sin el token (solo ``token_fingerprint``).
* El codigo en claro existe solo en memoria; se entrega a ``on_pairing`` para que
  el CLI lo muestre mientras espera.
* ``on_pairing(provisional)`` se invoca ANTES de bloquear en ``wait_for_owner``;
  si lanza, se convierte en warning y el flujo continua.
"""

from __future__ import annotations

import html
import json
import logging
import os
import re
import secrets
import socket
import sys
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Literal, Mapping

from . import config, crypto
from . import qr as qr_module
from .api import TelegramAPI, TelegramError
from .errors import TgcError
from .lanpair import (
    LanPairError,
    PairClient,
    PairHost,
    PairPayload,
    Peer,
    discover,
)
from .protocol import (
    API_BASE_DEFAULT,
    DEFAULT_LINK_TIMEOUT,
    ENV_API_BASE,
    EXIT_CONFLICT,
    EXIT_DENIED,
    EXIT_ERROR,
    EXIT_NOT_LINKED,
    EXIT_TELEGRAM,
    EXIT_TIMEOUT,
    LinkInfo,
    Owner,
    PairingState,
    now,
    to_dict as _to_dict,
)

__all__ = [
    "LinkError",
    "LinkResult",
    "Linker",
    "ENV_BOT_TOKEN",
]

log = logging.getLogger(__name__)

ENV_BOT_TOKEN = "TGC_BOT_TOKEN"

# Secreto de la pagina LAN: 256 bits en la URL, una sola vez.
PAGE_URL_SECRET_BYTES = 32
PAGE_MAX_BODY_BYTES = 16 * 1024
#: TTL fijo de la pagina HTML one-time (contrato).
PAGE_TTL = DEFAULT_LINK_TIMEOUT

_DEFAULT_MESSAGES: dict[str, str] = {
    "not_linked": "no hay ningun bot vinculado todavia",
    "already_linked": "este equipo ya tiene un bot vinculado",
    "bad_token": "el token del bot no es valido",
    "timeout": "nadie completo la vinculacion a tiempo",
    "conflict": "otro proceso esta usando la conexion del bot (Telegram 409)",
    "denied": "la vinculacion fue rechazada",
    "lan": "error en la vinculacion por LAN",
}

_HINTS: dict[str, str | None] = {
    "not_linked": "ejecuta `tgc link` para vincular tu bot de Telegram",
    "already_linked": "usa `tgc link --force` para reemplazarla o `tgc unlink` para borrarla",
    "bad_token": "revisa el token que te dio @BotFather (formato 123456:ABC...)",
    "timeout": "vuelve a ejecutar `tgc link` para generar un codigo nuevo",
    "conflict": "deten el daemon con `tgc stop` (solo puede haber un poller por bot)",
    "denied": "pide un codigo nuevo o aprueba la conexion en el equipo de origen",
    "lan": "comprueba que ambos equipos estan en la misma WiFi y sin firewall de por medio",
}

_CODE_LIKE = re.compile(r"[A-Za-z0-9]{4,64}")

#: Codigo de salida estable por tipo de error (alineado con protocol.EXIT_*).
_EXIT_BY_CODE: dict[str, int] = {
    "not_linked": EXIT_NOT_LINKED,
    "already_linked": EXIT_CONFLICT,
    "bad_token": EXIT_TELEGRAM,
    "timeout": EXIT_TIMEOUT,
    "conflict": EXIT_CONFLICT,
    "denied": EXIT_DENIED,
    "lan": EXIT_ERROR,
}


class LinkError(TgcError):
    """Error de vinculacion con ``code`` estable para la capa CLI."""

    default_exit_code = EXIT_ERROR

    def __init__(
        self,
        code: str,
        message: str = "",
        *,
        hint: str | None = None,
    ) -> None:
        self.code = str(code)
        text = message or _DEFAULT_MESSAGES.get(self.code, self.code)
        super().__init__(
            text,
            exit_code=_EXIT_BY_CODE.get(self.code, EXIT_ERROR),
            hint=hint or _HINTS.get(self.code),
        )


@dataclass
class LinkResult:
    """Resultado (parcial o final) de una vinculacion o login."""

    ok: bool
    link: LinkInfo
    method: str
    bot_username: str | None = None
    deep_link: str | None = None
    qr_ascii: str | None = None
    qr_png: str | None = None
    pairing_code: str | None = None
    url: str | None = None  # pagina LAN one-time (metodo qr)
    message: str = ""
    warnings: list[str] = field(default_factory=list)
    # v1.1: almacenamiento separado token (key.token) / sesion (secrets.json)
    logged_in: bool = False
    token_file: str | None = None
    secrets_file: str | None = None
    session: dict[str, Any] | None = None


def _owner_session_dict(owner: Owner) -> dict[str, Any]:
    """Subconjunto de ``Owner`` persistido en ``secrets.json.session.owner``."""
    return {
        "user_id": int(owner.user_id),
        "chat_id": int(owner.chat_id),
        "username": owner.username,
        "first_name": owner.first_name,
    }


def _bot_id_from_token(token: str) -> int | None:
    """El id del bot esta en el prefijo del token (``123456:ABC...``)."""
    head, separator, _rest = (token or "").partition(":")
    if separator and head.isdigit():
        return int(head)
    return None

def _write_stderr(text: str) -> None:
    """Escribe en stderr sin lanzar UnicodeEncodeError (consola cp1252)."""
    stream = sys.stderr
    try:
        stream.write(text if text.endswith("\n") else text + "\n")
        try:
            stream.flush()
        except Exception:
            pass
    except UnicodeEncodeError:
        encoding = getattr(stream, "encoding", None) or "ascii"
        try:
            stream.write(text.encode(encoding, "replace").decode(encoding, "replace") + "\n")
        except Exception:
            pass
    except Exception:  # pragma: no cover - stderr raro
        pass


def _safe_message(exc: BaseException) -> str:
    """Mensaje de error apto para usuario, sin secretos."""
    text = getattr(exc, "message", None) or str(exc) or type(exc).__name__
    return crypto.redact(str(text)) or "error desconocido"


def _detect_lan_ip() -> str:
    """IP local de la interfaz con ruta a Internet (sin enviar trafico)."""
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        host = str(sock.getsockname()[0])
        if host and not host.startswith("127."):
            return host
    except OSError:
        pass
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
    try:
        host = socket.gethostbyname(socket.gethostname())
        if host and not host.startswith("127."):
            return host
    except OSError:
        pass
    return "127.0.0.1"


def _host_name() -> str:
    try:
        name = socket.gethostname()
    except OSError:  # pragma: no cover - defensivo
        name = "telegram-cli"
    name = re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip("-") or "telegram-cli"
    return f"tgc-{name}"[:48]


def _code_candidates(text: str | None) -> list[str]:
    if not text:
        return []
    return _CODE_LIKE.findall(text)


def _looks_like_code(text: str | None) -> bool:
    """Heuristica para contar intentos fallidos (no cualquier mensaje)."""
    return any(len(candidate) == 8 for candidate in _code_candidates(text))
class Linker:
    """Autenticacion en dos pasos + vinculacion (v1.1).

    * ``set_token(token)``: escribe SOLO ``~/.tgc/key.token`` (plano 0600 o blob
      AES-GCM) y ``api_base`` en ``secrets.json``. No crea sesion.
    * ``login(...)``: valida el token, pide confirmacion al owner por Telegram
      (codigo de un solo uso) y escribe la sesion (owner=cuenta destino + bot) en
      ``secrets.json``. Nunca guarda el token alli.
    * ``logout(delete_token=False)``: para el daemon, hace backup en
      ``backups/<ts>/`` y borra la sesion (y opcionalmente el token).

    Las vias clasicas (token/QR/LAN) siguen disponibles: ``link_with_token`` es
    un atajo ``set_token + login``; ``link_qr`` captura el token desde el movil;
    ``link_lan serve|join`` transfiere token+sesion por la LAN.
    """

    def __init__(
        self,
        paths: config.Paths,
        *,
        settings: Any | None = None,
        api_factory: Callable[[str], TelegramAPI] | None = None,
    ) -> None:
        self.paths = paths
        self.settings = settings if settings is not None else config.load_settings(paths)
        self.api_factory = api_factory
        # Codigo en claro de la vinculacion en curso: SOLO en memoria.
        self.last_pairing_code: str | None = None

    # ------------------------------------------------------------------
    # Helpers de configuracion / API
    # ------------------------------------------------------------------
    def _pairing_ttl(self) -> float:
        try:
            value = float(getattr(self.settings.security, "pairing_ttl", DEFAULT_LINK_TIMEOUT))
        except (AttributeError, TypeError, ValueError):
            value = DEFAULT_LINK_TIMEOUT
        return value if value > 0 else DEFAULT_LINK_TIMEOUT

    def _pairing_max_attempts(self) -> int:
        try:
            value = int(getattr(self.settings.security, "pairing_max_attempts", 5))
        except (AttributeError, TypeError, ValueError):
            value = 5
        return max(1, value)

    def _default_timeout(self) -> float:
        try:
            value = float(self.settings.default("link_timeout", DEFAULT_LINK_TIMEOUT))
        except Exception:
            value = DEFAULT_LINK_TIMEOUT
        return value if value > 0 else DEFAULT_LINK_TIMEOUT

    def _effective_api_base(self, api_base: str | None = None) -> str:
        """explicito > TGC_API_BASE > secrets.json.api_base > default."""
        explicit = (api_base or "").strip()
        if explicit:
            return explicit.rstrip("/")
        from_env = (os.environ.get(ENV_API_BASE) or "").strip()
        if from_env:
            return from_env.rstrip("/")
        stored = ""
        try:
            secrets = self._secrets()
            stored = str(secrets.get("api_base") or "").strip()
        except Exception:  # pragma: no cover - defensivo
            stored = ""
        if stored:
            return stored.rstrip("/")
        return API_BASE_DEFAULT

    def _resolve_api_base(self, api_base: str | None, fallback: str | None = None) -> str:
        """Compat: api_base explicito > fallback > resolucion v1.1."""
        explicit = (api_base or "").strip()
        if explicit:
            return explicit.rstrip("/")
        if fallback:
            stored_fallback = str(fallback).strip()
            if stored_fallback:
                return stored_fallback.rstrip("/")
        return self._effective_api_base()

    def _new_api(self, token: str, api_base: str | None = None) -> TelegramAPI:
        try:
            if self.api_factory is not None:
                return self.api_factory(token)
            return TelegramAPI(token, base_url=self._effective_api_base(api_base))
        except LinkError:
            raise
        except Exception as exc:
            raise LinkError(
                "bad_token",
                f"no se pudo preparar el cliente de Telegram: {_safe_message(exc)}",
            ) from exc

    @staticmethod
    def _bot_username(me: Mapping[str, Any]) -> str | None:
        raw = me.get("username")
        if not raw:
            return None
        return str(raw).strip().lstrip("@") or None

    def _deep_link(self, username: str | None, code: str) -> str | None:
        if not username:
            return None
        return f"https://t.me/{username}?start={code}"

    # ------------------------------------------------------------------
    # Almacenamiento v1.1: key.token + secrets.json
    # ------------------------------------------------------------------
    def _migrate(self) -> None:
        try:
            config.migrate_legacy(self.paths)
        except Exception as exc:  # pragma: no cover - migracion best-effort
            log.debug("migracion legacy no aplicable: %s", _safe_message(exc))

    def _secrets(self) -> dict[str, Any]:
        try:
            data = config.load_secrets(self.paths)
        except Exception:
            data = {}
        return dict(data) if isinstance(data, Mapping) else {}

    def _session(self) -> dict[str, Any] | None:
        session = self._secrets().get("session")
        return dict(session) if isinstance(session, Mapping) else None

    def _stored_token(self) -> str | None:
        try:
            token = config.load_token(self.paths)
        except Exception:
            return None
        token = (token or "").strip()
        return token or None

    def _token_summary(self) -> dict[str, Any]:
        try:
            summary = config.session_summary(self.paths)
        except Exception:
            summary = {}
        return dict(summary) if isinstance(summary, Mapping) else {}

    def _fingerprint(self, token: str | None) -> str:
        if not token:
            return ""
        try:
            return str(config.token_fingerprint(token))
        except Exception:  # pragma: no cover - config antiguo
            import hashlib

            return "sha256:" + hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]

    def _update_secrets(self, **updates: Any) -> dict[str, Any]:
        secrets = self._secrets()
        secrets.setdefault("version", 1)
        for key, value in updates.items():
            secrets[key] = value
        try:
            config.save_secrets(self.paths, secrets)
        except Exception as exc:
            raise LinkError(
                "conflict", f"no se pudo guardar secrets.json: {_safe_message(exc)}"
            ) from exc
        return secrets

    def _save_pairing(self, link: LinkInfo, pairing: PairingState) -> None:
        updates: dict[str, Any] = {"pairing": _to_dict(pairing)}
        if link.api_base:
            updates["api_base"] = link.api_base
        self._update_secrets(**updates)
        link.pairing = pairing

    def _clear_pairing(self, link: LinkInfo | None = None) -> None:
        try:
            self._update_secrets(pairing=None)
        except LinkError as exc:  # pragma: no cover - mejor esfuerzo
            log.debug("no se pudo limpiar el pairing: %s", _safe_message(exc))
        if link is not None:
            link.pairing = None

    def _persist_token(
        self,
        token: str,
        *,
        api_base: str | None = None,
        encrypt: bool | None = None,
        warn_plain: bool = False,
    ) -> tuple[dict[str, Any], list[str]]:
        warnings: list[str] = []
        if encrypt is True and not crypto.has_crypto_backend():
            warnings.append(
                "cryptography no esta instalado: el token se guarda en texto plano 0600"
            )
        try:
            saved = config.save_token(
                self.paths, token, encrypt=encrypt, api_base=api_base
            )
        except Exception as exc:
            raise LinkError(
                "bad_token", f"no se pudo guardar el token: {_safe_message(exc)}"
            ) from exc
        if not isinstance(saved, Mapping):
            saved = {}
        result = dict(saved)
        result.setdefault("path", str(self.paths.token_file))
        result.setdefault("encrypted", False)
        result.setdefault("fingerprint", self._fingerprint(token))
        if warn_plain and not result.get("encrypted"):
            warnings.append(
                "el token se guarda en TEXTO PLANO (0600); usa `tgc set token --encrypt` "
                "para cifrarlo con AES-256-GCM"
            )
        return result, warnings

    def _backup_credentials(self) -> str | None:
        try:
            backup = config.backup_credentials(self.paths)
        except Exception as exc:
            raise LinkError(
                "conflict",
                f"no se pudo guardar el backup de credenciales: {_safe_message(exc)}",
            ) from exc
        return str(backup) if backup else None

    def _refresh_link(self) -> LinkInfo:
        try:
            return config.load_link(self.paths)
        except LinkError:
            raise
        except Exception as exc:
            raise LinkError(
                "conflict", f"no se pudo leer la configuracion: {_safe_message(exc)}"
            ) from exc

    def _working_link(self, me: Mapping[str, Any], *, method: str, api_base: str) -> LinkInfo:
        """Vista LinkInfo en memoria para el pairing (sin owner todavia)."""
        try:
            link = config.load_link(self.paths)
        except Exception:
            link = LinkInfo()
        if not isinstance(link, LinkInfo):
            link = LinkInfo()
        link.version = 1
        link.bot_id = int(me.get("id") or 0) or None
        link.bot_username = self._bot_username(me)
        link.bot_name = str(me.get("first_name") or me.get("name") or "") or None
        link.api_base = self._effective_api_base(api_base)
        link.linked_at = None
        link.link_method = str(method or "token")
        link.owner = None
        link.pairing = None
        return link

    def _write_session(self, link: LinkInfo, method: str, owner: Owner) -> dict[str, Any]:
        """Escribe la sesion en secrets.json (sin token) y refresca ``link``."""
        token = self._stored_token()
        summary = self._token_summary()
        encrypted = bool(summary.get("token_encrypted"))
        previous = self._session()
        created = 0.0
        if previous:
            try:
                created = float(previous.get("created_at") or 0.0)
            except (TypeError, ValueError):
                created = 0.0
        if created <= 0:
            created = now()
        session = {
            "created_at": created,
            "logged_in_at": now(),
            "method": str(method or link.link_method or "token"),
            "bot": {
                "id": link.bot_id,
                "username": link.bot_username,
                "name": link.bot_name,
            },
            "owner": _owner_session_dict(owner),
            "token_fingerprint": self._fingerprint(token),
            "token_encrypted": encrypted,
        }
        updates: dict[str, Any] = {"session": session, "pairing": None}
        if link.api_base:
            updates["api_base"] = link.api_base
        self._update_secrets(**updates)
        link.owner = owner
        link.pairing = None
        link.linked_at = session["logged_in_at"]
        link.link_method = session["method"]
        return session

    def _token_from_link(self, link: LinkInfo) -> str:
        token = self._stored_token()
        if not token:
            raise LinkError(
                "not_linked",
                "no hay token guardado; ejecuta `tgc set token` primero",
                hint="tgc set token TOKEN",
            )
        return token

    # ------------------------------------------------------------------
    # Validacion de token (getMe)
    # ------------------------------------------------------------------
    def validate_token(self, token: str, *, api_base: str | None = None) -> dict:
        """Valida un token con ``getMe`` y devuelve el usuario bot."""
        clean = (token or "").strip()
        if not clean:
            raise LinkError("bad_token", "falta el token del bot", hint="pega el token de @BotFather")
        if "\n" in clean or "\r" in clean or len(clean) > 256:
            raise LinkError("bad_token", "el token tiene un formato invalido")
        api = self._new_api(clean, api_base)
        try:
            me = api.get_me()
        except TelegramError as exc:
            description = crypto.redact(exc.description) or "error de Telegram"
            if getattr(exc, "is_conflict", None) and exc.is_conflict():
                raise LinkError(
                    "conflict",
                    "Telegram devolvio 409: otro proceso esta consumiendo los updates "
                    "de este bot (webhook o segunda instancia).",
                ) from exc
            if exc.code in (401, 404) or not exc.code:
                raise LinkError(
                    "bad_token", f"Telegram rechazo el token: {description}"
                ) from exc
            raise LinkError(
                "bad_token", f"no se pudo validar el token: {description}"
            ) from exc
        except Exception as exc:
            raise LinkError(
                "bad_token", f"no se pudo contactar con Telegram: {_safe_message(exc)}"
            ) from exc
        if not isinstance(me, dict) or not me.get("id"):
            raise LinkError("bad_token", "Telegram no devolvio un bot valido para ese token")
        if me.get("is_bot") is False:
            raise LinkError("bad_token", "ese token pertenece a un usuario, no a un bot")
        if not self._bot_username(me):
            raise LinkError(
                "bad_token",
                "el bot no tiene username publico; no se puede armar el deep link de vinculacion",
                hint="crea el bot en @BotFather para que tenga username",
            )
        return dict(me)

    # ------------------------------------------------------------------
    # API v1.1: set_token / login / logout / current_session
    # ------------------------------------------------------------------
    def set_token(
        self,
        token: str,
        *,
        encrypt: bool | None = None,
        api_base: str | None = None,
        verify: bool = True,
    ) -> dict:
        """Guarda SOLO el token del bot en ``key.token`` (no crea sesion)."""
        clean = (token or "").strip()
        if not clean:
            raise LinkError("bad_token", "falta el token del bot", hint="pega el token de @BotFather")
        if "\n" in clean or "\r" in clean or len(clean) > 256:
            raise LinkError("bad_token", "el token tiene un formato invalido")
        self._migrate()
        warnings: list[str] = []
        previous_session = self._session()
        base = self._effective_api_base(api_base)
        if verify:
            me = self.validate_token(clean, api_base=base)
        else:
            me = {
                "id": _bot_id_from_token(clean),
                "username": None,
                "first_name": None,
            }
            warnings.append(
                "token guardado sin verificar (--no-verify): no se pudo confirmar con Telegram"
            )
        saved, token_warnings = self._persist_token(
            clean, api_base=base, encrypt=encrypt, warn_plain=True
        )
        warnings.extend(token_warnings)
        bot = {
            "id": me.get("id"),
            "username": me.get("username") or None,
            "name": me.get("first_name") or me.get("name") or None,
        }
        previous_bot = (
            previous_session.get("bot")
            if previous_session and isinstance(previous_session.get("bot"), Mapping)
            else None
        )
        previous_id = previous_bot.get("id") if previous_bot else None
        new_id = bot.get("id")
        if previous_id and new_id and int(previous_id) != int(new_id):
            previous_user = previous_bot.get("username") if previous_bot else None
            warnings.append(
                "habia una sesion de otro bot"
                + (f" (@{previous_user})" if previous_user else f" (id {previous_id})")
                + "; se conserva hasta `tgc logout` o `tgc login --force`"
            )
        return {
            "ok": True,
            "token_file": str(saved.get("path") or self.paths.token_file),
            "encrypted": bool(saved.get("encrypted")),
            "fingerprint": str(saved.get("fingerprint") or self._fingerprint(clean)),
            "bot": bot,
            "warnings": warnings,
        }

    def login(
        self,
        *,
        token: str | None = None,
        method: str = "code",
        force: bool = False,
        timeout: float | None = None,
        render_qr: bool = True,
        on_pairing: Callable[[LinkResult], None] | None = None,
        api_base: str | None = None,
    ) -> LinkResult:
        """Inicia sesion (pide confirmacion al owner) usando el token guardado."""
        self._migrate()
        method_value = str(method or "code").strip().lower()
        if method_value == "lan":
            return self._login_lan(timeout=timeout)
        clean_arg = (token or "").strip()
        stored = self._stored_token()
        explicit = bool(clean_arg) and not (stored and clean_arg == stored)
        token_clean = clean_arg or stored or ""
        if not token_clean:
            raise LinkError(
                "not_linked",
                "no hay token guardado; ejecuta `tgc set token` primero",
                hint="tgc set token TOKEN",
            )
        base = self._effective_api_base(api_base)
        me = self.validate_token(token_clean, api_base=base)
        warnings: list[str] = []
        session = self._session()
        already = bool(session and session.get("owner"))
        if already and not force:
            bot_info = session.get("bot") if isinstance(session.get("bot"), Mapping) else {}
            username = bot_info.get("username")
            raise LinkError(
                "already_linked",
                "ya hay una sesion iniciada"
                + (f" (@{username})" if username else "")
                + "; usa --force para volver a loguear.",
                hint="o `tgc logout` primero",
            )
        if already and force:
            backup = self._backup_credentials()
            if backup:
                warnings.append(f"credenciales anteriores guardadas en {backup}")
            self._update_secrets(session=None, pairing=None)
        if explicit or not stored:
            _, token_warnings = self._persist_token(
                token_clean, api_base=base, encrypt=None, warn_plain=False
            )
            warnings.extend(token_warnings)
        elif api_base is not None:
            self._update_secrets(api_base=base)
        link = self._working_link(me, method=method_value, api_base=base)
        return self._login_core(
            token_clean,
            me,
            link,
            method=method_value,
            timeout=timeout,
            render_qr=render_qr,
            on_pairing=on_pairing,
            url=None,
            warnings=warnings,
        )

    def _login_lan(self, *, timeout: float | None = None) -> LinkResult:
        """login(method="lan") por compat: serve si ya hay sesion, si no join.

        Para el flujo interactivo el CLI debe usar ``link_lan`` directamente
        (lleva rol/codigo/peer). Este atajo lee ``TGC_LAN_CODE``/``TGC_LAN_PEER``
        y ``TGC_LAN_AUTO_APPROVE=1`` del entorno para automatizacion.
        """
        session = self._session()
        role = "serve" if (session and session.get("owner")) else "join"
        lan_code = os.environ.get("TGC_LAN_CODE") or None
        lan_peer = os.environ.get("TGC_LAN_PEER") or None
        auto = os.environ.get("TGC_LAN_AUTO_APPROVE", "").strip().lower() in {
            "1",
            "true",
            "yes",
            "s",
            "si",
        }
        return self.link_lan(
            role=role,
            code=lan_code,
            peer=lan_peer,
            timeout=timeout,
            auto_approve=auto,
        )

    def logout(self, *, delete_token: bool = False) -> dict:
        """Para el daemon, hace backup y borra la sesion (y opcionalmente el token)."""
        self._migrate()
        self.stop_daemon_if_running()
        session = self._session()
        stored = self._stored_token()
        backup_path: str | None = None
        if session is not None or (delete_token and stored is not None):
            try:
                backup = config.backup_credentials(self.paths)
                backup_path = str(backup) if backup else None
            except Exception as exc:  # no abortar: logout debe funcionar
                log.warning("no se pudo guardar backup antes de logout: %s", _safe_message(exc))
        logged_out = False
        if session is not None:
            self._update_secrets(session=None, pairing=None)
            logged_out = True
        token_removed = False
        if delete_token:
            try:
                token_removed = bool(config.delete_token(self.paths))
            except Exception as exc:
                raise LinkError(
                    "conflict", f"no se pudo borrar el token: {_safe_message(exc)}"
                ) from exc
        return {
            "logged_out": logged_out,
            "token_removed": token_removed,
            "backup": backup_path,
        }

    def current_session(self) -> dict:
        """Resumen de la sesion actual (``session_summary`` + ``linked``)."""
        self._migrate()
        summary = self._token_summary()
        owner = summary.get("owner")
        token_present = bool(summary.get("token_present"))
        logged_in = summary.get("logged_in")
        if logged_in is None:
            logged_in = bool(owner)
        summary["linked"] = bool(logged_in and token_present and owner)
        return summary

    # ------------------------------------------------------------------
    # Pairing: codigo / deep link / render
    # ------------------------------------------------------------------
    def _make_pairing(
        self,
        link: LinkInfo,
        *,
        method: str,
        ttl: float | None = None,
        code: str | None = None,
    ) -> PairingState:
        ttl_value = float(ttl) if ttl is not None else self._pairing_ttl()
        if ttl_value <= 0:
            raise LinkError("timeout", "el TTL de vinculacion debe ser mayor que 0")
        code = code or crypto.random_code(8)
        self.last_pairing_code = code
        pairing = PairingState(
            method=str(method or "token"),
            code_hash=crypto.hash_code(code),
            created_at=now(),
            expires_at=now() + ttl_value,
            attempts=0,
            consumed=False,
        )
        self._save_pairing(link, pairing)
        return pairing

    def begin_pairing(
        self, link: LinkInfo, *, method: str, ttl: float | None = None
    ) -> PairingState:
        """Genera un codigo de un solo uso y persiste SOLO su hash."""
        return self._make_pairing(link, method=method, ttl=ttl)

    def pairing_deep_link(self, link: LinkInfo, code: str) -> str:
        username = self._bot_username({"username": link.bot_username})
        if not username:
            raise LinkError("bad_token", "el bot no tiene username; no hay deep link")
        return f"https://t.me/{username}?start={code}"

    def render_pairing(self, result: LinkResult, *, charset: str = "auto") -> LinkResult:
        """Añade ``qr_ascii`` y (si Pillow) ``qr_png`` al resultado."""
        deep_link = result.deep_link
        if not deep_link:
            return result
        mode = str(charset or "auto").strip().lower()
        if mode == "auto":
            configured = str(getattr(self.settings.ui, "ascii_charset", "auto") or "auto").lower()
            mode = configured if configured in ("unicode", "ascii") else qr_module.pick_charset()
        try:
            code = qr_module.encode(deep_link, ecl="M")
            result.qr_ascii = qr_module.render_ascii(code, charset=mode, border=2)
        except qr_module.QRError as exc:
            result.warnings.append(f"no se pudo dibujar el QR: {_safe_message(exc)}")
            code = None
        if qr_module.has_pillow():
            path = Path(self.paths.pairing_dir) / f"tgc-qr-{int(now())}-{secrets.token_hex(4)}.png"
            try:
                self.paths.ensure()
                result.qr_png = str(qr_module.render_png(code, path, scale=8, border=4))
            except Exception as exc:  # pragma: no cover - depende de Pillow/FS
                result.warnings.append(f"no se pudo guardar el QR PNG: {_safe_message(exc)}")
        self._prune_pairing_pngs()
        return result

    def _prune_pairing_pngs(self, *, max_age: float = 86_400.0) -> None:
        directory = Path(self.paths.pairing_dir)
        try:
            entries = list(directory.glob("tgc-qr-*.png"))
        except OSError:
            return
        cutoff = now() - max_age
        for entry in entries:
            try:
                if entry.stat().st_mtime < cutoff:
                    entry.unlink()
            except OSError:
                continue

    def _provisional(
        self,
        link: LinkInfo,
        *,
        method: str,
        pairing_code: str,
        deep_link: str | None,
        url: str | None,
        timeout: float,
        warnings: list[str],
        ok: bool = False,
        message: str = "",
    ) -> LinkResult:
        return LinkResult(
            ok=ok,
            link=link,
            method=method,
            bot_username=link.bot_username,
            deep_link=deep_link,
            qr_ascii=None,
            qr_png=None,
            pairing_code=pairing_code,
            url=url,
            message=message or self._pairing_message(method, url, timeout),
            warnings=warnings,
            logged_in=False,
            token_file=str(self.paths.token_file),
            secrets_file=str(self.paths.secrets_file),
            session=None,
        )

    @staticmethod
    def _pairing_message(method: str, url: str | None, timeout: float) -> str:
        minutes = max(1, int(round(timeout / 60.0)))
        if method == "qr":
            base = (
                "1) Abre la URL de la pagina LAN en el movil y pega el token del bot. "
                "2) Despues envia /start CODE al bot. "
                f"El codigo caduca en {minutes} min y es de un solo uso."
            )
            if url:
                base = f"URL de la pagina: {url} — " + base
            return base
        if method == "code":
            return (
                "Envia /start CODE al bot desde tu cuenta de Telegram. "
                f"El codigo caduca en {minutes} min y es de un solo uso."
            )
        return (
            "Escanea el QR o abre el deep link y pulsa Start; tambien puedes enviar "
            f"/start CODE al bot. El codigo caduca en {minutes} min y es de un solo uso."
        )

    def _notify_on_pairing(
        self,
        on_pairing: Callable[[LinkResult], None] | None,
        result: LinkResult,
        warnings: list[str],
    ) -> None:
        if on_pairing is None:
            return
        try:
            on_pairing(result)
        except Exception as exc:  # el callback NUNCA aborta la vinculacion
            warnings.append(
                f"no se pudieron mostrar las instrucciones de vinculacion: {_safe_message(exc)}"
            )

    # ------------------------------------------------------------------
    # Espera del owner (getUpdates propio)
    # ------------------------------------------------------------------
    def wait_for_owner(
        self,
        api: TelegramAPI,
        link: LinkInfo,
        pairing: PairingState,
        *,
        timeout: float,
        on_tick: Callable[[float], None] | None = None,
    ) -> Owner:
        """Espera a que el owner envie el codigo por chat privado."""
        if not isinstance(pairing, PairingState) or not pairing.code_hash:
            raise LinkError("not_linked", "no hay un codigo de vinculacion activo")
        if pairing.is_expired():
            self._clear_pairing(link)
            raise LinkError("timeout", "el codigo de vinculacion caduco; volve a ejecutar `tgc login`")
        try:
            total = float(timeout)
        except (TypeError, ValueError):
            total = self._default_timeout()
        if total <= 0:
            raise LinkError("timeout", "el tiempo de espera de vinculacion debe ser mayor que 0")
        max_attempts = self._pairing_max_attempts()
        self.stop_daemon_if_running()
        deadline = time.monotonic() + total
        offset: int | None = None
        attempts = int(pairing.attempts or 0)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if on_tick is not None:
                try:
                    on_tick(max(0.0, remaining))
                except Exception:
                    pass
            poll_timeout = int(max(1, min(20, remaining)))
            try:
                updates = api.get_updates(offset=offset, timeout=poll_timeout)
            except TelegramError as exc:
                if getattr(exc, "is_conflict", None) and exc.is_conflict():
                    raise LinkError(
                        "conflict",
                        "Telegram devolvio 409: otro proceso esta consumiendo los updates "
                        "de este bot. Deten el daemon (`tgc stop`) y reintenta.",
                    ) from exc
                if exc.is_rate_limited():
                    wait = min(3.0, float(exc.retry_after or 1.0))
                    time.sleep(max(0.1, wait))
                    continue
                description = crypto.redact(exc.description) or "error de Telegram"
                raise LinkError(
                    "timeout",
                    f"no se pudo consultar Telegram mientras se esperaba el owner: {description}",
                ) from exc
            except Exception as exc:
                raise LinkError(
                    "timeout",
                    f"no se pudo consultar Telegram mientras se esperaba el owner: {_safe_message(exc)}",
                ) from exc
            for update in updates or []:
                if not isinstance(update, Mapping):
                    continue
                try:
                    update_id = int(update.get("update_id") or 0)
                except (TypeError, ValueError):
                    continue
                offset = max(offset or 0, update_id + 1)
                message = update.get("message")
                if not isinstance(message, Mapping):
                    continue
                chat = message.get("chat")
                if not isinstance(chat, Mapping) or chat.get("type") != "private":
                    continue  # SOLO chat privado
                sender = message.get("from")
                if not isinstance(sender, Mapping) or sender.get("is_bot"):
                    continue
                text = message.get("text")
                candidates = _code_candidates(text if isinstance(text, str) else None)
                matched = False
                for candidate in candidates:
                    if crypto.constant_time_eq(crypto.hash_code(candidate), pairing.code_hash):
                        matched = True
                        break
                if matched:
                    owner = self._owner_from_message(message, pairing.method)
                    self._write_session(link, pairing.method, owner)
                    self._store_offset(offset)
                    self._send_welcome(api, owner)
                    return owner
                if _looks_like_code(text if isinstance(text, str) else None):
                    attempts += 1
                    pairing.attempts = attempts
                    if attempts >= max_attempts:
                        self._clear_pairing(link)
                        raise LinkError(
                            "denied",
                            f"demasiados intentos fallidos ({attempts}/{max_attempts}): "
                            "el codigo quedo anulado por seguridad.",
                        )
                    self._save_pairing(link, pairing)
        self._clear_pairing(link)
        raise LinkError("timeout", "nadie completo la vinculacion a tiempo; el codigo caduco")

    @staticmethod
    def _owner_from_message(message: Mapping[str, Any], method: str) -> Owner:
        chat = message.get("chat") if isinstance(message.get("chat"), Mapping) else {}
        sender = message.get("from") if isinstance(message.get("from"), Mapping) else {}
        try:
            chat_id = int(chat.get("id") or sender.get("id") or 0)
        except (TypeError, ValueError):
            chat_id = 0
        try:
            user_id = int(sender.get("id") or chat_id)
        except (TypeError, ValueError):
            raise LinkError("denied", "el mensaje de vinculacion no trae un usuario valido") from None
        if not user_id or not chat_id:
            raise LinkError("denied", "el mensaje de vinculacion no trae un chat privado valido")
        username = sender.get("username")
        first_name = sender.get("first_name")
        return Owner(
            user_id=user_id,
            chat_id=chat_id,
            username=str(username) if username else None,
            first_name=str(first_name) if first_name else None,
            linked_at=now(),
            link_method=str(method or "token"),
        )

    def _send_welcome(self, api: TelegramAPI, owner: Owner) -> None:
        """Mensaje de bienvenida (mejor esfuerzo; nunca rompe la vinculacion)."""
        text = (
            "✅ Sesion iniciada.\n"
            "Ya podes hablarle al bot; envia /help para ver los comandos disponibles."
        )
        try:
            api.send_message(owner.chat_id, text)
        except Exception as exc:  # pragma: no cover - red/telegram
            log.debug("no se pudo enviar la bienvenida de vinculacion: %s", _safe_message(exc))

    def _store_offset(self, offset: int | None) -> None:
        """Avanza el offset persistido para que el daemon no repita el /start."""
        if offset is None:
            return
        try:
            state = config.load_state(self.paths)
            state["update_offset"] = int(offset)
            config.save_state(self.paths, state)
        except Exception:  # pragma: no cover - mejor esfuerzo
            pass

    # ------------------------------------------------------------------
    # Login core (pairing + espera + sesion)
    # ------------------------------------------------------------------
    def _login_core(
        self,
        token: str,
        me: Mapping[str, Any],
        link: LinkInfo,
        *,
        method: str,
        timeout: float | None,
        render_qr: bool,
        on_pairing: Callable[[LinkResult], None] | None,
        url: str | None,
        warnings: list[str],
        charset: str = "auto",
        code: str | None = None,
    ) -> LinkResult:
        timeout_value = float(timeout) if timeout is not None else self._default_timeout()
        if timeout_value <= 0:
            raise LinkError("timeout", "el tiempo de espera de vinculacion debe ser mayor que 0")
        api = self._new_api(token, link.api_base)
        if code:
            pairing = self._make_pairing(link, method=method, code=code)
        else:
            pairing = self.begin_pairing(link, method=method)
        pairing_code = self.last_pairing_code or code or ""
        deep_link = self._deep_link(link.bot_username, pairing_code)
        if deep_link is None:
            warnings.append("el bot no tiene username; comparti solo el codigo /start CODE")
        provisional = self._provisional(
            link,
            method=method,
            pairing_code=pairing_code,
            deep_link=deep_link,
            url=url,
            timeout=timeout_value,
            warnings=warnings,
        )
        if render_qr and deep_link:
            self.render_pairing(provisional, charset=charset)
        # El CLI muestra codigo/QR/URL mientras esperamos al owner.
        self._notify_on_pairing(on_pairing, provisional, warnings)
        owner = self.wait_for_owner(api, link, pairing, timeout=timeout_value)
        refreshed = self._refresh_link()
        if refreshed.owner is None:
            refreshed.owner = owner
        session = self._session()
        result = LinkResult(
            ok=True,
            link=refreshed,
            method=method,
            bot_username=link.bot_username,
            deep_link=deep_link,
            qr_ascii=provisional.qr_ascii,
            qr_png=provisional.qr_png,
            pairing_code=None,  # consumido: no se devuelve el codigo en claro
            url=url,
            message=f"Sesion iniciada con @{link.bot_username or 'bot'}",
            warnings=warnings,
            logged_in=True,
            token_file=str(self.paths.token_file),
            secrets_file=str(self.paths.secrets_file),
            session=session,
        )
        log.info(
            "sesion iniciada method=%s bot=%s owner=%s",
            method,
            link.bot_username,
            owner.user_id,
        )
        return result

    # ------------------------------------------------------------------
    # Compat v1.0: link_with_token / link_qr
    # ------------------------------------------------------------------
    def link_with_token(
        self,
        token: str,
        *,
        api_base: str | None = None,
        method: str = "token",
        force: bool = False,
        pair_timeout: float | None = None,
        render_qr: bool = True,
        on_pairing: Callable[[LinkResult], None] | None = None,
    ) -> LinkResult:
        """Atajo v1.0: valida el token, lo guarda y hace login en un paso."""
        clean = (token or "").strip()
        if not clean:
            raise LinkError("bad_token", "falta el token del bot", hint="pega el token de @BotFather")
        self._migrate()
        warnings: list[str] = []
        session = self._session()
        already = bool(session and session.get("owner"))
        if already and not force:
            bot_info = session.get("bot") if isinstance(session.get("bot"), Mapping) else {}
            username = bot_info.get("username")
            raise LinkError(
                "already_linked",
                "ya hay una sesion iniciada"
                + (f" (@{username})" if username else "")
                + "; usa --force para reemplazarla.",
                hint="o `tgc logout` primero",
            )
        if already and force:
            backup = self._backup_credentials()
            if backup:
                warnings.append(f"credenciales anteriores guardadas en {backup}")
            self._update_secrets(session=None, pairing=None)
        base = self._effective_api_base(api_base)
        me = self.validate_token(clean, api_base=base)
        _, token_warnings = self._persist_token(
            clean, api_base=base, encrypt=None, warn_plain=False
        )
        warnings.extend(token_warnings)
        link = self._working_link(me, method=str(method or "token"), api_base=base)
        return self._login_core(
            clean,
            me,
            link,
            method=str(method or "token"),
            timeout=pair_timeout,
            render_qr=render_qr,
            on_pairing=on_pairing,
            url=None,
            warnings=warnings,
        )

    def link_qr(
        self,
        *,
        token: str | None = None,
        api_base: str | None = None,
        force: bool = False,
        timeout: float | None = None,
        on_pairing: Callable[[LinkResult], None] | None = None,
    ) -> LinkResult:
        """Vincula con QR/pagina LAN: captura el token desde el movil y hace login."""
        wait_timeout = float(timeout) if timeout is not None else self._default_timeout()
        if wait_timeout <= 0:
            raise LinkError("timeout", "el tiempo de espera de vinculacion debe ser mayor que 0")
        self._migrate()
        clean = (token or os.environ.get(ENV_BOT_TOKEN) or "").strip()
        if clean:
            # Si el token ya se conoce no hace falta la pagina LAN.
            return self.link_with_token(
                clean,
                api_base=api_base,
                method="qr",
                force=force,
                pair_timeout=wait_timeout,
                render_qr=True,
                on_pairing=on_pairing,
            )
        warnings: list[str] = []
        session = self._session()
        already = bool(session and session.get("owner"))
        if already and not force:
            bot_info = session.get("bot") if isinstance(session.get("bot"), Mapping) else {}
            username = bot_info.get("username")
            raise LinkError(
                "already_linked",
                "ya hay una sesion iniciada"
                + (f" (@{username})" if username else "")
                + "; usa --force para reemplazarla.",
                hint="o `tgc logout` primero",
            )
        if already and force:
            backup = self._backup_credentials()
            if backup:
                warnings.append(f"credenciales anteriores guardadas en {backup}")
            self._update_secrets(session=None, pairing=None)
        base = self._effective_api_base(api_base)
        # Codigo pre-generado: se muestra junto a la URL, antes de tener el token.
        code = crypto.random_code(8)
        self.last_pairing_code = code

        def accept(candidate: str) -> dict:
            return self.validate_token(candidate, api_base=base)

        page = _LanTokenPage(on_token=accept, code=code, ttl=PAGE_TTL)
        try:
            url = page.start()
        except LanPairError as exc:
            raise LinkError("lan", exc.message) from exc
        placeholder = LinkInfo(version=1, api_base=base, link_method="qr")
        provisional = self._provisional(
            placeholder,
            method="qr",
            pairing_code=code,
            deep_link=None,
            url=url,
            timeout=wait_timeout,
            warnings=warnings,
        )
        self._notify_on_pairing(on_pairing, provisional, warnings)
        try:
            deadline = time.monotonic() + min(PAGE_TTL, max(wait_timeout, 1.0))
            accepted: tuple[str, dict] | None = None
            while accepted is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise LinkError(
                        "timeout",
                        "nadie pego el token en la pagina LAN a tiempo (caduca a los "
                        f"{int(PAGE_TTL)} s)",
                    )
                outcome = page.wait(min(remaining, 1.0))
                if outcome is not None:
                    accepted = outcome
            token_clean, me = accepted
            _, token_warnings = self._persist_token(
                token_clean, api_base=base, encrypt=None, warn_plain=False
            )
            warnings.extend(token_warnings)
            link = self._working_link(me, method="qr", api_base=base)
            return self._login_core(
                token_clean,
                me,
                link,
                method="qr",
                timeout=wait_timeout,
                render_qr=True,
                on_pairing=on_pairing,
                url=url,
                warnings=warnings,
                code=code,
            )
        finally:
            page.stop()

    # ------------------------------------------------------------------
    # Vinculacion / sesion P2P por LAN
    # ------------------------------------------------------------------
    def link_lan(
        self,
        *,
        role: Literal["serve", "join"],
        code: str | None = None,
        peer: Any = None,
        timeout: float | None = None,
        auto_approve: bool = False,
    ) -> LinkResult:
        """Publica (``serve``) o recibe (``join``) token+sesion por la LAN."""
        if role not in ("serve", "join"):
            raise LinkError("lan", f"rol LAN invalido: {role!r} (usa serve o join)")
        wait_timeout = float(timeout) if timeout is not None else self._default_timeout()
        if wait_timeout <= 0:
            raise LinkError("timeout", "el tiempo de espera LAN debe ser mayor que 0")
        if role == "serve":
            return self._lan_serve(code=code, timeout=wait_timeout, auto_approve=auto_approve)
        return self._lan_join(code=code, peer=peer, timeout=wait_timeout)

    def _lan_serve(self, *, code: str | None, timeout: float, auto_approve: bool) -> LinkResult:
        link = self.require_linked()
        token = self._token_from_link(link)
        payload = PairPayload(
            token=token,
            api_base=link.api_base,
            bot_username=link.bot_username,
            bot_id=link.bot_id,
            owner=_to_dict(link.owner) if link.owner is not None else None,
            source="lan",
        )
        warnings: list[str] = []
        on_approve: Callable[[Peer], bool] | None = None
        if auto_approve:
            on_approve = lambda _peer: True  # noqa: E731 - aprobacion automatica explicita
        host = PairHost(name=_host_name(), on_approve=on_approve, code=code)
        host.payload = payload
        try:
            host.start()
        except LanPairError as exc:
            raise LinkError("lan", exc.message) from exc
        try:
            _write_stderr(f"Código de vinculación: {host.code}")
            _write_stderr(f"  En el otro equipo: tgc login lan --join --code {host.code}")
            if not auto_approve:
                _write_stderr("  Aprueba la conexion cuando el otro equipo se conecte.")
            received = host.wait_payload(timeout)
        finally:
            host.stop()
        if received is None:
            raise LinkError(
                "timeout",
                f"nadie recibio el link por LAN en {int(timeout)} s; "
                "el codigo quedo anulado (vuelve a ejecutar `tgc login lan --serve`)",
            )
        stopped = self.stop_daemon_if_running()
        warnings.append(
            "La sesion se transfirio: este equipo NO debe correr el daemon del mismo bot "
            "(Telegram devolveria 409 si hay dos instancias)."
        )
        if stopped:
            warnings.append("Se detuvo el daemon local para no duplicar el polling.")
        return LinkResult(
            ok=True,
            link=link,
            method="lan",
            bot_username=link.bot_username,
            pairing_code=host.code,
            url=None,
            message="Sesion publicada y transferida por LAN.",
            warnings=warnings,
            logged_in=True,
            token_file=str(self.paths.token_file),
            secrets_file=str(self.paths.secrets_file),
            session=self._session(),
        )

    def _lan_join(self, *, code: str | None, peer: Any, timeout: float) -> LinkResult:
        self._migrate()
        clean_code = (code or "").strip().upper()
        if not clean_code:
            raise LinkError(
                "lan",
                "falta el codigo de vinculacion (--code); el equipo de origen lo muestra al publicar",
            )
        session = self._session()
        if session is not None and session.get("owner"):
            raise LinkError(
                "already_linked",
                "este equipo ya tiene una sesion iniciada; usa `tgc logout` antes de recibir otra por LAN",
            )
        peers: list[Peer] = []
        try:
            peers = discover(timeout=min(5.0, max(1.0, timeout)))
        except LanPairError as exc:
            # Si el usuario indico --peer, el descubrimiento UDP no es necesario.
            if not peer:
                raise self._map_lan_error(exc) from exc
        if not peers and not peer:
            raise LinkError(
                "lan",
                "no se encontro ningun peer en la LAN (misma WiFi, puerto UDP 45454 libre); "
                "tambien podes indicar --peer IP:PUERTO",
            )
        target = self._select_peer(peers, peer)
        client = PairClient(target, clean_code, timeout=max(5.0, min(timeout, 60.0)))
        try:
            payload = client.fetch()
        except LanPairError as exc:
            raise self._map_lan_error(exc) from exc
        resolved_base = self._effective_api_base(payload.api_base)
        me = self.validate_token(payload.token, api_base=resolved_base)
        warnings: list[str] = []
        if payload.bot_id and int(me.get("id") or 0) != int(payload.bot_id):
            warnings.append(
                "el token recibido pertenece a un bot distinto del anunciado; "
                "se guarda el que valido Telegram"
            )
        owner = Owner.from_dict(payload.owner)
        if owner is None:
            raise LinkError(
                "lan",
                "la sesion recibida no incluye owner; el equipo de origen debe estar logueado",
            )
        self.stop_daemon_if_running()
        self._persist_token(payload.token, api_base=resolved_base, encrypt=None, warn_plain=False)
        owner.link_method = "lan"
        link = self._working_link(me, method="lan", api_base=resolved_base)
        link.owner = owner
        written = self._write_session(link, "lan", owner)
        refreshed = self._refresh_link()
        if refreshed.owner is None:
            refreshed.owner = owner
        warnings.append(
            "El equipo de origen ya no debe correr el daemon del mismo bot: Telegram "
            "permite un solo poller (409 si hay dos instancias)."
        )
        return LinkResult(
            ok=True,
            link=refreshed,
            method="lan",
            bot_username=link.bot_username,
            deep_link=None,
            pairing_code=None,
            url=None,
            message="Sesion recibida por LAN y guardada en este equipo.",
            warnings=warnings,
            logged_in=True,
            token_file=str(self.paths.token_file),
            secrets_file=str(self.paths.secrets_file),
            session=written,
        )

    def _map_lan_error(self, exc: LanPairError) -> LinkError:
        mapping = {
            "no_peer": "lan",
            "no_code": "lan",
            "denied": "denied",
            "crypto": "lan",
            "timeout": "timeout",
            "protocol": "lan",
        }
        code = mapping.get(str(getattr(exc, "code", "")), "lan")
        return LinkError(code, exc.message or str(exc))

    def _select_peer(self, peers: list[Peer], selector: Any) -> Peer:
        if isinstance(selector, Peer):
            return selector
        text = str(selector or "").strip()
        if text:
            host, _, raw_port = text.partition(":")
            host = host.strip()
            port: int | None = None
            if raw_port:
                try:
                    port = int(raw_port.strip())
                except ValueError:
                    raise LinkError("lan", f"peer invalido: {text!r} (usa IP:PUERTO)") from None
            for candidate in peers:
                if candidate.host == host and (port is None or candidate.port == port):
                    return candidate
            if port is not None:
                return Peer(
                    instance_id="manual",
                    name=host,
                    host=host,
                    port=port,
                    fingerprint="",
                    version="",
                )
            raise LinkError(
                "lan",
                f"no se encontro el peer {host!r} en la LAN; indica IP:PUERTO si el descubrimiento falla",
            )
        if len(peers) == 1:
            return peers[0]
        if not sys.stdin.isatty():
            raise LinkError(
                "lan",
                f"hay {len(peers)} peers en la LAN y no hay TTY para elegir; usa --peer IP:PUERTO",
            )
        _write_stderr("Peers encontrados en la LAN:")
        for index, candidate in enumerate(peers, 1):
            _write_stderr(
                f"  {index}) {candidate.name} — {candidate.host}:{candidate.port} "
                f"(huella {candidate.fingerprint or '?'})"
            )
        try:
            answer = input("Elige el peer [1]: ").strip() or "1"
            index = int(answer)
        except (EOFError, KeyboardInterrupt, ValueError):
            raise LinkError("denied", "seleccion de peer cancelada") from None
        if not 1 <= index <= len(peers):
            raise LinkError("denied", "opcion de peer fuera de rango")
        return peers[index - 1]

    # ------------------------------------------------------------------
    # Compat v1.0: unlink / rotate_token / require_linked
    # ------------------------------------------------------------------
    def unlink(self, *, keep_token: bool = False) -> None:
        """Compat ``tgc unlink``: logout total o solo sesion (``keep_token``)."""
        self._migrate()
        session = self._session()
        stored = self._stored_token()
        if session is None and (keep_token or stored is None):
            raise LinkError("not_linked", "no hay ninguna vinculacion que eliminar")
        self.logout(delete_token=not keep_token)

    def rotate_token(self, new_token: str) -> None:
        """Valida un token nuevo y reemplaza solo el token (conserva el owner)."""
        clean = (new_token or "").strip()
        if not clean:
            raise LinkError("bad_token", "falta el token nuevo", hint="pega el token de @BotFather")
        self._migrate()
        link = self.require_linked()
        me = self.validate_token(clean, api_base=link.api_base)
        if link.bot_id is not None and int(me.get("id") or 0) != int(link.bot_id):
            raise LinkError(
                "bad_token",
                "el token nuevo pertenece a OTRO bot; para cambiar de bot usa "
                "`tgc logout --all` y luego `tgc set token` + `tgc login --force`",
            )
        self.stop_daemon_if_running()
        saved, _ = self._persist_token(
            clean, api_base=link.api_base, encrypt=None, warn_plain=False
        )
        session = self._session()
        if session is not None:
            session["bot"] = {
                "id": int(me.get("id") or 0) or None,
                "username": self._bot_username(me),
                "name": str(me.get("first_name") or me.get("name") or "") or None,
            }
            session["token_fingerprint"] = str(
                saved.get("fingerprint") or self._fingerprint(clean)
            )
            session["token_encrypted"] = bool(saved.get("encrypted"))
            self._update_secrets(session=session)

    def require_linked(self) -> LinkInfo:
        """Devuelve el ``LinkInfo`` con sesion+token o ``LinkError("not_linked")``."""
        self._migrate()
        link = self._refresh_link()
        if link.owner is None or not link.has_token:
            raise LinkError("not_linked", "no hay ninguna sesion iniciada todavia")
        if self._stored_token() is None:
            raise LinkError(
                "not_linked",
                "no hay token guardado (o no se puede descifrar en este equipo)",
                hint="ejecuta `tgc set token` y despues `tgc login`",
            )
        return link

    def stop_daemon_if_running(self) -> bool:
        """Detiene el daemon local si esta corriendo (solo un poller por bot)."""
        try:
            from . import transport
        except Exception:  # pragma: no cover - transporte no disponible
            return False
        try:
            if not transport.is_alive(self.paths):
                return False
            stopped = bool(transport.stop_daemon(self.paths))
            if stopped:
                log.info("daemon detenido para poder autenticar (getUpdates propio)")
            return stopped
        except Exception as exc:  # pragma: no cover - mejor esfuerzo
            log.warning("no se pudo detener el daemon: %s", _safe_message(exc))
            return False


class _LanTokenPage:
    """Servidor HTTP one-time en la LAN para recibir el token del movil.

    Modelo de amenaza (documentado en ``docs/LINKING.md``): LAN de confianza,
    HTTP sin TLS, secreto de 256 bits en la URL, un unico POST aceptado, TTL de
    600 s y sin escribir el token en ningun log. La pagina solo se sirve para la
    ruta con el secreto; cualquier otra ruta devuelve 404.
    """

    def __init__(
        self,
        *,
        on_token: Callable[[str], dict],
        code: str,
        ttl: float = PAGE_TTL,
    ) -> None:
        self._on_token = on_token
        self._code = code
        self._ttl = float(ttl)
        self.secret = secrets.token_urlsafe(PAGE_URL_SECRET_BYTES)
        self._key = secrets.token_bytes(32)
        self._lock = threading.Lock()
        self._accepted: tuple[str, dict] | None = None
        self._done = threading.Event()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._closed = False

    # -- ciclo de vida --------------------------------------------------
    @property
    def url(self) -> str:
        if self._server is None:
            raise LanPairError("protocol", "la pagina LAN no esta iniciada")
        host = _detect_lan_ip()
        port = int(self._server.server_address[1])
        return f"http://{host}:{port}/{self.secret}"

    def start(self) -> str:
        if self._server is not None:
            return self.url
        page = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "tgc-link/1.0"
            sys_version = ""

            def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
                return  # nunca loguear (podria incluir la URL con secreto)

            def log_error(self, fmt: str, *args: Any) -> None:  # noqa: A003
                return

            # -- utilidades de respuesta ---------------------------------
            def _send_html(self, status: int, body: str) -> None:
                data = (
                    "<!doctype html><html lang=\"es\"><head><meta charset=\"utf-8\">"
                    "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
                    "<title>Vincular telegram-cli</title></head><body>"
                    f"{body}</body></html>"
                ).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("X-Frame-Options", "DENY")
                self.end_headers()
                try:
                    self.wfile.write(data)
                except OSError:
                    pass

            def _authorized(self) -> bool:
                path = urllib.parse.urlsplit(self.path).path
                expected = "/" + page.secret
                return path in (expected, expected + "/")

            def _not_found(self) -> None:
                self._send_html(
                    404,
                    "<h1>Enlace no valido</h1><p>Esta pagina de vinculacion no existe "
                    "o ya fue usada.</p>",
                )

            def do_GET(self) -> None:  # noqa: N802 - API de http.server
                if not self._authorized():
                    self._not_found()
                    return
                if page._done.is_set():
                    self._send_html(
                        410, "<h1>Pagina ya usada</h1><p>Este enlace era de un solo uso.</p>"
                    )
                    return
                self._send_html(200, page._form_html())

            def do_POST(self) -> None:  # noqa: N802 - API de http.server
                if not self._authorized():
                    self._not_found()
                    return
                if page._done.is_set():
                    self._send_html(
                        410, "<h1>Pagina ya usada</h1><p>Este enlace era de un solo uso.</p>"
                    )
                    return
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except (TypeError, ValueError):
                    length = 0
                if length <= 0 or length > PAGE_MAX_BODY_BYTES:
                    self._send_html(400, page._error_html("Peticion invalida."))
                    return
                try:
                    raw = self.rfile.read(length).decode("utf-8", "replace")
                except OSError:
                    return
                form = urllib.parse.parse_qs(raw, keep_blank_values=True)
                token = (form.get("token") or [""])[0].strip()
                encrypted = (form.get("token_enc") or [""])[0].strip()
                if encrypted and not token:
                    decrypted = page._decrypt(encrypted)
                    if decrypted is None:
                        self._send_html(
                            400,
                            page._error_html(
                                "No se pudo descifrar el token en el servidor. "
                                "Volve a abrir la pagina e intenta otra vez."
                            ),
                        )
                        return
                    token = decrypted
                if not token:
                    self._send_html(
                        400, page._error_html("Pega el token del bot antes de enviar.")
                    )
                    return
                ok, message, me = page._accept(token)
                if not ok:
                    self._send_html(400, page._error_html(message))
                    return
                self._send_html(200, page._success_html(me))
                try:
                    self.wfile.flush()
                except OSError:
                    pass
                # Cerrar el servidor tras responder el unico POST valido.
                threading.Thread(target=page.stop, name="tgc-page-close", daemon=True).start()

        try:
            self._server = ThreadingHTTPServer(("0.0.0.0", 0), Handler)
        except OSError as exc:
            raise LanPairError(
                "protocol", f"no se pudo abrir la pagina LAN: {exc}"
            ) from exc
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever, name="tgc-link-page", daemon=True
        )
        self._thread.start()
        return self.url

    def wait(self, timeout: float) -> tuple[str, dict] | None:
        """Espera el token (``(token, getMe)``) o ``None`` si vence el tiempo."""
        if not self._done.wait(max(0.05, float(timeout))):
            return None
        if self._closed:
            return None
        with self._lock:
            return self._accepted

    def stop(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        server = self._server
        self._server = None
        if server is not None:
            try:
                server.shutdown()
            except Exception:
                pass
            try:
                server.server_close()
            except Exception:
                pass
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._thread = None

    # -- logica ---------------------------------------------------------
    def _accept(self, token: str) -> tuple[bool, str, dict]:
        with self._lock:
            if self._done.is_set():
                return False, "Esta pagina ya se uso; el token no se acepto de nuevo.", {}
        candidate = (token or "").strip()
        if not candidate or len(candidate) > 256 or "\n" in candidate or "\r" in candidate:
            return False, "El token tiene un formato invalido.", {}
        try:
            me = self._on_token(candidate)
        except LinkError as exc:
            return False, _safe_message(exc), {}
        except Exception as exc:  # noqa: BLE001 - nunca filtrar el token
            return False, f"Token invalido: {_safe_message(exc)}", {}
        with self._lock:
            if self._done.is_set():
                return False, "Esta pagina ya se uso.", {}
            self._accepted = (candidate, dict(me))
            self._done.set()
        return True, "Token aceptado", dict(me)

    def _decrypt(self, payload: str) -> str | None:
        """Descifra el POST cifrado por el navegador (AES-GCM efimero)."""
        try:
            blob = json.loads(payload)
            nonce = crypto.b64d(str(blob.get("n") or ""))
            ciphertext = crypto.b64d(str(blob.get("c") or ""))
            if not crypto.has_crypto_backend():
                return None
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM

            plaintext = AESGCM(self._key).decrypt(nonce, ciphertext, b"tgc-link-page")
            return plaintext.decode("utf-8").strip()
        except Exception:
            return None

    # -- HTML -----------------------------------------------------------
    def _form_html(self) -> str:
        key_b64 = crypto.b64e(self._key)
        return f"""
<h1>Vincular telegram-cli</h1>
<p>Pega el <strong>token del bot</strong> que te dio @BotFather.
Se guardara cifrado en este equipo; el token nunca se muestra en pantalla.</p>
<form id="f" method="post" action="/{self.secret}" autocomplete="off">
  <p><input id="token" name="token" type="password" placeholder="123456:ABC..."
     autocomplete="off" autocapitalize="off" spellcheck="false"
     style="width:100%;padding:12px;font-size:16px" required></p>
  <p><button type="submit"
     style="width:100%;padding:14px;font-size:17px">Enviar token</button></p>
</form>
<p style="color:#666;font-size:13px">Solo en tu red WiFi de confianza. Esta pagina
acepta un unico envio y caduca en {int(self._ttl / 60) or 1} minutos.
Despues, envia <code>/start {html.escape(self._code)}</code> al bot en Telegram.</p>
<script>
(function () {{
  var form = document.getElementById('f');
  if (!form) return;
  form.addEventListener('submit', function (event) {{
    var input = document.getElementById('token');
    var value = (input && input.value || '').trim();
    if (!value) {{ event.preventDefault(); return; }}
    try {{
      if (!(window.crypto && window.crypto.subtle && window.isSecureContext)) return;
      event.preventDefault();
      var raw = Uint8Array.from(atob('{key_b64}'), function (ch) {{ return ch.charCodeAt(0); }});
      window.crypto.subtle.importKey('raw', raw, {{ name: 'AES-GCM' }}, false, ['encrypt'])
        .then(function (key) {{
          var nonce = window.crypto.getRandomValues(new Uint8Array(12));
          return window.crypto.subtle.encrypt({{ name: 'AES-GCM', iv: nonce }}, key,
            new TextEncoder().encode(value)).then(function (ct) {{
              var toB64 = function (bytes) {{
                var text = '';
                for (var i = 0; i < bytes.length; i++) text += String.fromCharCode(bytes[i]);
                return btoa(text);
              }};
              var blob = JSON.stringify({{ n: toB64(nonce), c: toB64(new Uint8Array(ct)) }});
              var hidden = document.createElement('input');
              hidden.type = 'hidden'; hidden.name = 'token_enc'; hidden.value = blob;
              form.appendChild(hidden);
              input.disabled = true; input.value = '';
              form.submit();
            }});
        }})
        .catch(function () {{ /* fallback: envio normal */ form.submit(); }});
    }} catch (err) {{ /* fallback: envio normal */ }}
  }}, false);
}})();
</script>
"""

    def _success_html(self, me: Mapping[str, Any]) -> str:
        username = self._username(me)
        deep = (
            f"https://t.me/{html.escape(username)}?start={html.escape(self._code)}"
            if username
            else None
        )
        link = (
            f'<p><a href="{deep}" style="font-size:17px">Abrir el bot en Telegram</a></p>'
            if deep
            else ""
        )
        return f"""
<h1>✅ Token recibido</h1>
<p>El CLI ya tiene el token y esta esperando la confirmacion en Telegram.
Ya puedes cerrar esta pagina.</p>
{link}
<p>En Telegram, envia al bot:</p>
<p style="font-size:22px"><code>/start {html.escape(self._code)}</code></p>
<p style="color:#666;font-size:13px">El codigo caduca en
{int(self._ttl / 60) or 1} minutos y es de un solo uso.</p>
"""

    def _error_html(self, message: str) -> str:
        return f"""
<h1>No se pudo validar</h1>
<p>{html.escape(message or 'Token invalido')}</p>
<p><a href="/{self.secret}">Volver a intentarlo</a></p>
<p style="color:#666;font-size:13px">No se guardo ningun token.</p>
"""

    @staticmethod
    def _username(me: Mapping[str, Any]) -> str | None:
        raw = me.get("username")
        return str(raw).strip().lstrip("@") if raw else None
