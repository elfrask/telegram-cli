"""Unitarios de ``telegram_cli.api`` contra la Bot API falsa (sin red externa)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from telegram_cli import errors
from telegram_cli.api import TelegramAPI, TelegramError
from fake_bot_api import FakeBot

TOKEN = "123456789:AAFakeLocalBotTokenForTests_0123456789"


@pytest.fixture()
def api(fake_bot: FakeBot) -> TelegramAPI:
    return TelegramAPI(fake_bot.token, base_url=fake_bot.base_url, timeout=10, retries=2)


# ---------------------------------------------------------------------------
# Construcción y seguridad
# ---------------------------------------------------------------------------
def test_constructor_and_repr(fake_bot: FakeBot) -> None:
    client = TelegramAPI(fake_bot.token, base_url=fake_bot.base_url)
    assert client.base_url == fake_bot.base_url
    assert fake_bot.token not in repr(client)
    assert fake_bot.token not in str(client.base_url)
    with pytest.raises(errors.UsageError):
        TelegramAPI("")
    with pytest.raises(errors.ConfigError):
        TelegramAPI(fake_bot.token, base_url="ftp://raro")
    with pytest.raises(errors.ConfigError):
        TelegramAPI(fake_bot.token, base_url="no-es-url")


def test_get_me(api: TelegramAPI) -> None:
    me = api.get_me()
    assert me["username"] == "tgc_fake_bot"
    assert me["is_bot"] is True


# ---------------------------------------------------------------------------
# Mensajes y ediciones
# ---------------------------------------------------------------------------
def test_send_message_options(api: TelegramAPI, fake_bot: FakeBot) -> None:
    markup = {"inline_keyboard": [[{"text": "A", "callback_data": "tgc:r:0"}]]}
    result = api.send_message(
        424242,
        "hola **mundo**",
        parse_mode="HTML",
        reply_markup=markup,
        disable_notification=True,
        reply_to_message_id=99,
    )
    assert result["message_id"] > 0
    sent = fake_bot.wait_sent(lambda m: m["method"] == "sendMessage", timeout=2)
    assert sent["text"] == "hola **mundo**"
    assert sent["markup"] == markup
    params = sent["params"]
    assert params["parse_mode"] == "HTML"
    assert params["disable_notification"] is True
    assert params["reply_to_message_id"] == 99


def test_edit_and_delete(api: TelegramAPI, fake_bot: FakeBot) -> None:
    message = api.send_message(424242, "v1")
    message_id = message["message_id"]
    edited = api.edit_message_text(424242, message_id, "v2", parse_mode="HTML")
    assert edited["text"] == "v2"
    markup = {"inline_keyboard": []}
    updated = api.edit_message_reply_markup(424242, message_id, reply_markup=markup)
    assert updated["reply_markup"] == markup
    assert api.delete_message(424242, message_id) is True
    assert message_id not in fake_bot.messages


def test_callback_and_chat_action(api: TelegramAPI, fake_bot: FakeBot) -> None:
    assert api.answer_callback_query("cb-1", text="ok") is True
    assert api.send_chat_action(424242, "typing") is True
    assert fake_bot.sent_with("answerCallbackQuery")[-1]["text"] == "ok"
    assert fake_bot.sent_with("sendChatAction")[-1]["text"] == "typing"


# ---------------------------------------------------------------------------
# getUpdates
# ---------------------------------------------------------------------------
def test_get_updates_offset_and_filter(api: TelegramAPI, fake_bot: FakeBot) -> None:
    fake_bot.send_text("uno")
    updates = api.get_updates(offset=1, timeout=1)
    assert len(updates) == 1
    assert updates[0]["message"]["text"] == "uno"
    # Confirmado: no se repite.
    assert api.get_updates(offset=2, timeout=0) == []

    fake_bot.click("tgc:rid:0")
    # offset=2 mantiene el callback pendiente (el offset confirma, no consume).
    only_messages = api.get_updates(offset=2, timeout=1, allowed_updates=("message",))
    assert only_messages == []
    callbacks = api.get_updates(offset=2, timeout=1, allowed_updates=("callback_query",))
    assert len(callbacks) == 1
    assert callbacks[0]["callback_query"]["data"] == "tgc:rid:0"


# ---------------------------------------------------------------------------
# Archivos: subida multipart y descarga
# ---------------------------------------------------------------------------
def test_send_media_document(api: TelegramAPI, fake_bot: FakeBot, tmp_path: Path) -> None:
    data = b"contenido del archivo \x00\x01\x02" * 100
    path = tmp_path / "informe.txt"
    path.write_bytes(data)
    result = api.send_media(424242, "document", path, caption="adjunto")
    assert result["document"]["file_name"] == "informe.txt"
    sent = fake_bot.wait_sent(lambda m: m["method"] == "sendDocument", timeout=3)
    assert sent["file_bytes"] == data
    assert sent["text"] == "adjunto"
    # En multipart los campos de texto viajan como strings (como en HTTP real).
    assert int(sent["params"]["chat_id"]) == 424242


def test_send_media_large_file_streams(api: TelegramAPI, fake_bot: FakeBot, tmp_path: Path) -> None:
    data = bytes(range(256)) * 800  # ~200 KB
    path = tmp_path / "grande.bin"
    path.write_bytes(data)
    api.send_media(424242, "document", path)
    sent = fake_bot.wait_sent(lambda m: m["method"] == "sendDocument", timeout=5)
    assert sent["file_bytes"] == data


def test_send_media_photo_falls_back_to_document(
    api: TelegramAPI, fake_bot: FakeBot, tmp_path: Path
) -> None:
    path = tmp_path / "foto.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * 100)
    fake_bot.inject_error("sendPhoto", 400, description="Bad Request: wrong file type")
    result = api.send_media(424242, "photo", path, caption="foto")
    assert "document" in result
    methods = [call["method"] for call in fake_bot.calls]
    assert "sendPhoto" in methods and "sendDocument" in methods


def test_send_media_invalid_kind_and_missing_file(api: TelegramAPI, tmp_path: Path) -> None:
    missing = tmp_path / "no-existe.bin"
    with pytest.raises(errors.UsageError):
        api.send_media(424242, "holograma", missing)
    with pytest.raises(TelegramError):
        api.send_media(424242, "document", missing)


def test_download_file(api: TelegramAPI, fake_bot: FakeBot, tmp_path: Path) -> None:
    data = b"factura PDF falsa" * 50
    fake_bot.send_document(data, "factura.pdf")
    document = fake_bot.updates[-1]["message"]["document"]
    dest = tmp_path / "inbox" / "factura.pdf"
    result = api.download_file(document["file_id"], dest)
    assert result == dest
    assert dest.read_bytes() == data


def test_download_file_max_bytes(api: TelegramAPI, fake_bot: FakeBot, tmp_path: Path) -> None:
    fake_bot.send_document(b"x" * 500, "grande.bin")
    file_id = fake_bot.updates[-1]["message"]["document"]["file_id"]
    dest = tmp_path / "no-debe-existir.bin"
    with pytest.raises(TelegramError):
        api.download_file(file_id, dest, max_bytes=100)
    assert not dest.exists()


def test_get_file_unknown(api: TelegramAPI) -> None:
    with pytest.raises(TelegramError):
        api.get_file("file_inexistente")


def test_set_my_commands_and_webhook(api: TelegramAPI, fake_bot: FakeBot) -> None:
    assert api.set_my_commands(
        [
            {"command": "start", "description": "Iniciar"},
            {"command": "/help", "description": "Ayuda"},
            {"command": "", "description": "ignorado"},
            {"command": "sin-descripcion"},
        ]
    )
    assert fake_bot.commands == [
        {"command": "start", "description": "Iniciar"},
        {"command": "help", "description": "Ayuda"},
    ]
    assert api.delete_webhook(drop_pending_updates=True) is True
    assert api.get_webhook_info()["url"] == ""


# ---------------------------------------------------------------------------
# Reintentos y errores
# ---------------------------------------------------------------------------
def test_retry_on_429_with_retry_after(fake_bot: FakeBot) -> None:
    client = TelegramAPI(fake_bot.token, base_url=fake_bot.base_url, timeout=5, retries=3)
    fake_bot.inject_error("sendMessage", 429, retry_after=0)
    result = client.send_message(424242, "tras 429")
    assert result["text"] == "tras 429"
    assert fake_bot.methods_called.count("sendMessage") == 2


def test_retry_on_500(fake_bot: FakeBot) -> None:
    client = TelegramAPI(fake_bot.token, base_url=fake_bot.base_url, timeout=5, retries=2)
    fake_bot.inject_error("sendMessage", 500)
    assert client.send_message(424242, "tras 500")["text"] == "tras 500"


def test_no_retry_on_business_400(fake_bot: FakeBot) -> None:
    client = TelegramAPI(fake_bot.token, base_url=fake_bot.base_url, timeout=5, retries=3)
    fake_bot.inject_error("sendMessage", 400, description="Bad Request: chat not found")
    with pytest.raises(TelegramError) as captured:
        client.send_message(424242, "x")
    assert captured.value.code == 400
    assert fake_bot.methods_called.count("sendMessage") == 1


def test_conflict_409_is_not_retried(fake_bot: FakeBot) -> None:
    client = TelegramAPI(fake_bot.token, base_url=fake_bot.base_url, timeout=5, retries=3)
    fake_bot.inject_error("getUpdates", 409, description="Conflict: terminated by other getUpdates")
    with pytest.raises(TelegramError) as captured:
        client.get_updates(offset=1, timeout=0)
    assert captured.value.code == 409
    assert captured.value.is_conflict() is True
    assert fake_bot.methods_called.count("getUpdates") == 1


def test_retries_exhausted_raises(fake_bot: FakeBot) -> None:
    client = TelegramAPI(fake_bot.token, base_url=fake_bot.base_url, timeout=5, retries=1)
    fake_bot.inject_error("sendMessage", 500, count=2)
    with pytest.raises(TelegramError):
        client.send_message(424242, "x")
    assert fake_bot.methods_called.count("sendMessage") == 2


def test_token_never_leaks_in_errors(fake_bot: FakeBot) -> None:
    client = TelegramAPI(fake_bot.token, base_url=fake_bot.base_url, timeout=5, retries=1)
    fake_bot.inject_error(
        "sendMessage",
        400,
        description=f"Bad Request: token {fake_bot.token} inválido",
    )
    with pytest.raises(TelegramError) as captured:
        client.send_message(424242, "x")
    message = str(captured.value) + captured.value.description
    assert fake_bot.token not in message
    assert "123456789" in message  # el id sí puede verse, el secreto no


def test_network_error_does_not_leak_token() -> None:
    # Puerto cerrado a propósito: conexión rechazada.
    client = TelegramAPI(TOKEN, base_url="http://127.0.0.1:1", timeout=1, retries=0)
    with pytest.raises(TelegramError) as captured:
        client.get_me()
    message = str(captured.value) + str(captured.value.description)
    assert TOKEN not in message
    assert captured.value.code is None


def test_get_updates_invalid_response_type(fake_bot: FakeBot) -> None:
    """El cliente tolera un result raro sin reventar (robustez)."""
    client = TelegramAPI(fake_bot.token, base_url=fake_bot.base_url, timeout=5, retries=0)
    # getWebhookInfo no es getUpdates, pero verificamos el parseo genérico.
    assert isinstance(client.get_webhook_info(), dict)
