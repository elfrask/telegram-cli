"""Reintentos del bridge ante timeouts transitorios del daemon.

Un timeout puntual de ``tunnel_event``/``tunnel_input`` no debe cerrar el túnel:
``TunnelBridge._call_with_retry`` reintenta con backoff y solo se rinde si el
fallo persiste.
"""

from __future__ import annotations

from typing import Any

import pytest

from telegram_cli import transport, tunnel


class _FakeClient:
    def __init__(self, failures: int, message: str = "timeout esperando respuesta del daemon") -> None:
        self.failures = failures
        self.message = message
        self.calls = 0

    def call(self, op: str, params: dict[str, Any], *, timeout: float) -> dict[str, Any]:
        self.calls += 1
        if self.failures > 0:
            self.failures -= 1
            raise transport.TransportError(self.message)
        return {"ok": True, "op": op}


def _bridge(failures: int, message: str = "timeout esperando respuesta del daemon") -> tunnel.TunnelBridge:
    bridge = object.__new__(tunnel.TunnelBridge)
    bridge.client = _FakeClient(failures, message)
    return bridge


def test_call_with_retry_recovers_transient_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("telegram_cli.tunnel.time.sleep", lambda _seconds: None)
    bridge = _bridge(failures=2)
    result = bridge._call_with_retry("tunnel_event", {}, timeout=1.0, what="tunnel_event")
    assert result == {"ok": True, "op": "tunnel_event"}
    assert bridge.client.calls == 3


def test_call_with_retry_gives_up_after_three_attempts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("telegram_cli.tunnel.time.sleep", lambda _seconds: None)
    bridge = _bridge(failures=5)
    with pytest.raises(transport.TransportError):
        bridge._call_with_retry("tunnel_event", {}, timeout=1.0, what="tunnel_event")
    assert bridge.client.calls == 3


def test_call_with_retry_does_not_retry_non_transient(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("telegram_cli.tunnel.time.sleep", lambda _seconds: None)
    bridge = _bridge(failures=1, message="secreto IPC inválido")
    with pytest.raises(transport.TransportError):
        bridge._call_with_retry("tunnel_event", {}, timeout=1.0, what="tunnel_event")
    assert bridge.client.calls == 1
