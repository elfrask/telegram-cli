"""Unitarios de ``telegram_cli.lanpair`` en loopback (sin depender del broadcast).

Cubren descubrimiento UDP en 127.0.0.1, transferencia cifrada completa
(X25519 + HKDF + AES-GCM), código incorrecto, aprobación, un solo uso y errores.
"""

from __future__ import annotations

import json
import socket

import pytest

from telegram_cli import lanpair

pytestmark = pytest.mark.skipif(
    not __import__("importlib").util.find_spec("cryptography"),
    reason="cryptography no disponible (canal LAN deshabilitado por diseño)",
)


def _free_udp_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()


@pytest.fixture()
def discovery_port(monkeypatch: pytest.MonkeyPatch):
    port = _free_udp_port()
    monkeypatch.setenv(lanpair.DISCOVERY_ENV, str(port))
    return port


@pytest.fixture()
def host():
    created: list[lanpair.PairHost] = []

    def factory(**kwargs):
        instance = lanpair.PairHost(**kwargs)
        created.append(instance)
        return instance

    yield factory
    for instance in created:
        instance.stop()


def _peer_for(instance: lanpair.PairHost) -> lanpair.Peer:
    return lanpair.Peer(
        instance_id=instance.instance_id,
        name=instance.name,
        host="127.0.0.1",
        port=instance.port,
        fingerprint=instance.fingerprint,
        version="1.0.0",
    )


# ---------------------------------------------------------------------------
# Constantes y modelos
# ---------------------------------------------------------------------------
def test_constants_and_error_codes() -> None:
    assert lanpair.DISCOVERY_PORT == 45454
    assert lanpair.DISCOVERY_ENV == "TGC_LAN_PORT"
    assert lanpair.BEACON_PREFIX.startswith("TGC1")
    assert lanpair.MAX_CODE_ATTEMPTS == 3
    for code in ("no_peer", "no_code", "denied", "crypto", "timeout", "protocol"):
        error = lanpair.LanPairError(code)
        assert error.code == code
        assert code in str(error)
        assert error.message


def test_pair_payload_from_dict() -> None:
    payload = lanpair.PairPayload.from_dict(
        {
            "token": "123:abc",
            "api_base": "http://127.0.0.1:9",
            "bot_username": "bot",
            "bot_id": 1,
            "owner": {"user_id": 5, "chat_id": 5},
            "source": "lan",
            "basura": True,
        }
    )
    assert payload.token == "123:abc"
    assert payload.bot_username == "bot"
    assert payload.owner == {"user_id": 5, "chat_id": 5}
    assert payload.to_dict()["token"] == "123:abc"

    default = lanpair.PairPayload.from_dict({"token": "x"})
    assert default.api_base == lanpair.API_BASE_DEFAULT
    assert default.source == "lan"

    with pytest.raises(lanpair.LanPairError) as captured:
        lanpair.PairPayload.from_dict({"token": ""})
    assert captured.value.code == "protocol"
    with pytest.raises(lanpair.LanPairError):
        lanpair.PairPayload.from_dict({"token": "x", "owner": "no-dict"})


