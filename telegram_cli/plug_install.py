"""Instalación de los plugins del modo túnel (v1.3).

Copia los plugins empaquetados en :mod:`telegram_cli.plugins` a la ubicación que
lee cada agente de código (DeepSeek Harness, opencode, pi), sustituye el
placeholder ``__TGC_BIN__`` por el ejecutable real de ``tgc`` y, en el caso de
DSH, puede registrarlo en el perfil con ``dsh plugin add``.

Contrato (ver ``docs/INTERFACES.md`` §6b y §12):

* ``install(agent, *, dest=None, project=None, register=False, force=False,
  dry_run=False) -> dict`` con ``{ok, agent, files, registered,
  restart_required, warnings, instructions}``.
* ``list_installed() -> list[dict]`` con las instalaciones que siguen en disco.
* Los fallos son :class:`PluginError` con ``.code`` para que el CLI traduzca a
  los exit codes documentados (agente desconocido → 2, registro DSH fallido → 7).

Solo stdlib. Nunca escribe fuera del destino elegido y jamás toca
``~/.dsh``, ``~/.config/opencode`` ni ``~/.pi`` salvo que el usuario invoque la
instalación global (que es precisamente la instalación pedida).
"""

from __future__ import annotations

import importlib.resources
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

from . import config
from .protocol import VERSION

__all__ = [
    "PLUGIN_AGENTS",
    "AGENTS",
    "PluginError",
    "install",
    "list_installed",
    "normalize_agent",
]

#: Identificadores canónicos de ``tgc plug-install``.
PLUGIN_AGENTS: tuple[str, ...] = ("tunnel-dsh", "tunnel-opencode", "tunnel-pi")

#: Alias cortos aceptados (el CLI también los normaliza).
AGENTS = PLUGIN_AGENTS

PLACEHOLDER = "__TGC_BIN__"
ENV_TGC_HOME = "TGC_HOME"
ENV_DSH_PROFILE = "DSH_PROFILE"
DEFAULT_DSH_PROFILE = "desktop"
REGISTER_TIMEOUT = 180.0

_ALIASES: dict[str, str] = {
    "dsh": "tunnel-dsh",
    "deepseek": "tunnel-dsh",
    "deepseek-harness": "tunnel-dsh",
    "tunnel-dsh": "tunnel-dsh",
    "opencode": "tunnel-opencode",
    "open-code": "tunnel-opencode",
    "tunnel-opencode": "tunnel-opencode",
    "pi": "tunnel-pi",
    "pi-agent": "tunnel-pi",
    "tunnel-pi": "tunnel-pi",
}

#: Ficheros de cada plugin empaquetado: ``(archivo en el paquete, nombre destino)``.
#: opencode y pi se instalan como ``.ts``: jiti/opencode cargan TypeScript sin
#: compilar (el contenido de opencode es JS válido, que también es TS válido).
_SOURCES: dict[str, tuple[tuple[str, str], ...]] = {
    "tunnel-dsh": (
        ("package.json", "package.json"),
        ("index.js", "index.js"),
        ("cordis.patch.yml", "cordis.patch.yml"),
        ("README.md", "README.md"),
    ),
    "tunnel-opencode": (("tgc-tunnel.ts", "tgc-tunnel.ts"),),
    "tunnel-pi": (("tgc-tunnel.ts", "index.ts"),),
}

#: Instrucciones de recarga por agente.
_RELOAD_HINT: dict[str, str] = {
    "tunnel-dsh": "Reinicia o recarga el perfil de DeepSeek Harness para que cargue el plugin.",
    "tunnel-opencode": (
        "Recarga opencode (los plugins se recargan en caliente); si no aparece el comando, "
        "reinicia el servicio con `opencode service restart`."
    ),
    "tunnel-pi": "Ejecuta `/reload` dentro de pi para que cargue la extensión.",
}


class PluginError(Exception):
    """Error de instalación con ``.code`` estable para el CLI.

    Códigos: ``unknown_agent``, ``register_failed``, ``register_unsupported``,
    ``conflict``, ``unsupported_option``, ``io``, ``source_missing``.
    """

    def __init__(
        self,
        message: str,
        *,
        code: str = "plugin",
        instructions: Iterable[str] | None = None,
        warnings: Iterable[str] | None = None,
    ) -> None:
        super().__init__(str(message))
        self.code = str(code)
        self.instructions = [str(item) for item in (instructions or ())]
        self.warnings = [str(item) for item in (warnings or ())]


