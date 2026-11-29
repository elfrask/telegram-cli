"""Proceso unico que posee el polling y todas las operaciones de Telegram.

Responsabilidades:

* ``getUpdates`` en long-poll con offset persistido (``state.json``),
  ``allowed_updates=["message","callback_query"]`` y manejo claro del ``409``.
* Seguridad: solo el owner (o ``security.allowed_user_ids``) puede interactuar;
  los grupos se rechazan salvo ``security.allow_groups``. Todo update aceptado o
  rechazado se audita en ``history.jsonl`` (redactado).
* Preguntas nativas (``ask``) con inline keyboard ``tgc:<rid>:<idx>``, soporte
  de texto libre por reply / unica pregunta pendiente, ``multi`` + boton
  ``Listo``, timeout, cancelacion, y cola persistida para ``ask_start`` /
  ``ask_result`` (``tgc wait``).
* Callbacks de rids ajenos (menus/formularios) se reenvian a las conexiones
  suscritas y siempre se responde ``answerCallbackQuery``.
* Cola de envio con worker (textos largos partidos, captions truncadas), inbox
  de archivos descargados, comandos ``/start`` ``/help`` ``/status`` ``/cancel``,
  cierre ordenado por SIGINT/SIGTERM y lock de instancia unica.

Los textos de usuario estan en espanol (o ingles con ``settings.ui.locale``).
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import queue
import signal
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from . import api as api_module
from . import config, crypto, errors, history, transport
from .api import TelegramAPI
from .protocol import (
    API_BASE_DEFAULT,
    CALLBACK_PREFIX,
    DEFAULT_ASK_TIMEOUT,
    ENV_API_BASE,
    ENV_DAEMON_PORT,
    EXIT_DAEMON,
    EXIT_ERROR,
    EXIT_NOT_LINKED,
    EXIT_OK,
    EXIT_TELEGRAM,
    EXIT_TIMEOUT,
    EXIT_USAGE,
    MAX_CAPTION_LEN,
    MAX_MESSAGE_LEN,
    QUEUE_MAX,
    VERSION,
    AskOption,
    AskResult,
    CallbackEvent,
    DaemonStatus,
    Evt,
    HistoryRecord,
    InboundFile,
    InboundMessage,
    LinkInfo,
    Op,
    Settings,
    from_dict,
    new_rid,
    now,
    to_dict,
)

__all__ = ["Daemon", "run_daemon"]

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Textos de usuario
# ---------------------------------------------------------------------------
_TEXTS: dict[str, dict[str, str]] = {
    "es": {
        "start": (
            "✅ *telegram-cli* está conectado.\n\n"
            "Ya podés recibir mensajes, preguntas, menús y archivos de tu agente.\n"
            "Usá /help para ver los comandos disponibles."
        ),
        "help": (
            "🤖 *Comandos disponibles*\n\n"
            "/start — comprobar la conexión\n"
            "/help — esta ayuda\n"
            "/status — estado del daemon\n"
            "/cancel — cancelar las preguntas pendientes\n\n"
            "Todo lo demás lo maneja tu agente por la terminal."
        ),
        "status": (
            "📊 *Estado*\n\nBot: @{bot}\nDueño: {owner}\n"
            "Preguntas pendientes: {pending}\nUptime: {uptime}"
        ),
        "cancelled": "✖ Preguntas canceladas: {count}.",
        "no_pending": "No hay preguntas pendientes.",
        "unknown": "Comando no reconocido. Probá /help.",
        "not_authorized": "No autorizado",
        "choose": "Elegido: {label}",
        "selected": "Seleccionada: {label}",
        "deselected": "Quitada: {label}",
        "listo_hint": "Elegí al menos una opción y luego tocá «Listo».",
        "already_answered": "Ya respondida",
        "invalid_option": "Opción inválida",
        "ask_timeout_note": "⌛ Sin respuesta (timeout).",
        "ask_cancelled_note": "✖ Pregunta cancelada.",
        "ask_answered_note": "✅ {label}",
        "ask_answered_text_note": "✅ Respuesta recibida.",
    },
    "en": {
        "start": (
            "✅ *telegram-cli* is connected.\n\n"
            "You can now receive messages, questions, menus and files from your agent.\n"
            "Use /help to see the available commands."
        ),
        "help": (
            "🤖 *Available commands*\n\n"
            "/start — check the connection\n"
            "/help — this help\n"
            "/status — daemon status\n"
            "/cancel — cancel pending questions\n\n"
            "Everything else is driven by your agent from the terminal."
        ),
        "status": (
            "📊 *Status*\n\nBot: @{bot}\nOwner: {owner}\n"
            "Pending questions: {pending}\nUptime: {uptime}"
        ),
        "cancelled": "✖ Questions cancelled: {count}.",
        "no_pending": "There are no pending questions.",
        "unknown": "Unknown command. Try /help.",
        "not_authorized": "Not authorized",
        "choose": "Chosen: {label}",
        "selected": "Selected: {label}",
        "deselected": "Removed: {label}",
        "listo_hint": "Pick one or more options and then tap «Listo».",
        "already_answered": "Already answered",
        "invalid_option": "Invalid option",
        "ask_timeout_note": "⌛ No answer (timeout).",
        "ask_cancelled_note": "✖ Question cancelled.",
        "ask_answered_note": "✅ {label}",
        "ask_answered_text_note": "✅ Answer received.",
    },
}


def _t(locale: str | None, key: str, **fields: Any) -> str:
    """Texto localizado del daemon (es por defecto)."""
    table = _TEXTS.get("en" if str(locale or "").lower().startswith("en") else "es")
    template = table.get(key, _TEXTS["es"].get(key, key))
    try:
        return template.format(**fields) if fields else template
    except (KeyError, IndexError):  # pragma: no cover - plantilla rota
        return template


# ---------------------------------------------------------------------------
# Helpers de formato perezosos (``formats`` lo escribe otro companero)
# ---------------------------------------------------------------------------
_formats_module: Any = None
_formats_checked = False


def _formats() -> Any:
    global _formats_module, _formats_checked
    if _formats_checked:
        return _formats_module
    _formats_checked = True
    try:
        from . import formats as module

        _formats_module = module
    except Exception:  # pragma: no cover - el modulo aun no existe
        _formats_module = None
    return _formats_module


_EXTENSION_KINDS: dict[str, str] = {
    ".jpg": "photo",
    ".jpeg": "photo",
    ".png": "photo",
    ".webp": "photo",
    ".gif": "animation",
    ".mp4": "video",
    ".mov": "video",
    ".mkv": "video",
    ".mp3": "audio",
    ".m4a": "audio",
    ".ogg": "voice",
    ".oga": "voice",
    ".opus": "voice",
}


def _detect_kind(path: Path) -> str:
    module = _formats()
    if module is not None:
        try:
            return str(module.detect_media_kind(path))
        except Exception:
            pass
    return _EXTENSION_KINDS.get(Path(path).suffix.lower(), "document")


def _split_text(text: str, limit: int = MAX_MESSAGE_LEN) -> list[str]:
    module = _formats()
    if module is not None:
        try:
            chunks = module.split_message(text, limit)
            if chunks:
                return [str(chunk) for chunk in chunks]
        except Exception:
            pass
    # Fallback simple: corta por lineas y, si no alcanza, por caracteres.
    limit = max(1, int(limit))
    chunks: list[str] = []
    current = ""
    for line in str(text).splitlines(keepends=True):
        if len(current) + len(line) > limit and current:
            chunks.append(current)
            current = ""
        while len(line) > limit:
            chunks.append(line[:limit])
            line = line[limit:]
        current += line
    if current:
        chunks.append(current)
    return chunks or [""]


def _split_caption(caption: str) -> str:
    module = _formats()
    if module is not None:
        try:
            return str(module.split_caption(str(caption)))
        except Exception:
            pass
    return str(caption)[:MAX_CAPTION_LEN]


def _safe_filename(name: str) -> str:
    module = _formats()
    if module is not None:
        try:
            candidate = str(module.safe_filename(str(name)))
            if candidate:
                return candidate
        except Exception:
            pass
    sanitized = "".join(
        char if char.isalnum() or char in "._- " else "_" for char in str(name or "")
    ).strip(" .")
    sanitized = sanitized.replace(" ", "_")[:120]
    return sanitized or "archivo"


def _parse_callback(data: Any) -> tuple[str, int | None, str] | None:
    """Parsea ``tgc:<rid>:<idx>`` (o ``tgc:<rid>:done``); ``None`` si no es nuestro."""
    if not isinstance(data, str):
        return None
    parts = data.split(":")
    if len(parts) < 3 or parts[0] != CALLBACK_PREFIX:
        return None
    request_id = parts[1].strip()
    action = parts[2].strip()
    if not request_id:
        return None
    index = int(action) if action.isdigit() else None
    return request_id, index, action


def _ask_event_name(status: str) -> str:
    return {
        "answered": Evt.ANSWER,
        "timeout": Evt.TIMEOUT,
        "cancelled": Evt.CANCELLED,
    }.get(str(status), Evt.ANSWER)


def _result_events(result: AskResult) -> list[dict[str, Any]]:
    data = to_dict(result)
    return [
        {"event": _ask_event_name(result.status), "data": data},
        {"event": Evt.DONE, "data": data},
    ]


# ---------------------------------------------------------------------------
# Estructuras internas
# ---------------------------------------------------------------------------
@dataclass
class _PendingAsk:
    """Pregunta en vuelo (no persistida tal cual; ver ``state["asks"]``)."""

    request_id: str
    kind: str
    chat_id: int
    text: str
    options: list[AskOption] = field(default_factory=list)
    allow_free_text: bool = False
    multi: bool = False
    timeout: float = DEFAULT_ASK_TIMEOUT
    created_at: float = 0.0
    deadline: float = 0.0
    started_at: float = 0.0
    header: str | None = None
    parse_mode: str | None = None
    body: str = ""
    message_id: int | None = None
    values: list[str] = field(default_factory=list)
    event: threading.Event = field(default_factory=threading.Event)
    result: AskResult | None = None
    done: bool = False
    start_only: bool = False


@dataclass
class _SendJob:
    """Unidad de trabajo de la cola de envio."""

    params: dict[str, Any]
    done: threading.Event = field(default_factory=threading.Event)
    result: dict[str, Any] | None = None
    error: BaseException | None = None


class _RedactFilter(logging.Filter):
    """Redacta tokens/codigos de todos los mensajes del log del daemon."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            redacted = crypto.redact(record.getMessage())
        except Exception:  # pragma: no cover - getMessage con args raros
            return True
        if redacted is not None:
            record.msg = redacted
            record.args = ()
        return True


