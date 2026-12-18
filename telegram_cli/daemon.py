"""Proceso unico que posee el polling y todas las operaciones de Telegram.

Responsabilidades:

* ``getUpdates`` en long-poll con offset persistido (``state.json``),
  ``allowed_updates=["message","callback_query"]`` y manejo claro del ``409``.
* Seguridad: solo el owner (o ``security.allowed_user_ids``) puede interactuar;
  los grupos se rechazan salvo ``security.allow_groups``. Todo update aceptado o
  rechazado se audita en ``history.jsonl`` (redactado).
* Preguntas nativas (``ask`` v1.2) en **cadenas**: cada pregunta se envia en su
  propio mensaje con inline keyboard ``tgc:<rid>:<idx>`` (opciones + "Otra
  respuesta" ``-2`` + "Cancelar" ``-1``; en ``multi`` tambien "Listo" ``-3``),
  se responde por boton o por texto libre, y al responder se edita ESE mensaje y
  se envia la siguiente. Hay ``ask_start`` / ``ask_result`` con cola persistida
  para ``tgc wait``. Una pregunta tambien admite el modo "responder con varias
  respuestas": junta varios textos/opciones y los envia juntos al tocar "Aceptar
  y enviar", editando siempre el mismo mensaje.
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
    MESSAGE_FILE_MAX,
    MESSAGE_QUEUE_MAX,
    MESSAGE_TEXT_MAX,
    MESSAGE_WAIT_DEFAULT,
    MESSAGE_WAIT_MAX,
    QUEUE_MAX,
    VERSION,
    ASK_INDEX_CANCEL,
    ASK_INDEX_ACCEPT,
    ASK_INDEX_BACK,
    ASK_INDEX_DISCARD,
    ASK_INDEX_DONE,
    ASK_INDEX_MULTI,
    ASK_INDEX_STAY,
    ASK_INDEX_TEXT,
    AskOption,
    AskQuestion,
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
        "ask_other_prompt": "✍️ Escribí tu respuesta como mensaje de texto.",
        "ask_text_hint": "Para responder escribí tu respuesta (o tocá «✍️ Otra respuesta»).",
        "ask_option_only": "Esta pregunta se responde con una de las opciones.",
        "ask_cancel_unavailable": "No disponible",
        "ask_multi_button": "➕ Responder con varias respuestas",
        "ask_multi_accept": "✅ Aceptar y enviar",
        "ask_multi_back": "↩️ Volver a modo selección o respuesta única",
        "ask_multi_discard": "🗑️ Descartar y volver",
        "ask_multi_stay": "↩️ Seguir respondiendo",
        "ask_multi_state": "📝 Estado: respuestas múltiples",
        "ask_multi_empty": (
            "Todavía no hay respuestas. Respondé con mensajes (idealmente "
            "citando este mensaje) o elegí opciones."
        ),
        "ask_multi_count": "Respuestas recibidas ({count}):",
        "ask_multi_hint": (
            "Podés responder con varios mensajes o elegir opciones; tocá "
            "«Aceptar y enviar» cuando termines."
        ),
        "ask_multi_entered": "Modo respuestas múltiples activado.",
        "ask_multi_accept_hint": "Agregá al menos una respuesta antes de aceptar.",
        "ask_multi_back_confirm": (
            "⚠️ Se descartarán {count} respuestas si volvés al modo normal."
        ),
        "ask_multi_back_no_answers": "Modo normal restaurado.",
        "ask_multi_discarded": "Respuestas descartadas.",
        "ask_multi_stay_hint": "Seguimos en respuestas múltiples.",
        "ask_multi_confirm_state": (
            "⚠️ Se descartarán {count} respuestas guardadas."
        ),
        "ask_multi_confirm_hint": (
            "Tocá «Descartar y volver» para confirmar o «Seguir respondiendo»."
        ),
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
        "ask_other_prompt": "✍️ Type your answer as a text message.",
        "ask_text_hint": "To answer, type your reply (or tap «✍️ Other answer»).",
        "ask_option_only": "This question is answered with one of the options.",
        "ask_cancel_unavailable": "Not available",
        "ask_multi_button": "➕ Answer with multiple responses",
        "ask_multi_accept": "✅ Accept and send",
        "ask_multi_back": "↩️ Back to selection or single answer",
        "ask_multi_discard": "🗑️ Discard and go back",
        "ask_multi_stay": "↩️ Keep answering",
        "ask_multi_state": "📝 State: multiple responses",
        "ask_multi_empty": (
            "No responses yet. Reply with messages (ideally quoting this "
            "message) or choose options."
        ),
        "ask_multi_count": "Responses received ({count}):",
        "ask_multi_hint": (
            "You can reply with several messages or choose options; tap "
            "«Accept and send» when finished."
        ),
        "ask_multi_entered": "Multiple responses mode enabled.",
        "ask_multi_accept_hint": "Add at least one response before accepting.",
        "ask_multi_back_confirm": (
            "⚠️ {count} responses will be discarded if you go back to normal mode."
        ),
        "ask_multi_back_no_answers": "Normal mode restored.",
        "ask_multi_discarded": "Responses discarded.",
        "ask_multi_stay_hint": "Still in multiple responses mode.",
        "ask_multi_confirm_state": (
            "⚠️ {count} saved responses will be discarded."
        ),
        "ask_multi_confirm_hint": (
            "Tap «Discard and go back» to confirm or «Keep answering»."
        ),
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
    """Parsea ``tgc:<rid>:<idx>`` (incluye indices negativos de control)."""
    if not isinstance(data, str):
        return None
    parts = data.split(":")
    if len(parts) < 3 or parts[0] != CALLBACK_PREFIX:
        return None
    request_id = parts[1].strip()
    action = parts[2].strip()
    if not request_id:
        return None
    try:
        index: int | None = int(action)
    except ValueError:
        index = None
    return request_id, index, action


# ---------------------------------------------------------------------------
# Estructuras internas (v1.2: cadenas de preguntas)
# ---------------------------------------------------------------------------
@dataclass
class _AskSlot:
    """Una pregunta concreta dentro de una cadena ``ask``."""

    question: AskQuestion
    index: int
    total: int
    allow_cancel: bool = True
    status: str = "pending"  # pending | answered | timeout | cancelled | error
    message_id: int | None = None
    body: str = ""
    started_at: float = 0.0
    deadline: float = 0.0
    answered_at: float | None = None
    values: list[str] = field(default_factory=list)
    # Modo "responder con varias respuestas" (single | multi | confirm)
    mode: str = "single"
    answers: list[str] = field(default_factory=list)
    awaiting_text: bool = False
    hint_sent: bool = False
    result: AskResult | None = None
    event: threading.Event = field(default_factory=threading.Event)

    @property
    def text(self) -> str:
        return self.question.text

    @property
    def options(self) -> list[AskOption]:
        return self.question.options


@dataclass
class _AskChain:
    """Cadena de preguntas en vuelo (el resultado final va a ``state["asks"]``)."""

    request_id: str
    kind: str
    chat_id: int
    questions: list[_AskSlot]
    created_at: float = 0.0
    started_at: float = 0.0
    parse_mode: str | None = None
    question_timeout: float = DEFAULT_ASK_TIMEOUT
    total_deadline: float | None = None
    index: int = 0
    status: str = "pending"
    result: AskResult | None = None
    done: bool = False
    start_only: bool = False
    cancel_requested: bool = False
    finalizing: bool = False
    cancelled_at: int | None = None
    error: str | None = None
    lock: threading.RLock = field(default_factory=threading.RLock)
    done_event: threading.Event = field(default_factory=threading.Event)
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    events_cv: threading.Condition = field(
        default_factory=lambda: threading.Condition(threading.RLock())
    )
    driver: threading.Thread | None = None

    @property
    def total(self) -> int:
        return len(self.questions)

    def current_slot(self) -> _AskSlot | None:
        """Pregunta pendiente actual (o ``None`` si la cadena ya no tiene)."""
        with self.lock:
            if 0 <= self.index < len(self.questions):
                return self.questions[self.index]
            return None

    def slot_by_message(self, message_id: int | None) -> _AskSlot | None:
        if message_id is None:
            return None
        with self.lock:
            for slot in self.questions:
                if slot.message_id == message_id:
                    return slot
        return None

    def effective_deadline(self) -> float | None:
        """``min`` entre el timeout de la pregunta actual y el total de cadena."""
        with self.lock:
            if self.done or self.index >= len(self.questions):
                return None
            slot = self.questions[self.index]
            deadline = slot.deadline or None
        if self.total_deadline is not None:
            deadline = (
                self.total_deadline
                if deadline is None
                else min(deadline, self.total_deadline)
            )
        return deadline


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
        self._asks: dict[str, _AskChain] = {}
        self._results: dict[str, dict[str, Any]] = {}
        # Mini app (v1.2): servidor web opcional dentro del daemon.
        self._app_lock = threading.RLock()
        self._app_server: Any = None
        self._app_error: str | None = None

        self._send_queue: queue.Queue[_SendJob | None] = queue.Queue(maxsize=QUEUE_MAX)
        # v1.4: cola de mensajes del owner (recepción sin proceso del agente).
        self._message_cv = threading.Condition(self._state_lock)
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
            Op.MESSAGE_WAIT: self._op_message_wait,
            Op.APP_SETUP: self._op_app_setup,
            Op.APP_WAIT: self._op_app_wait,
            Op.WEBFORM: self._op_webform,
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
            self._start_configured_app()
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
            pending = sum(
                1
                for ask in self._asks.values()
                if not ask.done and not ask.finalizing
            )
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
            ("tgc-app-renew", self._app_renew_loop),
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
        if (inbound.text or inbound.caption) and self._resolve_ask_by_text(inbound):
            return
        # v1.4: lo que no consumió un ask/menu/comando se encola para el agente.
        self._capture_inbound_message(inbound)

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
        ask: _AskChain | None = None
        completed = False
        with self._asks_lock:
            if request_id:
                ask = self._asks.get(request_id)
                completed = request_id in self._results
        self._audit_callback(event, ok=True)
        if ask is not None and not ask.done and not ask.finalizing:
            self._handle_ask_callback(ask, event, index, action)
            return
        if completed or (
            request_id is not None
            and ask is not None
            and (ask.done or ask.finalizing)
        ):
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
    # Preguntas (ask v1.2: cadenas)
    # ------------------------------------------------------------------
    def _ask_global_timeout(self, params: Mapping[str, Any]) -> float:
        raw = params.get("timeout")
        try:
            value = (
                float(raw)
                if raw is not None
                else self.settings.default("ask_timeout", DEFAULT_ASK_TIMEOUT)
            )
        except (TypeError, ValueError):
            raise errors.UsageError("`timeout` inválido") from None
        if value <= 0:
            raise errors.UsageError("`timeout` debe ser mayor que 0")
        return min(value, 86_400.0)

    def _ask_total_timeout(self, params: Mapping[str, Any]) -> float | None:
        raw = params.get("total_timeout")
        if raw in (None, ""):
            return None
        try:
            value = float(raw)
        except (TypeError, ValueError):
            raise errors.UsageError("`total_timeout` inválido") from None
        if value <= 0:
            raise errors.UsageError("`total_timeout` debe ser mayor que 0")
        return min(value, 7 * 86_400.0)

    def _ask_question_timeout(self, question: AskQuestion, fallback: float) -> float:
        raw = question.timeout
        if raw is None:
            return fallback
        try:
            value = float(raw)
        except (TypeError, ValueError):
            raise errors.UsageError("el `timeout` de una pregunta es inválido") from None
        if value <= 0:
            raise errors.UsageError("el `timeout` de cada pregunta debe ser mayor que 0")
        return min(value, 86_400.0)

    def _parse_ask_options(self, raw_options: Any) -> list[AskOption]:
        if raw_options in (None, ""):
            return []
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
        return options

    def _parse_ask_slots(
        self, params: Mapping[str, Any]
    ) -> tuple[list[_AskSlot], str | None]:
        """Normaliza ``questions`` (v1.2) o los campos sueltos (compat v1.1)."""
        parse_mode = params.get("parse_mode") or None
        raw_questions = params.get("questions")
        slots: list[_AskSlot] = []
        if raw_questions is None:
            text = str(params.get("text") or "").strip()
            if not text:
                raise errors.UsageError("la pregunta necesita `text`")
            options = self._parse_ask_options(params.get("options") or [])
            multi = bool(params.get("multi"))
            if multi and not options:
                raise errors.UsageError("`multi` necesita al menos una opción")
            allow_free_raw = params.get("allow_free_text")
            allow_free_text = True if allow_free_raw is None else bool(allow_free_raw)
            header_value = params.get("header")
            header = str(header_value).strip() if header_value else None
            question = AskQuestion(
                id="",
                text=text,
                options=options,
                allow_free_text=allow_free_text,
                multi=multi,
                timeout=None,
                header=header,
            )
            allow_cancel = bool(params.get("allow_cancel", True))
            slots.append(
                _AskSlot(question=question, index=0, total=1, allow_cancel=allow_cancel)
            )
            return slots, parse_mode
        if not isinstance(raw_questions, (list, tuple)):
            raise errors.UsageError("`questions` debe ser una lista")
        if not raw_questions:
            raise errors.UsageError("`questions` no puede estar vacío")
        if len(raw_questions) > 25:
            raise errors.UsageError("demasiadas preguntas en la cadena (máximo 25)")
        total = len(raw_questions)
        for index, raw in enumerate(raw_questions):
            allow_cancel = bool(params.get("allow_cancel", True))
            if isinstance(raw, AskQuestion):
                question = raw
            elif isinstance(raw, Mapping):
                question = AskQuestion.from_dict(raw)
                if raw.get("allow_cancel") is not None:
                    allow_cancel = bool(raw.get("allow_cancel"))
            elif isinstance(raw, str):
                question = AskQuestion(text=raw, allow_free_text=True)
            else:
                raise errors.UsageError(f"`questions[{index}]` inválido")
            text = str(question.text or "").strip()
            if not text:
                raise errors.UsageError(
                    f"la pregunta {index + 1} de la cadena no tiene `text`"
                )
            question.text = text
            if len(question.options) > 12:
                raise errors.UsageError(
                    f"la pregunta {index + 1} tiene demasiadas opciones (máximo 12)"
                )
            if question.multi and not question.options:
                raise errors.UsageError(
                    f"la pregunta {index + 1} usa `multi` sin opciones"
                )
            if not question.id:
                question.id = f"q{index + 1}"
            slots.append(
                _AskSlot(
                    question=question,
                    index=index,
                    total=total,
                    allow_cancel=allow_cancel,
                )
            )
        return slots, parse_mode

    def _compose_question(
        self, chain: _AskChain, slot: _AskSlot
    ) -> tuple[str, dict[str, Any]]:
        body = self._question_body(chain, slot)
        return body, self._question_keyboard(chain, slot)

    def _answer_display(self, slot: _AskSlot, value: str) -> str:
        """Etiqueta visible de una respuesta guardada (opción o texto)."""
        for option in slot.question.options:
            if option.resolved_value() == value:
                return option.display()
        return value

    def _answers_block(self, slot: _AskSlot) -> list[str]:
        locale = self.settings.ui.locale
        lines: list[str] = []
        if slot.mode == "multi":
            lines.append(_t(locale, "ask_multi_state"))
            if slot.answers:
                lines.append(_t(locale, "ask_multi_count", count=len(slot.answers)))
                for number, value in enumerate(slot.answers, start=1):
                    lines.append(f"{number}. {self._answer_display(slot, value)}")
            else:
                lines.append(_t(locale, "ask_multi_empty"))
            lines.append(_t(locale, "ask_multi_hint"))
        elif slot.mode == "confirm":
            lines.append(
                _t(locale, "ask_multi_confirm_state", count=len(slot.answers))
            )
            lines.append(_t(locale, "ask_multi_confirm_hint"))
        return lines

    def _question_body(self, chain: _AskChain, slot: _AskSlot) -> str:
        question = slot.question
        lines: list[str] = []
        if chain.total > 1:
            lines.append(f"📋 Pregunta {slot.index + 1}/{slot.total}")
            lines.append("")
        if question.header:
            lines.extend([question.header, ""])
        lines.append(question.text)
        hints: list[str] = []
        if question.options:
            lines.append("")
            for option_index, option in enumerate(question.options, start=1):
                lines.append(f"{option_index}. {option.display()}")
            lines.append("")
            if question.multi:
                hints.append("Elegí una o más opciones y luego tocá «✅ Listo».")
            if question.allow_free_text:
                hints.append("También podés responder con un mensaje de texto.")
        else:
            lines.append("")
            if question.allow_free_text:
                hints.append("Respondé con un mensaje de texto.")
            else:
                hints.append("Tocá «✍️ Otra respuesta» para escribirla.")
        if hints and slot.mode == "single":
            lines.extend(hints)
        state_lines = self._answers_block(slot)
        if state_lines:
            if lines and lines[-1] != "":
                lines.append("")
            lines.extend(state_lines)
        return "\n".join(lines).strip()

    def _question_keyboard(
        self,
        chain: _AskChain,
        slot: _AskSlot,
        *,
        selected: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        locale = self.settings.ui.locale
        if slot.mode == "confirm":
            return {
                "inline_keyboard": [
                    [
                        {
                            "text": _t(locale, "ask_multi_discard"),
                            "callback_data": (
                                f"{CALLBACK_PREFIX}:{chain.request_id}:"
                                f"{ASK_INDEX_DISCARD}"
                            ),
                        }
                    ],
                    [
                        {
                            "text": _t(locale, "ask_multi_stay"),
                            "callback_data": (
                                f"{CALLBACK_PREFIX}:{chain.request_id}:"
                                f"{ASK_INDEX_STAY}"
                            ),
                        }
                    ],
                ]
            }
        if slot.mode == "multi":
            selected_values = list(selected if selected is not None else slot.answers)
        else:
            selected_values = list(selected or [])
        rows: list[list[dict[str, str]]] = []
        for index, option in enumerate(slot.question.options):
            prefix = "✅ " if option.resolved_value() in selected_values else ""
            rows.append(
                [
                    {
                        "text": prefix + option.display(),
                        "callback_data": f"{CALLBACK_PREFIX}:{chain.request_id}:{index}",
                    }
                ]
            )
        if slot.mode == "multi":
            rows.append(
                [
                    {
                        "text": _t(locale, "ask_multi_accept"),
                        "callback_data": (
                            f"{CALLBACK_PREFIX}:{chain.request_id}:{ASK_INDEX_ACCEPT}"
                        ),
                    }
                ]
            )
            rows.append(
                [
                    {
                        "text": _t(locale, "ask_multi_back"),
                        "callback_data": (
                            f"{CALLBACK_PREFIX}:{chain.request_id}:{ASK_INDEX_BACK}"
                        ),
                    }
                ]
            )
            if slot.allow_cancel:
                rows.append(
                    [
                        {
                            "text": "✖ Cancelar",
                            "callback_data": (
                                f"{CALLBACK_PREFIX}:{chain.request_id}:"
                                f"{ASK_INDEX_CANCEL}"
                            ),
                        }
                    ]
                )
            return {"inline_keyboard": rows}
        rows.append(
            [
                {
                    "text": "✍️ Otra respuesta",
                    "callback_data": f"{CALLBACK_PREFIX}:{chain.request_id}:{ASK_INDEX_TEXT}",
                }
            ]
        )
        rows.append(
            [
                {
                    "text": _t(locale, "ask_multi_button"),
                    "callback_data": f"{CALLBACK_PREFIX}:{chain.request_id}:{ASK_INDEX_MULTI}",
                }
            ]
        )
        if slot.allow_cancel:
            rows.append(
                [
                    {
                        "text": "✖ Cancelar",
                        "callback_data": f"{CALLBACK_PREFIX}:{chain.request_id}:{ASK_INDEX_CANCEL}",
                    }
                ]
            )
        if slot.question.multi:
            rows.append(
                [
                    {
                        "text": "✅ Listo",
                        "callback_data": f"{CALLBACK_PREFIX}:{chain.request_id}:{ASK_INDEX_DONE}",
                    }
                ]
            )
        return {"inline_keyboard": rows}

    def _send_question(self, chain: _AskChain, slot: _AskSlot) -> None:
        body, keyboard = self._compose_question(chain, slot)
        started = now()
        slot.body = body
        slot.started_at = started
        slot.deadline = started + self._ask_question_timeout(
            slot.question, chain.question_timeout
        )
        if chain.total_deadline is not None:
            slot.deadline = min(slot.deadline, chain.total_deadline)
        message = self.api.send_message(
            chain.chat_id,
            body[:MAX_MESSAGE_LEN],
            parse_mode=chain.parse_mode,
            reply_markup=keyboard,
        )
        message_id = int(message.get("message_id") or 0)
        with chain.lock:
            slot.message_id = message_id
        with self._asks_lock:
            msg_map = self._state.setdefault("msg_map", {})
            if isinstance(msg_map, dict):
                msg_map[str(message_id)] = chain.request_id
                if len(msg_map) > 500:
                    for stale_key in list(msg_map.keys())[: len(msg_map) - 500]:
                        msg_map.pop(stale_key, None)

    def _create_ask_chain(
        self,
        params: Mapping[str, Any],
        *,
        kind: str,
        start_only: bool = False,
    ) -> _AskChain:
        owner = self.link.owner
        if owner is None:
            raise errors.LinkRequired()
        chat_value = params.get("chat_id")
        if chat_value in (None, ""):
            chat_id = int(owner.chat_id)
        else:
            try:
                chat_id = int(chat_value)
            except (TypeError, ValueError):
                raise errors.UsageError(f"chat_id inválido: {chat_value!r}") from None
        global_timeout = self._ask_global_timeout(params)
        total_timeout = self._ask_total_timeout(params)
        slots, parse_mode = self._parse_ask_slots(params)
        created = now()
        with self._asks_lock:
            max_pending = max(1, int(self.settings.security.max_pending))
            if len(self._asks) >= max_pending:
                raise errors.UsageError(
                    f"hay demasiadas preguntas pendientes (máximo {max_pending})"
                )
            request_id = new_rid(6)
            while request_id in self._asks or request_id in self._results:
                request_id = new_rid(6)
            chain = _AskChain(
                request_id=request_id,
                kind=kind,
                chat_id=chat_id,
                questions=slots,
                created_at=created,
                started_at=created,
                parse_mode=parse_mode,
                question_timeout=global_timeout,
                total_deadline=(created + total_timeout) if total_timeout else None,
                start_only=bool(start_only),
            )
            self._asks[request_id] = chain
            self._state.setdefault("asks", {})[request_id] = self._chain_record(
                chain, None
            )
        self._save_state()
        try:
            self._send_question(chain, slots[0])
        except BaseException:
            with self._asks_lock:
                self._asks.pop(request_id, None)
                asks_state = self._state.get("asks")
                if isinstance(asks_state, dict):
                    asks_state.pop(request_id, None)
            self._save_state()
            raise
        self._persist_chain(chain)
        self._append_history(
            HistoryRecord(
                ts=created,
                direction="out",
                kind="ask",
                chat_id=chat_id,
                message_id=slots[0].message_id,
                request_id=request_id,
                text="\n".join(slot.question.text for slot in slots),
                ok=True,
                meta={
                    "kind": kind,
                    "questions": len(slots),
                    "multi": any(slot.question.multi for slot in slots),
                    "allow_free_text": all(
                        slot.question.allow_free_text for slot in slots
                    ),
                    "timeout": global_timeout,
                    "total_timeout": total_timeout,
                },
            )
        )
        driver = threading.Thread(
            target=self._run_ask_chain,
            args=(chain,),
            name=f"tgc-ask-{request_id}",
            daemon=True,
        )
        with chain.lock:
            chain.driver = driver
        driver.start()
        return chain

    # -- motor de la cadena ---------------------------------------------
    def _run_ask_chain(self, chain: _AskChain) -> None:
        try:
            while True:
                with chain.lock:
                    if chain.done:
                        return
                    if chain.finalizing:
                        chain.done_event.wait(1.0)
                        return
                    cancel_requested = chain.cancel_requested
                    cancelled_at = chain.cancelled_at
                    slot = (
                        chain.questions[chain.index]
                        if 0 <= chain.index < len(chain.questions)
                        else None
                    )
                if self._stop.is_set():
                    self._finalize_chain(
                        chain,
                        status="cancelled",
                        error="el daemon se está apagando",
                        cancelled_at=(
                            slot.index
                            if slot is not None
                            else max(0, len(chain.questions) - 1)
                        ),
                    )
                    return
                if cancel_requested:
                    self._finalize_chain(
                        chain,
                        status="cancelled",
                        error="cancelada por el usuario",
                        cancelled_at=(
                            cancelled_at
                            if cancelled_at is not None
                            else (slot.index if slot is not None else 0)
                        ),
                    )
                    return
                if slot is None:
                    self._finalize_chain(chain, status="answered")
                    return
                deadline = chain.effective_deadline()
                current = now()
                if (
                    deadline is not None
                    and current >= deadline
                    and slot.status == "pending"
                ):
                    self._ensure_slot_timeout(chain, slot)
                    continue
                wait_for = 0.25
                if deadline is not None:
                    wait_for = max(0.02, min(0.25, deadline - current))
                slot.event.wait(wait_for)
                with chain.lock:
                    if chain.done:
                        return
                    slot_status = slot.status
                if slot_status == "pending":
                    continue
                if slot_status == "answered":
                    self._emit_answered_event(chain, slot)
                    note = self._slot_answer_note(slot)
                    if note:
                        self._edit_slot_note(chain, slot, note)
                    with chain.lock:
                        if chain.done:
                            return
                        chain.index += 1
                        next_slot = (
                            chain.questions[chain.index]
                            if chain.index < len(chain.questions)
                            else None
                        )
                        cancel_now = chain.cancel_requested
                        cancelled_at = chain.cancelled_at
                    self._persist_chain(chain)
                    if cancel_now:
                        self._finalize_chain(
                            chain,
                            status="cancelled",
                            error="cancelada por el usuario",
                            cancelled_at=(
                                cancelled_at
                                if cancelled_at is not None
                                else (next_slot.index if next_slot is not None else 0)
                            ),
                        )
                        return
                    if next_slot is None:
                        self._finalize_chain(chain, status="answered")
                        return
                    try:
                        self._send_question(chain, next_slot)
                    except errors.TgcError as exc:
                        self._finalize_chain(
                            chain,
                            status="error",
                            error=(
                                "no se pudo enviar la pregunta siguiente: "
                                f"{crypto.redact(str(exc))}"
                            ),
                        )
                        return
                    with chain.lock:
                        if chain.done:
                            return
                    self._persist_chain(chain)
                    continue
                if slot_status == "timeout":
                    self._finalize_chain(
                        chain,
                        status="timeout",
                        error=(
                            slot.result.error
                            if slot.result is not None
                            else "sin respuesta dentro del tiempo límite"
                        ),
                    )
                    return
                if slot_status == "cancelled":
                    self._finalize_chain(
                        chain,
                        status="cancelled",
                        error=(
                            slot.result.error
                            if slot.result is not None
                            else "cancelada por el usuario"
                        ),
                        cancelled_at=slot.index,
                    )
                    return
                self._finalize_chain(
                    chain,
                    status="error",
                    error=(
                        slot.result.error
                        if slot.result is not None
                        else "error en la pregunta"
                    ),
                )
                return
        except Exception:
            log.exception("error inesperado en la cadena de preguntas %s", chain.request_id)
            try:
                self._finalize_chain(
                    chain,
                    status="error",
                    error="error interno en la cadena de preguntas",
                )
            except Exception:  # pragma: no cover - cierre best effort
                log.debug("no se pudo finalizar la cadena", exc_info=True)

    def _ensure_slot_timeout(self, chain: _AskChain, slot: _AskSlot) -> None:
        with chain.lock:
            if chain.done or slot.status != "pending":
                return
            slot.status = "timeout"
            slot.answered_at = None
            slot.result = AskResult(
                status="timeout",
                request_id=chain.request_id,
                question=slot.question.text,
                question_id=slot.question.id or None,
                index=slot.index,
                total=chain.total,
                message_id=slot.message_id,
                started_at=slot.started_at,
                elapsed=max(0.0, now() - slot.started_at),
                error="sin respuesta dentro del tiempo límite",
            )
            slot.event.set()

    def _slot_answered(
        self, chain: _AskChain, slot: _AskSlot, result: AskResult
    ) -> bool:
        with chain.lock:
            if chain.done or chain.finalizing or slot.status != "pending":
                return False
            slot.status = "answered"
            slot.answered_at = result.answered_at or now()
            slot.result = result
            slot.awaiting_text = False
            slot.event.set()
        return True

    def _multi_answers_result(
        self, chain: _AskChain, slot: _AskSlot, event: CallbackEvent
    ) -> AskResult:
        """``AskResult`` de una pregunta respondida con varias respuestas."""
        with chain.lock:
            answers = list(slot.answers)
        question = slot.question
        labels = {option.resolved_value(): option.label for option in question.options}
        only_options = bool(answers) and all(item in labels for item in answers)
        return AskResult(
            status="answered",
            request_id=chain.request_id,
            value=",".join(answers),
            label=(
                ",".join(labels[item] for item in answers) if only_options else None
            ),
            text=(
                "\n".join(answers)
                if answers and not question.options
                else None
            ),
            values=answers,
            by_user_id=event.from_id,
            by_username=event.from_username,
            message_id=slot.message_id,
            started_at=slot.started_at,
            answered_at=now(),
            elapsed=max(0.0, now() - slot.started_at),
            question=question.text,
            question_id=question.id or None,
            index=slot.index,
            total=chain.total,
        )

    def _request_chain_cancel(
        self,
        chain: _AskChain,
        reason: str,
        *,
        cancelled_at: int | None = None,
    ) -> bool:
        with chain.lock:
            if chain.done or chain.finalizing:
                return False
            if cancelled_at is None:
                cancelled_at = (
                    chain.index if chain.index < len(chain.questions) else 0
                )
            chain.cancel_requested = True
            if chain.cancelled_at is None:
                chain.cancelled_at = cancelled_at
            slot = (
                chain.questions[chain.index]
                if 0 <= chain.index < len(chain.questions)
                else None
            )
            if slot is not None and slot.status == "pending":
                slot.status = "cancelled"
                slot.result = AskResult(
                    status="cancelled",
                    request_id=chain.request_id,
                    question=slot.question.text,
                    question_id=slot.question.id or None,
                    index=slot.index,
                    total=chain.total,
                    message_id=slot.message_id,
                    started_at=slot.started_at,
                    answered_at=now(),
                    elapsed=max(0.0, now() - slot.started_at),
                    error=reason,
                )
                slot.event.set()
        self._finalize_chain(
            chain,
            status="cancelled",
            error=reason,
            cancelled_at=cancelled_at,
        )
        return True

    def _build_final_result(
        self,
        chain: _AskChain,
        *,
        status: str,
        error: str | None,
        cancelled_at: int | None,
    ) -> AskResult:
        responses: list[AskResult] = [
            slot.result
            for slot in chain.questions
            if slot.status == "answered" and slot.result is not None
        ]
        if status in ("timeout", "error"):
            terminal = next(
                (
                    slot.result
                    for slot in chain.questions
                    if slot.status == status and slot.result is not None
                ),
                None,
            )
            if terminal is None:
                terminal = next(
                    (
                        slot.result
                        for slot in chain.questions
                        if slot.status in ("timeout", "error")
                        and slot.result is not None
                    ),
                    None,
                )
            if terminal is not None and terminal not in responses:
                responses.append(terminal)
        responses.sort(key=lambda item: item.index if item.index is not None else 0)
        first = responses[0] if responses else None
        first_question = chain.questions[0].question if chain.questions else None
        return AskResult(
            status=status,
            request_id=chain.request_id,
            value=first.value if first is not None else None,
            label=first.label if first is not None else None,
            text=first.text if first is not None else None,
            values=list(first.values) if first is not None else [],
            by_user_id=first.by_user_id if first is not None else None,
            by_username=first.by_username if first is not None else None,
            message_id=(
                chain.questions[0].message_id if chain.questions else None
            ),
            started_at=chain.started_at,
            answered_at=first.answered_at if first is not None else None,
            elapsed=max(0.0, now() - chain.started_at),
            error=error,
            question=(
                first.question
                if first is not None and first.question
                else (first_question.text if first_question is not None else None)
            ),
            question_id=(
                first.question_id
                if first is not None and first.question_id
                else (
                    (first_question.id or None)
                    if first_question is not None
                    else None
                )
            ),
            index=first.index if first is not None else 0,
            total=chain.total,
            responses=responses,
            cancelled_at=cancelled_at if status == "cancelled" else None,
        )

    def _append_chain_event(
        self, chain: _AskChain, event: str, data: dict[str, Any]
    ) -> None:
        with chain.events_cv:
            chain.events.append((event, data))
            chain.events_cv.notify_all()

    def _answered_event_data(
        self, chain: _AskChain, slot: _AskSlot, result: AskResult
    ) -> dict[str, Any]:
        payload = to_dict(result)
        payload.update(
            {
                "request_id": chain.request_id,
                "total": chain.total,
                "status": result.status,
                "question": slot.question.text,
                "question_id": slot.question.id or None,
                "index": slot.index,
                "message_id": slot.message_id,
            }
        )
        return payload

    def _emit_answered_event(self, chain: _AskChain, slot: _AskSlot) -> None:
        if slot.result is None:
            return
        self._append_chain_event(
            chain, "answered", self._answered_event_data(chain, slot, slot.result)
        )

    def _slot_answer_note(self, slot: _AskSlot) -> str | None:
        result = slot.result
        if result is None or result.status != "answered":
            return None
        locale = self.settings.ui.locale
        if result.label:
            return _t(locale, "ask_answered_note", label=result.label)
        if result.values:
            shown = ", ".join(str(value) for value in result.values)
            return _t(locale, "ask_answered_note", label=shown)
        if result.text:
            return _t(locale, "ask_answered_note", label=str(result.text)[:200])
        if result.value is not None:
            return _t(locale, "ask_answered_note", label=str(result.value)[:200])
        return _t(locale, "ask_answered_text_note")

    def _edit_slot_note(self, chain: _AskChain, slot: _AskSlot, note: str | None) -> None:
        if note is None or slot.message_id is None:
            return
        body = slot.body or slot.question.text
        text = f"{body}\n\n{note}"[:MAX_MESSAGE_LEN]
        try:
            self.api.edit_message_text(
                chain.chat_id,
                int(slot.message_id),
                text,
                parse_mode=None,
                reply_markup={"inline_keyboard": []},
            )
        except errors.TgcError as exc:
            log.debug(
                "no se pudo editar el mensaje de la pregunta: %s",
                crypto.redact(str(exc)),
            )

    def _finalize_chain(
        self,
        chain: _AskChain,
        *,
        status: str,
        error: str | None = None,
        cancelled_at: int | None = None,
    ) -> None:
        with chain.lock:
            if chain.done or chain.finalizing:
                return
            # ``finalizing`` evita dobles finalizaciones sin publicar ``done``
            # antes de tiempo (los consumidores de ``_op_ask`` se despiertan con
            # ``chain.done`` y no deben ver el stream vacio).
            chain.finalizing = True
            chain.status = status
            chain.error = error
            if cancelled_at is not None:
                chain.cancelled_at = cancelled_at
            slot = (
                chain.questions[chain.index]
                if 0 <= chain.index < len(chain.questions)
                else None
            )
            if slot is not None and slot.status == "pending":
                slot_status = (
                    status
                    if status in ("timeout", "cancelled")
                    else "error"
                )
                slot.status = slot_status
                slot.answered_at = None
                slot.result = AskResult(
                    status=slot_status,
                    request_id=chain.request_id,
                    question=slot.question.text,
                    question_id=slot.question.id or None,
                    index=slot.index,
                    total=chain.total,
                    message_id=slot.message_id,
                    started_at=slot.started_at,
                    elapsed=max(0.0, now() - slot.started_at),
                    error=error,
                )
                slot.event.set()
            result = self._build_final_result(
                chain,
                status=status,
                error=error,
                cancelled_at=chain.cancelled_at,
            )
            chain.result = result
            result_dict = to_dict(result)
            terminal_slot = slot
        # 1) Persistir el resultado ANTES de publicar ``done``: asi
        #    ``ask_result``/``tgc wait`` lo encuentran apenas reciben el evento.
        with self._asks_lock:
            self._asks.pop(chain.request_id, None)
            self._results[chain.request_id] = result_dict
            self._trim_results_locked()
            self._state.setdefault("asks", {})[chain.request_id] = self._chain_record(
                chain, result_dict
            )
            msg_map = self._state.get("msg_map")
            if isinstance(msg_map, dict):
                for candidate in chain.questions:
                    if candidate.message_id is not None:
                        msg_map.pop(str(candidate.message_id), None)
        self._save_state()
        # 2) Encolar los eventos terminales ANTES del trabajo lento (editar el
        #    mensaje por la Bot API, escribir historial).
        if status == "timeout":
            self._append_chain_event(
                chain,
                Evt.TIMEOUT,
                {
                    "request_id": chain.request_id,
                    "status": "timeout",
                    "index": (
                        terminal_slot.index if terminal_slot is not None else 0
                    ),
                    "question_id": (
                        terminal_slot.question.id or None
                        if terminal_slot is not None
                        else None
                    ),
                    "total": chain.total,
                },
            )
        elif status == "cancelled":
            self._append_chain_event(
                chain,
                Evt.CANCELLED,
                {
                    "request_id": chain.request_id,
                    "status": "cancelled",
                    "cancelled_at": (
                        terminal_slot.index
                        if terminal_slot is not None
                        else (cancelled_at if cancelled_at is not None else 0)
                    ),
                    "total": chain.total,
                },
            )
        self._append_chain_event(chain, Evt.DONE, result_dict)
        # 3) Recien ahora se marca ``done`` (y se despierta a quien espera el
        #    resultado): el stream ya tiene su evento final encolado.
        with chain.lock:
            chain.finalizing = False
            chain.done = True
            chain.done_event.set()
        # 4) Trabajo lento / best-effort: editar el mensaje de la pregunta
        #    cancelada o vencida y auditar la cadena.
        if (
            terminal_slot is not None
            and terminal_slot.status in ("timeout", "cancelled")
        ):
            locale = self.settings.ui.locale
            note = (
                _t(locale, "ask_timeout_note")
                if terminal_slot.status == "timeout"
                else _t(locale, "ask_cancelled_note")
            )
            self._edit_slot_note(chain, terminal_slot, note)
        self._append_history(
            HistoryRecord(
                ts=now(),
                direction="out",
                kind="ask",
                chat_id=chain.chat_id,
                message_id=chain.questions[0].message_id if chain.questions else None,
                request_id=chain.request_id,
                text="\n".join(slot.question.text for slot in chain.questions),
                ok=status == "answered",
                error=error,
                meta={
                    "status": status,
                    "questions": chain.total,
                    "answered": sum(
                        1 for candidate in chain.questions
                        if candidate.status == "answered"
                    ),
                    "cancelled_at": chain.cancelled_at,
                    "values": [
                        candidate.result.value
                        for candidate in chain.questions
                        if candidate.result is not None
                    ],
                },
            )
        )

    def _chain_record(
        self, chain: _AskChain, result_dict: dict[str, Any] | None
    ) -> dict[str, Any]:
        with chain.lock:
            questions: list[dict[str, Any]] = []
            for slot in chain.questions:
                questions.append(
                    {
                        "id": slot.question.id,
                        "text": slot.question.text,
                        "header": slot.question.header,
                        "options": [to_dict(option) for option in slot.question.options],
                        "allow_free_text": slot.question.allow_free_text,
                        "multi": slot.question.multi,
                        "timeout": slot.question.timeout,
                        "allow_cancel": slot.allow_cancel,
                        "message_id": slot.message_id,
                        "status": slot.status,
                        "values": list(slot.values),
                        "mode": slot.mode,
                        "answers": list(slot.answers),
                        "index": slot.index,
                    }
                )
            responses = [
                to_dict(slot.result)
                for slot in chain.questions
                if slot.status == "answered" and slot.result is not None
            ]
            return {
                "request_id": chain.request_id,
                "kind": chain.kind,
                "chat_id": chain.chat_id,
                "index": chain.index,
                "total": chain.total,
                "status": chain.status,
                "error": chain.error,
                "cancelled_at": chain.cancelled_at,
                "created_at": chain.created_at,
                "started_at": chain.started_at,
                "parse_mode": chain.parse_mode,
                "question_timeout": chain.question_timeout,
                "total_deadline": chain.total_deadline,
                "message_id": (
                    chain.questions[0].message_id if chain.questions else None
                ),
                "questions": questions,
                "responses": responses,
                "result": result_dict,
            }

    def _persist_chain(self, chain: _AskChain) -> None:
        with self._asks_lock:
            if chain.done or chain.finalizing:
                return
            self._state.setdefault("asks", {})[chain.request_id] = self._chain_record(
                chain, None
            )
        self._save_state()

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

    # -- interaccion del usuario ----------------------------------------
    def _handle_ask_callback(
        self,
        chain: _AskChain,
        event: CallbackEvent,
        index: int | None,
        action: str,
    ) -> None:
        locale = self.settings.ui.locale
        slot: _AskSlot | None = None
        invalid = False
        with chain.lock:
            if chain.done:
                invalid = True
            else:
                slot = (
                    chain.slot_by_message(event.message_id)
                    if event.message_id
                    else None
                )
                if slot is None:
                    slot = (
                        chain.questions[chain.index]
                        if 0 <= chain.index < len(chain.questions)
                        else None
                    )
                if (
                    slot is None
                    or slot.status != "pending"
                    or chain.index != slot.index
                ):
                    invalid = True
        if invalid or slot is None:
            self._answer_callback_safe(
                event.callback_query_id, _t(locale, "already_answered")
            )
            return
        if index == ASK_INDEX_MULTI or action in ("multi", "multi_answers", "varias"):
            if slot.mode != "single":
                self._answer_callback_safe(
                    event.callback_query_id, _t(locale, "invalid_option")
                )
                return
            with chain.lock:
                slot.mode = "multi"
                slot.answers = []
                slot.awaiting_text = False
            self._answer_callback_safe(
                event.callback_query_id, _t(locale, "ask_multi_entered")
            )
            self._refresh_slot_state(chain, slot)
            return
        if index == ASK_INDEX_ACCEPT or action in ("accept", "accept_send"):
            if slot.mode != "multi":
                self._answer_callback_safe(
                    event.callback_query_id, _t(locale, "invalid_option")
                )
                return
            with chain.lock:
                answers = list(slot.answers)
            if not answers:
                self._answer_callback_safe(
                    event.callback_query_id, _t(locale, "ask_multi_accept_hint")
                )
                return
            self._answer_callback_safe(event.callback_query_id, "✅")
            result = self._multi_answers_result(chain, slot, event)
            self._slot_answered(chain, slot, result)
            return
        if index == ASK_INDEX_BACK or action in ("back", "volver"):
            if slot.mode != "multi":
                self._answer_callback_safe(
                    event.callback_query_id, _t(locale, "invalid_option")
                )
                return
            with chain.lock:
                count = len(slot.answers)
                if count:
                    slot.mode = "confirm"
                else:
                    slot.mode = "single"
            if count:
                self._answer_callback_safe(
                    event.callback_query_id,
                    _t(locale, "ask_multi_back_confirm", count=count),
                    show_alert=True,
                )
            else:
                self._answer_callback_safe(
                    event.callback_query_id,
                    _t(locale, "ask_multi_back_no_answers"),
                )
            self._refresh_slot_state(chain, slot)
            return
        if index == ASK_INDEX_DISCARD or action in ("discard", "descartar"):
            if slot.mode != "confirm":
                self._answer_callback_safe(
                    event.callback_query_id, _t(locale, "invalid_option")
                )
                return
            with chain.lock:
                slot.answers = []
                slot.mode = "single"
            self._answer_callback_safe(
                event.callback_query_id, _t(locale, "ask_multi_discarded")
            )
            self._refresh_slot_state(chain, slot)
            return
        if index == ASK_INDEX_STAY or action in ("stay", "seguir"):
            if slot.mode != "confirm":
                self._answer_callback_safe(
                    event.callback_query_id, _t(locale, "invalid_option")
                )
                return
            with chain.lock:
                slot.mode = "multi"
            self._answer_callback_safe(
                event.callback_query_id, _t(locale, "ask_multi_stay_hint")
            )
            self._refresh_slot_state(chain, slot)
            return
        if action in ("done", "send", "listo") or index == ASK_INDEX_DONE:
            if not slot.question.multi:
                self._answer_callback_safe(
                    event.callback_query_id, _t(locale, "invalid_option")
                )
                return
            with chain.lock:
                values = list(slot.values)
            if not values:
                self._answer_callback_safe(
                    event.callback_query_id, _t(locale, "listo_hint")
                )
                return
            self._answer_callback_safe(event.callback_query_id, "✅")
            result = AskResult(
                status="answered",
                request_id=chain.request_id,
                value=",".join(values),
                values=values,
                by_user_id=event.from_id,
                by_username=event.from_username,
                message_id=slot.message_id,
                started_at=slot.started_at,
                answered_at=now(),
                elapsed=max(0.0, now() - slot.started_at),
                question=slot.question.text,
                question_id=slot.question.id or None,
                index=slot.index,
                total=chain.total,
            )
            self._slot_answered(chain, slot, result)
            return
        if index == ASK_INDEX_CANCEL or action in ("cancel", "cancelar"):
            if not slot.allow_cancel:
                self._answer_callback_safe(
                    event.callback_query_id, _t(locale, "ask_cancel_unavailable")
                )
                return
            self._answer_callback_safe(event.callback_query_id, "✖")
            self._request_chain_cancel(
                chain,
                "cancelada por el usuario",
                cancelled_at=slot.index,
            )
            return
        if index == ASK_INDEX_TEXT or action in ("text", "otra", "other"):
            with chain.lock:
                slot.awaiting_text = True
            self._answer_callback_safe(
                event.callback_query_id, _t(locale, "ask_other_prompt")
            )
            return
        if index is None or index < 0 or index >= len(slot.question.options):
            self._answer_callback_safe(
                event.callback_query_id, _t(locale, "invalid_option")
            )
            return
        option = slot.question.options[index]
        if slot.mode == "multi":
            with chain.lock:
                resolved = option.resolved_value()
                if resolved in slot.answers:
                    slot.answers.remove(resolved)
                    selected = False
                else:
                    slot.answers.append(resolved)
                    selected = True
            self._answer_callback_safe(
                event.callback_query_id,
                _t(locale, "selected" if selected else "deselected", label=option.display()),
            )
            self._refresh_slot_state(chain, slot)
            return
        if slot.mode == "confirm":
            self._answer_callback_safe(
                event.callback_query_id, _t(locale, "invalid_option")
            )
            return
        if slot.question.multi:
            with chain.lock:
                resolved = option.resolved_value()
                if resolved in slot.values:
                    slot.values.remove(resolved)
                    selected = False
                else:
                    slot.values.append(resolved)
                    selected = True
                current_values = list(slot.values)
            self._answer_callback_safe(
                event.callback_query_id,
                _t(locale, "selected" if selected else "deselected", label=option.display()),
            )
            self._refresh_multi_keyboard(chain, slot, current_values)
            return
        self._answer_callback_safe(
            event.callback_query_id, _t(locale, "choose", label=option.display())
        )
        result = AskResult(
            status="answered",
            request_id=chain.request_id,
            value=option.resolved_value(),
            label=option.label,
            by_user_id=event.from_id,
            by_username=event.from_username,
            message_id=slot.message_id,
            started_at=slot.started_at,
            answered_at=now(),
            elapsed=max(0.0, now() - slot.started_at),
            question=slot.question.text,
            question_id=slot.question.id or None,
            index=slot.index,
            total=chain.total,
        )
        self._slot_answered(chain, slot, result)

    def _refresh_multi_keyboard(
        self, chain: _AskChain, slot: _AskSlot, selected: Sequence[str]
    ) -> None:
        if slot.message_id is None:
            return
        self._edit_reply_markup_safe(
            chain.chat_id,
            int(slot.message_id),
            self._question_keyboard(chain, slot, selected=selected),
        )

    def _refresh_slot_state(self, chain: _AskChain, slot: _AskSlot) -> None:
        """Reedita el mensaje de la pregunta con el estado actual (mismo mensaje)."""
        if slot.message_id is None:
            return
        with chain.lock:
            body, keyboard = self._compose_question(chain, slot)
            slot.body = body
        try:
            self.api.edit_message_text(
                chain.chat_id,
                int(slot.message_id),
                body[:MAX_MESSAGE_LEN],
                parse_mode=None,
                reply_markup=keyboard,
            )
        except errors.TgcError as exc:
            log.debug(
                "no se pudo actualizar el estado de la pregunta: %s",
                crypto.redact(str(exc)),
            )

    def _resolve_ask_by_text(self, inbound: InboundMessage) -> bool:
        raw_text = (inbound.text or inbound.caption or "").strip()
        if not raw_text:
            return False
        normalized = raw_text.lower()
        with self._asks_lock:
            chains = [
                chain
                for chain in self._asks.values()
                if not chain.done
                and not chain.finalizing
                and int(chain.chat_id) == int(inbound.chat_id)
            ]
        if not chains:
            return False
        if normalized in ("cancelar", "cancel", "/cancel"):
            targets: list[_AskChain] = []
            if inbound.reply_to_message_id:
                for chain in chains:
                    if chain.slot_by_message(inbound.reply_to_message_id) is not None:
                        targets = [chain]
                        break
            if not targets:
                targets = chains
            for chain in targets:
                current = chain.current_slot()
                self._request_chain_cancel(
                    chain,
                    "cancelada por el usuario",
                    cancelled_at=current.index if current is not None else chain.index,
                )
            return True
        target_chain: _AskChain | None = None
        target_slot: _AskSlot | None = None
        if inbound.reply_to_message_id:
            matched_chain: _AskChain | None = None
            matched_slot: _AskSlot | None = None
            for chain in chains:
                slot = chain.slot_by_message(inbound.reply_to_message_id)
                if slot is not None:
                    matched_chain, matched_slot = chain, slot
                    break
            if matched_chain is not None:
                current = matched_chain.current_slot()
                if current is None:
                    return False
                # Citar la pregunta abierta (o, si hay una sola cadena activa,
                # citar cualquiera de sus mensajes) responde la pregunta actual.
                if matched_slot is current or len(chains) == 1:
                    target_chain, target_slot = matched_chain, current
            elif len(chains) == 1:
                # Con una sola pregunta abierta, citar cualquier otro mensaje del
                # chat tambien vale como respuesta (el usuario puede responder
                # desde un informe, una captura o un mensaje anterior).
                target_chain = chains[0]
                target_slot = target_chain.current_slot()
            if target_chain is None or target_slot is None:
                return False
        elif len(chains) == 1:
            chain = chains[0]
            slot = chain.current_slot()
            if slot is None:
                return False
            target_chain, target_slot = chain, slot
        else:
            return False
        if target_chain is None or target_slot is None:
            return False
        if target_slot.mode == "confirm":
            # Mientras se confirma el descarte solo valen los botones (o cancelar).
            return True
        if target_slot.mode == "multi":
            with target_chain.lock:
                if (
                    target_chain.done
                    or target_chain.finalizing
                    or target_slot.status != "pending"
                ):
                    return False
                target_slot.answers.append(raw_text)
                target_slot.awaiting_text = False
            self._refresh_slot_state(target_chain, target_slot)
            return True
        allowed = target_slot.question.allow_free_text or target_slot.awaiting_text
        if not allowed:
            with target_chain.lock:
                first_hint = not target_slot.hint_sent
                target_slot.hint_sent = True
            if first_hint:
                self._send_quick_text(
                    inbound.chat_id, _t(self.settings.ui.locale, "ask_text_hint")
                )
            return True
        values = [raw_text] if target_slot.question.multi else []
        result = AskResult(
            status="answered",
            request_id=target_chain.request_id,
            value=raw_text,
            text=raw_text,
            values=values,
            by_user_id=inbound.from_id,
            by_username=inbound.from_username,
            message_id=target_slot.message_id,
            started_at=target_slot.started_at,
            answered_at=now(),
            elapsed=max(0.0, now() - target_slot.started_at),
            question=target_slot.question.text,
            question_id=target_slot.question.id or None,
            index=target_slot.index,
            total=target_chain.total,
        )
        return self._slot_answered(target_chain, target_slot, result)

    def _cancel_chat_asks(self, chat_id: int) -> int:
        with self._asks_lock:
            chains = [
                chain
                for chain in self._asks.values()
                if not chain.done
                and not chain.finalizing
                and int(chain.chat_id) == int(chat_id)
            ]
        cancelled = 0
        for chain in chains:
            current = chain.current_slot()
            if self._request_chain_cancel(
                chain,
                "cancelada por el usuario",
                cancelled_at=current.index if current is not None else chain.index,
            ):
                cancelled += 1
        return cancelled

    def _cancel_all_pending(self, reason: str) -> None:
        with self._asks_lock:
            chains = [
                chain
                for chain in self._asks.values()
                if not chain.done and not chain.finalizing
            ]
        for chain in chains:
            current = chain.current_slot()
            self._finalize_chain(
                chain,
                status="cancelled",
                error=reason,
                cancelled_at=current.index if current is not None else chain.index,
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
                    previous_responses = [
                        AskResult.from_dict(raw)
                        for raw in record.get("responses") or []
                        if isinstance(raw, Mapping)
                    ]
                    index = int(record.get("index") or 0)
                    first = previous_responses[0] if previous_responses else None
                    question_text: str | None = None
                    questions_raw = record.get("questions")
                    if (
                        isinstance(questions_raw, list)
                        and questions_raw
                        and isinstance(questions_raw[0], Mapping)
                    ):
                        raw_text = questions_raw[0].get("text")
                        if raw_text:
                            question_text = str(raw_text)
                    error = "el daemon se reinició antes de recibir la respuesta"
                    result = AskResult(
                        status="cancelled",
                        request_id=str(request_id),
                        value=first.value if first is not None else None,
                        label=first.label if first is not None else None,
                        text=first.text if first is not None else None,
                        values=list(first.values) if first is not None else [],
                        message_id=record.get("message_id"),
                        started_at=float(record.get("started_at") or 0.0),
                        elapsed=None,
                        error=error,
                        question=(
                            first.question if first is not None else question_text
                        ),
                        question_id=first.question_id if first is not None else None,
                        index=index,
                        total=record.get("total"),
                        responses=previous_responses,
                        cancelled_at=index,
                    )
                    record["status"] = "cancelled"
                    record["error"] = error
                    record["cancelled_at"] = index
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
    def _download_files(
        self, inbound: InboundMessage, *, max_bytes: int | None = None
    ) -> None:
        security = self.settings.security
        if max_bytes is None:
            try:
                max_bytes = int(security.max_download_mb) * 1024 * 1024
            except (TypeError, ValueError):
                max_bytes = 20 * 1024 * 1024
        else:
            max_bytes = int(max_bytes)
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
    # Cola de mensajes del owner (v1.4)
    # ------------------------------------------------------------------
    @staticmethod
    def _public_message(item: Mapping[str, Any]) -> dict[str, Any]:
        """Copia publica de una entrada de la cola (sin mutar el estado)."""
        entry = dict(item)
        entry["files"] = [
            dict(file)
            for file in item.get("files") or []
            if isinstance(file, Mapping)
        ]
        entry["unread"] = not bool(item.get("read"))
        return entry

    def _reply_context(self, reply_to_message_id: int | None) -> dict[str, Any] | None:
        """Contexto de una respuesta: a qué mensaje (y texto) respondió el owner."""
        if not reply_to_message_id:
            return None
        wanted = int(reply_to_message_id)
        context: dict[str, Any] = {
            "message_id": wanted,
            "text": None,
            "direction": None,
        }
        try:
            for record in reversed(self._history.tail(500)):
                if record.message_id is not None and int(record.message_id) == wanted:
                    context["text"] = record.text
                    context["direction"] = record.direction
                    break
        except Exception:  # pragma: no cover - el historial nunca rompe el flujo
            log.debug("no se pudo resolver el contexto de la respuesta", exc_info=True)
        if context["text"] is None:
            with self._message_cv:
                messages = self._state.get("messages")
                if isinstance(messages, list):
                    for item in reversed(messages):
                        if not isinstance(item, dict):
                            continue
                        if item.get("message_id") == wanted:
                            context["text"] = item.get("text")
                            context["direction"] = "in"
                            break
        return context

    def _capture_inbound_message(
        self, inbound: InboundMessage
    ) -> dict[str, Any] | None:
        """Encola un mensaje del owner para que el agente lo reciba después.

        Se llama solo con mensajes que no consumió un ``ask``/``menu`` ni un
        comando del bot. Persiste texto/caption, adjuntos y contexto de reply.
        """
        text = (inbound.text or inbound.caption or "").strip()
        files: list[dict[str, Any]] = []
        for item in inbound.files[:MESSAGE_FILE_MAX]:
            files.append(
                {
                    "kind": item.kind,
                    "name": item.file_name,
                    "mime": item.mime_type,
                    "size": item.file_size,
                    "path": item.local_path,
                    "download_error": item.download_error,
                }
            )
        if not text and not files:
            return None
        message_id = int(inbound.message_id or 0)
        raw_id = (
            f"msg-{inbound.chat_id}-{message_id}"
            if message_id
            else f"msg-{inbound.chat_id}-{new_rid(6)}"
        )
        entry = {
            "id": raw_id,
            "type": "message",
            "kind": "message",
            "message_id": message_id,
            "chat_id": inbound.chat_id,
            "text": text[:MESSAGE_TEXT_MAX],
            "truncated": len(text) > MESSAGE_TEXT_MAX,
            "files": files,
            "reply_to": self._reply_context(inbound.reply_to_message_id),
            "received_at": now(),
            "from_id": inbound.from_id,
            "from_username": inbound.from_username,
            "read": False,
        }
        with self._message_cv:
            messages = self._state.get("messages")
            if not isinstance(messages, list):
                messages = []
                self._state["messages"] = messages
            # Reintento del mismo update (p. ej. tras un reinicio): no duplicar.
            if any(
                isinstance(existing, dict) and existing.get("id") == raw_id
                for existing in messages
            ):
                return None
            messages.append(entry)
            del messages[:-MESSAGE_QUEUE_MAX]
            self._message_cv.notify_all()
        self._save_state()
        log.debug("mensaje del owner encolado: %s", raw_id)
        return entry

    def _messages_snapshot(self) -> list[dict[str, Any]]:
        with self._message_cv:
            messages = self._state.get("messages")
            return [
                self._public_message(item)
                for item in (messages if isinstance(messages, list) else [])
                if isinstance(item, dict)
            ]

    def _unread_count(self) -> int:
        return sum(1 for item in self._messages_snapshot() if item.get("unread"))

    def _mark_message_read(self, raw_id: str) -> dict[str, Any] | None:
        """Marca leído un mensaje de la cola y lo devuelve (o ``None``)."""
        changed = False
        snapshot: dict[str, Any] | None = None
        with self._message_cv:
            messages = self._state.get("messages")
            for item in messages if isinstance(messages, list) else []:
                if not isinstance(item, dict):
                    continue
                if str(item.get("id")) != raw_id:
                    continue
                changed = not bool(item.get("read"))
                item["read"] = True
                snapshot = self._public_message(item)
                break
        if changed:
            self._save_state()
        return snapshot

    def _take_next_unread_message(self) -> dict[str, Any] | None:
        """Siguiente mensaje sin leer (orden de llegada); lo marca leído."""
        snapshot: dict[str, Any] | None = None
        with self._message_cv:
            messages = self._state.get("messages")
            for item in messages if isinstance(messages, list) else []:
                if not isinstance(item, dict) or item.get("read"):
                    continue
                item["read"] = True
                snapshot = self._public_message(item)
                break
        if snapshot is not None:
            self._save_state()
        return snapshot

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

    def _answer_callback_safe(
        self,
        callback_id: str,
        text: str | None,
        *,
        show_alert: bool = False,
    ) -> None:
        if not callback_id:
            return
        try:
            self.api.answer_callback_query(
                callback_id, text=text, show_alert=show_alert
            )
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
        payload = to_dict(self.status())
        payload["unread_messages"] = self._unread_count()
        payload["app"] = self._app_status()
        return payload

    # ------------------------------------------------------------------
    # Mini app (v1.2): servidor web y formularios
    # ------------------------------------------------------------------
    def _start_configured_app(self) -> None:
        """Arranca el servidor web si ``miniapp.json`` tiene una configuracion.

        Aunque la mini app aun no este verificada, mantener el servidor abierto
        permite que al abrir la URL desde Telegram (despues de registrarla en
        BotFather) el ``initData`` firmado la inicialice automaticamente. El
        codigo de 4 digitos en memoria no sobrevive al reinicio; en ese caso el
        owner puede volver a ejecutar ``tgc setup-app`` o abrir desde Telegram.
        """
        try:
            from . import miniapp
        except Exception as exc:  # pragma: no cover - paquete incompleto
            self._app_error = crypto.redact(str(exc))
            return
        try:
            cfg = miniapp.load_config(self.paths)
            if not cfg.configured:
                return
            with self._app_lock:
                if self._app_server is not None and self._app_server.started:
                    return
                if cfg.scheme == "https" and cfg.tls_auto:
                    cert_warnings = self._provision_auto_certificate(
                        cfg, renew_days=20.0
                    )
                    if cert_warnings:
                        log.warning(
                            "certificado HTTPS de la mini app: %s",
                            "; ".join(cert_warnings),
                        )
                server = self._new_app_server(cfg)
                server.start()
                self._app_server = server
                self._app_error = None
                try:
                    miniapp.save_config(self.paths, server.config)
                except Exception as exc:  # pragma: no cover - disco
                    log.warning("no se pudo guardar miniapp.json: %s", exc)
                if server.config.available:
                    log.info("mini app disponible en %s", server.config.public_url)
                else:
                    log.info(
                        "servidor de mini app pendiente de inicializacion en %s",
                        server.config.public_url,
                    )
        except Exception as exc:
            self._app_error = crypto.redact(str(exc))
            log.warning("no se pudo iniciar la mini app: %s", self._app_error)

    def _stop_app_server(self) -> None:
        with self._app_lock:
            server = self._app_server
            self._app_server = None
            if server is not None:
                try:
                    server.stop()
                except Exception:  # pragma: no cover - cierre best effort
                    log.debug("error cerrando la mini app", exc_info=True)

    def _app_telegram_token(self) -> str | None:
        """Token del bot (descifrado en memoria) para validar initData de Telegram."""
        if self.link is None or not self.link.token_enc:
            return None
        try:
            return crypto.decrypt_secret(self.paths, self.link.token_enc)
        except Exception:
            log.warning(
                "no se pudo obtener el token del bot para la inicializacion de la mini app",
                exc_info=True,
            )
            return None

    def _app_owner_user_id(self) -> int | None:
        owner = self.link.owner if self.link is not None else None
        if owner is None or owner.user_id is None:
            return None
        try:
            return int(owner.user_id)
        except (TypeError, ValueError):
            return None

    def _new_app_server(self, cfg: Any, **kwargs: Any) -> Any:
        from . import miniapp

        return miniapp.MiniAppServer(
            self.paths,
            cfg,
            settings=self.settings,
            bot_token_provider=self._app_telegram_token,
            owner_user_id=self._app_owner_user_id(),
            **kwargs,
        )

    def _provision_auto_certificate(
        self,
        cfg: Any,
        *,
        email: str | None = None,
        renew_days: float = 30.0,
    ) -> list[str]:
        """Obtiene/reutiliza el certificado ACME y actualiza ``cfg`` en memoria."""
        from . import acme

        info = acme.ensure_certificate(
            self.paths,
            cfg.public_host,
            email=email,
            renew_days=renew_days,
        )
        cfg.tls_cert = str(info["cert"])
        cfg.tls_key = str(info["key"])
        cfg.cert_expires_at = info.get("not_after")
        cfg.updated_at = now()
        return [str(item) for item in info.get("warnings") or []]

    def _app_renew_loop(self) -> None:
        # La renovación real solo ocurre cuando faltan <=20 días; el resto de
        # las pasadas es una lectura de metadatos sin red.
        while not self._stop.wait(12 * 3600):
            try:
                self._renew_auto_certificate()
            except Exception:
                log.warning("falló la revisión del certificado HTTPS de la mini app", exc_info=True)

    def _renew_auto_certificate(self) -> None:
        from . import acme, miniapp

        with self._app_lock:
            cfg = miniapp.load_config(self.paths)
            if not (
                cfg.available
                and cfg.scheme == "https"
                and cfg.tls_auto
                and cfg.public_host
            ):
                return
            current = acme.certificate_info(cfg.tls_cert) if cfg.tls_cert else None
            if current is not None and float(current.get("days_left") or 0.0) > 20.0:
                return
            old_server = self._app_server
            old_cfg = (
                old_server.config.copy()
                if old_server is not None
                else cfg.copy()
            )
            if old_server is not None:
                self._app_server = None
                old_server.stop()
            try:
                cert_warnings = self._provision_auto_certificate(cfg, renew_days=20.0)
                if cert_warnings:
                    log.warning(
                        "certificado HTTPS de la mini app: %s",
                        "; ".join(cert_warnings),
                    )
                miniapp.save_config(self.paths, cfg)
                server = self._new_app_server(cfg)
                server.start()
                self._app_server = server
                self._app_error = None
                log.info("certificado HTTPS de la mini app vigente/renovado")
            except Exception as exc:
                self._app_error = crypto.redact(str(exc))
                log.warning(
                    "no se pudo renovar el certificado HTTPS de la mini app: %s",
                    self._app_error,
                )
                if old_cfg.available:
                    try:
                        restored = self._new_app_server(old_cfg)
                        restored.start()
                        self._app_server = restored
                    except Exception:
                        self._app_server = None
                        log.warning(
                            "no se pudo restaurar la mini app tras fallo de renovación",
                            exc_info=True,
                        )

    def _app_status(self) -> dict[str, Any]:
        from . import miniapp

        server = self._app_server
        info = server.verification_info() if server is not None else {}
        return miniapp.summarize(
            self.paths,
            server_running=bool(server is not None and server.started),
            pending=bool(info.get("pending")),
            pending_expires_at=info.get("expires_at"),
            last_error=self._app_error,
        )

    def _app_setup_payload(
        self, server: Any, *, already_available: bool = False
    ) -> dict[str, Any]:
        cfg = server.config
        info = server.verification_info()
        payload: dict[str, Any] = {
            "ok": True,
            "already_available": bool(already_available),
            "available": bool(cfg.available),
            "verified": bool(cfg.available),
            "url": cfg.public_url or None,
            "local_url": cfg.local_url or None,
            "host": cfg.host or None,
            "bind_host": cfg.bind_host or None,
            "port": cfg.port,
            "scheme": cfg.scheme,
            "https": bool(cfg.scheme == "https"),
            "tls_auto": bool(cfg.tls_auto),
            "cert_expires_at": cfg.cert_expires_at,
            "dns_provider": cfg.dns_provider,
            "public_host": cfg.public_host or None,
            "warnings": list(cfg.warnings or []),
            "app": self._app_status(),
        }
        if not cfg.available:
            payload["code"] = server.verification_code
            payload["expires_at"] = info.get("expires_at")
            payload["verification"] = {
                "pending": bool(info.get("pending")),
                "expires_at": info.get("expires_at"),
                "attempts_left": info.get("attempts_left"),
                "max_attempts": info.get("max_attempts"),
            }
        return payload

    def _op_app_setup(self, params: Mapping[str, Any], conn: Any) -> dict[str, Any]:  # noqa: ARG002
        from . import miniapp

        payload = dict(params or {})
        reconfig_keys = (
            "host",
            "port",
            "tls_cert",
            "tls_key",
            "auto_tls",
            "dns_provider",
            "public_host",
            "scheme",
        )
        changing = any(payload.get(key) not in (None, "") for key in reconfig_keys)
        force = bool(payload.get("force"))
        with self._app_lock:
            existing = miniapp.load_config(self.paths)
            if existing.available and not force and not changing:
                if self._app_server is None or not self._app_server.started:
                    server = None
                    try:
                        server = self._new_app_server(existing)
                        server.start()
                        miniapp.save_config(self.paths, server.config)
                        self._app_server = server
                        self._app_error = None
                    except Exception as exc:
                        if server is not None:
                            try:
                                server.stop()
                            except Exception:  # pragma: no cover
                                log.debug("error deteniendo servidor web fallido", exc_info=True)
                        self._app_error = crypto.redact(str(exc))
                        raise miniapp.MiniAppError(
                            f"no se pudo iniciar la mini app: {self._app_error}"
                        ) from exc
                return self._app_setup_payload(
                    self._app_server, already_available=True
                )

            cfg, warnings = miniapp.prepare_setup(payload, existing=existing)
            old_server = self._app_server
            old_cfg = old_server.config.copy() if old_server is not None else None
            if old_server is not None:
                self._app_server = None
                old_server.stop()
            server = None
            try:
                if cfg.scheme == "https" and cfg.tls_auto:
                    cert_warnings = self._provision_auto_certificate(
                        cfg,
                        email=str(payload.get("acme_email") or "") or None,
                        renew_days=30.0,
                    )
                    warnings.extend(cert_warnings)
                cfg.warnings = list(warnings)
                server = self._new_app_server(cfg, verification=True)
                server.start()
                miniapp.save_config(self.paths, server.config)
            except Exception as exc:
                if server is not None:
                    try:
                        server.stop()
                    except Exception:  # pragma: no cover
                        log.debug("error deteniendo servidor web fallido", exc_info=True)
                self._app_error = crypto.redact(str(exc))
                # Si habia una mini app disponible y el nuevo bind fallo, se
                # restaura la anterior para no dejar sin servicio al owner.
                if old_server is not None and old_cfg is not None and old_cfg.configured:
                    try:
                        restored = self._new_app_server(old_cfg)
                        restored.start()
                        miniapp.save_config(self.paths, restored.config)
                        self._app_server = restored
                    except Exception:
                        self._app_server = None
                        log.warning(
                            "no se pudo restaurar la mini app anterior", exc_info=True
                        )
                if isinstance(exc, errors.TgcError):
                    raise
                raise miniapp.MiniAppError(
                    f"no se pudo iniciar la mini app: {self._app_error}"
                ) from exc
            self._app_server = server
            self._app_error = None
            return self._app_setup_payload(server)

    def _op_app_wait(self, params: Mapping[str, Any], conn: Any) -> dict[str, Any]:  # noqa: ARG002
        from . import miniapp

        try:
            timeout = float(params.get("timeout") or 600.0)
        except (TypeError, ValueError):
            raise errors.UsageError("timeout inválido") from None
        timeout = max(0.0, min(3600.0, timeout))
        with self._app_lock:
            server = self._app_server
        if server is None:
            raise miniapp.MiniAppError(
                "No hay una verificación pendiente de la mini app.",
                hint="ejecutá `tgc setup-app` para generar un enlace y un código",
            )
        if server.config.available:
            return self._app_setup_payload(server, already_available=True)
        info = server.verification_info()
        if not info.get("pending"):
            return {
                "ok": True,
                "verified": False,
                "timed_out": True,
                "expired": bool(info.get("expired")),
                "available": False,
                "url": server.config.public_url or None,
                "message": (
                    "El código de verificación expiró; ejecutá `tgc setup-app` de nuevo."
                    if info.get("expired")
                    else "No hay una verificación pendiente."
                ),
            }
        verified = server.wait_verified(timeout)
        if verified:
            return self._app_setup_payload(server)
        info = server.verification_info()
        return {
            "ok": True,
            "verified": False,
            "timed_out": True,
            "expired": bool(info.get("expired")),
            "available": bool(server.config.available),
            "url": server.config.public_url or None,
            "local_url": server.config.local_url or None,
            "expires_at": info.get("expires_at"),
            "message": (
                "El código de verificación expiró; ejecutá `tgc setup-app` de nuevo."
                if info.get("expired")
                else "No se verificó la mini app a tiempo."
            ),
        }

    def _app_server_for_webform(self) -> Any:
        from . import miniapp

        with self._app_lock:
            server = self._app_server
            if server is not None and server.started and server.config.available:
                return server
        self._start_configured_app()
        with self._app_lock:
            server = self._app_server
            if server is not None and server.started and server.config.available:
                return server
        cfg = miniapp.load_config(self.paths)
        if not cfg.available:
            if self._app_server is not None:
                hint = "Verificá primero con el enlace de `tgc setup-app`."
            else:
                hint = "Ejecutá `tgc setup-app` y verificá el código de 4 dígitos."
            raise miniapp.MiniAppError(
                f"La mini app no está asociada todavía. {hint}"
            )
        raise miniapp.MiniAppError(
            f"La mini app está asociada pero no se pudo iniciar: {self._app_error or 'error desconocido'}",
            hint="revisá `tgc logs` o volvé a ejecutar `tgc setup-app`",
        )

    def _op_webform(self, params: Mapping[str, Any], conn: Any) -> dict[str, Any]:  # noqa: ARG002
        from . import webform

        server = self._app_server_for_webform()
        try:
            result = webform.deploy_form(
                self.paths,
                dict(params or {}),
                public_url=server.config.public_url,
                local_url=server.config.local_url,
            )
        except errors.TgcError:
            raise
        except Exception as exc:
            log.exception("error desplegando formulario web")
            raise errors.TgcError(f"no se pudo desplegar el formulario: {exc}") from exc
        result["app_url"] = server.config.public_url
        if result.get("action") in {"create", "update"}:
            self._append_history(
                HistoryRecord(
                    ts=now(),
                    direction="out",
                    kind="webform",
                    request_id=result.get("form_id"),
                    text=str(result.get("title") or result.get("name") or ""),
                    ok=True,
                    meta={
                        "action": result.get("action"),
                        "form_id": result.get("form_id"),
                        "status": result.get("status"),
                    },
                )
            )
        return result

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

    def _op_ask(self, params: Mapping[str, Any], conn: Any) -> Iterator[dict]:
        chain = self._create_ask_chain(params, kind="ask")
        yield {
            "event": Evt.ACCEPTED,
            "data": {
                "request_id": chain.request_id,
                "message_id": (
                    chain.questions[0].message_id if chain.questions else None
                ),
                "index": 0,
                "total": chain.total,
                "chat_id": chain.chat_id,
                "started_at": chain.started_at,
                "timeout": chain.question_timeout,
            },
        }
        cursor = 0
        try:
            while True:
                with chain.events_cv:
                    while len(chain.events) <= cursor and not chain.done:
                        chain.events_cv.wait(0.2)
                    events = list(chain.events)
                    done = chain.done
                if self._connection_gone(conn) and not done:
                    current = chain.current_slot()
                    self._request_chain_cancel(
                        chain,
                        "el cliente que hizo la pregunta se desconectó",
                        cancelled_at=(
                            current.index if current is not None else chain.index
                        ),
                    )
                    continue
                while cursor < len(events):
                    kind, data = events[cursor]
                    cursor += 1
                    if kind == Evt.DONE:
                        yield {"event": Evt.DONE, "data": data}
                        return
                    yield {"event": kind, "data": data}
                if done:
                    # Salvaguarda anti-carrera: si la cadena termino pero el
                    # evento ``done`` aun no estaba en la foto, se emite el
                    # resultado canonico en vez de cerrar el stream sin ``done``.
                    if chain.result is not None:
                        yield {"event": Evt.DONE, "data": to_dict(chain.result)}
                    return
        finally:
            if not chain.done:
                current = chain.current_slot()
                self._request_chain_cancel(
                    chain,
                    "el cliente que hizo la pregunta se desconectó",
                    cancelled_at=current.index if current is not None else chain.index,
                )

    def _op_ask_start(self, params: Mapping[str, Any], conn: Any) -> dict[str, Any]:  # noqa: ARG002
        chain = self._create_ask_chain(params, kind="ask_start", start_only=True)
        deadline = chain.effective_deadline()
        return {
            "request_id": chain.request_id,
            "message_id": (
                chain.questions[0].message_id if chain.questions else None
            ),
            "index": 0,
            "total": chain.total,
            "chat_id": chain.chat_id,
            "timeout": chain.question_timeout,
            "seconds_left": (
                max(0.0, deadline - now()) if deadline is not None else 0.0
            ),
        }

    def _response_event_data(
        self, result: AskResult, *, total: int | None
    ) -> dict[str, Any]:
        data = to_dict(result)
        data.update(
            {
                "request_id": result.request_id,
                "total": total,
                "status": result.status,
            }
        )
        return data

    def _replay_result_events(self, result: AskResult) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        total = result.total
        for response in result.responses:
            if response.status == "answered":
                events.append(
                    {
                        "event": "answered",
                        "data": self._response_event_data(response, total=total),
                    }
                )
        if result.status == "timeout":
            events.append(
                {
                    "event": Evt.TIMEOUT,
                    "data": {
                        "request_id": result.request_id,
                        "status": "timeout",
                        "index": result.index if result.index is not None else 0,
                        "total": total,
                    },
                }
            )
        elif result.status == "cancelled":
            events.append(
                {
                    "event": Evt.CANCELLED,
                    "data": {
                        "request_id": result.request_id,
                        "status": "cancelled",
                        "cancelled_at": (
                            result.cancelled_at
                            if result.cancelled_at is not None
                            else 0
                        ),
                        "total": total,
                    },
                }
            )
        events.append({"event": Evt.DONE, "data": to_dict(result)})
        return events

    def _op_ask_result(self, params: Mapping[str, Any], conn: Any) -> Iterator[dict]:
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
            chain = self._asks.get(request_id)
        if stored is not None:
            result = AskResult.from_dict(stored)
            for event in self._replay_result_events(result):
                yield event
            return
        if chain is None:
            raise errors.UsageError(f"no hay ninguna pregunta con request_id {request_id}")
        while not chain.done:
            if self._stop.is_set():
                break
            if self._connection_gone(conn):
                return
            current = now()
            if local_deadline is not None and current >= local_deadline:
                previous = [
                    slot.result
                    for slot in chain.questions
                    if slot.status == "answered" and slot.result is not None
                ]
                first = previous[0] if previous else None
                result = AskResult(
                    status="timeout",
                    request_id=request_id,
                    value=first.value if first is not None else None,
                    label=first.label if first is not None else None,
                    text=first.text if first is not None else None,
                    values=list(first.values) if first is not None else [],
                    question=first.question if first is not None else None,
                    question_id=first.question_id if first is not None else None,
                    index=(first.index if first is not None else 0),
                    total=chain.total,
                    responses=previous,
                    started_at=chain.started_at,
                    elapsed=max(0.0, current - chain.started_at),
                    error="timeout de espera local",
                )
                for event in self._replay_result_events(result):
                    yield event
                return
            chain.done_event.wait(0.2)
        result = chain.result
        if result is None:
            previous = [
                slot.result
                for slot in chain.questions
                if slot.status == "answered" and slot.result is not None
            ]
            result = AskResult(
                status="timeout",
                request_id=request_id,
                responses=previous,
                total=chain.total,
                error="la cadena terminó sin resultado",
            )
        for event in self._replay_result_events(result):
            yield event

    def _op_cancel(self, params: Mapping[str, Any], conn: Any) -> dict[str, Any]:  # noqa: ARG002
        request_id = str(params.get("request_id") or "").strip()
        if not request_id:
            raise errors.UsageError("falta `request_id`")
        with self._asks_lock:
            chain = self._asks.get(request_id)
        if chain is None or chain.done:
            return {
                "ok": True,
                "cancelled": False,
                "request_id": request_id,
                "cancelled_at": None,
            }
        current = chain.current_slot()
        cancelled_at = current.index if current is not None else chain.index
        cancelled = self._request_chain_cancel(
            chain,
            "cancelada por el usuario",
            cancelled_at=cancelled_at,
        )
        return {
            "ok": True,
            "cancelled": cancelled,
            "request_id": request_id,
            "cancelled_at": cancelled_at if cancelled else None,
        }

    def _op_pending(self, params: Mapping[str, Any], conn: Any) -> dict[str, Any]:  # noqa: ARG002
        current_time = now()
        with self._asks_lock:
            chains = [
                chain
                for chain in self._asks.values()
                if not chain.done and not chain.finalizing
            ]
        items: list[dict[str, Any]] = []
        for chain in chains:
            slot = chain.current_slot()
            if slot is None:
                continue
            deadline = chain.effective_deadline()
            items.append(
                {
                    "request_id": chain.request_id,
                    "kind": chain.kind,
                    "chat_id": chain.chat_id,
                    "message_id": slot.message_id,
                    "text": slot.question.text,
                    "created_at": chain.created_at,
                    "seconds_left": (
                        max(0.0, deadline - current_time)
                        if deadline is not None
                        else 0.0
                    ),
                    "index": slot.index,
                    "total": chain.total,
                    "question_id": slot.question.id or None,
                    "multi": slot.question.multi,
                    "options": len(slot.question.options),
                    "values": list(slot.values),
                }
            )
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
        kind = str(params.get("type") or "all").strip().lower()
        unread_only = bool(params.get("unread"))
        items: list[dict[str, Any]] = []
        if kind in ("all", "messages"):
            for item in self._messages_snapshot():
                if unread_only and not item.get("unread"):
                    continue
                items.append(item)
        # Con --unread solo interesan mensajes: los archivos no tienen estado leído.
        if kind in ("all", "files") and not unread_only:
            with self._state_lock:
                inbox = self._state.get("inbox")
                files = list(inbox) if isinstance(inbox, list) else []
            for item in files:
                if not isinstance(item, Mapping):
                    continue
                entry = dict(item)
                entry["type"] = "file"
                entry.setdefault("unread", False)
                items.append(entry)
        items.sort(key=_item_ts, reverse=True)
        return {
            "items": items[:limit],
            "count": len(items),
            "unread": sum(1 for item in items if item.get("unread")),
        }

    def _op_inbox_get(self, params: Mapping[str, Any], conn: Any) -> dict[str, Any]:  # noqa: ARG002
        raw_id = params.get("id")
        if raw_id in (None, ""):
            raise errors.UsageError("falta `id`")
        wanted = str(raw_id)
        message = self._mark_message_read(wanted)
        if message is not None:
            return {"item": message, "read": True}
        with self._state_lock:
            inbox = self._state.get("inbox")
            items = list(inbox) if isinstance(inbox, list) else []
        for item in reversed(items):
            if isinstance(item, dict) and str(item.get("id")) == wanted:
                entry = dict(item)
                entry["type"] = "file"
                return {"item": entry}
        try:
            index = int(wanted)
        except (TypeError, ValueError):
            index = -1
        if 0 <= index < len(items):
            entry = dict(items[index])
            entry["type"] = "file"
            return {"item": entry}
        raise errors.UsageError(
            f"no se encontró {wanted!r} en la bandeja (mensajes ni archivos)"
        )

    def _op_message_wait(self, params: Mapping[str, Any], conn: Any) -> dict[str, Any]:  # noqa: ARG002
        """Espera (long-poll) el próximo mensaje sin leer del owner."""
        raw_timeout = params.get("timeout")
        timeout = MESSAGE_WAIT_DEFAULT
        if raw_timeout not in (None, ""):
            try:
                timeout = float(raw_timeout)
            except (TypeError, ValueError):
                raise errors.UsageError("`timeout` inválido") from None
            if timeout <= 0:
                raise errors.UsageError("`timeout` debe ser mayor que 0")
            timeout = min(timeout, MESSAGE_WAIT_MAX)
        deadline = time.monotonic() + timeout
        while True:
            item = self._take_next_unread_message()
            if item is not None:
                return {"ok": True, "timed_out": False, "item": item}
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {"ok": True, "timed_out": True, "item": None}
            with self._message_cv:
                self._message_cv.wait(min(remaining, 1.0))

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
        try:
            self._stop_app_server()
        except Exception:  # pragma: no cover
            log.debug("error cerrando la mini app", exc_info=True)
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


def _item_ts(item: Mapping[str, Any]) -> float:
    """Timestamp de orden de una entrada de bandeja (mensajes y archivos)."""
    for key in ("received_at", "ts", "created_at"):
        raw = item.get(key)
        if raw in (None, ""):
            continue
        try:
            return float(raw)
        except (TypeError, ValueError):
            continue
    return 0.0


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
