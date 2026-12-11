"""E2E del servidor local (v1.4): lifecycle y bandeja de mensajes.

Cubre lo que reemplaza al modo túnel:

* ``tgc server`` arranca/consulta y es idempotente.
* ``tgc server restart`` reinicia sin perder la cola ni los mensajes.
* ``tgc server shutdown`` apaga y deja el estado en disco.
* Los mensajes del owner (texto, respuestas y adjuntos) se encolan y el agente
  los lee con ``tgc inbox list/get/wait``.
"""

from __future__ import annotations

import json
import time
from typing import Any

from conftest import CMD_TIMEOUT, wait_for
from e2e_helpers import OWNER_CHAT_ID, OWNER_USER_ID


def _mark(prefix: str) -> str:
    return f"{prefix}-{int(time.time() * 1000)}"


def _drain_unread(ctx: Any) -> list[dict[str, Any]]:
    """Lee y marca leídos todos los mensajes pendientes (deja la cola vacía)."""
    drained: list[dict[str, Any]] = []
    for _ in range(50):
        result = ctx.run("inbox", "list", "--unread", "--limit", "50", "--json", timeout=CMD_TIMEOUT)
        assert result.code == 0, f"inbox list: {result.stderr}"
        pending = result.json().get("items") or []
        if not pending:
            return drained
        for item in pending:
            assert isinstance(item, dict) and item.get("id")
            got = ctx.run("inbox", "get", str(item["id"]), "--json", timeout=CMD_TIMEOUT)
            assert got.code == 0, f"inbox get: {got.stderr}"
            drained.append(got.json()["item"])
    raise AssertionError("la bandeja no se vació en 50 iteraciones")


def _find_message(ctx: Any, needle: str, *, unread_only: bool = False) -> dict[str, Any] | None:
    args = ["inbox", "list", "--limit", "100", "--json"]
    if unread_only:
        args.insert(2, "--unread")
    result = ctx.run(*args, timeout=CMD_TIMEOUT)
    assert result.code == 0, result.stderr
    for item in result.json().get("items") or []:
        if isinstance(item, dict) and needle in str(item.get("text") or ""):
            return item
    return None


# ---------------------------------------------------------------------------
# Lifecycle del servidor
# ---------------------------------------------------------------------------
def test_server_start_is_idempotent(linked_ctx: Any) -> None:
    result = linked_ctx.run("server", "--json", timeout=CMD_TIMEOUT)
    assert result.code == 0, result.stderr
    payload = result.json()
    assert payload["ok"] is True
    assert payload["started"] is True or payload["already_running"] is True
    assert payload["pid"]
    assert payload["port"]

    status = linked_ctx.run("server", "status", "--json", timeout=CMD_TIMEOUT)
    assert status.code == 0, status.stderr
    data = status.json()
    assert data["running"] is True
    assert data["pid"] == payload["pid"]
    assert data["unread_messages"] is not None

    human = linked_ctx.run("server", "status", timeout=CMD_TIMEOUT)
    assert human.code == 0
    assert "Servidor" in human.stdout


def test_server_status_without_daemon(tgc: Any) -> None:
    result = tgc.run("server", "status", "--json", timeout=CMD_TIMEOUT)
    assert result.code == 0, result.stderr
    payload = result.json()
    assert payload["running"] is False
    assert payload["daemon"] is None


def test_server_restart_preserves_queue_and_reception(linked_ctx: Any, shared_fake: Any) -> None:
    _drain_unread(linked_ctx)
    mark = _mark("RESTART")
    shared_fake.send_text(f"{mark} antes del reinicio")

    queued = wait_for(
        lambda: _find_message(linked_ctx, mark, unread_only=True),
        timeout=25,
        message="el mensaje previo al reinicio no se encoló",
    )
    assert queued["type"] == "message"
    old_pid = linked_ctx.daemon_pid()
    assert old_pid

    result = linked_ctx.run("server", "restart", "--json", timeout=90)
    assert result.code == 0, result.stderr
    payload = result.json()
    assert payload["ok"] is True
    assert payload["restarted"] is True
    assert payload["was_running"] is True
    assert payload["pid"] and payload["pid"] != old_pid, "el servidor no cambió de proceso"

    status = linked_ctx.run("server", "status", "--json", timeout=CMD_TIMEOUT)
    assert status.json()["running"] is True

    # La cola sobrevive al reinicio (se guarda en state.json).
    still = _find_message(linked_ctx, mark, unread_only=True)
    assert still is not None, "el mensaje encolado se perdió al reiniciar"
    assert still["id"] == queued["id"]

    # Y el servidor nuevo sigue recibiendo.
    post = f"{mark}-post"
    shared_fake.send_text(f"{post} después del reinicio")
    wait_for(
        lambda: _find_message(linked_ctx, post, unread_only=True),
        timeout=25,
        message="el servidor no recibió mensajes tras el reinicio",
    )
    _drain_unread(linked_ctx)


