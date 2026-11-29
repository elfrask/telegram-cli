"""Tests del propio servidor falso de la Bot API (sin producto de por medio).

Verifican que el fake es fiel en lo que la suite E2E necesita: long-poll con
offset, multipart, edición, callbacks, errores inyectados y descarga de archivos.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
import uuid

import pytest

from fake_bot_api import MAX_LONGPOLL, FakeBot


def api(bot: FakeBot, method: str, payload: dict | None = None) -> tuple[int, dict]:
    """Llama a la API falsa como lo haría ``urllib`` (JSON)."""
    url = f"{bot.base_url}/bot{bot.token}/{method}"
    data = json.dumps(payload or {}).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def api_multipart(
    bot: FakeBot,
    method: str,
    fields: dict[str, str],
    files: dict[str, tuple[str, bytes, str]],
) -> tuple[int, dict]:
    """Construye un multipart/form-data a mano (como el cliente real)."""
    boundary = "----FakeBoundary" + uuid.uuid4().hex
    body = bytearray()
    for name, value in fields.items():
        body += f"--{boundary}\r\n".encode()
        body += f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
        body += value.encode("utf-8") + b"\r\n"
    for name, (filename, data, mime) in files.items():
        body += f"--{boundary}\r\n".encode()
        body += (
            f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
        ).encode()
        body += f"Content-Type: {mime}\r\n\r\n".encode()
        body += data + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    request = urllib.request.Request(
        f"{bot.base_url}/bot{bot.token}/{method}",
        data=bytes(body),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


@pytest.fixture()
def bot():
    fake = FakeBot()
    try:
        yield fake
    finally:
        fake.close()


# ---------------------------------------------------------------------------
# Rutas y autenticación
# ---------------------------------------------------------------------------
def test_get_me(bot: FakeBot) -> None:
    status, payload = api(bot, "getMe")
    assert status == 200
    assert payload["ok"] is True
    assert payload["result"]["username"] == bot.bot_username
    assert payload["result"]["is_bot"] is True


def test_bad_token_is_401(bot: FakeBot) -> None:
    url = f"{bot.base_url}/bot999:WRONG/getMe"
    try:
        urllib.request.urlopen(url, timeout=10)
        raised = False
    except urllib.error.HTTPError as exc:
        raised = True
        assert exc.code == 401
        payload = json.loads(exc.read().decode())
        assert payload["ok"] is False and payload["error_code"] == 401
    assert raised, "un token incorrecto debe devolver 401"


def test_unknown_method_is_404(bot: FakeBot) -> None:
    status, payload = api(bot, "makeCoffee")
    assert status == 404
    assert payload["ok"] is False


# ---------------------------------------------------------------------------
# getUpdates: offset, long-poll y cap
# ---------------------------------------------------------------------------
def test_send_text_then_get_updates_confirms_offset(bot: FakeBot) -> None:
    bot.send_text("hola fake")
    status, payload = api(bot, "getUpdates", {"offset": 1, "timeout": 0})
    assert status == 200
    updates = payload["result"]
    assert len(updates) == 1
    message = updates[0]["message"]
    assert message["text"] == "hola fake"
    assert message["from"]["id"] == bot.owner_user_id
    assert updates[0]["update_id"] == 1

    # Con offset=2 el update queda confirmado y no se repite.
    status, payload = api(bot, "getUpdates", {"offset": 2, "timeout": 0})
    assert payload["result"] == []
    assert bot.confirmed_offset == 2


def test_get_updates_long_poll_wakes_on_new_update(bot: FakeBot) -> None:
    def send_later() -> None:
        time.sleep(0.15)
        bot.send_text("despierta")

    thread = threading.Thread(target=send_later)
    thread.start()
    start = time.monotonic()
    status, payload = api(bot, "getUpdates", {"offset": 1, "timeout": 2})
    elapsed = time.monotonic() - start
    thread.join()
    assert status == 200
    assert [u["message"]["text"] for u in payload["result"]] == ["despierta"]
    assert elapsed < 1.8, "el long-poll debe despertar al llegar el update"


def test_get_updates_timeout_is_capped(bot: FakeBot) -> None:
    start = time.monotonic()
    status, payload = api(bot, "getUpdates", {"offset": 1, "timeout": 30})
    elapsed = time.monotonic() - start
    assert payload["result"] == []
    assert elapsed < MAX_LONGPOLL + 1.0, f"cap de long-poll incumplido: {elapsed:.2f}s"
    assert elapsed >= MAX_LONGPOLL - 0.5


def test_callback_click_is_enqueued(bot: FakeBot) -> None:
    api(bot, "sendMessage", {"chat_id": 424242, "text": "elige"})
    message_id = bot.last_sent["message_id"]
    bot.click("tgc:abc123:1", message_id=message_id)
    status, payload = api(bot, "getUpdates", {"offset": 1, "timeout": 1})
    updates = payload["result"]
    callback = [u for u in updates if "callback_query" in u][0]["callback_query"]
    assert callback["data"] == "tgc:abc123:1"
    assert callback["message"]["message_id"] == message_id
    assert callback["from"]["id"] == bot.owner_user_id


def test_updates_from_other_user_have_their_id(bot: FakeBot) -> None:
    bot.send_text("/start ABC12345", user_id=999999, username="intruso")
    update = bot.updates[0]["message"]
    assert update["from"]["id"] == 999999
    assert update["chat"]["id"] == 999999
    assert update["text"] == "/start ABC12345"


# ---------------------------------------------------------------------------
# Envíos del bot: sendMessage / edit / delete / callbacks
# ---------------------------------------------------------------------------
def test_send_edit_delete_flow(bot: FakeBot) -> None:
    status, payload = api(bot, "sendMessage", {"chat_id": 424242, "text": "v1"})
    assert status == 200 and payload["result"]["text"] == "v1"
    message_id = payload["result"]["message_id"]

    status, payload = api(
        bot,
        "editMessageText",
        {"chat_id": 424242, "message_id": message_id, "text": "v2"},
    )
    assert status == 200 and payload["result"]["text"] == "v2"

    send = bot.sent_with("sendMessage")[0]
    edit = bot.sent_with("editMessageText")[0]
    assert send["text"] == "v1" and send["message_id"] == message_id
    assert edit["text"] == "v2" and edit["message_id"] == message_id

    status, payload = api(bot, "deleteMessage", {"chat_id": 424242, "message_id": message_id})
    assert status == 200 and payload["result"] is True
    assert message_id not in bot.messages
    assert bot.sent_with("deleteMessage")[0]["message_id"] == message_id


def test_edit_unknown_message_is_400(bot: FakeBot) -> None:
    status, payload = api(
        bot, "editMessageText", {"chat_id": 424242, "message_id": 999999, "text": "x"}
    )
    assert status == 400
    assert payload["ok"] is False


def test_edit_reply_markup_and_callback_answer(bot: FakeBot) -> None:
    api(bot, "sendMessage", {"chat_id": 424242, "text": "menu", "reply_markup": {"inline_keyboard": []}})
    message_id = bot.last_sent["message_id"]
    markup = {"inline_keyboard": [[{"text": "A", "callback_data": "tgc:r:0"}]]}
    status, payload = api(
        bot,
        "editMessageReplyMarkup",
        {"chat_id": 424242, "message_id": message_id, "reply_markup": markup},
    )
    assert status == 200 and payload["result"]["reply_markup"] == markup
    assert bot.last_sent["method"] == "editMessageReplyMarkup"
    assert bot.last_sent["markup"] == markup

    status, payload = api(
        bot, "answerCallbackQuery", {"callback_query_id": "cb1", "text": "ok"}
    )
    assert status == 200 and payload["result"] is True
    assert bot.last_sent["method"] == "answerCallbackQuery"


def test_send_chat_action(bot: FakeBot) -> None:
    status, payload = api(bot, "sendChatAction", {"chat_id": 424242, "action": "typing"})
    assert status == 200 and payload["result"] is True
    assert bot.last_sent["text"] == "typing"


# ---------------------------------------------------------------------------
# Multipart: subida, getFile y descarga
# ---------------------------------------------------------------------------
def test_send_document_multipart_roundtrip(bot: FakeBot) -> None:
    data = b"contenido binario \x00\x01\x02" * 10
    status, payload = api_multipart(
        bot,
        "sendDocument",
        {"chat_id": "424242", "caption": "adjunto"},
        {"document": ("informe.txt", data, "text/plain")},
    )
    assert status == 200 and payload["ok"] is True
    document = payload["result"]["document"]
    assert document["file_name"] == "informe.txt"
    assert document["file_size"] == len(data)
    assert payload["result"]["caption"] == "adjunto"

    sent = bot.last_sent
    assert sent["method"] == "sendDocument"
    assert sent["file_name"] == "informe.txt"
    assert sent["file_bytes"] == data

    status, payload = api(bot, "getFile", {"file_id": document["file_id"]})
    assert status == 200
    file_path = payload["result"]["file_path"]

    url = f"{bot.base_url}/file/bot{bot.token}/{file_path}"
    with urllib.request.urlopen(url, timeout=10) as response:
        assert response.read() == data


def test_user_sends_document_to_bot(bot: FakeBot) -> None:
    data = b"%PDF-1.4 fake"
    bot.send_document(data, "contrato.pdf", caption="firmado")
    update = bot.updates[-1]["message"]
    document = update["document"]
    assert document["file_name"] == "contrato.pdf"
    assert update["caption"] == "firmado"
    # El daemon podrá descargarlo con getFile + GET /file/...
    status, payload = api(bot, "getFile", {"file_id": document["file_id"]})
    assert status == 200
    with urllib.request.urlopen(
        f"{bot.base_url}/file/bot{bot.token}/{payload['result']['file_path']}", timeout=10
    ) as response:
        assert response.read() == data


# ---------------------------------------------------------------------------
# Errores inyectados
# ---------------------------------------------------------------------------
def test_inject_error_then_recover(bot: FakeBot) -> None:
    bot.inject_error("sendMessage", 409)
    status, payload = api(bot, "sendMessage", {"chat_id": 424242, "text": "x"})
    assert status == 409
    assert payload["ok"] is False and payload["error_code"] == 409

    status, payload = api(bot, "sendMessage", {"chat_id": 424242, "text": "x"})
    assert status == 200 and payload["ok"] is True


def test_inject_429_includes_retry_after(bot: FakeBot) -> None:
    bot.inject_error("sendMessage", 429, retry_after=2)
    status, payload = api(bot, "sendMessage", {"chat_id": 424242, "text": "x"})
    assert status == 429
    assert payload["parameters"]["retry_after"] == 2


def test_inject_error_only_affects_target_method(bot: FakeBot) -> None:
    bot.inject_error("editMessageText", 500)
    status, _ = api(bot, "sendMessage", {"chat_id": 424242, "text": "ok"})
    assert status == 200
    message_id = bot.last_sent["message_id"]
    status, payload = api(
        bot, "editMessageText", {"chat_id": 424242, "message_id": message_id, "text": "x"}
    )
    assert status == 500 and payload["ok"] is False


# ---------------------------------------------------------------------------
# Otros métodos
# ---------------------------------------------------------------------------
def test_commands_and_webhook(bot: FakeBot) -> None:
    commands = [{"command": "start", "description": "Iniciar"}]
    status, payload = api(bot, "setMyCommands", {"commands": commands})
    assert status == 200 and payload["result"] is True
    assert bot.commands == commands

    status, payload = api(bot, "getWebhookInfo")
    assert payload["result"]["url"] == ""

    bot.send_text("pendiente")
    status, payload = api(bot, "deleteWebhook", {"drop_pending_updates": True})
    assert payload["result"] is True
    assert bot.pending_updates == []
    status, payload = api(bot, "getWebhookInfo")
    assert payload["result"]["pending_update_count"] == 0


def test_get_file_unknown_is_400(bot: FakeBot) -> None:
    status, payload = api(bot, "getFile", {"file_id": "nope"})
    assert status == 400
    assert payload["ok"] is False


# ---------------------------------------------------------------------------
# API de control
# ---------------------------------------------------------------------------
def test_wait_sent_matches_and_times_out(bot: FakeBot) -> None:
    api(bot, "sendMessage", {"chat_id": 424242, "text": "primero"})
    entry = bot.wait_sent(lambda m: "primero" in (m["text"] or ""), timeout=1)
    assert entry["method"] == "sendMessage"

    with pytest.raises(TimeoutError):
        bot.wait_sent(lambda m: "no-existe" == m.get("text"), timeout=0.3)


def test_wait_for_and_confirmed(bot: FakeBot) -> None:
    bot.send_text("uno")
    api(bot, "getUpdates", {"offset": 2, "timeout": 0})
    assert bot.wait_confirmed(1, timeout=1) >= 2
    with pytest.raises(TimeoutError):
        bot.wait_for(lambda b: False, timeout=0.2)


def test_close_is_idempotent() -> None:
    fake = FakeBot()
    base_url = fake.base_url
    fake.close()
    fake.close()
    with pytest.raises(urllib.error.URLError):
        urllib.request.urlopen(f"{base_url}/bot{fake.token}/getMe", timeout=1)


def test_rejects_oversized_body(bot: FakeBot) -> None:
    # No enviamos 64 MiB de verdad: comprobamos que el límite declarado se
    # rechaza por Content-Length sin leer el cuerpo.
    import socket

    host, port = bot._server.server_address[:2]
    with socket.create_connection((host, port), timeout=5) as sock:
        request = (
            f"POST /bot{bot.token}/sendMessage HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Content-Type: application/json\r\n"
            f"Content-Length: {70 * 1024 * 1024}\r\n"
            "Connection: close\r\n\r\n"
        )
        sock.sendall(request.encode())
        response = sock.recv(4096)
    assert b"413" in response
