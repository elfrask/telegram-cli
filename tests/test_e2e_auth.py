"""E2E de autenticación en dos pasos (v1.1): ``set token`` / ``login`` / ``logout``.

Cubre el layout ``~/.tgc`` con ``key.token`` (texto plano 0600 por defecto o blob
AES-GCM) + ``secrets.json`` (sesión, nunca el token), la migración automática del
layout v1.0 (``link.json``) y la compatibilidad de ``link``/``unlink``.

Se salta automáticamente mientras core/link/cli no hayan implementado v1.1, para
no romper la suite del resto del equipo durante la migración.
"""

from __future__ import annotations

import json
import os
import re
import stat
import time
from pathlib import Path

import pytest

from conftest import CMD_TIMEOUT, LINK_TIMEOUT, TgcContext
from e2e_helpers import OTHER_USER_ID, OWNER_CHAT_ID, OWNER_USER_ID, wait_message
from telegram_cli import config, crypto

TOKEN = "123456789:AAFakeLocalBotTokenForTests_0123456789"
TOKEN_RE = re.compile(r"\d{6,}:[A-Za-z0-9_-]{25,}")
CODE_RE = re.compile(r"C[óo]digo de vinculaci[óo]n:\s*([A-Z0-9]{8})")
DEEP_LINK_RE = re.compile(r"https://t\.me/([A-Za-z0-9_]+)\?start=([A-Z0-9]{8})")
POSIX_ONLY = pytest.mark.skipif(os.name != "posix", reason="permisos POSIX")


def _v11_ready() -> bool:
    try:
        from telegram_cli import linker

        needed_config = (
            "load_token",
            "save_token",
            "session_summary",
            "migrate_legacy",
            "backup_credentials",
        )
        if not all(hasattr(config, name) for name in needed_config):
            return False
        return all(hasattr(linker.Linker, name) for name in ("set_token", "login", "logout"))
    except Exception:  # pragma: no cover
        return False