# ---------------------------------------------------------------------------
# Bandeja de entrada
# ---------------------------------------------------------------------------
def test_inbox_captures_message_with_reply_context(linked_ctx: Any, shared_fake: Any) -> None:
    _drain_unread(linked_ctx)
    mark = _mark("REPLY")

    sent = linked_ctx.run("send", f"{mark} pregunta al owner", "--json", timeout=CMD_TIMEOUT)
    assert sent.code == 0, sent.stderr
    bot_message_id = int(sent.json()["message_ids"][0])

    shared_fake.send_text(f"{mark} respuesta del owner", reply_to=bot_message_id)

    item = wait_for(
        lambda: _find_message(linked_ctx, f"{mark} respuesta", unread_only=True),
        timeout=25,
        message="la respuesta del owner no apareció en la bandeja",
    )
    assert item["type"] == "message"
    assert item["kind"] == "message"
    assert item["unread"] is True
    assert item["chat_id"] == OWNER_CHAT_ID
    assert item["from_username"] == "owner_test"
    reply = item.get("reply_to") or {}
    assert reply.get("message_id") == bot_message_id
    assert "pregunta al owner" in str(reply.get("text") or "")
    assert reply.get("direction") == "out"

    # `get` marca leído y devuelve el texto completo.
    got = linked_ctx.run("inbox", "get", str(item["id"]), "--json", timeout=CMD_TIMEOUT)
    assert got.code == 0, got.stderr
    payload = got.json()
    assert payload["read"] is True
    assert mark in payload["item"]["text"]

    remaining = linked_ctx.run("inbox", "list", "--unread", "--json", timeout=CMD_TIMEOUT)
    assert remaining.code == 0
    assert not any(
        entry.get("id") == item["id"] for entry in remaining.json().get("items") or []
    )


def test_inbox_captures_attachment_with_caption(linked_ctx: Any, shared_fake: Any) -> None:
    _drain_unread(linked_ctx)
    mark = _mark("CAPTION")
    content = b"datos del owner \x00\x01" * 10
    shared_fake.send_document(content, f"{mark}.bin", caption=f"{mark} con caption")

    item = wait_for(
        lambda: next(
            (
                entry
                for entry in (
                    linked_ctx.run("inbox", "list", "--type", "messages", "--unread", "--json")
                    .json()
                    .get("items")
                    or []
                )
                if mark in str(entry.get("text") or "")
            ),
            None,
        ),
        timeout=25,
        message="el mensaje con adjunto no se encoló",
    )
    assert item["type"] == "message"
    files = item.get("files") or []
    assert files and files[0]["kind"] == "document"
    assert files[0]["name"] == f"{mark}.bin"
    downloaded = files[0].get("path")
    assert downloaded and downloaded.endswith(".bin")
    with open(downloaded, "rb") as handle:
        assert handle.read() == content
    _drain_unread(linked_ctx)


def test_inbox_wait_receives_live_message(linked_ctx: Any, shared_fake: Any) -> None:
    _drain_unread(linked_ctx)
    mark = _mark("WAIT")
    process = linked_ctx.start("inbox", "wait", "--timeout", "30", "--json")
    try:
        time.sleep(0.6)  # deja que el CLI se suscriba
        shared_fake.send_text(f"{mark} mensaje en vivo")
        result = process.wait(timeout=45)
    finally:
        process.kill()
    assert result.code == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert payload["timed_out"] is False
    assert mark in payload["item"]["text"]


def test_inbox_wait_times_out(linked_ctx: Any) -> None:
    _drain_unread(linked_ctx)
    result = linked_ctx.run("inbox", "wait", "--timeout", "1", "--json", timeout=30)
    assert result.code == 3, f"stdout={result.stdout}\nstderr={result.stderr}"
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert payload["timed_out"] is True
    assert payload["item"] is None


# ---------------------------------------------------------------------------
# Apagado (va al final: deja el módulo sin servidor hasta el próximo test)
# ---------------------------------------------------------------------------
def test_server_shutdown_and_restart_manually(linked_ctx: Any) -> None:
    _drain_unread(linked_ctx)
    result = linked_ctx.run("server", "shutdown", "--json", timeout=45)
    assert result.code == 0, result.stderr
    payload = result.json()
    assert payload["ok"] is True
    assert payload["was_running"] is True
    assert payload["stopped"] is True
    wait_for(
        lambda: linked_ctx.daemon_pid() is None,
        timeout=15,
        message="el proceso del servidor sigue vivo tras shutdown",
    )

    status = linked_ctx.run("server", "status", "--json", timeout=CMD_TIMEOUT)
    assert status.json()["running"] is False

    started = linked_ctx.run("server", "--json", timeout=90)
    assert started.code == 0, started.stderr
    assert started.json()["started"] is True
    assert started.json()["pid"]
