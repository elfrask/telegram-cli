"""E2E de ``tgc ask`` encadenado (v1.2): varias preguntas en un comando.

Cubre la cadena ``--next``, texto libre ACTIVO POR DEFECTO, botón
"✍️ Otra respuesta", cancelación (botón, texto y ``/cancel``), ``--no-free-text``,
``--no-cancel``, timeout por pregunta, ``--total-timeout``, ``--no-wait``+``wait``,
``multi``, compatibilidad v1.1 y el esquema JSON de ``AskResult``.

Se salta automáticamente mientras daemon/cli v1.2 no estén implementados, para no
romper la suite del resto del equipo durante el desarrollo en paralelo.
"""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any

import pytest

from conftest import CMD_TIMEOUT, TgcContext
from e2e_helpers import (
    baseline,
    button_by_index,
    button_by_text,
    buttons,
    click,
    wait_message,
    wait_sent,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
ASK_INDEX_CANCEL = -1
ASK_INDEX_TEXT = -2
ASK_INDEX_DONE = -3


def _v12_ready() -> bool:
    try:
        from telegram_cli import protocol

        if not hasattr(protocol, "AskQuestion") or not hasattr(protocol, "ASK_INDEX_CANCEL"):
            return False
        cli_src = (REPO_ROOT / "telegram_cli" / "cli.py").read_text(encoding="utf-8")
        daemon_src = (REPO_ROOT / "telegram_cli" / "daemon.py").read_text(encoding="utf-8")
        return (
            '"--next"' in cli_src
            and "--total-timeout" in cli_src
            and '"questions"' in daemon_src
            and "total_timeout" in daemon_src
        )
    except Exception:  # pragma: no cover - durante desarrollo en paralelo
        return False


pytestmark = pytest.mark.skipif(
    not _v12_ready(), reason="v1.2 (ask encadenado) aún no implementado"
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _mark(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _ask(ctx: TgcContext, *args: str):
    """Lanza ``tgc ask ... --json`` en segundo plano."""
    return ctx.start("ask", *args, "--json")


def _wait_question(fake: Any, fragment: str, *, since: int, timeout: float = 25.0):
    return wait_message(fake, fragment, since=since, timeout=timeout)


def _messages_since(fake: Any, since: int) -> list[Any]:
    return [
        entry for entry in fake.sent[since:] if entry["method"] == "sendMessage"
    ]


def _finish(process: Any, *, expect_exit: int = 0, timeout: float = CMD_TIMEOUT) -> dict[str, Any]:
    result = process.wait(timeout=timeout)
    assert result.code == expect_exit, (
        f"exit {result.code} != {expect_exit}\nstdout: {result.stdout}\nstderr: {result.stderr}"
    )
    payload = result.json()
    assert isinstance(payload, dict)
    return payload


def _response(payload: dict[str, Any], index: int) -> dict[str, Any]:
    responses = payload.get("responses")
    assert isinstance(responses, list) and len(responses) > index, payload
    return responses[index]


def _click_text(fake: Any, sent: Any, label: str) -> None:
    click(fake, sent, text=label)


def _click_index(fake: Any, sent: Any, index: int) -> None:
    click(fake, sent, index=index)


def _send_text(fake: Any, text: str, *, reply_to: int | None = None) -> None:
    fake.send_text(text, reply_to=reply_to)


# ---------------------------------------------------------------------------
# 1) Cadena de 2: Q1 por botón + Q2 por texto libre (sin flag)
# ---------------------------------------------------------------------------
def test_chain_two_button_then_free_text(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("CH2")
    since = baseline(shared_fake)
    process = _ask(
        linked_ctx,
        f"{mark} Q1 ¿Color favorito?",
        "--option", "a,Alpha", "--option", "b,Beta",
        "--next", f"{mark} Q2 ¿Comentario?",
        "--option", "c,Gamma",
        "--timeout", "30",
    )
    try:
        q1 = _wait_question(shared_fake, f"{mark} Q1", since=since)
        # La Q2 no debe enviarse antes de responder la Q1.
        assert not any(f"{mark} Q2" in (entry.get("text") or "")
                       for entry in _messages_since(shared_fake, since))
        _click_text(shared_fake, q1, "Alpha")
        q2 = _wait_question(shared_fake, f"{mark} Q2", since=since)
        assert q2["message_id"] != q1["message_id"]
        # Texto libre SIN --free-text: nuevo default v1.2.
        _send_text(shared_fake, "me gusta el azul")
        payload = _finish(process)
    except BaseException:
        process.kill()
        raise

    assert payload["status"] == "answered"
    assert payload["total"] == 2
    assert len(payload["responses"]) == 2
    first, second = _response(payload, 0), _response(payload, 1)
    assert first["index"] == 0 and first["status"] == "answered"
    assert first["value"] == "a" and first["label"] == "Alpha"
    assert second["index"] == 1 and second["status"] == "answered"
    assert second["text"] == "me gusta el azul"
    assert second["value"] == "me gusta el azul"
    assert payload["cancelled_at"] is None
    # Compatibilidad v1.1: la primera pregunta sigue en los campos de nivel raíz.
    assert payload["value"] == "a"
    assert payload["label"] == "Alpha"
    # La Q1 se editó (quitando el teclado) al responderse.
    edits = [
        entry for entry in shared_fake.sent[since:]
        if entry["method"] == "editMessageText"
        and entry["message_id"] == q1["message_id"]
    ]
    assert edits
    assert edits[-1]["markup"] == {"inline_keyboard": []}


# ---------------------------------------------------------------------------
# 2) Cadena de 3 con opciones distintas y orden estricto
# ---------------------------------------------------------------------------
def test_chain_three_distinct_options(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("CH3")
    since = baseline(shared_fake)
    process = _ask(
        linked_ctx,
        f"{mark} Q1 Elige entorno",
        "--option", "dev,Desarrollo", "--option", "prod,Producción",
        "--next", f"{mark} Q2 Elige prioridad",
        "--option", "low,Baja", "--option", "high,Alta",
        "--next", f"{mark} Q3 Elige ventana",
        "--option", "now,Ahora", "--option", "later,Después",
        "--timeout", "30",
    )
    try:
        q1 = _wait_question(shared_fake, f"{mark} Q1", since=since)
        assert not any(f"{mark} Q2" in (entry.get("text") or "")
                       for entry in _messages_since(shared_fake, since))
        _click_text(shared_fake, q1, "Producción")
        q2 = _wait_question(shared_fake, f"{mark} Q2", since=since)
        assert not any(f"{mark} Q3" in (entry.get("text") or "")
                       for entry in _messages_since(shared_fake, since))
        _click_text(shared_fake, q2, "Alta")
        q3 = _wait_question(shared_fake, f"{mark} Q3", since=since)
        _click_text(shared_fake, q3, "Ahora")
        payload = _finish(process)
    except BaseException:
        process.kill()
        raise

    assert payload["status"] == "answered"
    assert payload["total"] == 3
    assert len(payload["responses"]) == 3
    assert [item["index"] for item in payload["responses"]] == [0, 1, 2]
    assert [item["value"] for item in payload["responses"]] == ["prod", "high", "now"]
    # Una pregunta = un mensaje; no se repitieron ni se mezclaron.
    question_messages = [
        entry for entry in _messages_since(shared_fake, since)
        if any(f"{mark} Q{index}" in (entry.get("text") or "") for index in (1, 2, 3))
    ]
    assert len(question_messages) == 3
    assert len({entry["message_id"] for entry in question_messages}) == 3


# ---------------------------------------------------------------------------
# 3) "✍️ Otra respuesta" habilita el texto aunque --no-free-text
# ---------------------------------------------------------------------------
def test_chain_other_answer_button_accepts_text(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("CHTXT")
    since = baseline(shared_fake)
    process = _ask(
        linked_ctx,
        f"{mark} Q1 ¿Ciudad?",
        "--option", "mdp,Mar del Plata",
        "--no-free-text",
        "--next", f"{mark} Q2 ¿Zona?",
        "--option", "centro,Centro",
        "--timeout", "30",
    )
    try:
        q1 = _wait_question(shared_fake, f"{mark} Q1", since=since)
        # Con --no-free-text, un texto normal NO responde la pregunta.
        _send_text(shared_fake, "Rosario")
        time.sleep(0.6)
        assert process.poll() is None, "el texto no debía resolver la pregunta"
        # El botón "Otra respuesta" habilita el texto.
        _click_text(shared_fake, q1, "Otra respuesta")
        time.sleep(0.2)
        _send_text(shared_fake, "Rosario")
        q2 = _wait_question(shared_fake, f"{mark} Q2", since=since)
        _click_text(shared_fake, q2, "Centro")
        payload = _finish(process)
    except BaseException:
        process.kill()
        raise

    assert payload["status"] == "answered"
    first = _response(payload, 0)
    assert first["status"] == "answered"
    assert first["text"] == "Rosario"
    assert first["value"] == "Rosario"


# ---------------------------------------------------------------------------
# 4) Cancelar con el botón en la Q2: se conserva la Q1
# ---------------------------------------------------------------------------
def test_chain_cancel_button_keeps_previous_answers(
    linked_ctx: TgcContext, shared_fake
) -> None:
    mark = _mark("CHCAN")
    since = baseline(shared_fake)
    process = _ask(
        linked_ctx,
        f"{mark} Q1 ¿Seguimos?",
        "--option", "si,Sí", "--option", "no,No",
        "--next", f"{mark} Q2 ¿Seguro?",
        "--option", "si,Sí", "--option", "no,No",
        "--timeout", "30",
    )
    try:
        q1 = _wait_question(shared_fake, f"{mark} Q1", since=since)
        _click_text(shared_fake, q1, "Sí")
        q2 = _wait_question(shared_fake, f"{mark} Q2", since=since)
        _click_text(shared_fake, q2, "Cancelar")
        payload = _finish(process, expect_exit=3)
    except BaseException:
        process.kill()
        raise

    assert payload["status"] == "cancelled"
    assert payload["cancelled_at"] == 1
    assert payload["total"] == 2
    assert payload["responses"], "la respuesta de la Q1 debe conservarse"
    first = _response(payload, 0)
    assert first["value"] == "si"
    assert first["status"] == "answered"


# ---------------------------------------------------------------------------
# 5) Cancelar escribiendo "cancelar" y con /cancel
# ---------------------------------------------------------------------------
def test_chain_cancel_by_typing_cancelar(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("CHWORD")
    since = baseline(shared_fake)
    process = _ask(
        linked_ctx,
        f"{mark} Q1 ¿Empezamos?",
        "--option", "si,Sí",
        "--next", f"{mark} Q2 ¿Continuamos?",
        "--option", "si,Sí",
        "--timeout", "30",
    )
    try:
        q1 = _wait_question(shared_fake, f"{mark} Q1", since=since)
        _click_text(shared_fake, q1, "Sí")
        _wait_question(shared_fake, f"{mark} Q2", since=since)
        _send_text(shared_fake, "cancelar")
        payload = _finish(process, expect_exit=3)
    except BaseException:
        process.kill()
        raise
    assert payload["status"] == "cancelled"
    assert payload["cancelled_at"] == 1
    assert _response(payload, 0)["value"] == "si"


def test_chain_cancel_with_slash_cancel(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("CHSLASH")
    since = baseline(shared_fake)
    process = _ask(
        linked_ctx,
        f"{mark} Q1 ¿Hacemos deploy?",
        "--option", "si,Sí",
        "--next", f"{mark} Q2 ¿Ahora?",
        "--option", "si,Sí",
        "--timeout", "30",
    )
    try:
        _wait_question(shared_fake, f"{mark} Q1", since=since)
        _send_text(shared_fake, "/cancel")
        payload = _finish(process, expect_exit=3)
    except BaseException:
        process.kill()
        raise
    assert payload["status"] == "cancelled"
    assert payload["cancelled_at"] == 0
    assert payload["responses"] == []


# ---------------------------------------------------------------------------
# 6) --no-free-text: el texto se ignora (pista) y el botón sí responde
# ---------------------------------------------------------------------------
def test_no_free_text_ignores_typed_message(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("CHNOFREE")
    since = baseline(shared_fake)
    process = _ask(
        linked_ctx,
        f"{mark} Q1 ¿Opción?",
        "--option", "a,Alpha", "--option", "b,Beta",
        "--no-free-text",
        "--timeout", "30",
    )
    try:
        q1 = _wait_question(shared_fake, f"{mark} Q1", since=since)
        _send_text(shared_fake, "respuesta escrita")
        time.sleep(0.7)
        assert process.poll() is None, "--no-free-text no debía aceptar texto"
        _click_text(shared_fake, q1, "Beta")
        payload = _finish(process)
    except BaseException:
        process.kill()
        raise
    assert payload["status"] == "answered"
    assert _response(payload, 0)["value"] == "b"


# ---------------------------------------------------------------------------
# 7) --no-cancel: no aparece el botón Cancelar
# ---------------------------------------------------------------------------
def test_no_cancel_flag_removes_cancel_button(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("CHNOCANCEL")
    since = baseline(shared_fake)
    process = _ask(
        linked_ctx,
        f"{mark} Q1 ¿Opción?",
        "--option", "a,Alpha",
        "--no-cancel",
        "--timeout", "30",
    )
    try:
        q1 = _wait_question(shared_fake, f"{mark} Q1", since=since)
        labels = [button["text"] for button in buttons(q1["markup"])]
        assert not any("cancelar" in label.lower() for label in labels), labels
        assert any("otra respuesta" in label.lower() for label in labels), labels
        _click_text(shared_fake, q1, "Alpha")
        payload = _finish(process)
    except BaseException:
        process.kill()
        raise
    assert payload["status"] == "answered"


# ---------------------------------------------------------------------------
# 8) Timeout de la segunda pregunta conservando la primera
# ---------------------------------------------------------------------------
def test_chain_timeout_on_second_question(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("CHTIME")
    since = baseline(shared_fake)
    started = time.monotonic()
    process = _ask(
        linked_ctx,
        f"{mark} Q1 ¿Rápido?",
        "--option", "si,Sí",
        "--next", f"{mark} Q2 ¿Sin respuesta?",
        "--option", "si,Sí",
        "--timeout", "1",
    )
    try:
        q1 = _wait_question(shared_fake, f"{mark} Q1", since=since)
        _click_text(shared_fake, q1, "Sí")
        _wait_question(shared_fake, f"{mark} Q2", since=since)
        payload = _finish(process, expect_exit=3, timeout=30)
    except BaseException:
        process.kill()
        raise
    assert payload["status"] == "timeout"
    assert time.monotonic() - started < 20
    responses = payload["responses"]
    assert len(responses) == 2
    assert responses[0]["status"] == "answered" and responses[0]["value"] == "si"
    assert responses[1]["status"] == "timeout"


# ---------------------------------------------------------------------------
# 9) --total-timeout corta la cadena completa
# ---------------------------------------------------------------------------
def test_chain_total_timeout_cuts_remaining(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("CHTOTAL")
    since = baseline(shared_fake)
    started = time.monotonic()
    process = _ask(
        linked_ctx,
        f"{mark} Q1 ¿Primera?",
        "--option", "si,Sí",
        "--next", f"{mark} Q2 ¿Se cuelga?",
        "--option", "si,Sí",
        "--timeout", "30",
        "--total-timeout", "2",
    )
    try:
        q1 = _wait_question(shared_fake, f"{mark} Q1", since=since)
        _click_text(shared_fake, q1, "Sí")
        _wait_question(shared_fake, f"{mark} Q2", since=since)
        payload = _finish(process, expect_exit=3, timeout=30)
    except BaseException:
        process.kill()
        raise
    assert payload["status"] == "timeout"
    assert time.monotonic() - started < 20
    assert _response(payload, 0)["status"] == "answered"
    assert payload["total"] == 2


# ---------------------------------------------------------------------------
# 10) --no-wait + tgc wait devuelve todas las respuestas
# ---------------------------------------------------------------------------
def test_chain_no_wait_then_wait(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("CHWAIT")
    since = baseline(shared_fake)
    started = linked_ctx.run(
        "ask",
        f"{mark} Q1 ¿Nombre?",
        "--option", "ana,Ana", "--option", "beto,Beto",
        "--next", f"{mark} Q2 ¿Comentario?",
        "--no-wait", "--json", "--timeout", "30",
    )
    assert started.code == 0, f"{started.stdout}\n{started.stderr}"
    payload = started.json()
    assert payload["status"] == "pending"
    request_id = payload["request_id"]
    assert request_id
    q1 = _wait_question(shared_fake, f"{mark} Q1", since=since)
    _click_text(shared_fake, q1, "Ana")
    _wait_question(shared_fake, f"{mark} Q2", since=since)
    _send_text(shared_fake, "todo bien")

    waited = linked_ctx.run("wait", request_id, "--json", timeout=CMD_TIMEOUT)
    assert waited.code == 0, f"{waited.stdout}\n{waited.stderr}"
    result = waited.json()
    assert result["status"] == "answered"
    assert result["total"] == 2
    assert len(result["responses"]) == 2
    assert result["responses"][0]["value"] == "ana"
    assert result["responses"][1]["text"] == "todo bien"
    assert result["request_id"] == request_id


# ---------------------------------------------------------------------------
# 11) multi: opciones acumuladas + "✅ Listo"
# ---------------------------------------------------------------------------
def test_chain_multi_question(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("CHMULTI")
    since = baseline(shared_fake)
    process = _ask(
        linked_ctx,
        f"{mark} Q1 ¿Qué incluimos?",
        "--option", "a,Alpha", "--option", "b,Beta", "--option", "c,Gamma",
        "--multi",
        "--timeout", "30",
    )
    try:
        q1 = _wait_question(shared_fake, f"{mark} Q1", since=since)
        _click_index(shared_fake, q1, 0)
        time.sleep(0.2)
        latest = wait_sent(
            shared_fake,
            lambda entry: entry["method"] in {"editMessageText", "editMessageReplyMarkup"}
            and "Alpha" in str(entry.get("markup") or "")
            and "✅" in str(entry.get("markup") or ""),
            since=since,
            timeout=10,
        )
        _click_index(shared_fake, latest, 2)
        time.sleep(0.2)
        latest = wait_sent(
            shared_fake,
            lambda entry: entry["method"] in {"editMessageText", "editMessageReplyMarkup"}
            and "Gamma" in str(entry.get("markup") or "")
            and "✅" in str(entry.get("markup") or ""),
            since=since,
            timeout=10,
        )
        done = button_by_index(latest["markup"], ASK_INDEX_DONE)
        assert "Listo" in done["text"]
        click(shared_fake, latest, index=ASK_INDEX_DONE)
        payload = _finish(process)
    except BaseException:
        process.kill()
        raise
    assert payload["status"] == "answered"
    first = _response(payload, 0)
    assert first["values"] == ["a", "c"]
    assert payload["values"] == ["a", "c"]


# ---------------------------------------------------------------------------
# 12) Compatibilidad v1.1: una sola pregunta y --free-text explícito
# ---------------------------------------------------------------------------
def test_single_question_compat_v11(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("COMPAT")
    since = baseline(shared_fake)
    process = _ask(
        linked_ctx,
        f"{mark} ¿Aprobás?",
        "--option", "si,Sí", "--option", "no,No",
        "--timeout", "30",
    )
    try:
        sent = _wait_question(shared_fake, mark, since=since)
        _click_text(shared_fake, sent, "Sí")
        payload = _finish(process)
    except BaseException:
        process.kill()
        raise
    assert payload["status"] == "answered"
    assert payload["total"] == 1
    assert len(payload["responses"]) == 1
    assert _response(payload, 0)["index"] == 0
    # Campos de compatibilidad v1.1.
    assert payload["value"] == "si"
    assert payload["label"] == "Sí"
    assert payload["error"] is None

    # `--free-text` explícito sigue siendo aceptado (aunque ya es el default).
    mark2 = _mark("COMPATFT")
    since2 = baseline(shared_fake)
    process2 = _ask(linked_ctx, f"{mark2} ¿Nombre?", "--free-text", "--timeout", "30")
    try:
        _wait_question(shared_fake, mark2, since=since2)
        _send_text(shared_fake, "Ana")
        payload2 = _finish(process2)
    except BaseException:
        process2.kill()
        raise
    assert payload2["status"] == "answered"
    assert payload2["text"] == "Ana"
    assert _response(payload2, 0)["text"] == "Ana"


def test_single_question_accepts_free_text_by_default(
    linked_ctx: TgcContext, shared_fake
) -> None:
    """v1.2: con opciones pero SIN --free-text, el texto ya responde."""
    mark = _mark("DEFAULTFT")
    since = baseline(shared_fake)
    process = _ask(
        linked_ctx,
        f"{mark} ¿Opinión?",
        "--option", "ok,OK",
        "--timeout", "30",
    )
    try:
        sent = _wait_question(shared_fake, mark, since=since)
        labels = [button["text"] for button in buttons(sent["markup"])]
        assert any("otra respuesta" in label.lower() for label in labels)
        assert any("cancelar" in label.lower() for label in labels)
        _send_text(shared_fake, "texto sin \u00e9nfasis")
        payload = _finish(process)
    except BaseException:
        process.kill()
        raise
    assert payload["status"] == "answered"
    assert payload["text"] == "texto sin énfasis"
    assert _response(payload, 0)["text"] == "texto sin énfasis"


# ---------------------------------------------------------------------------
# 13) Esquema JSON estable y cancelación sin respuestas
# ---------------------------------------------------------------------------
def test_chain_json_schema(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("SCHEMA")
    since = baseline(shared_fake)
    process = _ask(
        linked_ctx,
        f"{mark} Q1 ¿A?",
        "--option", "a,A",
        "--next", f"{mark} Q2 ¿B?",
        "--option", "b,B",
        "--timeout", "30",
    )
    try:
        q1 = _wait_question(shared_fake, f"{mark} Q1", since=since)
        _click_text(shared_fake, q1, "A")
        q2 = _wait_question(shared_fake, f"{mark} Q2", since=since)
        _click_text(shared_fake, q2, "B")
        payload = _finish(process)
    except BaseException:
        process.kill()
        raise

    assert isinstance(payload["status"], str) and payload["status"] == "answered"
    assert isinstance(payload["request_id"], str) and payload["request_id"]
    assert isinstance(payload["total"], int) and payload["total"] == 2
    assert isinstance(payload["responses"], list)
    assert payload["cancelled_at"] is None
    for item in payload["responses"]:
        for key in ("question", "question_id", "index", "status", "value", "label",
                    "text", "values", "elapsed"):
            assert key in item, (key, item)
        assert isinstance(item["index"], int)
        assert item["status"] in {"answered", "timeout", "cancelled", "error"}
        assert isinstance(item["values"], list)
    # Tipos de los campos de compatibilidad.
    assert payload["value"] == "a"
    assert payload["text"] is None
    assert payload["elapsed"] is None or isinstance(payload["elapsed"], (int, float))


def test_chain_cancel_at_first_question_has_no_responses(
    linked_ctx: TgcContext, shared_fake
) -> None:
    mark = _mark("EMPTYRESP")
    since = baseline(shared_fake)
    process = _ask(
        linked_ctx,
        f"{mark} Q1 ¿Algo?",
        "--option", "a,A",
        "--next", f"{mark} Q2 ¿Más?",
        "--option", "b,B",
        "--timeout", "30",
    )
    try:
        q1 = _wait_question(shared_fake, f"{mark} Q1", since=since)
        _click_text(shared_fake, q1, "Cancelar")
        payload = _finish(process, expect_exit=3)
    except BaseException:
        process.kill()
        raise
    assert payload["status"] == "cancelled"
    assert payload["cancelled_at"] == 0
    assert payload["responses"] == []
    assert payload["total"] == 2


# ---------------------------------------------------------------------------
# 14) Sin sesión: exit 4 antes de intentar preguntar
# ---------------------------------------------------------------------------
def test_ask_chain_without_session_exits_4(tgc: TgcContext) -> None:
    result = tgc.run("ask", "Q1", "--next", "Q2", "--json")
    assert result.code == 4, f"{result.code}\n{result.stdout}\n{result.stderr}"
    assert result.json()["ok"] is False


# ---------------------------------------------------------------------------
# 15) Validación de flags: timeouts inválidos → usage exit 2
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "args",
    [
        ["ask", "Q", "--timeout", "0", "--json"],
        ["ask", "Q", "--total-timeout", "0", "--json"],
        ["ask", "Q", "--total-timeout", "-2", "--json"],
        # --next sin texto y --next sin pregunta inicial → usage exit 2.
        ["ask", "Q", "--next", "--json"],
        ["ask", "--next", "X", "--json"],
    ],
)
def test_ask_chain_invalid_timeouts_exit_2(
    linked_ctx: TgcContext, args: list[str]
) -> None:
    result = linked_ctx.run(*args)
    assert result.code == 2, f"{result.code}\n{result.stdout}\n{result.stderr}"
    assert result.json()["ok"] is False
