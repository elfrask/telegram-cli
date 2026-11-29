"""Unitarios de ``telegram_cli.protocol`` (interfaz congelada entre módulos)."""

from __future__ import annotations

import json

import pytest

from telegram_cli import protocol as p


# ---------------------------------------------------------------------------
# Constantes y códigos de salida
# ---------------------------------------------------------------------------
def test_constants_are_consistent() -> None:
    assert p.VERSION and isinstance(p.VERSION, str)
    assert p.API_BASE_DEFAULT.startswith("https://")
    assert p.MAX_MESSAGE_LEN == 4096
    assert p.MAX_CAPTION_LEN == 1024
    assert 0 < p.CALLBACK_MAX_BYTES <= 64
    assert p.CALLBACK_PREFIX == "tgc"
    assert p.IPC_MAX_LINE > 0
    assert p.QUEUE_MAX > 0


def test_exit_codes_are_unique_and_documented() -> None:
    codes = [
        p.EXIT_OK,
        p.EXIT_ERROR,
        p.EXIT_USAGE,
        p.EXIT_TIMEOUT,
        p.EXIT_NOT_LINKED,
        p.EXIT_DAEMON,
        p.EXIT_DENIED,
        p.EXIT_TELEGRAM,
        p.EXIT_QR,
        p.EXIT_CONFLICT,
    ]
    assert len(codes) == len(set(codes))
    assert set(p.EXIT_CODES) == set(codes)
    assert p.EXIT_OK == 0
    assert p.EXIT_TIMEOUT == 3
    assert p.EXIT_NOT_LINKED == 4
    assert p.EXIT_CONFLICT == 9


def test_op_and_evt_names() -> None:
    ops = {value for name, value in vars(p.Op).items() if not name.startswith("_")}
    assert {"ping", "status", "send", "ask", "ask_start", "ask_result", "cancel",
            "pending", "subscribe", "inbox_list", "inbox_get", "history",
            "set_commands", "shutdown"} <= ops
    events = {value for name, value in vars(p.Evt).items() if not name.startswith("_")}
    assert {"accepted", "update", "answer", "timeout", "cancelled", "subscribed",
            "done", "error"} <= events


# ---------------------------------------------------------------------------
# Serialización genérica
# ---------------------------------------------------------------------------
def test_dumps_is_compact_utf8_json() -> None:
    raw = p.dumps({"texto": "canción", "n": 1})
    assert raw == '{"texto":"canción","n":1}'
    assert p.loads(raw) == {"texto": "canción", "n": 1}
    assert p.loads(raw.encode("utf-8")) == {"texto": "canción", "n": 1}


def test_to_dict_handles_dataclasses_lists_tuples_dicts() -> None:
    owner = p.Owner(user_id=1, chat_id=1, username="x")
    payload = p.to_dict({"owners": [owner], "pair": (1, 2), "nested": {"o": owner}})
    assert payload["owners"][0] == {
        "user_id": 1,
        "chat_id": 1,
        "username": "x",
        "first_name": None,
        "linked_at": 0.0,
        "link_method": "token",
    }
    assert payload["pair"] == [1, 2]
    assert payload["nested"]["o"]["user_id"] == 1
    # No muta el original
    assert isinstance(owner, p.Owner)


def test_to_dict_plain_values_pass_through() -> None:
    assert p.to_dict(3) == 3
    assert p.to_dict(None) is None
    assert p.to_dict("x") == "x"


def test_from_dict_ignores_unknown_keys() -> None:
    owner = p.from_dict(p.Owner, {"user_id": 7, "chat_id": 8, "unknown": "ignored"})
    assert owner.user_id == 7 and owner.chat_id == 8
    # Sin datos usa el constructor por defecto (algunos modelos tienen campos
    # obligatorios, como Owner; otros admiten construcción vacía).
    assert p.from_dict(p.HistoryRecord, None).direction == "out"
    assert p.from_dict(p.HistoryRecord, {}).ok is True


# ---------------------------------------------------------------------------
# Vinculación
# ---------------------------------------------------------------------------
def test_owner_roundtrip() -> None:
    owner = p.Owner(user_id=42, chat_id=42, username="ana", first_name="Ana",
                    linked_at=123.5, link_method="qr")
    again = p.Owner.from_dict(p.to_dict(owner))
    assert again == owner
    assert p.Owner.from_dict(None) is None
    assert p.Owner.from_dict({}) is None