# ---------------------------------------------------------------------------
# Helpers públicos
# ---------------------------------------------------------------------------
def normalize_agent(agent: Any) -> str:
    """Normaliza ``dsh|opencode|pi`` a su nombre canónico o lanza PluginError."""
    raw = str(agent or "").strip().lower()
    canonical = _ALIASES.get(raw)
    if canonical is None:
        raise PluginError(
            f"Agente desconocido: {agent!r}. Usa tunnel-dsh, tunnel-opencode o "
            "tunnel-pi (alias: dsh, opencode, pi).",
            code="unknown_agent",
        )
    return canonical


# ---------------------------------------------------------------------------
# Rutas de origen / destino
# ---------------------------------------------------------------------------
def _tgc_home() -> Path:
    return config.resolve_home()


def _source_root() -> Path:
    """Directorio de los plugins empaquetados (soporta ruedas instaladas)."""
    local = Path(__file__).resolve().parent / "plugins"
    if local.is_dir():
        return local
    try:  # pragma: no cover - ruedas/paquetes exóticos
        resource = importlib.resources.files("telegram_cli") / "plugins"
        candidate = Path(str(resource))
        if candidate.is_dir():
            return candidate
    except (ImportError, ModuleNotFoundError, TypeError, ValueError, OSError):
        pass
    raise PluginError(
        "No encuentro los plugins empaquetados de telegram-cli "
        f"(esperaba {local}); reinstala el paquete.",
        code="source_missing",
    )


def _source_dir(agent: str) -> Path:
    directory = _source_root() / agent
    if not directory.is_dir():
        raise PluginError(
            f"Falta el plugin empaquetado {agent} en {directory}; reinstala telegram-cli.",
            code="source_missing",
        )
    return directory


def _tgc_bin() -> tuple[list[str], list[str]]:
    """Ejecutable real de ``tgc`` y avisos asociados."""
    warnings: list[str] = []
    found = shutil.which("tgc")
    if found:
        return [str(Path(found).resolve())], warnings
    executable = str(Path(sys.executable).resolve())
    warnings.append(
        f"No se encontró `tgc` en PATH; el plugin usará `{executable} -m telegram_cli`."
    )
    return [executable, "-m", "telegram_cli"], warnings


def _home_dir() -> Path:
    """``~`` real (``USERPROFILE`` en Windows) para los destinos globales."""
    return Path(os.path.expanduser("~")).resolve()


def _dest_for(
    agent: str, *, dest: str | os.PathLike[str] | None, project: str | os.PathLike[str] | None
) -> tuple[Path, str]:
    """Destino base y origen (``global``/``project``/``custom``) del plugin."""
    if dest is not None:
        return Path(os.path.expanduser(os.fspath(dest))).resolve(), "custom"
    if project is not None:
        root = Path(os.path.expanduser(os.fspath(project))).resolve()
        if agent == "tunnel-opencode":
            return root / ".opencode" / "plugins", "project"
        return root / ".pi" / "extensions" / "tgc-tunnel", "project"
    home = _home_dir()
    if agent == "tunnel-dsh":
        return _tgc_home() / "plugins" / "tunnel-dsh", "global"
    if agent == "tunnel-opencode":
        return home / ".config" / "opencode" / "plugins", "global"
    return home / ".pi" / "agent" / "extensions" / "tgc-tunnel", "global"


def _plan_files(agent: str, base: Path, *, dest: str | os.PathLike[str] | None) -> list[tuple[str, Path]]:
    """Parejas ``(archivo origen, ruta destino)`` que hay que escribir."""
    pairs: list[tuple[str, Path]] = []
    destination_is_file = bool(dest) and base.suffix in (".js", ".ts", ".mjs", ".cjs")
    for source_name, target_name in _SOURCES[agent]:
        if destination_is_file:
            target = base
        else:
            target = base / target_name
        pairs.append((source_name, target))
    return pairs


