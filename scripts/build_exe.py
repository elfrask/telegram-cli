#!/usr/bin/env python
"""Construye el EXE de Windows de ``tgc`` con PyInstaller (local y CI).

PyInstaller es una dependencia **de build**, nunca del runtime::

    python -m pip install -r packaging/requirements-build.txt
    python scripts/build_exe.py --clean

Ejemplos::

    python scripts/build_exe.py                 # onefile -> dist/tgc.exe
    python scripts/build_exe.py --clean         # limpia build/ y dist/ antes
    python scripts/build_exe.py --onedir        # carpeta dist/tgc/ (+ .zip)
    python scripts/build_exe.py --dry-run       # solo muestra el plan
    python scripts/build_exe.py --name tgc --output-dir dist

Salidas:
* onefile (defecto): ``dist/<name>.exe`` y copia versionada
  ``dist/<name>-<VERSION>-windows-x64.exe`` (sin sufijo de arquitectura en
  plataformas no Windows).
* onedir: ``dist/<name>/<name>.exe`` y ``dist/<name>-<VERSION>-<plataforma>.zip``.

El spec real es ``packaging/tgc.spec``; aqui solo se preparan entorno, version
info de Windows, limpieza y nombres de artefacto.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import platform
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC_FILE = ROOT / "packaging" / "tgc.spec"
LAUNCHER = ROOT / "packaging" / "tgc_launcher.py"
WORK_DIR = ROOT / "build" / "pyinstaller"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from telegram_cli.protocol import VERSION  # noqa: E402  (tras fijar sys.path)

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_VALID_LOG_LEVELS = ("DEBUG", "INFO", "WARN", "ERROR", "FATAL", "CRITICAL")


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------
def _platform_tag() -> str:
    """Sufijo estable de plataforma para el nombre del artefacto."""
    machine = platform.machine().lower()
    arch = {
        "amd64": "x64",
        "x86_64": "x64",
        "arm64": "arm64",
        "aarch64": "arm64",
        "x86": "x86",
        "i386": "x86",
        "i686": "x86",
    }.get(machine, machine or "unknown")
    if sys.platform == "win32":
        return f"windows-{arch}"
    if sys.platform == "darwin":
        return f"macos-{arch}"
    system = platform.system().lower() or sys.platform
    return f"{system}-{arch}"


def _exe_filename(name: str) -> str:
    """Nombre del binario PyInstaller segun la plataforma (sin .exe fuera de Windows)."""
    return f"{name}.exe" if sys.platform == "win32" else name


def _artifact_name(name: str, *, onedir: bool) -> str:
    if onedir:
        suffix = ".zip"
    else:
        suffix = ".exe" if sys.platform == "win32" else ""
    return f"{name}-{VERSION}-{_platform_tag()}{suffix}"


def _version_numbers(version: str) -> tuple[int, int, int, int]:
    """``1.3.0`` -> ``(1, 3, 0, 0)`` para el FixedFileInfo de Windows."""
    numbers: list[int] = []
    for piece in str(version).split(".")[:3]:
        digits = re.match(r"\d+", piece)
        numbers.append(int(digits.group(0)) if digits else 0)
    while len(numbers) < 4:
        numbers.append(0)
    return numbers[0], numbers[1], numbers[2], numbers[3]


def _write_version_info(destination: Path, name: str) -> Path:
    """Escribe la metadata de version de Windows (propiedades del .exe)."""
    version_tuple = _version_numbers(VERSION)
    tuple_text = ", ".join(str(item) for item in version_tuple)
    filename = f"{name}.exe"
    content = f"""VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=({tuple_text}),
    prodvers=({tuple_text}),
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo(
      [
        StringTable(
          u'040904B0',
          [StringStruct(u'CompanyName', u'telegram-cli'),
           StringStruct(u'FileDescription', u'tgc - bot de Telegram para agentes'),
           StringStruct(u'FileVersion', u'{VERSION}'),
           StringStruct(u'InternalName', u'{name}'),
           StringStruct(u'OriginalFilename', u'{filename}'),
           StringStruct(u'ProductName', u'telegram-cli'),
           StringStruct(u'ProductVersion', u'{VERSION}')])
      ]),
    VarFileInfo([VarStruct(u'Translation', [1033, 1200])])
  ]
)
"""
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(content, encoding="utf-8")
    return destination


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _size_mb(path: Path) -> str:
    return f"{path.stat().st_size / (1024 * 1024):.1f} MB"


def _human(path: Path) -> str:
    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def _clean(output_dir: Path, name: str, *, onedir: bool) -> None:
    """Borra solo lo que genera este script en el modo pedido."""
    candidates: list[Path] = []
    if onedir:
        candidates = [output_dir / name, output_dir / _artifact_name(name, onedir=True)]
    else:
        candidates = [
            output_dir / _exe_filename(name),
            output_dir / _artifact_name(name, onedir=False),
        ]
    for candidate in candidates:
        if candidate.is_dir():
            shutil.rmtree(candidate, ignore_errors=True)
            print(f"  limpiado {_human(candidate)}/")
        elif candidate.exists():
            candidate.unlink()
            print(f"  limpiado {_human(candidate)}")
    if WORK_DIR.is_dir():
        shutil.rmtree(WORK_DIR, ignore_errors=True)
        print(f"  limpiado {_human(WORK_DIR)}/")


def _pyinstaller_available() -> bool:
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        return False
    return True


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="build_exe.py",
        description="Construye el EXE de Windows de tgc con PyInstaller (onefile por defecto).",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="borra dist/<name>.exe, la copia versionada, dist/<name>/ y build/pyinstaller antes de construir",
    )
    parser.add_argument(
        "--name",
        default="tgc",
        help="nombre del ejecutable (por defecto: tgc)",
    )
    parser.add_argument(
        "--output-dir",
        default="dist",
        metavar="DIR",
        help="directorio de salida, relativo a la raiz del repo (por defecto: dist)",
    )
    parser.add_argument(
        "--onedir",
        action="store_true",
        help="construir en carpeta (onedir) en vez de un unico .exe (onefile)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="muestra el plan y los artefactos esperados sin ejecutar PyInstaller",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=_VALID_LOG_LEVELS,
        help="nivel de log de PyInstaller (por defecto: INFO)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    name = str(args.name).strip()
    if not _NAME_RE.match(name):
        print(
            f"ERROR: --name {name!r} no es valido; usa letras, numeros, '.', '_' o '-'.",
            file=sys.stderr,
        )
        return 1

    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = ROOT / output_dir
    output_dir = output_dir.resolve()
    onedir = bool(args.onedir)
    exe_path = (
        output_dir / name / _exe_filename(name)
        if onedir
        else output_dir / _exe_filename(name)
    )
    artifact = output_dir / _artifact_name(name, onedir=onedir)

    version_file: Path | None = None
    if sys.platform == "win32":
        version_file = WORK_DIR / "version_info.txt"

    pyi_args = [
        str(SPEC_FILE),
        "--distpath",
        str(output_dir),
        "--workpath",
        str(WORK_DIR),
        "--noconfirm",
        "--log-level",
        str(args.log_level),
    ]
    if args.clean:
        pyi_args.append("--clean")
    display_command = [
        "python",
        "-m",
        "PyInstaller",
        _human(SPEC_FILE),
        "--distpath",
        _human(output_dir),
        "--workpath",
        _human(WORK_DIR),
        "--noconfirm",
        "--log-level",
        str(args.log_level),
        *(["--clean"] if args.clean else []),
    ]

    env = {
        "TGC_PYI_NAME": name,
        "TGC_PYI_ONEFILE": "0" if onedir else "1",
        "TGC_PYI_VERSION": VERSION,
    }
    if version_file is not None:
        env["TGC_PYI_VERSION_FILE"] = str(version_file)

    print(f"[build_exe] version={VERSION} modo={'onedir' if onedir else 'onefile'} python={platform.python_version()}")
    print(f"[build_exe] spec={_human(SPEC_FILE)}")
    print(f"[build_exe] exe={_human(exe_path)}")
    print(f"[build_exe] artefacto={_human(artifact)}")
    print(f"[build_exe] comando: {' '.join(display_command)}")

    if not SPEC_FILE.is_file() or not LAUNCHER.is_file():
        print(
            f"ERROR: faltan {_human(SPEC_FILE)} o {_human(LAUNCHER)}; "
            "el repo esta incompleto.",
            file=sys.stderr,
        )
        return 1

    if args.dry_run:
        print("[build_exe] --dry-run: no se construye nada.")
        if args.clean:
            delete_targets = (
                [output_dir / name, output_dir / _artifact_name(name, onedir=True)]
                if onedir
                else [
                    output_dir / f"{name}.exe",
                    output_dir / _artifact_name(name, onedir=False),
                ]
            )
            for candidate in [*delete_targets, WORK_DIR]:
                print(f"  (limpiaria) {_human(candidate)}")
        if not _pyinstaller_available():
            print(
                "[build_exe] aviso: PyInstaller no esta instalado; "
                "para construir: python -m pip install -r packaging/requirements-build.txt",
                file=sys.stderr,
            )
        if version_file is not None:
            print(f"  (escribiria) {_human(version_file)} con metadata de {name}.exe")
        return 0

    if not _pyinstaller_available():
        print(
            "ERROR: PyInstaller no esta instalado (dependencia de build, no de runtime).\n"
            "       Instalalo con: python -m pip install -r packaging/requirements-build.txt",
            file=sys.stderr,
        )
        return 1

    if args.clean:
        print("[build_exe] limpiando artefactos previos...")
        _clean(output_dir, name, onedir=onedir)

    output_dir.mkdir(parents=True, exist_ok=True)
    if version_file is not None:
        _write_version_info(version_file, name)
        print(f"[build_exe] version info -> {_human(version_file)}")

    os.environ.update(env)
    from PyInstaller.__main__ import run as pyinstaller_run

    try:
        pyinstaller_run(pyi_args)
    except SystemExit as exc:  # PyInstaller usa SystemExit para errores de uso
        code = exc.code if isinstance(exc.code, int) else 1
        if code:
            print(f"ERROR: PyInstaller termino con codigo {code}", file=sys.stderr)
            return code or 1
    except Exception as exc:  # noqa: BLE001 - frontera del build
        print(f"ERROR: fallo el build de PyInstaller: {exc}", file=sys.stderr)
        return 1

    if not exe_path.is_file():
        print(f"ERROR: PyInstaller no genero {_human(exe_path)}", file=sys.stderr)
        return 1

    if onedir:
        # Zip reproducible-ish (sin timestamps del .spec) para subirlo como asset.
        shutil.make_archive(str(artifact.with_suffix("")), "zip", root_dir=str(output_dir), base_dir=name)
        print(f"[build_exe] OK {_human(exe_path)} ({_size_mb(exe_path)})")
        print(f"[build_exe] zip {_human(artifact)} ({_size_mb(artifact)})")
    else:
        if artifact != exe_path:
            shutil.copy2(exe_path, artifact)
        print(f"[build_exe] OK {_human(exe_path)} ({_size_mb(exe_path)})")
        print(f"[build_exe] artefacto versionado {_human(artifact)} ({_size_mb(artifact)})")

    digest = _sha256(artifact)
    sha_file = artifact.with_name(artifact.name + ".sha256")
    sha_file.write_text(f"{digest}  {artifact.name}\n", encoding="ascii")
    print(f"[build_exe] sha256 {artifact.name} {digest}")
    print(f"[build_exe] sha256 file -> {_human(sha_file)}")
    print(f"[build_exe] smoke local: {_human(exe_path)} version --json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
