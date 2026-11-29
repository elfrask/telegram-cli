"""Cliente sincrono (solo stdlib) de la Bot API de Telegram.

Caracteristicas exigidas por el contrato:

* ``base_url`` configurable (``TGC_API_BASE`` / ``link.api_base``) con URL
  ``{base}/bot{token}/{method}``.
* Reintentos exponenciales para ``429`` (respetando ``retry_after``), ``5xx`` y
  errores de red. Los ``4xx`` de negocio **no** se reintentan.
* Subida multipart con **streaming desde disco** y ``Content-Length`` exacto
  (via ``http.client``), para archivos grandes sin cargarlos en memoria.
* Si Telegram rechaza el formato de ``photo``/``video``/``audio``/``voice``/
  ``animation`` se degrada automaticamente a ``document``.
* El token jamas aparece en un mensaje de error o en ``repr``: todo texto que
  puede venir de la red pasa por :func:`crypto.redact`.

No hace I/O al importarse y no usa conexiones persistentes.
"""

from __future__ import annotations

import http.client
import json
import logging
import mimetypes
import os
import socket
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import crypto, errors
from .protocol import (
    API_BASE_DEFAULT,
    EXIT_TELEGRAM,
    MAX_CAPTION_LEN,
)

__all__ = [
    "API_BASE_DEFAULT",
    "TelegramError",
    "TelegramAPI",
]

log = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 35.0
DEFAULT_RETRIES = 3
MAX_BACKOFF = 8.0
_CHUNK_SIZE = 64 * 1024
_MEDIA_METHODS: dict[str, str] = {
    "photo": "sendPhoto",
    "video": "sendVideo",
    "audio": "sendAudio",
    "voice": "sendVoice",
    "animation": "sendAnimation",
    "document": "sendDocument",
}


class TelegramError(errors.TgcError):
    """Error devuelto por la Bot API (o de red al hablar con ella).

    Atributos: ``code`` (int|None), ``description`` (str), ``method`` (str|None)
    y ``retry_after`` (float|None para 429).
    """

    default_exit_code = EXIT_TELEGRAM

    def __init__(
        self,
        description: str = "",
        code: int | None = None,
        *,
        method: str | None = None,
        retry_after: float | None = None,
    ) -> None:
        self.description = crypto.redact(str(description or "")) or ""
        self.code = int(code) if code is not None else None
        self.method = method
        self.retry_after = float(retry_after) if retry_after is not None else None
        super().__init__(self.description or "error de la Bot API", exit_code=EXIT_TELEGRAM)

    # -- clasificacion ------------------------------------------------------
    def is_conflict(self) -> bool:
        """``True`` para el 409 (otro proceso/webhook consumiendo updates)."""
        if self.code == 409:
            return True
        text = (self.description or "").lower()
        return "conflict" in text or "terminated by other" in text

    def is_rate_limited(self) -> bool:
        return self.code == 429 or (
            self.retry_after is not None and self.code is not None and 400 <= self.code < 500
        )

    def is_server_error(self) -> bool:
        return self.code is not None and 500 <= self.code < 600

    def __str__(self) -> str:
        if self.code is None:
            return self.description or "error de la Bot API"
        if self.method:
            return f"{self.description} (HTTP {self.code}, {self.method})"
        return f"{self.description} (HTTP {self.code})"


def _describe_net_error(exc: BaseException) -> str:
    """Mensaje de red sin URL (la URL lleva el token)."""
    reason = getattr(exc, "reason", None) or exc
    text = f"{type(reason).__name__}: {reason}"
    return crypto.redact(text) or "error de red"


def _multipart_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', "%22").replace("\r", " ").replace("\n", " ")


def _field_bytes(name: str, value: Any) -> bytes:
    if isinstance(value, bool):
        rendered = "true" if value else "false"
    elif isinstance(value, (dict, list, tuple)):
        rendered = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    elif value is None:
        rendered = ""
    else:
        rendered = str(value)
    return rendered.encode("utf-8")


