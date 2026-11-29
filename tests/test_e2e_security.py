"""E2E de seguridad: solo el owner interactúa y el token nunca se filtra."""

from __future__ import annotations

import re
import time
import uuid

import pytest

from conftest import CMD_TIMEOUT, TgcContext, wait_for
from e2e_helpers import (
    OTHER_USER_ID,
    OWNER_CHAT_ID,
    OWNER_USER_ID,
    baseline,
    click,
    wait_message,
    wait_sent,
)


def test_non_owner_messages_are_ignored(linked_ctx: TgcContext, shared_fake) -> None:
    assert linked_ctx.run("serve", "--json").code == 0
    since = baseline(shared_fake)
    # Un intruso manda comandos y texto: no debe recibir NADA.
    shared_fake.send_text("/status", user_id=OTHER_USER_ID, chat_id=OTHER_USER_ID,
                          username="intruso")
    shared_fake.send_text("/help", user_id=OTHER_USER_ID, chat_id=OTHER_USER_ID,
                          username="intruso")
    shared_fake.send_text("hola, soy otro", user_id=OTHER_USER_ID, chat_id=OTHER_USER_ID)
    time.sleep(1.2)
    assert [entry for entry in shared_fake.sent[since:] if entry["method"] == "sendMessage"] == []

    # El owner sí recibe respuesta, siempre en SU chat.
    shared_fake.send_text("/status", user_id=424242, chat_id=OWNER_CHAT_ID)
    reply = wait_message(shared_fake, "", since=since, timeout=15)
    assert reply["chat_id"] == OWNER_CHAT_ID
    assert "tgc_fake_bot" in reply["text"] or "Estado" in reply["text"] or "Status" in reply["text"]


def test_group_messages_are_rejected(linked_ctx: TgcContext, shared_fake) -> None:
    since = baseline(shared_fake)
    shared_fake.send_text("/status", user_id=424242, chat_id=-100777888,
                          chat_type="group")
    time.sleep(1.2)
    assert [entry for entry in shared_fake.sent[since:] if entry["method"] == "sendMessage"] == []


def test_non_owner_callback_is_rejected(linked_ctx: TgcContext, shared_fake) -> None:
    mark = f"SEC-{uuid.uuid4().hex[:8]}"
    since = baseline(shared_fake)
    started = linked_ctx.run("ask", f"{mark} ¿Quién eres?", "--option", "si,Sí",
                             "--no-wait", "--json")
    assert started.code == 0, started.stderr
    request_id = started.json()["request_id"]
    sent = wait_message(shared_fake, mark, since=since)

    # El intruso pulsa el botón del owner.
    click(shared_fake, sent, index=0, user_id=OTHER_USER_ID, chat_id=OTHER_USER_ID)
    rejected = wait_sent(
        shared_fake,
        lambda entry: entry["method"] == "answerCallbackQuery"
        and "autoriz" in (entry.get("text") or "").lower(),
        since=since,
        timeout=10,
    )
    assert rejected["text"]
    # La pregunta sigue pendiente para el owner.
    time.sleep(0.3)
    pending = linked_ctx.run("pending", "--json").json()
    assert any(item["request_id"] == request_id for item in pending["items"])

    # El owner responde y sí se resuelve.
    click(shared_fake, sent, index=0)
    waited = linked_ctx.run("wait", request_id, "--json", timeout=CMD_TIMEOUT)
    assert waited.code == 0, f"{waited.stdout}\n{waited.stderr}"
    assert waited.json()["status"] == "answered"


def test_owner_commands_respond(linked_ctx: TgcContext, shared_fake) -> None:
    assert linked_ctx.run("serve", "--json").code == 0
    since = baseline(shared_fake)
    for command in ("/help", "/start", "/status"):
        shared_fake.send_text(command, user_id=424242, chat_id=OWNER_CHAT_ID)
    wait_for(
        lambda: len([
            entry for entry in shared_fake.sent[since:]
            if entry["method"] == "sendMessage"
        ]) >= 3,
        timeout=20,
        message="el daemon no respondió a los tres comandos",
    )
    responses = [
        entry for entry in shared_fake.sent[since:] if entry["method"] == "sendMessage"
    ][:3]
    assert len(responses) == 3
    assert all(entry["chat_id"] == OWNER_CHAT_ID for entry in responses)
    assert any("help" in (entry["text"] or "").lower() for entry in responses)


def _scan_for_token(home, token: str, *, allow_token_file: bool) -> list[str]:
    """Archivos del home que contienen el token (o su patrón)."""
    token_re = re.compile(r"\d{6,}:[A-Za-z0-9_-]{25,}")
    leaked: list[str] = []
    for path in home.rglob("*"):
        if not path.is_file():
            continue
        if path.name == "key.token" and allow_token_file:
            continue
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if token in raw or token_re.search(raw):
            leaked.append(str(path))
    return leaked


def test_token_and_secrets_never_appear_in_files(linked_ctx: TgcContext, shared_fake) -> None:
    # Genera actividad variada: mensaje, ask resuelto y una notificación.
    linked_ctx.run("send", "hola seguridad", "--json")
    started = linked_ctx.run("ask", "¿Seguimos?", "--option", "si,Sí", "--no-wait", "--json")
    time.sleep(0.4)
    request_id = started.json()["request_id"]
    linked_ctx.run("cancel", request_id, "--json")
    linked_ctx.run("notify", "done", "listo", "--json")

    token = shared_fake.token
    # v1.1: el token plano vive SOLO en key.token (por diseño); en el resto de
    # archivos (secrets.json, state.json, history, logs, daemon.log) no aparece.
    assert linked_ctx.token_raw() == token
    leaked = _scan_for_token(linked_ctx.home, token, allow_token_file=True)
    assert leaked == [], f"el token aparece fuera de key.token en: {leaked}"

    # secrets.json tiene la sesión pero nunca el token.
    secrets_raw = linked_ctx.secrets_file.read_text(encoding="utf-8")
    assert token not in secrets_raw
    assert linked_ctx.session_data() is not None
    assert linked_ctx.session_data()["owner"]["user_id"] == OWNER_USER_ID

    # El historial existe, tiene registros y su texto no incluye el token.
    history = linked_ctx.run("history", "--json", "--limit", "100")
    assert history.code == 0, history.stderr
    items = history.json()["items"]
    assert items
    assert token not in history.stdout

    # Con `set token --encrypt` el token deja de existir en claro en TODO el home.
    encrypted = linked_ctx.run("set", "token", token, "--encrypt", "--json")
    assert encrypted.code == 0, f"{encrypted.stdout}\n{encrypted.stderr}"
    assert linked_ctx.token_raw().startswith("{")  # type: ignore[union-attr]
    assert _scan_for_token(linked_ctx.home, token, allow_token_file=False) == []
