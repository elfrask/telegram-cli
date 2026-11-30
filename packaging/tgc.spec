# -*- mode: python ; coding: utf-8 -*-
"""Spec de PyInstaller para el EXE de Windows de ``tgc``.

Lo usan ``scripts/build_exe.py`` (local y CI) y se puede invocar a mano::

    pip install pyinstaller
    python -m PyInstaller packaging/tgc.spec --distpath dist --workpath build/pyinstaller

PyInstaller prohibe ``--name``/``--onefile``/``--add-data`` cuando se pasa un
``.spec``, asi que el script de build parametriza este spec con variables de
entorno:

* ``TGC_PYI_NAME``         nombre del ejecutable/COLLECT (default ``tgc``).
* ``TGC_PYI_ONEFILE``      ``1`` (default) = un solo .exe; ``0`` = onedir.
* ``TGC_PYI_VERSION``      version solo para logs del build.
* ``TGC_PYI_VERSION_FILE`` ruta al version-info de Windows (metadata opcional).

Que se empaqueta:
* Todo ``telegram_cli`` por ``collect_submodules``: el CLI importa los modulos
  de forma perezosa con ``importlib`` (para no pagar imports en ``--help``),
  asi que el analisis estatico de PyInstaller no los ve por si solo.
* Datos: ``skill/SKILL.md`` y ``plugins/**`` (``collect_data_files``), que el
  runtime busca junto al paquete.
* Dependencias opcionales (cryptography/Pillow/PyYAML/rich): si estan
  instaladas al construir, PyInstaller las incluye; si no, el EXE degrada con
  los mismos avisos que la version Python.
"""

import os
import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

# SPECPATH lo define PyInstaller: es el directorio de este .spec (packaging/).
ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 - inyectado por PyInstaller
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

NAME = re.sub(r"[^A-Za-z0-9_.-]", "_", os.environ.get("TGC_PYI_NAME", "tgc").strip() or "tgc")
ONEFILE = os.environ.get("TGC_PYI_ONEFILE", "1").strip().lower() not in {"0", "false", "no"}
VERSION = os.environ.get("TGC_PYI_VERSION", "").strip()
VERSION_FILE = os.environ.get("TGC_PYI_VERSION_FILE", "").strip() or None
LAUNCHER = ROOT / "packaging" / "tgc_launcher.py"

# Modulos perezosos + datos empaquetados que el runtime resuelve por ruta.
hiddenimports = sorted(set(collect_submodules("telegram_cli")))
datas = collect_data_files("telegram_cli")

print(
    f"[tgc.spec] name={NAME} onefile={ONEFILE} version={VERSION or '?'} "
    f"hiddenimports={len(hiddenimports)} datas={len(datas)}"
)

a = Analysis(
    [str(LAUNCHER)],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # numpy solo lo importan Pillow/numpy de forma opcional (p. ej. fromarray);
    # tgc no lo usa y arrastra ~26 MB de OpenBLAS. charset_normalizer llega por
    # numpy.f2py. El resto son stdlib/dev que el EXE no necesita.
    excludes=["numpy", "charset_normalizer", "tkinter", "unittest", "pydoc", "doctest", "pytest", "_pytest"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

if ONEFILE:
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        [],
        name=NAME,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        upx_exclude=[],
        runtime_tmpdir=None,
        console=True,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
        version=VERSION_FILE,
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name=NAME,
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=True,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=None,
        entitlements_file=None,
        version=VERSION_FILE,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=False,
        upx_exclude=[],
        name=NAME,
    )
