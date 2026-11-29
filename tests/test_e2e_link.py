"""E2E de vinculación por token contra la Bot API falsa (subproceso real del CLI).

Cubre: link + deep link + QR + link.json cifrado, ya vinculado (exit 9), --force,
código de un solo uso, privacidad del chat, usuario sin código, token inválido,
--method code sin QR, TGC_BOT_TOKEN, unlink y status.
"""

from __future__ import annotations

import json
import re
import time

import pytest

from conftest import (
    LINK_TIMEOUT,
    CMD_TIMEOUT,
    TgcContext,
    wait_for,
)
from e2e_helpers import (
    OTHER_USER_ID,
    OWNER_CHAT_ID,
    OWNER_USER_ID,
    json_lines,
    link_payload,
    wait_message,
)

CODE_RE = re.compile(r"C[óo]digo de vinculaci[óo]n:\s*([A-Z0-9]{8})")
DEEP_LINK_RE = re.compile(r"https://t\.me/([A-Za-z0-9_]+)\?start=([A-Z0-9]{8})")
TOKEN_RE = re.compile(r"\d{6,}:[A-Za-z0-9_-]{25,}")


# ---------------------------------------------------------------------------
# Link por token: el flujo completo
# ---------------------------------------------------------------------------
def test_link_by_token_creates_link_json(tgc: TgcContext, fake_bot) -> None:
    result = tgc.link()

    assert result.code == 0
    assert "Vinculacion completada" in result.stdout
    assert "tgc_fake_bot" in result.stdout
    # Instrucciones y código SIEMPRE por stderr (stdout queda limpio).
    assert "Código de vinculación:" in result.stderr
    match = CODE_RE.search(result.stderr)
    assert match is not None
    code = match.group(1)
    assert "/start " + code in result.stderr

    link = tgc.link_data()
    assert link["owner"]["user_id"] == OWNER_USER_ID
    assert link["owner"]["chat_id"] == OWNER_CHAT_ID
    assert link["owner"]["username"] == "owner_test"
    assert link["bot_username"] == "tgc_fake_bot"
    assert link["bot_id"] == fake_bot.bot_id
    assert link["api_base"] == fake_bot.base_url
    assert link["link_method"] == "code" or link["link_method"] == "token"
    assert link["linked_at"] > 0
    # v1.1: token en key.token (texto plano 0600 por defecto en `tgc link`) y
    # sesión en secrets.json; el token NUNCA está en secrets.json.
    assert tgc.token_file.exists()
    assert tgc.token_raw() == fake_bot.token
    assert tgc.session_data() is not None
    raw_secrets = tgc.secrets_file.read_text(encoding="utf-8")
    assert fake_bot.token not in raw_secrets
    assert TOKEN_RE.search(raw_secrets) is None
    assert not (tgc.home / "link.json").exists(), "v1.1 no debe crear link.json"

    # El fake recibió las llamadas esperadas y el saludo al owner.
    assert "getMe" in fake_bot.methods_called
    assert "getUpdates" in fake_bot.methods_called
    greeting = wait_message(fake_bot, "Sesion iniciada", timeout=5)
    assert greeting["chat_id"] == OWNER_CHAT_ID


def test_link_shows_deep_link_qr_and_pairing_code(tgc: TgcContext, fake_bot) -> None:
    result = tgc.link()
    assert result.code == 0
    code = CODE_RE.search(result.stderr).group(1)

    deep = DEEP_LINK_RE.search(result.stderr)
    assert deep is not None, result.stderr
    assert deep.group(1) == "tgc_fake_bot"
    assert deep.group(2) == code
    # El QR ASCII se imprime en el terminal (bloques Unicode con UTF-8).
    assert any(char in result.stderr for char in "█▀▄"), "falta el QR ASCII en stderr"