def _plan_install(
    agent: str,
    *,
    dest: str | os.PathLike[str] | None,
    project: str | os.PathLike[str] | None,
) -> tuple[list[tuple[str, Path]], Path, str]:
    """Plan de escritura: ``(pares, base principal, origen)``.

    DSH siempre deja el paquete empaquetado en ``~/.tgc/plugins/tunnel-dsh``
    (la "fuente" que registra ``dsh plugin add``); con ``--dir`` además se copia
    al destino pedido y es ahí donde se registra. opencode/pi usan un único
    destino (archivo o carpeta).
    """
    if agent == "tunnel-dsh":
        stage = _tgc_home() / "plugins" / "tunnel-dsh"
        base = Path(os.path.expanduser(os.fspath(dest))).resolve() if dest is not None else stage
        bases: list[Path] = [stage]
        if base != stage:
            bases.append(base)
        pairs: list[tuple[str, Path]] = []
        for directory in bases:
            pairs.extend(_plan_files(agent, directory, dest=None))
        origin = "custom" if dest is not None else "global"
        return pairs, base, origin
    base, origin = _dest_for(agent, dest=dest, project=project)
    return _plan_files(agent, base, dest=dest), base, origin


def _install_sources(agent: str, pairs: list[tuple[str, Path]], bin_argv: list[str]) -> list[Path]:
    """Lee los archivos empaquetados y sustituye el placeholder del binario."""
    source_dir = _source_dir(agent)
    rendered: dict[str, str] = {}
    for source_name, _target in pairs:
        source = source_dir / source_name
        if not source.is_file():
            raise PluginError(
                f"Falta {source} en el paquete de telegram-cli; reinstala el paquete.",
                code="source_missing",
            )
        try:
            text = source.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise PluginError(
                f"No se pudo leer {source}: {exc}", code="io"
            ) from exc
        rendered[source_name] = text.replace(PLACEHOLDER, json.dumps(bin_argv))
    for source_name, target in pairs:
        text = rendered[source_name]
        try:
            config.atomic_write_bytes(target, text.encode("utf-8"), mode=0o644)
        except OSError as exc:
            raise PluginError(
                f"No se pudo escribir {target}: {exc}", code="io"
            ) from exc
    return [target for _source, target in pairs]


# ---------------------------------------------------------------------------
# Registro en DeepSeek Harness
# ---------------------------------------------------------------------------
def _find_dsh() -> str | None:
    """Localiza el CLI ``dsh`` del runtime de DSH o del PATH."""
    for env_name in ("TGC_DSH_BIN", "DSH_BIN"):
        raw = os.environ.get(env_name)
        if raw and Path(os.path.expanduser(raw)).is_file():
            return os.path.expanduser(raw)
    candidates: list[Path] = []
    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        candidates.append(
            Path(local_appdata)
            / "Programs"
            / "DeepSeek Harness"
            / "resources"
            / "runtime"
            / "cli"
            / "bin"
            / "dsh.cmd"
        )
    program_files = os.environ.get("ProgramFiles")
    if program_files:
        candidates.append(
            Path(program_files) / "DeepSeek Harness" / "resources" / "runtime" / "cli" / "bin" / "dsh.cmd"
        )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    found = shutil.which("dsh")
    return str(found) if found else None


def _run_register_command(argv: list[str]) -> subprocess.CompletedProcess[str]:
    """Ejecuta ``dsh plugin add`` (con ``cmd.exe`` si el shim es .cmd/.bat)."""
    command = list(argv)
    run_argv = command
    if os.name == "nt" and command and command[0].lower().endswith((".cmd", ".bat")):
        comspec = os.environ.get("COMSPEC") or "cmd.exe"
        run_argv = [comspec, "/d", "/s", "/c", subprocess.list2cmdline(command)]
    return subprocess.run(
        run_argv,
        cwd=str(_home_dir()),
        capture_output=True,
        text=True,
        timeout=REGISTER_TIMEOUT,
        check=False,
        env={**os.environ},
    )


def _dsh_register_command(dest: Path) -> list[str]:
    profile = (os.environ.get(ENV_DSH_PROFILE) or DEFAULT_DSH_PROFILE).strip() or DEFAULT_DSH_PROFILE
    dsh = _find_dsh() or "dsh"
    return [dsh, "plugin", "--profile", profile, "add", str(dest)]