def test_link_info_lifecycle() -> None:
    link = p.LinkInfo(bot_id=1, bot_username="bot", bot_name="Bot", linked_at=1.0,
                      link_method="token", token_enc={"v": 1, "alg": "aes-256-gcm"})
    link.owner = p.Owner(user_id=9, chat_id=9)
    assert link.has_token is True
    assert link.is_linked is True

    restored = p.LinkInfo.from_dict(link.to_dict())
    assert restored.owner is not None and restored.owner.user_id == 9
    assert restored.token_enc == link.token_enc
    assert restored.is_linked is True

    # Sin token u owner no está vinculado.
    assert p.LinkInfo().is_linked is False
    naked = p.LinkInfo(owner=p.Owner(user_id=1, chat_id=1))
    assert naked.is_linked is False
    assert p.LinkInfo.from_dict(None).is_linked is False


def test_link_info_with_pairing_and_unknown_keys() -> None:
    data = {
        "version": 1,
        "bot_username": "b",
        "pairing": {"method": "token", "code_hash": "h", "expires_at": 99.0,
                    "attempts": 2, "consumed": False},
        "owner": {"user_id": 5, "chat_id": 5},
        "basura": {"x": 1},
    }
    link = p.LinkInfo.from_dict(data)
    assert link.bot_username == "b"
    assert link.pairing is not None
    assert link.pairing.code_hash == "h"
    assert link.pairing.attempts == 2
    assert link.owner is not None and link.owner.user_id == 5


def test_pairing_state_expiry_and_ttl() -> None:
    future = p.PairingState(expires_at=p.now() + 60)
    assert future.is_expired() is False
    assert 50 < future.ttl_left() <= 60

    past = p.PairingState(expires_at=p.now() - 10)
    assert past.is_expired() is True
    assert past.ttl_left() == 0.0

    no_ttl = p.PairingState()
    assert no_ttl.is_expired() is False
    assert no_ttl.ttl_left() == 0.0


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
def test_settings_defaults() -> None:
    settings = p.Settings()
    assert settings.version == 1
    assert settings.security.allow_others is False
    assert settings.security.auto_download is True
    assert settings.ui.locale == "es"
    assert settings.actions.poll_timeout == 30
    assert settings.default("ask_timeout", 12.0) == 12.0


def test_settings_default_coercion() -> None:
    settings = p.Settings(defaults={"ask": "15", "bad": "x"})
    assert settings.default("ask", 1.0) == 15.0
    assert settings.default("bad", 7.0) == 7.0
    assert settings.default("missing", 3.0) == 3.0


def test_settings_roundtrip_and_partial_data() -> None:
    settings = p.Settings()
    settings.security.allow_groups = True
    settings.security.allowed_user_ids = [1, 2]
    settings.ui.locale = "en"
    settings.templates = {"done": "✔ {title}"}
    settings.defaults = {"ask_timeout": 30.0}
    restored = p.Settings.from_dict(settings.to_dict())
    assert restored.security.allow_groups is True
    assert restored.security.allowed_user_ids == [1, 2]
    assert restored.ui.locale == "en"
    assert restored.templates == {"done": "✔ {title}"}
    assert restored.defaults == {"ask_timeout": 30.0}

    # Datos parciales no revientan y conservan defaults.
    partial = p.Settings.from_dict({"security": {"auto_download": False}, "basura": 1})
    assert partial.security.auto_download is False
    assert partial.ui.locale == "es"
    assert p.Settings.from_dict(None).ui.locale == "es"

    # Tipos raros en campos escalares se ignoran en vez de romper.
    weird = p.Settings.from_dict({"log_level": 123, "templates": "nope"})
    assert weird.log_level == "info"
    assert weird.templates == {}


# ---------------------------------------------------------------------------
# Ask
# ---------------------------------------------------------------------------
def test_ask_option_value_and_display() -> None:
    option = p.AskOption(label="Sí", value="yes", emoji="✅")
    assert option.resolved_value() == "yes"
    assert option.display() == "✅ Sí"
    without_value = p.AskOption(label="No")
    assert without_value.resolved_value() == "No"
    assert without_value.display() == "No"


def test_ask_result_ok_flag() -> None:
    assert p.AskResult(status="answered").ok is True
    assert p.AskResult(status="timeout").ok is False
    assert p.AskResult(status="cancelled").ok is False
    result = p.AskResult(status="answered", request_id="r", value="v", label="L",
                         text="t", values=["a", "b"])
    assert p.to_dict(result)["values"] == ["a", "b"]


# ---------------------------------------------------------------------------
# Ask v1.2: cadenas de preguntas y texto libre por defecto
# ---------------------------------------------------------------------------
def test_ask_index_constants() -> None:
    assert p.ASK_INDEX_CANCEL == -1
    assert p.ASK_INDEX_TEXT == -2
    assert p.ASK_INDEX_DONE == -3


