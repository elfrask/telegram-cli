"""E2E del daemon: IPC directo, serve/stop, reinicio con offset y concurrencia."""

from __future__ import annotations

import json
import time
import uuid

import pytest

from conftest import CMD_TIMEOUT, TgcContext, wait_for
from e2e_helpers import baseline, json_lines, wait_message


def _mark(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _client(ctx: TgcContext):
    from telegram_cli.config import Paths
    from telegram_cli.transport import Client

    return Client(Paths(ctx.home), auto_start=False)


# ---------------------------------------------------------------------------
# IPC directo (mismo protocolo que usa el CLI, sin pasar por subproceso)
# ---------------------------------------------------------------------------
def test_ipc_ping_status_and_history(linked_ctx: TgcContext, shared_fake) -> None:
    served = linked_ctx.run("serve", "--json")
    assert served.code == 0, served.stderr
    info = linked_ctx.daemon_info()
    assert info is not None and info["pid"]

    client = _client(linked_ctx)
    try:
        ping = client.call("ping", timeout=5)
        assert ping["ok"] is True
        assert ping["linked"] is True
        assert ping.get("daemon_version")

        status = client.call("status", {}, timeout=5)
        assert status["running"] is True
        assert status["pid"] == info["pid"]
        assert status["port"] == info["port"]
        assert status["linked"] is True
        assert status["bot_username"] == "tgc_fake_bot"
        assert status["owner_user_id"] == 424242

        history = client.call("history", {"limit": 5}, timeout=5)
        assert isinstance(history.get("items"), list)
    finally:
        client.close()


def test_serve_is_idempotent_and_stop(linked_ctx: TgcContext) -> None:
    # Estado limpio: si otro test dejó el daemon vivo, se para primero.
    linked_ctx.run("stop", "--json")
    wait_for(lambda: linked_ctx.daemon_info() is None, timeout=10,
             message="el daemon no se detuvo antes del test")

    first = linked_ctx.run("serve", "--json")
    assert first.code == 0, first.stderr
    payload = json_lines(first)
    assert payload["ok"] is True and payload["started"] is True
    pid = payload["pid"]
    assert pid and payload["port"]

    second = linked_ctx.run("serve", "--json")
    assert second.code == 0
    payload2 = json_lines(second)
    assert payload2["already_running"] is True
    assert payload2["started"] is False
    assert payload2["pid"] == pid

    status = linked_ctx.run("status", "--json")
    assert status.code == 0
    status_payload = status.json()
    assert status_payload["running"] is True
    assert status_payload["daemon"]["pid"] == pid

    stop = linked_ctx.run("stop", "--json")
    assert stop.code == 0
    assert json_lines(stop)["stopped"] is True
    wait_for(lambda: linked_ctx.daemon_info() is None, timeout=10,
             message="daemon.json no desapareció")
    assert linked_ctx.run("stop", "--json").json()["stopped"] is False


def test_restart_persists_offset_and_does_not_duplicate(linked_ctx: TgcContext, shared_fake) -> None:
    served = linked_ctx.run("serve", "--json")
    assert served.code == 0, served.stderr
    since = baseline(shared_fake)
    shared_fake.send_text("/help", user_id=424242, chat_id=424242)
    update_id = shared_fake.updates[-1]["update_id"]
    wait_message(shared_fake, "", since=since, timeout=20)
    replies_before = len([entry for entry in shared_fake.sent if entry["method"] == "sendMessage"])
    wait_for(
        lambda: shared_fake.confirmed_offset > update_id,
        timeout=20,
        message="el daemon no confirmó el offset del update",
    )
    saved_offset = linked_ctx.state_data()["update_offset"]
    assert saved_offset > update_id

    stop = linked_ctx.run("stop", "--json")
    assert stop.code == 0, stop.stderr
    wait_for(lambda: linked_ctx.daemon_info() is None, timeout=10, message="daemon no paró")

    # Al reiniciar NO debe reprocesar /help (offset persistido).
    served = linked_ctx.run("serve", "--json")
    assert served.code == 0, served.stderr
    time.sleep(1.2)
    replies_after_restart = len(
        [entry for entry in shared_fake.sent if entry["method"] == "sendMessage"]
    )
    assert replies_after_restart == replies_before, "el reinicio reprocesó un update viejo"
    assert linked_ctx.state_data()["update_offset"] >= saved_offset

    # Y sigue funcionando con updates nuevos.
    since = baseline(shared_fake)
    shared_fake.send_text("/help", user_id=424242, chat_id=424242)
    wait_message(shared_fake, "", since=since, timeout=20)
    assert len([entry for entry in shared_fake.sent if entry["method"] == "sendMessage"]) > replies_before


def test_concurrent_cli_commands(linked_ctx: TgcContext, shared_fake) -> None:
    mark_a = _mark("CONC-A")
    mark_b = _mark("CONC-B")
    since = baseline(shared_fake)
    process_a = linked_ctx.start("send", f"{mark_a} uno", "--json")
    process_b = linked_ctx.start("send", f"{mark_b} dos", "--json")
    try:
        result_a = process_a.wait(timeout=CMD_TIMEOUT)
        result_b = process_b.wait(timeout=CMD_TIMEOUT)
    except BaseException:
        for process in (process_a, process_b):
            process.kill()
        raise
    assert result_a.code == 0, result_a.stderr
    assert result_b.code == 0, result_b.stderr
    wait_message(shared_fake, mark_a, since=since, timeout=15)
    wait_message(shared_fake, mark_b, since=since, timeout=15)


def test_concurrent_ask_and_send(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("MIX")
    since = baseline(shared_fake)
    ask_process = linked_ctx.start("ask", f"{mark} ¿Pregunta?", "--option", "ok,Vale",
                                   "--timeout", "25", "--json")
    try:
        question = wait_message(shared_fake, mark, since=since, timeout=20)
        sent = linked_ctx.run("send", f"{mark} enviado mientras espera", "--json")
        assert sent.code == 0, sent.stderr
        wait_message(shared_fake, "enviado mientras espera", since=since, timeout=15)
        # Responder la pregunta sin que el send la haya bloqueado.
        shared_fake.click(question["markup"]["inline_keyboard"][0][0]["callback_data"],
                          message_id=question["message_id"])
        result = ask_process.wait(timeout=CMD_TIMEOUT)
    except BaseException:
        ask_process.kill()
        raise
    assert result.code == 0, f"{result.stdout}\n{result.stderr}"
    assert result.json()["status"] == "answered"


def test_status_reports_pending_after_ask_start(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("PENDING")
    started = linked_ctx.run("ask", f"{mark} pendiente", "--option", "si,Sí",
                             "--no-wait", "--json")
    assert started.code == 0, started.stderr
    request_id = started.json()["request_id"]
    status = linked_ctx.run("status", "--json")
    assert status.code == 0
    assert status.json()["running"] is True
    assert status.json()["daemon"]["pending"] >= 1
    linked_ctx.run("cancel", request_id, "--json")
