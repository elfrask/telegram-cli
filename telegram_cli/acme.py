"""Certificados HTTPS automáticos para la mini app (ACME / Let's Encrypt).

``tgc setup-app --https`` necesita una URL HTTPS para que Telegram acepte la
mini app (BotFather exige ``https://``). Este módulo obtiene y renueva un
certificado DV gratuito de Let's Encrypt mediante ACME v2 y el desafío
HTTP-01:

1. levanta temporalmente un servidor HTTP en el puerto 80 que responde
   ``/.well-known/acme-challenge/<token>``;
2. registra una cuenta ACME (clave ECDSA P-256 persistida en
   ``<home>/tls/acme-account.key``) y crea una orden para el hostname;
3. completa el desafío y descarga la cadena PEM;
4. guarda ``fullchain.pem`` + ``privkey.pem`` bajo ``<home>/tls/<host>/``.

``cryptography`` es una dependencia **opcional** (se importa con try/except):
sin ella, ``tgc setup-app --https`` pide usar ``--tls-cert``/``--tls-key`` con
un certificado propio. El resto del runtime sigue siendo stdlib.

El módulo no hace I/O al importarse. No imprime claves privadas ni el código
de la cuenta ACME; los errores se limitan a mensajes del servidor ACME.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import logging
import os
import re
import secrets
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import timezone
from pathlib import Path
from typing import Any, Mapping

from . import config, errors
from .protocol import VERSION, now

__all__ = [
    "AcmeError",
    "ACME_DIRECTORY_URL",
    "ACME_STAGING_URL",
    "has_acme",
    "certificate_info",
    "ensure_certificate",
]

log = logging.getLogger(__name__)

ACME_DIRECTORY_URL = "https://acme-v02.api.letsencrypt.org/directory"
ACME_STAGING_URL = "https://acme-staging-v02.api.letsencrypt.org/directory"
ENV_ACME_DIRECTORY = "TGC_ACME_DIRECTORY"
ENV_ACME_EMAIL = "TGC_ACME_EMAIL"
ENV_CHALLENGE_PORT = "TGC_ACME_CHALLENGE_PORT"

DEFAULT_RENEW_DAYS = 30
CHALLENGE_PREFIX = "/.well-known/acme-challenge/"
USER_AGENT = f"tgc/{VERSION} (+https://github.com/elfrask/telegram-cli)"

try:  # dependencia opcional: solo TLS automático
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, rsa, utils as asym_utils
    from cryptography.hazmat.primitives.asymmetric.ec import EllipticCurvePrivateKey
    from cryptography.x509.oid import NameOID

    _CRYPTO_AVAILABLE = True
except Exception:  # pragma: no cover - depende del entorno
    x509 = None  # type: ignore[assignment]
    hashes = None  # type: ignore[assignment]
    serialization = None  # type: ignore[assignment]
    ec = None  # type: ignore[assignment]
    rsa = None  # type: ignore[assignment]
    asym_utils = None  # type: ignore[assignment]
    EllipticCurvePrivateKey = None  # type: ignore[assignment,misc]
    NameOID = None  # type: ignore[assignment]
    _CRYPTO_AVAILABLE = False


class AcmeError(errors.TgcError):
    """No se pudo obtener/renovar el certificado automático."""

    default_exit_code = errors.EXIT_ERROR


def has_acme() -> bool:
    return bool(_CRYPTO_AVAILABLE)


def _require_crypto() -> None:
    if not _CRYPTO_AVAILABLE:
        raise AcmeError(
            "HTTPS automático requiere el paquete opcional `cryptography`.",
            hint=(
                "instalá `telegram-cli[crypto]`, o pasá un certificado propio "
                "con --tls-cert y --tls-key"
            ),
        )


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(bytes(data)).rstrip(b"=").decode("ascii")


def _safe_host_dirname(host: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9.-]+", "_", host.strip().lower()).strip("._")
    if not clean or ".." in clean:
        raise AcmeError(f"hostname inválido para TLS automático: {host!r}")
    return clean[:180]


def _normalize_host(host: str) -> str:
    text = str(host or "").strip().lower().rstrip(".")
    if not text or any(ch.isspace() for ch in text) or "/" in text or ":" in text:
        raise AcmeError("el certificado automático solo sirve para un nombre DNS (no IP)")
    try:
        import ipaddress

        ipaddress.ip_address(text)
    except ValueError:
        pass
    else:
        raise AcmeError(
            "Let's Encrypt HTTP-01 necesita un hostname DNS; usá --dns-provider "
            "sslip.io/nip.io (no una IP literal) o un certificado propio."
        )
    if text == "localhost" or text.endswith(".localhost"):
        raise AcmeError(
            "localhost no se puede certificar con Let's Encrypt; usá HTTP en "
            "local o un certificado propio."
        )
    return text


def _certificate_paths(paths: config.Paths, host: str) -> tuple[Path, Path, Path]:
    directory = Path(paths.tls_dir) / _safe_host_dirname(host)
    return directory / "fullchain.pem", directory / "privkey.pem", directory


def _read_certificate(cert_path: Path) -> Any:
    _require_crypto()
    try:
        data = Path(cert_path).read_bytes()
        return x509.load_pem_x509_certificate(data)
    except Exception:
        return None


def _not_after_timestamp(cert: Any) -> float:
    try:
        return float(cert.not_valid_after_utc.timestamp())
    except AttributeError:  # pragma: no cover - cryptography antigua
        return float(cert.not_valid_after.replace(tzinfo=timezone.utc).timestamp())


def certificate_info(cert_path: str | os.PathLike[str]) -> dict[str, Any] | None:
    """Inspecciona el certificado (sin clave) y devuelve validez/datos SAN."""
    if not _CRYPTO_AVAILABLE:
        return None
    cert = _read_certificate(Path(cert_path))
    if cert is None:
        return None
    try:
        not_after = _not_after_timestamp(cert)
        hosts: list[str] = []
        try:
            extension = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
            hosts = list(extension.value.get_values_for_type(x509.DNSName))
        except x509.ExtensionNotFound:
            pass
        try:
            subject = cert.subject.rfc4514_string()
        except Exception:  # pragma: no cover
            subject = ""
        try:
            issuer = cert.issuer.rfc4514_string()
        except Exception:  # pragma: no cover
            issuer = ""
        return {
            "not_after": not_after,
            "days_left": (not_after - now()) / 86400.0,
            "hosts": hosts,
            "subject": subject,
            "issuer": issuer,
        }
    except Exception:
        return None


def _private_key_matches_cert(cert_path: Path, key_path: Path) -> bool:
    _require_crypto()
    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        cert_der = cert.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        key_der = key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        return cert_der == key_der
    except Exception:
        return False


def _existing_certificate(paths: config.Paths, host: str) -> dict[str, Any] | None:
    cert_path, key_path, host_dir = _certificate_paths(paths, host)
    if not cert_path.is_file() or not key_path.is_file():
        return None
    info = certificate_info(cert_path)
    if info is None:
        return None
    if info["days_left"] <= 0:
        return None
    hosts = {str(item).lower().rstrip(".") for item in info.get("hosts") or []}
    if hosts and host not in hosts:
        return None
    if not _private_key_matches_cert(cert_path, key_path):
        return None
    return {
        "host": host,
        "cert": str(cert_path),
        "key": str(key_path),
        "directory": str(host_dir),
        "not_after": info["not_after"],
        "days_left": info["days_left"],
        "issuer": info.get("issuer"),
    }


def _save_private_key(path: Path, key: Any) -> None:
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    config.atomic_write_bytes(path, pem, mode=0o600)


def _load_or_create_account_key(path: Path) -> Any:
    _require_crypto()
    if path.is_file():
        try:
            key = serialization.load_pem_private_key(path.read_bytes(), password=None)
            if isinstance(key, EllipticCurvePrivateKey):
                return key
        except Exception:
            log.warning("clave de cuenta ACME ilegible; se genera una nueva")
    key = ec.generate_private_key(ec.SECP256R1())
    _save_private_key(path, key)
    return key


def _load_or_create_certificate_key(path: Path) -> Any:
    _require_crypto()
    if path.is_file():
        try:
            return serialization.load_pem_private_key(path.read_bytes(), password=None)
        except Exception:
            log.warning("clave del certificado ilegible; se genera una nueva")
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    _save_private_key(path, key)
    return key


def _jwk_public(public_key: Any) -> dict[str, str]:
    numbers = public_key.public_numbers()
    return {
        "crv": "P-256",
        "kty": "EC",
        "x": _b64url(int(numbers.x).to_bytes(32, "big")),
        "y": _b64url(int(numbers.y).to_bytes(32, "big")),
    }


def _jws_signature(key: Any, data: bytes) -> bytes:
    der = key.sign(data, ec.ECDSA(hashes.SHA256()))
    r, s = asym_utils.decode_dss_signature(der)
    return int(r).to_bytes(32, "big") + int(s).to_bytes(32, "big")


class _ChallengeHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], *, family: int, v6only: bool) -> None:
        self.address_family = family
        self._v6only = bool(v6only)
        super().__init__(address, _ChallengeHandler)

    def server_bind(self) -> None:
        if self.address_family == socket.AF_INET6:
            try:
                self.socket.setsockopt(
                    socket.IPPROTO_IPV6,
                    getattr(socket, "IPV6_V6ONLY", 27),
                    1 if self._v6only else 0,
                )
            except OSError:  # pragma: no cover
                pass
        super().server_bind()


class _ChallengeHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "tgc-acme"
    sys_version = ""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _token(self) -> str | None:
        try:
            path = urllib.parse.urlsplit(self.path).path
        except Exception:
            return None
        if not path.startswith(CHALLENGE_PREFIX):
            return None
        token = path[len(CHALLENGE_PREFIX) :]
        return token or None

    def _respond(self, *, send_body: bool) -> None:
        token = self._token()
        challenges = getattr(self.server, "challenges", {})
        authorization = challenges.get(token) if token else None
        body = (str(authorization) if authorization else "not found").encode("utf-8")
        self.send_response(200 if authorization else 404)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        if send_body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass
        self.close_connection = True

    def do_GET(self) -> None:  # noqa: N802
        self._respond(send_body=True)

    def do_HEAD(self) -> None:  # noqa: N802
        self._respond(send_body=False)


class _ChallengeServer:
    """Servidor HTTP-01 efímero en el puerto 80 de la máquina."""

    def __init__(self, port: int = 80) -> None:
        self.port = int(port)
        self.challenges: dict[str, str] = {}
        self._httpd: _ChallengeHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._started = False

    @property
    def started(self) -> bool:
        return self._started

    def set_token(self, token: str, key_authorization: str) -> None:
        self.challenges[str(token)] = str(key_authorization)

    def start(self) -> None:
        if self._started:
            return
        last_error: BaseException | None = None
        httpd: _ChallengeHTTPServer | None = None
        for family, address, v6only in (
            (socket.AF_INET6, "::", False),
            (socket.AF_INET, "0.0.0.0", True),
        ):
            try:
                httpd = _ChallengeHTTPServer(
                    (address, self.port), family=family, v6only=v6only
                )
                break
            except OSError as exc:
                last_error = exc
                httpd = None
        if httpd is None:
            raise AcmeError(
                f"no se pudo abrir el puerto {self.port} para el desafío HTTP-01 "
                f"de Let's Encrypt: {last_error}",
                hint=(
                    "el puerto 80 debe estar libre y accesible desde internet; "
                    "alternativamente usá un certificado propio con --tls-cert/--tls-key"
                ),
            )
        httpd.challenges = self.challenges
        self._httpd = httpd
        self.port = int(httpd.server_address[1])
        thread = threading.Thread(
            target=httpd.serve_forever,
            kwargs={"poll_interval": 0.1},
            name="tgc-acme-challenge",
            daemon=True,
        )
        self._thread = thread
        thread.start()
        self._started = True
        time.sleep(0.05)

    def stop(self) -> None:
        httpd = self._httpd
        thread = self._thread
        self._httpd = None
        self._thread = None
        self._started = False
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:  # pragma: no cover
                pass
            try:
                httpd.server_close()
            except Exception:  # pragma: no cover
                pass
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def __enter__(self) -> "_ChallengeServer":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        self.stop()
        return False


class _AcmeClient:
    """Cliente ACME v2 síncrono con JWS ES256 (solo lo necesario para DV)."""

    def __init__(
        self,
        directory_url: str,
        paths: config.Paths,
        *,
        email: str | None = None,
        timeout: float = 30.0,
    ) -> None:
        _require_crypto()
        self.directory_url = str(directory_url)
        self.paths = paths
        self.email = (str(email).strip() if email else None) or None
        self.timeout = float(timeout)
        self._directory: dict[str, Any] | None = None
        self._nonce: str | None = None
        self._account_url: str | None = None
        self._account_key = _load_or_create_account_key(
            Path(paths.tls_dir) / "acme-account.key"
        )
        self._jwk = _jwk_public(self._account_key.public_key())
        canonical = json.dumps(self._jwk, sort_keys=True, separators=(",", ":")).encode("utf-8")
        self._thumbprint = _b64url(hashlib.sha256(canonical).digest())

    # -- HTTP --------------------------------------------------------------
    def _http(
        self,
        method: str,
        url: str,
        *,
        data: bytes | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> tuple[int, Any, bytes]:
        request_headers = {"User-Agent": USER_AGENT}
        request_headers.update(dict(headers or {}))
        request = urllib.request.Request(
            url, data=data, method=method, headers=request_headers
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return int(response.status), response.headers, response.read()
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read()
            except Exception:  # pragma: no cover
                body = b""
            return int(exc.code), exc.headers, body
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise AcmeError(
                f"no se pudo conectar con el servidor ACME: {exc}",
                hint="revisá la conexión a internet y volvé a intentar",
            ) from exc

    @staticmethod
    def _problem(body: bytes) -> tuple[str, str]:
        try:
            payload = json.loads(body.decode("utf-8", errors="replace"))
        except ValueError:
            return "", body.decode("utf-8", errors="replace").strip()
        if not isinstance(payload, dict):
            return "", str(payload)
        problem_type = str(payload.get("type") or "")
        detail = str(payload.get("detail") or payload.get("title") or "")
        subproblems = payload.get("subproblems")
        if isinstance(subproblems, list):
            extra = [
                str(item.get("detail") or "")
                for item in subproblems
                if isinstance(item, Mapping) and item.get("detail")
            ]
            if extra:
                detail = (detail + " " if detail else "") + "; ".join(extra)
        return problem_type, detail

    def _fetch_directory(self) -> dict[str, Any]:
        status, _headers, body = self._http(
            "GET", self.directory_url, headers={"Accept": "application/json"}
        )
        if status != 200:
            _type, detail = self._problem(body)
            raise AcmeError(f"el directorio ACME respondió HTTP {status}: {detail or 'sin detalle'}")
        try:
            payload = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise AcmeError("respuesta inválida del directorio ACME") from exc
        if not isinstance(payload, dict) or not all(
            isinstance(payload.get(key), str)
            for key in ("newNonce", "newAccount", "newOrder")
        ):
            raise AcmeError("el directorio ACME no contiene los endpoints esperados")
        return payload

    def _next_nonce(self) -> str:
        if self._nonce:
            nonce = self._nonce
            self._nonce = None
            return nonce
        directory = self.directory
        status, headers, _body = self._http("GET", directory["newNonce"])
        nonce = headers.get("Replay-Nonce") if headers is not None else None
        if not nonce or status >= 400:
            raise AcmeError(
                f"el servidor ACME no entregó un Replay-Nonce (HTTP {status})"
            )
        return str(nonce)

    @property
    def directory(self) -> dict[str, Any]:
        if self._directory is None:
            self._directory = self._fetch_directory()
        return self._directory

    def _post(
        self,
        url: str,
        payload: Mapping[str, Any] | None,
        *,
        use_jwk: bool = False,
        accept: str = "application/json",
    ) -> tuple[int, Any, bytes]:
        for attempt in range(2):
            nonce = self._next_nonce()
            protected: dict[str, Any] = {
                "alg": "ES256",
                "nonce": nonce,
                "url": url,
            }
            if use_jwk:
                protected["jwk"] = self._jwk
            else:
                if not self._account_url:
                    raise AcmeError("cuenta ACME sin registrar")
                protected["kid"] = self._account_url
            protected_b64 = _b64url(
                json.dumps(protected, separators=(",", ":")).encode("utf-8")
            )
            if payload is None:
                payload_b64 = ""
            else:
                payload_b64 = _b64url(
                    json.dumps(payload, separators=(",", ":")).encode("utf-8")
                )
            signing_input = f"{protected_b64}.{payload_b64}".encode("ascii")
            signature = _jws_signature(self._account_key, signing_input)
            envelope = json.dumps(
                {
                    "protected": protected_b64,
                    "payload": payload_b64,
                    "signature": _b64url(signature),
                },
                separators=(",", ":"),
            ).encode("utf-8")
            status, headers, body = self._http(
                "POST",
                url,
                data=envelope,
                headers={
                    "Content-Type": "application/jose+json",
                    "Accept": accept,
                },
            )
            replay = headers.get("Replay-Nonce") if headers is not None else None
            if replay:
                self._nonce = str(replay)
            if 200 <= status < 300:
                return status, headers, body
            problem_type, detail = self._problem(body)
            if attempt == 0 and problem_type.endswith(":badNonce"):
                continue
            raise AcmeError(
                f"ACME rechazó la operación (HTTP {status}): "
                f"{detail or problem_type or 'sin detalle'}"
            )
        raise AcmeError("ACME rechazó el nonce dos veces")  # pragma: no cover

    def _post_json(
        self, url: str, payload: Mapping[str, Any] | None
    ) -> tuple[dict[str, Any], Any]:
        _status, headers, body = self._post(url, payload)
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise AcmeError(f"respuesta JSON inválida de ACME ({url})") from exc
        if not isinstance(data, dict):
            raise AcmeError(f"respuesta ACME inesperada ({url})")
        return data, headers

    # -- operaciones ACME --------------------------------------------------
    def _register_account(self) -> None:
        directory = self.directory
        payload: dict[str, Any] = {"termsOfServiceAgreed": True}
        if self.email:
            payload["contact"] = [f"mailto:{self.email}"]
        _status, headers, body = self._post(
            directory["newAccount"], payload, use_jwk=True
        )
        location = headers.get("Location") if headers is not None else None
        if not location:
            _type, detail = self._problem(body)
            raise AcmeError(
                "ACME no devolvió la URL de la cuenta"
                + (f": {detail}" if detail else "")
            )
        self._account_url = urllib.parse.urljoin(self.directory_url, str(location))

    def issue(
        self,
        host: str,
        challenge_server: _ChallengeServer,
        *,
        host_dir: Path,
        timeout: float = 120.0,
    ) -> dict[str, Any]:
        clean_host = _normalize_host(host)
        deadline = time.monotonic() + max(5.0, float(timeout))
        self._register_account()
        directory = self.directory
        order, headers = self._post_json(
            directory["newOrder"],
            {"identifiers": [{"type": "dns", "value": clean_host}]},
        )
        order_url = headers.get("Location") if headers is not None else None
        if not order_url:
            raise AcmeError("ACME no devolvió la URL de la orden")
        order_url = urllib.parse.urljoin(directory["newOrder"], str(order_url))
        authorizations = order.get("authorizations")
        if not isinstance(authorizations, list) or not authorizations:
            raise AcmeError("ACME no devolvió autorizaciones para el certificado")
        for authorization_url in authorizations:
            if not isinstance(authorization_url, str):
                raise AcmeError("URL de autorización ACME inválida")
            auth, _headers = self._post_json(authorization_url, None)
            status = str(auth.get("status") or "")
            if status == "valid":
                continue
            challenges = auth.get("challenges")
            if not isinstance(challenges, list):
                raise AcmeError("la autorización ACME no trae desafíos")
            http_challenge = next(
                (
                    item
                    for item in challenges
                    if isinstance(item, Mapping) and item.get("type") == "http-01"
                ),
                None,
            )
            if http_challenge is None:
                raise AcmeError(
                    "ACME no ofreció el desafío HTTP-01 necesario para este hostname"
                )
            challenge_url = str(http_challenge.get("url") or "")
            token = str(http_challenge.get("token") or "")
            if not challenge_url or not token:
                raise AcmeError("desafío HTTP-01 incompleto en la respuesta ACME")
            challenge_server.set_token(token, f"{token}.{self._thumbprint}")
            self._post_json(challenge_url, {})
            self._wait_authorization(
                authorization_url, deadline=deadline, challenge=token
            )
        order = self._wait_order(order_url, deadline=deadline, statuses={"ready", "valid"})
        if order.get("status") == "ready":
            cert_key = _load_or_create_certificate_key(host_dir / "privkey.pem")
            builder = x509.CertificateSigningRequestBuilder().subject_name(
                x509.Name(
                    [x509.NameAttribute(NameOID.COMMON_NAME, clean_host[:64])]
                )
                if len(clean_host) <= 64
                else x509.Name([])
            )
            builder = builder.add_extension(
                x509.SubjectAlternativeName([x509.DNSName(clean_host)]),
                critical=False,
            )
            csr = builder.sign(cert_key, hashes.SHA256())
            csr_der = csr.public_bytes(serialization.Encoding.DER)
            finalize_url = order.get("finalize")
            if not isinstance(finalize_url, str) or not finalize_url:
                raise AcmeError("ACME no devolvió la URL de finalización")
            self._post_json(finalize_url, {"csr": _b64url(csr_der)})
            order = self._wait_order(order_url, deadline=deadline, statuses={"valid"})
        if order.get("status") != "valid":
            raise AcmeError("la orden ACME no llegó a estado válido")
        certificate_url = order.get("certificate")
        if not isinstance(certificate_url, str) or not certificate_url:
            raise AcmeError("ACME no devolvió la URL del certificado")
        _status, _headers, certificate_pem = self._post(
            certificate_url,
            None,
            accept="application/pem-certificate-chain",
        )
        text = certificate_pem.decode("utf-8", errors="replace")
        if "-----BEGIN CERTIFICATE-----" not in text:
            raise AcmeError("el certificado descargado de ACME no es PEM válido")
        return {
            "certificate_pem": certificate_pem,
            "order_url": order_url,
            "account_url": self._account_url or "",
        }

    def _wait_authorization(
        self, authorization_url: str, *, deadline: float, challenge: str
    ) -> None:
        while True:
            auth, _headers = self._post_json(authorization_url, None)
            status = str(auth.get("status") or "")
            if status == "valid":
                return
            if status == "invalid":
                detail = ""
                for item in auth.get("challenges") or []:
                    if not isinstance(item, Mapping):
                        continue
                    challenge_error = item.get("error")
                    if isinstance(challenge_error, Mapping):
                        detail = str(challenge_error.get("detail") or "")
                        break
                raise AcmeError(
                    "Let's Encrypt no pudo validar el desafío HTTP-01 en el puerto 80"
                    + (f": {detail}" if detail else "")
                    + ". Verificá que el puerto 80 sea accesible desde internet y que "
                    "el hostname resuelva a esta máquina."
                )
            if status in {"deactivated", "expired", "revoked"}:
                raise AcmeError(f"autorización ACME {status}")
            if time.monotonic() >= deadline:
                raise AcmeError(
                    "timeout esperando la validación HTTP-01 de Let's Encrypt"
                )
            time.sleep(1.0)

    def _wait_order(
        self, order_url: str, *, deadline: float, statuses: set[str]
    ) -> dict[str, Any]:
        while True:
            order, _headers = self._post_json(order_url, None)
            status = str(order.get("status") or "")
            if status in statuses:
                return order
            if status == "invalid":
                detail = ""
                error = order.get("error")
                if isinstance(error, Mapping):
                    detail = str(error.get("detail") or "")
                raise AcmeError(
                    "la orden ACME quedó inválida" + (f": {detail}" if detail else "")
                )
            if time.monotonic() >= deadline:
                raise AcmeError(
                    f"timeout esperando a que la orden ACME llegue a {sorted(statuses)}"
                )
            time.sleep(1.0)


def _directory_from_env() -> str:
    return (os.environ.get(ENV_ACME_DIRECTORY) or "").strip() or ACME_DIRECTORY_URL


def _challenge_port() -> int:
    raw = os.environ.get(ENV_CHALLENGE_PORT)
    if not raw:
        return 80
    try:
        port = int(raw)
    except (TypeError, ValueError):
        return 80
    return port if 0 <= port <= 65535 else 80


def ensure_certificate(
    paths: config.Paths,
    host: str,
    *,
    email: str | None = None,
    directory: str | None = None,
    renew_days: float = DEFAULT_RENEW_DAYS,
    force: bool = False,
    timeout: float = 120.0,
) -> dict[str, Any]:
    """Reutiliza un certificado válido o emite uno nuevo por ACME HTTP-01.

    Si había un certificado vigente pero la renovación falla (por ejemplo el
    puerto 80 no está accesible), se conserva el certificado viejo y se
    devuelve ``warnings``; solo se lanza :class:`AcmeError` si no hay ninguno
    utilizable.
    """
    _require_crypto()
    clean_host = _normalize_host(host)
    chosen_directory = str(directory or _directory_from_env()).strip()
    warnings: list[str] = []
    existing = _existing_certificate(paths, clean_host)
    if existing is not None and not force and float(existing["days_left"]) > float(renew_days):
        result = dict(existing)
        result.update(
            {
                "reused": True,
                "warnings": warnings,
                "directory": chosen_directory,
                "account_url": None,
                "host_dir": existing.get("directory"),
            }
        )
        return result
    cert_path, key_path, host_dir = _certificate_paths(paths, clean_host)
    config.mkdir_private(host_dir)
    _load_or_create_certificate_key(key_path)
    challenge_port = _challenge_port()
    try:
        with _ChallengeServer(challenge_port) as challenge_server:
            client = _AcmeClient(
                chosen_directory, paths, email=email, timeout=min(30.0, timeout)
            )
            issued = client.issue(
                clean_host,
                challenge_server,
                host_dir=host_dir,
                timeout=timeout,
            )
        config.atomic_write_bytes(cert_path, issued["certificate_pem"], mode=0o600)
        info = certificate_info(cert_path)
        if info is None:
            raise AcmeError("ACME entregó un certificado que no se pudo inspeccionar")
        meta = {
            "version": 1,
            "host": clean_host,
            "issued_at": now(),
            "not_after": info["not_after"],
            "directory": chosen_directory,
            "account_url": issued.get("account_url"),
            "order_url": issued.get("order_url"),
        }
        config.atomic_write_json(host_dir / "meta.json", meta, mode=0o600)
        log.info("certificado Let's Encrypt emitido para %s", clean_host)
        return {
            "host": clean_host,
            "cert": str(cert_path),
            "key": str(key_path),
            "host_dir": str(host_dir),
            "not_after": info["not_after"],
            "days_left": info["days_left"],
            "issuer": info.get("issuer"),
            "reused": False,
            "warnings": warnings,
            "directory": chosen_directory,
            "account_url": issued.get("account_url"),
        }
    except Exception as exc:
        if existing is not None and not force:
            warning = f"No se pudo renovar el certificado: {exc}"
            warnings.append(warning)
            result = dict(existing)
            result.update(
                {
                    "reused": True,
                    "warnings": warnings,
                    "directory": chosen_directory,
                    "account_url": None,
                    "host_dir": existing.get("directory"),
                }
            )
            return result
        if isinstance(exc, AcmeError):
            raise
        raise AcmeError(f"no se pudo emitir el certificado HTTPS: {exc}") from exc