def test_ask_question_defaults() -> None:
    question = p.AskQuestion()
    assert question.id == "" and question.text == ""
    assert question.options == []
    # v1.2: texto libre ACTIVO por defecto en todas las preguntas.
    assert question.allow_free_text is True
    assert question.multi is False
    assert question.timeout is None
    assert p.AskQuestion.from_dict(None).allow_free_text is True
    assert p.AskQuestion.from_dict({}).allow_free_text is True


def test_ask_question_from_dict() -> None:
    question = p.AskQuestion.from_dict(
        {
            "id": "entorno",
            "text": "¿Entorno?",
            "options": [
                "Staging",
                {"label": "Producción", "value": "prod", "emoji": "🚀"},
            ],
            "allow_free_text": False,
            "multi": True,
            "timeout": "7.5",
            "header": "Deploy",
        }
    )
    assert question.id == "entorno"
    assert question.text == "¿Entorno?"
    assert [option.resolved_value() for option in question.options] == ["Staging", "prod"]
    assert question.options[1].display() == "🚀 Producción"
    assert question.allow_free_text is False
    assert question.multi is True
    assert question.timeout == 7.5
    assert question.header == "Deploy"


def test_ask_result_v12_roundtrip() -> None:
    first = p.AskResult(
        status="answered",
        question="Q1",
        question_id="q1",
        index=0,
        total=2,
        value="a",
        label="A",
        elapsed=0.5,
    )
    second = p.AskResult(
        status="timeout", question="Q2", question_id="q2", index=1, total=2
    )
    outer = p.AskResult(
        status="answered",
        request_id="rid",
        total=2,
        responses=[first, second],
        cancelled_at=None,
    )
    payload = p.to_dict(outer)
    assert payload["responses"][0]["value"] == "a"
    assert payload["responses"][1]["status"] == "timeout"
    restored = p.AskResult.from_dict(payload)
    assert restored.total == 2
    assert len(restored.responses) == 2
    assert restored.responses[0].question_id == "q1"
    assert restored.responses[1].index == 1
    assert restored.cancelled_at is None
    # Defaults y tolerancia a datos vacíos/desconocidos.
    empty = p.AskResult.from_dict(None)
    assert empty.status == "pending" and empty.responses == []
    tolerant = p.AskResult.from_dict({"status": "cancelled", "cancelled_at": 1,
                                      "basura": True})
    assert tolerant.status == "cancelled"
    assert tolerant.cancelled_at == 1


# ---------------------------------------------------------------------------
# Menús y formularios
# ---------------------------------------------------------------------------
def test_menu_spec_from_dict_full() -> None:
    spec = p.MenuSpec.from_dict(
        {
            "name": "principal",
            "title": "Menú",
            "start": "main",
            "timeout": 60,
            "nodes": {
                "main": {
                    "text": "Elige",
                    "options": [
                        "Opción simple",
                        {"label": "Con valor", "value": "v", "emoji": "🔹", "next": "sub"},
                    ],
                    "next": {"A": "sub"},
                },
                "sub": {"text": "Sub", "terminal": True, "action": {"kind": "send_text", "text": "ok"}},
            },
        }
    )
    assert spec.name == "principal"
    assert spec.timeout == 60.0
    node = spec.nodes["main"]
    assert [option.label for option in node.options] == ["Opción simple", "Con valor"]
    assert node.options[1].resolved_value() == "v"
    assert node.options[1].display() == "🔹 Con valor"
    assert node.options[1].next == "sub"
    assert node.next == {"A": "sub"}
    assert spec.nodes["sub"].terminal is True
    assert spec.nodes["sub"].action == {"kind": "send_text", "text": "ok"}


def test_menu_spec_invalid_data_raises() -> None:
    with pytest.raises(ValueError):
        p.MenuSpec.from_dict({"start": "nope", "nodes": {"main": {"text": "x"}}})
    with pytest.raises(ValueError):
        p.MenuSpec.from_dict({"nodes": ["no", "es", "mapa"]})
    with pytest.raises(ValueError):
        p.MenuSpec.from_dict({"nodes": {"main": "no-es-objeto"}})
    # Un menú vacío es válido (defaults: sin nodos no hay start que validar).
    assert p.MenuSpec.from_dict(None).name == "menu"
    assert p.MenuSpec.from_dict({}).start == "main"


def test_menu_result_defaults() -> None:
    result = p.MenuResult()
    assert result.status == "error"
    assert result.path == [] and result.answers == {}


