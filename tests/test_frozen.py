"""Contrato "frozen" (EXE de PyInstaller) sin construir el EXE.

Un ejecutable congelado no puede hacer ``python -c`` (no hay interprete
accesible), asi que ``spawn_daemon`` relanza *el propio EXE* con el argv
interno ``__daemon-bootstrap`` y ``cli.main`` lo atiende antes de argparse.
Aqui se fija ese contrato con ``monkeypatch`` de ``sys.frozen``/``sys.executable``.

Tambien se comprueba que el flag es invisible en la superficie publica
(``--help``/``capabilities``): es un detalle interno CLI <-> EXE, no un comando.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from telegram_cli import cli, plug_install, transport

FAKE_EXE = r"C:\fake\dist\tgc.exe"


def _freeze(monkeypatch: pytest.MonkeyPatch, executable: str = FAKE_EXE) -> None:
    """Simula el runtime de un EXE PyInstaller (``sys.frozen`` + executable)."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", executable)


def _unfreeze(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(sys, "frozen", raising=False)


# ---------------------------------------------------------------------------
# A) Comando del daemon (transport)
# ---------------------------------------------------------------------------
def test_daemon_command_python_normal_uses_c(monkeypatch: pytest.MonkeyPatch) -> None:
    _unfreeze(monkeypatch)
    command = transport._daemon_command()
    assert command == [sys.executable, "-c", transport._daemon_bootstrap()]
    assert "run_daemon" in command[2]


def test_daemon_command_frozen_relaunches_exe(monkeypatch: pytest.MonkeyPatch) -> None:
    _freeze(monkeypatch)
    command = transport._daemon_command()
    assert command == [str(Path(FAKE_EXE).resolve()), transport.DAEMON_BOOTSTRAP_ARG]
    assert "-c" not in command
    assert "run_daemon" not in " ".join(command)


def test_bootstrap_flag_ignored_with_extra_argv(monkeypatch: pytest.MonkeyPatch) -> None:
    """Con argv extra NO se intercepta: el flag interno va solo."""
    called: list[object] = []
    from telegram_cli import daemon as daemon_module

    monkeypatch.setattr(daemon_module, "run_daemon", lambda paths: called.append(paths) or 0)
    # Se delega en argparse, que no conoce el flag -> error de uso (2).
    assert cli.main([transport.DAEMON_BOOTSTRAP_ARG, "version"]) == 2
    assert called == []


# ---------------------------------------------------------------------------
# B) Flag interno (cli)
# ---------------------------------------------------------------------------
def test_bootstrap_flag_matches_between_modules() -> None:
    assert transport.DAEMON_BOOTSTRAP_ARG == cli.DAEMON_BOOTSTRAP_ARG == "__daemon-bootstrap"


def test_is_daemon_bootstrap_only_for_exact_argv() -> None:
    assert cli._is_daemon_bootstrap([transport.DAEMON_BOOTSTRAP_ARG]) is True
    assert cli._is_daemon_bootstrap([transport.DAEMON_BOOTSTRAP_ARG, "version"]) is False
    assert cli._is_daemon_bootstrap(["version", transport.DAEMON_BOOTSTRAP_ARG]) is False
    assert cli._is_daemon_bootstrap([]) is False


def test_main_dispatches_bootstrap_to_daemon(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from telegram_cli import daemon as daemon_module

    seen: dict[str, object] = {}

    def fake_run_daemon(paths: object) -> int:
        seen["paths"] = paths
        return 7

    monkeypatch.setenv("TGC_HOME", str(tmp_path))
    monkeypatch.setattr(daemon_module, "run_daemon", fake_run_daemon)
    assert cli.main([transport.DAEMON_BOOTSTRAP_ARG]) == 7
    paths = seen["paths"]
    assert Path(getattr(paths, "root")) == tmp_path


def test_internal_flag_hidden_from_help_and_capabilities() -> None:
    cli.build_parser()
    assert transport.DAEMON_BOOTSTRAP_ARG not in cli.build_parser().format_help()
    payload = cli._capabilities_payload()
    assert transport.DAEMON_BOOTSTRAP_ARG not in payload["command_names"]
    assert all(
        transport.DAEMON_BOOTSTRAP_ARG not in str(command)
        for command in payload["commands"]
    )


# ---------------------------------------------------------------------------
# C) Binario de tgc para los plugins (plug_install)
# ---------------------------------------------------------------------------
def test_tgc_bin_frozen_is_the_exe_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    _freeze(monkeypatch)

    def fail_which(_name: str) -> str:
        raise AssertionError("frozen no debe consultar PATH")

    monkeypatch.setattr(plug_install.shutil, "which", fail_which)
    argv, warnings = plug_install._tgc_bin()
    assert argv == [str(Path(FAKE_EXE).resolve())]
    assert "-m" not in argv
    assert warnings == []


def test_tgc_bin_python_normal_keeps_module_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    _unfreeze(monkeypatch)
    monkeypatch.setattr(plug_install.shutil, "which", lambda _name: None)
    argv, warnings = plug_install._tgc_bin()
    assert argv == [str(Path(sys.executable).resolve()), "-m", "telegram_cli"]
    assert warnings and "PATH" in warnings[0]


def test_tgc_bin_python_normal_prefers_path(monkeypatch: pytest.MonkeyPatch) -> None:
    _unfreeze(monkeypatch)
    monkeypatch.setattr(plug_install.shutil, "which", lambda _name: FAKE_EXE)
    argv, warnings = plug_install._tgc_bin()
    assert argv == [str(Path(FAKE_EXE).resolve())]
    assert warnings == []
