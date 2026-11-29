"""Emparejamiento P2P en LAN: descubrimiento UDP + transferencia cifrada.

Este modulo implementa el canal LAN de ``tgc link lan``:

* **Descubrimiento**: beacon UDP JSON ``TGC1 {...}`` cada 2 s al puerto
  ``DISCOVERY_PORT`` (45454, override ``TGC_LAN_PORT``) por broadcast y tambien
  a ``127.0.0.1`` (para tests en loopback).
* **Transferencia**: TCP con handshake X25519 + HKDF-SHA256 y frames NDJSON
  cifrados con AES-GCM. El codigo de vinculacion (``psk``) entra en la derivacion
  de la clave como parte del IKM de HKDF, de modo que sin el codigo no se puede
  ni descifrar ni falsificar frames. NUNCA se transfiere nada en claro: si falta
  ``cryptography`` se lanza :class:`LanPairError` con ``code="crypto"``.

Protocolo TCP (una conexion = un intento):

    -> {"t":"hello","v":1,"instance_id":...,"name":...,"nonce":b64,"pub":b64,"fingerprint":...}
    <- {"t":"hello","v":1,"instance_id":...,"name":...,"nonce":b64,"pub":b64,"fingerprint":...}
       clave = HKDF-SHA256(ikm = X25519(priv,pub) || psk,
                           salt = nonce_cliente || nonce_servidor,
                           info = b"tgc-lan-pair")
    -> {"t":"data","n":b64,"c":b64}   (proof cifrado: el cliente demuestra el codigo)
    <- {"t":"data","n":b64,"c":b64}   (payload de vinculacion cifrado)   [tras aprobar]
    -> {"t":"ok"}
    <- {"t":"ok"}                     (confirmacion final)

    errores: {"t":"denied"} (codigo incorrecto, sin aprobacion o mas de 3 intentos)
             {"t":"error","code":...}

El codigo es de un solo uso: tras una transferencia exitosa el host deja de
aceptar conexiones. Se permiten 3 intentos de codigo; los fallos cuentan entre
conexiones.
"""

from __future__ import annotations

import json
import os
import queue
import secrets
import socket
import threading
import time
from dataclasses import dataclass, field, asdict
from typing import Any, Callable, Mapping

from .protocol import API_BASE_DEFAULT, VERSION

__all__ = [
    "DISCOVERY_PORT",
    "DISCOVERY_ENV",
    "BEACON_PREFIX",
    "BEACON_INTERVAL",
    "MAX_CODE_ATTEMPTS",
    "Peer",
    "PairPayload",
    "LanPairError",
    "discover",
    "PairHost",
    "PairClient",
]

#: Puerto UDP de descubrimiento (override con la variable de entorno).
DISCOVERY_PORT = 45454
DISCOVERY_ENV = "TGC_LAN_PORT"
BEACON_PREFIX = "TGC1 "
BEACON_INTERVAL = 2.0
FRAME_TIMEOUT = 5.0
HELLO_TIMEOUT = 5.0
MAX_CODE_ATTEMPTS = 3
PROTOCOL_VERSION = 1
HKDF_INFO = b"tgc-lan-pair"
AAD = b"tgc-lan-pair/v1"

_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


class LanPairError(Exception):
    """Error del canal LAN. ``code``: no_peer | no_code | denied | crypto | timeout | protocol."""

    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        self.message = message or _DEFAULT_MESSAGES.get(code, code)
        super().__init__(f"{self.code}: {self.message}")


_DEFAULT_MESSAGES = {
    "no_peer": "no se encontro ningun peer en la LAN (misma WiFi y puerto UDP 45454)",
    "no_code": "falta el codigo de vinculacion de un solo uso",
    "denied": "el emparejamiento fue rechazado o el codigo es incorrecto",
    "crypto": (
        "la transferencia LAN requiere el paquete opcional 'cryptography' "
        "(pip install 'telegram-cli[crypto]'); sin el no se transfiere nada en claro"
    ),
    "timeout": "la operacion LAN agoto el tiempo de espera",
    "protocol": "respuesta invalida del peer (protocolo LAN)",
}


