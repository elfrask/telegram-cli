"""E2E del modo túnel/watch (v1.3): bridge NDJSON, espejo, input y límites.

Lanza ``python -m telegram_cli tunnel bridge`` como subproceso real y habla con
él igual que lo haría un plugin (DSH/opencode/pi): NDJSON por stdin/stdout. El
daemon (real) espeja en la Bot API falsa y enruta los mensajes del owner.

Se salta mientras ``telegram_cli/tunnel.py``/daemon v1.3 no existan.
"""

from __future__ import annotations

import json
import os
import stat
import time
import uuid
from pathlib import Path
from typing import Any

import pytest

from conftest import CMD_TIMEOUT, TgcContext
from tunnel_helpers import (
    ASSISTANT_PREFIX,
    ERROR_PREFIX,
    Bridge,
    STATUS_BUSY,
    STATUS_IDLE,
    TOOL_OK_PREFIX,
    TOOL_PREFIX,
    USER_PREFIX,
    bot_messages,
    cleanup_tunnels,
    registry_data,
    registry_files,
    strip_html,
    wait_bot_edit,
    wait_bot_message,
    wait_registry,
)


def _v13_ready() -> bool:
    try:
        import telegram_cli.tunnel  # noqa: F401
    except Exception:
        return False
    repo = Path(__file__).resolve().parents[1]
    try:
        daemon_src = (repo / "telegram_cli" / "daemon.py").read_text(encoding="utf-8")
        cli_src = (repo / "telegram_cli" / "cli.py").read_text(encoding="utf-8")
        protocol_src = (repo / "telegram_cli" / "protocol.py").read_text(encoding="utf-8")
    except OSError:  # pragma: no cover
        return False
    return (
        "tunnel_open" in daemon_src
        and "tunnel_event" in daemon_src
        and '"tunnel"' in cli_src
        and "TUNNEL_MAX_OPEN" in protocol_src
        and "bridge" in cli_src
    )


pytestmark = pytest.mark.skipif(
    not _v13_ready(), reason="v1.3 (túnel) aún no implementado"
)

POSIX_ONLY = pytest.mark.skipif(os.name != "posix", reason="permisos POSIX")


# ---------------------------------------------------------------------------
# Fixtures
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


