"""Modelos de datos, constantes y protocolo IPC de telegram-cli.

Este modulo es la INTERFAZ CONGELADA entre todos los modulos del paquete.
Ningun otro modulo redefine estas estructuras; si hace falta un cambio, se
acuerda con el Lead y se actualiza aqui.

Convenciones:
  * Todo lo serializable usa dataclasses + ``to_dict``/``from_dict``.
  * Los timestamps son ``time.time()`` (segundos, float) salvo ``date`` de
    Telegram, que es unix entero tal y como lo manda la API.
  * Nunca se persiste el token en claro: ``LinkInfo.token_enc`` es un blob
    cifrado producido por ``telegram_cli.crypto``.
"""

from __future__ import annotations

import dataclasses
import json
import os
import time
from dataclasses import dataclass, field
from typing import Any, Iterable, Literal, Mapping

__all__ = [
    "VERSION",
    "API_BASE_DEFAULT",
    "ENV_HOME",
    "ENV_API_BASE",
    "ENV_JSON",
    "ENV_LOG_LEVEL",
    "ENV_LOCALE",
    "ENV_DAEMON_PORT",
    "MAX_MESSAGE_LEN",
    "MAX_CAPTION_LEN",
    "CALLBACK_PREFIX",
    "CALLBACK_MAX_BYTES",
    "DEFAULT_ASK_TIMEOUT",
    "DEFAULT_MENU_TIMEOUT",
    "DEFAULT_FORM_TIMEOUT",
    "DEFAULT_LINK_TIMEOUT",
    "IPC_MAX_LINE",
    "QUEUE_MAX",
    "EXIT_OK",
    "EXIT_ERROR",
    "EXIT_USAGE",
    "EXIT_TIMEOUT",
    "EXIT_NOT_LINKED",
    "EXIT_DAEMON",
    "EXIT_DENIED",
    "EXIT_TELEGRAM",
    "EXIT_QR",
    "EXIT_CONFLICT",
    "EXIT_CODES",
    "Op",
    "Evt",
    "Owner",
    "PairingState",
    "LinkInfo",
    "SecuritySettings",
    "UISettings",
    "ActionsSettings",
    "Settings",
    "AskOption",
    "AskQuestion",
    "AskResult",
    "ASK_INDEX_CANCEL",
    "ASK_INDEX_TEXT",
    "ASK_INDEX_DONE",
    "MenuOption",
    "MenuNode",
    "MenuSpec",
    "MenuResult",
    "FormQuestion",
    "FormSpec",
    "FormResult",
    "InboundFile",
    "InboundMessage",
    "CallbackEvent",
    "DaemonStatus",
    "HistoryRecord",
    "MediaKind",
    "to_dict",
    "from_dict",
    "dumps",
    "loads",
    "new_rid",
    "now",
]

VERSION = "1.3.0"

# ---------------------------------------------------------------------------
# Configuracion por entorno
# ---------------------------------------------------------------------------
API_BASE_DEFAULT = "https://api.telegram.org"
ENV_HOME = "TGC_HOME"
ENV_API_BASE = "TGC_API_BASE"
ENV_JSON = "TGC_JSON"
ENV_LOG_LEVEL = "TGC_LOG_LEVEL"
ENV_LOCALE = "TGC_LOCALE"
ENV_DAEMON_PORT = "TGC_DAEMON_PORT"

# ---------------------------------------------------------------------------
# Limites de Telegram y del transporte
# ---------------------------------------------------------------------------
MAX_MESSAGE_LEN = 4096
MAX_CAPTION_LEN = 1024
CALLBACK_PREFIX = "tgc"
CALLBACK_MAX_BYTES = 64
DEFAULT_ASK_TIMEOUT = 300.0
DEFAULT_MENU_TIMEOUT = 1800.0
DEFAULT_FORM_TIMEOUT = 1800.0
DEFAULT_LINK_TIMEOUT = 600.0
IPC_MAX_LINE = 1 << 20  # 1 MiB por linea JSON de IPC
QUEUE_MAX = 64

