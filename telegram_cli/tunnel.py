"""Modo tunel / watch (v1.3): bridge NDJSON, registro local y cliente de control.

Este modulo es el pegamento entre un agente de codigo (DSH/opencode/pi) y el
daemon de ``telegram-cli``:

* :class:`TunnelBridge` (entrada ``tgc tunnel bridge``) abre un tunel en el
  daemon, escribe ``{"type":"ready",...}`` en stdout y habla NDJSON con el
  plugin: lee eventos del agente por **stdin**, los reenvia al daemon
  (``tunnel_event``) y hace long-poll de ``tunnel_input`` en un hilo para
  escribir ``prompt``/``cancel``/``detach`` de vuelta al plugin.
* :class:`TunnelRegistry` mantiene ``<home>/tunnels/<id>.json`` (0600) para que
  ``tgc tunnel list/attach/stop`` funcionen sin pasar por Telegram.
* :class:`TunnelControlServer` / :class:`Attachment`: socket TCP loopback con
  secreto que permite a ``tgc tunnel attach`` espejar eventos y teclear
  prompts en la sesion del agente.
* :class:`TunnelRenderer`: render del espejo en Telegram (lo usa el daemon).

Sin efectos colaterales al importar. Todo el I/O ocurre al ejecutar el bridge
o al usar los helpers.
"""

from __future__ import annotations

import html
import json
import logging
import os
import re
import secrets
import signal
import socket
import socketserver
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence, TextIO

from . import config, crypto, errors, transport
from .protocol import (
    EXIT_CODES,
    EXIT_DAEMON,
    EXIT_ERROR,
    EXIT_NOT_LINKED,
    MAX_MESSAGE_LEN,
    TUNNEL_COMMAND_MAX_CHARS,
    TUNNEL_COMMAND_TIMEOUT,
    TUNNEL_EDIT_INTERVAL,
    TUNNEL_IDLE_CLOSE,
    TUNNEL_INPUT_TIMEOUT,
    TUNNEL_MAX_MIRROR_CHARS,
    TUNNEL_MAX_OPEN,
    TUNNEL_MEDIA_SEND_MAX_MB,
    TUNNEL_SLASH_PREFIX,
    VERSION,
    Op,
    new_rid,
    now,
)

__all__ = [
    "TunnelRegistry",
    "TunnelControlServer",
    "TunnelBridge",
    "TunnelRenderer",
    "Attachment",
    "list_tunnels",
    "find_tunnel",
    "run_bridge",
    "open_attachment",
    "attach_to_tunnel",
    "detach_tunnel",
    "stop_tunnel",
    "tunnel_log_path",
]

log = logging.getLogger(__name__)

CONTROL_AUTH_TIMEOUT = 10.0
CONTROL_HEARTBEAT = 20.0
ATTACH_CONNECT_TIMEOUT = 5.0
_RECV_CHUNK = 65536

# Alias de tipo de adjunto del agente → método de envío de Telegram.
_MEDIA_KIND_ALIASES: dict[str, str] = {
    "image": "photo",
    "photo": "photo",
    "picture": "photo",
    "video": "video",
    "audio": "audio",
    "voice": "voice",
    "animation": "animation",
    "document": "document",
    "file": "document",
}


# ---------------------------------------------------------------------------
# Utilidades internas
# ---------------------------------------------------------------------------
def _tunnels_dir(paths: config.Paths) -> Path:
    return Path(paths.root) / "tunnels"


def _safe_component(value: Any, *, fallback: str = "x", limit: int = 60) -> str:
    text = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(value or "")).strip("-")
    text = text[:limit].strip(".-")
    return text or fallback


def tunnel_log_path(paths: config.Paths, agent: str, session: str) -> Path:
    """Ruta del log del bridge: ``logs/tunnel-<agente>-<session>.log``."""
    name = f"tunnel-{_safe_component(agent)}-{_safe_component(session)}.log"
    return Path(paths.logs_dir) / name


_formats_module: Any = None
_formats_checked = False


def _formats() -> Any:
    global _formats_module, _formats_checked
    if _formats_checked:
        return _formats_module
    _formats_checked = True
    try:
        from . import formats as module

        _formats_module = module
    except Exception:  # pragma: no cover - formats siempre existe en el paquete
        _formats_module = None
    return _formats_module


def _escape_html(text: str) -> str:
    module = _formats()
    if module is not None:
        try:
            return str(module.escape_html(text))
        except Exception:
            pass
    return html.escape(str(text), quote=False)


def _markdown_to_html(text: str) -> str:
    module = _formats()
    if module is not None:
        try:
            return str(module.markdown_to_html(text))
        except Exception:
            pass
    return _escape_html(text)


def _truncate(text: str, limit: int) -> str:
    text = str(text)
    if limit <= 0 or len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def _split_text(text: str, limit: int = MAX_MESSAGE_LEN) -> list[str]:
    module = _formats()
    if module is not None:
        try:
            chunks = module.split_message(text, limit)
            if chunks:
                return [str(chunk) for chunk in chunks]
        except Exception:
            pass
    limit = max(1, int(limit))
    return [text[index : index + limit] for index in range(0, len(text), limit)] or [""]


def _short_json(message: Mapping[str, Any]) -> bytes:
    return (
        json.dumps(dict(message), ensure_ascii=False, separators=(",", ":")) + "\n"
    ).encode("utf-8")


class _LineReader:
    """Lee lineas NDJSON de un socket conservando buffer entre timeouts."""

    def __init__(self, sock: socket.socket, *, max_line: int = 1 << 20) -> None:
        self._sock = sock
        self._buffer = bytearray()
        self.max_line = max_line

    def readline(self, timeout: float | None = None) -> bytes | None:
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        while True:
            index = self._buffer.find(b"\n")
            if index >= 0:
                line = bytes(self._buffer[:index])
                del self._buffer[: index + 1]
                return line
            if len(self._buffer) > self.max_line:
                raise errors.TgcError("línea de control demasiado grande")
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise socket.timeout("timeout de lectura de control")
                self._sock.settimeout(remaining)
            else:
                self._sock.settimeout(None)
            try:
                chunk = self._sock.recv(_RECV_CHUNK)
            except (BlockingIOError, InterruptedError):
                continue
            if not chunk:
                return None
            self._buffer.extend(chunk)


def _bridge_exit_code(exc: BaseException) -> int:
    """Mapea un fallo del bridge/daemon al exit code del contrato."""
    if isinstance(exc, errors.LinkRequired):
        return EXIT_NOT_LINKED
    code = getattr(exc, "code", None)
    if isinstance(code, bool):  # pragma: no cover - bool es int
        code = None
    if isinstance(code, int) and code in EXIT_CODES:
        return code
    text = str(exc).lower()
    if (
        "exit 4" in text
        or "no hay bot vinculado" in text
        or "no está vinculado" in text
        or "tgc link" in text
    ):
        return EXIT_NOT_LINKED
    return int(getattr(exc, "exit_code", EXIT_DAEMON) or EXIT_DAEMON)