def _mark(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _ensure_daemon(ctx: TgcContext) -> None:
    result = ctx.run("serve", "--json", timeout=CMD_TIMEOUT)
    assert result.code == 0, result.stderr


def _ipc_client(ctx: TgcContext):
    from telegram_cli.config import Paths
    from telegram_cli.transport import Client

    return Client(Paths(ctx.home), auto_start=True)


# ---------------------------------------------------------------------------
# 1) Bridge: ready + espejo del stream del asistente (editado)
# ---------------------------------------------------------------------------
def test_bridge_ready_and_assistant_mirror(tunnel_home: TgcContext, shared_fake, bridges) -> None:
    mark = _mark("MIRROR")
    since = len(shared_fake.sent)
    bridge = bridges(session=f"test-{mark}")
    ready = bridge.wait_ready()
    assert ready["type"] == "ready"
    for key in ("tunnel_id", "chat_id", "agent", "session"):
        assert key in ready, ready
    assert ready["agent"] == "dsh"
    assert ready["session"] == f"test-{mark}"
    assert ready["chat_id"] == 424242

    # Registro local 0600 con control_port/secret para `tgc tunnel list/attach`.
    registry = wait_registry(tunnel_home.home, 1)
    entry = registry[0]
    assert entry["tunnel_id"] == ready["tunnel_id"]
    assert entry["agent"] == "dsh"
    assert entry["session"] == f"test-{mark}"
    assert entry["pid"] > 0
    assert entry["control_port"] > 0
    assert entry["control_secret"]

    # Aviso de apertura espejado en Telegram.
    wait_bot_message(shared_fake, "Túnel abierto", since=since)
    bridge.hello()
    bridge.send({"type": "assistant_start", "id": "a1"})
    bridge.send({"type": "assistant_delta", "id": "a1", "text": f"{mark} Hola"})
    bridge.send({"type": "assistant_delta", "id": "a1", "text": " mundo"})
    bridge.send({"type": "assistant_end", "id": "a1", "text": f"{mark} Hola mundo"})

    final = wait_bot_message(shared_fake, f"{mark} Hola mundo", since=since)
    raw = final.get("text") or ""
    assert raw.startswith(ASSISTANT_PREFIX) or ASSISTANT_PREFIX in raw
    # El stream se edita sobre el MISMO mensaje (no spamea uno por delta).
    edit = wait_bot_edit(shared_fake, final["message_id"], f"{mark} Hola mundo", since=since)
    assert edit["message_id"] == final["message_id"]
    candidates = [
        message for message in bot_messages(shared_fake, since)
        if f"{mark} Hola" in strip_html(message.get("text"))
    ]
    assert len(candidates) >= 1
    assert final["message_id"] in {message["message_id"] for message in candidates}

    bridge.send({"type": "bye", "reason": "fin test"})
    code = bridge.wait_exit(timeout=25)
    assert code == 0, bridge.stderr_text()
    cleanup_tunnels(tunnel_home)


def test_tunnel_open_notice_shows_title_and_workspace(
    tunnel_home: TgcContext, shared_fake, bridges
) -> None:
    """El aviso de apertura incluye título de sesión y workspace."""
    mark = _mark("NOTICE")
    since = len(shared_fake.sent)
    workspace = str(tunnel_home.home / "proyecto demo")
    bridge = bridges(
        session=f"test-{mark}",
        title=f"Sesión {mark}",
        cwd=workspace,
    )
    bridge.wait_ready()
    message = wait_bot_message(shared_fake, "Túnel abierto", since=since)
    text = message.get("text") or ""
    assert f"Sesión {mark}" in text, text
    assert workspace in text, text
    cleanup_tunnels(tunnel_home)


@POSIX_ONLY
def test_tunnel_registry_permissions(tunnel_home: TgcContext, bridges) -> None:
    bridge = bridges(session=f"perm-{_mark('P')}")
    bridge.wait_ready()
    registry = wait_registry(tunnel_home.home, 1)
    path = registry_files(tunnel_home.home)[0]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert registry
    bridge.kill()
    cleanup_tunnels(tunnel_home)


# ---------------------------------------------------------------------------
# 2) Herramientas, estado, error y nota
# ---------------------------------------------------------------------------
def test_bridge_tools_status_error_note(tunnel_home: TgcContext, shared_fake, bridges) -> None:
    mark = _mark("TOOL")
    since = len(shared_fake.sent)
    bridge = bridges(session=f"test-{mark}")
    bridge.wait_ready()
    bridge.hello()

    # Herramienta: start crea una línea; end EDITA la misma.
    bridge.send({"type": "tool_start", "id": "t1", "name": "bash", "summary": "npm test"})
    started = wait_bot_message(shared_fake, "npm test", since=since)
    text = strip_html(started.get("text"))
    assert TOOL_PREFIX in text and "bash" in text
    bridge.send({"type": "tool_end", "id": "t1", "ok": True, "summary": "exit 0"})
    ended = wait_bot_edit(shared_fake, started["message_id"], "exit 0", since=since)
    assert ended["message_id"] == started["message_id"]
    ended_text = strip_html(ended.get("text"))
    assert TOOL_OK_PREFIX in ended_text and "bash" in ended_text
    bridge.send({"type": "tool_start", "id": "t2", "name": "grep", "summary": "TODO"})
    second = wait_bot_message(shared_fake, "grep", since=since)
    bridge.send({"type": "tool_end", "id": "t2", "ok": False, "summary": "not found"})
    failed = wait_bot_edit(shared_fake, second["message_id"], "not found", since=since)
    assert "❌" in strip_html(failed.get("text"))

    # Estado: mensaje reutilizado en transiciones busy → idle.
    bridge.send({"type": "status", "state": "busy"})
    busy = wait_bot_message(shared_fake, STATUS_BUSY, since=since)
    bridge.send({"type": "status", "state": "idle"})
    idle = wait_bot_edit(shared_fake, busy["message_id"], STATUS_IDLE, since=since)
    assert idle["message_id"] == busy["message_id"]

    # Error y nota (HTML escapado).
    bridge.send({"type": "error", "message": f"{mark} fallo grave"})
    error = wait_bot_message(shared_fake, f"{mark} fallo grave", since=since)
    assert ERROR_PREFIX in strip_html(error.get("text"))
    raw_note = f"{mark} nota <b>cruda</b>"
    bridge.send({"type": "note", "text": raw_note})
    note = wait_bot_message(shared_fake, f"{mark} nota", since=since)
    assert "<b>cruda</b>" not in (note.get("text") or "")

    bridge.send({"type": "bye"})
    assert bridge.wait_exit(timeout=25) == 0
    cleanup_tunnels(tunnel_home)


# ---------------------------------------------------------------------------
# 3) Input del owner → prompt en el bridge, sin duplicado
# ---------------------------------------------------------------------------
def test_owner_input_becomes_prompt_without_duplicate(
    tunnel_home: TgcContext, shared_fake, bridges
) -> None:
    mark = _mark("INPUT")
    since = len(shared_fake.sent)
    bridge = bridges(session=f"test-{mark}")
    bridge.wait_ready()
    bridge.hello()

    instruction = f"{mark} instrucción desde el móvil"
    shared_fake.send_text(instruction, user_id=424242, chat_id=424242)
    prompt = bridge.wait_prompt(instruction, timeout=25)
    assert prompt["text"] == instruction
    assert prompt.get("id")

    # El daemon NO duplica el texto del owner como mensaje del bot.
    time.sleep(1.3)
    duplicated = [
        message for message in bot_messages(shared_fake, since)
        if instruction in strip_html(message.get("text"))
    ]
    assert duplicated == [], duplicated

    # El agente puede espejar lo que hizo con ello (user_message) una sola vez.
    bridge.send({"type": "user_message", "text": f"{mark} instrucción aplicada"})
    mirrored = wait_bot_message(shared_fake, f"{mark} instrucción aplicada", since=since)
    assert USER_PREFIX in strip_html(mirrored.get("text"))

    # Slash de estado: lo contesta el daemon, no llega al bridge como prompt.
    shared_fake.send_text("/tgc-status", user_id=424242, chat_id=424242)
    deadline = time.monotonic() + 20
    status_text = ""
    while time.monotonic() < deadline:
        for message in bot_messages(shared_fake, since):
            text = strip_html(message.get("text")).lower()
            if "túnel" in text or "tunel" in text or mark in text:
                status_text = text
                break
        if status_text:
            break
        time.sleep(0.05)
    assert status_text, "el daemon debe responder a /tgc-status"
    assert not any("/tgc-status" in str(event.get("text") or "") for event in bridge.events())

    # /tgc-detach cierra el túnel: el bridge recibe detach y sale 0.
    shared_fake.send_text("/tgc-detach", user_id=424242, chat_id=424242)
    bridge.find("detach", timeout=25)
    assert bridge.wait_exit(timeout=25) == 0
    time.sleep(0.4)
    assert registry_files(tunnel_home.home) == [] or not any(
        item.get("session") == f"test-{mark}" for item in registry_data(tunnel_home.home)
    )


# ---------------------------------------------------------------------------
# 4) list / status / stop desde el CLI
# ---------------------------------------------------------------------------
def test_tunnel_list_status_stop(tunnel_home: TgcContext, shared_fake, bridges) -> None:
    mark = _mark("CLI")
    bridge = bridges(session=f"test-{mark}")
    ready = bridge.wait_ready()
    tunnel_id = ready["tunnel_id"]
    wait_registry(tunnel_home.home, 1)

    listed = tunnel_home.run("tunnel", "list", "--json")
    assert listed.code == 0, listed.stdout + listed.stderr
    payload = listed.json()
    assert payload["ok"] is True
    items = payload["items"]
    assert any(item["tunnel_id"] == tunnel_id for item in items)
    assert any(item.get("session") == f"test-{mark}" for item in items)

    status = tunnel_home.run("tunnel", "status", tunnel_id, "--json")
    assert status.code == 0, status.stdout + status.stderr
    status_payload = status.json()
    assert status_payload["ok"] is True
    assert status_payload.get("tunnel_id") == tunnel_id or (
        status_payload.get("tunnel") or {}
    ).get("tunnel_id") == tunnel_id

    stopped = tunnel_home.run("tunnel", "stop", tunnel_id, "--json")
    assert stopped.code == 0, stopped.stdout + stopped.stderr
    bridge.find("detach", timeout=25)
    assert bridge.wait_exit(timeout=25) == 0
    time.sleep(0.5)
    listed = tunnel_home.run("tunnel", "list", "--json")
    assert listed.code == 0
    assert listed.json()["items"] == [] or not any(
        item["tunnel_id"] == tunnel_id for item in listed.json()["items"]
    )
    cleanup_tunnels(tunnel_home)


def test_tunnel_watchdog_closes_orphaned_bridge(
    tunnel_home: TgcContext, shared_fake, bridges
) -> None:
    """Si el bridge muere de golpe, el daemon lo detecta por PID y cierra."""
    from telegram_cli.protocol import Op

    mark = _mark("WATCHDOG")
    since = len(shared_fake.sent)
    bridge = bridges(session=f"test-{mark}")
    ready = bridge.wait_ready()
    tunnel_id = ready["tunnel_id"]
    wait_registry(tunnel_home.home, 1)

    # Kill duro: el bridge no llega a mandar `tunnel_close` al daemon.
    bridge.proc.kill()
    bridge.proc.wait(timeout=15)

    client = _ipc_client(tunnel_home)
    try:
        deadline = time.monotonic() + 30
        closed = False
        while time.monotonic() < deadline:
            data = client.call(Op.TUNNEL_LIST, {}, timeout=10.0)
            items = [
                item
                for item in (data.get("items") or [])
                if item.get("tunnel_id") == tunnel_id
            ]
            if not items:
                closed = True
                break
            time.sleep(0.5)
        assert closed, "el daemon no cerró el túnel cuyo bridge murió"
    finally:
        client.close()

    # El cierre avisa al owner desde Telegram (con motivo).
    message = wait_bot_message(
        shared_fake, "Túnel cerrado", since=since, timeout=10
    )
    assert "bridge terminado" in (message.get("text") or "")


# ---------------------------------------------------------------------------
# 5) Límites: TUNNEL_MAX_OPEN, evento inválido y rate limit (IPC directo)
# ---------------------------------------------------------------------------
def test_tunnel_open_limit_and_invalid_event(tunnel_home: TgcContext) -> None:
    from telegram_cli.protocol import TUNNEL_MAX_OPEN

    _ensure_daemon(tunnel_home)
    client = _ipc_client(tunnel_home)
    opened: list[str] = []
    try:
        for index in range(TUNNEL_MAX_OPEN):
            data = client.call(
                "tunnel_open",
                {"agent": "dsh", "session": f"limit-{index}", "title": f"límite {index}"},
                timeout=20,
            )
            assert data["tunnel_id"]
            opened.append(data["tunnel_id"])
        with pytest.raises(Exception) as captured:
            client.call(
                "tunnel_open",
                {"agent": "dsh", "session": "limit-extra"},
                timeout=20,
            )
        message = str(captured.value).lower()
        assert "tunel" in message or "tunnel" in message or "max" in message

        # Un evento inválido NO rompe el daemon: devuelve error y sigue vivo.
        result = client.call(
            "tunnel_event",
            {"tunnel_id": opened[0], "event": {"foo": "sin-type"}},
            timeout=20,
        )
        assert result.get("error"), result
        ping = client.call("ping", {}, timeout=10)
        assert ping["ok"] is True
    finally:
        for tunnel_id in opened:
            try:
                client.call("tunnel_close", {"tunnel_id": tunnel_id}, timeout=20)
            except Exception:
                pass
        client.close()
    cleanup_tunnels(tunnel_home)


def test_tunnel_event_rate_limit_drops(tunnel_home: TgcContext, shared_fake) -> None:
    from telegram_cli.protocol import TUNNEL_EVENT_RATE_PER_MIN

    _ensure_daemon(tunnel_home)
    client = _ipc_client(tunnel_home)
    opened: list[str] = []
    try:
        data = client.call(
            "tunnel_open",
            {"agent": "dsh", "session": f"rate-{_mark('R')}", "title": "rate"},
            timeout=20,
        )
        tunnel_id = data["tunnel_id"]
        opened.append(tunnel_id)
        total = TUNNEL_EVENT_RATE_PER_MIN + 25
        dropped = 0
        mirrored = 0
        for index in range(total):
            result = client.call(
                "tunnel_event",
                {
                    "tunnel_id": tunnel_id,
                    "event": {"type": "note", "text": f"evento {index}"},
                },
                timeout=20,
            )
            dropped += int(result.get("dropped") or 0)
            mirrored += int(result.get("mirrored") or 0)
        assert mirrored > 0
        assert dropped > 0, f"con {total} eventos > límite {TUNNEL_EVENT_RATE_PER_MIN} debía descartar"
        ping = client.call("ping", {}, timeout=10)
        assert ping["ok"] is True
    finally:
        for tunnel_id in opened:
            try:
                client.call("tunnel_close", {"tunnel_id": tunnel_id}, timeout=20)
            except Exception:
                pass
        client.close()
    cleanup_tunnels(tunnel_home)


# ---------------------------------------------------------------------------
# 6) Cierres: EOF del plugin, evento NDJSON inválido, daemon stop
# ---------------------------------------------------------------------------
def test_bridge_eof_closes_tunnel(tunnel_home: TgcContext, bridges, shared_fake) -> None:
    mark = _mark("EOF")
    bridge = bridges(session=f"test-{mark}")
    bridge.wait_ready()
    bridge.hello()
    wait_registry(tunnel_home.home, 1)
    bridge.close_stdin()
    assert bridge.wait_exit(timeout=25) == 0
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if not any(item.get("session") == f"test-{mark}" for item in registry_data(tunnel_home.home)):
            break
        time.sleep(0.05)
    assert not any(item.get("session") == f"test-{mark}" for item in registry_data(tunnel_home.home))


def test_bridge_invalid_ndjson_does_not_break(tunnel_home: TgcContext, shared_fake, bridges) -> None:
    mark = _mark("INVALID")
    since = len(shared_fake.sent)
    bridge = bridges(session=f"test-{mark}")
    bridge.wait_ready()
    bridge.hello()
    bridge.send_raw("{esto no es json")
    bridge.send_raw("[1,2,3]")
    bridge.send({"type": "tipo-inexistente"})
    bridge.send({"type": "assistant_start", "id": "a1"})
    bridge.send({"type": "assistant_end", "id": "a1", "text": f"{mark} sigue vivo"})
    mirrored = wait_bot_message(shared_fake, f"{mark} sigue vivo", since=since)
    assert ASSISTANT_PREFIX in strip_html(mirrored.get("text"))
    assert bridge.poll() is None, bridge.stderr_text()
    bridge.send({"type": "bye"})
    assert bridge.wait_exit(timeout=25) == 0
    cleanup_tunnels(tunnel_home)


def test_daemon_stop_detaches_bridge(tunnel_home: TgcContext, shared_fake, bridges) -> None:
    mark = _mark("STOP")
    bridge = bridges(session=f"test-{mark}")
    bridge.wait_ready()
    bridge.hello()
    stopped = tunnel_home.run("stop", "--json", timeout=CMD_TIMEOUT)
    assert stopped.code == 0, stopped.stdout + stopped.stderr
    bridge.find("detach", timeout=30)
    assert bridge.wait_exit(timeout=30) == 0
    cleanup_tunnels(tunnel_home)
    # Deja el daemon disponible para el resto de módulos.
    _ensure_daemon(tunnel_home)


# ---------------------------------------------------------------------------
# 7) Sin sesión: abrir un túnel debe fallar con 4
# ---------------------------------------------------------------------------
def test_tunnel_without_session_exits_4(tgc: TgcContext) -> None:
    """Sin sesión no se puede abrir túnel.

    Contrato: ``tunnel_open`` rechaza sin sesión (exit 4). El bridge, al
    auto-arrancar un daemon en un home sin vincular, puede devolver 5 (daemon no
    arrancó); se aceptan ambos mientras el mensaje sea claro y no abra nada.
    """
    bridge = Bridge(tgc.env, agent="dsh", session=f"nosession-{_mark('N')}")
    try:
        code = bridge.wait_exit(timeout=30)
    finally:
        bridge.kill()
    assert code in {4, 5}, f"{code}\n{bridge.lines()}\n{bridge.stderr_text()}"
    output = " ".join(bridge.lines()) + bridge.stderr_text()
    assert any(word in output.lower() for word in ("vincul", "link", "sesión", "sesion", "daemon"))