def _register_dsh(dest: Path) -> None:
    """Registra el paquete en el perfil de DSH; falla con instrucciones manuales."""
    command = _dsh_register_command(dest)
    manual = " ".join(_quote_command_part(part) for part in command)
    dsh = _find_dsh()
    if dsh is None:
        raise PluginError(
            "El plugin está copiado, pero no encontré el CLI `dsh` para registrarlo. "
            "Regístralo a mano con el comando indicado en las instrucciones.",
            code="register_failed",
            instructions=[manual, _RELOAD_HINT["tunnel-dsh"]],
        )
    try:
        result = _run_register_command(command)
    except (OSError, subprocess.SubprocessError) as exc:
        raise PluginError(
            f"El plugin está copiado, pero `dsh plugin add` no se pudo ejecutar: {exc}",
            code="register_failed",
            instructions=[manual, _RELOAD_HINT["tunnel-dsh"]],
        ) from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        detail = detail.splitlines()[-1] if detail else f"exit {result.returncode}"
        raise PluginError(
            "El plugin está copiado, pero `dsh plugin add` falló "
            f"({detail}). Regístralo a mano con el comando indicado.",
            code="register_failed",
            instructions=[manual, _RELOAD_HINT["tunnel-dsh"]],
        )


def _quote_command_part(part: str) -> str:
    text = str(part)
    if not text or any(char.isspace() for char in text) or '"' in text:
        return '"' + text.replace('"', '\\"') + '"'
    return text


# ---------------------------------------------------------------------------
# Registro local de instalaciones (~/.tgc/plugins/installs.json)
# ---------------------------------------------------------------------------
def _registry_file() -> Path:
    return _tgc_home() / "plugins" / "installs.json"


def _load_registry() -> list[dict[str, Any]]:
    data = config.read_json(_registry_file(), default=None)
    if not isinstance(data, Mapping):
        return []
    items = data.get("installs")
    if not isinstance(items, list):
        return []
    records: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, Mapping) and str(item.get("agent") or "") in PLUGIN_AGENTS:
            records.append(dict(item))
    return records


def _save_registry(records: list[dict[str, Any]]) -> None:
    try:
        config.atomic_write_json(
            _registry_file(), {"version": 1, "installs": records}, mode=0o600
        )
    except OSError as exc:  # pragma: no cover - disco roto
        raise PluginError(
            f"El plugin quedó instalado, pero no pude actualizar el registro "
            f"{_registry_file()}: {exc}",
            code="io",
        ) from exc