def test_link_json_mode_returns_only_json(tgc: TgcContext, fake_bot) -> None:
    info = link_payload(tgc, fake_bot)
    payload = info["payload"]
    assert payload["ok"] is True
    assert payload["method"] == "token"
    assert payload["bot_username"] == "tgc_fake_bot"
    assert payload["owner"]["user_id"] == OWNER_USER_ID
    assert payload["pairing_code"] == info["code"]
    assert info["code"] in (payload.get("deep_link") or "")
    # stdout SOLO JSON (las instrucciones van a stderr).
    assert info["stdout"].strip().startswith("{")
    assert "Vincula tu cuenta" not in info["stdout"]
    assert "Vincula tu cuenta" in info["stderr"]


def test_link_method_code_does_not_render_qr(tgc: TgcContext, fake_bot) -> None:
    result = tgc.link(method="code")
    assert result.code == 0
    assert CODE_RE.search(result.stderr) is not None
    assert not any(char in result.stderr for char in "█▀▄"), "no debía pintar QR"


def test_link_uses_token_from_environment(tgc: TgcContext, fake_bot) -> None:
    tgc.env["TGC_BOT_TOKEN"] = fake_bot.token
    try:
        process = tgc.start("link", "--json", "--no-qr")
        try:
            match = tgc.wait_for_code(process)
            fake_bot.send_text(f"/start {match.group(1)}")
            result = process.wait(timeout=LINK_TIMEOUT)
        except BaseException:
            process.kill()
            raise
    finally:
        tgc.env.pop("TGC_BOT_TOKEN", None)
    assert result.code == 0, result.stderr
    assert tgc.link_data()["owner"]["user_id"] == OWNER_USER_ID


# ---------------------------------------------------------------------------
# Ya vinculado / --force
# ---------------------------------------------------------------------------
def test_already_linked_exit_9_and_force(tgc: TgcContext, fake_bot) -> None:
    tgc.link()
    first = tgc.link_data()
    linked_at = first["linked_at"]
    token_before = tgc.token_raw()

    second = tgc.run("link", "--token", fake_bot.token, "--no-qr")
    assert second.code == 9, f"{second.code}\n{second.stdout}\n{second.stderr}"
    message = (second.stdout + second.stderr).lower()
    assert "sesion iniciada" in message or "vinculad" in message
    assert tgc.link_data()["linked_at"] == linked_at

    forced = tgc.link(extra=["--force"])
    assert forced.code == 0
    # v1.1: backup en backups/<ts>/ con key.token + secrets.json (ya no link.bak).
    backups = tgc.backup_dirs()
    assert backups, f"no hay backup en {tgc.backups_dir}"
    backup = backups[-1]
    assert (backup / "key.token").exists()
    assert (backup / "secrets.json").exists()
    assert (backup / "key.token").read_text(encoding="utf-8").strip() == token_before
    assert not (tgc.home / "link.bak").exists()
    assert tgc.link_data()["owner"]["user_id"] == OWNER_USER_ID


# ---------------------------------------------------------------------------
# Código de un solo uso, chat privado y usuario sin código
# ---------------------------------------------------------------------------
def test_wrong_code_and_user_without_code_do_not_link(tgc: TgcContext, fake_bot) -> None:
    process = tgc.start("link", "--token", fake_bot.token, "--no-qr")
    try:
        match = tgc.wait_for_code(process)
        real_code = match.group(1)
        wrong_code = "ABCD2345" if real_code != "ABCD2345" else "WXYZ2345"
        # Otro usuario sin el código: mensaje suelto y código incorrecto.
        fake_bot.send_text("hola, quiero entrar", user_id=OTHER_USER_ID)
        fake_bot.send_text(f"/start {wrong_code}", user_id=OTHER_USER_ID)
        time.sleep(0.8)
        assert not (tgc.home / "link.json").exists() or not tgc.link_data().get("owner")
        # Ahora el owner con el código correcto.
        fake_bot.send_text(f"/start {real_code}")
        result = process.wait(timeout=LINK_TIMEOUT)
    except BaseException:
        process.kill()
        raise
    assert result.code == 0, result.stderr
    assert tgc.link_data()["owner"]["user_id"] == OWNER_USER_ID