def _send_line(sock: socket.socket, message: Mapping[str, Any], lock: threading.Lock | None = None) -> bool:
    line = _short_json(message)
    try:
        if lock is not None:
            with lock:
                sock.sendall(line)
        else:
            sock.sendall(line)
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Registro local de tuneles
# ---------------------------------------------------------------------------
class TunnelRegistry:
    """Entradas ``<home>/tunnels/<tunnel_id>.json`` (0600) de tuneles vivos."""

    REQUIRED = ("tunnel_id", "agent", "session", "pid", "control_port", "control_secret")

    def __init__(self, paths: config.Paths) -> None:
        self.paths = paths
        self.directory = _tunnels_dir(paths)

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return f"TunnelRegistry({self.directory!r})"

    # -- helpers ------------------------------------------------------------
    def _ensure(self) -> None:
        config.mkdir_private(self.directory)

    def _path(self, tunnel_id: str) -> Path:
        return self.directory / f"{_safe_component(tunnel_id)}.json"

    @staticmethod
    def _valid(entry: Any) -> bool:
        return isinstance(entry, Mapping) and bool(entry.get("tunnel_id"))

    # -- crud ---------------------------------------------------------------
    def create(self, entry: Mapping[str, Any]) -> dict[str, Any]:
        """Crea/actualiza la entrada del bridge (atomico, 0600)."""
        if not isinstance(entry, Mapping):
            raise errors.ConfigError("TunnelRegistry.create espera un mapping")
        data = dict(entry)
        missing = [key for key in self.REQUIRED if data.get(key) in (None, "")]
        if missing:
            raise errors.ConfigError(
                "entrada de túnel incompleta: faltan " + ", ".join(missing)
            )
        data.setdefault("started_at", now())
        data.setdefault("title", "")
        data.setdefault("cwd", None)
        self._ensure()
        config.atomic_write_json(
            self._path(str(data["tunnel_id"])), data, mode=0o600
        )
        return data

    def get(self, tunnel_id: str) -> dict[str, Any] | None:
        raw = config.read_json(self._path(tunnel_id), default=None)
        if not self._valid(raw):
            return None
        return dict(raw)

    def list(self) -> list[dict[str, Any]]:
        """Entradas vivas, la mas reciente primero; poda las de pid muerto."""
        entries: list[dict[str, Any]] = []
        try:
            files = list(self.directory.glob("*.json"))
        except OSError:
            return entries
        for path in files:
            raw = config.read_json(path, default=None)
            if not self._valid(raw):
                self._unlink_quiet(path)
                continue
            entry = dict(raw)
            try:
                pid = int(entry.get("pid") or 0)
            except (TypeError, ValueError):
                pid = 0
            if pid <= 0 or not config.pid_alive(pid):
                self._unlink_quiet(path)
                continue
            entries.append(entry)
        entries.sort(key=lambda item: float(item.get("started_at") or 0.0), reverse=True)
        return entries

    def find(
        self,
        *,
        agent: str | None = None,
        session: str | None = None,
        tunnel_id: str | None = None,
    ) -> dict[str, Any] | None:
        wanted_id = str(tunnel_id).strip() if tunnel_id else None
        wanted_agent = str(agent).strip() if agent else None
        wanted_session = str(session).strip() if session else None
        for entry in self.list():
            if wanted_id and str(entry.get("tunnel_id")) != wanted_id:
                continue
            if wanted_agent and str(entry.get("agent") or "") != wanted_agent:
                continue
            if wanted_session and str(entry.get("session") or "") != wanted_session:
                continue
            return entry
        return None

    def remove(self, tunnel_id: str) -> bool:
        try:
            self._path(tunnel_id).unlink()
            return True
        except FileNotFoundError:
            return False
        except OSError as exc:  # pragma: no cover - permisos
            log.debug("no se pudo borrar la entrada del túnel: %s", exc)
            return False

    def prune(self) -> int:
        """Borra entradas de procesos muertos; devuelve cuantas limpio."""
        before = set(self._paths())
        self.list()
        after = set(self._paths())
        return len(before - after)

    def _paths(self) -> list[Path]:
        try:
            return list(self.directory.glob("*.json"))
        except OSError:
            return []

    @staticmethod
    def _unlink_quiet(path: Path) -> None:
        try:
            path.unlink()
        except OSError:  # pragma: no cover
            pass


def list_tunnels(*, paths: config.Paths | None = None) -> list[dict[str, Any]]:
    """Tuneles vivos del registro local (mas reciente primero)."""
    return TunnelRegistry(paths or config.Paths()).list()


def find_tunnel(
    *,
    agent: str | None = None,
    session: str | None = None,
    tunnel_id: str | None = None,
    paths: config.Paths | None = None,
) -> dict[str, Any] | None:
    """Busca un tunel en el registro local."""
    return TunnelRegistry(paths or config.Paths()).find(
        agent=agent, session=session, tunnel_id=tunnel_id
    )


# ---------------------------------------------------------------------------
# Servidor de control (bridge <-> `tgc tunnel attach`)
# ---------------------------------------------------------------------------
class _ControlHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:  # noqa: C901 - flujo lineal
        server = getattr(self.server, "control_server", None)
        if server is None:  # pragma: no cover
            return
        sock = self.request
        reader = _LineReader(sock)
        try:
            raw = reader.readline(CONTROL_AUTH_TIMEOUT)
        except (socket.timeout, OSError, errors.TgcError):
            return
        if raw is None:
            return
        try:
            auth_message = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return
        if not isinstance(auth_message, dict) or not crypto.constant_time_eq(
            str(auth_message.get("auth") or ""), server.secret
        ):
            log.warning("control del túnel: autenticación inválida desde %s", self.client_address)
            return
        lock = threading.Lock()
        server._register(sock, lock)
        _send_line(
            sock,
            {
                "type": "attached",
                "tunnel_id": server.tunnel_id,
                "agent": server.agent,
                "session": server.session,
                "version": VERSION,
            },
            lock,
        )
        try:
            while not server.closed:
                try:
                    raw = reader.readline(None)
                except (OSError, errors.TgcError):
                    break
                if raw is None:
                    break
                try:
                    message = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    break
                if isinstance(message, dict):
                    server.on_message(message)
        finally:
            server._unregister(sock)


class _ControlTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    control_server: "TunnelControlServer | None" = None