def _record_install(
    *,
    agent: str,
    dest: Path,
    files: list[Path],
    origin: str,
    registered: bool,
    restart_required: bool,
) -> None:
    records = _load_registry()
    entry = {
        "agent": agent,
        "path": str(dest),
        "files": [str(path) for path in files],
        "origin": origin,
        "registered": bool(registered),
        "restart_required": bool(restart_required),
        "version": VERSION,
        "installed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    replaced = False
    for index, record in enumerate(records):
        if (
            str(record.get("agent") or "") == agent
            and str(record.get("path") or "") == str(dest)
        ):
            records[index] = entry
            replaced = True
            break
    if not replaced:
        records.append(entry)
    _save_registry(records)


# ---------------------------------------------------------------------------
# install()
# ---------------------------------------------------------------------------
def install(
    agent: str,
    *,
    dest: str | os.PathLike[str] | None = None,
    project: str | os.PathLike[str] | None = None,
    register: bool = False,
    force: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Instala el plugin ``tunnel-<agente>`` y devuelve un dict estable.

    Ver el contrato en ``docs/INTERFACES.md`` §6b. ``dry_run=True`` no escribe
    nada ni ejecuta ``dsh``; solo calcula destinos e instrucciones.
    """
    canonical = normalize_agent(agent)
    if dest is not None and project is not None:
        raise PluginError(
            "`--dir` y `--project` no se pueden combinar: elige un destino exacto "
            "o una raíz de proyecto.",
            code="conflict",
        )
    if canonical == "tunnel-dsh" and project is not None:
        raise PluginError(
            "El plugin de DeepSeek Harness se registra por paquete global; "
            "`--project` solo aplica a opencode y pi (usa `--dir` si quieres el paquete "
            "en otra ruta).",
            code="unsupported_option",
        )
    if register and canonical != "tunnel-dsh":
        raise PluginError(
            "`--register` solo aplica a DeepSeek Harness: opencode y pi cargan el "
            "plugin automáticamente desde su carpeta.",
            code="register_unsupported",
        )

    pairs, base, origin = _plan_install(canonical, dest=dest, project=project)
    bin_argv, warnings = _tgc_bin()
    targets = [target for _source, target in pairs]
    instructions: list[str] = []
    registered = False
    restart_required = not dry_run

    planned_register: list[str] | None = None
    if canonical == "tunnel-dsh":
        planned_register = _dsh_register_command(base)
        if register:
            if dry_run:
                instructions.append(
                    "Ejecuta el registro: "
                    + " ".join(_quote_command_part(part) for part in planned_register)
                )
            instructions.append(_RELOAD_HINT[canonical])
        else:
            instructions.append(
                "Regístralo en DSH (opcional): "
                + " ".join(_quote_command_part(part) for part in planned_register)
            )
            instructions.append(_RELOAD_HINT[canonical])
    else:
        instructions.append(_RELOAD_HINT[canonical])

    if dry_run:
        return {
            "ok": True,
            "agent": canonical,
            "files": [str(path) for path in targets],
            "registered": False,
            "restart_required": False,
            "warnings": warnings,
            "instructions": instructions,
        }

    existing = [path for path in targets if path.exists()]
    if existing and not force:
        raise PluginError(
            f"El plugin {canonical} ya está instalado en {base}; usa `--force` para "
            "sobrescribirlo (se guardará un backup `.bak`).",
            code="conflict",
        )

    for source_name, target in pairs:
        if target.exists() and force:
            backup = target.with_name(target.name + ".bak")
            try:
                shutil.copy2(target, backup)
            except OSError as exc:
                raise PluginError(
                    f"No se pudo crear el backup {backup}: {exc}", code="io"
                ) from exc

    files = _install_sources(canonical, pairs, bin_argv)

    if register and canonical == "tunnel-dsh":
        _register_dsh(base)
        registered = True

    try:
        _record_install(
            agent=canonical,
            dest=base,
            files=files,
            origin=origin,
            registered=registered,
            restart_required=restart_required,
        )
    except PluginError as exc:
        warnings.append(str(exc))

    return {
        "ok": True,
        "agent": canonical,
        "files": [str(path) for path in files],
        "registered": registered,
        "restart_required": restart_required,
        "warnings": warnings,
        "instructions": instructions,
    }


# ---------------------------------------------------------------------------
# list_installed()
# ---------------------------------------------------------------------------
def _files_for_dest(agent: str, base: Path) -> list[Path]:
    pairs = _plan_files(agent, base, dest=None)
    return [target for _source, target in pairs if target.is_file()]


def _synthetic_record(agent: str) -> dict[str, Any] | None:
    base, origin = _dest_for(agent, dest=None, project=None)
    files = _files_for_dest(agent, base)
    if not files:
        return None
    restart_required = True
    return {
        "agent": agent,
        "path": str(base),
        "files": [str(path) for path in files],
        "origin": origin,
        "registered": False,
        "restart_required": restart_required,
        "version": _version_for(agent, base),
    }


def _version_for(agent: str, base: Path) -> str | None:
    if agent == "tunnel-dsh":
        manifest = config.read_json(base / "package.json", default=None)
        if isinstance(manifest, Mapping) and manifest.get("version"):
            return str(manifest["version"])
    return None


def list_installed() -> list[dict[str, Any]]:
    """Lista instalaciones que siguen en disco (registro + detección global)."""
    items: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for record in _load_registry():
        agent = str(record.get("agent") or "")
        base = Path(str(record.get("path") or ""))
        if agent not in PLUGIN_AGENTS or not str(base):
            continue
        files = [
            Path(str(path))
            for path in (record.get("files") or [])
            if str(path) and Path(str(path)).is_file()
        ]
        if not files and not base.is_dir():
            continue
        if not files:
            files = _files_for_dest(agent, base)
        if not files:
            continue
        seen.add((agent, str(base)))
        items.append(
            {
                "agent": agent,
                "path": str(base),
                "files": [str(path) for path in files],
                "origin": str(record.get("origin") or ""),
                "registered": bool(record.get("registered")),
                "restart_required": bool(record.get("restart_required", True)),
                "version": record.get("version") or _version_for(agent, base),
            }
        )
    for agent in PLUGIN_AGENTS:
        record = _synthetic_record(agent)
        if record is None or (agent, str(record["path"])) in seen:
            continue
        seen.add((agent, str(record["path"])))
        items.append(record)
    items.sort(key=lambda item: (item["agent"], item["path"]))
    return items