# Túnel / watch (v1.3)
TUNNEL_MAX_OPEN = 3            # túneles abiertos a la vez (por daemon)
TUNNEL_INPUT_TIMEOUT = 25.0    # long-poll máximo de `tunnel_input`
TUNNEL_EVENT_RATE_PER_MIN = 180  # eventos aceptados por minuto y túnel
TUNNEL_MAX_MIRROR_CHARS = 12000  # texto máximo espejado por mensaje/turno
TUNNEL_EDIT_INTERVAL = 1.2     # segundos mínimos entre ediciones de un mensaje
TUNNEL_IDLE_CLOSE = 4 * 3600.0  # cierre automático por inactividad (4 h)
TUNNEL_SLASH_PREFIX = "/tgc-"  # comandos del owner dentro de un túnel

# Comandos del harness (v1.4): el plugin los ejecuta contra el agente y devuelve
# el texto. `/h <línea>` reenvía cualquier comando humano del harness.
TUNNEL_HARNESS_COMMANDS: tuple[str, ...] = (
    "/models", "/model", "/modelos",
    "/sessions", "/sesiones",
    "/compact", "/compactar",
    "/commands", "/comandos",
)
TUNNEL_HARNESS_PREFIXES: tuple[str, ...] = ("/h", "/harness")
TUNNEL_BOT_COMMANDS: tuple[str, ...] = ("/start", "/help", "/status", "/cancel")
TUNNEL_COMMAND_MAX_CHARS = 6000  # texto máximo de un resultado de comando
TUNNEL_COMMAND_TIMEOUT = 90.0    # espera máxima a un `command_result`

# Adjuntos (v1.5): el túnel acepta fotos/vídeos/audio/documentos del owner y
# puede espejar archivos producidos por el agente.
TUNNEL_MEDIA_KINDS: tuple[str, ...] = (
    "photo", "video", "audio", "voice", "animation", "document",
)
TUNNEL_MEDIA_MAX_MB = 20        # límite de descarga de la Bot API para bots
TUNNEL_MEDIA_SEND_MAX_MB = 48   # margen bajo el límite de subida (50 MB)

# Codigos de salida documentados (estables, el skill los usa)
EXIT_OK = 0
EXIT_ERROR = 1  # error generico
EXIT_USAGE = 2  # argumentos invalidos
EXIT_TIMEOUT = 3  # pregunta/menu sin respuesta
EXIT_NOT_LINKED = 4  # no hay vinculacion
EXIT_DAEMON = 5  # daemon no disponible / error IPC
EXIT_DENIED = 6  # seguridad: usuario no autorizado
EXIT_TELEGRAM = 7  # error de la Bot API
EXIT_QR = 8  # QR no representable
EXIT_CONFLICT = 9  # ya vinculado / operacion conflictiva

EXIT_CODES: dict[int, str] = {
    EXIT_OK: "ok",
    EXIT_ERROR: "error",
    EXIT_USAGE: "usage",
    EXIT_TIMEOUT: "timeout",
    EXIT_NOT_LINKED: "not_linked",
    EXIT_DAEMON: "daemon",
    EXIT_DENIED: "denied",
    EXIT_TELEGRAM: "telegram",
    EXIT_QR: "qr",
    EXIT_CONFLICT: "conflict",
}

