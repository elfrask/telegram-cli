"""Mini app local de ``tgc``: asociacion por codigo y servidor de formularios.

La mini app es el **tercer paso opcional** de la autenticacion:

    tgc set token  ->  tgc login  ->  [tgc setup-app]

``tgc setup-app`` usa la IPv6 publica de la maquina (o una IP explicada con
``--host``), construye un nombre que el chat puede abrir con ``sslip.io`` /
``nip.io`` y levanta el servidor web dentro del daemon. La ruta principal
muestra un formulario donde el owner ingresa el codigo de 4 digitos generado
por el agente. Al verificarlo, ``miniapp.json`` queda con ``available: true`` y
el daemon sirve los formularios de :mod:`telegram_cli.webform` en
``/form/<id>``.

Tambien puede inicializarse automaticamente cuando la mini app se abre desde
Telegram despues de registrarla en BotFather: Telegram agrega ``initData``
firmado; la pagina lo reenvia a ``POST /api/telegram-init`` y el servidor
valida la firma con el token del bot y que el usuario sea el owner.

El servidor escucha en la direccion IPv6 indicada (por defecto se enlaza a
``::`` para aceptar tambien conexiones locais) y expone:

* ``/``, ``/verify`` y ``POST /api/telegram-init``: asociacion, codigo y
  auto-inicializacion desde Telegram.
* ``/form/<id>`` y sus rutas ``/json-form``, ``/manifest.json``, ``/state.json``,
  ``/responses/*`` y ``/assets/*``.
* ``POST /form/<id>/submit``: respuestas (JSON con archivos en base64).

Solo se usa la stdlib. Las escrituras de estado pasan por
:mod:`telegram_cli.webform` (con lock) y son atomicas. Las credenciales de
acceso a respuestas viven en ``access.json`` dentro de cada formulario.
"""

from __future__ import annotations

import hashlib
import hmac
import http.server
import ipaddress
import json
import logging
import mimetypes
import os
import queue
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import parse_qs, parse_qsl, unquote, urlsplit

from . import config, crypto, errors, webform
from .protocol import VERSION

__all__ = [
    "MiniAppError",
    "MiniAppConfig",
    "MiniAppServer",
    "TelegramInitError",
    "DEFAULT_APP_PORT",
    "DEFAULT_VERIFY_TTL",
    "load_config",
    "save_config",
    "prepare_setup",
    "detect_global_ipv6",
    "build_public_host",
    "build_url",
    "summarize",
    "validate_telegram_init_data",
]

log = logging.getLogger(__name__)

DEFAULT_APP_PORT = 8787
DEFAULT_VERIFY_TTL = 600.0
DEFAULT_VERIFY_ATTEMPTS = 5
DEFAULT_DNS_PROVIDER = "sslip.io"
ENV_APP_HOST = "TGC_APP_HOST"
_DNS_LOOKUP_TIMEOUT = 2.0


class MiniAppError(errors.TgcError):
    """Error de configuracion o de ejecucion de la mini app."""

    default_exit_code = errors.EXIT_ERROR


class TelegramInitError(Exception):
    """``initData`` de Telegram ausente, vencido, mal firmado o de otro usuario."""

    def __init__(self, message: str, *, http_status: int = 401, code: str = "telegram_invalid") -> None:
        super().__init__(message)
        self.http_status = int(http_status)
        self.code = str(code)


@dataclass
class MiniAppConfig:
    """Configuracion persistida en ``<home>/miniapp.json``."""

    version: int = 1
    available: bool = False
    host: str = ""
    bind_host: str = ""
    local_host: str = ""
    port: int = DEFAULT_APP_PORT
    scheme: str = "http"
    dns_provider: str = DEFAULT_DNS_PROVIDER
    public_host: str = ""
    public_url: str = ""
    local_url: str = ""
    tls_cert: str | None = None
    tls_key: str | None = None
    tls_auto: bool = False
    cert_expires_at: float | None = None
    verified_at: float | None = None
    created_at: float = 0.0
    updated_at: float = 0.0
    warnings: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "MiniAppConfig":
        if not isinstance(data, Mapping):
            return cls()
        base: dict[str, Any] = {}
        for name in (
            "version",
            "available",
            "host",
            "bind_host",
            "local_host",
            "port",
            "scheme",
            "dns_provider",
            "public_host",
            "public_url",
            "local_url",
            "tls_cert",
            "tls_key",
            "tls_auto",
            "cert_expires_at",
            "verified_at",
            "created_at",
            "updated_at",
        ):
            if name in data:
                base[name] = data.get(name)
        try:
            base["version"] = int(base.get("version") or 1)
        except (TypeError, ValueError):
            base["version"] = 1
        try:
            base["port"] = int(base.get("port") or DEFAULT_APP_PORT)
        except (TypeError, ValueError):
            base["port"] = DEFAULT_APP_PORT
        base["available"] = bool(base.get("available"))
        base["tls_auto"] = bool(base.get("tls_auto"))
        base["host"] = str(base.get("host") or "")
        base["bind_host"] = str(base.get("bind_host") or "")
        base["local_host"] = str(base.get("local_host") or "")
        base["scheme"] = str(base.get("scheme") or "http")
        base["dns_provider"] = str(base.get("dns_provider") or DEFAULT_DNS_PROVIDER)
        base["public_host"] = str(base.get("public_host") or "")
        base["public_url"] = str(base.get("public_url") or "")
        base["local_url"] = str(base.get("local_url") or "")
        try:
            if base.get("cert_expires_at") is not None:
                base["cert_expires_at"] = float(base["cert_expires_at"])
        except (TypeError, ValueError):
            base["cert_expires_at"] = None
        warnings = data.get("warnings")
        if isinstance(warnings, list):
            base["warnings"] = [str(item) for item in warnings]
        return cls(**base)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def copy(self) -> "MiniAppConfig":
        return MiniAppConfig.from_dict(self.to_dict())

    @property
    def configured(self) -> bool:
        return bool(self.host and self.port and self.public_url)


def load_config(paths: config.Paths) -> MiniAppConfig:
    """Lee ``miniapp.json`` de forma tolerante; ausente/corrupto -> default."""
    raw = config.read_json(Path(paths.miniapp_file), default=None)
    if not isinstance(raw, dict):
        return MiniAppConfig()
    try:
        return MiniAppConfig.from_dict(raw)
    except (TypeError, ValueError):
        log.warning("miniapp.json corrupto; se usa configuracion vacia")
        return MiniAppConfig()


def save_config(paths: config.Paths, cfg: MiniAppConfig) -> None:
    paths.ensure()
    config.atomic_write_json(Path(paths.miniapp_file), cfg.to_dict(), mode=0o600)


def build_url(scheme: str, host: str, port: int) -> str:
    """URL con corchetes para IPv6 y puerto solo si no es el del esquema."""
    host_text = str(host or "").strip()
    if not host_text:
        return ""
    try:
        ip = ipaddress.ip_address(host_text)
    except ValueError:
        authority = host_text
    else:
        authority = f"[{host_text}]" if ip.version == 6 else host_text
    default_port = 80 if str(scheme).lower() == "http" else 443
    try:
        port_number = int(port)
    except (TypeError, ValueError):
        port_number = 0
    if port_number and port_number != default_port:
        authority = f"{authority}:{port_number}"
    return f"{str(scheme).lower()}://{authority}"


