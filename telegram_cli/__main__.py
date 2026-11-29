"""Entrada ``python -m telegram_cli``: delega en la CLI ``tgc``."""

from __future__ import annotations

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
