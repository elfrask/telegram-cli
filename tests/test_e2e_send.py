"""E2E de ``tgc send``: texto markdown/plain, archivos, split y errores de uso."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from conftest import CMD_TIMEOUT, TgcContext, wait_for
from e2e_helpers import baseline, wait_message, wait_sent
from telegram_cli import formats

OWNER_CHAT = 424242


def _marker(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def test_send_text_markdown(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _marker("MD")
    since = baseline(shared_fake)
    result = linked_ctx.run(
        "send", f"{mark} Hola **mundo** con *énfasis* y `code`",
        "--format", "markdown", "--json",
    )
    assert result.code == 0, result.stderr
    payload = result.json()
    assert payload["ok"] is True
    assert payload["message_ids"] and isinstance(payload["message_ids"][0], int)

    sent = wait_message(shared_fake, mark, since=since)
    assert sent["text"] == f"{mark} Hola <b>mundo</b> con <i>énfasis</i> y <code>code</code>"
    assert sent["params"].get("parse_mode") == "HTML"
    assert int(sent["params"]["chat_id"]) == OWNER_CHAT
    assert sent["message_id"] in payload["message_ids"]


def test_send_plain_silent_and_reply(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _marker("PLAIN")
    since = baseline(shared_fake)
    result = linked_ctx.run(
        "send", f"{mark} texto plano", "--format", "plain",
        "--silent", "--reply-to", "7777", "--json",
    )
    assert result.code == 0, result.stderr
    sent = wait_message(shared_fake, mark, since=since)
    assert sent["text"] == f"{mark} texto plano"
    assert "parse_mode" not in sent["params"]
    assert sent["params"].get("disable_notification") is True
    assert sent["params"].get("reply_to_message_id") == 7777


def test_send_document_with_caption(linked_ctx: TgcContext, shared_fake, tmp_path: Path) -> None:
    mark = _marker("DOC")
    data = b"contenido binario \x00\x01\x02 " * 40
    path = tmp_path / f"{mark}.txt"
    path.write_bytes(data)
    since = baseline(shared_fake)
    result = linked_ctx.run("send", "--document", str(path), "--caption", f"{mark} adjunto", "--json")
    assert result.code == 0, result.stderr
    assert result.json()["ok"] is True

    sent = wait_sent(shared_fake, lambda m: m["method"] == "sendDocument", since=since)
    assert sent["file_name"] == path.name
    assert sent["file_bytes"] == data
    assert sent["text"] == f"{mark} adjunto"
    assert int(sent["params"]["chat_id"]) == OWNER_CHAT


def test_send_photo_detected_by_extension(linked_ctx: TgcContext, shared_fake, tmp_path: Path) -> None:
    mark = _marker("IMG")
    path = tmp_path / f"{mark}.png"
    # PNG mínimo (no hace falta que sea válido para el fake).
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + mark.encode() + b"\x00" * 32)
    since = baseline(shared_fake)
    result = linked_ctx.run("send", "--file", str(path), "--json")
    assert result.code == 0, result.stderr
    sent = wait_sent(shared_fake, lambda m: m["method"] == "sendPhoto", since=since)
    assert sent["file_name"] == path.name
    assert sent["file_bytes"] == path.read_bytes()


def test_send_text_and_multiple_files(linked_ctx: TgcContext, shared_fake, tmp_path: Path) -> None:
    mark = _marker("MULTI")
    file_a = tmp_path / f"{mark}-a.txt"
    file_b = tmp_path / f"{mark}-b.txt"
    file_a.write_text("aaa", encoding="utf-8")
    file_b.write_bytes(b"bbb")
    since = baseline(shared_fake)
    result = linked_ctx.run(
        "send", f"{mark} con adjuntos",
        "--file", str(file_a), "--document", str(file_b), "--json",
    )
    assert result.code == 0, result.stderr
    payload = result.json()
    wait_for(
        lambda: len([entry for entry in shared_fake.sent[since:] if entry["method"] == "sendDocument"]) >= 2,
        timeout=15,
        message="no llegaron los dos documentos",
    )
    assert len(payload["message_ids"]) == 3
    assert len(set(payload["message_ids"])) == 3


def test_send_long_text_is_split(linked_ctx: TgcContext, shared_fake) -> None:
    mark = _marker("LARGO")
    text = mark + "\n" + ("x" * 4500) + "\n" + ("y" * 4500)
    expected = formats.split_message(text)
    assert len(expected) >= 2
    since = baseline(shared_fake)
    result = linked_ctx.run("send", text, "--format", "plain", "--json")
    assert result.code == 0, result.stderr
    wait_for(
        lambda: len([
            entry for entry in shared_fake.sent[since:]
            if entry["method"] == "sendMessage"
            and (entry.get("text") or "").strip() in [chunk.strip() for chunk in expected]
        ]) >= len(expected),
        timeout=20,
        message="no llegaron todos los trozos del mensaje largo",
    )
    chunks = [
        entry["text"] for entry in shared_fake.sent[since:]
        if entry["method"] == "sendMessage"
    ]
    assert all(len(chunk) <= 4096 for chunk in chunks)
    joined = "".join(chunk for chunk in chunks)
    assert joined.replace("\n", "") == text.replace("\n", "")


def test_send_text_file_multiline(linked_ctx: TgcContext, shared_fake, tmp_path: Path) -> None:
    mark = _marker("TEXTFILE")
    path = tmp_path / "mensaje.md"
    path.write_text(
        f"{mark} línea 1\n\n**línea 2** con *énfasis*\n",
        encoding="utf-8",
    )
    since = baseline(shared_fake)
    result = linked_ctx.run(
        "send", "--text-file", str(path), "--format", "markdown", "--json"
    )
    assert result.code == 0, result.stderr
    sent = wait_message(shared_fake, mark, since=since)
    assert "línea 1" in sent["text"]
    assert "<b>línea 2</b>" in sent["text"]
    assert "<i>énfasis</i>" in sent["text"]


def test_send_text_file_conflicts_with_text(
    linked_ctx: TgcContext, tmp_path: Path
) -> None:
    path = tmp_path / "mensaje.txt"
    path.write_text("desde archivo", encoding="utf-8")
    result = linked_ctx.run(
        "send", "desde argumento", "--text-file", str(path), "--json"
    )
    assert result.code == 2, f"{result.code}\n{result.stdout}\n{result.stderr}"
    assert result.json()["ok"] is False


# ---------------------------------------------------------------------------
# Errores de uso / estado
# ---------------------------------------------------------------------------
def test_send_without_link_exits_not_linked(tgc: TgcContext) -> None:
    result = tgc.run("send", "hola", "--json")
    assert result.code == 4, f"{result.code}\n{result.stdout}\n{result.stderr}"
    payload = result.json()
    assert payload["ok"] is False
    assert payload["error"]["code"] == "not_linked"


def test_send_missing_file_exits_usage(linked_ctx: TgcContext, tmp_path: Path) -> None:
    missing = tmp_path / "no-existe.txt"
    result = linked_ctx.run("send", "hola", "--file", str(missing), "--json")
    assert result.code == 2, f"{result.code}\n{result.stdout}\n{result.stderr}"
    assert "no encontr" in (result.stdout + result.stderr).lower()


def test_send_nothing_exits_usage(linked_ctx: TgcContext) -> None:
    result = linked_ctx.run("send", "--json")
    assert result.code == 2, f"{result.code}\n{result.stdout}\n{result.stderr}"