def test_form_spec_from_dict_full() -> None:
    spec = p.FormSpec.from_dict(
        {
            "name": "contacto",
            "title": "Contacto",
            "summary": False,
            "questions": [
                {"id": "nombre", "text": "¿Nombre?", "type": "text", "required": True,
                 "validate": "^[A-Za-z]+$", "default": "Ana"},
                {"text": "¿Edad?", "type": "number", "required": False},
                {"id": "color", "text": "¿Color?", "type": "choice",
                 "options": ["Rojo", {"label": "Azul", "value": "blue"}]},
                {"id": "ok", "text": "¿Confirmas?", "type": "confirm"},
            ],
        }
    )
    assert spec.name == "contacto" and spec.summary is False
    assert [question.id for question in spec.questions] == ["nombre", "q2", "color", "ok"]
    assert spec.questions[0].validate == "^[A-Za-z]+$"
    assert spec.questions[0].default == "Ana"
    assert spec.questions[1].type == "number" and spec.questions[1].required is False
    assert [option.resolved_value() for option in spec.questions[2].options] == ["Rojo", "blue"]
    assert spec.questions[3].type == "confirm"


def test_form_spec_invalid_data_raises() -> None:
    with pytest.raises(ValueError):
        p.FormSpec.from_dict({"questions": []})
    with pytest.raises(ValueError):
        p.FormSpec.from_dict({"questions": ["no-es-objeto"]})
    assert p.FormSpec.from_dict(None).name == "form"


def test_form_question_and_result() -> None:
    question = p.FormQuestion(id="q", text="T", type="multi",
                              options=[p.MenuOption(label="A", value="a")])
    assert question.options[0].resolved_value() == "a"
    result = p.FormResult(status="completed", form="f", responses={"q": "a"},
                          history=[{"id": "q", "value": "a"}])
    payload = p.to_dict(result)
    assert payload["responses"] == {"q": "a"}
    assert payload["history"] == [{"id": "q", "value": "a"}]


# ---------------------------------------------------------------------------
# Entrada
# ---------------------------------------------------------------------------
def test_inbound_message_from_dict_nested_files() -> None:
    raw = {
        "update_id": 10,
        "message_id": 3,
        "chat_id": 1,
        "from_id": 1,
        "text": "hola",
        "reply_to_message_id": 2,
        "files": [
            {"file_id": "f1", "kind": "document", "file_name": "a.txt",
             "mime_type": "text/plain", "file_size": 4, "local_path": "x/a.txt"},
            {"file_id": "f2"},
        ],
        "basura": True,
    }
    message = p.InboundMessage.from_dict(raw)
    assert message is not None
    assert message.text == "hola"
    assert message.reply_to_message_id == 2
    assert len(message.files) == 2
    assert message.files[0].file_name == "a.txt"
    assert message.files[0].local_path == "x/a.txt"
    assert message.files[1].kind == "document"
    assert p.InboundMessage.from_dict(None) is None
    assert p.InboundMessage.from_dict({}) is None
    # roundtrip completo
    again = p.InboundMessage.from_dict(p.to_dict(message))
    assert again is not None and again.files[0].file_id == "f1"


def test_callback_event_roundtrip() -> None:
    event = p.CallbackEvent(update_id=1, callback_query_id="cb", chat_id=2,
                            message_id=3, data="tgc:rid:0", rid="rid", idx=0,
                            is_owner=True)
    again = p.from_dict(p.CallbackEvent, p.to_dict(event))
    assert again == event


def test_history_record_defaults_and_roundtrip() -> None:
    record = p.HistoryRecord(ts=1.5, direction="in", kind="message", chat_id=2,
                             message_id=3, text="hola", ok=True)
    assert p.HistoryRecord().direction == "out"
    assert p.HistoryRecord().ok is True
    again = p.from_dict(p.HistoryRecord, p.to_dict(record))
    assert again == record


def test_daemon_status_from_dict() -> None:
    status = p.DaemonStatus(running=True, linked=True, pid=10, port=5555,
                            pending=2, api_base="http://127.0.0.1:9")
    again = p.DaemonStatus.from_dict(p.to_dict(status))
    assert again.running is True and again.port == 5555 and again.pending == 2
    assert p.DaemonStatus.from_dict(None).running is False


def test_new_rid_and_now() -> None:
    rids = {p.new_rid() for _ in range(50)}
    assert len(rids) == 50
    assert all(len(rid) == 8 for rid in rids)
    alphabet = "abcdefghijklmnopqrstuvwxyz0123456789"
    assert all(all(ch in alphabet for ch in rid) for rid in rids)
    assert p.new_rid(4) and len(p.new_rid(4)) == 4
    assert p.now() > 1_600_000_000


def test_media_kind_values() -> None:
    # Literal en typing: comprobamos que el valor documentado cubre los tipos.
    assert "document" in p.MediaKind.__args__
    assert {"photo", "video", "audio", "voice", "animation"} <= set(p.MediaKind.__args__)
