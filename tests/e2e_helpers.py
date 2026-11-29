"""Utilidades compartidas por los tests E2E (botones, esperas, aserciones)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from telegram_cli import formats

OWNER_USER_ID = 424242
OWNER_CHAT_ID = 424242
OTHER_USER_ID = 999999


# ---------------------------------------------------------------------------
# Mensajes y botones de la Bot API falsa
# ---------------------------------------------------------------------------
def buttons(markup: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    if not markup:
        return []
    return [button for row in markup.get("inline_keyboard") or [] for button in row]


def button_by_text(markup: Mapping[str, Any] | None, text: str) -> dict[str, Any]:
    for button in buttons(markup):
        if str(text).lower() in str(button.get("text", "")).lower():
            return button
    raise AssertionError(f"no hay botón con {text!r}; botones={buttons(markup)}")


def button_by_index(markup: Mapping[str, Any] | None, index: int) -> dict[str, Any]:
    """Botón cuyo ``callback_data`` lleva el índice ``index`` (opción del ask)."""
    for button in buttons(markup):
        parsed = formats.parse_callback_data(button.get("callback_data"))
        if parsed is not None and parsed[1] == index:
            return button
    raise AssertionError(f"no hay botón con índice {index}; botones={buttons(markup)}")


def callback_of(button: Mapping[str, Any]) -> str:
    data = button.get("callback_data")
    assert isinstance(data, str) and data, f"botón sin callback_data: {button!r}"
    return data


def rid_of(markup: Mapping[str, Any] | None) -> str:
    for button in buttons(markup):
        parsed = formats.parse_callback_data(button.get("callback_data"))
        if parsed is not None:
            return parsed[0]
    raise AssertionError(f"sin callback_data en {markup!r}")


def click(
    fake: Any,
    sent_or_markup: Any,
    *,
    text: str | None = None,
    index: int | None = None,
    user_id: int | None = None,
    chat_id: int | None = None,
) -> dict[str, Any]:
    """Hace clic en un botón de un mensaje enviado por el bot."""
    if isinstance(sent_or_markup, Mapping) and "inline_keyboard" in sent_or_markup:
        markup = sent_or_markup
        message_id = None
    else:
        markup = sent_or_markup.get("markup") or {}
        message_id = sent_or_markup.get("message_id")
    if index is not None:
        button = button_by_index(markup, index)
    elif text is not None:
        button = button_by_text(markup, text)
    else:
        raise AssertionError("click requiere text o index")
    fake.click(
        callback_of(button),
        message_id=message_id,
        user_id=user_id if user_id is not None else OWNER_USER_ID,
        chat_id=chat_id if chat_id is not None else OWNER_CHAT_ID,
    )
    return button


# ---------------------------------------------------------------------------
# Esperas sobre el fake
# ---------------------------------------------------------------------------
def baseline(fake: Any) -> int:
    """Índice de ``fake.sent`` desde el que buscar (evita matches de otros tests)."""
    return len(fake.sent)


def wait_sent(
    fake: Any,
    predicate: Callable[[Any], bool],
    *,
    timeout: float = 15.0,
    since: int = 0,
) -> Any:
    return fake.wait_sent(predicate, timeout=timeout, since=since)


def wait_message(
    fake: Any,
    text_contains: str,
    *,
    timeout: float = 15.0,
    since: int = 0,
) -> Any:
    return wait_sent(
        fake,
        lambda m: m["method"] == "sendMessage" and text_contains in (m.get("text") or ""),
        timeout=timeout,
        since=since,
    )


def wait_edit(
    fake: Any,
    text_contains: str,
    *,
    timeout: float = 15.0,
    since: int = 0,
) -> Any:
    return wait_sent(
        fake,
        lambda m: m["method"] == "editMessageText" and text_contains in (m.get("text") or ""),
        timeout=timeout,
        since=since,
    )


def send_owner_text(fake: Any, text: str, **kwargs: Any) -> dict[str, Any]:
    return fake.send_text(text, user_id=OWNER_USER_ID, chat_id=OWNER_CHAT_ID, **kwargs)


# ---------------------------------------------------------------------------
# Procesos CLI
# ---------------------------------------------------------------------------
def wait_exit(process: Any, timeout: float = 30.0) -> Any:
    return process.wait(timeout=timeout)


def json_lines(result: Any) -> Any:
    """Parsea el JSON de stdout de un ``CliResult``/``CliProcess``."""
    text = (result.stdout if hasattr(result, "stdout") else result.stdout_text()).strip()
    assert text, f"stdout vacío; stderr={result.stderr if hasattr(result, 'stderr') else result.stderr_text()}"
    try:
        return json.loads(text)
    except ValueError:  # puede haber varias líneas JSON (p. ej. --json en stream)
        start = text.find("{")
        end = text.rfind("}")
        assert start >= 0 and end > start, f"stdout no es JSON: {text!r}"
        return json.loads(text[start : end + 1])


def link_payload(tgc: Any, fake: Any) -> dict[str, Any]:
    """Ejecuta ``tgc link`` en modo JSON y devuelve el payload + stderr."""
    process = tgc.start("link", "--token", fake.token, "--json", "--no-qr")
    try:
        match = tgc.wait_for_code(process)
        fake.send_text(f"/start {match.group(1)}")
        result = process.wait(timeout=30)
    except BaseException:
        process.kill()
        raise
    assert result.code == 0, f"link falló: {result.code}\n{result.stderr}"
    payload = json_lines(result)
    assert payload.get("ok") is True
    return {"payload": payload, "stderr": result.stderr, "stdout": result.stdout,
            "code": match.group(1)}


def read_json_file(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))