class TelegramAPI:
    """Cliente de la Bot API. Una instancia = un bot (un token)."""

    def __init__(
        self,
        token: str,
        *,
        base_url: str = API_BASE_DEFAULT,
        timeout: float = DEFAULT_TIMEOUT,
        retries: int = DEFAULT_RETRIES,
    ) -> None:
        token = str(token or "").strip()
        if not token:
            raise errors.UsageError("el token del bot está vacío")
        self._token = token
        self._base_url = str(base_url or API_BASE_DEFAULT).strip().rstrip("/") or API_BASE_DEFAULT
        self.timeout = max(1.0, float(timeout))
        self.retries = max(0, int(retries))
        parsed = urllib.parse.urlsplit(self._base_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise errors.ConfigError(
                f"base_url inválida para la Bot API: {crypto.redact(self._base_url)}"
            )
        self._parsed_base = parsed

    # -- introspeccion segura ----------------------------------------------
    def __repr__(self) -> str:  # pragma: no cover - trivial
        return f"TelegramAPI(base_url={self._base_url!r}, timeout={self.timeout})"

    @property
    def base_url(self) -> str:
        """URL base sin token (segura para logs/estado)."""
        return self._base_url

    # ------------------------------------------------------------------
    # Construccion de peticiones
    # ------------------------------------------------------------------
    def _method_url(self, method: str) -> str:
        return f"{self._base_url}/bot{self._token}/{method}"

    def _file_method_url(self, file_path: str) -> str:
        clean = str(file_path).lstrip("/")
        return f"{self._base_url}/file/bot{self._token}/{clean}"

    # ------------------------------------------------------------------
    # Transporte HTTP
    # ------------------------------------------------------------------
    def _post_json(
        self,
        method: str,
        payload: Mapping[str, Any],
        *,
        timeout: float,
    ) -> dict[str, Any]:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            self._method_url(method),
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raw = b""
            try:
                raw = exc.read()
            except OSError:  # pragma: no cover
                pass
            self._raise_for_http(method, exc.code, raw)
            raise AssertionError("inalcanzable")  # pragma: no cover
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as exc:
            raise _RetryableNetwork(_describe_net_error(exc)) from exc
        except http.client.HTTPException as exc:
            raise _RetryableNetwork(_describe_net_error(exc)) from exc
        return self._parse_response(method, raw)

    def _post_multipart(
        self,
        method: str,
        fields: Mapping[str, Any],
        file_field: str,
        file_path: Path,
        filename: str,
        *,
        timeout: float,
    ) -> dict[str, Any]:
        try:
            size = os.path.getsize(file_path)
        except OSError as exc:
            raise TelegramError(
                f"no se encontró el archivo a enviar: {file_path} ({exc.strerror})",
                method=method,
            ) from exc
        boundary = f"----tgc{crypto.random_secret(12)}"
        mime = mimetypes.guess_type(str(filename))[0] or "application/octet-stream"
        safe_name = _multipart_escape(filename)
        safe_field = _multipart_escape(file_field)

        text_parts: list[bytes] = []
        for key, value in fields.items():
            value_bytes = _field_bytes(key, value)
            if value is None:
                continue
            text_parts.append(
                (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="{_multipart_escape(str(key))}"\r\n'
                    f"\r\n"
                ).encode("utf-8")
                + value_bytes
                + b"\r\n"
            )
        file_header = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{safe_field}"; filename="{safe_name}"\r\n'
            f"Content-Type: {mime}\r\n"
            f"\r\n"
        ).encode("utf-8")
        tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
        content_length = sum(len(part) for part in text_parts) + len(file_header) + size + len(tail)
        path = f"{self._parsed_base.path.rstrip('/')}/bot{self._token}/{method}"

        connection_class = (
            http.client.HTTPSConnection
            if self._parsed_base.scheme == "https"
            else http.client.HTTPConnection
        )
        connection = connection_class(
            self._parsed_base.hostname,
            self._parsed_base.port,
            timeout=timeout,
        )
        try:
            connection.putrequest("POST", path)
            connection.putheader("Content-Type", f"multipart/form-data; boundary={boundary}")
            connection.putheader("Content-Length", str(content_length))
            connection.putheader("Accept", "application/json")
            connection.endheaders()
            for part in text_parts:
                connection.send(part)
            connection.send(file_header)
            sent = 0
            with open(file_path, "rb") as handle:
                while True:
                    chunk = handle.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    connection.send(chunk)
                    sent += len(chunk)
            if sent != size:
                raise _RetryableNetwork("el archivo cambió de tamaño durante el envío")
            connection.send(tail)
            try:
                response = connection.getresponse()
                raw = response.read()
            except (socket.timeout, TimeoutError, OSError) as exc:
                raise _RetryableNetwork(_describe_net_error(exc)) from exc
            status = response.status
        except (http.client.HTTPException, OSError, socket.timeout, TimeoutError) as exc:
            if isinstance(exc, _RetryableNetwork):
                raise
            raise _RetryableNetwork(_describe_net_error(exc)) from exc
        finally:
            try:
                connection.close()
            except OSError:  # pragma: no cover
                pass
        if status >= 400:
            self._raise_for_http(method, status, raw)
        return self._parse_response(method, raw)

    # ------------------------------------------------------------------
    # Parseo de respuestas / errores
    # ------------------------------------------------------------------
    def _parse_response(self, method: str, raw: bytes) -> dict[str, Any]:
        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError):
            raise TelegramError("respuesta inválida de la Bot API", method=method) from None
        if not isinstance(data, dict):
            raise TelegramError("respuesta inválida de la Bot API", method=method)
        if data.get("ok") is False or ("ok" not in data and "result" not in data):
            code = data.get("error_code")
            description = data.get("description") or "error de la Bot API"
            retry_after = None
            parameters = data.get("parameters")
            if isinstance(parameters, Mapping):
                retry_after = parameters.get("retry_after")
                migrate_to = parameters.get("migrate_to_chat_id")
                if migrate_to:
                    description = f"{description} (chat migrado a {migrate_to})"
            raise TelegramError(
                str(description),
                int(code) if isinstance(code, int) else None,
                method=method,
                retry_after=float(retry_after) if retry_after is not None else None,
            )
        return data

    def _raise_for_http(self, method: str, status: int, raw: bytes) -> None:
        code: int | None = status
        description = f"HTTP {status}"
        retry_after: float | None = None
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError):
            payload = {}
        if isinstance(payload, dict):
            if isinstance(payload.get("error_code"), int):
                code = int(payload["error_code"])
            if payload.get("description"):
                description = str(payload["description"])
            parameters = payload.get("parameters")
            if isinstance(parameters, Mapping) and parameters.get("retry_after") is not None:
                retry_after = float(parameters["retry_after"])
        raise TelegramError(description, code, method=method, retry_after=retry_after)

    @staticmethod
    def _retry_delay(exc: TelegramError, attempt: int) -> float:
        if exc.retry_after is not None:
            return max(0.0, min(float(exc.retry_after), 60.0))
        return min(MAX_BACKOFF, 0.5 * (2 ** attempt))

    @staticmethod
    def _should_retry(exc: TelegramError) -> bool:
        if exc.code is None:
            return False
        return exc.code == 429 or 500 <= exc.code < 600

    def _call(
        self,
        method: str,
        payload: Mapping[str, Any] | None = None,
        *,
        file: tuple[str, str, Path] | None = None,
        timeout: float | None = None,
        retries: int | None = None,
    ) -> Any:
        """Ejecuta ``method`` devolviendo ``result`` con reintentos controlados."""
        payload = dict(payload or {})
        http_timeout = float(timeout if timeout is not None else self.timeout)
        max_retries = self.retries if retries is None else max(0, int(retries))
        attempt = 0
        while True:
            try:
                if file is not None:
                    field_name, filename, file_path = file
                    data = self._post_multipart(
                        method,
                        payload,
                        field_name,
                        Path(file_path),
                        filename,
                        timeout=http_timeout,
                    )
                else:
                    data = self._post_json(method, payload, timeout=http_timeout)
                return data.get("result")
            except _RetryableNetwork as exc:
                if attempt >= max_retries:
                    raise TelegramError(str(exc), method=method) from exc
                delay = min(MAX_BACKOFF, 0.5 * (2 ** attempt))
                log.debug("reintento %s/%s de %s en %.1fs (%s)", attempt + 1, max_retries, method, delay, exc)
                attempt += 1
                if not self._sleep(delay):
                    raise TelegramError(str(exc), method=method) from exc
            except TelegramError as exc:
                if attempt < max_retries and self._should_retry(exc):
                    delay = self._retry_delay(exc, attempt)
                    log.debug(
                        "reintento %s/%s de %s en %.1fs (%s)",
                        attempt + 1,
                        max_retries,
                        method,
                        delay,
                        exc,
                    )
                    attempt += 1
                    if not self._sleep(delay):
                        raise
                    continue
                raise

    @staticmethod
    def _sleep(seconds: float) -> bool:
        if seconds <= 0:
            return True
        time.sleep(min(seconds, 60.0))
        return True

    # ------------------------------------------------------------------
    # Metodos de la Bot API
    # ------------------------------------------------------------------
    def get_me(self) -> dict[str, Any]:
        result = self._call("getMe")
        return result if isinstance(result, dict) else {}

    def get_updates(
        self,
        *,
        offset: int | None = None,
        timeout: int = 30,
        allowed_updates: Sequence[str] = ("message", "callback_query"),
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "timeout": int(timeout),
            "limit": 100,
            "allowed_updates": list(allowed_updates),
        }
        if offset is not None:
            params["offset"] = int(offset)
        http_timeout = max(self.timeout, float(timeout) + 10.0)
        result = self._call("getUpdates", params, timeout=http_timeout)
        if not isinstance(result, list):
            return []
        return [item for item in result if isinstance(item, dict)]

    def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        parse_mode: str | None = None,
        reply_markup: dict | None = None,
        disable_notification: bool = False,
        reply_to_message_id: int | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"chat_id": int(chat_id), "text": str(text)}
        if parse_mode:
            params["parse_mode"] = str(parse_mode)
        if reply_markup is not None:
            params["reply_markup"] = reply_markup
        if disable_notification:
            params["disable_notification"] = True
        if reply_to_message_id is not None:
            params["reply_to_message_id"] = int(reply_to_message_id)
        result = self._call("sendMessage", params)
        if not isinstance(result, dict):
            raise TelegramError("sendMessage no devolvió un mensaje", method="sendMessage")
        return result

    def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        *,
        parse_mode: str | None = None,
        reply_markup: dict | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "chat_id": int(chat_id),
            "message_id": int(message_id),
            "text": str(text),
        }
        if parse_mode:
            params["parse_mode"] = str(parse_mode)
        if reply_markup is not None:
            params["reply_markup"] = reply_markup
        result = self._call("editMessageText", params)
        return result if isinstance(result, dict) else {"ok": True, "message_id": int(message_id)}

    def edit_message_reply_markup(
        self,
        chat_id: int,
        message_id: int,
        *,
        reply_markup: dict | None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "chat_id": int(chat_id),
            "message_id": int(message_id),
            "reply_markup": reply_markup if reply_markup is not None else {"inline_keyboard": []},
        }
        result = self._call("editMessageReplyMarkup", params)
        return result if isinstance(result, dict) else {"ok": True, "message_id": int(message_id)}

    def delete_message(self, chat_id: int, message_id: int) -> bool:
        self._call("deleteMessage", {"chat_id": int(chat_id), "message_id": int(message_id)})
        return True

    def answer_callback_query(
        self,
        callback_query_id: str,
        *,
        text: str | None = None,
        show_alert: bool = False,
    ) -> bool:
        params: dict[str, Any] = {"callback_query_id": str(callback_query_id)}
        if text is not None:
            params["text"] = str(text)[:200]
        if show_alert:
            params["show_alert"] = True
        self._call("answerCallbackQuery", params)
        return True

    def send_chat_action(self, chat_id: int, action: str = "typing") -> bool:
        self._call("sendChatAction", {"chat_id": int(chat_id), "action": str(action)})
        return True

    def send_media(
        self,
        chat_id: int,
        kind: str,
        path: Path,
        *,
        caption: str | None = None,
        parse_mode: str | None = None,
        reply_to_message_id: int | None = None,
        disable_notification: bool = False,
        filename: str | None = None,
    ) -> dict[str, Any]:
        kind_key = str(kind or "").strip().lower()
        if kind_key not in _MEDIA_METHODS:
            raise errors.UsageError(
                f"tipo de archivo no soportado: {kind_key or '?'} "
                "(usá photo, video, audio, voice, animation o document)"
            )
        file_path = Path(path)
        if not file_path.is_file():
            raise TelegramError(f"no se encontró el archivo: {file_path}")
        filename = filename or file_path.name
        fields: dict[str, Any] = {"chat_id": int(chat_id)}
        if caption is not None and str(caption) != "":
            fields["caption"] = str(caption)[:MAX_CAPTION_LEN]
            if parse_mode:
                fields["parse_mode"] = str(parse_mode)
        if reply_to_message_id is not None:
            fields["reply_to_message_id"] = int(reply_to_message_id)
        if disable_notification:
            fields["disable_notification"] = True
        method = _MEDIA_METHODS[kind_key]
        try:
            result = self._call(method, fields, file=(kind_key, filename, file_path))
        except TelegramError as exc:
            if kind_key == "document":
                raise
            if exc.code in (400, 415, 422):
                log.warning(
                    "Telegram rechazó el envío como %s (%s); se reintenta como document",
                    kind_key,
                    exc.description,
                )
                result = self._call(
                    "sendDocument", fields, file=("document", filename, file_path)
                )
            else:
                raise
        if not isinstance(result, dict):
            raise TelegramError(f"{method} no devolvió un mensaje", method=method)
        return result

    def get_file(self, file_id: str) -> dict[str, Any]:
        result = self._call("getFile", {"file_id": str(file_id)})
        if not isinstance(result, dict):
            raise TelegramError("getFile no devolvió información", method="getFile")
        return result

    def download_file(
        self,
        file_id: str,
        dest: Path,
        *,
        max_bytes: int | None = None,
    ) -> Path:
        info = self.get_file(file_id)
        remote_path = info.get("file_path")
        if not isinstance(remote_path, str) or not remote_path:
            raise TelegramError(
                "getFile no devolvió `file_path` (¿el archivo es demasiado grande?)",
                method="getFile",
            )
        destination = Path(dest)
        destination.parent.mkdir(parents=True, exist_ok=True)
        url = self._file_method_url(remote_path)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{destination.name}.", suffix=".part", dir=str(destination.parent)
        )
        tmp_path = Path(tmp_name)
        written = 0
        try:
            request = urllib.request.Request(url, method="GET")
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                with os.fdopen(fd, "wb") as handle:
                    while True:
                        chunk = response.read(_CHUNK_SIZE)
                        if not chunk:
                            break
                        written += len(chunk)
                        if max_bytes is not None and written > int(max_bytes):
                            raise TelegramError(
                                f"el archivo supera el máximo permitido ({max_bytes} bytes)",
                                method="getFile",
                            )
                        handle.write(chunk)
                    handle.flush()
                    os.fsync(handle.fileno())
            os.replace(tmp_path, destination)
            return destination
        except urllib.error.HTTPError as exc:
            raw = b""
            try:
                raw = exc.read()
            except OSError:  # pragma: no cover
                pass
            self._raise_for_http("download", exc.code, raw)
            raise AssertionError("inalcanzable")  # pragma: no cover
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as exc:
            if isinstance(exc, TelegramError):
                raise
            raise TelegramError(
                f"no se pudo descargar el archivo: {_describe_net_error(exc)}",
                method="download",
            ) from exc
        except TelegramError:
            raise
        finally:
            try:
                tmp_path.unlink()
            except OSError:
                pass

    def set_my_commands(self, commands: list[dict]) -> bool:
        clean: list[dict[str, str]] = []
        for item in commands or []:
            if not isinstance(item, Mapping):
                continue
            command = str(item.get("command") or "").strip().lstrip("/")
            description = str(item.get("description") or "").strip()
            if not command or not description:
                continue
            clean.append({"command": command, "description": description})
        self._call("setMyCommands", {"commands": clean})
        return True

    def delete_webhook(self, *, drop_pending_updates: bool = True) -> bool:
        self._call("deleteWebhook", {"drop_pending_updates": bool(drop_pending_updates)})
        return True

    def get_webhook_info(self) -> dict[str, Any]:
        result = self._call("getWebhookInfo")
        return result if isinstance(result, dict) else {}

    # ------------------------------------------------------------------
    # Utilidades de comodidad (no congeladas, usadas por daemon/cli)
    # ------------------------------------------------------------------
    def close(self) -> None:  # pragma: no cover - no hay conexiones persistentes
        """Incluido por simetria; el cliente no mantiene conexiones abiertas."""
        return None


class _RetryableNetwork(Exception):
    """Fallo transitorio de red (se reintenta desde :meth:`TelegramAPI._call`)."""