pytestmark = pytest.mark.skipif(
    not _v11_ready(), reason="v1.1 (set token/login/logout) aún no implementado"
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _assert_no_token_outside_token_file(ctx: TgcContext) -> None:
    """El token solo puede estar en ``key.token`` (por diseño), nunca en el resto."""
    token = ctx.fake.token
    leaked: list[str] = []
    for path in ctx.home.rglob("*"):
        if not path.is_file() or path == ctx.token_file:
            continue
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if token in raw or TOKEN_RE.search(raw):
            leaked.append(str(path))
    assert leaked == [], f"el token/patrón de token aparece en: {leaked}"


def _write_legacy_link(ctx: TgcContext, *, encrypt: bool = True,
                       base_dir: Path | None = None) -> Path:
    """Crea el layout v1.0 ``link.json`` (opcionalmente en otro home legacy)."""
    from telegram_cli.protocol import LinkInfo, Owner

    base = Path(base_dir) if base_dir is not None else ctx.home
    base.mkdir(parents=True, exist_ok=True)
    paths = config.Paths(base)
    paths.ensure()
    if encrypt:
        blob = crypto.encrypt_secret(paths, ctx.fake.token)
    else:
        blob = {"v": 1, "alg": "plain-b64",
                "data": crypto.b64e(ctx.fake.token.encode("utf-8"))}
    link = LinkInfo(
        bot_id=ctx.fake.bot_id,
        bot_username=ctx.fake.bot_username,
        bot_name=ctx.fake.bot_name,
        linked_at=time.time() - 60,
        link_method="token",
        api_base=ctx.fake.base_url,
        token_enc=blob,
    )
    link.owner = Owner(
        user_id=OWNER_USER_ID,
        chat_id=OWNER_CHAT_ID,
        username="owner_test",
        first_name="Owner",
        linked_at=time.time() - 60,
        link_method="token",
    )
    legacy_file = Path(getattr(paths, "legacy_link_file", base / "link.json"))
    legacy_file.write_text(json.dumps(link.to_dict(), ensure_ascii=False), encoding="utf-8")
    return legacy_file


# ---------------------------------------------------------------------------
# set token
# ---------------------------------------------------------------------------
def test_set_token_plain_default(tgc: TgcContext, fake_bot) -> None:
    result = tgc.set_token(fake_bot.token, extra=["--api-base", fake_bot.base_url])
    assert result.code == 0, f"{result.stdout}\n{result.stderr}"
    payload = result.json()
    assert payload["ok"] is True
    assert payload.get("encrypted") is False
    assert payload.get("fingerprint", "").startswith("sha256:")
    assert payload.get("token_file") == str(tgc.token_file)

    raw = tgc.token_raw()
    assert raw == fake_bot.token  # texto plano por defecto
    assert not raw.startswith("{")
    assert tgc.token_plain() == fake_bot.token
    # No crea sesión (eso es login) y guarda el api_base indicado.
    secrets = tgc.secrets_data()
    assert secrets.get("session") is None
    assert secrets.get("api_base") == fake_bot.base_url
    # Ni stdout ni stderr filtran el token.
    assert fake_bot.token not in result.stdout + result.stderr


def test_set_token_encrypted_and_daemon_uses_it(tgc: TgcContext, fake_bot) -> None:
    result = tgc.set_token(fake_bot.token, extra=["--encrypt", "--api-base", fake_bot.base_url])
    assert result.code == 0, f"{result.stdout}\n{result.stderr}"
    assert result.json().get("encrypted") is True

    raw = tgc.token_raw()
    assert raw and raw.startswith("{")
    blob = tgc.token_blob()
    assert blob is not None and blob["alg"] == "aes-256-gcm"
    assert fake_bot.token not in raw
    assert tgc.token_plain() == fake_bot.token

    # login con el token cifrado en disco y operación real del daemon.
    tgc.login()
    session = tgc.session_data()
    assert session is not None and session["owner"]["user_id"] == OWNER_USER_ID
    since = len(fake_bot.sent)
    sent = tgc.run("send", "token cifrado ok", "--json")
    assert sent.code == 0, f"{sent.stdout}\n{sent.stderr}"
    wait_message(fake_bot, "token cifrado ok", since=since)
    # El token sigue cifrado tras usar el daemon.
    assert tgc.token_raw().startswith("{")  # type: ignore[union-attr]


def test_set_token_invalid_exits_7(tgc: TgcContext) -> None:
    result = tgc.set_token("999999:WRONGTOKEN")
    assert result.code == 7, f"{result.code}\n{result.stdout}\n{result.stderr}"
    payload = result.json()
    assert payload["ok"] is False
    assert payload["error"]["code"] in {"telegram", "bad_token"}
    assert not tgc.token_file.exists()
    assert "999999:WRONGTOKEN" not in result.stdout + result.stderr


def test_set_token_no_verify_writes_without_network(tgc: TgcContext) -> None:
    unverified = "111111:AAEstoNoLoValidaNadie_0123456789abcdef"
    result = tgc.set_token(unverified, extra=["--no-verify"])
    assert result.code == 0, f"{result.stdout}\n{result.stderr}"
    assert tgc.token_raw() == unverified
    # Guardado pero login (que sí valida getMe) falla con token inválido → 7.
    login = tgc.run("login", "--json")
    assert login.code == 7, f"{login.code}\n{login.stdout}\n{login.stderr}"


def test_set_token_without_argument_or_env_exits_2(tgc: TgcContext) -> None:
    # stdin en EOF (pipe cerrado): sale 2 sin pedir el token.
    piped = tgc.run("set", "token", "--json", input_text="")
    assert piped.code == 2, f"{piped.code}\n{piped.stdout}\n{piped.stderr}"
    assert "TTY" in (piped.stdout + piped.stderr)
    assert not tgc.token_file.exists()

    # Regresión: con stdin=DEVNULL (caso agente/automatización) NO debe colgarse;
    # antes colgaba en getpass (bug reportado y corregido en cli v1.1).
    devnull = tgc.run("set", "token", "--json", devnull_stdin=True, timeout=15)
    assert devnull.code == 2, f"{devnull.code}\n{devnull.stdout}\n{devnull.stderr}"
    assert devnull.json()["ok"] is False
    assert not tgc.token_file.exists()


def test_set_token_reads_env_token(tgc: TgcContext, fake_bot) -> None:
    tgc.env["TGC_BOT_TOKEN"] = fake_bot.token
    try:
        result = tgc.set_token(None)
    finally:
        tgc.env.pop("TGC_BOT_TOKEN", None)
    assert result.code == 0, f"{result.stdout}\n{result.stderr}"
    assert tgc.token_plain() == fake_bot.token


def test_set_api_base_persists_without_token(tgc: TgcContext, fake_bot) -> None:
    """``tgc set api-base`` escribe secrets.json sin tocar el token."""
    result = tgc.run("set", "api-base", fake_bot.base_url, "--json")
    assert result.code == 0, f"{result.stdout}\n{result.stderr}"
    payload = result.json()
    assert payload["ok"] is True
    assert payload["api_base"] == fake_bot.base_url
    assert Path(payload["secrets_file"]) == tgc.secrets_file
    assert tgc.secrets_data()["api_base"] == fake_bot.base_url
    assert not tgc.token_file.exists()


# ---------------------------------------------------------------------------
# login
# ---------------------------------------------------------------------------
def test_login_without_token_exits_4(tgc: TgcContext) -> None:
    result = tgc.run("login", "--json")
    assert result.code == 4, f"{result.code}\n{result.stdout}\n{result.stderr}"
    assert "set token" in (result.stdout + result.stderr).lower()
    assert not tgc.secrets_file.exists() or not tgc.session_data()


def test_login_code_creates_session_without_token(tgc: TgcContext, fake_bot) -> None:
    tgc.set_token(fake_bot.token, extra=["--api-base", fake_bot.base_url])
    token_before = tgc.token_raw()
    result = tgc.login()

    assert result.code == 0, f"{result.stdout}\n{result.stderr}"
    assert "Código de vinculación:" in result.stderr
    assert CODE_RE.search(result.stderr) is not None
    # Deep link con el bot del fake.
    deep = DEEP_LINK_RE.search(result.stderr)
    assert deep is not None, result.stderr
    assert deep.group(1) == fake_bot.bot_username

    secrets = tgc.secrets_data()
    assert secrets.get("version") == 1
    session = secrets.get("session")
    assert session is not None
    assert session["owner"]["user_id"] == OWNER_USER_ID
    assert session["owner"]["chat_id"] == OWNER_CHAT_ID
    assert session["owner"]["username"] == "owner_test"
    assert session["bot"]["id"] == fake_bot.bot_id
    assert session["bot"]["username"] == fake_bot.bot_username
    assert session["method"] == "code"
    assert session["logged_in_at"] > 0
    assert secrets.get("api_base") == fake_bot.base_url
    # secrets.json NUNCA contiene el token.
    raw = tgc.secrets_file.read_text(encoding="utf-8")
    assert fake_bot.token not in raw
    assert TOKEN_RE.search(raw) is None
    assert session["token_fingerprint"] == config.token_fingerprint(fake_bot.token)
    # login no reescribe key.token.
    assert tgc.token_raw() == token_before
    _assert_no_token_outside_token_file(tgc)

    # Y la sesión habilita al daemon para enviar.
    since = len(fake_bot.sent)
    sent = tgc.run("send", "login ok", "--json")
    assert sent.code == 0, f"{sent.stdout}\n{sent.stderr}"
    wait_message(fake_bot, "login ok", since=since)


def test_login_already_logged_exit_9_and_force_backup(tgc: TgcContext, fake_bot) -> None:
    tgc.set_token(fake_bot.token)
    tgc.login()
    session_before = tgc.session_data()
    token_before = tgc.token_raw()
    secrets_before = json.dumps(tgc.secrets_data(), sort_keys=True)

    second = tgc.run("login", "--json")
    assert second.code == 9, f"{second.code}\n{second.stdout}\n{second.stderr}"
    # La sesión intacta.
    assert json.dumps(tgc.secrets_data(), sort_keys=True) == secrets_before

    forced = tgc.login(extra=["--force"])
    assert forced.code == 0, f"{forced.stdout}\n{forced.stderr}"
    backups = tgc.backup_dirs()
    assert backups, f"no se creó backup en {tgc.backups_dir}"
    backup = backups[-1]
    assert (backup / "key.token").read_text(encoding="utf-8").strip() == token_before
    backed_session = json.loads((backup / "secrets.json").read_text(encoding="utf-8"))
    assert backed_session["session"] == session_before
    # La sesión nueva sigue siendo válida y del mismo owner.
    assert tgc.session_data() is not None
    assert tgc.session_data()["owner"]["user_id"] == OWNER_USER_ID
    assert tgc.token_raw() == token_before


def test_login_method_code_prints_code(tgc: TgcContext, fake_bot) -> None:
    tgc.set_token(fake_bot.token)
    result = tgc.login(method="code")
    assert result.code == 0, result.stderr
    match = CODE_RE.search(result.stderr)
    assert match is not None and match.group(1)
    assert f"/start {match.group(1)}" in result.stderr
    assert "Código de vinculación:" in result.stderr


# ---------------------------------------------------------------------------
# logout / unlink
# ---------------------------------------------------------------------------
def test_logout_keeps_token_and_clears_session(tgc: TgcContext, fake_bot) -> None:
    tgc.set_token(fake_bot.token)
    tgc.login()
    token_before = tgc.token_raw()

    result = tgc.logout()
    assert result.code == 0, f"{result.stdout}\n{result.stderr}"
    payload = result.json()
    assert payload["ok"] is True
    assert payload.get("logged_out") is True
    assert payload.get("token_removed") is False
    assert tgc.token_raw() == token_before
    assert tgc.session_data() is None
    # Operar sin sesión → 4 (not_linked), aunque el token siga guardado.
    send = tgc.run("send", "sin sesion", "--json")
    assert send.code == 4, f"{send.code}\n{send.stdout}\n{send.stderr}"
    # Re-login sin volver a escribir el token.
    tgc.login()
    assert tgc.session_data()["owner"]["user_id"] == OWNER_USER_ID


def test_logout_all_removes_token(tgc: TgcContext, fake_bot) -> None:
    tgc.set_token(fake_bot.token)
    tgc.login()
    result = tgc.logout(delete_all=True)
    assert result.code == 0, f"{result.stdout}\n{result.stderr}"
    payload = result.json()
    assert payload.get("token_removed") is True
    assert not tgc.token_file.exists()
    assert tgc.session_data() is None
    # Sin token, login sale 4.
    login = tgc.run("login", "--json")
    assert login.code == 4, f"{login.code}\n{login.stdout}\n{login.stderr}"


def test_link_compat_creates_token_and_session(tgc: TgcContext, fake_bot) -> None:
    result = tgc.link()
    assert result.code == 0, f"{result.stdout}\n{result.stderr}"
    assert "Vinculacion completada" in result.stdout
    assert tgc.token_plain() == fake_bot.token
    assert tgc.token_raw() == fake_bot.token  # compat: plano por defecto
    session = tgc.session_data()
    assert session is not None
    assert session["owner"]["user_id"] == OWNER_USER_ID
    assert session["bot"]["username"] == fake_bot.bot_username
    assert not tgc.legacy_link_file.exists(), "no debe usarse link.json en v1.1"
    assert fake_bot.token not in tgc.secrets_file.read_text(encoding="utf-8")


def test_unlink_all_and_keep_token(tgc: TgcContext, fake_bot) -> None:
    tgc.link()
    token_before = tgc.token_raw()

    # unlink --keep-token = logout (conserva token, borra sesión).
    kept = tgc.run("unlink", "--keep-token", "--yes", "--json")
    assert kept.code == 0, kept.stderr
    assert tgc.token_raw() == token_before
    assert tgc.session_data() is None
    # En este estado, login reutiliza el token sin volver a pasarlo.
    tgc.login()
    assert tgc.session_data()["owner"]["user_id"] == OWNER_USER_ID

    # unlink = logout --all (borra ambos).
    removed = tgc.run("unlink", "--yes", "--json")
    assert removed.code == 0, removed.stderr
    assert not tgc.token_file.exists()
    assert tgc.session_data() is None


# ---------------------------------------------------------------------------
# Migración desde el layout v1.0
# ---------------------------------------------------------------------------
def test_migration_from_legacy_link_json(tgc: TgcContext, fake_bot) -> None:
    legacy_file = _write_legacy_link(tgc, encrypt=True)
    assert legacy_file.exists()

    status = tgc.run("status", "--json")
    assert status.code == 0, f"{status.stdout}\n{status.stderr}"
    payload = status.json()
    assert payload["ok"] is True

    # key.token descifrado (el token estaba cifrado en link.json) y sesión.
    assert tgc.token_file.exists()
    assert tgc.token_plain() == fake_bot.token
    session = tgc.session_data()
    assert session is not None
    assert session["owner"]["user_id"] == OWNER_USER_ID
    assert session["bot"]["username"] == fake_bot.bot_username
    raw_secrets = tgc.secrets_file.read_text(encoding="utf-8")
    assert fake_bot.token not in raw_secrets
    assert TOKEN_RE.search(raw_secrets) is None
    # El legacy se renombra; no se pierde.
    assert not legacy_file.exists()
    migrated = tgc.home / "link.json.migrated"
    assert migrated.exists()
    assert json.loads(migrated.read_text(encoding="utf-8"))["token_enc"]

    # Idempotente: otra pasada no cambia nada ni duplica backups.
    token_now = tgc.token_raw()
    again = tgc.run("status", "--json")
    assert again.code == 0
    assert tgc.token_raw() == token_now
    assert (tgc.home / "link.json.migrated").exists()
    assert not legacy_file.exists()

    # La sesión migrada funciona con el daemon real.
    since = len(fake_bot.sent)
    sent = tgc.run("send", "migracion ok", "--json")
    assert sent.code == 0, f"{sent.stdout}\n{sent.stderr}"
    wait_message(fake_bot, "migracion ok", since=since)


def test_migration_from_tgc_legacy_home_override(tgc: TgcContext, fake_bot, tmp_path: Path) -> None:
    legacy_home = tmp_path / "legacy-home"
    legacy_file = _write_legacy_link(tgc, encrypt=True, base_dir=legacy_home)
    assert legacy_file.exists()
    tgc.env["TGC_LEGACY_HOME"] = str(legacy_home)
    try:
        status = tgc.run("status", "--json")
    finally:
        tgc.env.pop("TGC_LEGACY_HOME", None)
    assert status.code == 0, f"{status.stdout}\n{status.stderr}"
    assert tgc.token_plain() == fake_bot.token
    assert tgc.session_data() is not None
    assert not legacy_file.exists()
    assert (legacy_home / "link.json.migrated").exists()


# ---------------------------------------------------------------------------
# status / doctor / permisos
# ---------------------------------------------------------------------------
def test_status_and_doctor_expose_auth_state(tgc: TgcContext, fake_bot) -> None:
    tgc.set_token(fake_bot.token)
    tgc.login()

    status = tgc.run("status", "--json")
    assert status.code == 0, status.stderr
    payload = status.json()
    assert payload["ok"] is True
    assert payload["running"] is False
    assert payload["logged_in"] is True
    session = payload.get("session") or payload.get("daemon", {}).get("session")
    assert session is not None
    assert session["owner"]["user_id"] == OWNER_USER_ID
    assert session["token_present"] is True
    assert session["token_encrypted"] is False
    paths = payload.get("paths") or payload["daemon"].get("paths") or {}
    assert Path(paths.get("token_file", tgc.token_file)) == tgc.token_file
    assert Path(paths.get("secrets_file", tgc.secrets_file)) == tgc.secrets_file

    doctor = tgc.run("doctor", "--json")
    assert doctor.code == 0, doctor.stderr
    doctor_payload = doctor.json()
    assert doctor_payload["ok"] is True and "healthy" in doctor_payload
    checks = doctor_payload["checks"]
    names = " ".join(str(check.get("name", "")).lower() for check in checks)
    assert "token" in names
    assert "session" in names or "secrets" in names or "sesion" in names
    # Token en claro: doctor debe avisar y sugerir --encrypt.
    doctor_text = json.dumps(doctor_payload, ensure_ascii=False).lower()
    assert "encrypt" in doctor_text or "cifr" in doctor_text

    # Con --encrypt deja de estar en claro.
    tgc.set_token(fake_bot.token, extra=["--encrypt"])
    assert tgc.token_raw().startswith("{")  # type: ignore[union-attr]
    encrypted_doctor = tgc.run("doctor", "--json")
    assert encrypted_doctor.code == 0
    assert encrypted_doctor.json()["checks"]


@POSIX_ONLY
def test_credentials_permissions_posix(tgc: TgcContext, fake_bot) -> None:
    tgc.set_token(fake_bot.token)
    tgc.login()
    assert stat.S_IMODE(tgc.token_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(tgc.secrets_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(tgc.home.stat().st_mode) == 0o700
    assert stat.S_IMODE(tgc.backups_dir.stat().st_mode) == 0o700