@dataclass
class Peer:
    """Peer descubierto por UDP (o visto en el handshake)."""

    instance_id: str
    name: str
    host: str
    port: int
    fingerprint: str
    version: str
    last_seen: float = field(default_factory=time.time)


@dataclass
class PairPayload:
    """Contenido transferido por el canal LAN (siempre cifrado en transito)."""

    token: str
    api_base: str = API_BASE_DEFAULT
    bot_username: str | None = None
    bot_id: int | None = None
    owner: dict | None = None
    source: str = "lan"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "PairPayload":
        if not data or not isinstance(data.get("token"), str) or not data["token"]:
            raise LanPairError("protocol", "payload LAN sin token")
        allowed = {"token", "api_base", "bot_username", "bot_id", "owner", "source"}
        base = {key: value for key, value in dict(data).items() if key in allowed}
        payload = cls(**base)
        if payload.owner is not None and not isinstance(payload.owner, dict):
            raise LanPairError("protocol", "owner invalido en payload LAN")
        return payload


# ---------------------------------------------------------------------------
# Utilidades internas
# ---------------------------------------------------------------------------
def _discovery_port() -> int:
    raw = os.environ.get(DISCOVERY_ENV)
    if not raw:
        return DISCOVERY_PORT
    try:
        port = int(raw)
    except (TypeError, ValueError):
        return DISCOVERY_PORT
    return port if 1 <= port <= 65535 else DISCOVERY_PORT


def _random_code(length: int = 8) -> str:
    return "".join(secrets.choice(_CODE_ALPHABET) for _ in range(length))


def _normalize_code(code: str | None) -> str:
    value = (code or "").strip().upper()
    if not value:
        raise LanPairError("no_code", "codigo de vinculacion vacio")
    return value


def _b64(data: bytes) -> str:
    import base64

    return base64.b64encode(data).decode("ascii")


def _unb64(text: str) -> bytes:
    import base64
    import binascii

    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise LanPairError("protocol", "base64 invalido en frame LAN") from exc


def _require_crypto():
    """Importa ``cryptography`` de forma perezosa y valida que este completo."""
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import x25519
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        from cryptography.exceptions import InvalidTag
    except Exception as exc:
        raise LanPairError("crypto", _DEFAULT_MESSAGES["crypto"]) from exc
    return {
        "hashes": hashes,
        "serialization": serialization,
        "x25519": x25519,
        "AESGCM": AESGCM,
        "HKDF": HKDF,
        "InvalidTag": InvalidTag,
    }


def _new_keypair():
    backend = _require_crypto()
    private = backend["x25519"].X25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        encoding=backend["serialization"].Encoding.Raw,
        format=backend["serialization"].PublicFormat.Raw,
    )
    return private, public


def _derive_key(backend, private, peer_public: bytes, nonce_a: bytes,
                nonce_b: bytes, psk: str) -> bytes:
    try:
        public_key = backend["x25519"].X25519PublicKey.from_public_bytes(peer_public)
        shared = private.exchange(public_key)
    except Exception as exc:  # clave publica invalida o exchange fallido
        raise LanPairError("protocol", "handshake X25519 invalido") from exc
    hkdf = backend["HKDF"](
        algorithm=backend["hashes"].SHA256(),
        length=32,
        salt=nonce_a + nonce_b,
        info=HKDF_INFO,
    )
    return hkdf.derive(shared + psk.encode("utf-8"))


def _fingerprint(instance_id: str) -> str:
    import hashlib

    return hashlib.sha256(instance_id.encode("utf-8")).hexdigest()[:16]


