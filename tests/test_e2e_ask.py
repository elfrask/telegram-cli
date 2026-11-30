"""E2E de ``tgc ask``: opciones, texto libre, timeout, cancelar, multi, concurrencia."""

from __future__ import annotations

import time
import uuid

import pytest

from conftest import CMD_TIMEOUT, TgcContext, wait_for
from e2e_helpers import (
    OWNER_CHAT_ID,
    baseline,
    button_by_text,
    click,
    json_lines,
    wait_edit,
    wait_sent,
)


def _mark(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _ask_process(ctx: TgcContext, text: str, *extra: str):
    return ctx.start("ask", text, *extra, "--json")


def _ask_message(fake, mark: str, since: int):
    return wait_sent(
        fake,
        lambda entry: entry["method"] == "sendMessage" and mark in (entry.get("text") or ""),
        since=since,
        timeout=20,
    )


# ---------------------------------------------------------------------------
# Opciones con inline keyboard
# ---------------------------------------------------------------------------
def test_ask_options_click_answered(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("ASKOP")
    since = baseline(shared_fake)
    process = _ask_process(linked_ctx, f"{mark} ¿Aprobás el deploy?",
                           "--option", "si,Sí", "--option", "no,No", "--timeout", "25")
    try:
        sent = _ask_message(shared_fake, mark, since)
        labels = [button["text"] for row in sent["markup"]["inline_keyboard"] for button in row]
        # v1.1: solo opciones. v1.2 añade "✍️ Otra respuesta" y "✖ Cancelar"
        # (texto libre por defecto), así que se comprueban las opciones al inicio.
        assert labels[:2] == ["Sí", "No"], labels
        click(shared_fake, sent, index=1)  # valor "no"
        result = process.wait(timeout=CMD_TIMEOUT)
    except BaseException:
        process.kill()
        raise

    assert result.code == 0, f"{result.stdout}\n{result.stderr}"
    payload = result.json()
    assert payload["status"] == "answered"
    assert payload["ok"] is True
    assert payload["value"] == "no"
    assert payload["label"] == "No"
    assert payload["request_id"]
    assert payload["message_id"] == sent["message_id"]
    assert payload["elapsed"] is not None and payload["elapsed"] >= 0

    edit = wait_edit(shared_fake, "✅", since=since, timeout=10)
    assert edit["message_id"] == sent["message_id"]
    assert "No" in edit["text"]
    # El callback se respondió (sin spinner en el móvil).
    assert shared_fake.sent_with("answerCallbackQuery")
    assert edit["markup"] == {"inline_keyboard": []}


def test_ask_free_text_by_reply(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("ASKFREE")
    since = baseline(shared_fake)
    process = _ask_process(linked_ctx, f"{mark} ¿Cómo te llamás?", "--free-text", "--timeout", "25")
    try:
        sent = _ask_message(shared_fake, mark, since)
        # El daemon registra el msg_map (reply_to -> request_id) al recibir la
        # respuesta de sendMessage; si el reply llega antes, se pierde y el ask
        # expira. Dar un margen pequeño evita el flake en runners lentos.
        time.sleep(0.35)
        shared_fake.send_text("Ana", reply_to=sent["message_id"])
        result = process.wait(timeout=CMD_TIMEOUT)
    except BaseException:
        process.kill()
        raise
    assert result.code == 0, f"{result.stdout}\n{result.stderr}"
    payload = result.json()
    assert payload["status"] == "answered"
    assert payload["text"] == "Ana"
    assert payload["value"] == "Ana"
    assert payload["by_username"] == "owner_test"


def test_ask_free_text_single_pending_without_reply(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("ASKPEND")
    since = baseline(shared_fake)
    process = _ask_process(
        linked_ctx, f"{mark} ¿Comentario?", "--option", "ok,OK", "--free-text", "--timeout", "25"
    )
    try:
        _ask_message(shared_fake, mark, since)
        # Sin reply: al ser la única pregunta pendiente con free-text, vale.
        time.sleep(0.2)
        shared_fake.send_text(f"{mark} texto libre")
        result = process.wait(timeout=CMD_TIMEOUT)
    except BaseException:
        process.kill()
        raise
    assert result.code == 0, f"{result.stdout}\n{result.stderr}"
    payload = result.json()
    assert payload["status"] == "answered"
    assert payload["value"] == f"{mark} texto libre"


def test_ask_timeout_exits_3(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("ASKTIME")
    since = baseline(shared_fake)
    started = time.monotonic()
    result = linked_ctx.run("ask", f"{mark} sin respuesta", "--timeout", "1", "--json",
                            timeout=CMD_TIMEOUT)
    elapsed = time.monotonic() - started
    assert result.code == 3, f"{result.code}\n{result.stdout}\n{result.stderr}"
    payload = result.json()
    assert payload["status"] == "timeout"
    assert payload["ok"] is False
    assert elapsed < 15
    edit = wait_edit(shared_fake, "sin respuesta", since=since, timeout=10)
    assert edit["message_id"] == payload["message_id"]


def test_ask_cancel_with_slash_cancel(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("ASKCANCEL")
    since = baseline(shared_fake)
    process = _ask_process(linked_ctx, f"{mark} ¿Seguimos?", "--option", "si,Sí", "--timeout", "30")
    try:
        sent = _ask_message(shared_fake, mark, since)
        shared_fake.send_text("/cancel")
        result = process.wait(timeout=CMD_TIMEOUT)
    except BaseException:
        process.kill()
        raise
    assert result.code == 3, f"{result.code}\n{result.stdout}\n{result.stderr}"
    payload = result.json()
    assert payload["status"] == "cancelled"
    assert payload["ok"] is False
    # El daemon responde al comando /cancel.
    assert wait_sent(
        shared_fake,
        lambda entry: entry["method"] == "sendMessage" and "cancelad" in (entry.get("text") or "").lower(),
        since=since,
        timeout=10,
    )


# ---------------------------------------------------------------------------
# --no-wait / wait / pending / cancel
# ---------------------------------------------------------------------------
def test_ask_no_wait_then_wait_and_pending(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("ASKWAIT")
    since = baseline(shared_fake)
    started = linked_ctx.run("ask", f"{mark} ¿Qué opción?", "--option", "a,Opción A",
                             "--option", "b,Opción B", "--no-wait", "--json")
    assert started.code == 0, started.stderr
    payload = started.json()
    assert payload["status"] == "pending"
    request_id = payload["request_id"]
    assert request_id
    sent = _ask_message(shared_fake, mark, since)

    pending = linked_ctx.run("pending", "--json")
    assert pending.code == 0
    pending_payload = pending.json()
    assert any(item["request_id"] == request_id for item in pending_payload["items"])
    assert pending_payload["count"] >= 1

    click(shared_fake, sent, index=0)
    waited = linked_ctx.run("wait", request_id, "--json")
    assert waited.code == 0, f"{waited.stdout}\n{waited.stderr}"
    waited_payload = waited.json()
    assert waited_payload["status"] == "answered"
    assert waited_payload["value"] == "a"
    assert waited_payload["request_id"] == request_id


def test_ask_cancel_via_cli(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("ASKCLI")
    since = baseline(shared_fake)
    started = linked_ctx.run("ask", f"{mark} pendiente", "--option", "si,Sí",
                             "--no-wait", "--json")
    request_id = started.json()["request_id"]
    _ask_message(shared_fake, mark, since)

    cancelled = linked_ctx.run("cancel", request_id, "--json")
    assert cancelled.code == 0, cancelled.stderr
    assert cancelled.json()["ok"] is True

    waited = linked_ctx.run("wait", request_id, "--json")
    assert waited.code == 3, f"{waited.code}\n{waited.stdout}\n{waited.stderr}"
    assert waited.json()["status"] == "cancelled"

    after = linked_ctx.run("pending", "--json")
    assert not any(item["request_id"] == request_id for item in after.json()["items"])


# ---------------------------------------------------------------------------
# Multi y concurrencia
# ---------------------------------------------------------------------------
def test_ask_multi_options(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("ASKMULTI")
    since = baseline(shared_fake)
    process = _ask_process(
        linked_ctx, f"{mark} ¿Qué incluimos?",
        "--option", "a,Alpha", "--option", "b,Beta", "--option", "c,Gamma",
        "--multi", "--timeout", "25",
    )

    def wait_keyboard(selected_label: str):
        # El daemon refresca el teclado con editMessageReplyMarkup (o texto).
        return wait_sent(
            shared_fake,
            lambda entry: entry["method"] in {"editMessageText", "editMessageReplyMarkup"}
            and selected_label in str(entry.get("markup") or ""),
            since=since,
            timeout=10,
        )

    try:
        sent = _ask_message(shared_fake, mark, since)
        click(shared_fake, sent, index=0)
        keyboard = wait_keyboard("✅ Alpha")
        click(shared_fake, keyboard, index=2)
        keyboard = wait_keyboard("✅ Gamma")
        done_button = button_by_text(keyboard["markup"], "Listo")
        shared_fake.click(done_button["callback_data"], message_id=sent["message_id"])
        result = process.wait(timeout=CMD_TIMEOUT)
    except BaseException:
        process.kill()
        raise
    assert result.code == 0, f"{result.stdout}\n{result.stderr}"
    payload = result.json()
    assert payload["status"] == "answered"
    assert payload["value"] == "a,c"
    assert payload["values"] == ["a", "c"]


def test_two_concurrent_asks_do_not_cross(linked_ctx: TgcContext, shared_fake) -> None:
    mark_a = _mark("ASKA")
    mark_b = _mark("ASKB")
    since = baseline(shared_fake)
    process_a = _ask_process(linked_ctx, f"{mark_a} Pregunta A",
                             "--option", "a,A", "--option", "b,B", "--timeout", "30")
    process_b = _ask_process(linked_ctx, f"{mark_b} Pregunta B",
                             "--option", "a,A", "--option", "b,B", "--timeout", "30")
    try:
        sent_a = _ask_message(shared_fake, mark_a, since)
        sent_b = _ask_message(shared_fake, mark_b, since)
        assert sent_a["message_id"] != sent_b["message_id"]
        # A elige la primera opción; B la segunda.
        click(shared_fake, sent_a, index=0)
        click(shared_fake, sent_b, index=1)
        result_a = process_a.wait(timeout=CMD_TIMEOUT)
        result_b = process_b.wait(timeout=CMD_TIMEOUT)
    except BaseException:
        for process in (process_a, process_b):
            process.kill()
        raise
    payload_a = result_a.json()
    payload_b = result_b.json()
    assert payload_a["status"] == "answered" and payload_a["value"] == "a"
    assert payload_b["status"] == "answered" and payload_b["value"] == "b"
    assert payload_a["request_id"] != payload_b["request_id"]
    assert payload_a["message_id"] == sent_a["message_id"]
    assert payload_b["message_id"] == sent_b["message_id"]


def test_ask_invalid_options_usage(linked_ctx: TgcContext) -> None:
    result = linked_ctx.run("ask", "¿?", "--timeout", "0", "--json")
    assert result.code == 2, f"{result.code}\n{result.stdout}\n{result.stderr}"
