"""E2E del modo "responder con varias respuestas" de ``tgc ask``.

Cubre el cambio de estado, la edición del mismo mensaje, la acumulación de
respuestas (texto y opciones), aceptar/enviar, volver con aviso de descarte y
las respuestas citando otros mensajes del bot o con caption.
"""

from __future__ import annotations

import time
import uuid
from typing import Any

import pytest

from conftest import CMD_TIMEOUT, TgcContext
from e2e_helpers import (
    baseline,
    buttons,
    click,
    wait_message,
    wait_sent,
)


def _mark(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _ask(ctx: TgcContext, *args: str):
    return ctx.start("ask", *args, "--json")


def _finish(process: Any, *, expect_exit: int = 0, timeout: float = CMD_TIMEOUT) -> dict[str, Any]:
    result = process.wait(timeout=timeout)
    assert result.code == expect_exit, (
        f"exit {result.code} != {expect_exit}\nstdout: {result.stdout}\nstderr: {result.stderr}"
    )
    payload = result.json()
    assert isinstance(payload, dict)
    return payload


def _latest_edit(fake: Any, message_id: int, contains: str, *, since: int):
    return wait_sent(
        fake,
        lambda entry: entry["method"] == "editMessageText"
        and entry["message_id"] == message_id
        and contains in (entry.get("text") or ""),
        since=since,
        timeout=15,
    )


def _labels(entry: Any) -> list[str]:
    return [button["text"] for button in buttons(entry.get("markup"))]


def _enter_multi(fake: Any, sent: Any, *, since: int) -> Any:
    click(fake, sent, text="Responder con varias respuestas")
    return _latest_edit(fake, sent["message_id"], "respuestas múltiples", since=since)


def _click_label(fake: Any, entry: Any, label: str) -> None:
    click(fake, entry, text=label)


def _latest_edit_with_button(fake: Any, message_id: int, label: str, *, since: int):
    return wait_sent(
        fake,
        lambda entry: entry["method"] == "editMessageText"
        and entry["message_id"] == message_id
        and label in str(entry.get("markup") or ""),
        since=since,
        timeout=15,
    )


def test_multi_answers_accumulate_text_and_accept(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("MULTITXT")
    since = baseline(shared_fake)
    process = _ask(linked_ctx, f"{mark} ¿Qué necesitás?", "--timeout", "30")
    try:
        sent = wait_message(shared_fake, mark, since=since, timeout=20)
        state = _enter_multi(shared_fake, sent, since=since)
        labels = _labels(state)
        assert any("Aceptar y enviar" in label for label in labels), labels
        assert any("Volver a modo selección o respuesta única" in label for label in labels), labels

        replies = ["primera respuesta", "segunda respuesta", "tercera respuesta"]
        for index, reply in enumerate(replies, start=1):
            shared_fake.send_text(reply, reply_to=sent["message_id"])
            state = _latest_edit(
                shared_fake,
                sent["message_id"],
                f"{index}. {reply}",
                since=since,
            )

        # No se ensucia el chat: todo se refleja en el mismo mensaje del ask.
        question_messages = [
            entry
            for entry in shared_fake.sent[since:]
            if entry["method"] == "sendMessage"
            and (entry.get("text") or "").startswith(f"{mark}")
        ]
        assert len(question_messages) == 1
        assert "3. tercera respuesta" in (state.get("text") or "")
        assert any("Aceptar y enviar" in label for label in _labels(state))

        _click_label(shared_fake, state, "Aceptar y enviar")
        payload = _finish(process)
    except BaseException:
        process.kill()
        raise

    assert payload["status"] == "answered"
    assert payload["values"] == replies
    assert payload["text"] == "\n".join(replies)
    assert payload["value"] == ",".join(replies)


def test_multi_answers_options_and_text_together(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("MULTIOPT")
    since = baseline(shared_fake)
    process = _ask(
        linked_ctx,
        f"{mark} ¿Qué incluimos?",
        "--option", "a,Alpha", "--option", "b,Beta", "--option", "c,Gamma",
        "--timeout", "30",
    )
    try:
        sent = wait_message(shared_fake, mark, since=since, timeout=20)
        state = _enter_multi(shared_fake, sent, since=since)
        _click_label(shared_fake, state, "Alpha")
        state = wait_sent(
            shared_fake,
            lambda entry: entry["method"] == "editMessageText"
            and entry["message_id"] == sent["message_id"]
            and "1. Alpha" in (entry.get("text") or ""),
            since=since,
            timeout=15,
        )
        _click_label(shared_fake, state, "Gamma")
        state = wait_sent(
            shared_fake,
            lambda entry: entry["method"] == "editMessageText"
            and entry["message_id"] == sent["message_id"]
            and "2. Gamma" in (entry.get("text") or ""),
            since=since,
            timeout=15,
        )
        shared_fake.send_text("nota libre", reply_to=sent["message_id"])
        state = _latest_edit(shared_fake, sent["message_id"], "3. nota libre", since=since)
        _click_label(shared_fake, state, "Aceptar y enviar")
        payload = _finish(process)
    except BaseException:
        process.kill()
        raise

    assert payload["status"] == "answered"
    assert payload["values"] == ["a", "c", "nota libre"]


def test_multi_answers_accept_without_answers_stays_pending(
    linked_ctx: TgcContext, shared_fake
) -> None:
    mark = _mark("MULTIEMPTY")
    since = baseline(shared_fake)
    process = _ask(linked_ctx, f"{mark} ¿Algo?", "--timeout", "30")
    try:
        sent = wait_message(shared_fake, mark, since=since, timeout=20)
        state = _enter_multi(shared_fake, sent, since=since)
        _click_label(shared_fake, state, "Aceptar y enviar")
        time.sleep(0.5)
        assert process.poll() is None, "aceptar sin respuestas no debe cerrar el ask"
        # El bot avisa por callback (sin mandar mensajes nuevos al chat).
        assert any(
            entry["method"] == "answerCallbackQuery"
            and "al menos una respuesta" in (entry.get("text") or "")
            for entry in shared_fake.sent[since:]
        )
        shared_fake.send_text("lista", reply_to=sent["message_id"])
        state = _latest_edit(shared_fake, sent["message_id"], "1. lista", since=since)
        _click_label(shared_fake, state, "Aceptar y enviar")
        payload = _finish(process)
    except BaseException:
        process.kill()
        raise

    assert payload["values"] == ["lista"]


def test_multi_answers_back_with_answers_warns_and_discards(
    linked_ctx: TgcContext, shared_fake
) -> None:
    mark = _mark("MULTIBACK")
    since = baseline(shared_fake)
    process = _ask(linked_ctx, f"{mark} ¿Comentario?", "--timeout", "30")
    try:
        sent = wait_message(shared_fake, mark, since=since, timeout=20)
        state = _enter_multi(shared_fake, sent, since=since)
        shared_fake.send_text("borrador", reply_to=sent["message_id"])
        state = _latest_edit(shared_fake, sent["message_id"], "1. borrador", since=since)

        _click_label(shared_fake, state, "Volver a modo selección o respuesta única")
        state = _latest_edit(
            shared_fake, sent["message_id"], "Se descartarán 1 respuestas", since=since
        )
        labels = _labels(state)
        assert any("Descartar y volver" in label for label in labels), labels
        assert any("Seguir respondiendo" in label for label in labels), labels
        assert any(
            entry["method"] == "answerCallbackQuery"
            and (entry.get("params") or {}).get("show_alert") is True
            and "descartarán" in (entry.get("text") or "")
            for entry in shared_fake.sent[since:]
        )

        # Seguir respondiendo conserva las respuestas.
        _click_label(shared_fake, state, "Seguir respondiendo")
        state = _latest_edit(shared_fake, sent["message_id"], "1. borrador", since=since)
        _click_label(shared_fake, state, "Volver a modo selección o respuesta única")
        state = _latest_edit(
            shared_fake, sent["message_id"], "Se descartarán 1 respuestas", since=since
        )
        _click_label(shared_fake, state, "Descartar y volver")
        state = _latest_edit_with_button(
            shared_fake,
            sent["message_id"],
            "Responder con varias respuestas",
            since=since,
        )
        assert "borrador" not in (state.get("text") or "")

        # Ya en modo normal, un único texto responde y cierra la pregunta.
        shared_fake.send_text("respuesta final", reply_to=sent["message_id"])
        payload = _finish(process)
    except BaseException:
        process.kill()
        raise

    assert payload["status"] == "answered"
    assert payload["text"] == "respuesta final"
    assert payload["values"] == []


def test_multi_answers_back_without_answers_returns_immediately(
    linked_ctx: TgcContext, shared_fake
) -> None:
    mark = _mark("MULTINONE")
    since = baseline(shared_fake)
    process = _ask(linked_ctx, f"{mark} ¿Comentario?", "--timeout", "30")
    try:
        sent = wait_message(shared_fake, mark, since=since, timeout=20)
        state = _enter_multi(shared_fake, sent, since=since)
        _click_label(shared_fake, state, "Volver a modo selección o respuesta única")
        state = _latest_edit_with_button(
            shared_fake,
            sent["message_id"],
            "Responder con varias respuestas",
            since=since,
        )
        assert "respuestas múltiples" not in (state.get("text") or "")
        shared_fake.send_text("una sola", reply_to=sent["message_id"])
        payload = _finish(process)
    except BaseException:
        process.kill()
        raise
    assert payload["text"] == "una sola"


def test_ask_accepts_reply_to_other_bot_message(linked_ctx: TgcContext, shared_fake) -> None:
    """El usuario puede responder la pregunta citando otro mensaje del bot."""
    mark = _mark("MULTIREPLY")
    since = baseline(shared_fake)
    process = _ask(linked_ctx, f"{mark} ¿Confirmás?", "--timeout", "30")
    try:
        sent = wait_message(shared_fake, mark, since=since, timeout=20)
        report = linked_ctx.run("send", f"{mark} reporte", "--json")
        assert report.code == 0, f"{report.stdout}\n{report.stderr}"
        report_payload = report.json()
        report_id = report_payload["message_ids"][0]
        time.sleep(0.2)
        shared_fake.send_text("confirmado", reply_to=report_id)
        payload = _finish(process)
    except BaseException:
        process.kill()
        raise

    assert payload["status"] == "answered"
    assert payload["text"] == "confirmado"


def test_ask_accepts_reply_caption(linked_ctx: TgcContext, shared_fake) -> None:
    """Un caption en una respuesta citando la pregunta también responde."""
    mark = _mark("MULTICAP")
    since = baseline(shared_fake)
    process = _ask(linked_ctx, f"{mark} ¿Adjuntás evidencia?", "--timeout", "30")
    try:
        sent = wait_message(shared_fake, mark, since=since, timeout=20)
        shared_fake.send_photo(
            b"fake-png",
            "evidencia.png",
            caption="evidencia adjunta",
            reply_to=sent["message_id"],
        )
        payload = _finish(process)
    except BaseException:
        process.kill()
        raise

    assert payload["status"] == "answered"
    assert payload["text"] == "evidencia adjunta"


def test_ask_text_file_multiline_question(
    linked_ctx: TgcContext, shared_fake, tmp_path
) -> None:
    mark = _mark("ASKTEXTFILE")
    question = tmp_path / "pregunta.txt"
    question.write_text(
        f"{mark} ¿Seguimos?\n\n───\n🧠 Contexto actual: 123 tokens\n",
        encoding="utf-8",
    )
    since = baseline(shared_fake)
    process = _ask(
        linked_ctx,
        "--text-file", str(question),
        "--option", "si,Sí", "--option", "no,No",
        "--timeout", "30",
    )
    try:
        sent = wait_message(shared_fake, mark, since=since, timeout=20)
        assert "🧠 Contexto actual: 123 tokens" in sent["text"]
        click(shared_fake, sent, text="Sí")
        payload = _finish(process)
    except BaseException:
        process.kill()
        raise

    assert payload["status"] == "answered"
    assert payload["value"] == "si"
