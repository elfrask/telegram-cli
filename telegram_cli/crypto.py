"""Cifrado del token en reposo, secretos efimeros y redaccion de logs.

* Si ``cryptography`` esta instalado se usa **AES-256-GCM** con una clave local
  de 32 bytes en ``<home>/key`` (permisos ``0600``).
* Si falta, se degrada a ``plain-b64`` (base64 del token) con permisos ``0600``
  y un aviso explicito en el log: es el fallback documentado del contrato. El
  bloque guardado conserva ``alg`` para poder descifrar ambos formatos.
* El import de ``cryptography`` es perezoso: importar este modulo nunca falla
  por una dependencia opcional.

Tambien implementa las utilidades que usan el resto de modulos: ``redact``
(nunca filtrar un token a logs/historial/errores), codigos de vinculacion y
comparaciones en tiempo constante.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import re
import secrets
from pathlib import Path
from typing import Any, Mapping

from . import config, errors

__all__ = [
    "CryptoError",
    "has_crypto_backend",
    "ensure_key",
    "encrypt_secret",
    "decrypt_secret",
    "redact",
    "redact_deep",
    "random_code",
    "random_secret",
    "hash_code",
    "constant_time_eq",
    "b64e",
    "b64d",
]

log = logging.getLogger(__name__)

KEY_SIZE = 32
NONCE_SIZE = 12
AAD = b"telegram-cli:v1"
SECRET_VERSION = 1
ALG_AES_GCM = "aes-256-gcm"
ALG_PLAIN_B64 = "plain-b64"
# Base32 sin caracteres ambiguos (sin I, L, O, 0, 1) tal y como fija el contrato.
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"

_crypto_backend: Any = None
_crypto_checked = False


class CryptoError(errors.TgcError):
    """Fallo de cifrado/descifrado o de la clave local."""

    default_exit_code = errors.EXIT_ERROR if hasattr(errors, "EXIT_ERROR") else 1


# ---------------------------------------------------------------------------
# Backend opcional
# ---------------------------------------------------------------------------
def has_crypto_backend() -> bool:
    """``True`` si ``cryptography`` (AES-GCM) esta disponible."""
    global _crypto_backend, _crypto_checked
    if _crypto_checked:
        return _crypto_backend is not None
    _crypto_checked = True
    try:  # pragma: no cover - depende del entorno
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        _crypto_backend = AESGCM
    except Exception:
        _crypto_backend = None
        log.debug("cryptography no disponible: se usará el fallback plain-b64")
    return _crypto_backend is not None


def _aesgcm_class() -> Any:
    if not has_crypto_backend():
        raise CryptoError(
            "esta operación requiere el paquete opcional `cryptography`",
            hint="instalá `pip install telegram-cli[crypto]` para cifrar el token en reposo",
        )
    return _crypto_backend


# ---------------------------------------------------------------------------
# Clave local
# ---------------------------------------------------------------------------
def ensure_key(paths: config.Paths) -> bytes:
    """Crea (si falta) y devuelve la clave local de 32 bytes con permisos 0600."""
    paths.ensure()
    key_file = Path(paths.key_file)
    try:
        data = key_file.read_bytes()
    except FileNotFoundError:
        data = b""
    except OSError as exc:
        raise CryptoError(f"no se pudo leer la clave local: {exc.strerror}") from exc
    if data:
        if len(data) != KEY_SIZE:
            raise CryptoError(
                f"la clave local {key_file} es inválida (se esperaban {KEY_SIZE} bytes)",
                hint="si el token guardado deja de descifrarse, volvé a vincular con `tgc link`",
            )
        return data
    key = secrets.token_bytes(KEY_SIZE)
    config.atomic_write_bytes(key_file, key, mode=0o600)
    log.debug("clave local creada en %s", key_file)
    return key


# ---------------------------------------------------------------------------
# Secretos (token del bot)
# ---------------------------------------------------------------------------
def encrypt_secret(paths: config.Paths, plaintext: str) -> dict[str, Any]:
    """Cifra ``plaintext`` y devuelve el blob serializable para ``link.json``."""
    if not isinstance(plaintext, str) or plaintext == "":
        raise CryptoError("no hay token para cifrar")
    if has_crypto_backend():
        key = ensure_key(paths)
        nonce = os.urandom(NONCE_SIZE)
        try:
            ciphertext = _aesgcm_class()(key).encrypt(nonce, plaintext.encode("utf-8"), AAD)
        except Exception as exc:  # pragma: no cover - defensivo
            raise CryptoError(f"no se pudo cifrar el token: {exc}") from exc
        return {
            "v": SECRET_VERSION,
            "alg": ALG_AES_GCM,
            "nonce": b64e(nonce),
            "data": b64e(ciphertext),
        }
    log.warning(
        "cryptography no está instalado: el token se guarda en base64 SIN cifrar "
        "(archivo con permisos 0600). Instalá el extra `crypto` para cifrarlo."
    )
    return {
        "v": SECRET_VERSION,
        "alg": ALG_PLAIN_B64,
        "data": b64e(plaintext.encode("utf-8")),
    }


def decrypt_secret(paths: config.Paths, blob: Mapping[str, Any] | None) -> str:
    """Descifra un blob de :func:`encrypt_secret` (AES-GCM o ``plain-b64``)."""
    if not blob or not isinstance(blob, Mapping):
        raise CryptoError("no hay token guardado (vinculá el bot con `tgc link`)")
    algorithm = str(blob.get("alg") or "")
    data = blob.get("data")
    if not isinstance(data, str) or not data:
        raise CryptoError("el token guardado está corrupto (falta `data`)")
    if algorithm == ALG_AES_GCM:
        nonce = blob.get("nonce")
        if not isinstance(nonce, str) or not nonce:
            raise CryptoError("el token guardado está corrupto (falta `nonce`)")
        if not has_crypto_backend():
            raise CryptoError(
                "el token está cifrado con AES-256-GCM pero falta `cryptography`",
                hint="instalá `pip install telegram-cli[crypto]` o volvé a vincular",
            )
        key = ensure_key(paths)
        try:
            plaintext = _aesgcm_class()(key).decrypt(
                b64d(nonce), b64d(data), AAD
            )
        except Exception as exc:
            raise CryptoError(
                "no se pudo descifrar el token (¿clave local distinta?)",
                hint="volvé a vincular con `tgc link --force`",
            ) from exc
        return plaintext.decode("utf-8")
    if algorithm == ALG_PLAIN_B64 or (not algorithm and "nonce" not in blob):
        # v1.1: el token en claro en key.token es un modo SOPORTADO (0600), no un
        # fallback de error; solo se informa a nivel debug (doctor avisa en su UI).
        log.debug(
            "token sin cifrar (key.token en claro); `tgc set token --encrypt` lo cifra"
        )
        try:
            return b64d(data).decode("utf-8")
        except (ValueError, UnicodeDecodeError) as exc:
            raise CryptoError("el token guardado está corrupto (base64 inválido)") from exc
    raise CryptoError(f"formato de token desconocido: alg={algorithm or '?'}")


# ---------------------------------------------------------------------------
# Redaccion
# ---------------------------------------------------------------------------
_TOKEN_RE = re.compile(r"(?<!\d)(\d{6,}):([A-Za-z0-9_-]{25,})")
_CODE_RE = re.compile(r"(?<![A-Za-z0-9])[A-HJKMNP-Z2-9]{8}(?![A-Za-z0-9])")
_SECRET_KV_RE = re.compile(
    r'(?i)("(?:token|token_enc|secret|auth|password|pairing_code)"\s*:\s*")([^"\\]*(?:\\.[^"\\]*)*)(")'
)
_URL_SECRET_RE = re.compile(r"(?i)([?&](?:secret|token|auth|code)=)([^&\s\"']+)")


def redact(text: str | None) -> str | None:
    """Enmascara tokens de bot, codigos de vinculacion y valores sensibles."""
    if text is None:
        return None
    if not isinstance(text, str):
        text = str(text)
    out = _TOKEN_RE.sub(lambda m: f"{m.group(1)}:***", text)
    out = _SECRET_KV_RE.sub(lambda m: f"{m.group(1)}***{m.group(3)}", out)
    out = _URL_SECRET_RE.sub(lambda m: f"{m.group(1)}***", out)
    out = _CODE_RE.sub("********", out)
    return out


def redact_deep(value: Any) -> Any:
    """Redaccion recursiva para ``meta`` de historial y payloads de log."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, Mapping):
        return {k: redact_deep(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_deep(item) for item in value]
    return value


# ---------------------------------------------------------------------------
# Codigos de vinculacion y utilidades
# ---------------------------------------------------------------------------
def random_code(length: int = 8) -> str:
    """Codigo de vinculacion base32 sin ambiguedades (8 chars por defecto)."""
    length = max(4, min(64, int(length)))
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(length))


