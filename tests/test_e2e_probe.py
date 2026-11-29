"""E2E de ``tgc probe token`` / ``tgc probe session`` contra la Bot API falsa.

Valida que el token se comprueba con getMe, que la sesión puede enviar al owner
y que ninguna salida contiene el token en claro.
"""

from __future__ import annotations

import pytest

from conftest import TgcContext
from e2e_helpers import OWNER_CHAT_ID, OWNER_USER_ID


def _auth(tgc: TgcContext, fake_bot) -> None:
    """Deja token + sesión listos usando la Bot API falsa."""
    result = tgc.set_token(fake_bot.token, extra=["--api-base", fake_bot.base_url])
    assert result.code == 0, f"{result.stdout}\n{result.stderr}"
    tgc.login()


def test_probe_token_valid(tgc: TgcContext, fake_bot) -> None:
    result = tgc.set_token(fake_bot.token, extra=["--api-base", fake_bot.base_url])
    assert result.code == 0, f"{result.stdout}\n{result.stderr}"

    result = tgc.run("probe", "token", "--json")
    assert result.code == 0, f"{result.stdout}\n{result.stderr}"
    payload = result.json()
    assert payload["ok"] is True and payload["valid"] is True
    assert payload["kind"] == "token"
    assert payload["bot"]["username"] == fake_bot.bot_username
    assert payload["fingerprint"].startswith("sha256:")
    assert payload["encrypted"] is False
    assert payload["api_base"] == fake_bot.base_url
    assert payload["elapsed_ms"] >= 0
    assert fake_bot.token not in (result.stdout + result.stderr)


def test_probe_token_without_token(tgc: TgcContext) -> None:
    result = tgc.run("probe", "token", "--json")
    assert result.code == 4
    payload = result.json()
    assert payload["ok"] is False and payload["error"]["code"] == "not_linked"
    assert "set token" in payload["error"]["message"]


def test_probe_token_rejected(tgc: TgcContext, fake_bot) -> None:
    fake_bot.inject_error("getMe", 401, description="Unauthorized")
    result = tgc.set_token(
        fake_bot.token,
        extra=["--api-base", fake_bot.base_url, "--no-verify"],
    )
    assert result.code == 0, f"{result.stdout}\n{result.stderr}"

    result = tgc.run("probe", "token", "--json")
    assert result.code == 7
    payload = result.json()
    assert payload["ok"] is False and payload["error"]["code"] == "telegram"
    assert "getMe" in payload["error"]["message"]
    assert fake_bot.token not in (result.stdout + result.stderr)


def test_probe_session_sends_test_message(tgc: TgcContext, fake_bot) -> None:
    _auth(tgc, fake_bot)
    fake_bot.clear_sent()

    result = tgc.run("probe", "session", "--json")
    assert result.code == 0, f"{result.stdout}\n{result.stderr}"
    payload = result.json()
    assert payload["ok"] is True and payload["valid"] is True
    assert payload["kind"] == "session" and payload["sent"] is True
    assert payload["message_id"] is not None
    assert payload["chat_id"] == OWNER_CHAT_ID
    assert payload["owner"]["user_id"] == OWNER_USER_ID
    assert payload["bot"]["username"] == fake_bot.bot_username
    assert payload["method"] == "code"
    assert payload["elapsed_ms"] >= 0
    assert len(fake_bot.sent_with(method="sendMessage", text="tgc probe session")) == 1
    assert fake_bot.token not in (result.stdout + result.stderr)


def test_probe_session_no_send(tgc: TgcContext, fake_bot) -> None:
    _auth(tgc, fake_bot)
    fake_bot.clear_sent()

    result = tgc.run("probe", "session", "--no-send", "--json")
    assert result.code == 0, f"{result.stdout}\n{result.stderr}"
    payload = result.json()
    assert payload["ok"] is True and payload["valid"] is True
    assert payload["sent"] is False and payload["message_id"] is None
    assert fake_bot.sent == []


def test_probe_session_without_login(tgc: TgcContext, fake_bot) -> None:
    result = tgc.set_token(fake_bot.token, extra=["--api-base", fake_bot.base_url])
    assert result.code == 0, f"{result.stdout}\n{result.stderr}"

    result = tgc.run("probe", "session", "--json")
    assert result.code == 4
    payload = result.json()
    assert payload["ok"] is False and payload["error"]["code"] == "not_linked"
    assert "login" in payload["error"]["message"]


def test_probe_session_send_failure(tgc: TgcContext, fake_bot) -> None:
    _auth(tgc, fake_bot)
    fake_bot.inject_error(
        "sendMessage", 403, description="Forbidden: bot was blocked by the user"
    )

    result = tgc.run("probe", "session", "--json")
    assert result.code == 7
    payload = result.json()
    assert payload["ok"] is False and payload["error"]["code"] == "telegram"
    assert "owner" in payload["error"]["message"]


def test_probe_requires_subcommand(tgc: TgcContext) -> None:
    result = tgc.run("probe", "--json")
    assert result.code == 2
    payload = result.json()
    assert payload["error"]["code"] == "usage"


def test_capabilities_exposes_probe(tgc: TgcContext) -> None:
    result = tgc.run("capabilities", "--json")
    assert result.code == 0, result.stderr
    payload = result.json()
    assert "probe" in payload["command_names"]
    probe = next(item for item in payload["commands"] if item["command"] == "probe")
    assert [sub["command"] for sub in probe["subcommands"]] == [
        "probe token",
        "probe session",
    ]
    session = probe["subcommands"][1]
    assert any(option["flags"] == ["--no-send"] for option in session["options"])
