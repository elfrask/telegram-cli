#!/usr/bin/env python
"""Sube (o valida) la version de telegram-cli de forma consistente.

Hay dos fuentes de verdad que el pipeline de release exige sincronizadas:

* ``telegram_cli/protocol.py`` -> ``VERSION = "x.y.z"`` (lo usa el runtime,
  ``tgc version --json`` y el daemon).
* ``pyproject.toml`` -> ``[project] version = "x.y.z"`` (metadatos del paquete).

Uso para el flujo de release::

    python scripts/bump_version.py 1.3.1          # escribe ambos
    python scripts/bump_version.py 1.3.1 --dry-run  # muestra el cambio sin escribir
    python scripts/bump_version.py --check        # valida que ya coinciden

Solo acepta semver estricto ``X.Y.Z`` (sin sufijos): los tags ``vX.Y.Z-rc.N``
reutilizan la ``VERSION`` base ``X.Y.Z`` y el sufijo lo lleva solo el tag.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROTOCOL_FILE = ROOT / "telegram_cli" / "protocol.py"
PYPROJECT_FILE = ROOT / "pyproject.toml"

_SEMVER_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
# ``VERSION = "1.2.3"`` (una sola linea, sin depender de espacios).
_PROTOCOL_RE = re.compile(r'^(VERSION\s*=\s*")([^"\r\n]*)(")')
# ``version = "1.2.3"`` dentro de la seccion [project].
_VERSION_LINE_RE = re.compile(r'^(version\s*=\s*")([^"\r\n]*)(")')


class BumpError(Exception):
    """Error de uso o de fichero con mensaje legible (sin traceback)."""


# ---------------------------------------------------------------------------
# Lectura/escritura preservando bytes (finales de linea incluidos)
# ---------------------------------------------------------------------------
def _read_lines(path: Path) -> list[str]:
    if not path.is_file():
        raise BumpError(f"no existe {path}")
    return path.read_bytes().decode("utf-8").splitlines(keepends=True)


def _write_lines(path: Path, lines: list[str]) -> None:
    path.write_bytes("".join(lines).encode("utf-8"))


def _set_value(
    lines: list[str], index: int, new_version: str, pattern: re.Pattern[str]
) -> None:
    match = pattern.match(lines[index])
    if not match:  # pragma: no cover - lo garantiza el buscador
        raise BumpError(f"no pude reescribir la linea {index + 1}")
    lines[index] = lines[index][: match.start(2)] + new_version + lines[index][match.end(2) :]


# ---------------------------------------------------------------------------
# Cada fuente: (fichero, patron, buscador, valor actual)
# ---------------------------------------------------------------------------
def protocol_version() -> str:
    """``VERSION`` actual de ``telegram_cli/protocol.py``."""
    matches = [
        (index, _PROTOCOL_RE.match(line))
        for index, line in enumerate(_read_lines(PROTOCOL_FILE))
        if _PROTOCOL_RE.match(line)
    ]
    if len(matches) != 1:
        raise BumpError(
            f"esperaba exactamente una linea VERSION = \"...\" en {PROTOCOL_FILE} "
            f"y encontre {len(matches)}"
        )
    return matches[0][1].group(2)


def pyproject_version() -> str:
    """``[project] version`` actual de ``pyproject.toml``."""
    lines = _read_lines(PYPROJECT_FILE)
    in_project = False
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped == "[project]":
            in_project = True
            continue
        if in_project and stripped.startswith("["):
            break
        if in_project:
            match = _VERSION_LINE_RE.match(line)
            if match:
                return match.group(2)
    raise BumpError(f"no encontre [project] version = \"...\" en {PYPROJECT_FILE}")


def _find_protocol_line() -> int:
    for index, line in enumerate(_read_lines(PROTOCOL_FILE)):
        if _PROTOCOL_RE.match(line):
            return index
    raise BumpError(f"no encontre VERSION = \"...\" en {PROTOCOL_FILE}")


def _find_pyproject_line() -> int:
    lines = _read_lines(PYPROJECT_FILE)
    in_project = False
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped == "[project]":
            in_project = True
            continue
        if in_project and stripped.startswith("["):
            break
        if in_project and _VERSION_LINE_RE.match(line):
            return index
    raise BumpError(f"no encontre [project] version = \"...\" en {PYPROJECT_FILE}")


def check_versions() -> int:
    """Valida que protocol.py y pyproject.toml ya coinciden."""
    protocol = protocol_version()
    pyproject = pyproject_version()
    print(f"protocol.py VERSION = {protocol!r}")
    print(f"pyproject.toml version = {pyproject!r}")
    if protocol != pyproject:
        print(
            "ERROR: versiones desincronizadas; corre "
            f"`python scripts/bump_version.py {protocol}` (o el valor correcto).",
            file=sys.stderr,
        )
        return 1
    print("OK: versiones sincronizadas.")
    return 0


def bump(new_version: str, *, dry_run: bool) -> int:
    if not _SEMVER_RE.match(new_version):
        raise BumpError(
            f"version invalida {new_version!r}: usa semver estricto X.Y.Z "
            "(p. ej. 1.3.1). Los tags vX.Y.Z-rc.N conservan la VERSION base."
        )
    current_protocol = protocol_version()
    current_pyproject = pyproject_version()
    protocol_line = _find_protocol_line()
    pyproject_line = _find_pyproject_line()

    print(f"protocol.py:     {current_protocol} -> {new_version}")
    print(f"pyproject.toml:  {current_pyproject} -> {new_version}")

    if current_protocol == new_version and current_pyproject == new_version:
        print("OK: ya estaban en esa version; no hay cambios.")
        return 0

    if dry_run:
        print("--dry-run: no se escribio ningun archivo.")
        return 0

    if current_protocol != new_version:
        lines = _read_lines(PROTOCOL_FILE)
        _set_value(lines, protocol_line, new_version, _PROTOCOL_RE)
        _write_lines(PROTOCOL_FILE, lines)
    if current_pyproject != new_version:
        lines = _read_lines(PYPROJECT_FILE)
        _set_value(lines, pyproject_line, new_version, _VERSION_LINE_RE)
        _write_lines(PYPROJECT_FILE, lines)

    # Verificacion de cierre: releer ambos ficheros.
    if protocol_version() != new_version or pyproject_version() != new_version:
        raise BumpError("la verificacion posterior fallo; revisa los archivos a mano")
    print(f"OK: VERSION/pyproject actualizados a {new_version}.")
    print(f"Siguiente paso: commit, tag v{new_version} y push del tag (dispara release.yml).")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bump_version.py",
        description="Actualiza telegram_cli/protocol.py VERSION y pyproject.toml version.",
    )
    parser.add_argument(
        "version",
        nargs="?",
        metavar="X.Y.Z",
        help="nueva version semver estricta (p. ej. 1.3.1)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="muestra los cambios sin escribir archivos",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="solo valida que protocol.py y pyproject.toml coinciden (exit 1 si no)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.check:
            if args.version:
                parser.error("--check no acepta una version posicional")
            return check_versions()
        if not args.version:
            parser.error("falta VERSION (X.Y.Z); o usa --check")
        return bump(str(args.version), dry_run=bool(args.dry_run))
    except BumpError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
