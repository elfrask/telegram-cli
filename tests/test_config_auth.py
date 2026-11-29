"""Unitarios de ``telegram_cli.config`` para el almacenamiento v1.1.

Cubren el layout nuevo (``key.token`` + ``secrets.json``), el modo de cifrado del
token, la migración del layout v1.0 (``link.json``) y los backups.

Se saltan automáticamente mientras el módulo v1.1 no esté implementado, para no
romper la suite de otros compañeros durante la migración.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from telegram_cli import config, crypto

TOKEN = "123456789:AAFakeLocalBotTokenForTests_0123456789"
POSIX_ONLY = pytest.mark.skipif(os.name != "posix", reason="permisos POSIX")


def _v11_ready() -> bool:
    needed = (
        "load_token",
        "save_token",
        "delete_token",
        "token_fingerprint",
        "load_secrets",
        "save_secrets",
        "session_summary",
        "migrate_legacy",
        "backup_credentials",
    )
    if not all(hasattr(config, name) for name in needed):
        return False
    try:
        paths = config.Paths(Path("."))
    except Exception:  # pragma: no cover
        return False
    return all(
        hasattr(paths, attr)
        for attr in ("token_file", "secrets_file", "backups_dir", "legacy_link_file")
    )


pytestmark = pytest.mark.skipif(
    not _v11_ready(), reason="v1.1 (key.token/secrets.json) aún no implementado"
)


@pytest.fixture()
def paths(tmp_path: Path) -> config.Paths:
    return config.Paths(tmp_path / "home")


# ---------------------------------------------------------------------------
# Layout de rutas
# ---------------------------------------------------------------------------
def test_paths_v11_layout(paths: config.Paths) -> None:
    root = paths.root
    assert paths.token_file == root / "key.token"
    assert paths.secrets_file == root / "secrets.json"
    assert paths.backups_dir == root / "backups"
    assert paths.legacy_link_file == root / "link.json"
    # El resto del layout se conserva.
    assert paths.settings_file == root / "settings.json"
    assert paths.state_file == root / "state.json"
    assert paths.key_file == root / "key"
    assert paths.daemon_info_file == root / "runtime" / "daemon.json"


def test_paths_ensure_creates_backups_dir(paths: config.Paths) -> None:
    paths.ensure()
    assert paths.backups_dir.is_dir()
    assert paths.token_file.parent == paths.root
    assert paths.secrets_file.parent == paths.root


def test_default_home_is_tgc(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TGC_HOME", raising=False)
    assert config.resolve_home().name == ".tgc"


# ---------------------------------------------------------------------------
# key.token: texto plano por defecto + modo cifrado
# ---------------------------------------------------------------------------
def test_save_token_plain_by_default(paths: config.Paths) -> None:
    result = config.save_token(paths, TOKEN)
    assert result["encrypted"] is False
    assert result["fingerprint"] == config.token_fingerprint(TOKEN)
    assert result["bytes"] == len(TOKEN.encode("utf-8"))
    assert Path(result["path"]) == paths.token_file
    raw = paths.token_file.read_text(encoding="utf-8").strip()
    assert raw == TOKEN  # texto plano por defecto
    assert not raw.startswith("{")
    assert config.load_token(paths) == TOKEN


def test_save_token_encrypted_blob_roundtrip(paths: config.Paths) -> None:
    result = config.save_token(paths, TOKEN, encrypt=True)
    assert result["encrypted"] is True
    raw = paths.token_file.read_text(encoding="utf-8").strip()
    assert raw.startswith("{")
    blob = json.loads(raw)
    assert blob["alg"] == "aes-256-gcm"
    assert TOKEN not in raw
    assert config.load_token(paths) == TOKEN


def test_save_token_preserves_current_mode(paths: config.Paths) -> None:
    config.save_token(paths, TOKEN, encrypt=True)
    # encrypt=None conserva el modo cifrado...
    config.save_token(paths, "222:otro-token")
    assert paths.token_file.read_text(encoding="utf-8").strip().startswith("{")
    assert config.load_token(paths) == "222:otro-token"
    # ...y se puede volver a texto plano explícitamente.
    config.save_token(paths, TOKEN, encrypt=False)
    assert paths.token_file.read_text(encoding="utf-8").strip() == TOKEN


def test_delete_token(paths: config.Paths) -> None:
    config.save_token(paths, TOKEN)
    assert config.delete_token(paths) is True
    assert not paths.token_file.exists()
    assert config.load_token(paths) is None
    assert config.delete_token(paths) is False


def test_token_fingerprint(paths: config.Paths) -> None:
    fingerprint = config.token_fingerprint(TOKEN)
    assert fingerprint.startswith("sha256:")
    assert len(fingerprint.split(":", 1)[1]) == 16
    assert fingerprint == config.token_fingerprint(TOKEN)
    assert fingerprint != config.token_fingerprint(TOKEN + "x")
    # No filtra el token.
    assert TOKEN not in fingerprint


def test_load_token_tolerates_corrupt_blob(paths: config.Paths) -> None:
    paths.ensure()
    paths.token_file.write_text("{no es json", encoding="utf-8")
    with pytest.raises(Exception):
        config.load_token(paths)


POSIX_ONLY_TEST = POSIX_ONLY


@POSIX_ONLY_TEST
def test_token_and_secrets_permissions(paths: config.Paths) -> None:
    config.save_token(paths, TOKEN)
    config.save_secrets(paths, {"version": 1, "session": None})
    assert stat.S_IMODE(paths.token_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(paths.secrets_file.stat().st_mode) == 0o600


# ---------------------------------------------------------------------------
# secrets.json y resumen de sesión
# ---------------------------------------------------------------------------
def test_secrets_roundtrip_and_corrupt(paths: config.Paths) -> None:
    data = {
        "version": 1,
        "api_base": "http://127.0.0.1:9",
        "session": {"owner": {"user_id": 7, "chat_id": 7}, "method": "code"},
        "pairing": None,
    }
    config.save_secrets(paths, data)
    assert config.load_secrets(paths) == data
    paths.secrets_file.write_text("{corrupto", encoding="utf-8")
    assert config.load_secrets(paths) == {}
    paths.secrets_file.write_text("[1, 2]", encoding="utf-8")
    assert config.load_secrets(paths) == {}


def test_session_summary_without_credentials(paths: config.Paths) -> None:
    summary = config.session_summary(paths)
    assert summary["logged_in"] is False
    assert summary["token_present"] is False
    assert summary["token_encrypted"] is False
    assert summary["owner"] is None
    assert summary["bot"] is None
    assert summary["method"] is None
    assert Path(summary["token_file"]) == paths.token_file
    assert Path(summary["secrets_file"]) == paths.secrets_file
    assert Path(summary["home"]) == paths.root


def test_session_summary_with_plain_session(paths: config.Paths) -> None:
    config.save_token(paths, TOKEN)
    config.save_secrets(
        paths,
        {
            "version": 1,
            "api_base": "http://127.0.0.1:9",
            "session": {
                "created_at": 10.0,
                "logged_in_at": 11.0,
                "method": "code",
                "bot": {"id": 1, "username": "bot", "name": "Bot"},
                "owner": {"user_id": 7, "chat_id": 7, "username": "yo"},
                "token_fingerprint": config.token_fingerprint(TOKEN),
                "token_encrypted": False,
            },
        },
    )
    summary = config.session_summary(paths)
    assert summary["logged_in"] is True
    assert summary["token_present"] is True
    assert summary["token_encrypted"] is False
    assert summary["owner"]["user_id"] == 7
    assert summary["bot"]["username"] == "bot"
    assert summary["method"] == "code"
    assert summary["api_base"] == "http://127.0.0.1:9"
    assert summary["token_fingerprint"] == config.token_fingerprint(TOKEN)
    assert TOKEN not in json.dumps(summary)


def test_session_summary_detects_encrypted_token(paths: config.Paths) -> None:
    config.save_token(paths, TOKEN, encrypt=True)
    summary = config.session_summary(paths)
    assert summary["token_present"] is True
    assert summary["token_encrypted"] is True


# ---------------------------------------------------------------------------
# Backups y migración legacy
# ---------------------------------------------------------------------------
def test_backup_credentials_copies_both_files(paths: config.Paths) -> None:
    config.save_token(paths, TOKEN)
    config.save_secrets(paths, {"version": 1, "session": {"method": "code"}})
    destination = config.backup_credentials(paths)
    assert Path(destination).is_dir()
    assert Path(destination) == config.Paths(paths.root).backups_dir / Path(destination).name
    assert (Path(destination) / "key.token").read_text(encoding="utf-8").strip() == TOKEN
    assert json.loads((Path(destination) / "secrets.json").read_text(encoding="utf-8"))[
        "session"
    ]["method"] == "code"


def _write_legacy_link_json(paths: config.Paths, token: str, *, encrypt: bool) -> None:
    from telegram_cli.protocol import LinkInfo

    paths.ensure()
    blob = crypto.encrypt_secret(paths, token) if encrypt else {
        "v": 1,
        "alg": "plain-b64",
        "data": crypto.b64e(token.encode("utf-8")),
    }
    legacy = LinkInfo(
        bot_id=123,
        bot_username="bot_legacy",
        bot_name="Bot Legacy",
        linked_at=1000.0,
        link_method="token",
        api_base="http://127.0.0.1:9",
        token_enc=blob,
    )
    from telegram_cli.protocol import Owner

    legacy.owner = Owner(user_id=42, chat_id=42, username="viejo", first_name="Viejo")
    legacy_paths = paths
    (legacy_paths.legacy_link_file).write_text(
        json.dumps(legacy.to_dict(), ensure_ascii=False), encoding="utf-8"
    )


def test_migrate_legacy_link_json(paths: config.Paths) -> None:
    _write_legacy_link_json(paths, TOKEN, encrypt=True)
    assert config.migrate_legacy(paths) is True

    assert paths.token_file.exists()
    assert config.load_token(paths) == TOKEN
    secrets = config.load_secrets(paths)
    session = secrets.get("session")
    assert session is not None
    assert session["owner"]["user_id"] == 42
    assert session["bot"]["username"] == "bot_legacy"
    assert TOKEN not in json.dumps(secrets)
    assert not paths.legacy_link_file.exists()
    assert (paths.root / "link.json.migrated").exists()

    # Idempotente: la segunda llamada no hace nada.
    assert config.migrate_legacy(paths) is False
    assert config.load_token(paths) == TOKEN


def test_migrate_legacy_plain_b64_token(paths: config.Paths) -> None:
    _write_legacy_link_json(paths, TOKEN, encrypt=False)
    assert config.migrate_legacy(paths) is True
    assert config.load_token(paths) == TOKEN


def test_migrate_legacy_without_link_file(paths: config.Paths) -> None:
    paths.ensure()
    assert config.migrate_legacy(paths) is False
    assert not paths.token_file.exists()
