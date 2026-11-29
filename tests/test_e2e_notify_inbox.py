"""E2E de ``tgc notify``, ``tgc inbox`` e ``tgc history`` (con descarga real de archivos)."""

from __future__ import annotations

import time
import uuid
from pathlib import Path

import pytest

from conftest import CMD_TIMEOUT, TgcContext, wait_for
from e2e_helpers import baseline, wait_message, wait_sent


def _mark(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


# ---------------------------------------------------------------------------
# notify
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("kind", "icon"),
    [("done", "✅"), ("error", "❌"), ("info", "ℹ️"), ("progress", "⏳")],
)
def test_notify_kinds(linked_ctx: TgcContext, shared_fake, kind: str, icon: str) -> None:
    mark = _mark(f"NOTIF-{kind}")
    since = baseline(shared_fake)
    result = linked_ctx.run("notify", kind, f"{mark} resultado", "--json")
    assert result.code == 0, result.stderr
    payload = result.json()
    assert payload["ok"] is True
    assert payload["kind"] == kind
    assert payload["message_ids"]
    sent = wait_message(shared_fake, mark, since=since)
    text = sent["text"]
    # Plantilla por defecto en español: icono + título + cuerpo.
    assert text.startswith(f"{icon} "), text
    assert f"{mark} resultado" in text
    assert sent["chat_id"] == 424242


def test_notify_done_with_details_duration_and_file(
    linked_ctx: TgcContext, shared_fake, tmp_path: Path
) -> None:
    mark = _mark("NOTIFDONE")
    attachment = tmp_path / f"{mark}-salida.txt"
    attachment.write_text("resultado del proceso", encoding="utf-8")
    since = baseline(shared_fake)
    result = linked_ctx.run(
        "notify", "done", f"{mark} Deploy",
        "--title", "Deploy a prod",
        "--details", "entorno=prod",
        "--details", "commit=abc123",
        "--duration", "83",
        "--file", str(attachment),
        "--json",
    )
    assert result.code == 0, result.stderr
    payload = result.json()
    assert payload["ok"] is True
    assert len(payload["message_ids"]) >= 1

    sent = wait_message(shared_fake, "Deploy a prod", since=since)
    text = sent["text"]
    assert "✅" in text
    assert "• entorno: prod" in text
    assert "• commit: abc123" in text
    assert "1m 23s" in text

    file_sent = wait_sent(
        shared_fake,
        lambda entry: entry["method"] in {"sendDocument", "sendPhoto"},
        since=since,
        timeout=15,
    )
    assert file_sent["file_bytes"] == attachment.read_bytes()
    assert file_sent["file_name"] == attachment.name


def test_notify_details_requires_key_value(linked_ctx: TgcContext) -> None:
    result = linked_ctx.run("notify", "done", "x", "--details", "sin-igual", "--json")
    assert result.code == 2, f"{result.code}\n{result.stdout}\n{result.stderr}"


# ---------------------------------------------------------------------------
# inbox: archivos entrantes descargados
# ---------------------------------------------------------------------------
def test_inbox_downloads_document(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("INBOX")
    content = b"contenido del contrato \x00\x01 " * 20
    name = f"{mark}-contrato.pdf"
    shared_fake.send_document(content, name, caption="firmado")

    def find_item():
        result = linked_ctx.run("inbox", "list", "--json", timeout=CMD_TIMEOUT)
        assert result.code == 0, result.stderr
        items = result.json()["items"]
        for item in items:
            if item.get("name") == name or item.get("file_name") == name:
                return item
        return None

    item = wait_for(find_item, timeout=25, message="el documento no apareció en el inbox")
    assert item["kind"] == "document"
    assert item["size"] == len(content) or item.get("file_size") == len(content)
    path = Path(item["path"])
    assert path.is_file()
    assert path.read_bytes() == content
    assert str(linked_ctx.home / "inbox") in str(path)
    assert item.get("from_username") == "owner_test"

    got = linked_ctx.run("inbox", "get", item["id"], "--json")
    assert got.code == 0, got.stderr
    got_item = got.json()["item"]
    assert got_item["id"] == item["id"]
    assert got_item["path"] == item["path"]


def test_inbox_downloads_photo_and_lists_multiple(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("INBOXIMG")
    content = b"\x89PNG\r\n\x1a\n" + b"foto" * 30
    shared_fake.send_photo(content, f"{mark}.png")
    time.sleep(0.2)

    def find_photo():
        result = linked_ctx.run("inbox", "list", "--json")
        for item in result.json()["items"]:
            # Telegram no manda file_name en las fotos: el daemon inventa el
            # nombre a partir del file_path. Se busca por tipo y tamaño.
            if item.get("kind") == "photo" and int(item.get("size") or 0) == len(content):
                return item
        return None

    item = wait_for(find_photo, timeout=25, message="la foto no apareció en el inbox")
    assert item["kind"] == "photo"
    path = Path(item["path"])
    assert path.is_file()
    assert path.read_bytes() == content
    list_result = linked_ctx.run("inbox", "list", "--json")
    assert list_result.json()["count"] >= 1


# ---------------------------------------------------------------------------
# history: redactado, nunca el token
# ---------------------------------------------------------------------------
def test_history_records_and_redacts_token(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _mark("HIST")
    fake_token = "123456789:AAFakeLocalBotTokenForTests_0123456789"
    result = linked_ctx.run("send", f"{mark} token {fake_token}", "--json")
    assert result.code == 0, result.stderr

    def find_record():
        data = linked_ctx.run("history", "--json", "--limit", "50").json()
        for record in data["items"]:
            if mark in str(record.get("text") or ""):
                return record
        return None

    record = wait_for(find_record, timeout=20, message="no aparece el envío en el historial")
    assert fake_token not in str(record.get("text"))
    assert "***" in str(record.get("text"))
    assert record.get("direction") == "out"


def test_inbox_get_unknown_id(linked_ctx: TgcContext) -> None:
    result = linked_ctx.run("inbox", "get", "no-existe", "--json")
    assert result.code != 0
