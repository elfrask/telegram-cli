"""Unitarios de ``telegram_cli.config`` (Paths, JSON atómico, lock, estado)."""

from __future__ import annotations

import json
import os
import stat
import threading
from pathlib import Path

import pytest

from telegram_cli import config, errors
from telegram_cli.protocol import LinkInfo, Owner, Settings

POSIX_ONLY = pytest.mark.skipif(os.name != "posix", reason="permisos POSIX")


@pytest.fixture()
def paths(tmp_path: Path) -> config.Paths:
    return config.Paths(tmp_path / "home")


# ---------------------------------------------------------------------------
# resolve_home / Paths
# ---------------------------------------------------------------------------
def test_resolve_home_explicit_wins(paths: config.Paths, tmp_path: Path) -> None:
    other = tmp_path / "otro"
    assert config.resolve_home(other) == other.resolve()
    assert config.resolve_home(str(other)) == other.resolve()


def test_resolve_home_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TGC_HOME", str(tmp_path / "desde-env"))
    assert config.resolve_home() == (tmp_path / "desde-env").resolve()


def test_resolve_home_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TGC_HOME", raising=False)
    resolved = config.resolve_home()
    assert resolved.name == ".telegram-cli"
    assert resolved.is_absolute()


def test_paths_layout(paths: config.Paths) -> None:
    root = paths.root
    assert paths.link_file == root / "link.json"
    assert paths.settings_file == root / "settings.json"
    assert paths.state_file == root / "state.json"
    assert paths.key_file == root / "key"
    assert paths.history_file == root / "history.jsonl"
    assert paths.inbox_dir == root / "inbox"
    assert paths.logs_dir == root / "logs"
    assert paths.runtime_dir == root / "runtime"
    assert paths.pairing_dir == root / "pairing"
    assert paths.lock_file.parent == root
    assert paths.daemon_info_file == root / "runtime" / "daemon.json"
    assert paths.log_file == root / "logs" / "daemon.log"
    assert paths.link_backup_file == root / "link.bak"


def test_paths_ensure_creates_dirs_idempotently(paths: config.Paths) -> None:
    paths.ensure()
    for directory in (paths.root, paths.inbox_dir, paths.logs_dir,
                      paths.runtime_dir, paths.pairing_dir):
        assert directory.is_dir()
    # Idempotente y no crea archivos de estado por adelantado.
    paths.ensure()
    assert not paths.link_file.exists()
    assert not paths.settings_file.exists()


def test_paths_resolve(paths: config.Paths) -> None:
    assert paths.resolve() == paths.root
    assert paths.resolve("a", "b") == paths.root / "a" / "b"
    absolute = Path(paths.root.anchor or "/") / "absoluto.txt"
    assert paths.resolve(absolute) == absolute


# ---------------------------------------------------------------------------
# JSON atómico y tolerante
# ---------------------------------------------------------------------------
def test_atomic_write_json_and_read_json(paths: config.Paths) -> None:
    target = paths.root / "sub" / "datos.json"
    config.atomic_write_json(target, {"texto": "canción", "n": 2})
    assert target.is_file()
    raw = target.read_text(encoding="utf-8")
    assert raw.endswith("\n")
    assert json.loads(raw) == {"texto": "canción", "n": 2}
    # Sin restos de temporales.
    assert list(target.parent.glob(".*.tmp")) == []
    # Sobrescritura limpia.
    config.atomic_write_json(target, {"n": 3})
    assert json.loads(target.read_text(encoding="utf-8")) == {"n": 3}


def test_read_json_tolerates_missing_and_corrupt(tmp_path: Path) -> None:
    missing = tmp_path / "no-existe.json"
    assert config.read_json(missing) is None
    assert config.read_json(missing, default={"x": 1}) == {"x": 1}

    corrupt = tmp_path / "corrupto.json"
    corrupt.write_text("{no es json", encoding="utf-8")
    assert config.read_json(corrupt) is None

    valid = tmp_path / "lista.json"
    valid.write_text("[1, 2, 3]", encoding="utf-8")
    assert config.read_json(valid) == [1, 2, 3]

    binary = tmp_path / "binario.json"
    binary.write_bytes(b"\xff\xfe\x00")
    assert config.read_json(binary) is None


POSIX_ONLY_TEST = POSIX_ONLY


@POSIX_ONLY_TEST
def test_atomic_write_permissions(paths: config.Paths) -> None:
    target = paths.root / "secreto.json"
    config.atomic_write_json(target, {"x": 1})
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


