"""Servidor local falso de la Telegram Bot API, solo stdlib.

Se usa en los tests (y en ``scripts/demo_offline.py``) para sustituir
``api.telegram.org`` vía ``TGC_API_BASE``. Implementa las rutas reales:

    POST/GET /bot<token>/<method>
    GET      /file/bot<token>/<file_path>

Con respuestas ``{"ok": true, "result": ...}`` y errores
``{"ok": false, "error_code": N, "description": "..."}``. Es deliberadamente
fiel en lo que el producto usa: long-poll de ``getUpdates`` con offset,
confirmación de updates, multipart con archivos, edición de mensajes, callbacks
y errores inyectables (para probar reintentos y 409).

Control desde tests::

    bot = FakeBot()
    bot.base_url            # "http://127.0.0.1:PORT"
    bot.token
    bot.send_text("Hola")                   # update de mensaje (owner)
    bot.send_text("/start ABC12345", user_id=999)   # update de otro usuario
    bot.click("tgc:rid:0", message_id=123)  # update de callback
    bot.send_document(b"datos", "informe.txt", caption="adjunto")
    msg = bot.wait_sent(lambda m: m["method"] == "sendMessage")
    bot.sent                # lista de envíos inspeccionables (dict + atributos)
    bot.updates             # lista de updates encolados
    bot.inject_error("sendMessage", 409)
    bot.close()

Nada de red externa: escucha en 127.0.0.1:0 (puerto efímero).
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Iterable, Mapping

__all__ = [
    "DEFAULT_TOKEN",
    "MAX_LONGPOLL",
    "FakeBot",
    "UploadedFile",
    "Sent",
]

# Token con forma realista (<digits>:<sufijo>) pero obviamente falso.
DEFAULT_TOKEN = "123456789:AAFakeLocalBotTokenForTests_0123456789"

# Cap del long-poll: los tests no deben esperar 30 s como en Telegram real.
MAX_LONGPOLL = 3.0

# Tope de cuerpo aceptado (protege la memoria del proceso de test).
MAX_BODY = 64 * 1024 * 1024

_OWNER_CHAT = "private"


# ---------------------------------------------------------------------------
# Modelos de inspección
# ---------------------------------------------------------------------------
@dataclass
class UploadedFile:
    """Archivo recibido por multipart en una llamada a la API."""

    field: str
    file_name: str | None
    data: bytes
    mime_type: str | None = None

    @property
    def size(self) -> int:
        return len(self.data)


class Sent(dict):
    """Registro inspeccionable de una llamada que produce un mensaje.

    Es un ``dict`` (acceso ``m["method"]``) y también permite ``m.method``.
    Claves: ``method``, ``params``, ``chat_id``, ``message_id``, ``text``,
    ``markup``, ``file_kind``, ``file_name``, ``file_bytes``, ``caption``,
    ``result``, ``ts``.
    """

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:  # pragma: no cover - ayuda de depuración
            raise AttributeError(name) from exc


# ---------------------------------------------------------------------------
# Parsers de cuerpo HTTP
# ---------------------------------------------------------------------------
def _boundary_from(content_type: str) -> bytes:
    match = re.search(r'boundary="?([^";]+)"?', content_type, re.IGNORECASE)
    if not match:
        raise ValueError("multipart sin boundary")
    return match.group(1).encode("ascii", "strict")


def _disp_param(header: str, key: str) -> str | None:
    # filename*="UTF-8''..." o filename="..." o name=valor
    pattern = re.compile(
        r'(?:^|;)\s*' + re.escape(key) + r'\*?\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^;]+))',
        re.IGNORECASE,
    )
    match = pattern.search(header or "")
    if not match:
        return None
    value = match.group(1) if match.group(1) is not None else (match.group(2) or "").strip()
    if key.endswith("*") or header.lower().count(key + "*") > 0:
        # RFC 5987: charset'lang'percent-encoded
        parts = value.split("'", 2)
        value = parts[2] if len(parts) == 3 else value
        return urllib.parse.unquote(value, encoding="utf-8", errors="replace")
    return value


def parse_multipart(raw: bytes, boundary: bytes) -> tuple[dict[str, str], list[UploadedFile]]:
    """Parsea multipart/form-data sin cargar nada fuera del cuerpo ya leído.

    El cuerpo completo llega acotado por ``Content-Length`` (y ``MAX_BODY``),
    así que la memoria está controlada; el parser es propio para conservar los
    bytes exactos del archivo sin decodificaciones de transferencia.
    """
    delimiter = b"--" + boundary
    params: dict[str, str] = {}
    files: list[UploadedFile] = []
    for chunk in raw.split(delimiter)[1:]:
        if chunk.startswith(b"--"):
            break  # boundary de cierre
        if chunk.startswith(b"\r\n"):
            chunk = chunk[2:]
        elif chunk.startswith(b"\n"):
            chunk = chunk[1:]
        if chunk.endswith(b"\r\n"):
            chunk = chunk[:-2]
        elif chunk.endswith(b"\n"):
            chunk = chunk[:-1]
        head, separator, data = chunk.partition(b"\r\n\r\n")
        if not separator:
            head, separator, data = chunk.partition(b"\n\n")
            if not separator:
                continue
        headers: dict[str, str] = {}
        for line in re.split(rb"\r?\n", head):
            name, sep, value = line.partition(b":")
            if sep:
                headers[name.strip().lower().decode("latin-1", "replace")] = (
                    value.strip().decode("latin-1", "replace")
                )
        disposition = headers.get("content-disposition", "")
        field_name = _disp_param(disposition, "name")
        file_name = _disp_param(disposition, "filename")
        if file_name is not None:
            files.append(
                UploadedFile(
                    field=field_name or "file",
                    file_name=file_name or None,
                    data=data,
                    mime_type=headers.get("content-type"),
                )
            )
        elif field_name:
            params[field_name] = data.decode("utf-8", "replace")
    return params, files


def _flatten_query(query: str) -> dict[str, Any]:
    parsed = urllib.parse.parse_qs(query, keep_blank_values=True)
    return {key: values[0] if len(values) == 1 else values for key, values in parsed.items()}


def _as_int(value: Any, default: int = 0) -> int:
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _as_json(value: Any) -> Any:
    if value is None or value == "":
        return None
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


def _safe_name(name: str | None, fallback: str = "file.bin") -> str:
    if not name:
        return fallback
    cleaned = name.replace("\\", "/").rsplit("/", 1)[-1]
    return cleaned or fallback


# ---------------------------------------------------------------------------
# Errores HTTP internos del fake
# ---------------------------------------------------------------------------
class FakeAPIError(Exception):
    def __init__(self, code: int, description: str, *, parameters: dict | None = None):
        self.code = int(code)
        self.description = description
        self.parameters = parameters or {}
        super().__init__(description)


_DEFAULT_DESCRIPTIONS = {
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden: bot was blocked by the user",
    404: "Not Found",
    409: "Conflict: terminated by other getUpdates request",
    429: "Too Many Requests: retry after 1",
    500: "Internal Server Error",
    502: "Bad Gateway",
}


# ---------------------------------------------------------------------------
# FakeBot: servidor + API de control
# ---------------------------------------------------------------------------
class FakeBot:
    """Bot API falsa en 127.0.0.1 con una API de control síncrona."""

    def __init__(
        self,
        token: str = DEFAULT_TOKEN,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        bot_id: int = 123456789,
        bot_username: str = "tgc_fake_bot",
        bot_name: str = "TGC Fake Bot",
        owner_user_id: int = 424242,
        owner_username: str = "owner_test",
        owner_first_name: str = "Owner",
        longpoll_cap: float = MAX_LONGPOLL,
    ) -> None:
        self.token = token
        self.host = host
        self.bot_id = int(bot_id)
        self.bot_username = bot_username
        self.bot_name = bot_name
        self.owner_user_id = int(owner_user_id)
        self.owner_username = owner_username
        self.owner_first_name = owner_first_name
        self.longpoll_cap = float(longpoll_cap)

        self._cv = threading.Condition()
        self._closed = False

        # Updates encolados (todos) + offset confirmado por el cliente.
        self._updates: list[dict[str, Any]] = []
        self._confirmed_offset = 0
        self._next_update_id = 1

        # Mensajes enviados por el bot (los propios envíos NO son updates).
        self._messages: dict[int, dict[str, Any]] = {}
        self._next_message_id = 1000
        self._last_message_id: int | None = None

        # Envíos/ediciones inspeccionables y llamadas crudas.
        self._sent: list[Sent] = []
        self._calls: list[dict[str, Any]] = []
        self._errors: dict[str, list[dict[str, Any]]] = {}

        # Archivos subidos (sendDocument/Photo/...) y servidos por /file/...
        self._files: dict[str, UploadedFile] = {}
        self._file_paths: dict[str, str] = {}  # file_path -> file_id
        self._commands: list[dict[str, Any]] = []
        self.webhook_url = ""

        self._server = _FakeHTTPServer((host, port), _FakeAPIHandler, self)
        self._thread = threading.Thread(
            target=lambda: self._server.serve_forever(poll_interval=0.02),
            name="fake-bot-api",
            daemon=True,
        )
        self._thread.start()

    # -- ciclo de vida ------------------------------------------------------
    @property
    def base_url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    @property
    def port(self) -> int:
        return int(self._server.server_address[1])

    def close(self) -> None:
        if self._closed:
            return
        with self._cv:
            self._closed = True
            self._cv.notify_all()
        try:
            self._server.shutdown()
        finally:
            self._server.server_close()
        self._thread.join(timeout=5.0)

    def __enter__(self) -> "FakeBot":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- inspección ---------------------------------------------------------
    @property
    def sent(self) -> list[Sent]:
        with self._cv:
            return list(self._sent)

    @property
    def calls(self) -> list[dict[str, Any]]:
        with self._cv:
            return list(self._calls)

    @property
    def methods_called(self) -> list[str]:
        with self._cv:
            return [call["method"] for call in self._calls]

    @property
    def updates(self) -> list[dict[str, Any]]:
        with self._cv:
            return list(self._updates)

    @property
    def pending_updates(self) -> list[dict[str, Any]]:
        with self._cv:
            pending = [u for u in self._updates if u["update_id"] >= self._confirmed_offset]
            return list(pending)

    @property
    def confirmed_offset(self) -> int:
        with self._cv:
            return self._confirmed_offset

    @property
    def last_sent(self) -> Sent | None:
        with self._cv:
            return self._sent[-1] if self._sent else None

    @property
    def commands(self) -> list[dict[str, Any]]:
        with self._cv:
            return list(self._commands)

    @property
    def files(self) -> dict[str, UploadedFile]:
        with self._cv:
            return dict(self._files)

    @property
    def messages(self) -> dict[int, dict[str, Any]]:
        with self._cv:
            return {mid: json.loads(json.dumps(msg)) for mid, msg in self._messages.items()}

    def sent_with(self, method: str | None = None, text: str | None = None) -> list[Sent]:
        """Filtra envíos por método y/o texto contenido."""
        result = []
        for entry in self.sent:
            if method and entry.get("method") != method:
                continue
            if text is not None and text not in (entry.get("text") or ""):
                continue
            result.append(entry)
        return result

    # -- control: updates entrantes ----------------------------------------
    def owner_user(self, user_id: int | None = None, username: str | None = None,
                   first_name: str | None = None) -> dict[str, Any]:
        if user_id is None or user_id == self.owner_user_id:
            return {
                "id": self.owner_user_id,
                "is_bot": False,
                "first_name": first_name or self.owner_first_name,
                "username": username or self.owner_username,
                "language_code": "es",
            }
        return {
            "id": int(user_id),
            "is_bot": False,
            "first_name": first_name or f"User{user_id}",
            "username": username,
            "language_code": "en",
        }

    def _make_chat(self, chat_id: int, user: Mapping[str, Any] | None,
                   chat_type: str = _OWNER_CHAT) -> dict[str, Any]:
        chat: dict[str, Any] = {"id": int(chat_id), "type": chat_type}
        if user:
            chat["first_name"] = user.get("first_name")
            if user.get("username"):
                chat["username"] = user["username"]
        return chat

    def _create_message(
        self,
        *,
        chat_id: int,
        user: Mapping[str, Any] | None,
        text: str | None = None,
        caption: str | None = None,
        chat_type: str = _OWNER_CHAT,
        reply_to: int | None = None,
        reply_markup: dict | None = None,
        media: tuple[str, dict[str, Any]] | None = None,
        message_id: int | None = None,
    ) -> dict[str, Any]:
        with self._cv:
            if message_id is None:
                self._next_message_id += 1
                message_id = self._next_message_id
            message: dict[str, Any] = {
                "message_id": int(message_id),
                "date": int(time.time()),
                "chat": self._make_chat(chat_id, user, chat_type),
            }
            if user is not None:
                message["from"] = dict(user)
            if text is not None:
                message["text"] = text
            if caption is not None:
                message["caption"] = caption
            if reply_markup is not None:
                message["reply_markup"] = reply_markup
            if reply_to is not None:
                original = self._messages.get(int(reply_to))
                message["reply_to_message"] = (
                    json.loads(json.dumps(original))
                    if original
                    else {"message_id": int(reply_to)}
                )
            if media is not None:
                field_name, payload = media
                message[field_name] = payload
            self._messages[int(message_id)] = message
            self._last_message_id = int(message_id)
            return json.loads(json.dumps(message))

    def _enqueue(self, update: Mapping[str, Any]) -> dict[str, Any]:
        with self._cv:
            payload = json.loads(json.dumps(update))
            payload.setdefault("update_id", self._next_update_id)
            self._next_update_id = max(self._next_update_id, int(payload["update_id"]) + 1)
            self._updates.append(payload)
            self._cv.notify_all()
            return dict(payload)

    def send_update(self, update: Mapping[str, Any]) -> dict[str, Any]:
        """Encola un update crudo (para casos especiales)."""
        return self._enqueue(update)

    def send_text(
        self,
        text: str,
        *,
        user_id: int | None = None,
        username: str | None = None,
        first_name: str | None = None,
        chat_id: int | None = None,
        chat_type: str = _OWNER_CHAT,
        reply_to: int | None = None,
        message_id: int | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Encola un mensaje de texto del "usuario" simulado."""
        user = self.owner_user(user_id, username, first_name)
        target_chat = int(chat_id) if chat_id is not None else int(user["id"])
        message = self._create_message(
            chat_id=target_chat,
            user=user,
            text=text,
            chat_type=chat_type,
            reply_to=reply_to,
            message_id=message_id,
        )
        if extra:
            message.update(json.loads(json.dumps(extra)))
        return self._enqueue({"message": message})

    def click(
        self,
        callback_data: str,
        *,
        message_id: int | None = None,
        user_id: int | None = None,
        username: str | None = None,
        chat_id: int | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Encola un ``callback_query`` con el ``callback_data`` dado."""
        user = self.owner_user(user_id, username)
        with self._cv:
            last = self._last_message_id
            target_message_id = int(message_id) if message_id is not None else last
            message = self._messages.get(target_message_id)
            if message is None:
                message = self._create_message(
                    chat_id=int(chat_id) if chat_id is not None else int(user["id"]),
                    user=None,
                    message_id=target_message_id or 0,
                )
            message = json.loads(json.dumps(message))
        callback_query = {
            "id": uuid.uuid4().hex[:24],
            "from": user,
            "message": message,
            "chat_instance": uuid.uuid4().hex[:16],
            "data": callback_data,
        }
        if extra:
            callback_query.update(json.loads(json.dumps(extra)))
        return self._enqueue({"callback_query": callback_query})

    def send_file(
        self,
        data: bytes,
        filename: str | None = None,
        *,
        kind: str = "document",
        caption: str | None = None,
        mime_type: str | None = None,
        user_id: int | None = None,
        chat_id: int | None = None,
        chat_type: str = _OWNER_CHAT,
        reply_to: int | None = None,
        file_id: str | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Encola un mensaje del usuario con un archivo adjunto."""
        if kind not in {"document", "photo", "video", "audio", "voice", "animation"}:
            raise ValueError(f"kind no soportado: {kind}")
        user = self.owner_user(user_id)
        target_chat = int(chat_id) if chat_id is not None else int(user["id"])
        if file_id is None:
            file_id = "file_" + uuid.uuid4().hex[:20]
        name = _safe_name(filename, "archivo.bin")
        uploaded = UploadedFile(
            field=kind,
            file_name=name,
            data=bytes(data),
            mime_type=mime_type or "application/octet-stream",
        )
        with self._cv:
            self._files[file_id] = uploaded
            self._file_paths[f"{kind}s/{file_id}/{name}"] = file_id
        if kind == "photo":
            # Telegram real manda `photo` como lista de tamaños; se imita para
            # que el daemon (que usa la última entrada) lo trate bien.
            payload: Any = [
                {
                    "file_id": file_id,
                    "file_unique_id": "uniq_" + file_id[-10:],
                    "width": 1,
                    "height": 1,
                    "file_size": len(data),
                }
            ]
        else:
            payload = {
                "file_id": file_id,
                "file_unique_id": "uniq_" + file_id[-10:],
                "file_name": name,
                "mime_type": uploaded.mime_type,
                "file_size": len(data),
            }
        message = self._create_message(
            chat_id=target_chat,
            user=user,
            caption=caption,
            chat_type=chat_type,
            reply_to=reply_to,
            media=(kind, payload),
        )
        if extra:
            message.update(json.loads(json.dumps(extra)))
        return self._enqueue({"message": message})

    def send_document(self, data: bytes, filename: str | None = None, **kwargs: Any) -> dict[str, Any]:
        """Azúcar para ``send_file(kind="document")``."""
        return self.send_file(data, filename, kind="document", **kwargs)

    def send_photo(self, data: bytes, filename: str | None = None, **kwargs: Any) -> dict[str, Any]:
        return self.send_file(data, filename, kind="photo", **kwargs)

    # -- control: esperas ---------------------------------------------------
    def wait_for(
        self,
        predicate: Callable[["FakeBot"], bool],
        timeout: float = 10.0,
        *,
        interval: float = 0.02,
        message: str | None = None,
    ) -> "FakeBot":
        """Espera hasta que ``predicate(self)`` sea verdadero (sondeo corto)."""
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            if predicate(self):
                return self
            now = time.monotonic()
            if now >= deadline:
                raise TimeoutError(message or f"wait_for: condición no cumplida en {timeout}s")
            time.sleep(min(interval, deadline - now))

    def wait_sent(
        self,
        predicate: Callable[[Sent], bool] | None = None,
        timeout: float = 5.0,
        *,
        since: int = 0,
    ) -> Sent:
        """Devuelve el primer envío que cumple ``predicate`` dentro del timeout.

        Busca desde ``since`` (índice) en adelante, e incluye envíos anteriores
        para no perder carreras: el daemon puede responder antes de que el test
        empiece a esperar.
        """
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            with self._cv:
                entries = self._sent[since:]
            for entry in entries:
                if predicate is None or predicate(entry):
                    return entry
            now = time.monotonic()
            if now >= deadline:
                recent = [
                    f"{e.get('method')}({e.get('text')!r})" for e in self._sent[-10:]
                ]
                raise TimeoutError(
                    f"wait_sent: sin coincidencia en {timeout}s; últimos envíos: {recent}"
                )
            time.sleep(min(0.02, max(0.0, deadline - now)))

    def wait_confirmed(self, update_id: int, timeout: float = 10.0) -> int:
        """Espera a que el cliente confirme updates hasta ``update_id``."""
        return int(
            self.wait_for(
                lambda bot: bot.confirmed_offset > int(update_id),
                timeout,
                message=f"wait_confirmed: update {update_id} no confirmado en {timeout}s",
            ).confirmed_offset
        )

    # -- control: errores inyectados ---------------------------------------
    def inject_error(
        self,
        method: str,
        code: int = 500,
        *,
        count: int = 1,
        description: str | None = None,
        retry_after: float | None = None,
    ) -> None:
        """Hace que las próximas ``count`` llamadas a ``method`` devuelvan error.

        Para 429 se añade ``parameters.retry_after`` (como Telegram real), lo
        que permite probar los reintentos exponenciales del cliente.
        """
        status = code if 400 <= int(code) <= 599 else 500
        desc = description or _DEFAULT_DESCRIPTIONS.get(status, f"Error {status}")
        spec = {"code": status, "description": desc, "retry_after": retry_after}
        with self._cv:
            self._errors.setdefault(method, []).extend([dict(spec) for _ in range(max(1, count))])

    def clear_errors(self) -> None:
        with self._cv:
            self._errors.clear()

    def clear_sent(self) -> None:
        with self._cv:
            self._sent.clear()

    # -- despacho HTTP (lo llama el handler) -------------------------------
    def _handle_api(
        self,
        method: str,
        params: dict[str, Any],
        files: list[UploadedFile],
    ) -> dict[str, Any]:
        with self._cv:
            self._calls.append(
                {
                    "method": method,
                    "params": json.loads(json.dumps(params, default=str)),
                    "files": [(f.field, f.file_name, f.size) for f in files],
                    "ts": time.time(),
                }
            )
            queue = self._errors.get(method)
            if queue:
                spec = queue.pop(0)
                error: dict[str, Any] = {
                    "ok": False,
                    "error_code": spec["code"],
                    "description": spec["description"],
                }
                if spec.get("retry_after") is not None:
                    error["parameters"] = {"retry_after": spec["retry_after"]}
                raise FakeAPIError(
                    spec["code"], spec["description"], parameters=error.get("parameters", {})
                )
        handler = getattr(self, "_api_" + method, None)
        if handler is None:
            raise FakeAPIError(404, f"Not Found: method {method!r} no implementado")
        try:
            result = handler(params, files)
        except FakeAPIError:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise FakeAPIError(400, f"Bad Request: {exc}") from exc
        return {"ok": True, "result": result}

    def _get_file_bytes(self, file_path: str) -> UploadedFile | None:
        with self._cv:
            file_id = self._file_paths.get(file_path)
            if file_id is None:
                # tolera rutas con prefijo documents/photos/...
                for known_path, known_id in self._file_paths.items():
                    if known_path.endswith("/" + file_path) or file_path.endswith(known_path):
                        file_id = known_id
                        break
            if file_id is None:
                return None
            return self._files.get(file_id)

    # -- métodos de la Bot API ---------------------------------------------
    def _api_getMe(self, params: dict[str, Any], files: list[UploadedFile]) -> dict[str, Any]:
        return {
            "id": self.bot_id,
            "is_bot": True,
            "first_name": self.bot_name,
            "username": self.bot_username,
            "can_join_groups": True,
            "can_read_all_group_messages": False,
            "supports_inline_queries": False,
        }

    def _api_getUpdates(self, params: dict[str, Any], files: list[UploadedFile]) -> list[dict[str, Any]]:
        offset = _as_int(params.get("offset"), 0)
        timeout = min(max(float(_as_int(params.get("timeout"), 0)), 0.0), self.longpoll_cap)
        limit = max(1, _as_int(params.get("limit"), 100))
        allowed = _as_json(params.get("allowed_updates"))
        if isinstance(allowed, str):
            allowed = [item.strip() for item in allowed.split(",") if item.strip()]
        deadline = time.monotonic() + timeout
        with self._cv:
            if offset > 0:
                self._confirmed_offset = max(self._confirmed_offset, offset)
            while True:
                pending = [
                    update
                    for update in self._updates
                    if update["update_id"] >= max(self._confirmed_offset, offset)
                ]
                if allowed:
                    pending = [
                        update
                        for update in pending
                        if any(key in allowed for key in update if key != "update_id")
                    ]
                if pending or timeout <= 0 or self._closed:
                    break
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._cv.wait(min(left, self.longpoll_cap))
            result = [json.loads(json.dumps(update)) for update in pending[:limit]]
            return result

    def _api_sendMessage(self, params: dict[str, Any], files: list[UploadedFile]) -> dict[str, Any]:
        chat_id = params.get("chat_id")
        text = params.get("text")
        if chat_id in (None, "") or text in (None, ""):
            raise FakeAPIError(400, "Bad Request: chat_id and text are required")
        reply_markup = _as_json(params.get("reply_markup"))
        message = self._create_message(
            chat_id=_as_int(chat_id),
            user=None,
            text=str(text),
            reply_to=_as_int(params.get("reply_to_message_id"), 0) or None,
            reply_markup=reply_markup,
        )
        self._record_sent(
            "sendMessage",
            params,
            chat_id=_as_int(chat_id),
            message_id=message["message_id"],
            text=str(text),
            markup=reply_markup,
            result=message,
        )
        return message

    def _api_editMessageText(self, params: dict[str, Any], files: list[UploadedFile]) -> dict[str, Any]:
        message = self._require_message(params)
        text = params.get("text")
        if text is None:
            raise FakeAPIError(400, "Bad Request: text is required")
        reply_markup = _as_json(params.get("reply_markup"))
        with self._cv:
            message["text"] = str(text)
            if reply_markup is not None:
                message["reply_markup"] = reply_markup
            result = json.loads(json.dumps(message))
        self._record_sent(
            "editMessageText",
            params,
            chat_id=result["chat"]["id"],
            message_id=result["message_id"],
            text=str(text),
            markup=reply_markup,
            result=result,
        )
        return result

    def _api_editMessageReplyMarkup(
        self, params: dict[str, Any], files: list[UploadedFile]
    ) -> dict[str, Any]:
        message = self._require_message(params)
        reply_markup = _as_json(params.get("reply_markup"))
        with self._cv:
            if reply_markup is None:
                message.pop("reply_markup", None)
            else:
                message["reply_markup"] = reply_markup
            result = json.loads(json.dumps(message))
        self._record_sent(
            "editMessageReplyMarkup",
            params,
            chat_id=result["chat"]["id"],
            message_id=result["message_id"],
            markup=reply_markup,
            result=result,
        )
        return result

    def _require_message(self, params: dict[str, Any]) -> dict[str, Any]:
        message_id = _as_int(params.get("message_id"), 0)
        with self._cv:
            message = self._messages.get(message_id)
        if message is None:
            raise FakeAPIError(
                400, f"Bad Request: message to edit not found (message_id={message_id})"
            )
        return message

    def _api_deleteMessage(self, params: dict[str, Any], files: list[UploadedFile]) -> bool:
        message_id = _as_int(params.get("message_id"), 0)
        with self._cv:
            existed = self._messages.pop(message_id, None) is not None
        self._record_sent(
            "deleteMessage",
            params,
            chat_id=_as_int(params.get("chat_id"), 0) or None,
            message_id=message_id,
            result={"existed": existed},
        )
        return True

    def _api_answerCallbackQuery(self, params: dict[str, Any], files: list[UploadedFile]) -> bool:
        callback_id = params.get("callback_query_id")
        if not callback_id:
            raise FakeAPIError(400, "Bad Request: callback_query_id is required")
        self._record_sent(
            "answerCallbackQuery",
            params,
            chat_id=None,
            message_id=None,
            text=params.get("text"),
            result=True,
        )
        return True

    def _api_sendChatAction(self, params: dict[str, Any], files: list[UploadedFile]) -> bool:
        if params.get("chat_id") in (None, ""):
            raise FakeAPIError(400, "Bad Request: chat_id is required")
        self._record_sent(
            "sendChatAction",
            params,
            chat_id=_as_int(params.get("chat_id")),
            message_id=None,
            text=params.get("action"),
            result=True,
        )
        return True

    def _api_sendMedia(self, method: str, params: dict[str, Any], files: list[UploadedFile]) -> dict[str, Any]:
        field_name = {
            "sendDocument": "document",
            "sendPhoto": "photo",
            "sendVideo": "video",
            "sendAudio": "audio",
            "sendVoice": "voice",
            "sendAnimation": "animation",
        }[method]
        if not files:
            raise FakeAPIError(400, f"Bad Request: there is no {field_name} in the request")
        uploaded = next((f for f in files if f.field == field_name), files[0])
        chat_id = params.get("chat_id")
        if chat_id in (None, ""):
            raise FakeAPIError(400, "Bad Request: chat_id is required")
        file_id = "file_" + uuid.uuid4().hex[:20]
        unique_id = "uniq_" + uuid.uuid4().hex[:12]
        name = _safe_name(uploaded.file_name, f"{field_name}.bin")
        with self._cv:
            self._files[file_id] = uploaded
            self._file_paths[f"{field_name}s/{file_id}/{name}"] = file_id
        if field_name == "photo":
            payload: Any = [
                {
                    "file_id": file_id,
                    "file_unique_id": unique_id,
                    "width": 1,
                    "height": 1,
                    "file_size": uploaded.size,
                }
            ]
        else:
            payload = {
                "file_id": file_id,
                "file_unique_id": unique_id,
                "file_name": name,
                "mime_type": uploaded.mime_type or "application/octet-stream",
                "file_size": uploaded.size,
            }
        caption = params.get("caption")
        message = self._create_message(
            chat_id=_as_int(chat_id),
            user=None,
            caption=str(caption) if caption is not None else None,
            reply_to=_as_int(params.get("reply_to_message_id"), 0) or None,
            media=(field_name, payload),
        )
        self._record_sent(
            method,
            params,
            chat_id=_as_int(chat_id),
            message_id=message["message_id"],
            text=str(caption) if caption is not None else None,
            caption=str(caption) if caption is not None else None,
            file_kind=field_name,
            file_name=name,
            file_bytes=uploaded.data,
            result=message,
        )
        return message

    def _api_sendDocument(self, params, files):  # noqa: D401 - dispatch por nombre
        return self._api_sendMedia("sendDocument", params, files)

    def _api_sendPhoto(self, params, files):
        return self._api_sendMedia("sendPhoto", params, files)

    def _api_sendVideo(self, params, files):
        return self._api_sendMedia("sendVideo", params, files)

    def _api_sendAudio(self, params, files):
        return self._api_sendMedia("sendAudio", params, files)

    def _api_sendVoice(self, params, files):
        return self._api_sendMedia("sendVoice", params, files)

    def _api_sendAnimation(self, params, files):
        return self._api_sendMedia("sendAnimation", params, files)

    def _api_getFile(self, params: dict[str, Any], files: list[UploadedFile]) -> dict[str, Any]:
        file_id = params.get("file_id")
        with self._cv:
            uploaded = self._files.get(str(file_id)) if file_id else None
            file_path = None
            for known_path, known_id in self._file_paths.items():
                if known_id == file_id:
                    file_path = known_path
                    break
        if uploaded is None or file_path is None:
            raise FakeAPIError(400, f"Bad Request: invalid file_id {file_id!r}")
        return {
            "file_id": file_id,
            "file_unique_id": "uniq_" + str(file_id)[-10:],
            "file_size": uploaded.size,
            "file_path": file_path,
        }

    def _api_setMyCommands(self, params: dict[str, Any], files: list[UploadedFile]) -> bool:
        commands = _as_json(params.get("commands")) or []
        with self._cv:
            self._commands = list(commands)
        return True

    def _api_setWebhook(self, params: dict[str, Any], files: list[UploadedFile]) -> bool:
        with self._cv:
            self.webhook_url = str(params.get("url") or "")
        return True

    def _api_deleteWebhook(self, params: dict[str, Any], files: list[UploadedFile]) -> bool:
        drop = _as_bool(params.get("drop_pending_updates"), False)
        with self._cv:
            self.webhook_url = ""
            if drop:
                # Confirmar todo lo pendiente: equivale a vaciar la cola.
                self._confirmed_offset = self._next_update_id
        return True

    def _api_getWebhookInfo(self, params: dict[str, Any], files: list[UploadedFile]) -> dict[str, Any]:
        with self._cv:
            pending = sum(1 for u in self._updates if u["update_id"] >= self._confirmed_offset)
            return {
                "url": self.webhook_url,
                "has_custom_certificate": False,
                "pending_update_count": pending,
                "max_connections": 40,
            }

    def _api_getMyCommands(self, params: dict[str, Any], files: list[UploadedFile]) -> list[dict[str, Any]]:
        with self._cv:
            return list(self._commands)

    # -- internos -----------------------------------------------------------
    def _record_sent(self, method: str, params: dict[str, Any], **fields: Any) -> Sent:
        entry = Sent(
            method=method,
            params=json.loads(json.dumps(params, default=str)),
            chat_id=fields.pop("chat_id", None),
            message_id=fields.pop("message_id", None),
            text=fields.pop("text", None),
            markup=fields.pop("markup", None),
            file_kind=fields.pop("file_kind", None),
            file_name=fields.pop("file_name", None),
            file_bytes=fields.pop("file_bytes", None),
            caption=fields.pop("caption", None),
            result=fields.pop("result", None),
            ts=time.time(),
        )
        entry.update(fields)
        with self._cv:
            self._sent.append(entry)
            self._cv.notify_all()
        return entry


# ---------------------------------------------------------------------------
# Servidor HTTP
# ---------------------------------------------------------------------------
class _FakeHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler_cls, fake: FakeBot):
        self.fake = fake
        super().__init__(address, handler_cls)


