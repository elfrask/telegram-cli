"""E2E de comandos del harness dentro del tractor túnel (v1.4).

El daemon recibe un slash del owner que no es del bot (``/models``, ``/h /goal``…)
y lo manda al bridge como ``{"type":"command"}``; el plugin lo ejecuta y devuelve
``{"type":"command_result"}``, que el daemon edita en el mensaje de «ejecutando…».
Aquí se simula el plugin hablando NDJSON con ``tgc tunnel bridge`` real.
"""

from __future__ import annotations

import time
import uuid
from typing import Any

import pytest

from conftest import CMD_TIMEOUT, TgcContext
from tunnel_helpers import (
    COMMAND_PENDING_PREFIX,
    Bridge,
    bot_messages,
    cleanup_tunnels,
    strip_html,
    wait_bot_edit,
    wait_bot_message,
)


# ---------------------------------------------------------------------------
# Fixtures (módulo independiente: daemon propio, sin heredar el estado del
# módulo test_e2e_tunnel)
# ---------------------------------------------------------------------------
@pytest.fixture()
def tunnel_home(linked_ctx: TgcContext):
    cleanup_tunnels(linked_ctx)
    try:
        yield linked_ctx
    finally:
        cleanup_tunnels(linked_ctx)


@pytest.fixture()
def bridges(tunnel_home: TgcContext):
    created: list[Bridge] = []

    def factory(*, agent: str = "dsh", session: str | None = None, **kwargs: Any) -> Bridge:
        bridge = Bridge(tunnel_home.env, agent=agent, session=session, **kwargs)
        created.append(bridge)
        return bridge

    try:
        yield factory
    finally:
        for bridge in created:
            bridge.kill()
        cleanup_tunnels(tunnel_home)


def _ensure_daemon(ctx: TgcContext) -> None:
    result = ctx.run("serve", "--json", timeout=CMD_TIMEOUT)
    assert result.code == 0, result.stderr


def _ipc_client(ctx: TgcContext):
    from telegram_cli.config import Paths
    from telegram_cli.transport import Client

    return Client(Paths(ctx.home), auto_start=True)


