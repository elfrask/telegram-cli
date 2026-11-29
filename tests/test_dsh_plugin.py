"""Harness Node del plugin de DeepSeek Harness (``tunnel-dsh``).

Ejecuta ``tests/js/tgc-tunnel-harness.mjs`` con un Node real. Se salta si no hay
Node disponible; el runtime de la app de escritorio trae uno en
``~/.dsh/dsh-runtimes/*/dependencies/node/bin/node(.exe)``.
"""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import REPO_ROOT

HARNESS = REPO_ROOT / "tests" / "js" / "tgc-tunnel-harness.mjs"
PLUGIN_INDEX = REPO_ROOT / "telegram_cli" / "plugins" / "tunnel-dsh" / "index.js"


def _find_node() -> str | None:
    override = os.environ.get("TGC_NODE")
    if override and Path(override).is_file():
        return override
    found = shutil.which("node")
    if found:
        return found
    home = Path(os.path.expanduser("~"))
    pattern = str(home / ".dsh" / "dsh-runtimes" / "*" / "dependencies" / "node" / "bin" / "node*")
    for candidate in sorted(glob.glob(pattern)):
        if Path(candidate).is_file() and Path(candidate).suffix.lower() in {".exe", ""}:
            return candidate
    return None


@pytest.mark.skipif(_find_node() is None, reason="Node no disponible para el harness del plugin")
def test_dsh_tunnel_plugin_harness() -> None:
    node = _find_node()
    assert node is not None
    assert HARNESS.is_file(), f"falta {HARNESS}"
    assert PLUGIN_INDEX.is_file(), f"falta {PLUGIN_INDEX}"
    completed = subprocess.run(
        [node, str(HARNESS)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    output = (completed.stdout or "") + (completed.stderr or "")
    assert completed.returncode == 0, output
    assert "TOTAL=" in output
    assert "FAIL=0" in output, output