# Nombres de operaciones IPC (peticion -> respuesta/stream)
class Op:
    PING = "ping"
    STATUS = "status"
    SEND = "send"
    EDIT = "edit"
    DELETE = "delete"
    ANSWER_CALLBACK = "answer_callback"
    TYPING = "typing"
    ASK = "ask"
    ASK_START = "ask_start"
    ASK_RESULT = "ask_result"
    CANCEL = "cancel"
    PENDING = "pending"
    SUBSCRIBE = "subscribe"
    INBOX_LIST = "inbox_list"
    INBOX_GET = "inbox_get"
    HISTORY = "history"
    SET_COMMANDS = "set_commands"
    SHUTDOWN = "shutdown"
    # v1.3: modo túnel / watch (mirror de una sesión de agente en Telegram)
    TUNNEL_OPEN = "tunnel_open"
    TUNNEL_EVENT = "tunnel_event"
    TUNNEL_CLOSE = "tunnel_close"
    TUNNEL_LIST = "tunnel_list"
    TUNNEL_INPUT = "tunnel_input"


# Nombres de eventos dentro de un stream IPC
class Evt:
    ACCEPTED = "accepted"
    SENT = "sent"
    UPDATE = "update"
    PROGRESS = "progress"
    ANSWER = "answer"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    SUBSCRIBED = "subscribed"
    DONE = "done"
    ERROR = "error"


MediaKind = Literal["document", "photo", "video", "audio", "voice", "animation"]


