"""Tests de ``tgc skill`` y del contrato de ayuda/capabilities (v1.4).

La skill es la documentación que los agentes leen para aprender el CLI, así que
debe estar completa, actualizada y no mencionar el modo túnel eliminado.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from conftest import CMD_TIMEOUT
from telegram_cli.protocol import VERSION

_NEEDLES = (
    "tgc server",
    "tgc inbox wait",
    "tgc inbox list",
    "tgc ask",
    "tgc notify",
    "tgc send",
    "tgc skill",
)


def test_skill_prints_complete_skill(tgc: Any) -> None:
    result = tgc.run("skill", timeout=CMD_TIMEOUT)
    assert result.code == 0, result.stderr
    text = result.stdout
    assert text.startswith("---\nname: telegram-cli"), "la skill debe imprimir el frontmatter"
    for needle in _NEEDLES:
        assert needle in text, f"falta {needle!r} en la skill"
    assert "tgc tunnel" not in text
    assert "plug-install" not in text
    assert "tgc serve" not in text.replace("tgc server", "")
    assert "tgc stop" not in text.replace("tgc server", "")


def test_skill_json_returns_content(tgc: Any) -> None:
    result, payload = tgc.run_json("skill", timeout=CMD_TIMEOUT)
    assert result.code == 0, result.stderr
    assert payload["ok"] is True
    assert payload["installed"] is False
    assert isinstance(payload["content"], str)
    assert len(payload["content"]) > 10_000
    assert Path(payload["path"]).name == "SKILL.md"


def test_skill_install_copies_file(tgc: Any, tmp_path: Path) -> None:
    destination = tmp_path / "skills" / "telegram-cli"
    result, payload = tgc.run_json("skill", "--install", str(destination), timeout=CMD_TIMEOUT)
    assert result.code == 0, result.stderr
    assert payload["ok"] is True
    assert payload["installed"] is True
    written = Path(payload["path"])
    assert written.is_file()
    assert written.parent == destination
    assert "tgc server" in written.read_text(encoding="utf-8")


def test_help_lists_server_and_hides_tunnel(tgc: Any) -> None:
    help_result = tgc.run("--help", timeout=CMD_TIMEOUT)
    assert help_result.code == 0, help_result.stderr
    text = help_result.stdout
    assert "server" in text
    assert "inbox" in text
    assert "tunnel" not in text.lower()
    assert "plug-" not in text
    assert "==SUPPRESS==" not in text, "los alias ocultos no deben aparecer"


def test_capabilities_catalog_matches_v14(tgc: Any) -> None:
    result, payload = tgc.run_json("capabilities", timeout=CMD_TIMEOUT)
    assert result.code == 0, result.stderr
    assert payload["version"] == VERSION
    names = payload["command_names"]
    for expected in ("server", "inbox list", "inbox get", "inbox wait", "skill"):
        assert expected in names, f"falta {expected!r} en capabilities"
    assert not any("tunnel" in name or name.startswith("plug-") for name in names)
    server = next(cmd for cmd in payload["commands"] if cmd["command"] == "server")
    subcommands = [sub["command"] for sub in server.get("subcommands") or []]
    assert "server status" in subcommands
    assert "server restart" in subcommands
    assert "server shutdown" in subcommands
    notes = " ".join(payload["notes"])
    assert "servidor" in notes.lower()
    assert "tunnel" not in notes.lower()


def test_alias_help_still_works(tgc: Any) -> None:
    for alias in ("serve", "stop"):
        result = tgc.run(alias, "--help", timeout=CMD_TIMEOUT)
        assert result.code == 0, result.stderr
        assert "usage: tgc" in result.stdout


def test_help_and_skill_tell_agents_to_check_status(tgc: Any) -> None:
    """Los agentes deben verificar `tgc status` antes de asumir que no hay auth.

    Las credenciales viven en ~/.tgc, no en variables de entorno; la ayuda y la
    skill deben decirlo explícitamente para que no desistan en cada sesión.
    """
    help_text = tgc.run("--help", timeout=CMD_TIMEOUT).stdout
    assert "tgc status --json" in help_text
    assert "variables de entorno" in help_text
    assert "~/.tgc" in help_text
    assert "primera vez" in help_text

    status_help = tgc.run("status", "--help", timeout=CMD_TIMEOUT).stdout
    assert "tgc status --json" in status_help
    assert "variables" in status_help

    skill_text = tgc.run("skill", timeout=CMD_TIMEOUT).stdout
    assert "tgc status --json" in skill_text
    assert "variables de entorno" in skill_text
    assert "primera vez" in skill_text
    assert "no significa que `tgc` no funcione" in skill_text

    result, caps = tgc.run_json("capabilities", timeout=CMD_TIMEOUT)
    assert result.code == 0, result.stderr
    assert any("tgc status" in note for note in caps["notes"]), caps["notes"]