def test_code_in_group_chat_is_rejected(tgc: TgcContext, fake_bot) -> None:
    process = tgc.start("link", "--token", fake_bot.token, "--no-qr")
    try:
        match = tgc.wait_for_code(process)
        code = match.group(1)
        # El mismo owner intenta canjear el código desde un grupo: no vale.
        fake_bot.send_text(f"/start {code}", user_id=OWNER_USER_ID,
                           chat_id=-100123456, chat_type="group")
        time.sleep(0.8)
        assert not (tgc.home / "link.json").exists() or not tgc.link_data().get("owner")
        # En privado sí.
        fake_bot.send_text(f"/start {code}")
        result = process.wait(timeout=LINK_TIMEOUT)
    except BaseException:
        process.kill()
        raise
    assert result.code == 0, result.stderr
    assert tgc.link_data()["owner"]["user_id"] == OWNER_USER_ID


def test_already_used_code_does_not_link_second_time(tgc: TgcContext, fake_bot) -> None:
    process = tgc.start("link", "--token", fake_bot.token, "--no-qr")
    match = tgc.wait_for_code(process)
    code = match.group(1)
    fake_bot.send_text(f"/start {code}")
    first = process.wait(timeout=LINK_TIMEOUT)
    assert first.code == 0

    # Un segundo `link` sin --force ni siquiera abre pairing: exit 9.
    second = tgc.run("link", "--token", fake_bot.token, "--no-qr")
    assert second.code == 9
    # El código viejo tampoco se puede reutilizar por otra vía.
    fake_bot.send_text(f"/start {code}", user_id=OTHER_USER_ID)
    time.sleep(0.6)
    assert tgc.link_data()["owner"]["user_id"] == OWNER_USER_ID


# ---------------------------------------------------------------------------
# Token inválido
# ---------------------------------------------------------------------------
def test_invalid_token_exits_telegram(tgc: TgcContext, fake_bot) -> None:
    result = tgc.run("link", "--token", "999999:WRONGTOKEN", "--no-qr")
    assert result.code == 7, f"{result.code}\n{result.stdout}\n{result.stderr}"
    assert "token" in (result.stdout + result.stderr).lower()
    assert fake_bot.token not in (result.stdout + result.stderr)
    assert not (tgc.home / "link.json").exists()


# ---------------------------------------------------------------------------
# Unlink y status
# ---------------------------------------------------------------------------
def test_unlink_and_status(tgc: TgcContext, fake_bot) -> None:
    tgc.link()
    status, payload = tgc.run_json("status")
    assert status.code == 0
    assert payload["ok"] is True
    assert payload["linked"] is True
    assert payload["running"] is False
    assert payload["daemon"]["bot_username"] == "tgc_fake_bot"
    assert payload["home"] == str(tgc.home)

    unlink = tgc.run("unlink", "--yes", "--json")
    assert unlink.code == 0, unlink.stderr
    assert json_lines(unlink)["ok"] is True
    # unlink borra el link.json entero (owner y token cifrado).
    link_path = tgc.home / "link.json"
    if link_path.exists():
        link = tgc.link_data()
        assert not link.get("owner")
        assert not link.get("token_enc")

    _, status_payload = tgc.run_json("status")
    assert status_payload["linked"] is False

    # Sin vinculación, un envío falla con exit 4 (not_linked).
    send = tgc.run("send", "hola", "--json")
    assert send.code == 4, f"{send.code}\n{send.stdout}\n{send.stderr}"

    again = tgc.run("unlink", "--yes", "--json")
    assert again.code == 0
    assert json_lines(again)["unlinked"] is False


def test_status_before_link(tgc: TgcContext) -> None:
    status, payload = tgc.run_json("status")
    assert status.code == 0
    assert payload["ok"] is True
    assert payload["linked"] is False
    assert payload["running"] is False
    assert payload["home"] == str(tgc.home)