def _apply_urls(cfg: MiniAppConfig) -> None:
    cfg.public_url = build_url(cfg.scheme, cfg.public_host, cfg.port) if cfg.public_host else ""
    cfg.local_url = build_url(cfg.scheme, cfg.local_host, cfg.port) if cfg.local_host else ""


def build_public_host(ip_value: str, provider: str = DEFAULT_DNS_PROVIDER) -> str:
    """Genera el nombre DNS wildcard para una IPv4/IPv6 y un proveedor dado."""
    ip = ipaddress.ip_address(str(ip_value))
    provider = str(provider or "").strip().lower()
    if provider == "none":
        return str(ip)
    if provider not in {"sslip.io", "nip.io"}:
        raise errors.UsageError(
            f"proveedor DNS no soportado: {provider!r}; usá sslip.io, nip.io o none"
        )
    if ip.version == 6:
        label = "-".join(format(int(group, 16), "x") for group in ip.exploded.split(":"))
    else:
        label = str(ip).replace(".", "-")
    return f"{label}.{provider}"


def detect_global_ipv6() -> str | None:
    """Detecta una IPv6 global asignada a la maquina (sin hacer trafico)."""
    candidates: list[str] = []

    def add(value: Any) -> None:
        text = str(value or "").split("%", 1)[0]
        try:
            ip = ipaddress.ip_address(text)
        except ValueError:
            return
        if ip.version != 6 or not ip.is_global:
            return
        text = str(ip)
        if text not in candidates:
            candidates.append(text)

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET6):
            add(info[4][0])
    except OSError:
        pass
    # Conectar un socket UDP no envia paquetes, pero hace elegir la interfaz
    # de salida y expone su direccion de origen en redes sin DNS local.
    for target in ("2001:4860:4860::8888", "2606:4700:4700::1111"):
        sock: socket.socket | None = None
        try:
            sock = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
            sock.connect((target, 53))
            add(sock.getsockname()[0])
        except OSError:
            pass
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
    ordered = _prefer_stable_ipv6(candidates)
    return ordered[0] if ordered else None