# ---------------------------------------------------------------------------
# link / settings / state
# ---------------------------------------------------------------------------
def test_link_roundtrip(paths: config.Paths) -> None:
    link = LinkInfo(bot_id=1, bot_username="bot", bot_name="Bot", linked_at=10.0,
                    link_method="token", token_enc={"v": 1, "alg": "aes-256-gcm",
                                                   "nonce": "x", "data": "y"})
    link.owner = Owner(user_id=7, chat_id=7, username="ana", first_name="Ana")
    config.save_link(paths, link)
    loaded = config.load_link(paths)
    assert loaded.is_linked is True
    assert loaded.owner is not None and loaded.owner.user_id == 7
    assert loaded.bot_username == "bot"
    assert loaded.token_enc == link.token_enc


def test_load_link_tolerates_missing_and_corrupt(paths: config.Paths) -> None:
    assert config.load_link(paths).is_linked is False
    paths.ensure()
    paths.link_file.write_text("{corrupto", encoding="utf-8")
    assert config.load_link(paths).is_linked is False
    paths.link_file.write_text('["no", "es", "dict"]', encoding="utf-8")
    assert config.load_link(paths).is_linked is False


def test_settings_roundtrip(paths: config.Paths) -> None:
    settings = Settings()
    settings.security.allow_groups = True
    settings.ui.locale = "en"
    settings.defaults = {"ask_timeout": 12.0}
    config.save_settings(paths, settings)
    loaded = config.load_settings(paths)
    assert loaded.security.allow_groups is True
    assert loaded.ui.locale == "en"
    assert loaded.defaults == {"ask_timeout": 12.0}


def test_load_settings_tolerates_corrupt(paths: config.Paths) -> None:
    assert config.load_settings(paths).ui.locale == "es"
    paths.ensure()
    paths.settings_file.write_text("no-json", encoding="utf-8")
    assert config.load_settings(paths).ui.locale == "es"
    paths.settings_file.write_text('{"security": {"auto_download": false}}', encoding="utf-8")
    assert config.load_settings(paths).security.auto_download is False


def test_state_defaults_normalization_and_roundtrip(paths: config.Paths) -> None:
    state = config.load_state(paths)
    assert state["update_offset"] == 0
    assert state["msg_map"] == {}
    assert state["asks"] == {}
    assert state["inbox"] == []
    assert state["last_update_at"] is None

    paths.ensure()
    paths.state_file.write_text(
        '{"update_offset": "17", "msg_map": [], "asks": "malo", '
        '"inbox": {}, "last_update_at": "12.5", "extra": true}',
        encoding="utf-8",
    )
    normalized = config.load_state(paths)
    assert normalized["update_offset"] == 17
    assert normalized["msg_map"] == {}
    assert normalized["asks"] == {}
    assert normalized["inbox"] == []
    assert normalized["last_update_at"] == 12.5
    assert normalized["extra"] is True

    config.save_state(paths, normalized)
    again = config.load_state(paths)
    assert again["update_offset"] == 17
    assert isinstance(again["last_update_at"], float)


def test_load_state_corrupt_types(paths: config.Paths) -> None:
    paths.ensure()
    paths.state_file.write_text('{"update_offset": "no-numero", "last_update_at": "x"}',
                                encoding="utf-8")
    state = config.load_state(paths)
    assert state["update_offset"] == 0
    assert state["last_update_at"] is None


# ---------------------------------------------------------------------------
# Lock y procesos
# ---------------------------------------------------------------------------
def test_file_lock_acquire_release_and_conflict(paths: config.Paths) -> None:
    with config.file_lock(paths):
        with pytest.raises(errors.ConfigError):
            with config.file_lock(paths):
                pass
    # Se puede readquirir tras soltar.
    with config.file_lock(paths):
        pass
    with config.file_lock(paths, timeout=0.2):
        pass


def test_file_lock_is_exclusive_between_threads(paths: config.Paths) -> None:
    order: list[str] = []
    acquired = threading.Event()
    release = threading.Event()

    def holder() -> None:
        with config.file_lock(paths):
            order.append("holder")
            acquired.set()
            release.wait(timeout=5)

    thread = threading.Thread(target=holder)
    thread.start()
    assert acquired.wait(timeout=5)
    try:
        with pytest.raises(errors.ConfigError):
            with config.file_lock(paths):
                order.append("second")
    finally:
        release.set()
        thread.join(timeout=5)
    assert "second" not in order


def test_pid_alive() -> None:
    assert config.pid_alive(os.getpid()) is True
    assert config.pid_alive(None) is False
    assert config.pid_alive(0) is False
    assert config.pid_alive(-5) is False
    assert config.pid_alive("no-numero") is False  # type: ignore[arg-type]
    assert config.pid_alive(999_999_999) is False


def test_atomic_write_does_not_leave_temp_on_error(paths: config.Paths) -> None:
    class NoSerializable:
        pass

    with pytest.raises(TypeError):
        config.atomic_write_json(paths.root / "x.json", {"obj": NoSerializable()})
    assert list(paths.root.glob("*.tmp")) == []
    assert list(paths.root.glob(".*.tmp")) == []