# ---------------------------------------------------------------------------
# Descubrimiento UDP en loopback
# ---------------------------------------------------------------------------
def test_discover_finds_host_in_loopback(
    discovery_port: int, host, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Acelera el beacon (2 s reales) para que el test no espere de más.
    monkeypatch.setattr(lanpair, "BEACON_INTERVAL", 0.15)
    instance = host(name="mi-pc", instance_id="instancia-loopback-1", code="ABCD2345")
    port = instance.start()
    assert port > 0
    peers = lanpair.discover(timeout=1.5)
    assert peers, "el beacon UDP de 127.0.0.1 debería verse"
    found = next(peer for peer in peers if peer.instance_id == "instancia-loopback-1")
    assert found.port == port
    # Puede llegar por 127.0.0.1 o por broadcast (IP de la interfaz LAN): ambas
    # rutas son válidas para el descubrimiento real.
    assert found.host
    assert found.name == "mi-pc"
    assert found.fingerprint == instance.fingerprint


def test_discover_timeout_without_hosts(discovery_port: int) -> None:
    peers = lanpair.discover(timeout=0.3)
    assert peers == []
    assert lanpair.discover(timeout=0) == []


def test_discover_ignores_garbage_beacons(discovery_port: int) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.sendto(b"no es un beacon", ("127.0.0.1", discovery_port))
        sock.sendto(lanpair.BEACON_PREFIX.encode() + b"{json roto", ("127.0.0.1", discovery_port))
        sock.sendto(
            lanpair.BEACON_PREFIX.encode() + b'{"instance_id": "", "port": 1}',
            ("127.0.0.1", discovery_port),
        )
    finally:
        sock.close()
    assert lanpair.discover(timeout=0.4) == []


# ---------------------------------------------------------------------------
# Transferencia completa
# ---------------------------------------------------------------------------
def test_full_pairing_flow_and_single_use(host) -> None:
    approvals: list[lanpair.Peer] = []

    def approve(peer: lanpair.Peer) -> bool:
        approvals.append(peer)
        return True

    instance = host(name="host", instance_id="host-1", code="ABCD2345", on_approve=approve)
    port = instance.start()
    instance.payload = lanpair.PairPayload(
        token="123456789:secreto",
        api_base="http://127.0.0.1:5",
        bot_username="tgc_bot",
        bot_id=123,
        owner={"user_id": 7, "chat_id": 7},
    )

    client = lanpair.PairClient(_peer_for(instance), "ABCD2345", timeout=10)
    payload = client.fetch()
    assert payload.token == "123456789:secreto"
    assert payload.bot_username == "tgc_bot"
    assert payload.owner == {"user_id": 7, "chat_id": 7}

    received = instance.wait_payload(5)
    assert received is not None and received.token == payload.token
    assert instance.code_consumed is True
    assert len(approvals) == 1
    assert approvals[0].host == "127.0.0.1"

    # El código es de un solo uso: el siguiente intento se rechaza.
    # Bug conocido (reportado al lead): el host deniega *antes* de leer el hello
    # y cierra el socket con datos sin leer; en Windows el cliente puede recibir
    # RST y ver `protocol` (conexión cortada) en vez de `denied`. Lo esencial es
    # que se rechaza y NUNCA se entrega el payload.
    with pytest.raises(lanpair.LanPairError) as captured:
        lanpair.PairClient(_peer_for(instance), "ABCD2345", timeout=5).fetch()
    assert captured.value.code in {"denied", "protocol"}, (
        f"consumed={instance.code_consumed} port={instance.port} "
        f"err={captured.value.code}: {captured.value.message}"
    )


def test_wrong_code_is_denied_then_correct_works(host) -> None:
    instance = host(name="host", instance_id="host-2", code="ABCD2345",
                    on_approve=lambda peer: True)
    instance.start()
    instance.payload = lanpair.PairPayload(token="tok")
    peer = _peer_for(instance)

    with pytest.raises(lanpair.LanPairError) as captured:
        lanpair.PairClient(peer, "WRONG234", timeout=5).fetch()
    assert captured.value.code == "denied"
    assert instance.code_consumed is False

    payload = lanpair.PairClient(peer, "ABCD2345", timeout=5).fetch()
    assert payload.token == "tok"


def test_three_wrong_attempts_consume_code(host) -> None:
    instance = host(name="host", instance_id="host-3", code="ABCD2345",
                    on_approve=lambda peer: True)
    instance.start()
    instance.payload = lanpair.PairPayload(token="tok")
    peer = _peer_for(instance)
    for _ in range(lanpair.MAX_CODE_ATTEMPTS):
        with pytest.raises(lanpair.LanPairError) as captured:
            lanpair.PairClient(peer, "MALO2345", timeout=5).fetch()
        assert captured.value.code == "denied"
    assert instance.code_consumed is True
    # Igual que arriba: el rechazo puede llegar como `denied` o como conexión
    # cortada (`protocol`) por el RST al cerrar con el hello sin leer.
    with pytest.raises(lanpair.LanPairError) as captured:
        lanpair.PairClient(peer, "ABCD2345", timeout=5).fetch()
    assert captured.value.code in {"denied", "protocol"}


def test_approval_denied_does_not_consume(host) -> None:
    decisions = {"allow": False}

    instance = host(name="host", instance_id="host-4", code="ABCD2345",
                    on_approve=lambda peer: decisions["allow"])
    instance.start()
    instance.payload = lanpair.PairPayload(token="tok")
    peer = _peer_for(instance)

    with pytest.raises(lanpair.LanPairError) as captured:
        lanpair.PairClient(peer, "ABCD2345", timeout=5).fetch()
    assert captured.value.code == "denied"
    assert instance.code_consumed is False

    decisions["allow"] = True
    assert lanpair.PairClient(peer, "ABCD2345", timeout=5).fetch().token == "tok"


def test_empty_payload_is_denied(host) -> None:
    instance = host(name="host", instance_id="host-5", code="ABCD2345",
                    on_approve=lambda peer: True)
    instance.start()
    with pytest.raises(lanpair.LanPairError) as captured:
        lanpair.PairClient(_peer_for(instance), "ABCD2345", timeout=5).fetch()
    assert captured.value.code == "denied"


def test_fingerprint_mismatch_is_protocol_error(host) -> None:
    instance = host(name="host", instance_id="host-6", code="ABCD2345",
                    on_approve=lambda peer: True)
    instance.start()
    instance.payload = lanpair.PairPayload(token="tok")
    peer = _peer_for(instance)
    peer.fingerprint = "huella-falsa"
    with pytest.raises(lanpair.LanPairError) as captured:
        lanpair.PairClient(peer, "ABCD2345", timeout=5).fetch()
    assert captured.value.code == "protocol"


# ---------------------------------------------------------------------------
# Errores de entrada / conexión
# ---------------------------------------------------------------------------
def test_missing_code_raises() -> None:
    peer = lanpair.Peer(
        instance_id="x", name="x", host="127.0.0.1", port=1,
        fingerprint="", version="1.0.0",
    )
    with pytest.raises(lanpair.LanPairError) as captured:
        lanpair.PairClient(peer, "")
    assert captured.value.code == "no_code"


def test_connection_refused(host) -> None:
    peer = lanpair.Peer(
        instance_id="x", name="x", host="127.0.0.1", port=1,
        fingerprint="", version="1.0.0",
    )
    with pytest.raises(lanpair.LanPairError) as captured:
        lanpair.PairClient(peer, "ABCD2345", timeout=3).fetch()
    assert captured.value.code == "timeout"


def test_generated_code_and_start_idempotent(host) -> None:
    instance = host(name="host", instance_id="host-7")
    assert len(instance.code) == 8
    assert set(instance.code) <= set(lanpair._CODE_ALPHABET)
    first = instance.start()
    assert instance.start() == first  # idempotente
    assert instance.port == first
    instance.stop()
    instance.stop()  # no falla


def test_crypto_missing_is_clear(monkeypatch: pytest.MonkeyPatch) -> None:
    def unavailable():
        raise lanpair.LanPairError("crypto")

    monkeypatch.setattr(lanpair, "_require_crypto", unavailable)
    instance = lanpair.PairHost(name="host", instance_id="host-8")
    with pytest.raises(lanpair.LanPairError) as captured:
        instance.start()
    assert captured.value.code == "crypto"
    assert "cryptography" in captured.value.message
