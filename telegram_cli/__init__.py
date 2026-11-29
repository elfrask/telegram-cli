"""telegram-cli: convierte a un agente en un bot de Telegram.

Punto de entrada publico del paquete. La superficie CLI vive en
``telegram_cli.cli`` y se expone como el ejecutable ``tgc``.
"""

from __future__ import annotations

__all__ = ["__version__", "VERSION"]

from .protocol import VERSION

__version__ = VERSION