def _os_stable_ipv6_addresses() -> list[str]:
    """IPv6 globales estables según el SO (best effort, sin dependencias).

    Windows asigna además direcciones *temporary* con sufijo aleatorio
    (``SuffixOrigin=Random``). Usarlas para el enlace de la mini app haría que
    el DNS y el certificado HTTPS queden atados a una dirección que rota. En
    Windows se consulta ``Get-NetIPAddress``; en Linux/macOS se usa ``ip`` o
    ``ifconfig`` si están disponibles. Si algo falla, se devuelve una lista
    vacía y el llamante conserva el orden original.
    """
    candidates: list[str] = []
    if os.name == "nt":
        executable = (
            shutil.which("powershell.exe")
            or shutil.which("powershell")
            or shutil.which("pwsh.exe")
            or shutil.which("pwsh")
        )
        if not executable:
            return []
        script = (
            "Get-NetIPAddress -AddressFamily IPv6 -ErrorAction SilentlyContinue | "
            "Where-Object { $_.AddressState -eq 'Preferred' -and "
            "$_.IPAddress -notlike 'fe80*' -and $_.IPAddress -notlike 'fd*' -and "
            "$_.SuffixOrigin -ne 'Random' } | "
            "ForEach-Object { $_.IPAddress } | ConvertTo-Json -Compress"
        )
        try:
            proc = subprocess.run(
                [executable, "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True,
                text=True,
                timeout=8.0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            raw = (proc.stdout or "").strip()
            if not raw:
                return []
            parsed = json.loads(raw)
        except (OSError, subprocess.SubprocessError, ValueError):
            return []
        values = parsed if isinstance(parsed, list) else [parsed]
        for value in values:
            text = str(value or "").split("%", 1)[0]
            try:
                ip = ipaddress.ip_address(text)
            except ValueError:
                continue
            if ip.version == 6 and ip.is_global:
                candidates.append(str(ip))
        return candidates

    # POSIX: se intenta con las herramientas estándar sin asumir que existan.
    ip_tool = shutil.which("ip")
    if ip_tool:
        try:
            proc = subprocess.run(
                [ip_tool, "-6", "addr", "show", "scope", "global"],
                capture_output=True,
                text=True,
                timeout=5.0,
            )
        except (OSError, subprocess.SubprocessError):
            proc = None
        if proc is not None:
            for line in (proc.stdout or "").splitlines():
                stripped = line.strip()
                if not stripped.startswith("inet6 "):
                    continue
                if "temporary" in stripped or "deprecated" in stripped:
                    continue
                address = stripped.split()[1].split("/", 1)[0]
                try:
                    ip = ipaddress.ip_address(address.split("%", 1)[0])
                except ValueError:
                    continue
                if ip.version == 6 and ip.is_global:
                    candidates.append(str(ip))
            if candidates:
                return candidates
    if sys.platform == "darwin":
        ifconfig = shutil.which("ifconfig")
        if ifconfig:
            try:
                proc = subprocess.run(
                    [ifconfig],
                    capture_output=True,
                    text=True,
                    timeout=5.0,
                )
            except (OSError, subprocess.SubprocessError):
                proc = None
            if proc is not None:
                for line in (proc.stdout or "").splitlines():
                    stripped = line.strip()
                    if not stripped.startswith("inet6 "):
                        continue
                    if "temporary" in stripped or "deprecated" in stripped:
                        continue
                    address = stripped.split()[1].split("%", 1)[0]
                    try:
                        ip = ipaddress.ip_address(address)
                    except ValueError:
                        continue
                    if ip.version == 6 and ip.is_global:
                        candidates.append(str(ip))
    return candidates


def _prefer_stable_ipv6(candidates: list[str]) -> list[str]:
    """Pone primero las IPv6 estables del sistema y deja las demás de reserva."""
    stable = set(_os_stable_ipv6_addresses())
    if not stable:
        return list(candidates)
    preferred = [item for item in candidates if item in stable]
    rest = [item for item in candidates if item not in stable]
    return preferred + rest


def _resolve_with_timeout(host: str, family: int, timeout: float) -> set[str]:
    """``getaddrinfo`` con deadline (evita colgar el daemon sin red/DNS)."""
    results: queue.Queue[set[str]] = queue.Queue(maxsize=1)

    def worker() -> None:
        try:
            infos = socket.getaddrinfo(host, None, family)
            values = {str(info[4][0]) for info in infos}
        except OSError:
            values = set()
        try:
            results.put_nowait(values)
        except queue.Full:  # pragma: no cover
            pass

    thread = threading.Thread(target=worker, name="tgc-dns-check", daemon=True)
    thread.start()
    thread.join(max(0.1, float(timeout)))
    if thread.is_alive():
        return set()
    try:
        return results.get_nowait()
    except queue.Empty:
        return set()


def _domain_matches(host: str, ip_text: str, timeout: float = _DNS_LOOKUP_TIMEOUT) -> bool:
    try:
        target = ipaddress.ip_address(str(ip_text))
    except ValueError:
        return False
    family = socket.AF_INET6 if target.version == 6 else socket.AF_INET
    resolved = _resolve_with_timeout(host, family, timeout)
    for value in resolved:
        try:
            if ipaddress.ip_address(value.split("%", 1)[0]) == target:
                return True
        except ValueError:
            continue
    return False


def _choose_public_host(
    ip_text: str,
    provider: str,
    explicit: str | None,
    warnings: list[str],
) -> tuple[str, str]:
    """Devuelve ``(provider_efectivo, public_host)``."""
    ip = ipaddress.ip_address(ip_text)
    provider = str(provider or "auto").strip().lower()
    if provider not in {"auto", "sslip.io", "nip.io", "none"}:
        raise errors.UsageError(
            f"proveedor DNS inválido: {provider!r}; usá auto, sslip.io, nip.io o none"
        )
    if explicit:
        host = str(explicit).strip()
        if (
            not host
            or any(ch.isspace() for ch in host)
            or "/" in host
            or "://" in host
            or host.startswith(".")
        ):
            raise errors.UsageError("--public-host debe ser un nombre de host (sin esquema ni ruta)")
        return ("custom" if provider == "auto" else provider), host
    if ip.is_loopback and provider in {"auto", "none"}:
        return "none", "localhost"
    if provider == "none":
        return "none", str(ip)
    if provider in {"sslip.io", "nip.io"}:
        host = build_public_host(str(ip), provider)
        if not _domain_matches(host, str(ip)):
            warnings.append(
                f"No se pudo confirmar que {host} resuelva a {ip}; revisá el DNS antes de compartir el enlace."
            )
        return provider, host
    # auto: se prefiere sslip.io y se cae a nip.io.
    for candidate in ("sslip.io", "nip.io"):
        host = build_public_host(str(ip), candidate)
        if _domain_matches(host, str(ip)):
            return candidate, host
    fallback = build_public_host(str(ip), DEFAULT_DNS_PROVIDER)
    warnings.append(
        "No se pudo verificar el DNS wildcard (¿sin red?); se usó "
        f"{fallback}. Si no resuelve, probá --dns-provider nip.io."
    )
    return DEFAULT_DNS_PROVIDER, fallback


def _validate_port(value: Any, *, default: int) -> int:
    if value is None or value == "":
        return int(default)
    if isinstance(value, bool):
        raise errors.UsageError("puerto inválido")
    try:
        port = int(value)
    except (TypeError, ValueError):
        raise errors.UsageError(f"puerto inválido: {value!r}") from None
    if port < 0 or port > 65535:
        raise errors.UsageError("el puerto debe estar entre 0 y 65535")
    return port


def _validate_tls_path(value: Any, *, label: str) -> str:
    path = Path(str(value)).expanduser()
    if not path.is_file():
        raise errors.UsageError(f"no se encontró el {label}: {path}")
    return str(path.resolve())


def prepare_setup(
    params: Mapping[str, Any],
    *,
    existing: MiniAppConfig | None = None,
) -> tuple[MiniAppConfig, list[str]]:
    """Construye una configuracion pendiente de verificacion.

    No inicia el servidor ni verifica el codigo. El daemon crea luego un
    :class:`MiniAppServer` con ``verification=True``. Si habia una config
    existente y el llamante no pidio cambios, sus valores se conservan (util
    para ``--force``).
    """
    previous = existing or MiniAppConfig()
    force = bool(params.get("force"))
    warnings: list[str] = []

    host_value = params.get("host")
    if host_value in (None, ""):
        host_value = previous.host if previous.host else os.environ.get(ENV_APP_HOST) or None
    host_text = str(host_value or "").strip()
    if not host_text:
        detected = detect_global_ipv6()
        if not detected:
            raise MiniAppError(
                "No se encontró una IPv6 pública global en esta máquina.",
                hint=(
                    "Verificá que el proveedor te haya dado IPv6 y que la interfaz "
                    "la tenga asignada; o pasá --host <ipv6> (o --host 127.0.0.1 "
                    "para probar en local)."
                ),
            )
        host_text = detected
    try:
        ip = ipaddress.ip_address(host_text.split("%", 1)[0])
    except ValueError as exc:
        raise errors.UsageError(f"--host debe ser una dirección IP: {host_text!r}") from exc
    host_text = str(ip)
    if ip.is_unspecified:
        detected = detect_global_ipv6()
        if not detected:
            raise MiniAppError("No se pudo determinar la IPv6 pública para enlazar el servidor.")
        host_text = detected
        ip = ipaddress.ip_address(detected)

    if ip.version == 6:
        bind_host = "::" if not ip.is_loopback else str(ip)
        local_host = "::1" if not ip.is_loopback else str(ip)
    else:
        bind_host = str(ip)
        local_host = "127.0.0.1" if ip.is_loopback else str(ip)

    port = _validate_port(
        params.get("port"),
        default=int(previous.port or DEFAULT_APP_PORT),
    )
    scheme_param = params.get("scheme")
    auto_requested = bool(params.get("auto_tls"))
    cert_param = params.get("tls_cert")
    key_param = params.get("tls_key")
    has_cert_param = cert_param not in (None, "")
    has_key_param = key_param not in (None, "")
    if has_cert_param != has_key_param:
        raise errors.UsageError(
            "para HTTPS manual necesitás indicar --tls-cert y --tls-key juntos"
        )
    manual_requested = has_cert_param and has_key_param
    if auto_requested and manual_requested:
        raise errors.UsageError(
            "No combines --https automático (Let's Encrypt) con --tls-cert/--tls-key."
        )
    if scheme_param == "http" and (auto_requested or manual_requested):
        raise errors.UsageError("--scheme http no se combina con certificados TLS.")
    cert_value: str | None = None
    key_value: str | None = None
    if manual_requested:
        scheme_mode = "manual"
        cert_value, key_value = str(cert_param), str(key_param)
    elif scheme_param == "http":
        scheme_mode = "http"
    elif auto_requested:
        scheme_mode = "auto"
    elif scheme_param == "https":
        if previous.scheme == "https" and previous.tls_auto:
            scheme_mode = "auto"
        elif previous.scheme == "https" and previous.tls_cert and previous.tls_key:
            scheme_mode = "manual_previous"
            cert_value, key_value = previous.tls_cert, previous.tls_key
        else:
            scheme_mode = "auto"
    else:
        if previous.scheme == "https":
            if previous.tls_auto:
                scheme_mode = "auto"
            elif previous.tls_cert and previous.tls_key:
                scheme_mode = "manual_previous"
                cert_value, key_value = previous.tls_cert, previous.tls_key
            else:
                scheme_mode = "auto"
        else:
            scheme_mode = "http"
    cert_path: str | None = None
    key_path: str | None = None
    if scheme_mode in {"manual", "manual_previous"}:
        if not cert_value or not key_value:
            raise errors.UsageError(
                "para HTTPS manual necesitás indicar --tls-cert y --tls-key juntos"
            )
        cert_path = _validate_tls_path(cert_value, label="certificado TLS")
        key_path = _validate_tls_path(key_value, label="clave TLS")
        scheme = "https"
    elif scheme_mode == "auto":
        scheme = "https"
    else:
        scheme = "http"

    if params.get("dns_provider") in (None, ""):
        provider_default = previous.dns_provider if previous.configured else "auto"
    else:
        provider_default = params.get("dns_provider")
    provider = str(provider_default or "auto").strip().lower()
    if provider == "custom" and not params.get("public_host") and previous.public_host:
        # Configuraciones recargadas con un hostname explicito: conservarlo.
        explicit_host = previous.public_host
    else:
        explicit_host = params.get("public_host") or None
    if provider == "custom":
        provider = "auto" if explicit_host else DEFAULT_DNS_PROVIDER
    provider, public_host = _choose_public_host(host_text, provider, explicit_host, warnings)

    if scheme_mode == "auto":
        host_for_cert = str(public_host or "").strip().lower().rstrip(".")
        try:
            ipaddress.ip_address(host_for_cert)
        except ValueError:
            host_is_ip = False
        else:
            host_is_ip = True
        if (
            host_is_ip
            or not host_for_cert
            or host_for_cert == "localhost"
            or host_for_cert.endswith(".localhost")
            or any(ch.isspace() for ch in host_for_cert)
        ):
            raise errors.UsageError(
                "HTTPS automático (Let's Encrypt) necesita un hostname DNS público, "
                "no una IP ni localhost. Usá --dns-provider sslip.io/nip.io, "
                "--public-host HOST, o un certificado propio con --tls-cert/--tls-key."
            )

    if scheme == "http" and not ip.is_loopback:
        warnings.append(
            "El servidor usa HTTP: la cámara/micrófono en vivo y la geolocalización "
            "pueden requerir HTTPS en el navegador. Los campos siguen funcionando con "
            "archivos; para captura en vivo pasá --tls-cert y --tls-key."
        )
    if ip.is_loopback:
        warnings.append(
            "La mini app está enlazada a loopback: el enlace solo es accesible desde esta "
            "máquina (útil para pruebas). Para compartirlo, usá la IPv6 pública."
        )
    if not ip.is_loopback:
        port_hint = f"TCP {port}" if port else "el puerto web"
        warnings.append(
            f"Asegurate de permitir {port_hint} en el firewall de esta "
            "máquina (y en el router, si aplica) para que el enlace sea accesible desde el móvil."
        )
        if scheme_mode == "auto":
            warnings.append(
                "El desafío HTTP-01 de Let's Encrypt necesita además que el puerto "
                "TCP 80 esté accesible desde internet."
            )
    if scheme_mode == "auto":
        warnings.append(
            "HTTPS automático con Let's Encrypt: se usará el puerto 80 para validar "
            "el dominio y, al continuar, aceptás sus términos de servicio."
        )
    timestamp = time.time()
    cfg = MiniAppConfig(
        version=1,
        available=False,
        host=host_text,
        bind_host=bind_host,
        local_host=local_host,
        port=port,
        scheme=scheme,
        dns_provider=provider,
        public_host=public_host,
        tls_cert=cert_path,
        tls_key=key_path,
        tls_auto=(scheme_mode == "auto"),
        cert_expires_at=None,
        verified_at=None,
        created_at=float(previous.created_at or timestamp),
        updated_at=timestamp,
        warnings=warnings,
    )
    _apply_urls(cfg)
    return cfg, warnings


def summarize(
    paths: config.Paths,
    *,
    server_running: bool = False,
    pending: bool = False,
    pending_expires_at: float | None = None,
    last_error: str | None = None,
    forms_count: int | None = None,
) -> dict[str, Any]:
    """Estado JSON-friendly de la mini app para ``tgc status``/daemon."""
    cfg = load_config(paths)
    if forms_count is None:
        forms_dir = Path(paths.forms_dir)
        try:
            forms_count = sum(1 for item in forms_dir.iterdir() if item.is_dir()) if forms_dir.is_dir() else 0
        except OSError:
            forms_count = 0
    configured = bool(cfg.configured)
    return {
        "configured": configured,
        "available": bool(cfg.available),
        "usable": bool(cfg.available and server_running),
        "pending_initialization": bool(configured and not cfg.available and not pending),
        "url": cfg.public_url or None,
        "local_url": cfg.local_url or None,
        "host": cfg.host or None,
        "bind_host": cfg.bind_host or None,
        "port": cfg.port,
        "scheme": cfg.scheme,
        "https": bool(cfg.scheme == "https"),
        "tls_auto": bool(cfg.tls_auto),
        "cert_expires_at": cfg.cert_expires_at,
        "dns_provider": cfg.dns_provider,
        "public_host": cfg.public_host or None,
        "verified_at": cfg.verified_at,
        "created_at": cfg.created_at or None,
        "updated_at": cfg.updated_at or None,
        "server_running": bool(server_running),
        "pending_verification": bool(pending),
        "verification_expires_at": pending_expires_at,
        "last_error": last_error,
        "forms_count": int(forms_count or 0),
        "warnings": list(cfg.warnings or []),
    }


# ---------------------------------------------------------------------------
# Servidor HTTP
# ---------------------------------------------------------------------------
class _BodyTooLarge(Exception):
    pass


class _BadRequest(Exception):
    pass


class _AppHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    allow_reuse_port = False

    def __init__(
        self,
        server_address: tuple[str, int],
        handler: type[http.server.BaseHTTPRequestHandler],
        *,
        family: int,
        v6only: bool,
    ) -> None:
        self.address_family = family
        self._v6only = bool(v6only)
        super().__init__(server_address, handler)

    def server_bind(self) -> None:
        if self.address_family == socket.AF_INET6:
            try:
                self.socket.setsockopt(
                    socket.IPPROTO_IPV6,
                    getattr(socket, "IPV6_V6ONLY", 27),
                    1 if self._v6only else 0,
                )
            except OSError:  # pragma: no cover - sistemas sin IPV6_V6ONLY
                pass
        super().server_bind()


class _MiniAppHandler(http.server.BaseHTTPRequestHandler):
    """Handler HTTP de la mini app y de los formularios."""

    app: "MiniAppServer"
    server_version = "tgc-miniapp"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    def setup(self) -> None:
        super().setup()
        try:
            self.connection.settimeout(60.0)
        except OSError:  # pragma: no cover - defensivo
            pass

    # -- utilidades de respuesta -----------------------------------------
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Se silencia el formato por defecto: la request-line incluiria el
        # token privado de /responses?token=... en los logs de debug.
        return

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        try:
            path = urlsplit(self.path).path
        except Exception:  # pragma: no cover - defensivo
            path = "/"
        log.debug("miniapp %s %s -> %s", getattr(self, "command", "?"), path, code)

    def _send(
        self,
        status: int,
        body: bytes | str = b"",
        *,
        content_type: str = "text/html; charset=utf-8",
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(int(status))
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: https:; "
            "media-src 'self' blob: https:; connect-src 'self'; form-action 'self'; "
            "base-uri 'none'; frame-ancestors 'self' https://web.telegram.org "
            "https://*.telegram.org https://telegram.org",
        )
        self.send_header(
            "Permissions-Policy",
            "camera=(self), microphone=(self), geolocation=(self)",
        )
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(str(key), str(value))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD" and body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass
        self.close_connection = True

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        self._send(status, body, content_type="application/json; charset=utf-8")

    def _send_html(self, status: int, body: str) -> None:
        self._send(status, body, content_type="text/html; charset=utf-8")

    def _redirect(self, location: str) -> None:
        self._send(303, b"", extra_headers={"Location": location})

    def _not_found(self) -> None:
        self._send_html(404, webform.render_error_page("No encontrado", "La ruta solicitada no existe.", status=404))

    def _bad_request(self, message: str = "Solicitud inválida.") -> None:
        self._send_html(400, webform.render_error_page("Solicitud inválida", message, status=400))

    # -- lectura del cuerpo ------------------------------------------------
    def _read_body(self) -> bytes:
        header = self.headers.get("Content-Length")
        if header is None:
            raise _BadRequest("Falta Content-Length.")
        try:
            length = int(header)
        except (TypeError, ValueError):
            raise _BadRequest("Content-Length inválido.") from None
        if length < 0:
            raise _BadRequest("Content-Length inválido.")
        if length > self.app.max_body_bytes:
            raise _BodyTooLarge("La solicitud supera el tamaño máximo permitido.")
        data = self.rfile.read(length)
        if len(data) != length:
            raise _BadRequest("Cuerpo incompleto.")
        return data

    def _read_json_body(self) -> Any:
        raw = self._read_body()
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise _BadRequest(f"JSON inválido: {exc}") from None

    # -- rutas -------------------------------------------------------------
    def do_HEAD(self) -> None:  # noqa: N802 - API de BaseHTTPRequestHandler
        self.do_GET()

    def do_GET(self) -> None:  # noqa: N802
        try:
            self._handle_get()
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:  # noqa: BLE001 - frontera HTTP
            log.exception("error atendiendo GET en la mini app")
            try:
                self._send_html(500, webform.render_error_page("Error interno", "No se pudo procesar la solicitud.", status=500))
            except Exception:  # pragma: no cover
                pass

    def do_POST(self) -> None:  # noqa: N802
        try:
            self._handle_post()
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:  # noqa: BLE001 - frontera HTTP
            log.exception("error atendiendo POST en la mini app")
            try:
                self._send_json(500, {"ok": False, "error": {"code": "internal", "message": "Error interno."}})
            except Exception:  # pragma: no cover
                pass

    def _handle_get(self) -> None:
        parsed = urlsplit(self.path)
        path = unquote(parsed.path or "/")
        query = parse_qs(parsed.query)
        if path in {"", "/"}:
            self._get_home(query)
            return
        if path == "/verify":
            self._redirect("/")
            return
        if path == "/healthz":
            self._health()
            return
        if path == "/favicon.ico":
            self._send(204, b"", content_type="image/x-icon")
            return
        if path.startswith("/form/"):
            self._get_form(path, query)
            return
        self._not_found()

    def _handle_post(self) -> None:
        parsed = urlsplit(self.path)
        path = unquote(parsed.path or "/")
        if path in {"/verify", "/api/verify"}:
            self._post_verify(path)
            return
        if path == "/api/telegram-init":
            self._post_telegram_init()
            return
        if path.startswith("/form/"):
            parts = [part for part in path.split("/") if part]
            if len(parts) == 3 and parts[0] == "form" and parts[2] == "submit":
                self._post_submit(parts[1])
                return
        self._send_json(404, {"ok": False, "error": {"code": "not_found", "message": "Ruta no encontrada."}})

    def _health(self) -> None:
        info = self.app.verification_info()
        self._send_json(
            200,
            {
                "ok": True,
                "version": VERSION,
                "available": bool(self.app.config.available),
                "pending": bool(info.get("pending")),
                "expires_at": info.get("expires_at"),
            },
        )

    def _get_home(self, query: Mapping[str, list[str]]) -> None:
        app = self.app
        info = app.verification_info()
        verified = bool(query.get("verified")) and bool(app.config.available)
        if app.config.available:
            html = webform.render_home_page(
                available=True,
                url=app.config.public_url,
                pending=False,
                expires_at=None,
                verified=verified,
                forms_count=app.forms_count(),
            )
            self._send_html(200, html)
            return
        if info.get("pending"):
            html = webform.render_home_page(
                available=False,
                url=None,
                pending=True,
                expires_at=info.get("expires_at"),
                verified=False,
                attempts_left=info.get("attempts_left"),
                error=("Verificá el código para continuar." if verified else None),
            )
            self._send_html(200, html)
            return
        if info.get("expired"):
            html = webform.render_home_page(
                available=False,
                url=None,
                pending=False,
                expires_at=info.get("expires_at"),
                verified=False,
                error="El código de verificación expiró. Pedile al agente que ejecute `tgc setup-app` de nuevo.",
            )
            self._send_html(200, html)
            return
        html = webform.render_home_page(
            available=False,
            url=None,
            pending=False,
            expires_at=None,
            verified=False,
        )
        self._send_html(200, html)

    def _post_verify(self, path: str) -> None:
        try:
            raw = self._read_body()
        except _BodyTooLarge:
            self._send_json(413, {"ok": False, "status": "too_large", "message": "Solicitud demasiado grande."})
            return
        except _BadRequest as exc:
            self._send_json(400, {"ok": False, "status": "bad_request", "message": str(exc)})
            return
        content_type = str(self.headers.get("Content-Type") or "").lower()
        code = ""
        if "application/json" in content_type:
            try:
                data = json.loads(raw.decode("utf-8"))
                code = str(data.get("code") or "") if isinstance(data, dict) else ""
            except (ValueError, UnicodeDecodeError):
                code = ""
        else:
            try:
                form = parse_qs(raw.decode("utf-8"), keep_blank_values=True)
            except UnicodeDecodeError:
                form = {}
            code = str((form.get("code") or [""])[0])
        result = self.app.verify_code(code)
        wants_json = path == "/api/verify" or "application/json" in str(self.headers.get("Accept") or "").lower() or "application/json" in content_type
        if wants_json:
            self._send_json(result["http_status"], result)
            return
        if result.get("ok"):
            self._redirect("/?verified=1")
            return
        info = self.app.verification_info()
        html = webform.render_home_page(
            available=False,
            url=None,
            pending=bool(info.get("pending")),
            expires_at=info.get("expires_at"),
            verified=False,
            error=result.get("message"),
            attempts_left=info.get("attempts_left"),
        )
        self._send_html(result["http_status"], html)

    def _post_telegram_init(self) -> None:
        try:
            raw = self._read_body()
        except _BodyTooLarge:
            self._send_json(413, {"ok": False, "status": "too_large", "message": "Solicitud demasiado grande."})
            return
        except _BadRequest as exc:
            self._send_json(400, {"ok": False, "status": "bad_request", "message": str(exc)})
            return
        content_type = str(self.headers.get("Content-Type") or "").lower()
        init_data = ""
        if "application/json" in content_type:
            try:
                data = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                data = None
            if isinstance(data, dict):
                init_data = str(data.get("init_data") or data.get("initData") or "")
        else:
            try:
                form = parse_qs(raw.decode("utf-8"), keep_blank_values=True)
            except UnicodeDecodeError:
                form = {}
            init_data = str(
                (form.get("init_data") or form.get("initData") or [""])[0]
            )
        if init_data:
            log.info(
                "mini app: initData de Telegram recibido (%d bytes); validando",
                len(init_data),
            )
        else:
            log.info("mini app: POST /api/telegram-init sin initData")
        result = self.app.verify_telegram_init(init_data)
        if not result.get("ok"):
            log.info(
                "auto-inicialización desde Telegram rechazada (%s): %s",
                result.get("status"),
                result.get("message"),
            )
        self._send_json(result["http_status"], result)

    def _get_form(self, path: str, query: Mapping[str, list[str]]) -> None:
        parts = [part for part in path.split("/") if part]
        if len(parts) < 2 or parts[0] != "form":
            self._not_found()
            return
        form_id = parts[1]
        try:
            clean_id = webform.validate_form_id(form_id)
        except errors.UsageError:
            self._not_found()
            return
        directory = webform.form_dir(self.app.paths, clean_id)
        if not directory.is_dir():
            self._not_found()
            return
        rest = parts[2:]
        if not rest:
            html = webform.render_form_page(
                self.app.paths,
                clean_id,
                base_url=self.app.config.public_url or "",
                auto_init=not self.app.config.available,
            )
            self._send_html(200, html)
            return
        head = rest[0]
        if head == "json-form":
            self._serve_bytes(directory / "json-form", "application/json; charset=utf-8")
            return
        if head in {"manifest.json", "state.json"}:
            raw = config.read_json(directory / head, default=None)
            if not isinstance(raw, dict):
                self._not_found()
                return
            self._send_json(200, raw)
            return
        if head == "assets" and len(rest) >= 2:
            target = _safe_join(directory / "assets", rest[1:])
            if target is None or not target.is_file():
                self._not_found()
                return
            self._serve_file(target)
            return
        if head == "responses":
            if not self._authorized(query):
                self._send_json(
                    403,
                    {"ok": False, "error": {"code": "forbidden", "message": "Se requiere el token de acceso a respuestas."}},
                )
                return
            if len(rest) == 1:
                self._send_json(200, webform.list_responses(self.app.paths, clean_id))
                return
            response_id = rest[1]
            if len(rest) == 2:
                try:
                    data = webform.get_response(self.app.paths, clean_id, response_id)
                except (webform.WebformError, errors.UsageError):
                    self._not_found()
                    return
                self._send_json(200, data)
                return
            if len(rest) >= 3 and rest[2] == "files":
                target = _safe_join(directory / "responses", [response_id, "files", *rest[3:]])
                if target is None or not target.is_file():
                    self._not_found()
                    return
                self._serve_file(target, attachment=True)
                return
        self._not_found()

    def _authorized(self, query: Mapping[str, list[str]]) -> bool:
        try:
            expected = webform.get_access_token(self.app.paths, webform.validate_form_id(self._form_id_from_path()))
        except (errors.UsageError, webform.WebformError):
            return False
        if not expected:
            return False
        candidates = list(query.get("token") or [])
        header = self.headers.get("X-TGC-Token")
        if header:
            candidates.append(header)
        authorization = str(self.headers.get("Authorization") or "")
        if authorization.lower().startswith("bearer "):
            candidates.append(authorization[7:].strip())
        return any(crypto.constant_time_eq(candidate, expected) for candidate in candidates)

    def _form_id_from_path(self) -> str:
        parts = [part for part in unquote(urlsplit(self.path).path).split("/") if part]
        return parts[1] if len(parts) >= 2 and parts[0] == "form" else ""

    def _post_submit(self, form_id: str) -> None:
        try:
            clean_id = webform.validate_form_id(form_id)
        except errors.UsageError:
            self._send_json(404, {"ok": False, "error": {"code": "not_found", "message": "Formulario no encontrado."}})
            return
        if not webform.form_dir(self.app.paths, clean_id).is_dir():
            self._send_json(404, {"ok": False, "error": {"code": "not_found", "message": "Formulario no encontrado."}})
            return
        try:
            payload = self._read_json_body()
        except _BodyTooLarge:
            self._send_json(413, {"ok": False, "error": {"code": "too_large", "message": "La solicitud supera el tamaño máximo."}})
            return
        except _BadRequest as exc:
            self._send_json(400, {"ok": False, "error": {"code": "bad_request", "message": str(exc)}})
            return
        if not isinstance(payload, dict):
            self._send_json(422, {"ok": False, "errors": {"__form__": "La respuesta debe ser un objeto JSON."}})
            return
        try:
            result = webform.submit_response(
                self.app.paths,
                clean_id,
                payload,
                max_upload_mb=self.app.max_upload_mb,
            )
        except webform.WebformValidationError as exc:
            self._send_json(
                422,
                {
                    "ok": False,
                    "error": {
                        "code": "validation",
                        "message": "Revisá los campos marcados.",
                        "fields": exc.errors,
                    },
                    "errors": exc.errors,
                },
            )
            return
        except webform.WebformError as exc:
            message = str(exc)
            code = "conflict" if ("no está disponible" in message or "Ya existe" in message) else "bad_request"
            status = 409 if code == "conflict" else 400
            self._send_json(status, {"ok": False, "error": {"code": code, "message": message}})
            return
        except errors.TgcError as exc:
            self._send_json(400, {"ok": False, "error": {"code": "bad_request", "message": str(exc)}})
            return
        self._send_json(201, result)

    def _serve_bytes(self, path: Path, content_type: str) -> None:
        try:
            data = path.read_bytes()
        except OSError:
            self._not_found()
            return
        self._send(200, data, content_type=content_type)

    def _serve_file(self, path: Path, *, attachment: bool = False) -> None:
        try:
            data = path.read_bytes()
        except OSError:
            self._not_found()
            return
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        extra_headers: dict[str, str] = {}
        if attachment:
            file_name = path.name.replace('"', "").replace("\r", "").replace("\n", "")
            extra_headers["Content-Disposition"] = f'attachment; filename="{file_name}"'
        self._send(200, data, content_type=content_type, extra_headers=extra_headers)


def _safe_join(base: Path, parts: list[str]) -> Path | None:
    if not parts:
        return None
    for part in parts:
        if not part or part in {".", ".."}:
            return None
    base_resolved = base.resolve()
    try:
        target = base_resolved.joinpath(*parts).resolve()
        target.relative_to(base_resolved)
    except (ValueError, OSError):
        return None
    return target


def validate_telegram_init_data(
    init_data: Any,
    *,
    bot_token: Any,
    owner_user_id: Any,
    max_age: float = 3600.0,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Valida el ``initData`` firmado que Telegram entrega a la Mini App.

    Implementa el algoritmo oficial de ``Telegram.WebApp.initData``: la cadena
    de comprobacion son todos los campos recibidos excepto ``hash``, ordenados y
    separados por LF; la clave secreta es
    ``HMAC-SHA256(key="WebAppData", msg=bot_token)`` y el ``hash`` recibido debe
    coincidir con ``HMAC-SHA256(secret_key, data_check_string)`` en hexadecimal.
    Ademas exige que ``user.id`` sea el owner de tgc y que ``auth_date`` no sea
    futuro ni tenga mas de ``max_age`` segundos.

    Devuelve un resumen sin el ``initData`` completo (no se registra ni se
    devuelve al cliente). Lanza :class:`TelegramInitError` si algo no valida;
    nunca incluye el token del bot.
    """
    token = str(bot_token or "")
    if not token:
        raise TelegramInitError(
            "No hay token del bot disponible para validar la inicialización de Telegram.",
            http_status=503,
            code="telegram_unavailable",
        )
    try:
        owner = int(owner_user_id)
    except (TypeError, ValueError):
        raise TelegramInitError(
            "Hay que iniciar sesión con `tgc login` para inicializar la mini app desde Telegram.",
            http_status=503,
            code="telegram_unavailable",
        ) from None
    raw = str(init_data or "").strip()
    if not raw or len(raw) > 65536:
        raise TelegramInitError("Falta initData de Telegram o es demasiado grande.")
    if raw.startswith("?"):
        raw = raw[1:]
    fields: dict[str, str] = {}
    try:
        pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=False)
    except ValueError:
        raise TelegramInitError("initData de Telegram inválido.") from None
    for key, value in pairs:
        if not key:
            continue
        if key in fields:
            raise TelegramInitError("initData de Telegram contiene campos duplicados.")
        fields[key] = value
    received_hash = fields.pop("hash", "").strip().lower()
    if len(received_hash) != 64 or any(ch not in "0123456789abcdef" for ch in received_hash):
        raise TelegramInitError("initData de Telegram no tiene un hash válido.")
    data_check_string = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    secret_key = hmac.new(
        b"WebAppData", token.encode("utf-8"), hashlib.sha256
    ).digest()
    expected_hash = hmac.new(
        secret_key, data_check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected_hash, received_hash):
        raise TelegramInitError("La firma de initData de Telegram no es válida.")
    try:
        auth_date = int(str(fields.get("auth_date") or "").strip())
    except (TypeError, ValueError):
        raise TelegramInitError("initData de Telegram no tiene auth_date válido.") from None
    current = time.time() if now_ts is None else float(now_ts)
    if auth_date > current + 300.0:
        raise TelegramInitError("La fecha de initData de Telegram está en el futuro.")
    if current - auth_date > max(1.0, float(max_age)):
        raise TelegramInitError(
            "El inicio de sesión de Telegram expiró; volvé a abrir la mini app."
        )
    user_raw = fields.get("user")
    if not user_raw:
        raise TelegramInitError("initData de Telegram no tiene usuario.")
    try:
        user = json.loads(user_raw)
    except ValueError:
        raise TelegramInitError("El usuario de initData de Telegram no es JSON válido.") from None
    if not isinstance(user, dict):
        raise TelegramInitError("El usuario de initData de Telegram es inválido.")
    if user.get("is_bot"):
        raise TelegramInitError("La inicialización debe hacerla una cuenta de usuario, no un bot.")
    try:
        user_id = int(user.get("id"))
    except (TypeError, ValueError):
        raise TelegramInitError("El usuario de initData de Telegram no tiene id.") from None
    if user_id != owner:
        raise TelegramInitError(
            "Esta cuenta de Telegram no es el owner de tgc; no se puede asociar la mini app.",
            http_status=403,
            code="telegram_forbidden",
        )
    return {
        "user_id": user_id,
        "username": user.get("username"),
        "first_name": user.get("first_name"),
        "auth_date": auth_date,
        "query_id": fields.get("query_id"),
        "start_param": fields.get("start_param"),
    }


class MiniAppServer:
    """Servidor HTTP(S) de la mini app, pensado para vivir dentro del daemon."""

    def __init__(
        self,
        paths: config.Paths,
        cfg: MiniAppConfig,
        *,
        settings: Any = None,
        verification: bool = False,
        verification_ttl: float = DEFAULT_VERIFY_TTL,
        max_attempts: int = DEFAULT_VERIFY_ATTEMPTS,
        bot_token_provider: Callable[[], str | None] | None = None,
        owner_user_id: int | None = None,
    ) -> None:
        self.paths = paths
        self.config = cfg
        self.settings = settings
        self._lock = threading.RLock()
        self._verified_event = threading.Event()
        self._httpd: _AppHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._started = False
        self._verification: dict[str, Any] | None = None
        self._verifier = verification
        self._bot_token_provider = bot_token_provider
        self._owner_user_id = owner_user_id
        try:
            max_upload = int(getattr(getattr(settings, "security", None), "max_upload_mb", 50) or 50)
        except (TypeError, ValueError):
            max_upload = 50
        self.max_upload_mb = max(1, max_upload)
        # 2x por el overhead de base64; minimo 8 MB para payloads de formularios.
        self.max_body_bytes = max(8 * 1024 * 1024, self.max_upload_mb * 2 * 1024 * 1024)
        if self._verifier and not cfg.available:
            self._verification = {
                "code": _generate_verification_code(),
                "code_hash": "",
                "created_at": time.time(),
                "expires_at": time.time() + max(1.0, float(verification_ttl)),
                "attempts": 0,
                "max_attempts": max(1, int(max_attempts)),
            }
            self._verification["code_hash"] = crypto.hash_code(self._verification["code"])
        elif self._verifier and cfg.available:
            # Un setup sobre una app ya disponible siempre exige codigo nuevo.
            cfg.available = False
            cfg.verified_at = None
            self._verification = {
                "code": _generate_verification_code(),
                "code_hash": "",
                "created_at": time.time(),
                "expires_at": time.time() + max(1.0, float(verification_ttl)),
                "attempts": 0,
                "max_attempts": max(1, int(max_attempts)),
            }
            self._verification["code_hash"] = crypto.hash_code(self._verification["code"])

    # -- propiedades -------------------------------------------------------
    @property
    def port(self) -> int:
        return int(self.config.port)

    @property
    def started(self) -> bool:
        return bool(self._started and self._httpd is not None)

    @property
    def verification_code(self) -> str | None:
        with self._lock:
            return str(self._verification["code"]) if self._verification else None

    def verification_info(self) -> dict[str, Any]:
        with self._lock:
            if self.config.available:
                return {"available": True, "pending": False, "expired": False}
            verification = self._verification
            if not verification:
                return {"available": False, "pending": False, "expired": False}
            expired = time.time() > float(verification.get("expires_at") or 0)
            return {
                "available": False,
                "pending": not expired,
                "expired": expired,
                "expires_at": verification.get("expires_at"),
                "attempts_left": max(
                    0, int(verification.get("max_attempts") or 0) - int(verification.get("attempts") or 0)
                ),
                "max_attempts": verification.get("max_attempts"),
                "ttl_left": max(0.0, float(verification.get("expires_at") or 0) - time.time()),
            }

    def verify_code(self, code: Any) -> dict[str, Any]:
        """Valida el codigo de 4 digitos y persiste la asociacion."""
        clean = "".join(ch for ch in str(code or "") if not ch.isspace())
        with self._lock:
            if self.config.available:
                return self._verify_result(True, "already", 200, "La mini app ya estaba verificada.")
            verification = self._verification
            if not verification:
                return self._verify_result(False, "no_pending", 409, "No hay una verificación pendiente.")
            if time.time() > float(verification.get("expires_at") or 0):
                return self._verify_result(False, "expired", 410, "El código de verificación expiró. Volvé a ejecutar `tgc setup-app`.")
            max_attempts = int(verification.get("max_attempts") or 0)
            attempts = int(verification.get("attempts") or 0)
            if attempts >= max_attempts:
                return self._verify_result(False, "locked", 429, "Demasiados intentos. Volvé a ejecutar `tgc setup-app` para obtener un código nuevo.")
            expected = str(verification.get("code_hash") or "")
            if not clean or not crypto.constant_time_eq(crypto.hash_code(clean), expected):
                verification["attempts"] = attempts + 1
                left = max(0, max_attempts - int(verification["attempts"]))
                if left <= 0:
                    return self._verify_result(
                        False, "locked", 429, "Demasiados intentos. Volvé a ejecutar `tgc setup-app` para obtener un código nuevo.", attempts_left=left
                    )
                return self._verify_result(
                    False,
                    "invalid",
                    401,
                    f"Código incorrecto. Te quedan {left} intento(s).",
                    attempts_left=left,
                )
            self.config.available = True
            self.config.verified_at = time.time()
            self.config.updated_at = time.time()
            self.config.warnings = []
            self._verification = None
            try:
                save_config(self.paths, self.config)
            except Exception:
                # Si no se puede persistir, no se da la app por verificada.
                self.config.available = False
                self.config.verified_at = None
                log.exception("no se pudo guardar miniapp.json tras verificar")
                return self._verify_result(False, "error", 500, "No se pudo guardar la verificación.")
            self._verified_event.set()
            log.info("mini app verificada y disponible en %s", self.config.public_url)
            return self._verify_result(True, "verified", 200, "Mini app verificada.")

    def verify_telegram_init(self, init_data: Any) -> dict[str, Any]:
        """Asocia la mini app cuando la abre el owner desde Telegram.

        Telegram adjunta ``initData`` firmado con el token del bot; comprobamos
        la firma, el owner y la vigencia. Funciona aun si el codigo de 4
        digitos no existe o vencio (por ejemplo tras reiniciar el daemon o
        despues de registrar la app en BotFather). El endpoint HTTP es
        ``POST /api/telegram-init``.
        """
        with self._lock:
            if self.config.available:
                return self._verify_result(
                    True, "already", 200, "La mini app ya estaba asociada.", via="telegram"
                )
            provider = self._bot_token_provider
            token: str | None = None
            if callable(provider):
                try:
                    token = provider()
                except Exception:
                    log.exception("no se pudo obtener el token del bot para validar Telegram")
            if not token:
                return self._verify_result(
                    False,
                    "telegram_unavailable",
                    503,
                    "No hay token del bot disponible para validar la inicialización desde Telegram.",
                    via="telegram",
                )
            if self._owner_user_id is None:
                return self._verify_result(
                    False,
                    "telegram_unavailable",
                    503,
                    "No hay owner asociado para inicializar la mini app desde Telegram.",
                    via="telegram",
                )
            try:
                validated = validate_telegram_init_data(
                    init_data,
                    bot_token=token,
                    owner_user_id=self._owner_user_id,
                )
            except TelegramInitError as exc:
                return self._verify_result(
                    False,
                    exc.code,
                    exc.http_status,
                    str(exc),
                    via="telegram",
                )
            self.config.available = True
            self.config.verified_at = time.time()
            self.config.updated_at = time.time()
            self.config.warnings = []
            self._verification = None
            try:
                save_config(self.paths, self.config)
            except Exception:
                self.config.available = False
                self.config.verified_at = None
                log.exception("no se pudo guardar miniapp.json tras initData de Telegram")
                return self._verify_result(
                    False,
                    "error",
                    500,
                    "No se pudo guardar la inicialización de la mini app.",
                    via="telegram",
                )
            self._verified_event.set()
            log.info(
                "mini app inicializada desde Telegram por el owner (uid=%s)",
                validated.get("user_id"),
            )
            return self._verify_result(
                True,
                "telegram_verified",
                200,
                "Mini app inicializada desde Telegram.",
                via="telegram",
            )

    def _verify_result(
        self,
        ok: bool,
        status: str,
        http_status: int,
        message: str,
        *,
        attempts_left: int | None = None,
        via: str | None = None,
    ) -> dict[str, Any]:
        info = self.verification_info()
        result: dict[str, Any] = {
            "ok": bool(ok),
            "verified": bool(ok),
            "available": bool(self.config.available),
            "status": status,
            "http_status": int(http_status),
            "message": message,
            "attempts_left": attempts_left if attempts_left is not None else info.get("attempts_left"),
            "expires_at": info.get("expires_at"),
            "url": self.config.public_url or None,
            "local_url": self.config.local_url or None,
        }
        if via:
            result["via"] = via
        return result

    def wait_verified(self, timeout: float = 600.0) -> bool:
        """Bloquea hasta que se verifique o venza ``timeout``."""
        if self.config.available:
            return True
        deadline = time.monotonic() + max(0.0, float(timeout))
        while not self._verified_event.is_set() and not self.config.available:
            info = self.verification_info()
            if info.get("expired") or not info.get("pending"):
                return bool(self.config.available)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return bool(self.config.available)
            expires_in = max(0.0, float(info.get("expires_at") or 0) - time.time())
            wait_for = min(remaining, max(0.1, expires_in))
            if self._verified_event.wait(wait_for):
                break
        return bool(self.config.available)

    def forms_count(self) -> int:
        root = Path(self.paths.forms_dir)
        try:
            return sum(1 for item in root.iterdir() if item.is_dir()) if root.is_dir() else 0
        except OSError:
            return 0

    # -- ciclo de vida -----------------------------------------------------
    def start(self) -> None:
        if self._started:
            return
        bind_host = self.config.bind_host or self.config.host
        if not bind_host:
            raise MiniAppError("La mini app no tiene una dirección para enlazar.")
        try:
            ip = ipaddress.ip_address(bind_host)
        except ValueError as exc:
            raise MiniAppError(f"dirección de enlace inválida: {bind_host!r}") from exc
        family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
        v6only = ip.version == 6 and not ip.is_loopback
        handler = type(
            "_BoundMiniAppHandler",
            (_MiniAppHandler,),
            {"app": self},
        )
        port = int(self.config.port or 0)
        try:
            httpd = _AppHTTPServer((bind_host, port), handler, family=family, v6only=v6only)
        except OSError as exc:
            raise MiniAppError(
                f"no se pudo abrir el servidor web en {bind_host}:{port}: {exc}"
            ) from exc
        try:
            self.config.port = int(httpd.server_address[1])
            _apply_urls(self.config)
            if self.config.scheme == "https":
                if not self.config.tls_cert or not self.config.tls_key:
                    raise MiniAppError("HTTPS requiere certificado y clave TLS.")
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                try:
                    context.load_cert_chain(self.config.tls_cert, self.config.tls_key)
                except (OSError, ssl.SSLError) as exc:
                    raise MiniAppError(f"no se pudo cargar el certificado TLS: {exc}") from exc
                httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
            thread = threading.Thread(
                target=httpd.serve_forever,
                kwargs={"poll_interval": 0.2},
                name="tgc-miniapp",
                daemon=True,
            )
            self._httpd = httpd
            self._thread = thread
            thread.start()
            self._started = True
            log.info(
                "mini app escuchando en %s:%s (%s)",
                bind_host,
                self.config.port,
                self.config.scheme,
            )
        except BaseException:
            try:
                httpd.server_close()
            except Exception:  # pragma: no cover
                pass
            self._httpd = None
            self._thread = None
            raise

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
            thread.join(timeout=3.0)
        log.info("mini app detenida")


def _generate_verification_code() -> str:
    return f"{secrets.randbelow(10000):04d}"