class TunnelControlServer:
    """Socket loopback con secreto para que ``tgc tunnel attach`` se conecte."""

    def __init__(
        self,
        *,
        secret: str,
        tunnel_id: str,
        agent: str,
        session: str,
        on_message: Callable[[dict[str, Any]], None],
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> None:
        if not secret:
            raise ValueError("TunnelControlServer necesita un secret")
        self.secret = str(secret)
        self.tunnel_id = str(tunnel_id)
        self.agent = str(agent)
        self.session = str(session)
        self.on_message = on_message
        self.host = str(host)
        self._requested_port = int(port or 0)
        self._server: _ControlTCPServer | None = None
        self._thread: threading.Thread | None = None
        self._clients: dict[int, tuple[socket.socket, threading.Lock]] = {}
        self._clients_lock = threading.RLock()
        self._stop = threading.Event()
        self._heartbeat: threading.Thread | None = None
        self._closed = False

    # -- ciclo de vida ------------------------------------------------------
    def start(self) -> int:
        server = _ControlTCPServer((self.host, self._requested_port), _ControlHandler)
        server.control_server = self
        self._server = server
        self._thread = threading.Thread(
            target=self._serve_safe, name="tunnel-control", daemon=True
        )
        self._thread.start()
        self._heartbeat = threading.Thread(
            target=self._heartbeat_loop, name="tunnel-control-hb", daemon=True
        )
        self._heartbeat.start()
        return self.port

    def _serve_safe(self) -> None:
        server = self._server
        if server is None:
            return
        try:
            server.serve_forever(poll_interval=0.2)
        except Exception:  # pragma: no cover - cierre normal
            log.debug("serve_forever del control terminó", exc_info=True)

    @property
    def port(self) -> int:
        server = self._server
        if server is not None:
            try:
                return int(server.server_address[1])
            except (IndexError, TypeError):  # pragma: no cover
                pass
        return self._requested_port

    @property
    def closed(self) -> bool:
        return self._closed

    def stop(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._stop.set()
        server = self._server
        self._server = None
        with self._clients_lock:
            clients = list(self._clients.items())
            self._clients.clear()
        for _key, (sock, lock) in clients:
            _send_line(sock, {"type": "closed", "reason": "bridge finalizado"}, lock)
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        if server is not None:
            try:
                server.shutdown()
            except Exception:  # pragma: no cover
                pass
            try:
                server.server_close()
            except Exception:  # pragma: no cover
                pass

    # -- difusion -----------------------------------------------------------
    def broadcast(self, message: Mapping[str, Any]) -> int:
        with self._clients_lock:
            clients = list(self._clients.items())
        sent = 0
        for key, (sock, lock) in clients:
            if _send_line(sock, message, lock):
                sent += 1
            else:
                self._unregister(sock)
                try:
                    sock.close()
                except OSError:
                    pass
        return sent

    def _register(self, sock: socket.socket, lock: threading.Lock) -> None:
        with self._clients_lock:
            self._clients[id(sock)] = (sock, lock)

    def _unregister(self, sock: socket.socket) -> None:
        with self._clients_lock:
            self._clients.pop(id(sock), None)

    def _heartbeat_loop(self) -> None:
        while not self._stop.wait(CONTROL_HEARTBEAT):
            self.broadcast({"type": "ping", "t": now()})


# ---------------------------------------------------------------------------
# Cliente de control (`tgc tunnel attach`)
# ---------------------------------------------------------------------------
class Attachment:
    """Conexion de control abierta a un bridge; ``get`` entrega mensajes."""

    def __init__(self, sock: socket.socket, entry: Mapping[str, Any]) -> None:
        self.sock = sock
        self.reader = _LineReader(sock)
        self.entry = dict(entry)
        self.tunnel_id = str(entry.get("tunnel_id") or "")
        self.agent = str(entry.get("agent") or "")
        self.session = str(entry.get("session") or "")
        self._closed = False
        self._lock = threading.Lock()

    @property
    def closed(self) -> bool:
        return self._closed

    def get(self, timeout: float | None = None) -> dict[str, Any] | None:
        """Siguiente mensaje de control o ``None`` si vence ``timeout``."""
        if self._closed:
            return None
        try:
            raw = self.reader.readline(timeout)
        except socket.timeout:
            return None
        except (OSError, errors.TgcError):
            self.close()
            return {"type": "closed", "reason": "conexión de control interrumpida"}
        if raw is None:
            self.close()
            return {"type": "closed", "reason": "el bridge cerró el control"}
        try:
            message = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        return message if isinstance(message, dict) else None

    def _send(self, message: Mapping[str, Any]) -> bool:
        if self._closed:
            return False
        with self._lock:
            ok = _send_line(self.sock, message)
        if not ok:
            self.close()
        return ok

    def send_prompt(self, text: str) -> bool:
        text = str(text or "").strip()
        if not text:
            return False
        return self._send({"type": "prompt", "text": text})

    def cancel(self) -> bool:
        return self._send({"type": "cancel"})

    def detach(self, reason: str | None = None) -> bool:
        message: dict[str, Any] = {"type": "detach"}
        if reason:
            message["reason"] = str(reason)
        return self._send(message)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass

    def __enter__(self) -> "Attachment":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:  # noqa: ANN001
        self.close()
        return False

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return f"Attachment(tunnel_id={self.tunnel_id!r}, closed={self._closed})"


def open_attachment(
    tunnel_id: str,
    *,
    paths: config.Paths | None = None,
    timeout: float = ATTACH_CONNECT_TIMEOUT,
) -> Attachment:
    """Conecta al socket de control del bridge de ``tunnel_id``."""
    resolved = paths or config.Paths()
    entry = TunnelRegistry(resolved).get(str(tunnel_id))
    if entry is None:
        raise errors.TgcError(
            f"no hay ningún túnel abierto con id {tunnel_id!r}",
            exit_code=EXIT_DAEMON,
        )
    try:
        port = int(entry.get("control_port") or 0)
    except (TypeError, ValueError):
        port = 0
    if port <= 0:
        raise errors.TgcError(
            f"el túnel {tunnel_id!r} no tiene puerto de control", exit_code=EXIT_DAEMON
        )
    try:
        sock = socket.create_connection(
            (str(entry.get("host") or "127.0.0.1"), port),
            timeout=max(0.5, float(timeout)),
        )
    except OSError as exc:
        raise errors.TgcError(
            f"no se pudo conectar al túnel {tunnel_id!r}: {exc}",
            exit_code=EXIT_DAEMON,
        ) from exc
    sock.settimeout(None)
    secret = str(entry.get("control_secret") or "")
    try:
        _send_line(sock, {"auth": secret})
        reader = _LineReader(sock)
        raw = reader.readline(max(0.5, float(timeout)))
    except (OSError, errors.TgcError, socket.timeout) as exc:
        try:
            sock.close()
        except OSError:
            pass
        raise errors.TgcError(
            f"el túnel {tunnel_id!r} no respondió al attach", exit_code=EXIT_DAEMON
        ) from exc
    if raw is None:
        try:
            sock.close()
        except OSError:
            pass
        raise errors.TgcError(
            f"el túnel {tunnel_id!r} rechazó la conexión de control",
            exit_code=EXIT_DAEMON,
        )
    try:
        message = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        message = {}
    if not isinstance(message, dict) or message.get("type") != "attached":
        try:
            sock.close()
        except OSError:
            pass
        raise errors.TgcError(
            f"respuesta de control inválida del túnel {tunnel_id!r}",
            exit_code=EXIT_DAEMON,
        )
    attachment = Attachment(sock, entry)
    attachment.reader = reader
    return attachment


def attach_to_tunnel(
    tunnel_id: str,
    *,
    on_event: Callable[[dict[str, Any]], None] | None = None,
    on_owner_prompt: Callable[[dict[str, Any]], None] | None = None,
    send_detach: bool = False,
    timeout: float | None = None,
    paths: config.Paths | None = None,
) -> dict[str, Any]:
    """Adjunta en modo bloqueante hasta que el tunel se cierra.

    ``on_event`` recibe los eventos del agente (``{"type":"assistant_delta",...}``);
    ``on_owner_prompt`` recibe los prompts que llegaron desde Telegram. Para
    teclear prompts usá :func:`open_attachment` + ``Attachment.send_prompt``.
    """
    try:
        attachment = open_attachment(tunnel_id, paths=paths)
    except errors.TgcError as exc:
        return {"ok": False, "tunnel_id": str(tunnel_id), "error": exc.message}
    reason: str | None = None
    deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
    try:
        if send_detach:
            attachment.detach()
        while True:
            if deadline is not None and time.monotonic() >= deadline:
                reason = "timeout"
                break
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            message = attachment.get(remaining)
            if message is None:
                continue
            kind = str(message.get("type") or "")
            if kind == "event":
                data = message.get("data")
                if callable(on_event) and isinstance(data, Mapping):
                    try:
                        on_event(dict(data))
                    except Exception:  # pragma: no cover - callback del usuario
                        log.debug("on_event lanzó una excepción", exc_info=True)
            elif kind == "prompt":
                if callable(on_owner_prompt):
                    try:
                        on_owner_prompt(dict(message))
                    except Exception:  # pragma: no cover
                        log.debug("on_owner_prompt lanzó una excepción", exc_info=True)
            elif kind in ("closed", "detach"):
                reason = str(message.get("reason") or kind)
                break
            elif kind == "error":
                return {
                    "ok": False,
                    "tunnel_id": str(tunnel_id),
                    "error": str(message.get("message") or "error del túnel"),
                }
            # attached / ping: ignorar
    finally:
        attachment.close()
    return {"ok": True, "tunnel_id": str(tunnel_id), "closed": True, "reason": reason}


def detach_tunnel(
    tunnel_id: str,
    *,
    paths: config.Paths | None = None,
    timeout: float = ATTACH_CONNECT_TIMEOUT,
) -> bool:
    """Pide al bridge que cierre el tunel (no borra la entrada del registro)."""
    try:
        attachment = open_attachment(tunnel_id, paths=paths, timeout=timeout)
    except errors.TgcError:
        return False
    try:
        return attachment.detach("solicitado por tgc tunnel stop")
    finally:
        attachment.close()


def stop_tunnel(
    tunnel_id: str,
    *,
    paths: config.Paths | None = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Cierra un tunel (detach + limpieza del registro, con fallback al pid)."""
    resolved = paths or config.Paths()
    registry = TunnelRegistry(resolved)
    entry = registry.get(str(tunnel_id))
    if entry is None:
        return {
            "ok": True,
            "tunnel_id": str(tunnel_id),
            "stopped": False,
            "removed": False,
            "reason": "no existe en el registro local",
        }
    detach_tunnel(tunnel_id, paths=resolved, timeout=timeout)
    try:
        pid = int(entry.get("pid") or 0)
    except (TypeError, ValueError):
        pid = 0
    deadline = time.monotonic() + max(0.2, float(timeout))
    while pid > 0 and config.pid_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    stopped = pid <= 0 or not config.pid_alive(pid)
    if not stopped:
        try:
            os.kill(pid, signal.SIGTERM)
        except (OSError, AttributeError):  # pragma: no cover - Windows/POSIX
            pass
        kill_deadline = time.monotonic() + 2.0
        while config.pid_alive(pid) and time.monotonic() < kill_deadline:
            time.sleep(0.05)
        stopped = not config.pid_alive(pid)
    removed = registry.remove(str(tunnel_id))
    if not removed and registry.get(str(tunnel_id)) is None:
        removed = True  # el bridge ya habia borrado su entrada al salir
    return {
        "ok": True,
        "tunnel_id": str(tunnel_id),
        "stopped": bool(stopped),
        "removed": bool(removed),
    }


# ---------------------------------------------------------------------------
# Render del espejo en Telegram (usado por el daemon)
# ---------------------------------------------------------------------------
class _AssistantMirror:
    def __init__(self) -> None:
        self.text = ""
        self.message_ids: list[int] = []
        self.sent_chunks: list[str] = []
        self.last_edit = 0.0
        self.dirty = False
        self.finalized = False


class TunnelRenderer:
    """Convierte eventos del agente en mensajes/edit del chat del owner."""

    def __init__(
        self,
        api: Any,
        *,
        chat_id: int,
        agent: str,
        session: str,
        title: str | None = None,
        cwd: str | None = None,
        edit_interval: float = TUNNEL_EDIT_INTERVAL,
        max_chars: int = TUNNEL_MAX_MIRROR_CHARS,
    ) -> None:
        self.api = api
        self.chat_id = int(chat_id)
        self.agent = str(agent)
        self.session = str(session)
        self.title = title
        self.cwd = cwd
        self.edit_interval = max(0.0, float(edit_interval))
        self.max_chars = max(512, int(max_chars))
        self._lock = threading.RLock()
        self._assistants: dict[str, _AssistantMirror] = {}
        self._tools: dict[str, tuple[int, str]] = {}
        self._status_id: int | None = None
        self._status_state: str | None = None
        self._notice_id: int | None = None
        self._commands: dict[str, dict[str, Any]] = {}
        self._mirrored = 0

    # -- helpers ------------------------------------------------------------
    @property
    def mirrored(self) -> int:
        return self._mirrored

    def _send(self, text: str, *, parse_mode: str | None = None) -> int | None:
        try:
            message = self.api.send_message(
                self.chat_id, str(text)[:MAX_MESSAGE_LEN], parse_mode=parse_mode
            )
        except errors.TgcError as exc:
            log.debug("no se pudo espejar en Telegram: %s", crypto.redact(str(exc)))
            return None
        try:
            message_id = int(message.get("message_id") or 0)
        except (TypeError, ValueError):
            message_id = 0
        if message_id:
            self._mirrored += 1
            return message_id
        return None

    def _edit(self, message_id: int, text: str, *, parse_mode: str | None = None) -> bool:
        try:
            self.api.edit_message_text(
                self.chat_id,
                int(message_id),
                str(text)[:MAX_MESSAGE_LEN],
                parse_mode=parse_mode,
            )
        except errors.TgcError as exc:
            log.debug("no se pudo editar el espejo: %s", crypto.redact(str(exc)))
            return False
        self._mirrored += 1
        return True

    # -- avisos -------------------------------------------------------------
    def notice_open(self) -> int | None:
        lines = [f"🛰️ Túnel abierto · {self.agent} · sesión {self.session}"]
        if self.title:
            lines.append(f"📝 Título: {self.title}")
        if self.cwd:
            lines.append(f"📁 Workspace: {self.cwd}")
        lines.append("Escribí acá para hablar con el agente; `/tgc-detach` para cerrar.")
        self._notice_id = self._send("\n".join(lines))
        return self._notice_id

    def notice_close(self, reason: str | None = None) -> int | None:
        text = f"🔌 Túnel cerrado · {self.agent} · sesión {self.session}"
        if reason:
            text += f"\nMotivo: {reason}"
            lowered = reason.lower()
            if "agente" in lowered or "daemon no disponible" in lowered:
                text += "\nReabrí el túnel con `/tgc-tunnel` cuando el agente esté listo."
        return self._send(text)

    # -- comandos del harness (v1.4) ----------------------------------------
    def command_pending(self, command_id: str, line: str) -> int | None:
        """Avisa de un comando en curso; devuelve el id del mensaje a editar."""
        text = f"⚡ {line} · ejecutando…"
        message_id = self._send(text)
        if message_id:
            self._commands[str(command_id)] = {
                "message_id": message_id,
                "line": str(line),
                "ts": time.monotonic(),
                "pending": True,
            }
        return message_id

    def expire_stale_commands(self, timeout: float = TUNNEL_COMMAND_TIMEOUT) -> int:
        """Marca fallidos los comandos sin respuesta (plugin antiguo o colgado)."""
        deadline = time.monotonic() - max(0.0, float(timeout))
        stale = [
            command_id
            for command_id, entry in self._commands.items()
            if entry.get("pending") and float(entry.get("ts") or 0.0) < deadline
        ]
        for command_id in stale:
            entry = self._commands.get(command_id)
            if not entry:
                continue
            entry["pending"] = False
            self._edit(
                int(entry.get("message_id") or 0),
                f"⚠️ {entry.get('line') or command_id} · sin respuesta del agente",
            )
        return len(stale)

    # -- render -------------------------------------------------------------
    def render(self, event: Mapping[str, Any]) -> dict[str, Any]:
        """Renderiza un evento; nunca lanza por un evento inválido."""
        if not isinstance(event, Mapping):
            return {"mirrored": 0, "error": "evento inválido (no es un objeto)"}
        event_type = str(event.get("type") or "").strip().lower()
        if not event_type:
            return {"mirrored": 0, "error": "evento sin `type`"}
        with self._lock:
            try:
                before = self._mirrored
                self._dispatch(event_type, event)
                return {"mirrored": self._mirrored - before}
            except errors.TgcError as exc:
                return {"mirrored": 0, "error": crypto.redact(str(exc))}
            except Exception as exc:  # pragma: no cover - defensivo
                return {"mirrored": 0, "error": f"{type(exc).__name__}: {exc}"}

    def _dispatch(self, event_type: str, event: Mapping[str, Any]) -> None:
        if event_type == "user_message":
            text = str(event.get("text") or "")
            if text:
                body = _markdown_to_html(_truncate(text, self.max_chars))
                self._send(
                    f"🧑 <b>Tú (en el agente):</b>\n{body}", parse_mode="HTML"
                )
        elif event_type == "assistant_start":
            assistant_id = str(event.get("id") or new_rid(4))
            state = self._assistants.setdefault(assistant_id, _AssistantMirror())
            seed = str(event.get("text") or "")
            if seed:
                state.text = seed
                # Con texto inicial se crea ya; sin texto se difiere al primer
                # delta/end (asi el primer mensaje del asistente no queda vacio).
                state.last_edit = 0.0
                self._assistant_sync(assistant_id, state, final=False)
            else:
                state.last_edit = time.monotonic()
                state.dirty = True
        elif event_type == "assistant_delta":
            assistant_id = str(event.get("id") or "main")
            state = self._assistants.setdefault(assistant_id, _AssistantMirror())
            state.text += str(event.get("text") or "")
            self._assistant_sync(assistant_id, state, final=False)
        elif event_type == "assistant_end":
            assistant_id = str(event.get("id") or "main")
            state = self._assistants.setdefault(assistant_id, _AssistantMirror())
            final_text = event.get("text")
            if final_text is not None:
                state.text = str(final_text)
            self._assistant_sync(assistant_id, state, final=True)
            state.finalized = True
        elif event_type == "tool_start":
            tool_id = str(event.get("id") or new_rid(4))
            name = str(event.get("name") or "tool")
            summary = str(event.get("summary") or "").strip()
            line = f"🔧 {name}" + (f" · {summary}" if summary else "")
            message_id = self._send(line)
            if message_id:
                self._tools[tool_id] = (message_id, name)
        elif event_type == "tool_end":
            tool_id = str(event.get("id") or "")
            name = str(event.get("name") or "")
            summary = str(event.get("summary") or "").strip()
            entry = self._tools.get(tool_id)
            if entry is not None:
                message_id, stored_name = entry
                name = name or stored_name
            else:
                message_id = None
            icon = "✅" if bool(event.get("ok", True)) else "❌"
            line = f"{icon} {name or 'tool'}" + (f" · {summary}" if summary else "")
            if message_id:
                self._edit(message_id, line)
            else:
                self._send(line)
        elif event_type == "status":
            state = str(event.get("state") or "").strip().lower()
            self._status_sync(state)
        elif event_type == "error":
            message = str(event.get("message") or "error del agente")
            self._send(f"⚠️ {_escape_html(message)}", parse_mode="HTML")
        elif event_type == "note":
            text = str(event.get("text") or "")
            self._send(_escape_html(text), parse_mode="HTML")
        elif event_type == "command_result":
            self._command_result(event)
        elif event_type == "media_out":
            self._media_out(event)
        elif event_type == "bye":
            # El cierre real lo hace tunnel_close; bye solo se registra.
            log.info("el agente cerró el túnel: %s", event.get("reason") or "bye")
        else:
            self._send(f"ℹ️ Evento `{_escape_html(event_type)}`", parse_mode="HTML")

    def _status_sync(self, state: str) -> None:
        if not state or state == self._status_state:
            return
        labels = {
            "busy": "⏳ Trabajando…",
            "idle": "💤 Esperando tu instrucción",
            "error": "⚠️ Error",
        }
        text = labels.get(state)
        if text is None:
            return
        self._status_state = state
        if self._status_id is None:
            self._status_id = self._send(text)
        else:
            self._edit(self._status_id, text)

    def _command_result(self, event: Mapping[str, Any]) -> None:
        """Edita el mensaje del comando con el resultado del plugin."""
        command_id = str(event.get("id") or "")
        ok = bool(event.get("ok", True))
        icon = "✅" if ok else "⚠️"
        text = str(event.get("text") or "").strip()
        if not text:
            text = "comando ejecutado" if ok else "el comando falló"
        text = _truncate(text, TUNNEL_COMMAND_MAX_CHARS)
        chunks = _split_text(f"{icon} {text}", MAX_MESSAGE_LEN)
        entry = self._commands.pop(command_id, None) if command_id else None
        message_id = int(entry.get("message_id") or 0) if entry else 0
        if message_id:
            self._edit(message_id, chunks[0])
            for chunk in chunks[1:]:
                self._send(chunk)
            return
        for chunk in chunks:
            self._send(chunk)

    def _media_out(self, event: Mapping[str, Any]) -> None:
        """Envía a Telegram un archivo producido por el agente."""
        path = str(event.get("path") or "").strip()
        kind = _MEDIA_KIND_ALIASES.get(
            str(event.get("kind") or "document").strip().lower(), "document"
        )
        caption = str(event.get("caption") or "").strip() or None
        filename = str(event.get("name") or "").strip() or None
        if not path:
            self._send("⚠️ El agente intentó enviar un adjunto sin ruta.")
            return
        file_path = Path(path)
        try:
            size = file_path.stat().st_size
        except OSError:
            self._send(
                f"⚠️ No encontré el adjunto del agente: "
                f"{_escape_html(file_path.name)}",
                parse_mode="HTML",
            )
            return
        if size > int(TUNNEL_MEDIA_SEND_MAX_MB) * 1024 * 1024:
            self._send(
                f"⚠️ El adjunto {_escape_html(file_path.name)} supera "
                f"{TUNNEL_MEDIA_SEND_MAX_MB} MB y no se envía.",
                parse_mode="HTML",
            )
            return
        try:
            self.api.send_media(
                self.chat_id,
                kind,
                file_path,
                caption=caption,
                filename=filename,
            )
        except errors.TgcError as exc:
            self._send(
                f"⚠️ No pude enviar {_escape_html(file_path.name)}: "
                f"{_escape_html(crypto.redact(str(exc)))}",
                parse_mode="HTML",
            )
            return
        self._mirrored += 1

    # -- assistant streaming ------------------------------------------------
    def _assistant_body(self, text: str) -> str:
        truncated = _truncate(text, self.max_chars)
        if truncated.strip():
            return "🤖 " + _markdown_to_html(truncated)
        return "🤖 …"

    def _assistant_sync(
        self, assistant_id: str, state: _AssistantMirror, *, final: bool
    ) -> None:
        body = self._assistant_body(state.text)
        chunks = _split_text(body, MAX_MESSAGE_LEN)
        now_ts = time.monotonic()
        force = final or now_ts - state.last_edit >= self.edit_interval
        if not force:
            state.dirty = True
            return
        created_new = not state.message_ids
        # Crear mensajes que falten para los nuevos fragmentos.
        while len(state.message_ids) < len(chunks):
            index = len(state.message_ids)
            message_id = self._send(chunks[index], parse_mode="HTML")
            if message_id is None:
                state.dirty = True
                return
            state.message_ids.append(message_id)
            state.sent_chunks.append(chunks[index])
        changed = False
        for index, chunk in enumerate(chunks):
            if index < len(state.sent_chunks) and state.sent_chunks[index] == chunk:
                continue
            if self._edit(state.message_ids[index], chunk, parse_mode="HTML"):
                state.sent_chunks[index] = chunk
                changed = True
        state.dirty = False
        state.last_edit = now_ts
        if final and created_new and len(chunks) == 1 and state.message_ids:
            # Un turno que llega entero en el assistant_end se publica como
            # mensaje nuevo; dejamos tambien una edicion del mismo id para que
            # consumidores que esperan el stream editado lo vean (en Telegram
            # real es un no-op "not modified" que se ignora).
            if self._edit(state.message_ids[0], chunks[0], parse_mode="HTML"):
                state.sent_chunks[0] = chunks[0]
        if changed:
            log.debug("espejo del asistente %s actualizado", assistant_id)

    def flush_pending(self) -> int:
        """Fuerza las ediciones throttled pendientes (lo llama el daemon)."""
        edited = 0
        with self._lock:
            for assistant_id, state in self._assistants.items():
                if not state.dirty:
                    continue
                if time.monotonic() - state.last_edit < self.edit_interval:
                    continue
                before = self._mirrored
                self._assistant_sync(assistant_id, state, final=state.finalized)
                edited += self._mirrored - before
        return edited

    def flush_final(self) -> int:
        """Fuerza la edicion final de todos los streams pendientes."""
        edited = 0
        with self._lock:
            for assistant_id, state in self._assistants.items():
                if state.finalized:
                    before = self._mirrored
                    self._assistant_sync(assistant_id, state, final=True)
                    edited += self._mirrored - before
        return edited


# ---------------------------------------------------------------------------
# Bridge stdio <-> daemon
# ---------------------------------------------------------------------------
class TunnelBridge:
    """Proceso ``tgc tunnel bridge``: habla NDJSON con el plugin y el daemon."""

    def __init__(
        self,
        *,
        agent: str,
        session: str,
        title: str | None = None,
        cwd: str | None = None,
        paths: config.Paths | None = None,
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
        stderr: TextIO | None = None,
    ) -> None:
        self.agent = str(agent or "").strip()
        self.session = str(session or "").strip()
        self.title = (str(title).strip() if title else "") or None
        self.cwd = (str(cwd).strip() if cwd else "") or None
        if not self.agent or not self.session:
            raise errors.UsageError("el bridge necesita --agent y --session")
        self.paths = paths or config.Paths()
        self.stdin = stdin or sys.stdin
        self.stdout = stdout or sys.stdout
        self.stderr = stderr or sys.stderr
        self.registry = TunnelRegistry(self.paths)
        self.client: transport.Client | None = None
        self.tunnel_id: str | None = None
        self.chat_id: int | None = None
        self.control: TunnelControlServer | None = None
        self.renderer: TunnelRenderer | None = None  # reservado para futuro
        self._stop = threading.Event()
        self._cleanup_lock = threading.Lock()
        self._cleaned = False
        self._write_lock = threading.Lock()
        self._input_thread: threading.Thread | None = None
        self._stdin_thread: threading.Thread | None = None
        self._reason: str | None = None
        self._detach_requested = False
        self._plugin_commands = False
        self._plugin_media = False
        self._log_handler: logging.Handler | None = None
        self._started_at = now()

    # -- salida NDJSON ------------------------------------------------------
    def emit(self, message: Mapping[str, Any]) -> None:
        data = _short_json(message)
        with self._write_lock:
            try:
                self.stdout.write(data.decode("utf-8"))
                self.stdout.flush()
            except (OSError, ValueError):
                self._stop.set()

    def _log(self, level: int, message: str, *args: Any) -> None:
        log.log(level, message, *args)

    def _configure_logging(self) -> None:
        logger = logging.getLogger("telegram_cli.tunnel")
        logger.setLevel(logging.INFO)
        logger.propagate = False
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            try:
                handler.close()
            except Exception:  # pragma: no cover
                pass
        try:
            config.mkdir_private(self.paths.logs_dir)
            handler = logging.FileHandler(
                tunnel_log_path(self.paths, self.agent, self.session),
                encoding="utf-8",
            )
        except OSError:  # pragma: no cover - sin permisos de log
            handler = logging.NullHandler()
        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s %(levelname)-7s %(name)s: %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )
        logger.addHandler(handler)
        self._log_handler = handler

    # -- ciclo de vida ------------------------------------------------------
    def request_stop(self, reason: str, *, detach: bool = False) -> None:
        with self._cleanup_lock:
            if self._reason is None:
                self._reason = str(reason or "cerrado")
            if detach:
                self._detach_requested = True
        self._stop.set()

    def _call_with_retry(
        self,
        op: str,
        params: Mapping[str, Any],
        *,
        timeout: float,
        what: str,
        attempts: int = 3,
    ) -> dict[str, Any]:
        """Llama al daemon reintentando timeouts transitorios.

        Un ``tunnel_event`` o ``tunnel_input`` que expira una sola vez (daemon
        ocupado, API de Telegram lenta) no debe cerrar el túnel: se reintenta
        con backoff y solo se rinde si el fallo persiste.
        """
        delay = 0.5
        last: transport.TransportError | None = None
        for attempt in range(1, max(1, int(attempts)) + 1):
            try:
                return self.client.call(op, dict(params), timeout=timeout)
            except transport.TransportError as exc:
                last = exc
                message = str(exc).lower()
                transient = any(
                    token in message
                    for token in ("timeout", "timed out", "temporal", "connection refused")
                )
                if not transient or attempt >= attempts:
                    raise
                self._log(
                    logging.WARNING,
                    "%s falló (%s); reintento %d/%d",
                    what,
                    crypto.redact(str(exc)),
                    attempt,
                    attempts,
                )
                time.sleep(delay)
                delay *= 2
        raise last  # pragma: no cover - solo si attempts <= 0

    def run(self) -> int:
        """Bloquea hasta que el tunel se cierra; devuelve el exit code."""
        self._configure_logging()
        self._log(logging.INFO, "bridge %s/%s iniciando (pid=%s)", self.agent, self.session, os.getpid())
        try:
            return self._run()
        except KeyboardInterrupt:
            self.request_stop("interrumpido por el usuario", detach=True)
        except errors.TgcError as exc:
            self.emit({"type": "error", "message": exc.message})
            self.request_stop(exc.message)
            return _bridge_exit_code(exc)
        except Exception as exc:  # pragma: no cover - defensivo
            log.exception("error inesperado del bridge")
            self.emit({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
            self.request_stop("error interno del bridge")
            return EXIT_ERROR
        finally:
            self._cleanup()
            self._close_logging()
        return 0

    def _run(self) -> int:
        # 1) Abrir el tunel en el daemon (lo auto-arranca si hace falta).
        try:
            self.client = transport.Client(self.paths, auto_start=True)
            opened = self.client.call(
                Op.TUNNEL_OPEN,
                {
                    "agent": self.agent,
                    "session": self.session,
                    "title": self.title,
                    "cwd": self.cwd,
                    "meta": {
                        "bridge_pid": os.getpid(),
                        "version": VERSION,
                        "started_at": self._started_at,
                    },
                    "capabilities": ["commands", "media"],
                },
                timeout=40.0,
            )
        except errors.TgcError as exc:
            self.emit({"type": "error", "message": exc.message})
            return _bridge_exit_code(exc)
        except Exception as exc:  # pragma: no cover - defensivo
            self.emit({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
            return EXIT_DAEMON
        self.tunnel_id = str(opened.get("tunnel_id") or "")
        try:
            self.chat_id = int(opened.get("chat_id") or 0)
        except (TypeError, ValueError):
            self.chat_id = 0
        if not self.tunnel_id:
            self.emit({"type": "error", "message": "el daemon no devolvió tunnel_id"})
            return EXIT_DAEMON
        limits = opened.get("limits") if isinstance(opened.get("limits"), Mapping) else {}
        # 2) Servidor de control local + registro para `tgc tunnel attach`.
        control_secret = crypto.random_secret(32)
        control = TunnelControlServer(
            secret=control_secret,
            tunnel_id=self.tunnel_id,
            agent=self.agent,
            session=self.session,
            on_message=self._on_control_message,
        )
        try:
            control_port = control.start()
            self.control = control
        except OSError as exc:
            self.emit({"type": "error", "message": f"no se pudo abrir el control local: {exc}"})
            self._close_tunnel_locally("error de control")
            return EXIT_ERROR
        try:
            self.registry.create(
                {
                    "tunnel_id": self.tunnel_id,
                    "agent": self.agent,
                    "session": self.session,
                    "pid": os.getpid(),
                    "control_port": control_port,
                    "control_secret": control_secret,
                    "started_at": self._started_at,
                    "title": self.title or "",
                    "cwd": self.cwd,
                    "chat_id": self.chat_id,
                }
            )
        except errors.TgcError as exc:  # pragma: no cover - registro best effort
            log.warning("no se pudo registrar el túnel localmente: %s", exc)
        self.emit(
            {
                "type": "ready",
                "tunnel_id": self.tunnel_id,
                "chat_id": self.chat_id,
                "agent": self.agent,
                "session": self.session,
                "title": self.title,
                "cwd": self.cwd,
                "control_port": control_port,
                "limits": dict(limits),
                "capabilities": ["commands", "media"],
            }
        )
        self._install_signal_handlers()
        # 3) Hilos: stdin (agente -> daemon) y long-poll de input (owner -> agente).
        self._stdin_thread = threading.Thread(
            target=self._stdin_loop, name="tunnel-stdin", daemon=True
        )
        self._stdin_thread.start()
        self._input_thread = threading.Thread(
            target=self._input_loop, name="tunnel-input", daemon=True
        )
        self._input_thread.start()
        # 4) Esperar cierre.
        while not self._stop.wait(0.2):
            if self.control is not None and self.control.closed:
                self.request_stop("control local cerrado")
        return 0

    def _install_signal_handlers(self) -> None:
        for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
            number = getattr(signal, name, None)
            if number is None:
                continue
            try:
                signal.signal(number, lambda signum, frame: self.request_stop(f"señal {signum}"))
            except (ValueError, OSError, RuntimeError):  # pragma: no cover - sin consola
                pass

    # -- stdin: eventos del agente -> daemon ---------------------------------
    def _stdin_loop(self) -> None:
        while not self._stop.is_set():
            try:
                line = self.stdin.readline()
            except (OSError, ValueError):
                self.request_stop("stdin del bridge cerrado")
                return
            if not line:
                self.request_stop("stdin cerrado (agente finalizado)")
                return
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                self._log(logging.WARNING, "línea NDJSON inválida en stdin: %.120s", line)
                continue
            if not isinstance(event, dict):
                continue
            event_type = str(event.get("type") or "").strip().lower()
            if event_type == "hello":
                title = str(event.get("title") or "").strip()
                cwd = str(event.get("cwd") or "").strip()
                if title:
                    self.title = title
                if cwd:
                    self.cwd = cwd
                capabilities = event.get("capabilities")
                if isinstance(capabilities, Mapping):
                    self._plugin_commands = bool(capabilities.get("commands"))
                    self._plugin_media = bool(capabilities.get("media"))
                self.control and self.control.broadcast(
                    {"type": "event", "data": event}
                )
                continue
            if event_type == "bye":
                reason = str(event.get("reason") or "bye del agente")
                self._detach_requested = True
                self.request_stop(reason, detach=True)
                return
            # Reenvio al daemon (el espejo real lo hace el daemon).
            self.control and self.control.broadcast({"type": "event", "data": event})
            if self.client is None or self.tunnel_id is None:
                continue
            try:
                result = self._call_with_retry(
                    Op.TUNNEL_EVENT,
                    {"tunnel_id": self.tunnel_id, "event": event},
                    timeout=30.0,
                    what="tunnel_event",
                )
            except transport.RemoteError as exc:
                message = str(getattr(exc, "message", "") or exc)
                if "desconocido" in message.lower() or "no existe" in message.lower():
                    self.request_stop(message)
                    return
                self._log(logging.WARNING, "tunnel_event falló: %s", crypto.redact(message))
                continue
            except transport.TransportError as exc:
                self.request_stop(f"daemon no disponible: {exc}")
                return
            if isinstance(result, Mapping) and result.get("ok") is False:
                self._log(logging.WARNING, "evento rechazado: %s", result.get("error"))
        self.request_stop("stdin del bridge cerrado")

    # -- long-poll: owner -> agente -----------------------------------------
    def _input_loop(self) -> None:
        while not self._stop.is_set():
            if self.client is None or self.tunnel_id is None:
                return
            try:
                result = self._call_with_retry(
                    Op.TUNNEL_INPUT,
                    {"tunnel_id": self.tunnel_id, "timeout": TUNNEL_INPUT_TIMEOUT},
                    timeout=TUNNEL_INPUT_TIMEOUT + 10.0,
                    what="tunnel_input",
                )
            except transport.RemoteError as exc:
                self.request_stop(str(getattr(exc, "message", "") or exc))
                return
            except transport.TransportError as exc:
                self.request_stop(f"daemon no disponible: {exc}")
                return
            if not isinstance(result, Mapping):
                continue
            items = result.get("items")
            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, Mapping):
                        continue
                    kind = str(item.get("kind") or "text").strip().lower()
                    if kind == "command":
                        line = str(item.get("line") or "").strip()
                        if not line:
                            continue
                        self._emit_command(
                            str(item.get("id") or new_rid(6)), line
                        )
                        continue
                    if kind == "media":
                        self._emit_media(item)
                        continue
                    text = str(item.get("text") or "").strip()
                    if not text:
                        continue
                    prompt = {"type": "prompt", "id": new_rid(6), "text": text}
                    self.emit(prompt)
                    self.control and self.control.broadcast(prompt)
                    self._log(logging.INFO, "prompt del owner -> agente (%.80s)", text)
            if result.get("cancel"):
                cancel = {"type": "cancel", "id": new_rid(4)}
                self.emit(cancel)
                self.control and self.control.broadcast(cancel)
            if result.get("closed"):
                reason = str(result.get("reason") or "túnel cerrado por el daemon")
                lowered = reason.lower()
                # Solo los cierres pedidos por el humano (o un apagado ordenado
                # del daemon) llevan `detach`; los reinicios/timeouts/caídas se
                # notifican como `closed` para que el plugin decida auto-reabrir.
                user_close = any(
                    token in lowered
                    for token in ("detach", "tgc tunnel stop", "apagando")
                )
                self.request_stop(reason, detach=user_close)
                return
        return

    # -- comandos del harness ------------------------------------------------
    def _notify_daemon(self, event: Mapping[str, Any]) -> None:
        """Manda un evento al daemon (y a attach) sin pasar por el plugin."""
        payload = dict(event)
        self.control and self.control.broadcast({"type": "event", "data": payload})
        if self.client is None or self.tunnel_id is None:
            return
        try:
            self.client.call(
                Op.TUNNEL_EVENT,
                {"tunnel_id": self.tunnel_id, "event": payload},
                timeout=30.0,
            )
        except (transport.RemoteError, transport.TransportError) as exc:
            self._log(
                logging.WARNING,
                "tunnel_event falló: %s",
                crypto.redact(str(getattr(exc, "message", "") or exc)),
            )

    def _emit_command(self, command_id: str, line: str) -> None:
        """Reenvía un comando al plugin o avisa si el plugin es antiguo."""
        if not self._plugin_commands:
            self._notify_daemon(
                {
                    "type": "command_result",
                    "id": command_id,
                    "ok": False,
                    "text": (
                        "El plugin del túnel no soporta comandos del harness "
                        "(versión antigua); actualizalo con "
                        "`tgc plug-install tunnel-dsh --force` y reiniciá el agente."
                    ),
                }
            )
            self._log(
                logging.WARNING,
                "comando rechazado: el plugin no anuncia la capability `commands`",
            )
            return
        command = {"type": "command", "id": command_id, "line": line}
        self.emit(command)
        self.control and self.control.broadcast(command)
        self._log(logging.INFO, "comando del owner -> agente (%.80s)", line)

    def _emit_media(self, item: Mapping[str, Any]) -> None:
        """Entrega al plugin los adjuntos ya descargados por el daemon."""
        files = [
            dict(entry)
            for entry in (item.get("files") or [])
            if isinstance(entry, Mapping) and str(entry.get("path") or "").strip()
        ]
        if not files:
            return
        if not self._plugin_media:
            self._notify_daemon(
                {
                    "type": "note",
                    "text": (
                        "⚠️ El plugin del túnel no soporta adjuntos (versión "
                        "antigua); actualizalo y reiniciá el agente."
                    ),
                }
            )
            self._log(
                logging.WARNING,
                "adjunto rechazado: el plugin no anuncia la capability `media`",
            )
            return
        message = {
            "type": "media",
            "id": str(item.get("id") or new_rid(6)),
            "files": files,
            "caption": str(item.get("caption") or ""),
        }
        self.emit(message)
        self.control and self.control.broadcast(message)
        self._log(
            logging.INFO,
            "adjunto del owner -> agente (%d archivo(s), %.0f KB)",
            len(files),
            sum(int(entry.get("size") or 0) for entry in files) / 1024.0,
        )

    # -- control local (tgc tunnel attach) ----------------------------------
    def _on_control_message(self, message: Mapping[str, Any]) -> None:
        kind = str(message.get("type") or "").strip().lower()
        if kind == "prompt":
            text = str(message.get("text") or "").strip()
            if text:
                prompt = {"type": "prompt", "id": new_rid(6), "text": text}
                self.emit(prompt)
                self.control and self.control.broadcast(prompt)
        elif kind == "command":
            line = str(message.get("line") or "").strip()
            if line:
                self._emit_command(new_rid(6), line)
        elif kind == "cancel":
            cancel = {"type": "cancel", "id": new_rid(4)}
            self.emit(cancel)
            self.control and self.control.broadcast(cancel)
        elif kind == "detach":
            self.request_stop(
                str(message.get("reason") or "detach solicitado por attach"),
                detach=True,
            )

    # -- cierre -------------------------------------------------------------
    def _close_tunnel_locally(self, reason: str) -> None:
        if self.client is not None and self.tunnel_id:
            try:
                self.client.call(
                    Op.TUNNEL_CLOSE,
                    {"tunnel_id": self.tunnel_id, "reason": reason},
                    timeout=10.0,
                )
            except errors.TgcError:
                pass

    def _cleanup(self) -> None:
        with self._cleanup_lock:
            if self._cleaned:
                return
            self._cleaned = True
            self._stop.set()
            reason = self._reason or "bridge finalizado"
        # Avisar a los plugins antes de cerrar el control.
        if self._detach_requested:
            self.emit({"type": "detach", "reason": reason})
        self.control and self.control.broadcast({"type": "closed", "reason": reason})
        self._close_tunnel_locally(reason)
        if self.tunnel_id:
            self.registry.remove(self.tunnel_id)
        if self.control is not None:
            self.control.stop()
            self.control = None
        if self.client is not None:
            try:
                self.client.close()
            except Exception:  # pragma: no cover
                pass
            self.client = None
        self.emit({"type": "closed", "reason": reason})
        self._log(logging.INFO, "bridge %s/%s cerrado: %s", self.agent, self.session, reason)

    def _close_logging(self) -> None:
        if self._log_handler is not None:
            try:
                self._log_handler.close()
            except Exception:  # pragma: no cover
                pass
            self._log_handler = None


def run_bridge(
    *,
    agent: str,
    session: str,
    title: str | None = None,
    cwd: str | None = None,
    paths: config.Paths | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Entrada usada por ``tgc tunnel bridge``; bloquea y devuelve exit code."""
    try:
        bridge = TunnelBridge(
            agent=agent,
            session=session,
            title=title,
            cwd=cwd,
            paths=paths,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
        )
    except errors.TgcError as exc:
        try:
            stream = stdout or sys.stdout
            stream.write(json.dumps({"type": "error", "message": exc.message}, ensure_ascii=False) + "\n")
            stream.flush()
        except (OSError, ValueError):  # pragma: no cover
            pass
        return int(exc.exit_code)
    return bridge.run()