def _yaml_scalar(value: Any) -> str | None:
    """Normaliza escalares YAML 1.1 (``yes``/``no`` se parsean como bool).

    Sin esto, un spec escrito a mano con ``value: yes`` produciría ``True`` y la
    navegación de menús/formularios no encontraría el destino en ``next``.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)



def now() -> float:
    """Timestamp unix actual en segundos."""
    return time.time()


def new_rid(length: int = 8) -> str:
    """Identificador corto apto para callback_data (a-z0-9)."""
    alphabet = "abcdefghijklmnopqrstuvwxyz0123456789"
    import secrets

    return "".join(secrets.choice(alphabet) for _ in range(length))


# ---------------------------------------------------------------------------
# Utilidades de serializacion
# ---------------------------------------------------------------------------
def to_dict(obj: Any) -> Any:
    """Convierte dataclasses (anidadas) a estructuras JSON-serializables."""
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    if isinstance(obj, (list, tuple)):
        return [to_dict(item) for item in obj]
    if isinstance(obj, dict):
        return {key: to_dict(value) for key, value in obj.items()}
    return obj


def from_dict(cls: type, data: Mapping[str, Any] | None) -> Any:
    """Construye ``cls`` ignorando claves desconocidas.

    Las dataclasses con campos anidados implementan su propio ``from_dict``
    (ver ``Settings`` y ``LinkInfo``); esta funcion es el caso simple.
    """
    if not data:
        return cls()
    names = {f.name for f in dataclasses.fields(cls)}
    return cls(**{k: v for k, v in dict(data).items() if k in names})


def dumps(obj: Any) -> str:
    """JSON compacto y determinista (UTF-8, sin escapar acentos)."""
    return json.dumps(to_dict(obj), ensure_ascii=False, separators=(",", ":"))


def loads(raw: str | bytes) -> Any:
    return json.loads(raw)


# ---------------------------------------------------------------------------
# Vinculacion
# ---------------------------------------------------------------------------
@dataclass
class Owner:
    """Usuario de Telegram duenno del bot (solo el puede interactuar)."""

    user_id: int
    chat_id: int
    username: str | None = None
    first_name: str | None = None
    linked_at: float = 0.0
    link_method: str = "token"

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "Owner | None":
        if not data:
            return None
        return from_dict(cls, data)


@dataclass
class PairingState:
    """Estado de una vinculacion en curso (solo se persiste el hash)."""

    method: str = "token"
    code_hash: str = ""
    created_at: float = 0.0
    expires_at: float = 0.0
    attempts: int = 0
    consumed: bool = False

    def is_expired(self) -> bool:
        return bool(self.expires_at) and now() > self.expires_at

    def ttl_left(self) -> float:
        return max(0.0, self.expires_at - now()) if self.expires_at else 0.0


@dataclass
class LinkInfo:
    """Contenido persistido en ``<home>/link.json``."""

    version: int = 1
    bot_id: int | None = None
    bot_username: str | None = None
    bot_name: str | None = None
    linked_at: float | None = None
    link_method: str | None = None
    api_base: str = API_BASE_DEFAULT
    owner: Owner | None = None
    pairing: PairingState | None = None
    token_enc: dict[str, Any] | None = None

    @property
    def has_token(self) -> bool:
        return bool(self.token_enc)

    @property
    def is_linked(self) -> bool:
        return bool(self.owner and self.has_token)

    def to_dict(self) -> dict[str, Any]:
        return to_dict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "LinkInfo":
        if not data:
            return cls()
        base = {
            k: v
            for k, v in dict(data).items()
            if k in {"version", "bot_id", "bot_username", "bot_name", "linked_at",
                     "link_method", "api_base", "token_enc"}
        }
        link = cls(**base)
        link.owner = Owner.from_dict(data.get("owner"))
        pairing = data.get("pairing")
        if pairing:
            link.pairing = from_dict(PairingState, pairing)
        return link


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
@dataclass
class SecuritySettings:
    allow_others: bool = False
    allow_groups: bool = False
    allowed_user_ids: list[int] = field(default_factory=list)
    auto_download: bool = True
    max_download_mb: int = 20
    max_pending: int = 8
    pairing_ttl: float = DEFAULT_LINK_TIMEOUT
    pairing_max_attempts: int = 5
    max_upload_mb: int = 50


@dataclass
class UISettings:
    locale: str = "es"  # es | en
    qr: str = "auto"  # auto | ascii | png | none
    ascii_charset: str = "auto"  # auto | unicode | ascii
    colors: bool = True


@dataclass
class ActionsSettings:
    auto_start_daemon: bool = True
    poll_timeout: int = 30
    send_retries: int = 3
    request_timeout: float = 35.0
    typing_hint: bool = True


@dataclass
class Settings:
    version: int = 1
    security: SecuritySettings = field(default_factory=SecuritySettings)
    ui: UISettings = field(default_factory=UISettings)
    actions: ActionsSettings = field(default_factory=ActionsSettings)
    log_level: str = "info"
    templates: dict[str, str] = field(default_factory=dict)
    defaults: dict[str, float] = field(default_factory=dict)

    def default(self, name: str, fallback: float) -> float:
        value = self.defaults.get(name)
        try:
            return float(value) if value is not None else float(fallback)
        except (TypeError, ValueError):
            return float(fallback)

    def to_dict(self) -> dict[str, Any]:
        return to_dict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "Settings":
        if not data:
            return cls()
        settings = cls()
        if isinstance(data.get("security"), Mapping):
            settings.security = from_dict(SecuritySettings, data["security"])
        if isinstance(data.get("ui"), Mapping):
            settings.ui = from_dict(UISettings, data["ui"])
        if isinstance(data.get("actions"), Mapping):
            settings.actions = from_dict(ActionsSettings, data["actions"])
        if isinstance(data.get("log_level"), str):
            settings.log_level = data["log_level"]
        if isinstance(data.get("templates"), Mapping):
            settings.templates = {str(k): str(v) for k, v in data["templates"].items()}
        if isinstance(data.get("defaults"), Mapping):
            settings.defaults = {str(k): v for k, v in data["defaults"].items()}
        return settings


# ---------------------------------------------------------------------------
# Preguntas (ask)
# ---------------------------------------------------------------------------
# Indices reservados en el ``callback_data`` de las preguntas ("tgc:<rid>:<idx>"):
# los opciones usan 0..N-1; estos son los botones de control de cada pregunta.
ASK_INDEX_CANCEL = -1   # "✖ Cancelar": aborta la cadena y devuelve lo respondido
ASK_INDEX_TEXT = -2     # "✍️ Otra respuesta": el siguiente texto libre es la respuesta
ASK_INDEX_DONE = -3     # "✅ Listo": cierra una pregunta multi-seleccion


@dataclass
class AskOption:
    label: str
    value: str | None = None
    emoji: str | None = None
    style: str = "default"  # default | primary | danger

    def resolved_value(self) -> str:
        return self.value if self.value is not None else self.label

    def display(self) -> str:
        if self.emoji:
            return f"{self.emoji} {self.label}"
        return self.label


@dataclass
class AskQuestion:
    """Una pregunta de una cadena de ``tgc ask`` (v1.2).

    ``allow_free_text`` es ``True`` por defecto: el usuario SIEMPRE puede
    responder escribiendo (además de pulsar una opción) y siempre hay un botón
    "✖ Cancelar" salvo que el llamante lo desactive explícitamente.
    """

    id: str = ""
    text: str = ""
    options: list[AskOption] = field(default_factory=list)
    allow_free_text: bool = True
    multi: bool = False
    timeout: float | None = None   # override del timeout global de la cadena
    header: str | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "AskQuestion":
        if not data:
            return cls()
        options: list[AskOption] = []
        for raw in data.get("options") or []:
            if isinstance(raw, str):
                options.append(AskOption(label=raw, value=raw))
            elif isinstance(raw, Mapping):
                options.append(
                    AskOption(
                        label=str(raw.get("label", raw.get("value", ""))),
                        value=_yaml_scalar(raw.get("value")),
                        emoji=raw.get("emoji"),
                        style=str(raw.get("style", "default")),
                    )
                )
        return cls(
            id=str(data.get("id") or ""),
            text=str(data.get("text") or ""),
            options=options,
            allow_free_text=bool(data.get("allow_free_text", True)),
            multi=bool(data.get("multi", False)),
            timeout=float(data["timeout"]) if data.get("timeout") is not None else None,
            header=(str(data["header"]) if data.get("header") else None),
        )


@dataclass
class AskResult:
    status: Literal["answered", "timeout", "cancelled", "error", "pending"] = "pending"
    request_id: str = ""
    value: str | None = None
    label: str | None = None
    text: str | None = None
    values: list[str] = field(default_factory=list)
    by_user_id: int | None = None
    by_username: str | None = None
    message_id: int | None = None
    started_at: float = 0.0
    answered_at: float | None = None
    elapsed: float | None = None
    error: str | None = None
    # v1.2: cadena de preguntas
    question: str | None = None        # texto de la pregunta
    question_id: str | None = None
    index: int | None = None           # 0-based dentro de la cadena
    total: int | None = None           # número total de preguntas
    responses: list["AskResult"] = field(default_factory=list)
    cancelled_at: int | None = None    # índice de la pregunta cancelada

    @property
    def ok(self) -> bool:
        return self.status == "answered"

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "AskResult":
        if not data:
            return cls()
        responses = [cls.from_dict(raw) for raw in (data.get("responses") or [])]
        base = {
            k: v
            for k, v in dict(data).items()
            if k in {f.name for f in dataclasses.fields(cls)} and k != "responses"
        }
        result = cls(**base)
        result.responses = responses
        return result


# ---------------------------------------------------------------------------
# Menus encadenados y formularios
# ---------------------------------------------------------------------------
@dataclass
class MenuOption:
    label: str
    value: str | None = None
    emoji: str | None = None
    style: str = "default"
    next: str | None = None  # destino explicito (gana sobre node.next)

    def resolved_value(self) -> str:
        return self.value if self.value is not None else self.label

    def display(self) -> str:
        return f"{self.emoji} {self.label}" if self.emoji else self.label


@dataclass
class MenuNode:
    id: str = ""
    text: str = ""
    options: list[MenuOption] = field(default_factory=list)
    next: dict[str, str] = field(default_factory=dict)
    action: dict[str, Any] | None = None
    terminal: bool = False
    parse_mode: str | None = None


@dataclass
class MenuSpec:
    name: str = "menu"
    title: str | None = None
    start: str = "main"
    nodes: dict[str, MenuNode] = field(default_factory=dict)
    allow_back: bool = True
    allow_cancel: bool = True
    timeout: float = DEFAULT_MENU_TIMEOUT
    back_label: str = "« Atrás"
    cancel_label: str = "✖ Cancelar"

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "MenuSpec":
        if not data:
            return cls()
        spec = cls(
            name=str(data.get("name", "menu")),
            title=data.get("title"),
            start=str(data.get("start", "main")),
            allow_back=bool(data.get("allow_back", True)),
            allow_cancel=bool(data.get("allow_cancel", True)),
            timeout=float(data.get("timeout", DEFAULT_MENU_TIMEOUT)),
            back_label=str(data.get("back_label", "« Atrás")),
            cancel_label=str(data.get("cancel_label", "✖ Cancelar")),
        )
        raw_nodes = data.get("nodes") or {}
        if not isinstance(raw_nodes, Mapping):
            raise ValueError("menu.nodes debe ser un objeto/mapa")
        for node_id, raw in raw_nodes.items():
            if not isinstance(raw, Mapping):
                raise ValueError(f"menu node {node_id!r} debe ser un objeto")
            node = MenuNode(
                id=str(node_id),
                text=str(raw.get("text", "")),
                terminal=bool(raw.get("terminal", False)),
                parse_mode=raw.get("parse_mode"),
                action=dict(raw["action"]) if isinstance(raw.get("action"), Mapping) else None,
            )
            node.next = {_yaml_scalar(k) or "": _yaml_scalar(v) or "" for k, v in (raw.get("next") or {}).items()}
            for raw_opt in raw.get("options") or []:
                if isinstance(raw_opt, str):
                    node.options.append(MenuOption(label=raw_opt, value=raw_opt))
                elif isinstance(raw_opt, Mapping):
                    node.options.append(
                        MenuOption(
                            label=str(raw_opt.get("label", raw_opt.get("value", ""))),
                            value=_yaml_scalar(raw_opt.get("value")),
                            emoji=raw_opt.get("emoji"),
                            style=str(raw_opt.get("style", "default")),
                            next=_yaml_scalar(raw_opt.get("next")),
                        )
                    )
            spec.nodes[node.id] = node
        if spec.start not in spec.nodes:
            raise ValueError(f"menu.start {spec.start!r} no existe en nodes")
        return spec


@dataclass
class MenuResult:
    status: Literal["completed", "cancelled", "timeout", "error"] = "error"
    menu: str = ""
    path: list[str] = field(default_factory=list)
    answers: dict[str, str] = field(default_factory=dict)
    final_node: str | None = None
    message_id: int | None = None
    elapsed: float | None = None
    error: str | None = None


@dataclass
class FormQuestion:
    id: str = ""
    text: str = ""
    type: Literal["text", "number", "choice", "confirm", "multi"] = "text"
    options: list[MenuOption] = field(default_factory=list)
    required: bool = True
    validate: str | None = None
    default: str | None = None
    help: str | None = None
    placeholder: str | None = None


@dataclass
class FormSpec:
    name: str = "form"
    title: str | None = None
    questions: list[FormQuestion] = field(default_factory=list)
    timeout: float = DEFAULT_FORM_TIMEOUT
    allow_back: bool = True
    allow_cancel: bool = True
    summary: bool = True

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "FormSpec":
        if not data:
            return cls()
        spec = cls(
            name=str(data.get("name", "form")),
            title=data.get("title"),
            timeout=float(data.get("timeout", DEFAULT_FORM_TIMEOUT)),
            allow_back=bool(data.get("allow_back", True)),
            allow_cancel=bool(data.get("allow_cancel", True)),
            summary=bool(data.get("summary", True)),
        )
        for index, raw in enumerate(data.get("questions") or []):
            if not isinstance(raw, Mapping):
                raise ValueError(f"form question #{index} debe ser un objeto")
            question = FormQuestion(
                id=str(raw.get("id") or f"q{index + 1}"),
                text=str(raw.get("text", "")),
                type=str(raw.get("type", "text")),
                required=bool(raw.get("required", True)),
                validate=raw.get("validate"),
                default=_yaml_scalar(raw.get("default")),
                help=raw.get("help"),
                placeholder=raw.get("placeholder"),
            )
            for raw_opt in raw.get("options") or []:
                if isinstance(raw_opt, str):
                    question.options.append(MenuOption(label=raw_opt, value=raw_opt))
                elif isinstance(raw_opt, Mapping):
                    question.options.append(
                        MenuOption(
                            label=str(raw_opt.get("label", raw_opt.get("value", ""))),
                            value=_yaml_scalar(raw_opt.get("value")),
                            emoji=raw_opt.get("emoji"),
                        )
                    )
            spec.questions.append(question)
        if not spec.questions:
            raise ValueError("form.questions no puede estar vacio")
        return spec


@dataclass
class FormResult:
    status: Literal["completed", "cancelled", "timeout", "error"] = "error"
    form: str = ""
    responses: dict[str, str] = field(default_factory=dict)
    started_at: float = 0.0
    elapsed: float | None = None
    message_id: int | None = None
    history: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None


# ---------------------------------------------------------------------------
# Entrada (updates del usuario) y estado del daemon
# ---------------------------------------------------------------------------
@dataclass
class InboundFile:
    file_id: str = ""
    kind: str = "document"
    file_name: str | None = None
    mime_type: str | None = None
    file_size: int | None = None
    local_path: str | None = None
    download_error: str | None = None


@dataclass
class InboundMessage:
    update_id: int = 0
    message_id: int = 0
    chat_id: int = 0
    chat_type: str = "private"
    from_id: int | None = None
    from_username: str | None = None
    from_first_name: str | None = None
    text: str | None = None
    caption: str | None = None
    date: int | None = None
    reply_to_message_id: int | None = None
    files: list[InboundFile] = field(default_factory=list)
    is_owner: bool = False
    command: str | None = None
    command_args: list[str] = field(default_factory=list)
    raw: dict[str, Any] | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "InboundMessage | None":
        if not data:
            return None
        files = [from_dict(InboundFile, raw) for raw in data.get("files") or []]
        base = {k: v for k, v in dict(data).items() if k != "files"}
        base = {k: v for k, v in base.items()
                if k in {f.name for f in dataclasses.fields(cls)} and k != "files"}
        message = cls(**base)
        message.files = files
        return message


@dataclass
class CallbackEvent:
    update_id: int = 0
    callback_query_id: str = ""
    chat_id: int = 0
    message_id: int = 0
    data: str = ""
    from_id: int | None = None
    from_username: str | None = None
    rid: str | None = None
    idx: int | None = None
    is_owner: bool = False


@dataclass
class DaemonStatus:
    running: bool = False
    linked: bool = False
    version: str = VERSION
    pid: int | None = None
    port: int | None = None
    uptime: float | None = None
    bot_username: str | None = None
    owner_username: str | None = None
    owner_user_id: int | None = None
    chat_id: int | None = None
    pending: int = 0
    queue: int = 0
    poll_offset: int | None = None
    last_update_at: float | None = None
    last_error: str | None = None
    api_base: str = API_BASE_DEFAULT
    home: str | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "DaemonStatus":
        return from_dict(cls, data)


@dataclass
class HistoryRecord:
    ts: float = 0.0
    direction: Literal["in", "out"] = "out"
    kind: str = "message"
    chat_id: int | None = None
    message_id: int | None = None
    request_id: str | None = None
    text: str | None = None
    file_path: str | None = None
    ok: bool = True
    error: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)


def settings_default() -> Settings:
    """Settings nuevos con plantillas por defecto vacias (formats aplica)."""
    return Settings()