def random_secret(nbytes: int = 32) -> str:
    """Secreto hex de ``nbytes`` bytes de entropia (para el IPC del daemon)."""
    return secrets.token_hex(max(8, int(nbytes)))


def hash_code(code: str) -> str:
    """``sha256`` hex de ``code.strip().upper()`` (solo se persiste el hash)."""
    normalized = str(code or "").strip().upper()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def constant_time_eq(a: str, b: str) -> bool:
    """Comparacion en tiempo constante de dos cadenas."""
    if not isinstance(a, str):
        a = str(a)
    if not isinstance(b, str):
        b = str(b)
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def b64e(data: bytes) -> str:
    """Base64 URL-safe con padding (apto para JSON)."""
    if isinstance(data, str):  # pragma: no cover - tolerancia
        data = data.encode("utf-8")
    return base64.urlsafe_b64encode(bytes(data)).decode("ascii")


def b64d(text: str) -> bytes:
    """Decodifica base64 URL-safe o estandar, con o sin padding."""
    if isinstance(text, bytes):
        text = text.decode("ascii")
    raw = str(text).strip()
    if not raw:
        return b""
    padding = "=" * (-len(raw) % 4)
    padded = raw + padding
    for decoder in (base64.urlsafe_b64decode, base64.b64decode):
        try:
            return decoder(padded.encode("ascii"))
        except (ValueError, TypeError):
            continue
    raise ValueError("base64 inválido")