# ---------------------------------------------------------------------------
# Daemon
# ---------------------------------------------------------------------------
class Daemon:
    """Daemon local: polling de Telegram + IPC para los comandos ``tgc``."""

    def __init__(
        self,
        paths: config.Paths,
        *,
        settings: Settings | None = None,
        link: LinkInfo | None = None,
        api: TelegramAPI | None = None,
    ) -> None:
        self.paths = paths
        self.settings = settings if settings is not None else config.load_settings(paths)
        self.link = link if link is not None else config.load_link(paths)
        self._api = api
        self._api_lock = threading.RLock()

        self._started_at = now()
        self._started = False
        self._cleanup_done = False
        self._stop = threading.Event()
        self._exit_code = EXIT_OK
        self._last_error: str | None = None

        self._state = config.load_state(paths)
        self._state_lock = threading.RLock()
        self._poll_offset = int(self._state.get("update_offset") or 0)
        self._last_update_at = self._state.get("last_update_at")

        self._asks_lock = threading.RLock()
        self._asks: dict[str, _PendingAsk] = {}
        self._results: dict[str, dict[str, Any]] = {}

        self._send_queue: queue.Queue[_SendJob | None] = queue.Queue(maxsize=QUEUE_MAX)
        self._history = history.History(paths)
        self._lock: Any = None
        self.server: transport.IPCServer | None = None
        self._daemon_info: transport.DaemonInfo | None = None
        self._threads: list[threading.Thread] = []
        self._ops: dict[str, Any] = {
            Op.PING: self._op_ping,
            Op.STATUS: self._op_status,
            Op.SEND: self._op_send,
            Op.EDIT: self._op_edit,
            Op.DELETE: self._op_delete,
            Op.ANSWER_CALLBACK: self._op_answer_callback,
            Op.TYPING: self._op_typing,
            Op.ASK: self._op_ask,
            Op.ASK_START: self._op_ask_start,
            Op.ASK_RESULT: self._op_ask_result,
            Op.CANCEL: self._op_cancel,
            Op.PENDING: self._op_pending,
            Op.SUBSCRIBE: self._op_subscribe,
            Op.INBOX_LIST: self._op_inbox_list,
            Op.INBOX_GET: self._op_inbox_get,
            Op.HISTORY: self._op_history,
            Op.SET_COMMANDS: self._op_set_commands,
            Op.SHUTDOWN: self._op_shutdown,
        }

    # ------------------------------------------------------------------
    # Propiedades
    # ------------------------------------------------------------------
    @property
    def api(self) -> TelegramAPI:
        """Cliente Bot API (creado al primer uso; el token nunca se loguea)."""
        if self._api is not None:
            return self._api
        with self._api_lock:
            if self._api is not None:
                return self._api
            if not self.link.is_linked or not self.link.token_enc:
                raise errors.LinkRequired()
            try:
                token = crypto.decrypt_secret(self.paths, self.link.token_enc)
            except crypto.CryptoError as exc:
                raise errors.LinkRequired(
                    "no se pudo descifrar el token guardado; volvé a vincular el bot",
                    hint="`tgc link --force`",
                ) from exc
            base = self.link.api_base or os.environ.get(ENV_API_BASE) or API_BASE_DEFAULT
            self._api = TelegramAPI(
                token,
                base_url=base,
                timeout=self.settings.actions.request_timeout,
                retries=self.settings.actions.send_retries,
            )
            return self._api

    @property
    def owner(self) -> Any:
        return self.link.owner

    # ------------------------------------------------------------------
    # Ciclo de vida
    # ------------------------------------------------------------------
    def start(self) -> None:
        """Hace bind del IPC, publica ``daemon.json`` y lanza los hilos."""
        if self._started:
            return
        self.paths.ensure()
        if not self.link.is_linked:
            raise errors.LinkRequired()
        _ = self.api  # valida que el token guardado se puede descifrar
        try:
            self._lock = config.file_lock(self.paths)
            self._lock.__enter__()
        except errors.ConfigError as exc:
            raise errors.DaemonError(
                "ya hay otro daemon corriendo para este home",
                hint=str(exc),
            ) from exc
        try:
            secret = crypto.random_secret(32)
            server = transport.IPCServer(
                self._handle,
                secret,
                host="127.0.0.1",
                port=_daemon_port(),
            )
            server.start()
            self.server = server
            info = transport.DaemonInfo(
                pid=os.getpid(),
                host="127.0.0.1",
                port=server.port,
                secret=secret,
                started_at=self._started_at,
                version=VERSION,
            )
            self._daemon_info = info
            transport.write_daemon_info(self.paths, info)
            self._refresh_identity()
            self._prepare_webhook()
            self._load_ask_state()
            self._start_threads()
            self._started = True
            log.info(
                "daemon listo: pid=%s puerto=%s bot=@%s home=%s",
                os.getpid(),
                info.port,
                self.link.bot_username or "?",
                self.paths.root,
            )
        except BaseException:
            self._cleanup()
            raise

    def run_forever(self) -> int:
        """Bloquea hasta shutdown/senal; devuelve el exit code."""
        if not self._started:
            self.start()
        assert self.server is not None
        previous_handlers: dict[int, Any] = {}

        def _on_signal(signum: int, frame: Any) -> None:  # noqa: ARG001
            log.info("senal %s recibida: cerrando daemon", signum)
            self.request_shutdown()

        for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
            signal_number = getattr(signal, name, None)
            if signal_number is None:
                continue
            try:
                previous_handlers[int(signal_number)] = signal.signal(signal_number, _on_signal)
            except (ValueError, OSError, RuntimeError):  # pragma: no cover - no main thread
                pass
        accept_thread = threading.Thread(
            target=self._serve_forever_safe, name="tgc-ipc", daemon=True
        )
        accept_thread.start()
        try:
            while not self._stop.wait(0.25):
                pass
        finally:
            for signal_number, handler in previous_handlers.items():
                try:
                    signal.signal(signal_number, handler)
                except (ValueError, OSError, RuntimeError):  # pragma: no cover
                    pass
            self._cleanup()
            accept_thread.join(timeout=3.0)
        return int(self._exit_code)

    def request_shutdown(self) -> None:
        """Pide un cierre ordenado (idempotente, thread-safe)."""
        self._stop.set()

    def status(self) -> DaemonStatus:
        """Estado actual para ``tgc status`` / op ``status``."""
        owner = self.link.owner
        with self._asks_lock:
            pending = sum(1 for ask in self._asks.values() if not ask.done)
        return DaemonStatus(
            running=bool(self._started and not self._cleanup_done),
            linked=self.link.is_linked,
            version=VERSION,
            pid=os.getpid(),
            port=self.server.port if self.server is not None else None,
            uptime=max(0.0, now() - self._started_at) if self._started_at else None,
            bot_username=self.link.bot_username,
            owner_username=owner.username if owner is not None else None,
            owner_user_id=owner.user_id if owner is not None else None,
            chat_id=owner.chat_id if owner is not None else None,
            pending=pending,
            queue=self._send_queue.qsize(),
            poll_offset=self._poll_offset,
            last_update_at=self._last_update_at,
            last_error=self._last_error,
            api_base=self.link.api_base or API_BASE_DEFAULT,
            home=str(self.paths.root),
        )

    # ------------------------------------------------------------------
    # Arranque interno
    # ------------------------------------------------------------------
    def _start_threads(self) -> None:
        specs = (
            ("tgc-poll", self._poll_loop),
            ("tgc-send", self._worker_loop),
            ("tgc-timeouts", self._timeout_loop),
        )
        for name, target in specs:
            thread = threading.Thread(target=target, name=name, daemon=True)
            thread.start()
            self._threads.append(thread)

    def _serve_forever_safe(self) -> None:
        server = self.server
        if server is None:
            return
        try:
            server.serve_forever()
        except Exception:  # pragma: no cover - cierre normal
            log.debug("serve_forever terminó", exc_info=True)

    def _refresh_identity(self) -> None:
        """``getMe`` al arrancar: refresca username y detecta token invalido."""
        try:
            me = self.api.get_me()
        except api_module.TelegramError as exc:
            if exc.code in (401, 404):
                raise errors.LinkRequired(
                    "el token del bot no es válido o fue revocado",
                    hint="volvé a vincular con `tgc link --force`",
                ) from exc
            log.warning("getMe falló al arrancar: %s", crypto.redact(str(exc)))
            return
        except errors.TgcError as exc:
            log.warning("getMe falló al arrancar: %s", crypto.redact(str(exc)))
            return
        if not isinstance(me, dict):
            return
        changed = False
        if me.get("id") and self.link.bot_id != me.get("id"):
            self.link.bot_id = int(me["id"])
            changed = True
        if me.get("username") and self.link.bot_username != me.get("username"):
            self.link.bot_username = str(me["username"])
            changed = True
        if me.get("first_name") and self.link.bot_name != me.get("first_name"):
            self.link.bot_name = str(me["first_name"])
            changed = True
        if changed:
            try:
                config.save_link(self.paths, self.link)
            except OSError:  # pragma: no cover
                log.debug("no se pudo actualizar link.json", exc_info=True)

    def _prepare_webhook(self) -> None:
        """Borra el webhook si existe: el daemon necesita ``getUpdates`` limpio."""
        try:
            info = self.api.get_webhook_info()
        except errors.TgcError as exc:
            log.debug("getWebhookInfo no disponible: %s", crypto.redact(str(exc)))
            try:
                self.api.delete_webhook(drop_pending_updates=True)
            except errors.TgcError:  # pragma: no cover
                pass
            return
        if isinstance(info, dict) and info.get("url"):
            try:
                self.api.delete_webhook(drop_pending_updates=True)
                log.info("webhook eliminado al arrancar (drop_pending_updates=True)")
            except errors.TgcError as exc:
                log.warning("no se pudo borrar el webhook: %s", crypto.redact(str(exc)))

    # ------------------------------------------------------------------
    # Bucle de polling
    # ------------------------------------------------------------------
    def _poll_loop(self) -> None:
        backoff = 1.0
        poll_timeout = max(0, int(self.settings.actions.poll_timeout))
        while not self._stop.is_set():
            try:
                updates = self.api.get_updates(
                    offset=self._poll_offset or None,
                    timeout=poll_timeout,
                    allowed_updates=["message", "callback_query"],
                )
            except api_module.TelegramError as exc:
                if exc.is_conflict():
                    self._last_error = crypto.redact(f"409 Conflict: {exc.description}")
                    log.error(
                        "getUpdates devolvió 409: otra instancia del bot está "
                        "consumiendo updates (webhook activo u otro proceso). %s",
                        crypto.redact(str(exc)),
                    )
                    self._exit_code = EXIT_DAEMON
                    self.request_shutdown()
                    return
                self._last_error = crypto.redact(str(exc))
                log.warning(
                    "getUpdates falló (%s); reintento en %.1fs",
                    self._last_error,
                    backoff,
                )
                if self._stop.wait(backoff):
                    return
                backoff = min(30.0, backoff * 2)
                continue
            except errors.TgcError as exc:
                self._last_error = crypto.redact(str(exc))
                log.warning("getUpdates falló (%s); reintento en %.1fs", self._last_error, backoff)
                if self._stop.wait(backoff):
                    return
                backoff = min(30.0, backoff * 2)
                continue
            except Exception:  # pragma: no cover - defensivo
                log.exception("error inesperado en el polling")
                if self._stop.wait(backoff):
                    return
                backoff = min(30.0, backoff * 2)
                continue
            backoff = 1.0
            if updates:
                self._last_update_at = now()
                for update in updates:
                    if self._stop.is_set():
                        return
                    self._handle_update(update)
            self._persist_poll_state()

    def _persist_poll_state(self) -> None:
        with self._state_lock:
            self._state["update_offset"] = int(self._poll_offset)
            self._state["last_update_at"] = self._last_update_at
        self._save_state()

    def _handle_update(self, update: Mapping[str, Any]) -> None:
        update_id = int(update.get("update_id") or 0)
        try:
            if isinstance(update.get("message"), Mapping):
                self._handle_message(update["message"], update_id)
            elif isinstance(update.get("callback_query"), Mapping):
                self._handle_callback(update["callback_query"], update_id)
            else:
                log.debug("update ignorado (claves=%s)", sorted(update.keys()))
        except Exception:  # pragma: no cover - un update roto no debe matar el poll
            log.exception("error procesando update %s", update_id)
        finally:
            if update_id:
                self._poll_offset = max(self._poll_offset, update_id + 1)

    # ------------------------------------------------------------------
    # Seguridad y auditoria
    # ------------------------------------------------------------------
    def _check_allowed(self, user_id: Any, chat_type: str) -> tuple[bool, str]:
        owner = self.link.owner
        security = self.settings.security
        if owner is None:
            return False, "el bot no tiene dueño vinculado"
        if str(chat_type) in ("group", "supergroup", "channel") and not security.allow_groups:
            return False, "grupos no permitidos"
        try:
            numeric_id = int(user_id) if user_id is not None else 0
        except (TypeError, ValueError):
            numeric_id = 0
        if numeric_id and numeric_id == int(owner.user_id):
            return True, "owner"
        allowed_ids = set()
        for candidate in security.allowed_user_ids or []:
            try:
                allowed_ids.add(int(candidate))
            except (TypeError, ValueError):
                continue
        if numeric_id and numeric_id in allowed_ids:
            return True, "allowed_user"
        if security.allow_others:
            return True, "allow_others"
        return False, "usuario no autorizado"

    def _append_history(self, record: HistoryRecord) -> None:
        try:
            self._history.append(record)
        except Exception:  # pragma: no cover - el historial nunca rompe el flujo
            log.debug("no se pudo anadir al historial", exc_info=True)

    def _audit_inbound(
        self,
        inbound: InboundMessage,
        *,
        ok: bool,
        error: str | None = None,
    ) -> None:
        self._append_history(
            HistoryRecord(
                ts=now(),
                direction="in",
                kind="command" if inbound.command else ("media" if inbound.files else "message"),
                chat_id=inbound.chat_id,
                message_id=inbound.message_id,
                text=inbound.text or inbound.caption,
                file_path=next(
                    (item.local_path for item in inbound.files if item.local_path), None
                ),
                ok=ok,
                error=error,
                meta={
                    "from_id": inbound.from_id,
                    "from_username": inbound.from_username,
                    "chat_type": inbound.chat_type,
                    "files": len(inbound.files),
                    "command": inbound.command,
                },
            )
        )

    def _audit_callback(
        self,
        event: CallbackEvent,
        *,
        ok: bool,
        error: str | None = None,
    ) -> None:
        self._append_history(
            HistoryRecord(
                ts=now(),
                direction="in",
                kind="callback",
                chat_id=event.chat_id,
                message_id=event.message_id,
                request_id=event.rid,
                text=event.data,
                ok=ok,
                error=error,
                meta={
                    "from_id": event.from_id,
                    "from_username": event.from_username,
                    "idx": event.idx,
                },
            )
        )

    # ------------------------------------------------------------------
    # Entrada: mensajes y callbacks
    # ------------------------------------------------------------------
    def _build_inbound(self, raw: Mapping[str, Any], update_id: int) -> InboundMessage:
        chat = raw.get("chat") if isinstance(raw.get("chat"), Mapping) else {}
        user = raw.get("from") if isinstance(raw.get("from"), Mapping) else {}
        text = raw.get("text") if isinstance(raw.get("text"), str) else None
        caption = raw.get("caption") if isinstance(raw.get("caption"), str) else None
        reply = raw.get("reply_to_message") if isinstance(raw.get("reply_to_message"), Mapping) else {}
        command: str | None = None
        arguments: list[str] = []
        if text and text.startswith("/"):
            head, *rest = text.split()
            name = head[1:].split("@")[0].lower()
            if name:
                command = "/" + name
                arguments = rest
        try:
            message_id = int(raw.get("message_id") or 0)
        except (TypeError, ValueError):
            message_id = 0
        try:
            reply_id = int(reply.get("message_id")) if reply.get("message_id") else None
        except (TypeError, ValueError):
            reply_id = None
        return InboundMessage(
            update_id=int(update_id),
            message_id=message_id,
            chat_id=int(chat.get("id") or 0),
            chat_type=str(chat.get("type") or "private"),
            from_id=user.get("id"),
            from_username=user.get("username"),
            from_first_name=user.get("first_name"),
            text=text,
            caption=caption,
            date=raw.get("date"),
            reply_to_message_id=reply_id,
            files=self._extract_files(raw),
            is_owner=bool(
                self.link.owner is not None
                and user.get("id") is not None
                and int(user["id"]) == int(self.link.owner.user_id)
            ),
            command=command,
            command_args=arguments,
            raw=dict(raw),
        )

    @staticmethod
    def _extract_files(raw: Mapping[str, Any]) -> list[InboundFile]:
        files: list[InboundFile] = []

        def _add(payload: Any, kind: str) -> None:
            if not isinstance(payload, Mapping) or not payload.get("file_id"):
                return
            files.append(
                InboundFile(
                    file_id=str(payload.get("file_id")),
                    kind=kind,
                    file_name=payload.get("file_name"),
                    mime_type=payload.get("mime_type"),
                    file_size=payload.get("file_size"),
                )
            )

        _add(raw.get("document"), "document")
        photos = raw.get("photo")
        if isinstance(photos, list) and photos:
            _add(photos[-1], "photo")
        _add(raw.get("video"), "video")
        audio = raw.get("audio")
        if isinstance(audio, Mapping) and audio.get("voice"):
            _add(audio, "voice")
        else:
            _add(audio, "audio")
        _add(raw.get("voice"), "voice")
        _add(raw.get("animation"), "animation")
        _add(raw.get("video_note"), "video")
        return files

    def _handle_message(self, raw: Mapping[str, Any], update_id: int) -> None:
        inbound = self._build_inbound(raw, update_id)
        allowed, reason = self._check_allowed(inbound.from_id, inbound.chat_type)
        if not allowed:
            self._audit_inbound(inbound, ok=False, error=reason)
            log.info(
                "mensaje rechazado (user=%s chat=%s): %s",
                inbound.from_id,
                inbound.chat_id,
                reason,
            )
            return
        if (
            self.settings.security.auto_download
            and inbound.files
            and not inbound.command
        ):
            self._download_files(inbound)
        self._audit_inbound(inbound, ok=True)
        self._push_update(
            {"kind": "message", "chat_id": inbound.chat_id, "message": to_dict(inbound)}
        )
        if inbound.command:
            self._handle_command(inbound)
            return
        if inbound.text and self._resolve_ask_by_text(inbound):
            return

    def _handle_callback(self, raw: Mapping[str, Any], update_id: int) -> None:
        user = raw.get("from") if isinstance(raw.get("from"), Mapping) else {}
        message = raw.get("message") if isinstance(raw.get("message"), Mapping) else {}
        chat = message.get("chat") if isinstance(message.get("chat"), Mapping) else {}
        callback_id = str(raw.get("id") or "")
        data = raw.get("data")
        parsed = _parse_callback(data)
        request_id, index, action = parsed if parsed is not None else (None, None, "")
        try:
            chat_id = int(chat.get("id") or 0)
            message_id = int(message.get("message_id") or 0)
        except (TypeError, ValueError):
            chat_id, message_id = 0, 0
        event = CallbackEvent(
            update_id=int(update_id),
            callback_query_id=callback_id,
            chat_id=chat_id,
            message_id=message_id,
            data=str(data or ""),
            from_id=user.get("id"),
            from_username=user.get("username"),
            rid=request_id,
            idx=index,
            is_owner=bool(
                self.link.owner is not None
                and user.get("id") is not None
                and int(user["id"]) == int(self.link.owner.user_id)
            ),
        )
        allowed, reason = self._check_allowed(user.get("id"), str(chat.get("type") or "private"))
        if not allowed:
            self._answer_callback_safe(callback_id, _t(self.settings.ui.locale, "not_authorized"))
            self._audit_callback(event, ok=False, error=reason)
            log.info("callback rechazado (user=%s): %s", event.from_id, reason)
            return
        ask: _PendingAsk | None = None
        completed = False
        with self._asks_lock:
            if request_id:
                ask = self._asks.get(request_id)
                completed = request_id in self._results
        self._audit_callback(event, ok=True)
        if ask is not None and not ask.done:
            self._handle_ask_callback(ask, event, index, action)
            return
        if completed or (request_id is not None and ask is not None and ask.done):
            self._answer_callback_safe(
                callback_id, _t(self.settings.ui.locale, "already_answered")
            )
            return
        # Callback de un rid ajeno (menu/formulario): va a los suscriptores.
        self._push_update(
            {
                "kind": "callback",
                "chat_id": chat_id,
                "callback": to_dict(event),
            }
        )
        self._answer_callback_safe(callback_id, None)

    # ------------------------------------------------------------------
    # Comandos de usuario
    # ------------------------------------------------------------------
    def _handle_command(self, inbound: InboundMessage) -> bool:
        name = (inbound.command or "").lower()
        locale = self.settings.ui.locale
        if name == "/start":
            self._send_quick_text(inbound.chat_id, _t(locale, "start"), parse_mode="Markdown")
            return True
        if name == "/help":
            self._send_quick_text(inbound.chat_id, _t(locale, "help"), parse_mode="Markdown")
            return True
        if name == "/status":
            status = self.status()
            uptime = _human_uptime(status.uptime or 0.0)
            text = _t(
                locale,
                "status",
                bot=status.bot_username or "?",
                owner=status.owner_username or str(status.owner_user_id or "?"),
                pending=status.pending,
                uptime=uptime,
            )
            self._send_quick_text(inbound.chat_id, text, parse_mode="Markdown")
            return True
        if name == "/cancel":
            cancelled = self._cancel_chat_asks(inbound.chat_id)
            if cancelled:
                text = _t(locale, "cancelled", count=cancelled)
            else:
                text = _t(locale, "no_pending")
            self._send_quick_text(inbound.chat_id, text)
            return True
        self._send_quick_text(inbound.chat_id, _t(locale, "unknown"))
        return True

    def _send_quick_text(
        self,
        chat_id: int,
        text: str,
        *,
        parse_mode: str | None = None,
    ) -> None:
        if not chat_id:
            return
        try:
            message = self.api.send_message(
                int(chat_id), str(text), parse_mode=parse_mode
            )
        except errors.TgcError as exc:
            self._last_error = crypto.redact(str(exc))
            log.warning("no se pudo responder el comando: %s", self._last_error)
            return
        self._append_history(
            HistoryRecord(
                ts=now(),
                direction="out",
                kind="message",
                chat_id=int(chat_id),
                message_id=int(message.get("message_id") or 0),
                text=str(text),
                ok=True,
                meta={"source": "command"},
            )
        )

    # ------------------------------------------------------------------
    # Preguntas (ask)
    # ------------------------------------------------------------------
    def _create_ask(
        self,
        params: Mapping[str, Any],
        *,
        kind: str,
        start_only: bool = False,
    ) -> _PendingAsk:
        owner = self.link.owner
        if owner is None:
            raise errors.LinkRequired()
        text = str(params.get("text") or "").strip()
        if not text:
            raise errors.UsageError("la pregunta necesita `text`")
        header_value = params.get("header")
        header = str(header_value).strip() if header_value else None
        parse_mode = params.get("parse_mode") or None
        raw_options = params.get("options") or []
        if not isinstance(raw_options, (list, tuple)):
            raise errors.UsageError("`options` debe ser una lista")
        if len(raw_options) > 12:
            raise errors.UsageError("demasiadas opciones (máximo 12)")
        options: list[AskOption] = []
        for item in raw_options:
            if isinstance(item, str):
                label = item.strip()
                if label:
                    options.append(AskOption(label=label))
            elif isinstance(item, Mapping):
                label = str(item.get("label") or item.get("value") or "").strip()
                if not label:
                    continue
                options.append(
                    AskOption(
                        label=label,
                        value=item.get("value"),
                        emoji=item.get("emoji"),
                        style=str(item.get("style") or "default"),
                    )
                )
        multi = bool(params.get("multi"))
        if multi and not options:
            raise errors.UsageError("`multi` necesita al menos una opción")
        allow_free_text = params.get("allow_free_text")
        if allow_free_text is None:
            allow_free_text = not options
        allow_free_text = bool(allow_free_text)
        chat_value = params.get("chat_id")
        if chat_value in (None, ""):
            chat_id = int(owner.chat_id)
        else:
            try:
                chat_id = int(chat_value)
            except (TypeError, ValueError):
                raise errors.UsageError(f"chat_id inválido: {chat_value!r}") from None
        timeout_raw = params.get("timeout")
        try:
            timeout = (
                float(timeout_raw)
                if timeout_raw is not None
                else self.settings.default("ask_timeout", DEFAULT_ASK_TIMEOUT)
            )
        except (TypeError, ValueError):
            raise errors.UsageError("`timeout` inválido") from None
        if timeout <= 0:
            raise errors.UsageError("`timeout` debe ser mayor que 0")
        timeout = min(timeout, 86_400.0)
        with self._asks_lock:
            max_pending = max(1, int(self.settings.security.max_pending))
            if len(self._asks) >= max_pending:
                raise errors.UsageError(
                    f"hay demasiadas preguntas pendientes (máximo {max_pending})"
                )
            request_id = new_rid(6)
            while request_id in self._asks or request_id in self._results:
                request_id = new_rid(6)
        body, keyboard = self._compose_ask(text, header, options, allow_free_text, multi, request_id)
        try:
            message = self.api.send_message(
                chat_id,
                body[:MAX_MESSAGE_LEN],
                parse_mode=parse_mode,
                reply_markup=keyboard,
            )
        except errors.TgcError:
            raise
        message_id = int(message.get("message_id") or 0)
        created = now()
        ask = _PendingAsk(
            request_id=request_id,
            kind=kind,
            chat_id=chat_id,
            text=text,
            options=options,
            allow_free_text=allow_free_text,
            multi=multi,
            timeout=timeout,
            created_at=created,
            deadline=created + timeout,
            started_at=created,
            header=header,
            parse_mode=parse_mode,
            body=body,
            message_id=message_id,
            result=None,
            done=False,
        )
        ask.start_only = bool(start_only)  # type: ignore[attr-defined]
        with self._asks_lock:
            self._asks[request_id] = ask
            msg_map = self._state.setdefault("msg_map", {})
            if isinstance(msg_map, dict):
                msg_map[str(message_id)] = request_id
                if len(msg_map) > 500:
                    for stale_key in list(msg_map.keys())[: len(msg_map) - 500]:
                        msg_map.pop(stale_key, None)
            self._state.setdefault("asks", {})[request_id] = self._ask_record(
                ask, status="pending", result_dict=None
            )
        self._save_state()
        self._append_history(
            HistoryRecord(
                ts=created,
                direction="out",
                kind="ask",
                chat_id=chat_id,
                message_id=message_id,
                request_id=request_id,
                text=body,
                ok=True,
                meta={
                    "multi": multi,
                    "options": len(options),
                    "allow_free_text": allow_free_text,
                    "timeout": timeout,
                },
            )
        )
        return ask

    def _compose_ask(
        self,
        text: str,
        header: str | None,
        options: Sequence[AskOption],
        allow_free_text: bool,
        multi: bool,
        request_id: str,
    ) -> tuple[str, dict[str, Any] | None]:
        lines: list[str] = []
        if header:
            lines.extend([header, ""])
        lines.append(text)
        if options:
            lines.append("")
            for index, option in enumerate(options, start=1):
                lines.append(f"{index}. {option.display()}")
            lines.append("")
            if multi:
                lines.append("Elegí una o más opciones y luego tocá «Listo».")
            elif allow_free_text:
                lines.append("También podés responder con un mensaje de texto.")
        elif allow_free_text:
            lines.extend(["", "Respondé con un mensaje de texto."])
        body = "\n".join(lines).strip()
        keyboard: dict[str, Any] | None = None
        if options:
            rows: list[list[dict[str, str]]] = [
                [
                    {
                        "text": option.display(),
                        "callback_data": f"{CALLBACK_PREFIX}:{request_id}:{index}",
                    }
                ]
                for index, option in enumerate(options)
            ]
            if multi:
                rows.append(
                    [
                        {
                            "text": "✔ Listo",
                            "callback_data": f"{CALLBACK_PREFIX}:{request_id}:done",
                        }
                    ]
                )
            keyboard = {"inline_keyboard": rows}
        return body, keyboard

    def _ask_record(
        self,
        ask: _PendingAsk,
        *,
        status: str,
        result_dict: dict[str, Any] | None,
    ) -> dict[str, Any]:
        return {
            "request_id": ask.request_id,
            "kind": ask.kind,
            "chat_id": ask.chat_id,
            "message_id": ask.message_id,
            "text": ask.text,
            "header": ask.header,
            "parse_mode": ask.parse_mode,
            "options": [to_dict(option) for option in ask.options],
            "allow_free_text": ask.allow_free_text,
            "multi": ask.multi,
            "timeout": ask.timeout,
            "created_at": ask.created_at,
            "started_at": ask.started_at,
            "deadline": ask.deadline,
            "values": list(ask.values),
            "status": status,
            "result": result_dict,
            "error": (result_dict or {}).get("error") if result_dict else None,
        }

    def _finish_ask(
        self,
        ask: _PendingAsk,
        result: AskResult,
        *,
        final_note: str | None = None,
    ) -> None:
        with self._asks_lock:
            if ask.done:
                return
            ask.done = True
            ask.result = result
            self._asks.pop(ask.request_id, None)
            result_dict = to_dict(result)
            self._results[ask.request_id] = result_dict
            self._trim_results_locked()
            self._state.setdefault("asks", {})[ask.request_id] = self._ask_record(
                ask, status=result.status, result_dict=result_dict
            )
            msg_map = self._state.get("msg_map")
            if isinstance(msg_map, dict) and ask.message_id is not None:
                msg_map.pop(str(ask.message_id), None)
            ask.event.set()
        self._save_state()
        self._append_history(
            HistoryRecord(
                ts=now(),
                direction="out",
                kind="ask",
                chat_id=ask.chat_id,
                message_id=ask.message_id,
                request_id=ask.request_id,
                text=ask.text,
                ok=result.status == "answered",
                error=result.error,
                meta={
                    "status": result.status,
                    "value": result.value,
                    "values": list(result.values),
                    "label": result.label,
                },
            )
        )
        if final_note is None:
            if result.status == "timeout":
                final_note = _t(self.settings.ui.locale, "ask_timeout_note")
            elif result.status == "cancelled":
                final_note = _t(self.settings.ui.locale, "ask_cancelled_note")
            elif result.label:
                final_note = _t(
                    self.settings.ui.locale, "ask_answered_note", label=result.label
                )
            elif result.value is not None:
                final_note = _t(self.settings.ui.locale, "ask_answered_text_note")
        if final_note and ask.message_id:
            self._finalize_ask_message(ask, final_note)

    def _finalize_ask_message(self, ask: _PendingAsk, note: str) -> None:
        if ask.message_id is None:
            return
        body = ask.body or ask.text
        text = f"{body}\n\n{note}"[:MAX_MESSAGE_LEN]
        try:
            self.api.edit_message_text(
                ask.chat_id,
                int(ask.message_id),
                text,
                parse_mode=None,
                reply_markup={"inline_keyboard": []},
            )
        except errors.TgcError as exc:
            log.debug("no se pudo editar el mensaje de la pregunta: %s", crypto.redact(str(exc)))

    @staticmethod
    def _connection_gone(conn: Any) -> bool:
        """``True`` si el cliente IPC de una operacion ya no escucha."""
        if conn is None:
            return False
        try:
            if getattr(conn, "closed", False):
                return True
            peer_closed = getattr(conn, "peer_closed", None)
            if callable(peer_closed):
                return bool(peer_closed())
        except Exception:  # pragma: no cover - defensivo
            return True
        return False

    def _wait_ask(self, ask: _PendingAsk, conn: Any = None) -> AskResult:
        while True:
            if ask.done and ask.result is not None:
                return ask.result
            if not ask.done and self._connection_gone(conn):
                # El cliente del CLI desapareció: no dejamos la pregunta colgada.
                self._finish_ask(
                    ask,
                    AskResult(
                        status="cancelled",
                        request_id=ask.request_id,
                        message_id=ask.message_id,
                        started_at=ask.started_at,
                        error="el cliente que hizo la pregunta se desconectó",
                    ),
                )
                continue
            if self._stop.is_set() and not ask.done:
                self._finish_ask(
                    ask,
                    AskResult(
                        status="cancelled",
                        request_id=ask.request_id,
                        message_id=ask.message_id,
                        started_at=ask.started_at,
                        error="el daemon se está apagando",
                    ),
                )
                continue
            remaining = ask.deadline - now()
            if remaining <= 0:
                self._ensure_timeout(ask)
                continue
            if ask.event.wait(min(0.5, max(0.05, remaining))):
                continue

    def _ensure_timeout(self, ask: _PendingAsk) -> None:
        if ask.done:
            return
        elapsed = max(0.0, now() - ask.started_at)
        self._finish_ask(
            ask,
            AskResult(
                status="timeout",
                request_id=ask.request_id,
                message_id=ask.message_id,
                started_at=ask.started_at,
                elapsed=elapsed,
                error="sin respuesta dentro del tiempo límite",
            ),
        )

    def _handle_ask_callback(
        self,
        ask: _PendingAsk,
        event: CallbackEvent,
        index: int | None,
        action: str,
    ) -> None:
        locale = self.settings.ui.locale
        if action in ("done", "send", "listo"):
            if not ask.multi:
                self._answer_callback_safe(
                    event.callback_query_id, _t(locale, "already_answered")
                )
                return
            with self._asks_lock:
                values = list(ask.values)
            if not values:
                self._answer_callback_safe(
                    event.callback_query_id, _t(locale, "listo_hint")
                )
                return
            self._answer_callback_safe(event.callback_query_id, "✔")
            result = AskResult(
                status="answered",
                request_id=ask.request_id,
                value=",".join(values),
                values=values,
                by_user_id=event.from_id,
                by_username=event.from_username,
                message_id=ask.message_id,
                started_at=ask.started_at,
                answered_at=now(),
                elapsed=max(0.0, now() - ask.started_at),
            )
            self._finish_ask(ask, result)
            return
        if index is None or index < 0 or index >= len(ask.options):
            self._answer_callback_safe(
                event.callback_query_id, _t(locale, "invalid_option")
            )
            return
        option = ask.options[index]
        if ask.multi:
            with self._asks_lock:
                if option.resolved_value() in ask.values:
                    ask.values.remove(option.resolved_value())
                    selected = False
                else:
                    ask.values.append(option.resolved_value())
                    selected = True
                values = list(ask.values)
            self._answer_callback_safe(
                event.callback_query_id,
                _t(locale, "selected" if selected else "deselected", label=option.display()),
            )
            self._refresh_multi_keyboard(ask, values)
            return
        self._answer_callback_safe(
            event.callback_query_id, _t(locale, "choose", label=option.display())
        )
        result = AskResult(
            status="answered",
            request_id=ask.request_id,
            value=option.resolved_value(),
            label=option.label,
            by_user_id=event.from_id,
            by_username=event.from_username,
            message_id=ask.message_id,
            started_at=ask.started_at,
            answered_at=now(),
            elapsed=max(0.0, now() - ask.started_at),
        )
        self._finish_ask(ask, result)

    def _refresh_multi_keyboard(self, ask: _PendingAsk, selected: Sequence[str]) -> None:
        if ask.message_id is None:
            return
        rows: list[list[dict[str, str]]] = []
        for index, option in enumerate(ask.options):
            prefix = "✅ " if option.resolved_value() in selected else ""
            rows.append(
                [
                    {
                        "text": prefix + option.display(),
                        "callback_data": f"{CALLBACK_PREFIX}:{ask.request_id}:{index}",
                    }
                ]
            )
        rows.append(
            [
                {
                    "text": "✔ Listo",
                    "callback_data": f"{CALLBACK_PREFIX}:{ask.request_id}:done",
                }
            ]
        )
        self._edit_reply_markup_safe(
            ask.chat_id, int(ask.message_id), {"inline_keyboard": rows}
        )

    def _resolve_ask_by_text(self, inbound: InboundMessage) -> bool:
        text = (inbound.text or "").strip()
        if not text:
            return False
        with self._asks_lock:
            pending = [
                ask
                for ask in self._asks.values()
                if not ask.done and int(ask.chat_id) == int(inbound.chat_id)
            ]
        target: _PendingAsk | None = None
        if inbound.reply_to_message_id:
            for ask in pending:
                if ask.message_id == inbound.reply_to_message_id:
                    target = ask
                    break
        if target is None and len(pending) == 1 and pending[0].allow_free_text:
            target = pending[0]
        if target is None:
            return False
        result = AskResult(
            status="answered",
            request_id=target.request_id,
            value=text,
            text=text,
            by_user_id=inbound.from_id,
            by_username=inbound.from_username,
            message_id=target.message_id,
            started_at=target.started_at,
            answered_at=now(),
            elapsed=max(0.0, now() - target.started_at),
        )
        self._finish_ask(target, result)
        return True

    def _cancel_chat_asks(self, chat_id: int) -> int:
        with self._asks_lock:
            candidates = [
                ask
                for ask in self._asks.values()
                if not ask.done and int(ask.chat_id) == int(chat_id)
            ]
        for ask in candidates:
            self._finish_ask(
                ask,
                AskResult(
                    status="cancelled",
                    request_id=ask.request_id,
                    message_id=ask.message_id,
                    started_at=ask.started_at,
                    error="cancelada por el usuario",
                ),
            )
        return len(candidates)

    def _cancel_all_pending(self, reason: str) -> None:
        with self._asks_lock:
            candidates = [ask for ask in self._asks.values() if not ask.done]
        for ask in candidates:
            self._finish_ask(
                ask,
                AskResult(
                    status="cancelled",
                    request_id=ask.request_id,
                    message_id=ask.message_id,
                    started_at=ask.started_at,
                    error=reason,
                ),
            )

    def _trim_results_locked(self) -> None:
        while len(self._results) > 200:
            oldest = next(iter(self._results))
            self._results.pop(oldest, None)
        asks = self._state.get("asks")
        if isinstance(asks, dict):
            while len(asks) > 200:
                oldest = next(iter(asks))
                asks.pop(oldest, None)

    def _load_ask_state(self) -> None:
        asks = self._state.get("asks")
        if not isinstance(asks, dict):
            asks = {}
        recovered = 0
        with self._asks_lock:
            for request_id, record in list(asks.items()):
                if not isinstance(record, dict):
                    continue
                status = str(record.get("status") or "pending")
                if status == "pending":
                    error = "el daemon se reinició antes de recibir la respuesta"
                    result = AskResult(
                        status="cancelled",
                        request_id=str(request_id),
                        message_id=record.get("message_id"),
                        started_at=float(record.get("started_at") or 0.0),
                        error=error,
                    )
                    record["status"] = "cancelled"
                    record["error"] = error
                    record["result"] = to_dict(result)
                    self._results[str(request_id)] = to_dict(result)
                    recovered += 1
                else:
                    result = record.get("result")
                    if isinstance(result, dict):
                        self._results[str(request_id)] = dict(result)
                        recovered += 1
            self._trim_results_locked()
        self._state["asks"] = asks
        if recovered:
            log.debug("recuperadas %s respuestas de preguntas de state.json", recovered)
        self._save_state()

    # ------------------------------------------------------------------
    # Inbox
    # ------------------------------------------------------------------
    def _download_files(self, inbound: InboundMessage) -> None:
        security = self.settings.security
        try:
            max_bytes = int(security.max_download_mb) * 1024 * 1024
        except (TypeError, ValueError):
            max_bytes = 20 * 1024 * 1024
        if max_bytes <= 0:
            return
        day = time.strftime("%Y%m%d", time.localtime())
        for index, item in enumerate(inbound.files):
            try:
                if item.file_size and int(item.file_size) > max_bytes:
                    item.download_error = (
                        f"archivo demasiado grande ({item.file_size} bytes)"
                    )
                    continue
                name = _safe_filename(
                    item.file_name or f"{item.kind}-{str(item.file_id)[:10]}"
                )
                unique = f"{int(time.time() * 1000)}-{index}-{name}"
                destination = self.paths.inbox_dir / day / unique
                self.api.download_file(item.file_id, destination, max_bytes=max_bytes)
                item.local_path = str(destination)
                self._add_inbox_item(inbound, item, destination)
            except errors.TgcError as exc:
                item.download_error = crypto.redact(str(exc))
                log.warning(
                    "no se pudo descargar %s: %s",
                    item.file_name or item.file_id,
                    item.download_error,
                )
            except OSError as exc:  # pragma: no cover - disco
                item.download_error = f"error de disco: {exc.strerror}"
                log.warning("no se pudo guardar %s: %s", item.file_name, exc)

    def _add_inbox_item(
        self,
        inbound: InboundMessage,
        item: InboundFile,
        destination: Path,
    ) -> None:
        try:
            size = destination.stat().st_size
        except OSError:  # pragma: no cover
            size = item.file_size or 0
        entry = {
            "id": f"{inbound.message_id}-{str(item.file_id)[-8:]}",
            "message_id": inbound.message_id,
            "chat_id": inbound.chat_id,
            "kind": item.kind,
            "name": item.file_name or destination.name,
            "path": str(destination),
            "size": int(size or 0),
            "mime": item.mime_type,
            "received_at": now(),
            "from_id": inbound.from_id,
            "from_username": inbound.from_username,
        }
        with self._state_lock:
            inbox = self._state.get("inbox")
            if not isinstance(inbox, list):
                inbox = []
                self._state["inbox"] = inbox
            inbox.append(entry)
            if len(inbox) > 500:
                del inbox[: len(inbox) - 500]
        self._save_state()

    # ------------------------------------------------------------------
    # Cola de envio
    # ------------------------------------------------------------------
    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            try:
                job = self._send_queue.get(timeout=0.25)
            except queue.Empty:
                continue
            if job is None:
                break
            try:
                job.result = self._perform_send(job.params)
            except BaseException as exc:  # noqa: BLE001 - se reporta al cliente
                job.error = exc
                log.warning("envío falló: %s", crypto.redact(str(exc)))
            finally:
                job.done.set()

    def _timeout_loop(self) -> None:
        """Resuelve por timeout las preguntas cuyo plazo venció."""
        while not self._stop.wait(0.5):
            current = now()
            with self._asks_lock:
                candidates = [
                    ask
                    for ask in self._asks.values()
                    if not ask.done and current >= ask.deadline
                ]
            for ask in candidates:
                try:
                    self._ensure_timeout(ask)
                except Exception:  # pragma: no cover - nunca debe matar el hilo
                    log.debug("error resolviendo timeout de ask %s", ask.request_id, exc_info=True)

    def _send_timeout(self, params: Mapping[str, Any]) -> float:
        files = params.get("files")
        count = len(files) if isinstance(files, list) else 0
        return max(
            30.0,
            float(self.settings.actions.request_timeout) * 2.0 + 15.0 * count,
        )

    def _perform_send(self, params: Mapping[str, Any]) -> dict[str, Any]:
        if self.link.owner is None:
            raise errors.LinkRequired()
        chat_id = self._resolve_chat_id(params.get("chat_id"))
        parse_mode = params.get("parse_mode") or None
        reply_markup = params.get("reply_markup")
        if not isinstance(reply_markup, dict):
            reply_markup = None
        disable_notification = bool(params.get("disable_notification"))
        reply_to_value = params.get("reply_to")
        try:
            reply_to = int(reply_to_value) if reply_to_value not in (None, "") else None
        except (TypeError, ValueError):
            raise errors.UsageError(f"reply_to inválido: {reply_to_value!r}") from None
        text = params.get("text")
        files = params.get("files") or []
        if not isinstance(files, list):
            raise errors.UsageError("`files` debe ser una lista")
        files = [item for item in files if isinstance(item, Mapping)]
        if text is None and not files:
            raise errors.UsageError("no hay nada para enviar (falta `text` o `files`)")
        message_ids: list[int] = []
        sent_at = now()
        reply_target = reply_to
        if text is not None and str(text).strip():
            chunks = _split_text(str(text))
            for index, chunk in enumerate(chunks):
                message = self.api.send_message(
                    chat_id,
                    chunk,
                    parse_mode=parse_mode,
                    reply_markup=reply_markup if index == len(chunks) - 1 else None,
                    disable_notification=disable_notification,
                    reply_to_message_id=reply_target,
                )
                reply_target = None
                message_id = int(message.get("message_id") or 0)
                message_ids.append(message_id)
                self._append_history(
                    HistoryRecord(
                        ts=now(),
                        direction="out",
                        kind="message",
                        chat_id=chat_id,
                        message_id=message_id,
                        text=chunk,
                        ok=True,
                        meta={"part": index + 1, "parts": len(chunks)},
                    )
                )
        try:
            max_bytes = int(self.settings.security.max_upload_mb) * 1024 * 1024
        except (TypeError, ValueError):
            max_bytes = 50 * 1024 * 1024
        for item in files:
            path_value = item.get("path") or item.get("file")
            if not path_value:
                raise errors.UsageError("cada archivo necesita `path`")
            path = Path(str(path_value)).expanduser()
            if not path.is_file():
                raise errors.UsageError(f"no se encontró el archivo: {path}")
            try:
                size = path.stat().st_size
            except OSError as exc:
                raise errors.UsageError(f"no se pudo leer {path}: {exc.strerror}") from exc
            if max_bytes > 0 and size > max_bytes:
                raise errors.UsageError(
                    f"{path.name} supera el máximo de subida "
                    f"({self.settings.security.max_upload_mb} MB)"
                )
            kind = str(item.get("kind") or "").strip() or _detect_kind(path)
            caption_value = item.get("caption")
            caption = (
                _split_caption(str(caption_value)) if caption_value not in (None, "") else None
            )
            filename = item.get("filename")
            result = self.api.send_media(
                chat_id,
                kind,
                path,
                caption=caption,
                parse_mode=parse_mode,
                reply_to_message_id=reply_target,
                disable_notification=disable_notification,
                filename=str(filename) if filename else None,
            )
            reply_target = None
            message_id = int(result.get("message_id") or 0)
            message_ids.append(message_id)
            self._append_history(
                HistoryRecord(
                    ts=now(),
                    direction="out",
                    kind="media",
                    chat_id=chat_id,
                    message_id=message_id,
                    text=caption,
                    file_path=str(path),
                    ok=True,
                    meta={"media_kind": kind, "bytes": size},
                )
            )
        return {"message_ids": message_ids, "sent_at": sent_at}

    # ------------------------------------------------------------------
    # Helpers de seguridad / edicion
    # ------------------------------------------------------------------
    def _resolve_chat_id(self, value: Any) -> int:
        if value in (None, ""):
            if self.link.owner is None:
                raise errors.LinkRequired()
            return int(self.link.owner.chat_id)
        try:
            return int(value)
        except (TypeError, ValueError):
            raise errors.UsageError(f"chat_id inválido: {value!r}") from None

    def _answer_callback_safe(self, callback_id: str, text: str | None) -> None:
        if not callback_id:
            return
        try:
            self.api.answer_callback_query(callback_id, text=text)
        except errors.TgcError as exc:
            log.debug("answerCallbackQuery falló: %s", crypto.redact(str(exc)))

    def _edit_reply_markup_safe(
        self, chat_id: int, message_id: int, keyboard: dict[str, Any]
    ) -> None:
        try:
            self.api.edit_message_reply_markup(chat_id, message_id, reply_markup=keyboard)
        except errors.TgcError as exc:
            log.debug("editMessageReplyMarkup falló: %s", crypto.redact(str(exc)))

    def _push_update(self, payload: dict[str, Any]) -> int:
        server = self.server
        if server is None:
            return 0
        chat_id = payload.get("chat_id")
        targets = int(chat_id) if chat_id is not None else None
        try:
            return server.push(Evt.UPDATE, payload, chat_ids=targets)
        except Exception:  # pragma: no cover - nunca debe tumbar el poll
            log.debug("fallo difundiendo update", exc_info=True)
            return 0

    # ------------------------------------------------------------------
    # Handler IPC
    # ------------------------------------------------------------------
    def _handle(self, op: str, params: dict, conn: Any) -> Any:
        handler = self._ops.get(str(op))
        if handler is None:
            raise errors.UsageError(f"operación IPC desconocida: {op}")
        return handler(params or {}, conn)

    def _op_ping(self, params: Mapping[str, Any], conn: Any) -> dict[str, Any]:  # noqa: ARG002
        return {
            "ok": True,
            "daemon_version": VERSION,
            "uptime": max(0.0, now() - self._started_at),
            "linked": self.link.is_linked,
            "pid": os.getpid(),
        }

    def _op_status(self, params: Mapping[str, Any], conn: Any) -> dict[str, Any]:  # noqa: ARG002
        return to_dict(self.status())

    def _op_send(self, params: Mapping[str, Any], conn: Any) -> dict[str, Any]:  # noqa: ARG002
        job = _SendJob(params=dict(params or {}))
        try:
            self._send_queue.put(job, timeout=2.0)
        except queue.Full:
            raise errors.DaemonError(
                "la cola de envío está llena; reintentá en unos segundos"
            ) from None
        if not job.done.wait(timeout=self._send_timeout(params)):
            raise errors.TgcError(
                "timeout esperando que el envío se complete", exit_code=EXIT_TIMEOUT
            )
        if job.error is not None:
            if isinstance(job.error, errors.TgcError):
                raise job.error
            raise errors.TgcError(
                f"no se pudo enviar: {job.error}", exit_code=EXIT_ERROR
            ) from job.error
        return job.result or {"message_ids": [], "sent_at": now()}

    def _op_edit(self, params: Mapping[str, Any], conn: Any) -> dict[str, Any]:  # noqa: ARG002
        message_value = params.get("message_id")
        if message_value in (None, ""):
            raise errors.UsageError("falta `message_id`")
        try:
            message_id = int(message_value)
        except (TypeError, ValueError):
            raise errors.UsageError(f"message_id inválido: {message_value!r}") from None
        chat_id = self._resolve_chat_id(params.get("chat_id"))
        parse_mode = params.get("parse_mode") or None
        markup = params.get("reply_markup")
        if not isinstance(markup, dict):
            markup = None
        text = params.get("text")
        if text is None and markup is None:
            raise errors.UsageError("nada para editar (falta `text` o `reply_markup`)")
        try:
            if text is not None:
                self.api.edit_message_text(
                    chat_id,
                    message_id,
                    str(text),
                    parse_mode=parse_mode,
                    reply_markup=markup,
                )
            else:
                self.api.edit_message_reply_markup(
                    chat_id, message_id, reply_markup=markup
                )
        except api_module.TelegramError as exc:
            if "not modified" in (exc.description or "").lower():
                return {"ok": True, "message_id": message_id, "unchanged": True}
            raise
        self._append_history(
            HistoryRecord(
                ts=now(),
                direction="out",
                kind="edit",
                chat_id=chat_id,
                message_id=message_id,
                text=str(text) if text is not None else None,
                ok=True,
            )
        )
        return {"ok": True, "message_id": message_id}

    def _op_delete(self, params: Mapping[str, Any], conn: Any) -> dict[str, Any]:  # noqa: ARG002
        message_value = params.get("message_id")
        if message_value in (None, ""):
            raise errors.UsageError("falta `message_id`")
        try:
            message_id = int(message_value)
        except (TypeError, ValueError):
            raise errors.UsageError(f"message_id inválido: {message_value!r}") from None
        chat_id = self._resolve_chat_id(params.get("chat_id"))
        self.api.delete_message(chat_id, message_id)
        self._append_history(
            HistoryRecord(
                ts=now(),
                direction="out",
                kind="delete",
                chat_id=chat_id,
                message_id=message_id,
                ok=True,
            )
        )
        return {"ok": True}

    def _op_answer_callback(self, params: Mapping[str, Any], conn: Any) -> dict[str, Any]:  # noqa: ARG002
        callback_id = str(params.get("callback_query_id") or "").strip()
        if not callback_id:
            raise errors.UsageError("falta `callback_query_id`")
        text = params.get("text")
        self.api.answer_callback_query(
            callback_id,
            text=str(text) if text is not None else None,
            show_alert=bool(params.get("show_alert")),
        )
        return {"ok": True}

    def _op_typing(self, params: Mapping[str, Any], conn: Any) -> dict[str, Any]:  # noqa: ARG002
        chat_id = self._resolve_chat_id(params.get("chat_id"))
        action = str(params.get("action") or "typing")
        self.api.send_chat_action(chat_id, action)
        return {"ok": True}

    def _op_ask(self, params: Mapping[str, Any], conn: Any) -> Iterator[dict]:  # noqa: ARG002
        ask = self._create_ask(params, kind="ask")
        yield {
            "event": Evt.ACCEPTED,
            "data": {
                "request_id": ask.request_id,
                "message_id": ask.message_id,
                "chat_id": ask.chat_id,
                "timeout": ask.timeout,
            },
        }
        result = self._wait_ask(ask, conn)
        for event in _result_events(result):
            yield event

    def _op_ask_start(self, params: Mapping[str, Any], conn: Any) -> dict[str, Any]:  # noqa: ARG002
        ask = self._create_ask(params, kind="ask_start", start_only=True)
        return {
            "request_id": ask.request_id,
            "message_id": ask.message_id,
            "chat_id": ask.chat_id,
            "timeout": ask.timeout,
            "seconds_left": max(0.0, ask.deadline - now()),
        }

    def _op_ask_result(self, params: Mapping[str, Any], conn: Any) -> Iterator[dict]:  # noqa: ARG002
        request_id = str(params.get("request_id") or "").strip()
        if not request_id:
            raise errors.UsageError("falta `request_id`")
        timeout_raw = params.get("timeout")
        local_deadline: float | None
        if timeout_raw is None:
            local_deadline = None
        else:
            try:
                local_deadline = now() + max(0.0, float(timeout_raw))
            except (TypeError, ValueError):
                raise errors.UsageError("`timeout` inválido") from None
        with self._asks_lock:
            stored = self._results.get(request_id)
            ask = self._asks.get(request_id)
        if stored is not None:
            result = from_dict(AskResult, stored)
            for event in _result_events(result):
                yield event
            return
        if ask is None:
            raise errors.UsageError(f"no hay ninguna pregunta con request_id {request_id}")
        while not ask.done:
            if self._stop.is_set():
                break
            if self._connection_gone(conn):
                return
            current = now()
            if current >= ask.deadline:
                self._ensure_timeout(ask)
                break
            if local_deadline is not None and current >= local_deadline:
                result = AskResult(
                    status="timeout",
                    request_id=request_id,
                    message_id=ask.message_id,
                    started_at=ask.started_at,
                    elapsed=max(0.0, current - ask.started_at),
                    error="timeout de espera local",
                )
                for event in _result_events(result):
                    yield event
                return
            wait_until = ask.deadline
            if local_deadline is not None:
                wait_until = min(wait_until, local_deadline)
            ask.event.wait(min(0.25, max(0.05, wait_until - current)))
        result = ask.result
        if result is None:
            self._ensure_timeout(ask)
            result = ask.result
        if result is None:  # pragma: no cover - defensivo
            result = AskResult(status="timeout", request_id=request_id)
        for event in _result_events(result):
            yield event

    def _op_cancel(self, params: Mapping[str, Any], conn: Any) -> dict[str, Any]:  # noqa: ARG002
        request_id = str(params.get("request_id") or "").strip()
        if not request_id:
            raise errors.UsageError("falta `request_id`")
        with self._asks_lock:
            ask = self._asks.get(request_id)
        if ask is None or ask.done:
            return {"ok": True, "cancelled": False, "request_id": request_id}
        self._finish_ask(
            ask,
            AskResult(
                status="cancelled",
                request_id=request_id,
                message_id=ask.message_id,
                started_at=ask.started_at,
                elapsed=max(0.0, now() - ask.started_at),
                error="cancelada por el usuario",
            ),
        )
        return {"ok": True, "cancelled": True, "request_id": request_id}

    def _op_pending(self, params: Mapping[str, Any], conn: Any) -> dict[str, Any]:  # noqa: ARG002
        with self._asks_lock:
            items = [
                {
                    "request_id": ask.request_id,
                    "kind": ask.kind,
                    "chat_id": ask.chat_id,
                    "message_id": ask.message_id,
                    "text": ask.text,
                    "created_at": ask.created_at,
                    "seconds_left": max(0.0, ask.deadline - now()),
                    "multi": ask.multi,
                    "options": len(ask.options),
                }
                for ask in self._asks.values()
                if not ask.done
            ]
        items.sort(key=lambda item: item["created_at"])
        return {"items": items}

    def _op_subscribe(self, params: Mapping[str, Any], conn: Any) -> Iterator[dict]:
        chat_ids = params.get("chat_ids")
        yield {
            "event": Evt.SUBSCRIBED,
            "data": {
                "chat_ids": (
                    [int(chat_id) for chat_id in chat_ids]
                    if isinstance(chat_ids, (list, tuple))
                    else None
                ),
                "all": bool(getattr(conn, "all_updates", True)),
                "daemon_version": VERSION,
            },
        }

    def _op_inbox_list(self, params: Mapping[str, Any], conn: Any) -> dict[str, Any]:  # noqa: ARG002
        limit = _clamp_int(params.get("limit"), default=20, minimum=1, maximum=200)
        with self._state_lock:
            inbox = self._state.get("inbox")
            items = list(inbox) if isinstance(inbox, list) else []
        items.reverse()
        return {"items": [dict(item) for item in items[:limit]]}

    def _op_inbox_get(self, params: Mapping[str, Any], conn: Any) -> dict[str, Any]:  # noqa: ARG002
        raw_id = params.get("id")
        if raw_id in (None, ""):
            raise errors.UsageError("falta `id`")
        with self._state_lock:
            inbox = self._state.get("inbox")
            items = list(inbox) if isinstance(inbox, list) else []
        wanted = str(raw_id)
        for item in reversed(items):
            if isinstance(item, dict) and str(item.get("id")) == wanted:
                return {"item": dict(item)}
        try:
            index = int(raw_id)
        except (TypeError, ValueError):
            index = -1
        if 0 <= index < len(items):
            return {"item": dict(items[index])}
        raise errors.UsageError(f"no se encontró el archivo {raw_id!r} en el inbox")

    def _op_history(self, params: Mapping[str, Any], conn: Any) -> dict[str, Any]:  # noqa: ARG002
        limit = _clamp_int(params.get("limit"), default=50, minimum=1, maximum=500)
        records = self._history.tail(limit)
        return {"items": [to_dict(record) for record in records]}

    def _op_set_commands(self, params: Mapping[str, Any], conn: Any) -> dict[str, Any]:  # noqa: ARG002
        commands = params.get("commands")
        if not isinstance(commands, list):
            raise errors.UsageError("`commands` debe ser una lista")
        self.api.set_my_commands(commands)
        return {"ok": True, "count": len(commands)}

    def _op_shutdown(self, params: Mapping[str, Any], conn: Any) -> dict[str, Any]:  # noqa: ARG002
        timer = threading.Timer(0.25, self.request_shutdown)
        timer.daemon = True
        timer.start()
        return {"ok": True}

    # ------------------------------------------------------------------
    # Estado persistido y cierre
    # ------------------------------------------------------------------
    def _save_state(self) -> None:
        # Serializa con los dos locks para que nadie mute ``state["asks"]`` o
        # ``state["inbox"]`` mientras ``json.dump`` lo recorre (RuntimeError).
        with self._asks_lock:
            with self._state_lock:
                try:
                    config.save_state(self.paths, self._state)
                except Exception as exc:  # pragma: no cover - disco
                    log.warning("no se pudo guardar state.json: %s", exc)

    def _cleanup(self) -> None:
        if self._cleanup_done:
            return
        self._cleanup_done = True
        self._stop.set()
        log.info("cerrando daemon...")
        try:
            self._cancel_all_pending("el daemon se está apagando")
        except Exception:  # pragma: no cover - cierre best effort
            log.debug("error cancelando preguntas pendientes", exc_info=True)
        try:
            self._save_state()
        except Exception:  # pragma: no cover
            pass
        try:
            self._send_queue.put_nowait(None)
        except queue.Full:  # pragma: no cover
            pass
        server = self.server
        self.server = None
        if server is not None:
            try:
                server.stop()
            except Exception:  # pragma: no cover
                log.debug("error cerrando el servidor IPC", exc_info=True)
        info = self._daemon_info
        if info is not None:
            transport.clear_daemon_info(self.paths, pid=info.pid, secret=info.secret)
        lock = self._lock
        self._lock = None
        if lock is not None:
            try:
                lock.__exit__(None, None, None)
            except Exception:  # pragma: no cover
                pass
        self._started = False
        log.info("daemon detenido")