def _mark(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


# ---------------------------------------------------------------------------
# 1) /models: placeholder → command → command_result editado
# ---------------------------------------------------------------------------
def test_harness_command_roundtrip(tunnel_home: TgcContext, shared_fake, bridges) -> None:
    mark = _mark("CMD")
    since = len(shared_fake.sent)
    bridge = bridges(session=f"test-{mark}")
    ready = bridge.wait_ready()
    assert "commands" in (ready.get("capabilities") or [])
    bridge.hello()
    time.sleep(0.2)

    shared_fake.send_text("/models", user_id=424242, chat_id=424242)
    command = bridge.wait_command("/models")
    assert command["id"], command
    assert command["line"] == "/models"

    pending = wait_bot_message(shared_fake, "/models", since=since)
    assert COMMAND_PENDING_PREFIX in (pending.get("text") or "")

    bridge.send(
        {
            "type": "command_result",
            "id": command["id"],
            "ok": True,
            "text": "1. opencode-go/deepseek-v4.1-flash ← actual",
        }
    )
    edited = wait_bot_edit(shared_fake, pending["message_id"], "deepseek-v4.1-flash", since=since)
    assert "✅" in (edited.get("text") or "")

    bridge.send({"type": "bye"})
    assert bridge.wait_exit(timeout=25) == 0


# ---------------------------------------------------------------------------
# 1b) "/models@bot" (mención) se normaliza antes de ejecutarlo
# ---------------------------------------------------------------------------
def test_harness_command_strips_bot_mention(
    tunnel_home: TgcContext, shared_fake, bridges
) -> None:
    mark = _mark("AT")
    since = len(shared_fake.sent)
    bridge = bridges(session=f"test-{mark}")
    bridge.wait_ready()
    bridge.hello()
    time.sleep(0.2)

    shared_fake.send_text("/sessions@fraskoobot", user_id=424242, chat_id=424242)
    command = bridge.wait_command()
    assert command["line"] == "/sessions", command

    pending = wait_bot_message(shared_fake, "/sessions", since=since)
    bridge.send(
        {"type": "command_result", "id": command["id"], "ok": True, "text": "1 sesión"}
    )
    edited = wait_bot_edit(shared_fake, pending["message_id"], "1 sesión", since=since)
    assert "✅" in (edited.get("text") or "")

    bridge.send({"type": "bye"})
    assert bridge.wait_exit(timeout=25) == 0


# ---------------------------------------------------------------------------
# 2) /h reenvía la línea completa (con argumentos) y el error también se edita
# ---------------------------------------------------------------------------
def test_harness_passthrough_keeps_arguments(
    tunnel_home: TgcContext, shared_fake, bridges
) -> None:
    mark = _mark("H")
    since = len(shared_fake.sent)
    bridge = bridges(session=f"test-{mark}")
    bridge.wait_ready()
    bridge.hello()
    time.sleep(0.2)

    shared_fake.send_text("/h /goal list", user_id=424242, chat_id=424242)
    command = bridge.wait_command("/h /goal list")
    assert command["line"] == "/h /goal list"

    pending = wait_bot_message(shared_fake, "/h /goal list", since=since)
    bridge.send(
        {
            "type": "command_result",
            "id": command["id"],
            "ok": False,
            "text": "el comando /goal no está disponible en este perfil",
        }
    )
    edited = wait_bot_edit(
        shared_fake, pending["message_id"], "no está disponible", since=since
    )
    assert "⚠️" in (edited.get("text") or "")

    bridge.send({"type": "bye"})
    assert bridge.wait_exit(timeout=25) == 0


# ---------------------------------------------------------------------------
# 3) Plugin antiguo (hello sin capability "commands") → aviso inmediato
# ---------------------------------------------------------------------------
def test_old_plugin_command_rejected_immediately(
    tunnel_home: TgcContext, shared_fake, bridges
) -> None:
    mark = _mark("OLD")
    since = len(shared_fake.sent)
    bridge = bridges(session=f"test-{mark}")
    bridge.wait_ready()
    bridge.hello(capabilities={"input": True, "cancel": True})
    time.sleep(0.2)

    shared_fake.send_text("/models", user_id=424242, chat_id=424242)
    pending = wait_bot_message(shared_fake, "/models", since=since)
    edited = wait_bot_edit(
        shared_fake, pending["message_id"], "no soporta comandos", since=since
    )
    assert "⚠️" in (edited.get("text") or "")
    # El comando no llegó al plugin (lo frenó el bridge).
    assert not [event for event in bridge.events() if event.get("type") == "command"]

    bridge.send({"type": "bye"})
    assert bridge.wait_exit(timeout=25) == 0


# ---------------------------------------------------------------------------
# 4) Los comandos del bot (/status, /help) siguen siendo del bot
# ---------------------------------------------------------------------------
def test_bot_commands_not_forwarded(tunnel_home: TgcContext, shared_fake, bridges) -> None:
    mark = _mark("BOT")
    since = len(shared_fake.sent)
    bridge = bridges(session=f"test-{mark}")
    bridge.wait_ready()
    bridge.hello()
    time.sleep(0.2)

    shared_fake.send_text("/status", user_id=424242, chat_id=424242)
    status = wait_bot_message(shared_fake, "Uptime", since=since)
    assert "Uptime" in strip_html(status.get("text"))
    time.sleep(0.5)
    assert not [event for event in bridge.events() if event.get("type") == "command"]

    bridge.send({"type": "bye"})
    assert bridge.wait_exit(timeout=25) == 0


# ---------------------------------------------------------------------------
# 4) Bridge antiguo (sin capability "commands") → aviso claro, sin colgarse
# ---------------------------------------------------------------------------
def test_bridge_without_command_capability(
    tunnel_home: TgcContext, shared_fake
) -> None:
    _ensure_daemon(tunnel_home)
    client = _ipc_client(tunnel_home)
    since = len(shared_fake.sent)
    try:
        opened = client.call(
            "tunnel_open",
            {"agent": "dsh", "session": f"old-{_mark('X')}"},
            timeout=20,
        )
        assert opened["tunnel_id"]
        shared_fake.send_text("/models", user_id=424242, chat_id=424242)
        warning = wait_bot_message(shared_fake, "no admite comandos", since=since)
        assert "plugin" in strip_html(warning.get("text")).lower()
    finally:
        try:
            client.call("tunnel_close", {"tunnel_id": opened["tunnel_id"]}, timeout=10)
        except Exception:
            pass
        client.close()
        cleanup_tunnels(tunnel_home)


# ---------------------------------------------------------------------------
# 5) Un comando sin respuesta caduca (plugin colgado) sin editar de más
# ---------------------------------------------------------------------------
def test_command_pending_expires(tunnel_home: TgcContext) -> None:
    from telegram_cli import tunnel as tunnel_module

    sent: list[tuple] = []

    class FakeApi:
        def send_message(self, chat_id, text, parse_mode=None):
            sent.append(("send", text))
            return {"message_id": 100 + len(sent)}

        def edit_message_text(self, chat_id, message_id, text, parse_mode=None):
            sent.append(("edit", message_id, text))
            return True

    renderer = tunnel_module.TunnelRenderer(
        FakeApi(), chat_id=1, agent="dsh", session="s-1"
    )
    renderer.command_pending("c1", "/models")
    time.sleep(0.05)
    assert renderer.expire_stale_commands(timeout=0.01) == 1
    edits = [item for item in sent if item[0] == "edit"]
    assert edits and "sin respuesta" in edits[-1][2]
    # El resultado tardío reaprovecha el mensaje caducado (lo corrige).
    renderer.render(
        {"type": "command_result", "id": "c1", "ok": True, "text": "tardío"}
    )
    assert any(item[0] == "edit" and "tardío" in item[2] for item in sent)
