"""Jerarquia comun de errores de ``telegram-cli``.

Todas las excepciones de dominio heredan de :class:`TgcError`, que transporta
``message`` (texto ya presentable al usuario) y ``exit_code`` (uno de los
``protocol.EXIT_*``). Asi la capa CLI puede mapear cualquier fallo a un codigo
de salida estable sin conocer el detalle de cada modulo.

Este modulo es deliberadamente ligero: solo importa constantes de
``protocol`` (a su vez stdlib pura). No importa ``api``, ``daemon`` ni
cualquier otro modulo del backend para evitar ciclos.
"""

from __future__ import annotations

from typing import Any

from .protocol import (
    EXIT_DAEMON,
    EXIT_DENIED,
    EXIT_ERROR,
    EXIT_NOT_LINKED,
    EXIT_TIMEOUT,
    EXIT_USAGE,
)

__all__ = [
    "TgcError",
    "UsageError",
    "ConfigError",
    "LinkRequired",
    "DaemonError",
    "SecurityError",
    "AskTimeout",
]


class TgcError(Exception):
    """Error base del producto.

    Parametros
    ----------
    message:
        Texto apto para mostrar al usuario final (en espanol por defecto).
        Nunca debe contener secretos: quien construya el error es responsable
        de pasar el texto por ``crypto.redact`` si puede llevar un token.
    exit_code:
        Codigo de salida ``protocol.EXIT_*``. Si se omite se usa el de la
        subclase (``EXIT_ERROR`` en la base).
    hint:
        Sugerencia opcional de como resolver el problema (sin secretos).
    """

    default_exit_code: int = EXIT_ERROR

    def __init__(
        self,
        message: str = "",
        *,
        exit_code: int | None = None,
        hint: str | None = None,
    ) -> None:
        self.message = "" if message is None else str(message)
        self.exit_code = int(
            self.default_exit_code if exit_code is None else exit_code
        )
        self.hint = hint
        super().__init__(self.message)

    def __str__(self) -> str:  # pragma: no cover - trivial
        return self.message

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return f"{type(self).__name__}({self.message!r}, exit_code={self.exit_code})"

    def to_dict(self) -> dict[str, Any]:
        """Representacion JSON-friendly (usada por la capa CLI)."""
        data: dict[str, Any] = {"message": self.message, "exit_code": self.exit_code}
        if self.hint:
            data["hint"] = self.hint
        return data


class UsageError(TgcError):
    """Argumentos invalidos o uso incorrecto del CLI."""

    default_exit_code = EXIT_USAGE


class ConfigError(TgcError):
    """Configuracion local invalida, corrupta o bloqueada por otro proceso."""

    default_exit_code = EXIT_ERROR


class LinkRequired(TgcError):
    """No hay un bot vinculado (o el token guardado no se puede usar)."""

    default_exit_code = EXIT_NOT_LINKED

    def __init__(
        self,
        message: str = "",
        *,
        exit_code: int | None = None,
        hint: str | None = None,
    ) -> None:
        if not message:
            message = "no hay ningún bot vinculado todavía"
        if hint is None:
            hint = "ejecutá `tgc link` para vincular un bot con su token"
        super().__init__(message, exit_code=exit_code, hint=hint)


class DaemonError(TgcError):
    """El daemon no esta disponible o el IPC fallo."""

    default_exit_code = EXIT_DAEMON


class SecurityError(TgcError):
    """Un usuario/chat no autorizado intento interactuar con el bot."""

    default_exit_code = EXIT_DENIED


class AskTimeout(TgcError):
    """Una pregunta/menu/formulario no recibio respuesta a tiempo.

    El nombre evita ensombrecer el ``TimeoutError`` de la stdlib.
    """

    default_exit_code = EXIT_TIMEOUT

    def __init__(
        self,
        message: str = "",
        *,
        exit_code: int | None = None,
        hint: str | None = None,
    ) -> None:
        if not message:
            message = "no se recibió respuesta a tiempo"
        super().__init__(message, exit_code=exit_code, hint=hint)