def _send_line(sock: socket.socket, data: Mapping[str, Any]) -> None:
    raw = (json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    try:
        sock.sendall(raw)
    except OSError as exc:
        raise LanPairError("protocol", "conexion LAN cortada al enviar") from exc


def _recv_line(sock: socket.socket, *, timeout: float = FRAME_TIMEOUT) -> dict[str, Any] | None:
    """Lee una linea NDJSON con timeout por lectura. ``None`` si se cierra."""
    sock.settimeout(timeout)
    chunks = bytearray()
    deadline = time.monotonic() + timeout
    while True:
        if len(chunks) > 1 << 20:
            raise LanPairError("protocol", "frame LAN demasiado grande")
        if b"\n" in chunks:
            line = bytes(chunks).split(b"\n", 1)[0]
            # No soportamos varios frames en el mismo paquete de lectura sin
            # buffer propio; al ser estrictamente request/response no ocurre.
            try:
                parsed = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise LanPairError("protocol", "frame LAN no es JSON valido") from exc
            if not isinstance(parsed, dict):
                raise LanPairError("protocol", "frame LAN no es un objeto")
            return parsed
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise LanPairError("timeout", "timeout esperando frame LAN")
        try:
            block = sock.recv(65536)
        except socket.timeout:
            raise LanPairError("timeout", "timeout esperando frame LAN") from None
        except OSError as exc:
            raise LanPairError("protocol", "conexion LAN cortada") from exc
        if not block:
            if chunks:
                raise LanPairError("protocol", "frame LAN truncado")
            return None
        chunks.extend(block)


def _beacon_payload(instance_id: str, name: str, port: int, fingerprint: str) -> bytes:
    body = {
        "v": PROTOCOL_VERSION,
        "instance_id": instance_id,
        "name": name,
        "port": port,
        "fingerprint": fingerprint,
        "version": VERSION,
    }
    return (BEACON_PREFIX + json.dumps(body, ensure_ascii=False, separators=(",", ":"))).encode("utf-8")


# ---------------------------------------------------------------------------
# Descubrimiento UDP
# ---------------------------------------------------------------------------
def discover(*, timeout: float = 5.0) -> list[Peer]:
    """Escucha beacons UDP y devuelve los peers vistos dentro de ``timeout``."""
    port = _discovery_port()
    if timeout <= 0:
        return []
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("", port))
        except OSError as exc:
            raise LanPairError(
                "protocol", f"no se pudo escuchar descubrimiento en UDP {port}: {exc}"
            ) from exc
        sock.settimeout(0.25)
        peers: dict[str, Peer] = {}
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                data, address = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not data.startswith(BEACON_PREFIX.encode("ascii")):
                continue
            try:
                body = json.loads(data[len(BEACON_PREFIX):].decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(body, dict):
                continue
            instance_id = str(body.get("instance_id") or "").strip()
            try:
                tcp_port = int(body.get("port") or 0)
            except (TypeError, ValueError):
                continue
            if not instance_id or not (1 <= tcp_port <= 65535):
                continue
            peer = Peer(
                instance_id=instance_id,
                name=str(body.get("name") or "telegram-cli"),
                host=str(address[0]),
                port=tcp_port,
                fingerprint=str(body.get("fingerprint") or ""),
                version=str(body.get("version") or ""),
                last_seen=time.time(),
            )
            current = peers.get(instance_id)
            if current is None:
                peers[instance_id] = peer
            elif peer.host == "127.0.0.1" and current.host != "127.0.0.1":
                # Preferir loopback: es la ruta mas fiable (tests deterministas y
                # mismo equipo). En LAN real nunca llega por 127.0.0.1.
                peers[instance_id] = peer
            elif current.host != "127.0.0.1" and peer.last_seen >= current.last_seen:
                peers[instance_id] = peer
        return sorted(peers.values(), key=lambda item: item.name.lower())
    finally:
        try:
            sock.close()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Host (lado que publica el link)
# ---------------------------------------------------------------------------
class PairHost:
    """Publica el link actual por UDP/TCP para que otro equipo se vincule.

    El payload a transferir se asigna en ``host.payload`` (atributo publico)
    antes de que un cliente se conecte; ``wait_payload()`` devuelve ese mismo
    payload cuando la transferencia se completo.
    """

    def __init__(
        self,
        *,
        name: str,
        instance_id: str | None = None,
        on_approve: Callable[[Peer], bool] | None = None,
        code: str | None = None,
    ) -> None:
        self.name = name or "telegram-cli"
        self.instance_id = instance_id or secrets.token_hex(8)
        self.on_approve = on_approve
        self.code = _normalize_code(code) if code else _random_code(8)
        self.fingerprint = _fingerprint(self.instance_id)
        self.payload: PairPayload | None = None
        self._backend = None
        self._private = None
        self._public = b""
        self._tcp: socket.socket | None = None
        self._udp: socket.socket | None = None
        self._port = 0
        self._stop = threading.Event()
        self._paired = threading.Event()
        self._threads: list[threading.Thread] = []
        self._queue: queue.Queue[PairPayload] = queue.Queue(maxsize=1)
        self._lock = threading.Lock()
        self._failed_attempts = 0
        self._consumed = False

    # -- ciclo de vida ------------------------------------------------------
    def start(self) -> int:
        """Arranca UDP beacon + listener TCP; devuelve el puerto TCP efimero."""
        if self._tcp is not None:
            return self._port
        self._backend = _require_crypto()
        self._private, self._public = _new_keypair()
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("0.0.0.0", 0))
        listener.listen(8)
        listener.settimeout(0.2)
        self._tcp = listener
        self._port = int(listener.getsockname()[1])
        self._stop.clear()

        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            udp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            udp.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        except OSError:
            pass
        self._udp = udp

        beacon = threading.Thread(target=self._beacon_loop, name="tgc-lan-beacon", daemon=True)
        acceptor = threading.Thread(target=self._accept_loop, name="tgc-lan-accept", daemon=True)
        self._threads = [beacon, acceptor]
        beacon.start()
        acceptor.start()
        return self._port

    def stop(self) -> None:
        self._stop.set()
        for sock in (self._udp, self._tcp):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
        self._udp = None
        self._tcp = None
        for thread in self._threads:
            if thread.is_alive():
                thread.join(timeout=2.0)
        self._threads = []

    @property
    def port(self) -> int:
        return self._port

    @property
    def code_consumed(self) -> bool:
        return self._consumed or self._paired.is_set()

    # -- threads ------------------------------------------------------------
    def _beacon_loop(self) -> None:
        assert self._udp is not None
        port = _discovery_port()
        # 127.0.0.1 ademas del broadcast: descubrimiento en loopback para tests.
        destinations = [("127.0.0.1", port), ("255.255.255.255", port)]
        beacon = _beacon_payload(self.instance_id, self.name, self._port, self.fingerprint)
        while not self._stop.is_set():
            for destination in destinations:
                try:
                    self._udp.sendto(beacon, destination)
                except OSError:
                    continue
            if self._stop.wait(BEACON_INTERVAL):
                break

    def _accept_loop(self) -> None:
        assert self._tcp is not None
        while not self._stop.is_set():
            try:
                conn, _address = self._tcp.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            worker = threading.Thread(
                target=self._handle_client, args=(conn,), name="tgc-lan-client", daemon=True
            )
            worker.start()

    # -- protocolo ----------------------------------------------------------
    def _deny(self, conn: socket.socket, reason: str) -> None:
        try:
            _send_line(conn, {"t": "denied", "reason": reason})
        except LanPairError:
            pass

    def _register_failure(self) -> int:
        with self._lock:
            self._failed_attempts += 1
            return self._failed_attempts

    def _request_approval(self, peer: Peer) -> bool:
        if self.on_approve is not None:
            try:
                return bool(self.on_approve(peer))
            except Exception:
                return False
        # Fallback: confirmacion explicita en consola del host.
        try:
            answer = input(
                f"¿Vincular con {peer.name} ({peer.host}) huella {peer.fingerprint}? [s/N]: "
            )
        except (EOFError, OSError, KeyboardInterrupt):
            return False
        return answer.strip().lower() in {"s", "si", "sí", "y", "yes"}

    def _handle_client(self, conn: socket.socket) -> None:
        backend = self._backend
        assert backend is not None
        try:
            conn.settimeout(HELLO_TIMEOUT)
            with conn:
                if self._paired.is_set() or self._consumed:
                    self._deny(conn, "consumed")
                    return
                hello = _recv_line(conn, timeout=HELLO_TIMEOUT)
                if hello is None:
                    return
                if hello.get("t") != "hello":
                    self._deny(conn, "protocol")
                    return
                try:
                    client_public = _unb64(str(hello.get("pub") or ""))
                    nonce_a = _unb64(str(hello.get("nonce") or ""))
                except LanPairError:
                    self._deny(conn, "protocol")
                    return
                if len(client_public) != 32 or not 16 <= len(nonce_a) <= 64:
                    self._deny(conn, "protocol")
                    return
                peer = Peer(
                    instance_id=str(hello.get("instance_id") or "desconocido")[:64],
                    name=str(hello.get("name") or "desconocido")[:64],
                    host=str(conn.getpeername()[0]),
                    port=self._port,
                    fingerprint=str(hello.get("fingerprint") or "")[:64],
                    version=str(hello.get("v") or ""),
                    last_seen=time.time(),
                )
                nonce_b = secrets.token_bytes(32)
                _send_line(
                    conn,
                    {
                        "t": "hello",
                        "v": PROTOCOL_VERSION,
                        "instance_id": self.instance_id,
                        "name": self.name,
                        "nonce": _b64(nonce_b),
                        "pub": _b64(self._public),
                        "fingerprint": self.fingerprint,
                    },
                )
                key = _derive_key(backend, self._private, client_public, nonce_a, nonce_b, self.code)
                aes = backend["AESGCM"](key)

                # El cliente demuestra conocer el codigo cifrando un proof.
                frame = _recv_line(conn, timeout=FRAME_TIMEOUT)
                if frame is None:
                    return
                if frame.get("t") != "data":
                    self._deny(conn, "protocol")
                    return
                try:
                    nonce = _unb64(str(frame.get("n") or ""))
                    ciphertext = _unb64(str(frame.get("c") or ""))
                    plaintext = aes.decrypt(nonce, ciphertext, AAD)
                except (LanPairError, backend["InvalidTag"]):
                    failures = self._register_failure()
                    with self._lock:
                        if failures >= MAX_CODE_ATTEMPTS:
                            self._consumed = True
                    self._deny(conn, "code")
                    return
                try:
                    proof = json.loads(plaintext.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self._deny(conn, "protocol")
                    return
                if not isinstance(proof, dict) or proof.get("kind") != "proof":
                    self._deny(conn, "protocol")
                    return
                payload = self.payload
                if payload is None:
                    self._deny(conn, "empty")
                    return
                if not self._request_approval(peer):
                    self._deny(conn, "approval")
                    return
                body = json.dumps(payload.to_dict(), ensure_ascii=False).encode("utf-8")
                out_nonce = secrets.token_bytes(12)
                ciphertext = aes.encrypt(out_nonce, body, AAD)
                _send_line(
                    conn,
                    {"t": "data", "n": _b64(out_nonce), "c": _b64(ciphertext)},
                )
                ack = _recv_line(conn, timeout=FRAME_TIMEOUT)
                if ack is None or ack.get("t") != "ok":
                    self._register_failure()
                    return
                with self._lock:
                    if self._consumed or self._paired.is_set():
                        return
                    self._consumed = True
                self._paired.set()
                try:
                    _send_line(conn, {"t": "ok"})
                except LanPairError:
                    pass
                try:
                    self._queue.put_nowait(payload)
                except queue.Full:
                    pass
        except (LanPairError, OSError):
            return
        except Exception:  # pragma: no cover - nunca debe tumbar el host
            return

    # -- espera -------------------------------------------------------------
    def wait_payload(self, timeout: float) -> PairPayload | None:
        """Bloquea hasta que un cliente complete la transferencia o venza el timeout."""
        if timeout <= 0:
            return None
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def serve_once(self) -> PairPayload | None:
        """Espera una unica transferencia (bloqueo maximo de 60 s)."""
        return self.wait_payload(60.0)


# ---------------------------------------------------------------------------
# Cliente (lado que se vincula)
# ---------------------------------------------------------------------------
class PairClient:
    """Se conecta a un peer, demuestra el codigo y recibe el payload cifrado."""

    def __init__(self, peer: Peer, code: str, *, timeout: float = 30.0) -> None:
        self.peer = peer
        self.code = _normalize_code(code)
        self.timeout = max(1.0, float(timeout))
        self.fingerprint = _fingerprint(secrets.token_hex(8))
        self.instance_id = secrets.token_hex(8)
        self.name = "telegram-cli"

    def fetch(self) -> PairPayload:
        """Ejecuta el handshake y devuelve el payload de vinculacion."""
        backend = _require_crypto()
        deadline = time.monotonic() + self.timeout
        try:
            sock = socket.create_connection(
                (self.peer.host, int(self.peer.port)), timeout=min(self.timeout, FRAME_TIMEOUT)
            )
        except OSError as exc:
            raise LanPairError("timeout", f"no se pudo conectar a {self.peer.host}:{self.peer.port}") from exc
        private, public = _new_keypair()
        nonce_a = secrets.token_bytes(32)
        try:
            with sock:
                _send_line(
                    sock,
                    {
                        "t": "hello",
                        "v": PROTOCOL_VERSION,
                        "instance_id": self.instance_id,
                        "name": self.name,
                        "nonce": _b64(nonce_a),
                        "pub": _b64(public),
                        "fingerprint": self.fingerprint,
                    },
                )
                hello = _recv_line(sock, timeout=min(FRAME_TIMEOUT, max(0.5, deadline - time.monotonic())))
                if hello is None:
                    raise LanPairError("protocol", "el peer cerro la conexion durante el handshake")
                if hello.get("t") == "denied":
                    raise LanPairError("denied", str(hello.get("reason") or ""))
                if hello.get("t") != "hello":
                    raise LanPairError("protocol", "se esperaba hello del peer")
                host_public = _unb64(str(hello.get("pub") or ""))
                nonce_b = _unb64(str(hello.get("nonce") or ""))
                if len(host_public) != 32 or len(nonce_b) < 16:
                    raise LanPairError("protocol", "hello del peer invalido")
                if self.peer.fingerprint and hello.get("fingerprint") != self.peer.fingerprint:
                    raise LanPairError("protocol", "la huella del peer no coincide con el beacon")
                key = _derive_key(backend, private, host_public, nonce_a, nonce_b, self.code)
                aes = backend["AESGCM"](key)

                proof = json.dumps({"seq": 0, "kind": "proof"}).encode("utf-8")
                proof_nonce = secrets.token_bytes(12)
                _send_line(
                    sock,
                    {
                        "t": "data",
                        "n": _b64(proof_nonce),
                        "c": _b64(aes.encrypt(proof_nonce, proof, AAD)),
                    },
                )
                frame = _recv_line(sock, timeout=min(FRAME_TIMEOUT, max(0.5, deadline - time.monotonic())))
                if frame is None:
                    raise LanPairError("protocol", "el peer cerro la conexion sin enviar el link")
                if frame.get("t") == "denied":
                    raise LanPairError("denied", str(frame.get("reason") or ""))
                if frame.get("t") != "data":
                    raise LanPairError("protocol", "se esperaba frame de datos del peer")
                try:
                    plaintext = aes.decrypt(
                        _unb64(str(frame.get("n") or "")),
                        _unb64(str(frame.get("c") or "")),
                        AAD,
                    )
                except backend["InvalidTag"] as exc:
                    raise LanPairError("protocol", "no se pudo descifrar el payload LAN") from exc
                except (LanPairError, ValueError) as exc:
                    raise LanPairError("protocol", "frame de datos LAN invalido") from exc
                try:
                    data = json.loads(plaintext.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise LanPairError("protocol", "payload LAN no es JSON") from exc
                if not isinstance(data, dict):
                    raise LanPairError("protocol", "payload LAN invalido")
                _send_line(sock, {"t": "ok"})
                return PairPayload.from_dict(data)
        except socket.timeout:
            raise LanPairError("timeout", "timeout en el canal LAN") from None
        except OSError as exc:
            raise LanPairError("protocol", f"conexion LAN interrumpida: {exc}") from exc
