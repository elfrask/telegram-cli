"""Lanzador del EXE congelado de ``tgc`` (entry point de PyInstaller).

PyInstaller empaqueta este archivo como script principal. A proposito **no**
se usa ``telegram_cli/__main__.py`` como script: PyInstaller lo ejecutaria como
``__main__`` sin paquete padre y su import relativo (``from .cli import main``)
fallaria. Un launcher externo con import absoluto evita ese problema y ademas
deja claro que el EXE solo es ``tgc`` con otra distribucion.
"""

from __future__ import annotations

from telegram_cli.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
