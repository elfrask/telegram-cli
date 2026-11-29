"""Unitarios de ``telegram_cli.menus`` con un cliente IPC falso en memoria.

No hay daemon ni red: ``FakeClient`` implementa ``call``/``subscribe`` y el test
inyecta los eventos (callbacks y mensajes) como lo haría el daemon.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Callable

import pytest

from telegram_cli import formats
from telegram_cli.menus import (
    FormEngine,
    MenuEngine,
    MenuError,
    detect_spec_kind,
    form_from_dict,
    load_spec,
    menu_from_dict,
)
from telegram_cli.protocol import FormSpec, MenuSpec, Op

CHAT_ID = 424242
OTHER_CHAT = 999999


# ---------------------------------------------------------------------------
# Cliente falso
# ---------------------------------------------------------------------------
class FakeSubscription:
    def __init__(self, client: "FakeClient") -> None:
        self.client = client
        self.closed = False

    def get(self, timeout: float = 60.0) -> dict | None:
        deadline = time.monotonic() + max(0.0, timeout)
        with self.client.cv:
            while not self.client.events:
                left = deadline - time.monotonic()
                if left <= 0 or self.closed:
                    return None
                self.client.cv.wait(min(left, 0.05))
            return self.client.events.pop(0)

    def close(self) -> None:
        self.closed = True


class FakeClient:
    def __init__(self) -> None:
        self.cv = threading.Condition()
        self.events: list[dict[str, Any]] = []
        self.sent: list[dict[str, Any]] = []
        self.edits: list[dict[str, Any]] = []
        self.answered: list[dict[str, Any]] = []
        self.other_calls: list[tuple[str, dict]] = []
        self.subscriptions: list[FakeSubscription] = []
        self.subscribed_chat_ids: list[Any] = []
        self._next_message_id = 1000

    # -- transporte -------------------------------------------------------
    def call(self, op: str, params: dict | None = None, *, timeout: float = 30.0) -> dict:
        params = dict(params or {})
        with self.cv:
            if op == Op.SEND:
                self._next_message_id += 1
                message_id = self._next_message_id
                entry = {
                    "message_id": message_id,
                    "text": params.get("text"),
                    "parse_mode": params.get("parse_mode"),
                    "reply_markup": params.get("reply_markup"),
                    "files": params.get("files"),
                }
                self.sent.append(entry)
                return {"message_ids": [message_id], "sent_at": time.time()}
            if op == Op.EDIT:
                self.edits.append(
                    {
                        "message_id": params.get("message_id"),
                        "text": params.get("text"),
                        "parse_mode": params.get("parse_mode"),
                        "reply_markup": params.get("reply_markup"),
                    }
                )
                return {"ok": True, "message_id": params.get("message_id")}
            if op == Op.ANSWER_CALLBACK:
                self.answered.append(params)
                return {"ok": True}
            self.other_calls.append((op, params))
            return {"ok": True}

    def subscribe(self, *, chat_ids: Any = None, timeout: float = 5.0) -> FakeSubscription:
        with self.cv:
            self.subscribed_chat_ids.append(chat_ids)
            subscription = FakeSubscription(self)
            self.subscriptions.append(subscription)
            return subscription

    def close(self) -> None:
        for subscription in self.subscriptions:
            subscription.close()

    # -- inyección de eventos --------------------------------------------
    def push_callback(
        self,
        data: str,
        *,
        chat_id: int = CHAT_ID,
        message_id: int = 1001,
        is_owner: bool = True,
        callback_id: str | None = None,
    ) -> None:
        event = {
            "event": "update",
            "data": {
                "kind": "callback",
                "callback": {
                    "update_id": len(self.events) + 1,
                    "callback_query_id": callback_id or f"cb{len(self.answered) + 100}",
                    "chat_id": chat_id,
                    "message_id": message_id,
                    "data": data,
                    "is_owner": is_owner,
                },
            },
        }
        with self.cv:
            self.events.append(event)
            self.cv.notify_all()

    def push_message(
        self,
        text: str,
        *,
        chat_id: int = CHAT_ID,
        is_owner: bool = True,
        caption: str | None = None,
    ) -> None:
        event = {
            "event": "update",
            "data": {
                "kind": "message",
                "message": {
                    "update_id": len(self.events) + 1,
                    "chat_id": chat_id,
                    "text": text,
                    "caption": caption,
                    "is_owner": is_owner,
                },
            },
        }
        with self.cv:
            self.events.append(event)
            self.cv.notify_all()

    # -- esperas ----------------------------------------------------------
    def wait_sent(self, predicate: Callable[[dict], bool] | None = None, timeout: float = 5.0) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            with self.cv:
                for entry in self.sent:
                    if predicate is None or predicate(entry):
                        return entry
            if time.monotonic() >= deadline:
                raise TimeoutError(f"sin envío; sent={self.sent}")
            time.sleep(0.01)

    def wait_edits(self, count: int, timeout: float = 5.0) -> list[dict]:
        deadline = time.monotonic() + timeout
        while True:
            with self.cv:
                if len(self.edits) >= count:
                    return list(self.edits)
            if time.monotonic() >= deadline:
                raise TimeoutError(f"se esperaban {count} ediciones; edits={self.edits}")
            time.sleep(0.01)


# ---------------------------------------------------------------------------
# Helpers de botones y ejecución en hilo
# ---------------------------------------------------------------------------
def _buttons(markup: dict | None) -> list[dict]:
    if not markup:
        return []
    return [button for row in markup.get("inline_keyboard") or [] for button in row]


def _find_button(markup: dict | None, text: str) -> dict:
    for button in _buttons(markup):
        if text.lower() in str(button.get("text", "")).lower():
            return button
    raise AssertionError(f"no existe botón con {text!r}; hay {_buttons(markup)}")


def _rid(markup: dict | None) -> str:
    for button in _buttons(markup):
        parsed = formats.parse_callback_data(button.get("callback_data"))
        if parsed:
            return parsed[0]
    raise AssertionError(f"sin callback_data en {markup!r}")


def _index(markup: dict | None, text: str) -> int:
    parsed = formats.parse_callback_data(_find_button(markup, text).get("callback_data"))
    assert parsed is not None
    return parsed[1] if parsed[1] is not None else 0


def _start_engine(engine: Any) -> tuple[threading.Thread, dict]:
    result: dict[str, Any] = {}

    def target() -> None:
        result["value"] = engine.run()

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread, result


def _join(thread: threading.Thread, result: dict, timeout: float = 5.0) -> Any:
    thread.join(timeout=timeout)
    assert not thread.is_alive(), "el motor no terminó a tiempo"
    assert "value" in result, "el motor no devolvió resultado"
    return result["value"]


# ---------------------------------------------------------------------------
# Especificaciones
# ---------------------------------------------------------------------------
MENU_DICT = {
    "name": "demo",
    "start": "main",
    "nodes": {
        "main": {
            "text": "Elige categoría",
            "options": [
                {"label": "A", "value": "a", "next": "sub"},
                {"label": "B", "value": "b"},
            ],
        },
        "sub": {"text": "Submenú", "options": ["X", "Y"]},
    },
}

FORM_DICT = {
    "name": "contacto",
    "title": "Contacto",
    "questions": [
        {"id": "nombre", "text": "Nombre", "type": "text", "validate": "^[A-Za-zÁÉÍÓÚáéíóúñ]+$"},
        {"id": "edad", "text": "Edad", "type": "number"},
        {"id": "color", "text": "Color", "type": "choice",
         "options": [{"label": "Rojo", "value": "Rojo"}, {"label": "Azul", "value": "blue"}]},
        {"id": "ok", "text": "¿Confirmas?", "type": "confirm"},
    ],
}


# ---------------------------------------------------------------------------
# Carga de especificaciones
# ---------------------------------------------------------------------------
def test_load_spec_json_and_detect(tmp_path: Path) -> None:
    menu_file = tmp_path / "menu.json"
    menu_file.write_text(json.dumps(MENU_DICT), encoding="utf-8")
    data = load_spec(menu_file)
    assert detect_spec_kind(data) == "menu"
    assert menu_from_dict(data).name == "demo"

    form_file = tmp_path / "form.json"
    form_file.write_text(json.dumps(FORM_DICT), encoding="utf-8")
    assert detect_spec_kind(load_spec(form_file)) == "form"
    assert form_from_dict(load_spec(form_file)).name == "contacto"


def test_load_spec_yaml(tmp_path: Path) -> None:
    yaml = pytest.importorskip("yaml")
    path = tmp_path / "menu.yaml"
    path.write_text(yaml.safe_dump(MENU_DICT, allow_unicode=True), encoding="utf-8")
    assert detect_spec_kind(load_spec(path)) == "menu"


def test_load_spec_errors(tmp_path: Path) -> None:
    with pytest.raises(MenuError):
        load_spec(tmp_path / "no-existe.json")
    bad = tmp_path / "malo.json"
    bad.write_text("{no json", encoding="utf-8")
    with pytest.raises(MenuError):
        load_spec(bad)
    array = tmp_path / "array.json"
    array.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(MenuError):
        load_spec(array)


def test_detect_spec_kind_errors_and_explicit() -> None:
    assert detect_spec_kind({"kind": "form", "questions": []}) == "form"
    assert detect_spec_kind({"type": "menu", "nodes": {}}) == "menu"
    with pytest.raises(MenuError):
        detect_spec_kind({})
    with pytest.raises(MenuError):
        detect_spec_kind("no dict")  # type: ignore[arg-type]


def test_menu_from_dict_invalid() -> None:
    with pytest.raises(MenuError):
        menu_from_dict({"start": "nope", "nodes": {"main": {"text": "x"}}})
    with pytest.raises(MenuError):
        form_from_dict({"questions": []})


# ---------------------------------------------------------------------------
# MenuEngine: navegación
# ---------------------------------------------------------------------------
def test_menu_navigation_forward_back_and_complete() -> None:
    client = FakeClient()
    spec = MenuSpec.from_dict(MENU_DICT)
    engine = MenuEngine(client, spec, chat_id=CHAT_ID, timeout=10)
    thread, result = _start_engine(engine)

    first = client.wait_sent()
    assert "Elige categoría" in first["text"]
    assert client.subscribed_chat_ids[0] == [CHAT_ID]
    rid = _rid(first["reply_markup"])
    message_id = first["message_id"]

    # Entrar en el submenú.
    client.push_callback(formats.callback_data(rid, _index(first["reply_markup"], "A")),
                         message_id=message_id)
    client.wait_edits(1)
    assert "Submenú" in client.edits[-1]["text"]
    assert _index(client.edits[-1]["reply_markup"], "Atrás") == -2

    # Volver atrás: se edita el MISMO mensaje y vuelve al nodo raíz.
    client.push_callback(formats.callback_data(rid, -2), message_id=message_id)
    client.wait_edits(2)
    assert "Elige categoría" in client.edits[-1]["text"]
    assert "Atrás" not in [button["text"] for button in _buttons(client.edits[-1]["reply_markup"])]

    # Elegir B completa el menú.
    client.push_callback(formats.callback_data(rid, _index(client.edits[-1]["reply_markup"], "B")),
                         message_id=message_id)
    menu_result = _join(thread, result)

    assert menu_result.status == "completed"
    assert menu_result.menu == "demo"
    assert menu_result.answers == {"main": "b"}
    assert menu_result.path == ["main"]
    assert menu_result.final_node == "main"
    assert menu_result.message_id == message_id
    assert menu_result.error is None

    # Todas las ediciones son sobre el mismo mensaje (no spamea) y sin teclado.
    assert all(edit["message_id"] == message_id for edit in client.edits)
    assert client.edits[-1]["reply_markup"] == {"inline_keyboard": []}
    assert "✅ b" in client.edits[-1]["text"]
    # Todo callback se respondió (el spinner del móvil desaparece).
    assert len(client.answered) == 3
    assert len(client.sent) == 1


def test_menu_completes_in_child_node() -> None:
    client = FakeClient()
    engine = MenuEngine(client, MenuSpec.from_dict(MENU_DICT), chat_id=CHAT_ID, timeout=10)
    thread, result = _start_engine(engine)
    first = client.wait_sent()
    rid = _rid(first["reply_markup"])
    client.push_callback(formats.callback_data(rid, _index(first["reply_markup"], "A")))
    client.wait_edits(1)
    client.push_callback(formats.callback_data(rid, _index(client.edits[-1]["reply_markup"], "X")))
    menu_result = _join(thread, result)
    assert menu_result.status == "completed"
    assert menu_result.path == ["main", "sub"]
    assert menu_result.answers == {"main": "a", "sub": "X"}
    assert menu_result.final_node == "sub"
    assert "✅ X" in client.edits[-1]["text"]


def test_menu_text_answers_numeric_back_and_cancel() -> None:
    client = FakeClient()
    engine = MenuEngine(client, MenuSpec.from_dict(MENU_DICT), chat_id=CHAT_ID, timeout=10)
    thread, result = _start_engine(engine)
    client.wait_sent()
    # "1" selecciona la opción A (índice 0) sin tocar botones.
    client.push_message("1")
    client.wait_edits(1)
    assert "Submenú" in client.edits[-1]["text"]
    # "atrás" vuelve.
    client.push_message("atras")
    client.wait_edits(2)
    assert "Elige categoría" in client.edits[-1]["text"]
    # "cancelar" cierra.
    client.push_message("cancelar")
    menu_result = _join(thread, result)
    assert menu_result.status == "cancelled"
    assert client.edits[-1]["text"] == "🚫 Menú cancelado."
    assert client.answered == []


def test_menu_cancel_button() -> None:
    client = FakeClient()
    engine = MenuEngine(client, MenuSpec.from_dict(MENU_DICT), chat_id=CHAT_ID, timeout=10)
    thread, result = _start_engine(engine)
    first = client.wait_sent()
    rid = _rid(first["reply_markup"])
    client.push_callback(formats.callback_data(rid, _index(first["reply_markup"], "Cancelar")))
    menu_result = _join(thread, result)
    assert menu_result.status == "cancelled"
    assert client.edits[-1]["text"] == "🚫 Menú cancelado."


def test_menu_timeout() -> None:
    client = FakeClient()
    engine = MenuEngine(client, MenuSpec.from_dict(MENU_DICT), chat_id=CHAT_ID, timeout=0.25)
    thread, result = _start_engine(engine)
    client.wait_sent()
    start = time.monotonic()
    menu_result = _join(thread, result, timeout=5)
    assert menu_result.status == "timeout"
    assert time.monotonic() - start < 3
    assert "caducado" in client.edits[-1]["text"]
    assert menu_result.elapsed is not None and menu_result.elapsed >= 0.2


def test_menu_ignores_other_chats_and_users() -> None:
    client = FakeClient()
    engine = MenuEngine(client, MenuSpec.from_dict(MENU_DICT), chat_id=CHAT_ID, timeout=0.5)
    thread, result = _start_engine(engine)
    first = client.wait_sent()
    rid = _rid(first["reply_markup"])
    client.push_callback(formats.callback_data(rid, 0), chat_id=OTHER_CHAT)
    client.push_message("1", chat_id=OTHER_CHAT)
    # También se ignoran updates sin is_owner cuando no hay chat fijo.
    menu_result = _join(thread, result, timeout=5)
    assert menu_result.status == "timeout"
    # Murió por timeout sin navegar: solo el edit final de cierre.
    assert all("Submenú" not in edit["text"] for edit in client.edits)
    assert menu_result.answers == {}


def test_menu_ignores_unrelated_callbacks() -> None:
    client = FakeClient()
    engine = MenuEngine(client, MenuSpec.from_dict(MENU_DICT), chat_id=CHAT_ID, timeout=0.5)
    thread, result = _start_engine(engine)
    client.wait_sent()
    client.push_callback("tgc:otro-rid:0")
    client.push_callback("datos-ajenos")
    menu_result = _join(thread, result, timeout=5)
    assert menu_result.status == "timeout"
    assert all("Submenú" not in edit["text"] for edit in client.edits)


# ---------------------------------------------------------------------------
# MenuEngine: acciones y validación
# ---------------------------------------------------------------------------
def test_menu_actions_send_text_and_file(tmp_path: Path) -> None:
    file_path = tmp_path / "recibo.txt"
    file_path.write_text("contenido", encoding="utf-8")
    spec_dict = {
        "name": "acciones",
        "start": "main",
        "options": [],
        "nodes": {
            "main": {
                "text": "Inicio",
                "action": {"kind": "send_text", "text": "hola desde acción"},
                "options": [{"label": "Archivo", "value": "file", "next": "file"}],
            },
            "file": {
                "text": "Archivo",
                "action": {"kind": "send_file", "path": str(file_path), "caption": "recibo"},
                "options": [{"label": "Fin", "value": "fin"}],
            },
        },
    }
    client = FakeClient()
    engine = MenuEngine(client, MenuSpec.from_dict(spec_dict), chat_id=CHAT_ID, timeout=10)
    thread, result = _start_engine(engine)
    first = client.wait_sent()
    assert "Inicio" in first["text"]
    action = client.wait_sent(lambda entry: entry["text"] == "hola desde acción", timeout=2)
    assert action["parse_mode"] == "HTML"
    rid = _rid(first["reply_markup"])
    client.push_callback(formats.callback_data(rid, 0))
    client.wait_edits(1)
    sent_file = client.wait_sent(lambda entry: entry["files"] is not None, timeout=2)
    assert sent_file["files"][0]["path"] == str(file_path)
    client.push_callback(formats.callback_data(rid, 0))
    _join(thread, result)


def test_menu_validation_errors() -> None:
    client = FakeClient()
    cases = [
        # from_dict valida el spec; si lanza ValueError, ya es un error controlado.
        {"name": "vacio", "nodes": {}},
        {"name": "start", "start": "nope", "nodes": {"main": {"text": "x"}}},
        {
            "name": "target",
            "nodes": {"main": {"text": "x", "options": [{"label": "A", "next": "no-existe"}]}},
        },
        {
            "name": "next-map",
            "nodes": {"main": {"text": "x", "next": {"A": "no-existe"}}},
        },
    ]
    for data in cases:
        try:
            spec = MenuSpec.from_dict(data)
        except ValueError:
            continue  # validación temprana del protocolo: aceptable
        engine = MenuEngine(client, spec, chat_id=CHAT_ID, timeout=1)
        result = engine.run()
        assert result.status == "error", data
        assert result.error
    assert client.sent == []


def test_menu_actions_validation_errors() -> None:
    client = FakeClient()
    for action in (
        {"kind": "volar"},
        {"kind": "send_file"},
        {"kind": "send_text"},
    ):
        spec = MenuSpec.from_dict(
            {"name": "accion", "nodes": {"main": {"text": "x", "action": action}}}
        )
        result = MenuEngine(client, spec, chat_id=CHAT_ID, timeout=1).run()
        assert result.status == "error"
        assert result.error
    assert client.sent == []


def test_menu_engine_without_nodes_returns_error() -> None:
    # Un MenuSpec vacío construido directamente (sin from_dict) se valida en run().
    result = MenuEngine(FakeClient(), MenuSpec(), timeout=1).run()
    assert result.status == "error"
    assert "nodos" in (result.error or "").lower()


# ---------------------------------------------------------------------------
# FormEngine: flujo completo con validación y resumen
# ---------------------------------------------------------------------------
def test_form_full_flow_with_validation_and_summary() -> None:
    client = FakeClient()
    engine = FormEngine(client, FormSpec.from_dict(FORM_DICT), chat_id=CHAT_ID, timeout=10)
    thread, result = _start_engine(engine)
    first = client.wait_sent()
    assert "Pregunta 1/4" in first["text"]
    rid = _rid(first["reply_markup"])
    message_id = first["message_id"]

    # Validación: nombre no válido -> se queda en la misma pregunta con error.
    client.push_message("123")
    client.wait_edits(1)
    assert "no cumple el formato" in client.edits[-1]["text"]
    assert "Pregunta 1/4" in client.edits[-1]["text"]

    client.push_message("Ana")
    client.wait_edits(2)
    assert "Pregunta 2/4" in client.edits[-1]["text"]

    # Número inválido -> error; válido -> avanza.
    client.push_message("no-es-numero")
    client.wait_edits(3)
    assert "número válido" in client.edits[-1]["text"]
    client.push_message("42")
    client.wait_edits(4)
    assert "Pregunta 3/4" in client.edits[-1]["text"]

    # Elección por botón (Azul -> value "blue").
    client.push_callback(
        formats.callback_data(rid, _index(client.edits[-1]["reply_markup"], "Azul")),
        message_id=message_id,
    )
    client.wait_edits(5)
    assert "Pregunta 4/4" in client.edits[-1]["text"]

    # Confirmación por botón.
    client.push_callback(
        formats.callback_data(rid, _index(client.edits[-1]["reply_markup"], "Sí"))
    )
    client.wait_edits(6)
    assert "¿Todo correcto?" in client.edits[-1]["text"]

    client.push_message("si")
    form_result = _join(thread, result)

    assert form_result.status == "completed"
    assert form_result.form == "contacto"
    assert form_result.responses == {
        "nombre": "Ana",
        "edad": "42",
        "color": "blue",
        "ok": "si",
    }
    assert form_result.error is None
    assert all(edit["message_id"] == message_id for edit in client.edits)
    assert "✅ Confirmado." in client.edits[-1]["text"]
    assert client.edits[-1]["reply_markup"] == {"inline_keyboard": []}
    # Cada callback (3: Azul, Sí, y el de abrir el submenú no aplica aquí)...
    assert len(client.answered) == 2
    assert any(entry["event"] == "confirmed" for entry in form_result.history)


def test_form_back_removes_previous_answer() -> None:
    spec = FormSpec.from_dict(
        {
            "name": "dos",
            "summary": False,
            "questions": [
                {"id": "a", "text": "A", "type": "text"},
                {"id": "b", "text": "B", "type": "text"},
            ],
        }
    )
    client = FakeClient()
    engine = FormEngine(client, spec, chat_id=CHAT_ID, timeout=10)
    thread, result = _start_engine(engine)
    client.wait_sent()
    client.push_message("primero")
    client.wait_edits(1)
    client.push_message("atras")
    client.wait_edits(2)
    assert "Pregunta 1/2" in client.edits[-1]["text"]
    client.push_message("segundo")
    client.wait_edits(3)
    client.push_message("dos")
    form_result = _join(thread, result)
    assert form_result.status == "completed"
    assert form_result.responses == {"a": "segundo", "b": "dos"}


def test_form_skip_optional_question() -> None:
    spec = FormSpec.from_dict(
        {
            "name": "opcional",
            "summary": False,
            "questions": [
                {"id": "op", "text": "Opcional", "type": "text", "required": False},
                {"id": "req", "text": "Obligatoria", "type": "text"},
            ],
        }
    )
    client = FakeClient()
    engine = FormEngine(client, spec, chat_id=CHAT_ID, timeout=10)
    thread, result = _start_engine(engine)
    first = client.wait_sent()
    client.push_callback(
        formats.callback_data(_rid(first["reply_markup"]),
                              _index(first["reply_markup"], "Omitir"))
    )
    client.wait_edits(1)
    assert "Pregunta 2/2" in client.edits[-1]["text"]
    client.push_message("x")
    form_result = _join(thread, result)
    assert form_result.status == "completed"
    assert form_result.responses == {"op": "", "req": "x"}


def test_form_use_default_and_default_with_summary() -> None:
    spec = FormSpec.from_dict(
        {
            "name": "default",
            "summary": False,
            "questions": [
                {"id": "q", "text": "¿Nombre?", "type": "text", "default": "Ana"},
                {"id": "z", "text": "Fin", "type": "text"},
            ],
        }
    )
    client = FakeClient()
    engine = FormEngine(client, spec, chat_id=CHAT_ID, timeout=10)
    thread, result = _start_engine(engine)
    first = client.wait_sent()
    client.push_callback(
        formats.callback_data(_rid(first["reply_markup"]),
                              _index(first["reply_markup"], "Usar por defecto"))
    )
    client.wait_edits(1)
    client.push_message("fin")
    form_result = _join(thread, result)
    assert form_result.responses == {"q": "Ana", "z": "fin"}


def test_form_cancel_timeout_and_other_chat() -> None:
    spec = FormSpec.from_dict(
        {"name": "c", "questions": [{"id": "q", "text": "Q", "type": "text"}]}
    )
    # Cancelar con el botón.
    client = FakeClient()
    engine = FormEngine(client, spec, chat_id=CHAT_ID, timeout=10)
    thread, result = _start_engine(engine)
    first = client.wait_sent()
    client.push_callback(
        formats.callback_data(_rid(first["reply_markup"]),
                              _index(first["reply_markup"], "Cancelar"))
    )
    form_result = _join(thread, result)
    assert form_result.status == "cancelled"
    assert client.edits[-1]["text"] == "🚫 Formulario cancelado."

    # Timeout sin interacción.
    client = FakeClient()
    engine = FormEngine(client, spec, chat_id=CHAT_ID, timeout=0.25)
    thread, result = _start_engine(engine)
    client.wait_sent()
    form_result = _join(thread, result, timeout=5)
    assert form_result.status == "timeout"
    assert "caducado" in client.edits[-1]["text"]

    # Mensajes de otro chat no cuentan.
    client = FakeClient()
    engine = FormEngine(client, spec, chat_id=CHAT_ID, timeout=0.3)
    thread, result = _start_engine(engine)
    client.wait_sent()
    client.push_message("respuesta", chat_id=OTHER_CHAT)
    form_result = _join(thread, result, timeout=5)
    assert form_result.status == "timeout"
    assert form_result.responses == {}


def test_form_multi_selection() -> None:
    spec = FormSpec.from_dict(
        {
            "name": "multi",
            "summary": False,
            "questions": [
                {
                    "id": "intereses",
                    "text": "Intereses",
                    "type": "multi",
                    "options": [{"label": "A", "value": "a"}, {"label": "B", "value": "b"}],
                }
            ],
        }
    )
    client = FakeClient()
    engine = FormEngine(client, spec, chat_id=CHAT_ID, timeout=10)
    thread, result = _start_engine(engine)
    first = client.wait_sent()
    rid = _rid(first["reply_markup"])
    client.push_callback(formats.callback_data(rid, 0))
    client.wait_edits(1)
    client.push_callback(formats.callback_data(rid, 1))
    client.wait_edits(2)
    client.push_callback(formats.callback_data(rid, -20))  # CB_MULTI_DONE
    form_result = _join(thread, result)
    assert form_result.status == "completed"
    assert form_result.responses == {"intereses": "a, b"}


def test_form_correct_flow_from_summary() -> None:
    spec = FormSpec.from_dict(
        {
            "name": "correccion",
            "questions": [
                {"id": "a", "text": "Pregunta A", "type": "text"},
                {"id": "b", "text": "Pregunta B", "type": "text"},
            ],
        }
    )
    client = FakeClient()
    engine = FormEngine(client, spec, chat_id=CHAT_ID, timeout=10)
    thread, result = _start_engine(engine)
    client.wait_sent()
    client.push_message("uno")
    client.wait_edits(1)
    client.push_message("dos")
    client.wait_edits(2)
    assert "¿Todo correcto?" in client.edits[-1]["text"]

    rid = _rid(client.edits[-1]["reply_markup"])
    # Corregir -> menú de preguntas -> volver a la primera.
    client.push_callback(formats.callback_data(rid, -11))  # CB_CORRECT
    client.wait_edits(3)
    assert "corregir" in client.edits[-1]["text"].lower()
    client.push_callback(formats.callback_data(rid, 0))
    client.wait_edits(4)
    assert "Pregunta 1/2" in client.edits[-1]["text"]
    client.push_message("uno-corregido")
    client.wait_edits(5)
    assert "¿Todo correcto?" in client.edits[-1]["text"]
    client.push_callback(formats.callback_data(rid, -10))  # CB_CONFIRM
    form_result = _join(thread, result)
    assert form_result.status == "completed"
    assert form_result.responses == {"a": "uno-corregido", "b": "dos"}


def test_form_validation_errors() -> None:
    cases = [
        {"questions": []},
        {"questions": [{"id": "q", "text": "Q", "type": "inventado"}]},
        {"questions": [{"id": "q", "text": "Q", "type": "choice"}]},
        {"questions": [
            {"id": "q", "text": "Q", "type": "text", "validate": "[invalido"},
        ]},
        {"questions": [
            {"id": "q", "text": "Q", "type": "text"},
            {"id": "q", "text": "Otra", "type": "text"},
        ]},
    ]
    for data in cases:
        client = FakeClient()
        try:
            spec = FormSpec.from_dict(data)
        except ValueError:
            continue  # validación temprana del protocolo: aceptable
        engine = FormEngine(client, spec, chat_id=CHAT_ID, timeout=1)
        result = engine.run()
        assert result.status == "error", data
        assert result.error


def test_form_engine_without_questions_returns_error() -> None:
    result = FormEngine(FakeClient(), FormSpec(), timeout=1).run()
    assert result.status == "error"
    assert "preguntas" in (result.error or "").lower()


def test_form_choice_text_fallback_and_reject() -> None:
    spec = FormSpec.from_dict(
        {
            "name": "choice",
            "summary": False,
            "questions": [
                {
                    "id": "color",
                    "text": "Color",
                    "type": "choice",
                    "options": ["Rojo", "Azul"],
                }
            ],
        }
    )
    client = FakeClient()
    engine = FormEngine(client, spec, chat_id=CHAT_ID, timeout=10)
    thread, result = _start_engine(engine)
    client.wait_sent()
    # Texto libre que no es opción -> rechazo y sigue en la pregunta.
    client.push_message("verde")
    client.wait_edits(1)
    assert "Elige una de las opciones" in client.edits[-1]["text"]
    # Nombre de opción en texto -> aceptada.
    client.push_message("azul")
    form_result = _join(thread, result)
    assert form_result.status == "completed"
    assert form_result.responses == {"color": "Azul"}