class _FakeAPIHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _FakeHTTPServer

    # Silencio total: los tests no deben ensuciar stdout/stderr.
    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        return

    def log_error(self, fmt: str, *args: Any) -> None:  # noqa: A003
        return

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    # -- despacho -----------------------------------------------------------
    def _dispatch(self, verb: str) -> None:
        fake = self.server.fake
        try:
            parsed = urllib.parse.urlsplit(self.path)
            segments = [urllib.parse.unquote(part) for part in parsed.path.split("/")]
            if len(segments) >= 3 and segments[1].startswith("bot"):
                token = segments[1][3:]
                if token != fake.token:
                    self._send_json(
                        401,
                        {
                            "ok": False,
                            "error_code": 401,
                            "description": "Unauthorized",
                        },
                    )
                    return
                method = segments[2]
                if verb == "GET":
                    params: dict[str, Any] = _flatten_query(parsed.query)
                    files: list[UploadedFile] = []
                else:
                    params, files = self._read_body()
                result = fake._handle_api(method, params, files)
                self._send_json(200, result)
                return
            if len(segments) >= 4 and segments[1] == "file" and segments[2].startswith("bot"):
                token = segments[2][3:]
                if token != fake.token:
                    self._send_json(
                        401, {"ok": False, "error_code": 401, "description": "Unauthorized"}
                    )
                    return
                file_path = "/".join(segments[3:])
                uploaded = fake._get_file_bytes(file_path)
                if uploaded is None:
                    self._send_json(
                        404,
                        {
                            "ok": False,
                            "error_code": 404,
                            "description": "Not Found",
                        },
                    )
                    return
                self._send_bytes(uploaded.data, uploaded.file_name)
                return
            self._send_json(
                404, {"ok": False, "error_code": 404, "description": "Not Found"}
            )
        except FakeAPIError as exc:
            payload: dict[str, Any] = {
                "ok": False,
                "error_code": exc.code,
                "description": exc.description,
            }
            if exc.parameters:
                payload["parameters"] = exc.parameters
            self._send_json(exc.code, payload)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:  # pragma: no cover - bug del propio fake
            try:
                self._send_json(
                    500,
                    {
                        "ok": False,
                        "error_code": 500,
                        "description": f"FakeBot internal error: {type(exc).__name__}: {exc}",
                    },
                )
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _read_body(self) -> tuple[dict[str, Any], list[UploadedFile]]:
        raw_length = self.headers.get("Content-Length")
        length = _as_int(raw_length, 0)
        if length > MAX_BODY:
            raise FakeAPIError(413, "Request Entity Too Large")
        raw = self.rfile.read(length) if length > 0 else b""
        content_type = self.headers.get("Content-Type") or ""
        if content_type.lower().startswith("multipart/form-data"):
            try:
                boundary = _boundary_from(content_type)
            except ValueError as exc:
                raise FakeAPIError(400, f"Bad Request: {exc}") from exc
            params, files = parse_multipart(raw, boundary)
            return params, files
        if not raw:
            return {}, []
        text = raw.decode("utf-8", "replace")
        if "json" in content_type.lower() or text.lstrip().startswith("{"):
            try:
                payload = json.loads(text)
            except ValueError as exc:
                raise FakeAPIError(400, "Bad Request: invalid JSON body") from exc
            if not isinstance(payload, dict):
                raise FakeAPIError(400, "Bad Request: JSON body must be an object")
            return payload, []
        return _flatten_query(text), []

    # -- respuestas ---------------------------------------------------------
    def _send_json(self, status: int, payload: Mapping[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(int(status))
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
        finally:
            self.close_connection = True

    def _send_bytes(self, data: bytes, filename: str | None = None) -> None:
        name = _safe_name(filename, "file.bin")
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header(
                "Content-Disposition", f'attachment; filename="{name}"'
            )
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)
        finally:
            self.close_connection = True
