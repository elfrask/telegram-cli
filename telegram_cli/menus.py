"""Motores lado CLI de menus encadenados y formularios interactivos.

Los motores hablan con el daemon a traves de ``transport.Client``:

* ``client.subscribe(...)`` recibe los ``CallbackEvent``/``InboundMessage`` que
  el daemon reenvia (los callbacks de menus/formularios no son de un ``ask``,
  asi que el daemon los publica a las conexiones suscritas).
* ``client.call(Op.SEND/edit/answer_callback/...)`` envia y edita mensajes.

Contrato de comportamiento (ver ``docs/INTERFACES.md`` §11):

* La suscripcion se crea **antes** de enviar el mensaje inicial, para no perder
  clics rapidos.
* Se edita **siempre el mismo mensaje** al navegar (no se inunda el chat).
* Todo callback se responde con ``answer_callback`` (evita el spinner en el
  movil), aunque sea de otro motor.
* ``Atras`` usa una pila de nodos; ``Cancelar`` y timeout cierran la interaccion
  dejando el teclado limpio.
* Los updates de otros chats/usuarios se ignoran.

El daemon ya valida la seguridad (solo el owner); aqui se filtra ademas por
``chat_id`` para tolerar suscripciones amplias y varios motores a la vez.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Mapping

from .formats import (
    callback_data,
    detect_media_kind,
    escape_html,
    inline_keyboard,
    parse_callback_data,
    prepare_text,
    truncate,
)
from .protocol import (
    CallbackEvent,
    FormQuestion,
    FormResult,
    FormSpec,
    InboundMessage,
    MenuNode,
    MenuOption,
    MenuResult,
    MenuSpec,
    Op,
    from_dict,
    new_rid,
)

if TYPE_CHECKING:  # pragma: no cover - solo para type checkers
    from .transport import Client

__all__ = [
    "MenuError",
    "load_spec",
    "menu_from_dict",
    "form_from_dict",
    "detect_spec_kind",
    "MenuEngine",
    "FormEngine",
]


class MenuError(Exception):
    """Error de especificacion o de ejecucion de menus/formularios."""


# Indices internos de callback (los indices >= 0 son opciones del nodo/pregunta).
CB_CANCEL = -1
CB_BACK = -2
CB_SKIP = -3
CB_DEFAULT = -4
CB_CONFIRM = -10
CB_CORRECT = -11
CB_SUMMARY = -12
CB_MULTI_DONE = -20

_CANCEL_WORDS = {"cancelar", "cancela", "cancel", "salir", "exit", "abortar", "abort"}
_BACK_WORDS = {"atras", "atrás", "back", "volver", "a"}
_YES_WORDS = {"si", "sí", "s", "yes", "y", "ok", "vale", "confirmar", "confirmo"}
_NO_WORDS = {"no", "n", "corregir", "editar", "cambiar"}

_MENU_ACTIONS = {"send_file", "send_text"}
_FORM_TYPES = {"text", "number", "choice", "confirm", "multi"}
_NUMBER_RE = re.compile(r"^[+-]?\d+(?:[.,]\d+)?$")


# ---------------------------------------------------------------------------
# Helpers de eventos IPC (se toleran varias formas de payload)
# ---------------------------------------------------------------------------
def _event_data(event: Any) -> Mapping[str, Any]:
    if not isinstance(event, Mapping):
        return {}
    data = event.get("data")
    if isinstance(data, Mapping):
        return data
    return event


def _event_kind(event: Any) -> str | None:
    if not isinstance(event, Mapping):
        return None
    name = event.get("event") or event.get("evt") or event.get("type")
    data = _event_data(event)
    kind = data.get("kind") or data.get("event")
    if kind in ("callback", "message", "subscribed"):
        return str(kind)
    if name == "subscribed":
        return "subscribed"
    if "callback" in data or "callback_query_id" in data:
        return "callback"
    if "message" in data or "chat_id" in data and "text" in data:
        return "message"
    return None


def _callback_from(event: Any) -> CallbackEvent | None:
    data = _event_data(event)
    raw = data.get("callback")
    if not isinstance(raw, Mapping):
        raw = data
    if not isinstance(raw, Mapping):
        return None
    payload = dict(raw)
    if "data" not in payload and isinstance(payload.get("callback_data"), str):
        payload["data"] = payload["callback_data"]
    try:
        return from_dict(CallbackEvent, payload)  # type: ignore[no-any-return]
    except (TypeError, ValueError):
        return None


def _message_from(event: Any) -> InboundMessage | None:
    data = _event_data(event)
    raw = data.get("message") if isinstance(data.get("message"), Mapping) else data
    try:
        return InboundMessage.from_dict(raw)  # type: ignore[attr-defined]
    except (TypeError, ValueError):
        return None


def _remote_message(exc: BaseException) -> str:
    for attribute in ("message", "description", "reason"):
        value = getattr(exc, attribute, None)
        if isinstance(value, str) and value:
            return value
    return str(exc) or type(exc).__name__


def _describe(exc: BaseException) -> str:
    text = _remote_message(exc)
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def _is_not_modified(exc: BaseException) -> bool:
    return "not modified" in _remote_message(exc).lower()


def _poll_slice(remaining: float | None) -> float:
    if remaining is None:
        return 2.0
    return max(0.05, min(2.0, remaining))


def _parse_number(value: str) -> tuple[str, bool]:
    text = value.strip()
    if not _NUMBER_RE.match(text):
        return value, False
    try:
        number = float(text.replace(",", "."))
    except ValueError:  # pragma: no cover - el regex ya lo evita
        return value, False
    return (str(int(number)) if number.is_integer() else str(number), True)


# ---------------------------------------------------------------------------
# Carga de especificaciones
# ---------------------------------------------------------------------------
def _import_yaml() -> Any:
    try:
        import yaml  # type: ignore
    except ImportError:  # pragma: no cover - depende del entorno
        raise MenuError(
            "PyYAML no esta instalado: usa un archivo .json o instala el extra "
            "'yaml' (pip install 'telegram-cli[yaml]')"
        ) from None
    return yaml


def load_spec(path: Path) -> dict:
    """Carga una especificacion de menu/formulario.

    ``.json`` siempre funciona (stdlib). ``.yaml``/``.yml`` requieren PyYAML
    (import perezoso; si falta lanza ``MenuError`` con un mensaje claro).
    Devuelve el objeto raiz como ``dict``.
    """
    file = Path(path)
    try:
        raw = file.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise MenuError(f"No existe la especificacion: {file}") from None
    except OSError as exc:
        raise MenuError(f"No se pudo leer {file}: {exc}") from exc

    if file.suffix.lower() in (".yaml", ".yml"):
        yaml = _import_yaml()
        try:
            data = yaml.safe_load(raw)
        except Exception as exc:  # yaml.YAMLError y variantes
            raise MenuError(f"YAML invalido en {file}: {exc}") from exc
    else:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise MenuError(
                f"JSON invalido en {file}: linea {exc.lineno}, columna {exc.colno}: {exc.msg}"
            ) from exc
    if not isinstance(data, Mapping):
        raise MenuError(f"La especificacion de {file} debe ser un objeto (JSON/YAML)")
    return dict(data)


def menu_from_dict(data: dict) -> MenuSpec:
    """Construye un ``MenuSpec`` a partir de un dict (delega en el protocolo)."""
    try:
        return MenuSpec.from_dict(data)
    except (TypeError, ValueError) as exc:
        raise MenuError(f"Menu invalido: {exc}") from exc


def form_from_dict(data: dict) -> FormSpec:
    """Construye un ``FormSpec`` a partir de un dict (delega en el protocolo)."""
    try:
        return FormSpec.from_dict(data)
    except (TypeError, ValueError) as exc:
        raise MenuError(f"Formulario invalido: {exc}") from exc


def detect_spec_kind(data: dict) -> Literal["menu", "form"]:
    """Detecta si una especificacion es un menu o un formulario."""
    if not isinstance(data, Mapping):
        raise MenuError("La especificacion debe ser un objeto (JSON/YAML)")
    explicit = str(data.get("kind") or data.get("type") or "").strip().lower()
    if explicit in ("menu", "form"):
        return explicit  # type: ignore[return-value]
    if "questions" in data:
        return "form"
    if "nodes" in data:
        return "menu"
    raise MenuError(
        "No se puede detectar el tipo de especificacion: incluye 'nodes' (menu) "
        "o 'questions' (formulario)"
    )


# ---------------------------------------------------------------------------
# Base comun de los motores
# ---------------------------------------------------------------------------
class _InteractiveEngine:
    """Suscripcion, envio/edicion del mensaje y bucle de eventos."""

    def __init__(
        self,
        client: "Client",
        *,
        chat_id: int | None = None,
        timeout: float | None = None,
    ) -> None:
        self.client = client
        self.chat_id = int(chat_id) if chat_id is not None else None
        self.timeout = float(timeout) if timeout is not None else None
        self._rid = new_rid()
        self._message_id: int | None = None
        self._subscription: Any = None
        self._started = 0.0
        self._deadline: float | None = None
        self._status: str | None = None
        self._error: str | None = None

    # -- ciclo de vida ---------------------------------------------------
    def _start(self) -> None:
        self._started = time.monotonic()
        self._rid = new_rid()
        self._status = None
        self._error = None

    def _setup_deadline(self, default_timeout: float) -> None:
        raw = self.timeout if self.timeout is not None else default_timeout
        try:
            seconds = float(raw)
        except (TypeError, ValueError):
            seconds = 0.0
        self._deadline = time.monotonic() + seconds if seconds > 0 else None

    def _subscribe(self) -> None:
        if self.chat_id is not None:
            subscription = self.client.subscribe(chat_ids=[self.chat_id])
        else:
            subscription = self.client.subscribe()
        if subscription is None:
            raise MenuError("No se pudo abrir la suscripcion de updates")
        self._subscription = subscription

    def _close(self) -> None:
        subscription, self._subscription = self._subscription, None
        if subscription is None:
            return
        try:
            subscription.close()
        except Exception:
            pass

    def _remaining(self) -> float | None:
        if self._deadline is None:
            return None
        return self._deadline - time.monotonic()

    def _elapsed(self) -> float:
        return round(time.monotonic() - self._started, 3) if self._started else 0.0

    # -- transporte ------------------------------------------------------
    def _send_message(self, text: str, parse_mode: str | None, keyboard: Any) -> int:
        params: dict[str, Any] = {"text": text}
        if parse_mode:
            params["parse_mode"] = parse_mode
        if keyboard is not None:
            params["reply_markup"] = keyboard
        data = self.client.call(Op.SEND, params) or {}
        if not isinstance(data, Mapping):
            data = {}
        message_ids = data.get("message_ids") or []
        message_id = data.get("message_id")
        if isinstance(message_ids, (list, tuple)) and message_ids:
            message_id = message_ids[0]
        try:
            return int(message_id)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            raise MenuError("La Bot API no devolvio 'message_id' al enviar el mensaje") from None

    def _edit_message(self, text: str, parse_mode: str | None, keyboard: Any) -> None:
        if self._message_id is None:
            self._message_id = self._send_message(text, parse_mode, keyboard)
            return
        params: dict[str, Any] = {"message_id": self._message_id, "text": text}
        if parse_mode:
            params["parse_mode"] = parse_mode
        params["reply_markup"] = keyboard if keyboard is not None else inline_keyboard([])
        if self.chat_id is not None:
            params["chat_id"] = self.chat_id
        try:
            self.client.call(Op.EDIT, params)
        except Exception as exc:
            if _is_not_modified(exc):
                return
            # Fallback: si el mensaje ya no se puede editar, se reenvia para no
            # dejar la interaccion muerta.
            self._message_id = None
            try:
                self._message_id = self._send_message(text, parse_mode, keyboard)
            except Exception:
                raise MenuError(
                    f"No se pudo editar el mensaje interactivo: {_remote_message(exc)}"
                ) from exc

    def _answer_callback(self, callback: CallbackEvent, text: str | None = None) -> None:
        if not callback.callback_query_id:
            return
        params: dict[str, Any] = {"callback_query_id": callback.callback_query_id}
        if text:
            params["text"] = text
        try:
            self.client.call(Op.ANSWER_CALLBACK, params, timeout=10.0)
        except Exception:
            # Ya puede haberlo respondido el daemon o haber caducado: no importa.
            pass

    # -- filtrado de updates --------------------------------------------
    def _accepts(self, chat_id: int | None, is_owner: bool | None) -> bool:
        try:
            incoming = int(chat_id or 0)
        except (TypeError, ValueError):
            incoming = 0
        if self.chat_id is not None:
            return incoming in (0, self.chat_id)
        return bool(is_owner)

    def _callback_index(self, callback: CallbackEvent) -> int | None:
        parsed = parse_callback_data(callback.data) if callback.data else None
        if parsed is not None:
            rid, index = parsed
            if rid != self._rid:
                return None
            return callback.idx if callback.idx is not None else index
        if callback.rid is not None:
            if callback.rid != self._rid:
                return None
            return callback.idx
        return None

    # -- bucle de eventos ------------------------------------------------
    def _run_loop(self) -> str:
        while self._status is None:
            remaining = self._remaining()
            if remaining is not None and remaining <= 0:
                self._status = "timeout"
                break
            try:
                event = self._subscription.get(timeout=_poll_slice(remaining))
            except Exception as exc:
                self._error = _describe(exc)
                self._status = "error"
                break
            if event is None:
                continue
            try:
                self._dispatch(event)
            except MenuError as exc:
                self._error = str(exc)
                self._status = "error"
            except Exception as exc:
                self._error = _describe(exc)
                self._status = "error"
        return self._status or "error"

    def _dispatch(self, event: Any) -> None:
        kind = _event_kind(event)
        if kind == "callback":
            callback = _callback_from(event)
            if callback is None:
                return
            self._answer_callback(callback)
            if not self._accepts(callback.chat_id, callback.is_owner):
                return
            self._on_callback(callback)
        elif kind == "message":
            message = _message_from(event)
            if message is None:
                return
            if not self._accepts(message.chat_id, message.is_owner):
                return
            self._on_message(message)

    # -- a implementar en cada motor ------------------------------------
    def _on_callback(self, callback: CallbackEvent) -> None:  # pragma: no cover
        raise NotImplementedError

    def _on_message(self, message: InboundMessage) -> None:  # pragma: no cover
        raise NotImplementedError


# ---------------------------------------------------------------------------
# MenuEngine
# ---------------------------------------------------------------------------
class MenuEngine(_InteractiveEngine):
    """Motor de menus encadenados.

    Envia el nodo inicial, escucha clicks (o texto numerico ``1..9`` /
    ``cancelar`` / ``atras``) y edita el mismo mensaje en cada paso. Un nodo
    ``terminal: true`` (o sin ``options``) es una pantalla final: se muestra y el
    menu termina al entrar, sin esperar click.
    """

    def __init__(
        self,
        client: "Client",
        spec: MenuSpec,
        *,
        chat_id: int | None = None,
        timeout: float | None = None,
    ) -> None:
        super().__init__(client, chat_id=chat_id, timeout=timeout)
        self.spec = spec
        self._stack: list[str] = []
        self._answers: dict[str, str] = {}
        self._action_error: str | None = None
        self._pending_text: str | None = None
        self._pending_mode: str | None = "HTML"

    # -- API publica -----------------------------------------------------
    def run(self) -> MenuResult:
        """Ejecuta el menu hasta completarse, cancelarse, caducar o fallar."""
        self._start()
        try:
            self._validate()
            self._setup_deadline(self.spec.timeout)
            self._subscribe()
            self._stack = []
            self._answers = {}
            self._enter(self.spec.start, initial=True)
        except MenuError as exc:
            self._close()
            return self._result("error", error=str(exc))
        except Exception as exc:
            self._close()
            return self._result("error", error=_describe(exc))
        try:
            status = self._run_loop()
        finally:
            self._close()
        return self._finish(status)

    # -- validacion ------------------------------------------------------
    def _validate(self) -> None:
        if not isinstance(self.spec, MenuSpec):
            raise MenuError("MenuEngine espera un MenuSpec")
        if not self.spec.nodes:
            raise MenuError("El menu no tiene nodos")
        if self.spec.start not in self.spec.nodes:
            raise MenuError(
                f"menu.start {self.spec.start!r} no existe en nodes "
                f"({', '.join(sorted(self.spec.nodes))})"
            )
        for node_id, node in self.spec.nodes.items():
            for index, option in enumerate(node.options):
                target = self._target_for(node, option, index)
                if target is not None and target not in self.spec.nodes:
                    raise MenuError(
                        f"El nodo {node_id!r} apunta a {target!r}, que no existe en nodes"
                    )
            for key, target in node.next.items():
                if target not in self.spec.nodes:
                    raise MenuError(
                        f"El nodo {node_id!r} mapea {key!r} -> {target!r}, que no existe"
                    )
            action = node.action
            if action:
                kind = str(action.get("kind", "")).strip().lower()
                if kind not in _MENU_ACTIONS:
                    raise MenuError(
                        f"Accion desconocida en el nodo {node_id!r}: {kind!r} "
                        "(usa send_file o send_text)"
                    )
                if kind == "send_file" and not action.get("path"):
                    raise MenuError(f"La accion send_file del nodo {node_id!r} no tiene 'path'")
                if kind == "send_text" and not action.get("text"):
                    raise MenuError(f"La accion send_text del nodo {node_id!r} no tiene 'text'")

    def _target_for(self, node: MenuNode, option: MenuOption, index: int) -> str | None:
        if option.next:
            return option.next
        value = option.resolved_value()
        for key in (value, option.label, str(index)):
            if key in node.next:
                return node.next[key]
        return None

    def _current(self) -> MenuNode:
        return self.spec.nodes[self._stack[-1]]

    # -- render y navegacion --------------------------------------------
    def _render_node(
        self,
        node_id: str,
        *,
        final_text: str | None = None,
        final: bool = False,
    ) -> tuple[str, str | None, dict]:
        node = self.spec.nodes[node_id]
        raw_mode = node.parse_mode if isinstance(node.parse_mode, str) else None
        text, parse_mode = prepare_text(node.text or "", raw_mode or "html")
        if final_text:
            text = f"{text}\n\n{final_text}".strip() if text else final_text
        rows: list[list[dict]] = []
        if not final:
            for index, option in enumerate(node.options):
                rows.append(
                    [
                        {
                            "text": option.display(),
                            "callback_data": callback_data(self._rid, index),
                        }
                    ]
                )
            navigation: list[dict] = []
            if self.spec.allow_back and len(self._stack) > 1:
                navigation.append(
                    {
                        "text": self.spec.back_label or "« Atrás",
                        "callback_data": callback_data(self._rid, CB_BACK),
                    }
                )
            if self.spec.allow_cancel:
                navigation.append(
                    {
                        "text": self.spec.cancel_label or "✖ Cancelar",
                        "callback_data": callback_data(self._rid, CB_CANCEL),
                    }
                )
            if navigation:
                rows.append(navigation)
        return text, parse_mode, inline_keyboard(rows)

    def _enter(self, node_id: str, *, initial: bool = False) -> None:
        self._stack.append(node_id)
        node = self.spec.nodes[node_id]
        # Nodo final (terminal) o sin opciones: se muestra y el menu termina. No
        # se espera click: asi funcionan los nodos "done"/"info" del README.
        if node.terminal or not node.options:
            self._finish_in_node(node, initial=initial)
            return
        text, parse_mode, keyboard = self._render_node(node_id)
        if initial or self._message_id is None:
            self._message_id = self._send_message(text, parse_mode, keyboard)
        else:
            self._edit_message(text, parse_mode, keyboard)
        self._run_action(node)

    def _finish_in_node(self, node: MenuNode, *, initial: bool = False) -> None:
        """Muestra un nodo terminal y cierra el menu con ``completed``."""
        text, parse_mode, keyboard = self._render_node(node.id, final=True)
        self._pending_text = text or "✅ Listo."
        self._pending_mode = parse_mode
        if initial or self._message_id is None:
            self._message_id = self._send_message(text, parse_mode, keyboard)
        else:
            self._edit_message(text, parse_mode, keyboard)
        self._run_action(node)
        self._status = "completed"

    def _run_action(self, node: MenuNode) -> None:
        action = node.action
        if not action:
            return
        kind = str(action.get("kind", "")).strip().lower()
        try:
            if kind == "send_text":
                prepared, parse_mode = prepare_text(str(action.get("text", "")), "html")
                params: dict[str, Any] = {"text": prepared}
                if parse_mode:
                    params["parse_mode"] = parse_mode
                self.client.call(Op.SEND, params)
            elif kind == "send_file":
                path = Path(str(action.get("path", ""))).expanduser()
                if not path.is_file():
                    raise MenuError(f"Archivo no encontrado: {path}")
                file_entry: dict[str, Any] = {"path": str(path)}
                media_kind = detect_media_kind(path)
                if media_kind != "document":
                    file_entry["kind"] = media_kind
                params = {"files": [file_entry]}
                caption = action.get("caption")
                if caption:
                    prepared_caption, caption_mode = prepare_text(str(caption), "html")
                    file_entry["caption"] = prepared_caption
                    if caption_mode:
                        params["parse_mode"] = caption_mode
                self.client.call(Op.SEND, params)
        except MenuError as exc:
            self._action_error = str(exc)
        except Exception as exc:
            self._action_error = f"La accion {kind} fallo: {_remote_message(exc)}"

    def _go_back(self) -> None:
        if len(self._stack) <= 1:
            return
        self._stack.pop()
        self._answers.pop(self._stack[-1], None)
        current = self._stack[-1]
        text, parse_mode, keyboard = self._render_node(current)
        self._edit_message(text, parse_mode, keyboard)

    def _select(self, index: int) -> None:
        node = self._current()
        option = node.options[index]
        value = option.resolved_value()
        self._answers[node.id] = value
        target = self._target_for(node, option, index)
        if target is None:
            self._complete(node, value)
            return
        self._enter(target)

    def _complete(self, node: MenuNode, value: str) -> None:
        raw_mode = node.parse_mode if isinstance(node.parse_mode, str) else None
        prepared, parse_mode = prepare_text(node.text or "", raw_mode or "html")
        shown = escape_html(value) if parse_mode == "HTML" else value
        mark = f"✅ {shown}"
        self._pending_text = f"{prepared}\n\n{mark}".strip() if prepared else mark
        self._pending_mode = parse_mode
        self._status = "completed"

    # -- eventos ---------------------------------------------------------
    def _on_callback(self, callback: CallbackEvent) -> None:
        index = self._callback_index(callback)
        if index is None:
            return
        if index == CB_CANCEL:
            self._status = "cancelled"
            return
        if index == CB_BACK:
            self._go_back()
            return
        node = self._current()
        if 0 <= index < len(node.options):
            self._select(index)

    def _on_message(self, message: InboundMessage) -> None:
        text = (message.text or message.caption or "").strip()
        if not text:
            return
        lowered = text.lower()
        if lowered in _CANCEL_WORDS:
            self._status = "cancelled"
            return
        if lowered in _BACK_WORDS:
            self._go_back()
            return
        if text.isdigit():
            index = int(text)
            node = self._current()
            if 1 <= index <= len(node.options):
                self._select(index - 1)

    # -- cierre ----------------------------------------------------------
    def _finish(self, status: str) -> MenuResult:
        try:
            if status == "completed":
                text = self._pending_text or "✅ Listo."
                parse_mode = self._pending_mode
            elif status == "cancelled":
                text, parse_mode = "🚫 Menú cancelado.", None
            elif status == "timeout":
                text, parse_mode = "⏰ Menú caducado.", None
            else:
                text, parse_mode = "⚠️ El menú no pudo continuar.", None
            if self._message_id is not None:
                self._edit_message(text, parse_mode, inline_keyboard([]))
        except Exception:
            pass
        finally:
            self._close()
        return self._result(status, error=self._error if status == "error" else None)

    def _result(self, status: str, error: str | None = None) -> MenuResult:
        return MenuResult(
            status=status,  # type: ignore[arg-type]
            menu=self.spec.name,
            path=list(self._stack),
            answers=dict(self._answers),
            final_node=self._stack[-1] if self._stack else None,
            message_id=self._message_id,
            elapsed=self._elapsed(),
            error=error or self._action_error,
        )


# ---------------------------------------------------------------------------
# FormEngine
# ---------------------------------------------------------------------------
class FormEngine(_InteractiveEngine):
    """Motor de formularios secuenciales.

    Preguntas ``text``/``number`` (respuesta por mensaje) y
    ``choice``/``confirm``/``multi`` (botones inline), con validacion regex,
    ``required``/``default``, resumen final editable, atras/cancelar y timeout.
    """

    def __init__(
        self,
        client: "Client",
        spec: FormSpec,
        *,
        chat_id: int | None = None,
        timeout: float | None = None,
    ) -> None:
        super().__init__(client, chat_id=chat_id, timeout=timeout)
        self.spec = spec
        self._responses: dict[str, str] = {}
        self._history: list[dict[str, Any]] = []
        self._index = 0
        self._mode: Literal["question", "summary", "correct"] = "question"
        self._return_to_summary = False
        self._multi_selected: list[int] = []
        self._validators: dict[str, re.Pattern[str]] = {}
        self._last_error: str | None = None

    # -- API publica -----------------------------------------------------
    def run(self) -> FormResult:
        """Ejecuta el formulario hasta completarse, cancelarse, caducar o fallar."""
        self._start()
        started_at = time.time()
        try:
            self._validate()
            self._setup_deadline(self.spec.timeout)
            self._subscribe()
            self._index = 0
            self._mode = "question"
            self._responses = {}
            self._history = []
            self._multi_selected = []
            self._return_to_summary = False
            self._render_question(initial=True)
        except MenuError as exc:
            self._close()
            return self._result("error", started_at, error=str(exc))
        except Exception as exc:
            self._close()
            return self._result("error", started_at, error=_describe(exc))
        try:
            status = self._run_loop()
        finally:
            self._close()
        return self._finish(status, started_at)

    # -- validacion ------------------------------------------------------
    def _validate(self) -> None:
        if not isinstance(self.spec, FormSpec):
            raise MenuError("FormEngine espera un FormSpec")
        questions = self.spec.questions
        if not questions:
            raise MenuError("El formulario no tiene preguntas")
        seen: set[str] = set()
        for index, question in enumerate(questions):
            if not question.id:
                question.id = f"q{index + 1}"
            if question.id in seen:
                raise MenuError(f"Id de pregunta duplicado en el formulario: {question.id!r}")
            seen.add(question.id)
            if question.type not in _FORM_TYPES:
                raise MenuError(
                    f"Tipo de pregunta desconocido {question.type!r} en {question.id!r} "
                    "(usa text, number, choice, confirm o multi)"
                )
            if question.type in ("choice", "multi") and not question.options:
                raise MenuError(
                    f"La pregunta {question.id!r} de tipo {question.type!r} necesita 'options'"
                )
            if question.validate:
                try:
                    self._validators[question.id] = re.compile(question.validate)
                except re.error as exc:
                    raise MenuError(
                        f"Expresion 'validate' invalida en {question.id!r}: {exc}"
                    ) from exc

    def _current(self) -> FormQuestion:
        return self.spec.questions[self._index]

    def _options_for(self, question: FormQuestion) -> list[MenuOption]:
        if question.type == "confirm" and not question.options:
            return [
                MenuOption(label="Sí", value="si"),
                MenuOption(label="No", value="no"),
            ]
        return list(question.options)

    # -- render ----------------------------------------------------------
    def _question_view(
        self, question: FormQuestion, error: str | None = None
    ) -> tuple[str, dict]:
        total = len(self.spec.questions)
        parts: list[str] = []
        if self.spec.title:
            parts.append(f"<b>{escape_html(self.spec.title)}</b>")
        parts.append(f"<b>Pregunta {self._index + 1}/{total}</b>")
        question_text, _mode = prepare_text(question.text or question.id, "html")
        parts.append(question_text)
        if question.help:
            help_text, _ = prepare_text(question.help, "html")
            parts.append(f"<i>{help_text}</i>")
        if question.placeholder:
            parts.append(f"<i>↳ {escape_html(question.placeholder)}</i>")
        if question.default is not None:
            parts.append(f"<i>Valor por defecto: {escape_html(str(question.default))}</i>")
        if question.type == "number":
            parts.append("<i>Responde con un número (por ejemplo 42 o 3.5).</i>")
        elif question.type == "multi":
            parts.append("<i>Selecciona una o varias opciones y pulsa «✅ Listo».</i>")
        current = self._responses.get(question.id)
        if current:
            parts.append(f"<i>Valor actual: {escape_html(current)}</i>")
        if error:
            parts.append(f"⚠️ {escape_html(error)}")

        rows: list[list[dict]] = []
        if question.type in ("choice", "confirm"):
            for index, option in enumerate(self._options_for(question)):
                rows.append(
                    [
                        {
                            "text": option.display(),
                            "callback_data": callback_data(self._rid, index),
                        }
                    ]
                )
        elif question.type == "multi":
            for index, option in enumerate(self._options_for(question)):
                prefix = "✅ " if index in self._multi_selected else "☐ "
                rows.append(
                    [
                        {
                            "text": prefix + option.display(),
                            "callback_data": callback_data(self._rid, index),
                        }
                    ]
                )
            rows.append(
                [
                    {
                        "text": "✅ Listo",
                        "callback_data": callback_data(self._rid, CB_MULTI_DONE),
                    }
                ]
            )

        extras: list[dict] = []
        if not question.required:
            extras.append(
                {"text": "⏭️ Omitir", "callback_data": callback_data(self._rid, CB_SKIP)}
            )
        if question.default is not None:
            extras.append(
                {"text": "✔️ Usar por defecto", "callback_data": callback_data(self._rid, CB_DEFAULT)}
            )
        if extras:
            rows.append(extras)

        navigation: list[dict] = []
        if self.spec.allow_back and self._index > 0:
            navigation.append(
                {"text": "« Atrás", "callback_data": callback_data(self._rid, CB_BACK)}
            )
        if self.spec.allow_cancel:
            navigation.append(
                {"text": "✖ Cancelar", "callback_data": callback_data(self._rid, CB_CANCEL)}
            )
        if navigation:
            rows.append(navigation)
        return "\n".join(part for part in parts if part), inline_keyboard(rows)

    def _render_question(self, *, initial: bool = False, error: str | None = None) -> None:
        question = self._current()
        text, keyboard = self._question_view(question, error)
        if initial or self._message_id is None:
            self._message_id = self._send_message(text, "HTML", keyboard)
        else:
            self._edit_message(text, "HTML", keyboard)

    def _summary_html(self) -> str:
        title = self.spec.title or self.spec.name or "Formulario"
        # No duplicar el icono si el titulo ya empieza por un emoji/simbolo.
        prefix = "" if title[:1] and not title[:1].isalnum() else "📋 "
        lines = [f"<b>{prefix}{escape_html(title)}</b>"]
        for question in self.spec.questions:
            value = self._responses.get(question.id, "")
            shown = escape_html(value) if value else "—"
            lines.append(f"• <b>{escape_html(question.text or question.id)}</b>: {shown}")
        return "\n".join(lines)

    def _render_summary(self) -> None:
        self._mode = "summary"
        text = self._summary_html() + "\n\n¿Todo correcto?"
        rows: list[list[dict]] = [
            [{"text": "✅ Confirmar", "callback_data": callback_data(self._rid, CB_CONFIRM)}],
            [{"text": "✏️ Corregir", "callback_data": callback_data(self._rid, CB_CORRECT)}],
        ]
        if self.spec.allow_cancel:
            rows.append(
                [{"text": "✖ Cancelar", "callback_data": callback_data(self._rid, CB_CANCEL)}]
            )
        self._edit_message(text, "HTML", inline_keyboard(rows))

    def _render_correct_menu(self) -> None:
        self._mode = "correct"
        lines = ["<b>✏️ ¿Qué pregunta quieres corregir?</b>"]
        rows: list[list[dict]] = []
        for index, question in enumerate(self.spec.questions):
            value = self._responses.get(question.id)
            mark = " ✓" if value else ""
            label = f"{index + 1}. {truncate(question.text or question.id, 32)}{mark}"
            rows.append(
                [{"text": label, "callback_data": callback_data(self._rid, index)}]
            )
        rows.append(
            [
                {
                    "text": "↩️ Volver al resumen",
                    "callback_data": callback_data(self._rid, CB_SUMMARY),
                }
            ]
        )
        if self.spec.allow_cancel:
            rows.append(
                [{"text": "✖ Cancelar", "callback_data": callback_data(self._rid, CB_CANCEL)}]
            )
        self._edit_message("\n".join(lines), "HTML", inline_keyboard(rows))

    # -- transiciones ----------------------------------------------------
    def _record(self, event: str, question: FormQuestion | None = None,
                value: str | None = None) -> None:
        entry: dict[str, Any] = {"event": event, "at": round(time.time(), 3)}
        if question is not None:
            entry["question"] = question.id
        if value is not None:
            entry["value"] = value
        self._history.append(entry)

    def _reject(self, message: str) -> None:
        self._last_error = message
        self._render_question(error=message)

    def _accept(self, value: str) -> None:
        question = self._current()
        self._responses[question.id] = value
        self._record("answered", question, value)
        self._last_error = None
        self._multi_selected = []
        if self._return_to_summary:
            self._return_to_summary = False
            self._render_summary()
            return
        self._index += 1
        if self._index >= len(self.spec.questions):
            if self.spec.summary:
                self._render_summary()
            else:
                self._record("completed")
                self._status = "completed"
            return
        self._mode = "question"
        self._render_question()

    def _go_back(self) -> None:
        if self._mode == "correct":
            self._render_summary()
            return
        if self._mode != "question" or self._index == 0:
            return
        previous = self.spec.questions[self._index - 1]
        self._responses.pop(previous.id, None)
        self._history.append(
            {"event": "back", "question": self._current().id, "at": round(time.time(), 3)}
        )
        self._index -= 1
        self._return_to_summary = False
        self._mode = "question"
        self._multi_selected = []
        self._render_question()

    def _jump_to(self, index: int) -> None:
        self._index = index
        self._return_to_summary = True
        self._mode = "question"
        self._multi_selected = []
        self._render_question()

    def _toggle_multi(self, index: int) -> None:
        if index in self._multi_selected:
            self._multi_selected.remove(index)
        else:
            self._multi_selected.append(index)
        self._render_question()

    def _confirm(self) -> None:
        self._record("confirmed")
        self._status = "completed"

    # -- eventos ---------------------------------------------------------
    def _on_callback(self, callback: CallbackEvent) -> None:
        index = self._callback_index(callback)
        if index is None:
            return
        if index == CB_CANCEL:
            self._record("cancelled", self._current() if self._mode != "summary" else None)
            self._status = "cancelled"
            return
        if self._mode == "summary":
            if index == CB_CONFIRM:
                self._confirm()
            elif index == CB_CORRECT:
                self._render_correct_menu()
            return
        if self._mode == "correct":
            if index == CB_SUMMARY:
                self._render_summary()
            elif 0 <= index < len(self.spec.questions):
                self._jump_to(index)
            return

        question = self._current()
        if index == CB_BACK:
            self._go_back()
            return
        if index == CB_SKIP:
            if not question.required:
                self._accept("")
            return
        if index == CB_DEFAULT:
            if question.default is not None:
                value = str(question.default)
                if question.type == "number":
                    value, valid = _parse_number(value)
                    if not valid:
                        self._reject("El valor por defecto no es un número válido.")
                        return
                self._accept(value)
            return
        if question.type in ("choice", "confirm"):
            options = self._options_for(question)
            if 0 <= index < len(options):
                self._accept(options[index].resolved_value())
        elif question.type == "multi":
            options = self._options_for(question)
            if index == CB_MULTI_DONE:
                values = [
                    options[position].resolved_value()
                    for position in sorted(self._multi_selected)
                ]
                if not values and question.required:
                    self._reject("Selecciona al menos una opción.")
                    return
                self._accept(", ".join(values))
            elif 0 <= index < len(options):
                self._toggle_multi(index)

    def _on_message(self, message: InboundMessage) -> None:
        text = (message.text or message.caption or "").strip()
        if not text:
            return
        lowered = text.lower()
        if lowered in _CANCEL_WORDS:
            self._record("cancelled")
            self._status = "cancelled"
            return
        if lowered in _BACK_WORDS and self._mode != "summary":
            if self._mode == "correct":
                self._render_summary()
            else:
                self._go_back()
            return
        if self._mode == "summary":
            if lowered in _YES_WORDS:
                self._confirm()
            elif lowered in _NO_WORDS:
                self._render_correct_menu()
            return
        if self._mode == "correct":
            if lowered.isdigit():
                index = int(lowered)
                if 1 <= index <= len(self.spec.questions):
                    self._jump_to(index - 1)
            return

        question = self._current()
        if question.type in ("choice", "confirm"):
            options = self._options_for(question)
            if lowered.isdigit():
                index = int(lowered)
                if 1 <= index <= len(options):
                    self._accept(options[index - 1].resolved_value())
                return
            for option in options:
                if lowered in (option.resolved_value().lower(), option.label.lower()):
                    self._accept(option.resolved_value())
                    return
            self._reject("Elige una de las opciones.")
            return
        if question.type == "multi":
            self._reject("Selecciona opciones con los botones y pulsa «✅ Listo».")
            return

        value = text
        if question.type == "number":
            value, valid = _parse_number(text)
            if not valid:
                self._reject("Escribe un número válido (por ejemplo 42 o 3.5).")
                return
        if question.required and not value:
            self._reject("Este campo es obligatorio.")
            return
        validator = self._validators.get(question.id)
        if validator is not None and value:
            if validator.fullmatch(value) is None:
                self._reject(f"El valor no cumple el formato esperado: {question.validate}")
                return
        self._accept(value)

    # -- cierre ----------------------------------------------------------
    def _finish(self, status: str, started_at: float) -> FormResult:
        try:
            if status == "completed":
                text = f"{self._summary_html()}\n\n✅ Confirmado."
                parse_mode: str | None = "HTML"
            elif status == "cancelled":
                text, parse_mode = "🚫 Formulario cancelado.", None
            elif status == "timeout":
                text, parse_mode = "⏰ Formulario caducado.", None
            else:
                text, parse_mode = "⚠️ El formulario no pudo continuar.", None
            if self._message_id is not None:
                self._edit_message(text, parse_mode, inline_keyboard([]))
        except Exception:
            pass
        finally:
            self._close()
        return self._result(status, started_at, error=self._error if status == "error" else None)

    def _result(self, status: str, started_at: float, error: str | None = None) -> FormResult:
        return FormResult(
            status=status,  # type: ignore[arg-type]
            form=self.spec.name,
            responses=dict(self._responses),
            started_at=started_at,
            elapsed=self._elapsed(),
            message_id=self._message_id,
            history=list(self._history),
            error=error,
        )