# ---------------------------------------------------------------------------
# Utilidades de modulo
# ---------------------------------------------------------------------------
def _daemon_port() -> int:
    raw = os.environ.get(ENV_DAEMON_PORT)
    if not raw:
        return 0
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 0


def _clamp_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    if value in (None, ""):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, number))


def _human_uptime(seconds: float) -> str:
    seconds = max(0, int(seconds))
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


# ---------------------------------------------------------------------------
# Entrada del proceso daemon
# ---------------------------------------------------------------------------
def _configure_logging(paths: config.Paths, level: str) -> None:
    logger = logging.getLogger("telegram_cli")
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:  # pragma: no cover
            pass
    logger.setLevel(_log_level(level))
    logger.propagate = False
    try:
        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            paths.log_file,
            maxBytes=2_000_000,
            backupCount=2,
            encoding="utf-8",
        )
        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s %(levelname)-7s %(name)s: %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )
        handler.addFilter(_RedactFilter())
        logger.addHandler(handler)
    except OSError:  # pragma: no cover - no se puede escribir el log
        logger.addHandler(logging.NullHandler())


def _log_level(level: str) -> int:
    value = getattr(logging, str(level or "info").upper(), logging.INFO)
    return value if isinstance(value, int) else logging.INFO


def run_daemon(paths: config.Paths) -> int:
    """Entrada usada por ``tgc serve`` / ``spawn_daemon``: bloquea y devuelve salida."""
    paths.ensure()
    settings = config.load_settings(paths)
    _configure_logging(paths, settings.log_level)
    link = config.load_link(paths)
    log.info("=== tgc daemon %s arrancando (home=%s) ===", VERSION, paths.root)
    if not link.is_linked:
        log.error("no hay bot vinculado; ejecutá `tgc link` primero")
        logging.shutdown()
        return EXIT_NOT_LINKED
    daemon = Daemon(paths, settings=settings, link=link)
    try:
        daemon.start()
    except errors.LinkRequired as exc:
        log.error("no se puede iniciar: %s", exc.message)
        logging.shutdown()
        return EXIT_NOT_LINKED
    except errors.DaemonError as exc:
        log.error("no se pudo iniciar el daemon: %s", exc.message)
        logging.shutdown()
        return EXIT_DAEMON
    except api_module.TelegramError as exc:
        log.error("error de Telegram al iniciar: %s", crypto.redact(str(exc)))
        logging.shutdown()
        return EXIT_TELEGRAM
    except errors.TgcError as exc:
        log.error("error al iniciar: %s", exc.message)
        logging.shutdown()
        return int(exc.exit_code)
    except Exception:
        log.exception("error inesperado al iniciar el daemon")
        logging.shutdown()
        return EXIT_ERROR
    try:
        return daemon.run_forever()
    except KeyboardInterrupt:
        log.info("interrumpido por teclado")
        daemon.request_shutdown()
        return EXIT_OK
    except Exception:
        log.exception("el daemon terminó con un error inesperado")
        return EXIT_ERROR
    finally:
        logging.shutdown()
