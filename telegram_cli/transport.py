"""IPC local del daemon: NDJSON sobre TCP loopback + arranque/parada detached.

Diseno (fijado por ``docs/INTERFACES.md`` seccion 4):

* El daemon escucha en ``127.0.0.1`` con puerto efimero y publica
  ``runtime/daemon.json`` (``{pid, host, port, secret, started_at, version}``)
  de forma atomica. El ``secret`` es de 32 bytes de entropia.
* Cada conexion se autentica con la **primera linea** ``{"auth": secret}``; el
  servidor cierra tras 3 intentos fallidos o una linea malformada.
* Peticion: ``{"id", "op", "params"}``. Respuestas: ``{"id", "event", "data"}``
  con ``done``/``error`` como eventos finales. ``subscribe`` mantiene la
  conexion abierta y recibe ``update`` (con heartbeats ``ping`` cada 20 s).
* Una conexion = un hilo (``ThreadingTCPServer``) con un hilo escritor propio,
  asi ``conn.push`` es thread-safe y no se mezcla con los eventos del handler.
* ``spawn_daemon`` arranca un proceso detached (Windows:
  ``DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP``; POSIX: ``start_new_session``)
  con stdout/stderr a ``logs/daemon.log`` y espera a que responda ``ping``.
* ``daemon_info``/``is_alive`` detectan el ``daemon.json`` huerfano (pid muerto)
  y lo limpian.

Sin I/O al importarse.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

from . import config, crypto, errors
from .protocol import (
    EXIT_CODES,
    EXIT_DAEMON,
    EXIT_ERROR,
    EXIT_TIMEOUT,
    EXIT_USAGE,
    IPC_MAX_LINE,
    VERSION,
    Op,
    new_rid,
)

__all__ = [
    "DaemonInfo",
    "TransportError",
    "DaemonNotRunning",
    "RemoteError",
    "AuthError",
    "Connection",
    "Client",
    "Subscription",
    "IPCServer",
    "daemon_info",
    "is_alive",
    "spawn_daemon",
    "stop_daemon",
    "clear_daemon_info",
    "write_daemon_info",
]

log = logging.getLogger(__name__)

HEARTBEAT_INTERVAL = 20.0
AUTH_MAX_FAILURES = 3
AUTH_TIMEOUT = 10.0
CONNECT_TIMEOUT = 5.0
RECV_CHUNK = 65536


# ---------------------------------------------------------------------------
# Errores de transporte
# ---------------------------------------------------------------------------
class TransportError(errors.TgcError):
    """Fallo generico del canal IPC."""

    default_exit_code = EXIT_DAEMON


class DaemonNotRunning(TransportError):
    """No hay daemon escuchando (y ``auto_start`` esta desactivado)."""


class AuthError(TransportError):
    """El daemon rechazo/cerro la conexion por autenticacion IPC invalida."""


class RemoteError(TransportError):
    """Error reportado por el daemon dentro de un evento ``error``."""

    def __init__(
        self,
        message: str = "",
        code: int | None = None,
        *,
        remote_event: str | None = None,
    ) -> None:
        self.remote_event = remote_event
        resolved = EXIT_DAEMON
        if isinstance(code, int) and code in EXIT_CODES:
            resolved = code
        self.code = code if isinstance(code, int) else resolved
        super().__init__(str(message or "error remoto del daemon"), exit_code=resolved)


# ---------------------------------------------------------------------------
# DaemonInfo
# ---------------------------------------------------------------------------
@dataclass
class DaemonInfo:
    """Contenido de ``runtime/daemon.json``."""

    pid: int = 0
    host: str = "127.0.0.1"
    port: int = 0
    secret: str = ""
    started_at: float = 0.0
    version: str = VERSION

    @property
    def address(self) -> tuple[str, int]:
        return (self.host or "127.0.0.1", int(self.port))

    def to_dict(self) -> dict[str, Any]:
        return {
            "pid": int(self.pid),
            "host": str(self.host or "127.0.0.1"),
            "port": int(self.port),
            "secret": str(self.secret),
            "started_at": float(self.started_at),
            "version": str(self.version),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "DaemonInfo | None":
        if not isinstance(data, Mapping):
            return None
        try:
            info = cls(
                pid=int(data.get("pid") or 0),
                host=str(data.get("host") or "127.0.0.1"),
                port=int(data.get("port") or 0),
                secret=str(data.get("secret") or ""),
                started_at=float(data.get("started_at") or 0.0),
                version=str(data.get("version") or VERSION),
            )
        except (TypeError, ValueError):
            return None
        if info.pid <= 0 or not info.port or not info.secret:
            return None
        return info

    def __repr__(self) -> str:  # pragma: no cover - nunca incluye el secret
        return f"DaemonInfo(pid={self.pid}, host={self.host!r}, port={self.port})"


# ---------------------------------------------------------------------------
# Lectura de lineas sin romper el socket ante timeouts
# ---------------------------------------------------------------------------
class _LineReader:
    """Lee lineas NDJSON de un socket conservando buffer entre timeouts.

    ``socket.makefile`` deja el file object inservible tras un timeout; aca
    bufferizamos a mano para poder reutilizar la conexion (``Subscription.get``
    con timeout repetido).
    """

    def __init__(self, sock: socket.socket, *, max_line: int = IPC_MAX_LINE) -> None:
        self._sock = sock
        self._buffer = bytearray()
        self.max_line = int(max_line)

    def readline(self, timeout: float | None = None) -> bytes | None:
        """Devuelve la linea sin ``\\n`` o ``None`` si el par cerró la conexion."""
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        while True:
            index = self._buffer.find(b"\n")
            if index >= 0:
                line = bytes(self._buffer[:index])
                del self._buffer[: index + 1]
                return line
            if len(self._buffer) > self.max_line:
                raise TransportError("línea IPC demasiado grande")
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise socket.timeout("timeout de lectura IPC")
                self._sock.settimeout(remaining)
            else:
                self._sock.settimeout(None)
            try:
                chunk = self._sock.recv(RECV_CHUNK)
            except (BlockingIOError, InterruptedError):
                continue
            if not chunk:
                return None
            self._buffer.extend(chunk)

    def close(self) -> None:  # pragma: no cover - simetria
        self._buffer.clear()


# ---------------------------------------------------------------------------
# Helpers de wire
# ---------------------------------------------------------------------------
def _encode_line(message: Mapping[str, Any]) -> bytes:
    return (
        json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n"
    ).encode("utf-8")


def _send_message(sock: socket.socket, message: Mapping[str, Any]) -> None:
    sock.sendall(_encode_line(message))


def _decode_message(raw: bytes, *, where: str) -> dict[str, Any]:
    if len(raw) > IPC_MAX_LINE:
        raise TransportError(f"línea IPC demasiado grande ({where})")
    try:
        message = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise TransportError(f"mensaje IPC inválido ({where})") from None
    if not isinstance(message, dict):
        raise TransportError(f"mensaje IPC inválido ({where})")
    return message


def _remote_error(data: Any, *, event: str = "error") -> RemoteError:
    payload = data if isinstance(data, dict) else {}
    code = payload.get("code")
    message = payload.get("message") or payload.get("error") or "error remoto del daemon"
    return RemoteError(
        str(message),
        code if isinstance(code, int) else None,
        remote_event=event,
    )


def _close_socket(sock: socket.socket | None) -> None:
    if sock is None:
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


# ---------------------------------------------------------------------------
# runtime/daemon.json
# ---------------------------------------------------------------------------
def write_daemon_info(paths: config.Paths, info: DaemonInfo) -> None:
    """Publica ``runtime/daemon.json`` de forma atomica (``secret`` no loguea)."""
    paths.ensure()
    config.atomic_write_json(paths.daemon_info_file, info.to_dict(), mode=0o600)


def _read_daemon_info(paths: config.Paths) -> DaemonInfo | None:
    raw = config.read_json(paths.daemon_info_file, default=None)
    return DaemonInfo.from_dict(raw)


def clear_daemon_info(
    paths: config.Paths,
    *,
    pid: int | None = None,
    secret: str | None = None,
) -> bool:
    """Borra ``daemon.json`` solo si corresponde a ``pid``/``secret``."""
    raw = config.read_json(paths.daemon_info_file, default=None)
    if not isinstance(raw, dict):
        return False
    try:
        current_pid = int(raw.get("pid") or 0)
    except (TypeError, ValueError):
        current_pid = 0
    if pid is not None and current_pid != int(pid):
        return False
    if secret is not None and str(raw.get("secret") or "") != str(secret):
        return False
    try:
        paths.daemon_info_file.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:  # pragma: no cover
        log.debug("no se pudo borrar daemon.json: %s", exc)
        return False


def daemon_info(paths: config.Paths) -> DaemonInfo | None:
    """Informacion del daemon vivo; limpia el ``daemon.json`` huerfano."""
    info = _read_daemon_info(paths)
    if info is None:
        return None
    if not config.pid_alive(info.pid):
        log.debug("daemon.json huerfano (pid %s muerto); se limpia", info.pid)
        clear_daemon_info(paths, pid=info.pid, secret=info.secret)
        return None
    return info


def _ping(info: DaemonInfo, *, timeout: float = 1.5) -> dict[str, Any]:
    """Ping crudo (sin ``Client``) para no recursar en ``auto_start``."""
    sock: socket.socket | None = None
    try:
        sock = socket.create_connection(info.address, timeout=min(2.0, max(0.2, timeout)))
        reader = _LineReader(sock)
        _send_message(sock, {"auth": info.secret})
        request_id = new_rid()
        _send_message(sock, {"id": request_id, "op": Op.PING, "params": {}})
        deadline = time.monotonic() + max(0.2, timeout)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TransportError("timeout esperando ping del daemon")
            raw = reader.readline(remaining)
            if raw is None:
                raise TransportError("el daemon cerró la conexión de ping")
            message = _decode_message(raw, where="ping")
            event = str(message.get("event") or "")
            if event == "error":
                raise _remote_error(message.get("data"), event=event)
            if event == "done":
                data = message.get("data")
                return data if isinstance(data, dict) else {}
    except socket.timeout as exc:
        raise TransportError("timeout esperando ping del daemon") from exc
    except OSError as exc:
        raise TransportError(f"no se pudo conectar con el daemon: {exc}") from exc
    finally:
        _close_socket(sock)


def is_alive(paths: config.Paths) -> bool:
    """``True`` si hay daemon y responde ``ping``."""
    info = daemon_info(paths)
    if info is None:
        return False
    try:
        _ping(info)
        return True
    except TransportError:
        if not config.pid_alive(info.pid):
            clear_daemon_info(paths, pid=info.pid, secret=info.secret)
        return False


# ---------------------------------------------------------------------------
# Cliente
# ---------------------------------------------------------------------------
class Client:
    """Cliente IPC sincrono de alto nivel."""

    def __init__(self, paths: config.Paths, *, auto_start: bool = True) -> None:
        self.paths = paths
        self.auto_start = bool(auto_start)
        self._closed = False
        self._lock = threading.RLock()
        self._subscriptions: list[Subscription] = []

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return f"Client(paths={self.paths.root!r}, auto_start={self.auto_start})"

    # -- introspeccion ------------------------------------------------------
    @property
    def info(self) -> DaemonInfo | None:
        return daemon_info(self.paths)

    @property
    def closed(self) -> bool:
        return self._closed

    # -- ciclo de vida ------------------------------------------------------
    def close(self) -> None:
        with self._lock:
            self._closed = True
            subscriptions, self._subscriptions = self._subscriptions, []
        for subscription in subscriptions:
            subscription.close()

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:  # noqa: ANN001 - protocolo
        self.close()
        return False

    # -- conexion -----------------------------------------------------------
    def _open(self) -> tuple[socket.socket, _LineReader, DaemonInfo]:
        info = daemon_info(self.paths)
        if info is None:
            if not self.auto_start:
                raise DaemonNotRunning(
                    "el daemon no está corriendo",
                    hint="arrancalo con `tgc serve` o quitá `--no-daemon`",
                )
            info = spawn_daemon(self.paths)
        try:
            sock = socket.create_connection(info.address, timeout=CONNECT_TIMEOUT)
        except OSError as first_error:
            if not self.auto_start:
                raise DaemonNotRunning(
                    f"el daemon no responde en {info.host}:{info.port}"
                ) from first_error
            info = spawn_daemon(self.paths)
            try:
                sock = socket.create_connection(info.address, timeout=CONNECT_TIMEOUT)
            except OSError as exc:
                raise DaemonNotRunning(
                    f"el daemon no responde en {info.host}:{info.port}: {exc}"
                ) from exc
        sock.settimeout(None)
        reader = _LineReader(sock)
        try:
            _send_message(sock, {"auth": info.secret})
        except OSError as exc:
            _close_socket(sock)
            raise TransportError("no se pudo autenticar con el daemon") from exc
        return sock, reader, info

    def _start_stream(
        self, op: str, params: Mapping[str, Any] | None
    ) -> tuple[socket.socket, _LineReader, str]:
        if self._closed:
            raise TransportError("el cliente IPC ya está cerrado")
        sock, reader, info = self._open()
        request_id = new_rid()
        try:
            _send_message(
                sock,
                {"id": request_id, "op": str(op), "params": dict(params or {})},
            )
        except OSError as exc:
            _close_socket(sock)
            raise TransportError("no se pudo enviar la petición al daemon") from exc
        return sock, reader, request_id

    # -- operaciones --------------------------------------------------------
    def call(
        self,
        op: str,
        params: dict | None = None,
        *,
        timeout: float = 30.0,
    ) -> dict:
        """Ejecuta ``op`` y devuelve el ``data`` del evento ``done``."""
        timeout = max(0.1, float(timeout))
        attempts = 2 if self.auto_start else 1
        last_error: TransportError | None = None
        for attempt in range(attempts):
            sock: socket.socket | None = None
            try:
                sock, reader, request_id = self._start_stream(op, params)
                deadline = time.monotonic() + timeout
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TransportError(
                            f"timeout esperando respuesta del daemon ({op})",
                            exit_code=EXIT_TIMEOUT,
                        )
                    raw = reader.readline(remaining)
                    if raw is None:
                        raise AuthError(
                            "el daemon cerró la conexión (¿secreto IPC vencido?)"
                        )
                    message = _decode_message(raw, where=op)
                    if message.get("id") not in (None, request_id):
                        continue
                    event = str(message.get("event") or "")
                    data = message.get("data")
                    if event == "error":
                        raise _remote_error(data, event=event)
                    if event == "done":
                        return data if isinstance(data, dict) else {}
            except socket.timeout as exc:
                raise TransportError(
                    f"timeout esperando respuesta del daemon ({op})",
                    exit_code=EXIT_TIMEOUT,
                ) from exc
            except RemoteError:
                raise
            except (DaemonNotRunning, AuthError) as exc:
                last_error = exc
                if attempt + 1 < attempts:
                    time.sleep(0.05)
                    continue
                raise
            except TransportError as exc:
                raise
            except OSError as exc:
                raise TransportError(f"conexión IPC interrumpida: {exc}") from exc
            finally:
                _close_socket(sock)
        raise last_error or TransportError("no se pudo hablar con el daemon")

    def stream(
        self,
        op: str,
        params: dict | None = None,
        *,
        timeout: float | None = None,
    ) -> Iterator[dict]:
        """Genera los eventos de ``op`` en orden (incluye el ``done`` final)."""
        sock: socket.socket | None = None
        try:
            sock, reader, request_id = self._start_stream(op, params)
            while True:
                raw = reader.readline(timeout)
                if raw is None:
                    raise AuthError("el daemon cerró la conexión durante el stream")
                message = _decode_message(raw, where=op)
                if message.get("id") not in (None, request_id):
                    continue
                event = str(message.get("event") or "")
                data = message.get("data")
                if event == "error":
                    raise _remote_error(data, event=event)
                if not isinstance(data, dict):
                    data = {} if data is None else {"value": data}
                message["data"] = data
                message["event"] = event
                yield message
                if event == "done":
                    return
        except socket.timeout as exc:
            raise TransportError(
                f"timeout esperando eventos del daemon ({op})",
                exit_code=EXIT_TIMEOUT,
            ) from exc
        finally:
            _close_socket(sock)

    def subscribe(
        self,
        *,
        chat_ids: Sequence[int] | None = None,
        timeout: float = 5.0,
    ) -> "Subscription":
        """Abre una conexion dedicada y la deja recibiendo eventos ``update``."""
        sock: socket.socket | None = None
        try:
            sock, reader, request_id = self._start_stream(
                Op.SUBSCRIBE,
                {"chat_ids": [int(chat_id) for chat_id in chat_ids] if chat_ids is not None else None},
            )
            deadline = time.monotonic() + max(0.5, float(timeout))
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TransportError("timeout esperando la confirmación de suscripción")
                raw = reader.readline(remaining)
                if raw is None:
                    raise AuthError("el daemon cerró la conexión al suscribirse")
                message = _decode_message(raw, where="subscribe")
                event = str(message.get("event") or "")
                if event == "error":
                    raise _remote_error(message.get("data"), event=event)
                if event in ("subscribed", "done"):
                    break
            sock.settimeout(None)
            subscription = Subscription(
                sock,
                reader,
                request_id,
                chat_ids=list(chat_ids) if chat_ids is not None else None,
                on_close=self._forget_subscription,
            )
        except socket.timeout as exc:
            _close_socket(sock)
            raise TransportError("timeout esperando la suscripción") from exc
        except BaseException:
            _close_socket(sock)
            raise
        with self._lock:
            self._subscriptions.append(subscription)
        return subscription

    def _forget_subscription(self, subscription: "Subscription") -> None:
        with self._lock:
            try:
                self._subscriptions.remove(subscription)
            except ValueError:
                pass


class Subscription:
    """Vista de una conexion ``subscribe``; ``get`` devuelve eventos ``update``."""

    def __init__(
        self,
        sock: socket.socket,
        reader: _LineReader,
        request_id: str,
        *,
        chat_ids: Sequence[int] | None = None,
        on_close: Callable[["Subscription"], None] | None = None,
    ) -> None:
        self.sock = sock
        self._reader = reader
        self.request_id = request_id
        self.chat_ids = list(chat_ids) if chat_ids is not None else None
        self._on_close = on_close
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def get(self, timeout: float = 60.0) -> dict | None:
        """Siguiente ``update`` (payload de ``data``) o ``None`` si expira."""
        if self._closed:
            return None
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        while True:
            if deadline is None:
                remaining: float | None = None
            else:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
            try:
                raw = self._reader.readline(remaining)
            except socket.timeout:
                return None
            except TransportError:
                self.close()
                raise
            if raw is None:
                self.close()
                raise TransportError("el daemon cerró la suscripción")
            try:
                message = _decode_message(raw, where="subscribe")
            except TransportError:
                self.close()
                raise
            event = str(message.get("event") or "")
            if event == "update":
                data = message.get("data")
                return data if isinstance(data, dict) else {"value": data}
            if event == "ping":
                continue
            if event == "done":
                self.close()
                return None
            if event == "error":
                error = _remote_error(message.get("data"), event=event)
                self.close()
                raise error
            # subscribed / otros eventos informativos: ignorar
            continue

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        _close_socket(self.sock)
        try:
            self._reader.close()
        finally:
            if self._on_close is not None:
                callback, self._on_close = self._on_close, None
                try:
                    callback(self)
                except Exception:  # pragma: no cover - nunca debe romper
                    log.debug("error liberando suscripción", exc_info=True)

    def __enter__(self) -> "Subscription":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:  # noqa: ANN001 - protocolo
        self.close()
        return False

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return f"Subscription(request_id={self.request_id!r}, closed={self._closed})"


# ---------------------------------------------------------------------------
# Servidor IPC
# ---------------------------------------------------------------------------
class Connection:
    """Conexion servidor<->cliente; ``push`` es thread-safe."""

    def __init__(self, server: "IPCServer", sock: socket.socket, address: tuple[str, int]) -> None:
        self._server = server
        self._sock = sock
        self.address = address
        self.authenticated = False
        self._request_id = ""
        self._closed = False
        self._queue: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._send_lock = threading.Lock()
        self._conn_lock = threading.RLock()
        self._subscriptions: set[int] = set()
        self.all_updates = False  # solo ``subscribe`` (set_subscriptions) lo activa
        self.last_sent = time.monotonic()
        self._writer = threading.Thread(
            target=self._writer_loop, name=f"ipc-writer-{address[1]}", daemon=True
        )
        self._writer.start()

    # -- API publica (contrato) --------------------------------------------
    def push(self, event: str, data: dict | None = None) -> None:
        """Encola un evento para esta conexion (thread-safe)."""
        if self._closed:
            return
        self._queue.put(
            {
                "id": self._request_id,
                "event": str(event),
                "data": data if isinstance(data, dict) else {},
            }
        )

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def subscriptions(self) -> set[int]:
        with self._conn_lock:
            return set(self._subscriptions)

    # -- helpers internos ---------------------------------------------------
    def send(self, message: Mapping[str, Any]) -> bool:
        if self._closed:
            return False
        self._queue.put(dict(message))
        return True

    def set_subscriptions(self, chat_ids: Sequence[int] | None) -> None:
        with self._conn_lock:
            if chat_ids is None:
                self.all_updates = True
                self._subscriptions = set()
            else:
                ids = {int(chat_id) for chat_id in chat_ids}
                if not ids:
                    self.all_updates = True
                    self._subscriptions = set()
                else:
                    self.all_updates = False
                    self._subscriptions = ids

    def wants(self, chat_id: int | None) -> bool:
        with self._conn_lock:
            if self.all_updates:
                return True
            if chat_id is None:
                return True
            return int(chat_id) in self._subscriptions

    def peer_closed(self) -> bool:
        """``True`` si el otro extremo cerro la conexion (deteccion no destructiva).

        Se usa para no dejar una pregunta ``ask`` esperando si el CLI desaparece.
        """
        if self._closed:
            return True
        try:
            import select

            readable, _, _ = select.select([self._sock], [], [], 0)
            if not readable:
                return False
            return self._sock.recv(1, socket.MSG_PEEK) == b""
        except (OSError, ValueError):
            return True

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._queue.put_nowait(None)
        except queue.Full:  # pragma: no cover
            pass
        _close_socket(self._sock)

    def _writer_loop(self) -> None:
        while True:
            message = self._queue.get()
            if message is None:
                break
            line = _encode_line(message)
            try:
                with self._send_lock:
                    self._sock.sendall(line)
                self.last_sent = time.monotonic()
            except OSError:
                self._closed = True
                _close_socket(self._sock)
                break

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return f"Connection(address={self.address!r}, closed={self._closed})"


class _ThreadingServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    ipc_server: "IPCServer | None" = None


def _error_event(code: int, message: str) -> dict[str, Any]:
    return {
        "code": int(code),
        "message": crypto.redact(str(message)) or "error del daemon",
    }


class _RequestHandler(socketserver.BaseRequestHandler):
    """Hilo por conexion: autentica, lee peticiones y ejecuta el handler."""

    def handle(self) -> None:  # noqa: C901 - flujo lineal por fases
        server = self.server.ipc_server
        if server is None:  # pragma: no cover - configuracion invalida
            return
        conn = Connection(server, self.request, self.client_address)
        server._register(conn)
        reader = _LineReader(self.request)
        try:
            if not self._authenticate(reader, server, conn):
                return
            while not conn.closed:
                try:
                    raw = reader.readline(None)
                except (OSError, TransportError):
                    break
                if raw is None:
                    break
                try:
                    message = _decode_message(raw, where="request")
                except TransportError:
                    log.warning("IPC: línea malformada de %s; se cierra", self.client_address)
                    break
                request_id = str(message.get("id") or new_rid())
                op = message.get("op")
                if not isinstance(op, str) or not op:
                    conn.send(
                        {
                            "id": request_id,
                            "event": "error",
                            "data": _error_event(EXIT_USAGE, "petición IPC sin `op`"),
                        }
                    )
                    continue
                params = message.get("params")
                if not isinstance(params, dict):
                    params = {}
                conn._request_id = request_id
                if op == Op.SUBSCRIBE:
                    chat_ids = params.get("chat_ids")
                    conn.set_subscriptions(
                        chat_ids if isinstance(chat_ids, (list, tuple)) else None
                    )
                server._run_request(conn, request_id, op, params)
        except OSError:  # pragma: no cover - cliente desaparecido
            pass
        finally:
            conn.close()
            reader.close()
            server._unregister(conn)

    def _authenticate(
        self, reader: _LineReader, server: "IPCServer", conn: Connection
    ) -> bool:
        failures = 0
        deadline = time.monotonic() + max(2.0, AUTH_TIMEOUT)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            try:
                raw = reader.readline(remaining)
            except (socket.timeout, OSError, TransportError):
                return False
            if raw is None:
                return False
            try:
                message = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                message = None
            if (
                isinstance(message, dict)
                and "auth" in message
                and crypto.constant_time_eq(str(message.get("auth") or ""), server.secret)
            ):
                conn.authenticated = True
                return True
            failures += 1
            if isinstance(message, dict) and "auth" not in message:
                # Una peticion antes de autenticar es una violacion del
                # protocolo: se cierra ya (el cliente detecta AuthError rápido).
                log.warning(
                    "IPC: %s envió una petición sin autenticarse; se cierra",
                    self.client_address,
                )
                return False
            if failures >= AUTH_MAX_FAILURES:
                log.warning(
                    "IPC: %s agotó %s intentos de autenticación",
                    self.client_address,
                    failures,
                )
                return False


class IPCServer:
    """Servidor NDJSON loopback con un hilo por conexion."""

    def __init__(
        self,
        handler: Callable[[str, dict, Connection], Any],
        secret: str,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> None:
        if not callable(handler):
            raise TypeError("IPCServer necesita un handler callable")
        if not secret:
            raise ValueError("IPCServer necesita un secret no vacío")
        self._handler = handler
        self.secret = str(secret)
        self.host = str(host or "127.0.0.1")
        self._requested_port = int(port or 0)
        self._server: _ThreadingServer | None = None
        self._connections: set[Connection] = set()
        self._conn_lock = threading.RLock()
        self._stop_event = threading.Event()
        self._serving_event = threading.Event()
        self._heartbeat_thread: threading.Thread | None = None
        self._started = False

    # -- ciclo de vida ------------------------------------------------------
    @property
    def port(self) -> int:
        if self._server is not None:
            try:
                return int(self._server.server_address[1])
            except (IndexError, TypeError):  # pragma: no cover
                pass
        return self._requested_port

    @property
    def started(self) -> bool:
        return self._started

    def start(self) -> None:
        """Hace ``bind`` + ``listen`` en el puerto configurado (no bloquea)."""
        if self._started:
            return
        server = _ThreadingServer((self.host, self._requested_port), _RequestHandler)
        server.ipc_server = self
        self._server = server
        self._started = True
        self._stop_event.clear()
        self._heartbeat_thread = threading.Thread(
            target=self._heartbeat_loop, name="ipc-heartbeat", daemon=True
        )
        self._heartbeat_thread.start()
        log.debug("IPC escuchando en %s:%s", self.host, self.port)

    def serve_forever(self) -> None:
        """Acepta conexiones hasta ``stop`` (bloqueante; usar un hilo)."""
        if self._server is None:
            self.start()
        assert self._server is not None
        self._serving_event.set()
        try:
            self._server.serve_forever(poll_interval=0.2)
        finally:
            self._serving_event.clear()
            self._started = False

    def stop(self) -> None:
        """Cierra conexiones, detiene el accept loop y libera el socket."""
        self._stop_event.set()
        server = self._server
        with self._conn_lock:
            connections = list(self._connections)
        for connection in connections:
            connection.close()
        if server is not None:
            # ``shutdown()`` solo tiene sentido si ``serve_forever`` corre en
            # otro hilo; si nunca arrancó bloquearía para siempre.
            if self._serving_event.is_set():
                try:
                    server.shutdown()
                except Exception:  # pragma: no cover
                    pass
            try:
                server.server_close()
            except Exception:  # pragma: no cover
                pass
        self._server = None
        self._started = False
        heartbeat = self._heartbeat_thread
        if heartbeat is not None and heartbeat is not threading.current_thread():
            heartbeat.join(timeout=1.0)

    # -- difusion -----------------------------------------------------------
    def push(
        self,
        event: str,
        data: dict | None = None,
        *,
        chat_ids: Sequence[int] | int | None = None,
    ) -> int:
        """Envia ``event`` a las conexiones suscritas (filtra por chat)."""
        targets: set[int] | None
        if chat_ids is None:
            targets = None
        elif isinstance(chat_ids, int):
            targets = {chat_ids}
        else:
            targets = {int(chat_id) for chat_id in chat_ids}
        with self._conn_lock:
            connections = list(self._connections)
        pushed = 0
        for connection in connections:
            if connection.closed:
                continue
            subscriptions = connection.subscriptions
            if not connection.all_updates:
                # Solo las conexiones suscritas reciben broadcasts.
                if not subscriptions:
                    continue
                if targets is not None and not (subscriptions & targets):
                    continue
            connection.push(event, data)
            pushed += 1
        return pushed

    # Alias explicito para el daemon (semantica de broadcast con filtro).
    def broadcast(
        self,
        event: str,
        data: dict | None = None,
        *,
        chat_ids: Sequence[int] | int | None = None,
    ) -> int:
        return self.push(event, data, chat_ids=chat_ids)

    # -- internos -----------------------------------------------------------
    def _register(self, connection: Connection) -> None:
        with self._conn_lock:
            self._connections.add(connection)

    def _unregister(self, connection: Connection) -> None:
        with self._conn_lock:
            self._connections.discard(connection)

    def _run_request(self, conn: Connection, request_id: str, op: str, params: dict) -> None:
        try:
            result = self._handler(op, params, conn)
        except errors.TgcError as exc:
            conn.send(
                {
                    "id": request_id,
                    "event": "error",
                    "data": _error_event(exc.exit_code, str(exc)),
                }
            )
            return
        except Exception as exc:  # pragma: no cover - defensivo
            log.exception("la operación IPC %r falló", op)
            conn.send(
                {
                    "id": request_id,
                    "event": "error",
                    "data": _error_event(EXIT_ERROR, f"error interno del daemon: {exc}"),
                }
            )
            return

        if isinstance(result, dict):
            conn.send({"id": request_id, "event": "done", "data": result})
            return
        if result is None:
            conn.send({"id": request_id, "event": "done", "data": {}})
            return
        try:
            iterator = iter(result)
        except TypeError:
            conn.send({"id": request_id, "event": "done", "data": {"value": result}})
            return
        last_data: dict[str, Any] | None = None
        finished = False
        try:
            for item in iterator:
                if conn.closed:
                    break
                if not isinstance(item, dict):
                    continue
                event = str(item.get("event") or "progress")
                data = item.get("data")
                if data is None:
                    data = {key: value for key, value in item.items() if key != "event"}
                elif not isinstance(data, dict):
                    data = {"value": data}
                conn.send({"id": request_id, "event": event, "data": data})
                last_data = data
                if event in ("done", "error"):
                    finished = True
                    break
        except errors.TgcError as exc:
            conn.send(
                {
                    "id": request_id,
                    "event": "error",
                    "data": _error_event(exc.exit_code, str(exc)),
                }
            )
            finished = True
        except Exception as exc:  # pragma: no cover - defensivo
            log.exception("el stream IPC %r falló", op)
            conn.send(
                {
                    "id": request_id,
                    "event": "error",
                    "data": _error_event(EXIT_ERROR, f"error interno del daemon: {exc}"),
                }
            )
            finished = True
        finally:
            close = getattr(iterator, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # pragma: no cover
                    pass
        if not finished and op != Op.SUBSCRIBE:
            conn.send({"id": request_id, "event": "done", "data": last_data or {}})

    def _heartbeat_loop(self) -> None:
        while not self._stop_event.wait(HEARTBEAT_INTERVAL):
            with self._conn_lock:
                connections = list(self._connections)
            for connection in connections:
                if connection.closed:
                    self._unregister(connection)
                    continue
                if connection.all_updates or connection.subscriptions:
                    connection.push("ping", {"t": time.time()})


# ---------------------------------------------------------------------------
# Arranque / parada del proceso daemon
# ---------------------------------------------------------------------------
def _package_root() -> Path:
    package_dir = Path(__file__).resolve().parent
    root = package_dir.parent
    return root if (root / package_dir.name).is_dir() else package_dir


def _daemon_bootstrap() -> str:
    return (
        "import sys;"
        "from telegram_cli.config import Paths;"
        "from telegram_cli.daemon import run_daemon;"
        "sys.exit(run_daemon(Paths()))"
    )


#: argv interno que usa el EXE congelado para volver a entrar como daemon.
#: No es superficie publica: no esta en argparse ni en ``capabilities`` (solo
#: lo genera ``spawn_daemon`` y lo consume ``cli.main`` antes de parsear).
DAEMON_BOOTSTRAP_ARG = "__daemon-bootstrap"


def _daemon_command() -> list[str]:
    """Comando para arrancar el daemon en un proceso hijo.

    * Python instalado: ``python -c <bootstrap>``; no depende de entrypoints
      (``tgc``) ni del directorio de trabajo.
    * EXE de PyInstaller (``sys.frozen``): el propio ejecutable con el argv
      interno :data:`DAEMON_BOOTSTRAP_ARG`, porque un EXE no acepta ``-c``.
    """
    if getattr(sys, "frozen", False):
        return [str(Path(sys.executable).resolve()), DAEMON_BOOTSTRAP_ARG]
    return [sys.executable, "-c", _daemon_bootstrap()]


def _read_log_tail(paths: config.Paths, *, limit: int = 8_000, lines: int = 20) -> str:
    try:
        with open(paths.log_file, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - limit))
            data = handle.read()
    except OSError:
        return ""
    text = data.decode("utf-8", errors="replace")
    tail = [line for line in text.splitlines() if line.strip()][-lines:]
    return crypto.redact("\n".join(tail)) or ""


def _terminate_process(proc: subprocess.Popen) -> None:
    try:
        proc.terminate()
    except OSError:  # pragma: no cover
        pass
    try:
        proc.wait(timeout=2.0)
    except (subprocess.TimeoutExpired, OSError):  # pragma: no cover
        try:
            proc.kill()
        except OSError:
            pass


def spawn_daemon(paths: config.Paths, *, wait: float = 20.0) -> DaemonInfo:
    """Arranca el daemon detached y espera a que responda ``ping``."""
    paths.ensure()
    existing = daemon_info(paths)
    if existing is not None and is_alive(paths):
        return existing
    # Si quedo un runtime.json de un proceso vivo pero que no responde, se
    # intenta parar antes de arrancar otro (evita pelear por el lock).
    if existing is not None:
        stop_daemon(paths, wait=2.0)

    command = _daemon_command()
    environment = dict(os.environ)
    environment["TGC_HOME"] = str(paths.root)
    environment.setdefault("PYTHONIOENCODING", "utf-8")
    environment.pop("TGC_JSON", None)
    # Congelado: el cwd de ``_package_root()`` es ``sys._MEIPASS`` (se borra al
    # salir el proceso padre y el hijo lo heredaria como cwd invalido). El home
    # del daemon es estable, existe (``paths.ensure``) y es el sitio natural.
    if getattr(sys, "frozen", False):
        cwd = str(paths.root)
    else:
        cwd = str(_package_root())

    try:
        log_handle = open(paths.log_file, "ab")
    except OSError as exc:
        raise TransportError(f"no se pudo abrir el log del daemon: {exc}") from exc
    try:
        if os.name == "nt":
            creationflags = int(
                getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            )
            proc = subprocess.Popen(
                command,
                cwd=cwd,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=log_handle,
                close_fds=True,
                creationflags=creationflags,
            )
        else:  # pragma: no cover - POSIX
            proc = subprocess.Popen(
                command,
                cwd=cwd,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=log_handle,
                close_fds=True,
                start_new_session=True,
            )
    finally:
        try:
            log_handle.close()
        except OSError:  # pragma: no cover
            pass

    deadline = time.monotonic() + max(0.5, float(wait))
    try:
        while time.monotonic() < deadline:
            info = daemon_info(paths)
            if info is not None:
                try:
                    _ping(info, timeout=1.0)
                    return info
                except TransportError:
                    pass
            return_code = proc.poll()
            if return_code is not None:
                # Puede haber ganado otro proceso la carrera de arranque.
                other = daemon_info(paths)
                if other is not None and _ping(other, timeout=1.0):
                    return other
                tail = _read_log_tail(paths)
                detail = f": {tail}" if tail else ""
                raise TransportError(
                    f"el daemon no arrancó (exit {return_code}){detail}",
                    hint=f"revisá {paths.log_file}",
                )
            time.sleep(0.05)
        tail = _read_log_tail(paths)
        detail = f": {tail}" if tail else ""
        raise TransportError(
            f"el daemon no respondió en {wait:.0f}s{detail}",
            hint=f"revisá {paths.log_file}",
        )
    except BaseException:
        _terminate_process(proc)
        raise


def stop_daemon(paths: config.Paths, *, wait: float = 5.0) -> bool:
    """Pide ``shutdown`` por IPC y, si hace falta, termina el proceso."""
    info = daemon_info(paths)
    if info is None:
        clear_daemon_info(paths)
        return True
    # 1) Intento ordenado via IPC.
    if is_alive(paths):
        try:
            client = Client(paths, auto_start=False)
            try:
                client.call(Op.SHUTDOWN, {}, timeout=min(3.0, max(0.5, wait)))
            finally:
                client.close()
        except TransportError:
            pass
    deadline = time.monotonic() + max(0.2, float(wait))
    while time.monotonic() < deadline:
        if not config.pid_alive(info.pid):
            clear_daemon_info(paths, pid=info.pid, secret=info.secret)
            return True
        time.sleep(0.05)
    # 2) Terminacion forzada.
    if config.pid_alive(info.pid):
        log.warning("el daemon (pid %s) no terminó solo; se termina a la fuerza", info.pid)
        try:
            os.kill(info.pid, signal.SIGTERM)
        except (OSError, AttributeError):  # pragma: no cover
            pass
        kill_deadline = time.monotonic() + 2.0
        while time.monotonic() < kill_deadline:
            if not config.pid_alive(info.pid):
                break
            time.sleep(0.05)
    if config.pid_alive(info.pid) and os.name != "nt":  # pragma: no cover - POSIX
        try:
            os.kill(info.pid, signal.SIGKILL)
        except OSError:
            pass
        time.sleep(0.1)
    clear_daemon_info(paths, pid=info.pid, secret=info.secret)
    return not config.pid_alive(info.pid)
