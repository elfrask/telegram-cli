"""E2E de ``tgc plug-install`` / ``tgc plug-list`` (v1.3) y validación de plugins.

Nunca toca configuraciones reales de DSH/opencode/pi: todos los destinos son
temporales (``--dir``/``--project`` bajo ``tmp_path`` o el ``TGC_HOME`` del test).
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from conftest import CMD_TIMEOUT, REPO_ROOT, TgcContext

PLUGINS_DIR = REPO_ROOT / "telegram_cli" / "plugins"
TUNNEL_PLUGINS = ("tunnel-dsh", "tunnel-opencode", "tunnel-pi")
BIN_ARRAY_RE = re.compile(r"\[(?:\s*\"[^\"]*\"\s*,)*\s*\"[^\"]*\"\s*\]")


def _plug_ready() -> bool:
    try:
        import telegram_cli.plug_install  # noqa: F401
    except Exception:
        return False
    cli = (REPO_ROOT / "telegram_cli" / "cli.py").read_text(encoding="utf-8")
    if "plug-install" not in cli or "plug-list" not in cli:
        return False
    return all((PLUGINS_DIR / name).exists() for name in TUNNEL_PLUGINS)


pytestmark = pytest.mark.skipif(
    not _plug_ready(), reason="v1.3 (plug-install/plugins) aún no implementado"
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _json(result) -> dict:
    assert result.code == 0, f"{result.stdout}\n{result.stderr}"
    payload = result.json()
    assert isinstance(payload, dict)
    return payload


def _files_under(directory: Path) -> list[Path]:
    if not directory.exists():
        return []
    return [path for path in directory.rglob("*") if path.is_file()]


def _read_any(files: list[Path], *, suffix: str) -> str:
    for path in files:
        if path.suffix == suffix:
            return path.read_text(encoding="utf-8")
    raise AssertionError(f"no hay archivo {suffix} en {files}")


def _assert_bin_replaced(files: list[Path]) -> None:
    contents = "\n".join(
        path.read_text(encoding="utf-8", errors="replace") for path in files
    )
    assert "__TGC_BIN__" not in contents, "quedó el placeholder __TGC_BIN__"
    arrays = [match.group(0) for match in BIN_ARRAY_RE.finditer(contents)]
    assert arrays, "no se encontró el array JSON del binario"
    valid = [array for array in arrays if _is_json_array(array)]
    assert valid, f"arrays inválidos: {arrays[:5]}"
    joined = " ".join(valid).lower()
    assert "python" in joined or "tgc" in joined


def _is_json_array(text: str) -> bool:
    try:
        value = json.loads(text)
    except ValueError:
        return False
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


# ---------------------------------------------------------------------------
# DSH: paquete + cordis.patch.yml, sin --register imprime instrucciones
# ---------------------------------------------------------------------------
def test_plug_install_dsh_temp_dir(tgc: TgcContext, tmp_path: Path) -> None:
    destination = tmp_path / "dsh-plugins"
    result = tgc.run(
        "plug-install", "tunnel-dsh", "--dir", str(destination),
        "--no-register", "--json",
    )
    payload = _json(result)
    assert payload["ok"] is True
    files = _files_under(destination)
    assert files, f"no se copió nada a {destination}"
    names = {path.name for path in files}
    assert "cordis.patch.yml" in names, names
    _assert_bin_replaced(files)
    # Sin --register debe imprimir/emitir las instrucciones de registro DSH.
    text = (result.stdout + result.stderr).lower()
    assert "dsh" in text and ("plugin" in text or "registr" in text)
    assert payload.get("instructions"), payload
    assert any("dsh" in str(line).lower() for line in payload["instructions"])
    # El registro real de DSH exige seleccionar el bundle (app de escritorio /
    # plugin_manager); las instrucciones tienen que decirlo.
    lowered = " ".join(str(line).lower() for line in payload["instructions"])
    assert "bundle" in lowered or "plugins" in lowered, payload["instructions"]


def test_plug_install_dry_run_writes_nothing(tgc: TgcContext, tmp_path: Path) -> None:
    destination = tmp_path / "dry"
    result = tgc.run(
        "plug-install", "tunnel-dsh", "--dir", str(destination),
        "--no-register", "--dry-run", "--json",
    )
    payload = _json(result)
    assert payload["ok"] is True
    # dry-run: lista destinos planeados pero NO escribe nada.
    assert payload.get("files"), payload
    assert payload.get("instructions"), payload
    assert not _files_under(destination), "dry-run no debe escribir archivos"


def test_plug_install_force_makes_backup(tgc: TgcContext, tmp_path: Path) -> None:
    destination = tmp_path / "force"
    first = tgc.run(
        "plug-install", "tunnel-dsh", "--dir", str(destination),
        "--no-register", "--json",
    )
    _json(first)
    existing = _files_under(destination)
    assert existing
    # Cambia un archivo instalado y reinstala con --force: backup .bak.
    target = existing[0]
    target.write_text("// modificado por el test\n", encoding="utf-8")
    second = tgc.run(
        "plug-install", "tunnel-dsh", "--dir", str(destination),
        "--no-register", "--force", "--json",
    )
    _json(second)
    # El backup es determinista: <archivo>.bak (no depende del orden de listado).
    backup = target.with_name(target.name + ".bak")
    assert backup.is_file(), f"no hubo backup para {target.name} en {_files_under(destination)}"
    assert "// modificado" in backup.read_text(encoding="utf-8", errors="replace")


# ---------------------------------------------------------------------------
# opencode / pi con --project
# ---------------------------------------------------------------------------
def test_plug_install_opencode_project(tgc: TgcContext, tmp_path: Path) -> None:
    project = tmp_path / "mi-proyecto"
    project.mkdir()
    result = tgc.run(
        "plug-install", "tunnel-opencode", "--project", str(project),
        "--no-register", "--json",
    )
    _json(result)
    plugins_root = project / ".opencode" / "plugins"
    files = _files_under(plugins_root)
    assert files, f"no se instaló en {plugins_root}"
    assert any(path.suffix in {".js", ".ts"} for path in files), files
    _assert_bin_replaced(files)


def test_plug_install_pi_project(tgc: TgcContext, tmp_path: Path) -> None:
    project = tmp_path / "mi-proyecto"
    project.mkdir()
    result = tgc.run(
        "plug-install", "tunnel-pi", "--project", str(project),
        "--no-register", "--json",
    )
    _json(result)
    extensions_root = project / ".pi" / "extensions"
    files = _files_under(extensions_root)
    assert files, f"no se instaló en {extensions_root}"
    assert any(path.suffix == ".ts" for path in files), files
    _assert_bin_replaced(files)


# ---------------------------------------------------------------------------
# plug-list y agente desconocido
# ---------------------------------------------------------------------------
def test_plug_list_lists_installed(tgc: TgcContext, tmp_path: Path) -> None:
    destination = tmp_path / "listed"
    _json(tgc.run(
        "plug-install", "tunnel-dsh", "--dir", str(destination),
        "--no-register", "--json",
    ))
    listed = tgc.run("plug-list", "--json")
    payload = _json(listed)
    items = payload.get("items") or []
    assert items, "plug-list debe listar lo instalado"
    text = json.dumps(payload, ensure_ascii=False).lower()
    assert "tunnel-dsh" in text or "dsh" in text
    if items:
        entry = items[0]
        assert isinstance(entry, dict)
        assert any(key in entry for key in ("name", "plugin", "agent", "id"))


def test_plug_install_accepts_aliases(tgc: TgcContext, tmp_path: Path) -> None:
    result = tgc.run(
        "plug-install", "dsh", "--dir", str(tmp_path / "alias"),
        "--no-register", "--json",
    )
    payload = _json(result)
    assert payload["agent"] == "tunnel-dsh"


def test_plug_install_unknown_agent_exits_2(tgc: TgcContext, tmp_path: Path) -> None:
    result = tgc.run(
        "plug-install", "tunnel-inexistente", "--dir", str(tmp_path / "x"),
        "--no-register", "--json",
    )
    assert result.code == 2, f"{result.code}\n{result.stdout}\n{result.stderr}"
    payload = result.json()
    assert payload["ok"] is False


# ---------------------------------------------------------------------------
# Validación de los plugins empaquetados
# ---------------------------------------------------------------------------
def test_bundle_selection_detects_profile_binding(tmp_path: Path, monkeypatch) -> None:
    """DSH solo carga un plugin si el perfil lo selecciona en dsh.profile.bundles."""
    import telegram_cli.plug_install as plug_install

    profile = tmp_path / "profile"
    profile.mkdir()
    manifest = profile / "package.json"
    manifest.write_text(
        json.dumps({"name": "dsh-profile-x", "dsh": {"profile": {"bundles": ["a", "b"]}}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("DSH_PROFILE_DIR", str(profile))
    assert plug_install._dsh_profile_dir("x") == profile.resolve()
    assert plug_install._bundle_selected("x", "a") is True
    assert plug_install._bundle_selected("x", "zzz") is False

    manifest.write_text(json.dumps({"name": "dsh-profile-x"}), encoding="utf-8")
    assert plug_install._bundle_selected("x", "a") is False

    # Sin DSH_PROFILE_DIR cae a $DSH_HOME/profiles/<perfil>.
    monkeypatch.delenv("DSH_PROFILE_DIR", raising=False)
    monkeypatch.setenv("DSH_HOME", str(tmp_path / "dsh-home"))
    assert plug_install._dsh_profile_dir("x") == (tmp_path / "dsh-home" / "profiles" / "x").resolve()


def test_packaged_plugins_exist_and_use_placeholder() -> None:
    for name in TUNNEL_PLUGINS:
        directory = PLUGINS_DIR / name
        files = _files_under(directory)
        assert files, f"{name} no tiene archivos empaquetados"
        joined = "\n".join(
            path.read_text(encoding="utf-8", errors="replace") for path in files
        )
        assert "__TGC_BIN__" in joined, f"{name} no usa el placeholder __TGC_BIN__"
        assert "/tgc-tunnel" in joined or "tgc-tunnel" in joined


def _node_check(path: Path) -> tuple[bool, str]:
    import subprocess
    import sys

    node = shutil.which("node")
    if node is None:
        return True, "node no disponible"
    args = [node]
    if path.suffix in {".ts", ".mts", ".cts"}:
        args.extend(["--experimental-strip-types"])
    args.extend(["--check", str(path)])
    completed = subprocess.run(
        args, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if completed.returncode == 0:
        return True, ""
    # Node < 22.6 con .ts: no es un fallo de sintaxis del plugin; se avisa.
    message = (completed.stderr or completed.stdout or "").strip()
    if path.suffix in {".ts", ".mts", ".cts"} and (
        "strip-types" in message.lower() or "unknown option" in message.lower()
    ):
        return True, message
    return False, message


def test_packaged_plugins_node_syntax() -> None:
    import shutil as _shutil

    if _shutil.which("node") is None:
        pytest.skip("node no disponible para validar sintaxis JS/TS")
    checked = 0
    failures: list[str] = []
    for name in TUNNEL_PLUGINS:
        for path in _files_under(PLUGINS_DIR / name):
            if path.suffix not in {".js", ".mjs", ".cjs", ".ts", ".mts", ".cts"}:
                continue
            ok, message = _node_check(path)
            checked += 1
            if not ok:
                failures.append(f"{path}: {message}")
    assert checked >= 3, f"solo se validaron {checked} archivos JS/TS"
    assert not failures, "\n".join(failures)
