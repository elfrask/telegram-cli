"""Pruebas unitarias de formularios web (sin red ni daemon)."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path

import pytest

from telegram_cli import config, errors, webform


@pytest.fixture()
def paths(tmp_path: Path) -> config.Paths:
    p = config.Paths(tmp_path / "home")
    p.ensure()
    return p


def _base_spec(**overrides):
    spec = {
        "name": "demo",
        "title": "Demo",
        "fields": [
            {"id": "nombre", "type": "text", "label": "Nombre", "required": True},
        ],
    }
    spec.update(overrides)
    return spec


def test_normalize_field_types_and_options() -> None:
    spec = {
        "name": "tipos",
        "fields": [
            {"id": "a", "type": "text", "label": "A"},
            {
                "id": "b",
                "type": "longtext",
                "label": "B",
                "rows": 6,
                "min_length": 10,
                "max_length": 200,
            },
            {"id": "c", "type": "dropdown", "label": "C", "options": ["uno", "dos"]},
            {"id": "d", "type": "multi-select", "label": "D", "options": [{"label": "X", "value": "x"}]},
            {"id": "e", "type": "files", "label": "E"},
            {"id": "f", "type": "camera", "label": "F", "mode": "both"},
            {"id": "g", "type": "movement", "label": "G", "duration_ms": 2000},
            {"id": "h", "type": "geolocation", "label": "H"},
            {"id": "i", "type": "photo", "label": "I"},
            {"id": "j", "type": "voice", "label": "J"},
        ],
    }
    definition = webform.normalize_form(spec, form_id="x")
    by_id = {field["id"]: field for field in definition.fields}
    assert by_id["a"]["type"] == "text"
    assert by_id["b"]["type"] == "textarea"
    assert by_id["b"]["rows"] == 6
    assert by_id["b"]["min_length"] == 10
    assert by_id["b"]["max_length"] == 200
    assert by_id["c"]["type"] == "select"
    assert by_id["c"]["options"][0] == {"label": "uno", "value": "uno"}
    assert by_id["d"]["type"] == "multiselect"
    assert by_id["d"]["multiple"] is True
    assert by_id["e"]["type"] == "file"
    assert by_id["e"]["multiple"] is True
    assert by_id["f"]["type"] == "camera"
    assert by_id["f"]["mode"] == "both"
    assert by_id["g"]["type"] == "motion"
    assert by_id["g"]["duration_ms"] == 2000
    assert by_id["h"]["type"] == "location"
    assert by_id["i"]["type"] == "image"
    assert by_id["j"]["type"] == "audio"


def test_normalize_rejects_bad_definitions() -> None:
    with pytest.raises(errors.UsageError):
        webform.normalize_form({"fields": []})
    with pytest.raises(errors.UsageError):
        webform.normalize_form({"fields": [{"id": "x", "type": "inventado"}]})
    with pytest.raises(errors.UsageError):
        webform.normalize_form(
            {"fields": [{"id": "x"}, {"id": "x"}]}
        )
    with pytest.raises(errors.UsageError):
        webform.normalize_form(
            {"fields": [{"id": "x", "type": "select"}]}
        )
    with pytest.raises(errors.UsageError):
        webform.normalize_form({"fields": [{"id": "x"}], "max_uses": -1})
    with pytest.raises(errors.UsageError):
        webform.normalize_form(
            {"fields": [{"id": "x", "type": "text", "pattern": "["}]}
        )


def test_normalize_defaults_uses_and_content() -> None:
    definition = webform.normalize_form(
        {
            "name": "x",
            "fields": [{"id": "f"}],
            "uses": 3,
            "content": [
                "hola",
                {"type": "callout", "text": "nota"},
                {"type": "heading", "text": "Título", "level": 3},
                {"type": "image", "src": "asset://foto.png", "caption": "Una foto"},
                {"type": "divider"},
            ],
        }
    )
    assert definition.max_uses == 3
    assert definition.fields[0]["required"] is False
    kinds = [block["type"] for block in definition.content]
    assert kinds == ["markdown", "legend", "heading", "image", "divider"]
    assert definition.content[3]["src"] == "asset://foto.png"


def test_deploy_copies_raw_json_and_creates_layout(paths: config.Paths) -> None:
    raw = json.dumps(
        {"name": "copia", "fields": [{"id": "a", "label": "A", "type": "text"}]},
        ensure_ascii=False,
        indent=4,
    ) + "\n"
    source = paths.root / "origen.json"
    source.write_text(raw, encoding="utf-8")
    info = webform.deploy_form(
        paths,
        {"id": "copia", "spec_path": str(source)},
        public_url="http://127.0.0.1:9999",
    )
    directory = paths.forms_dir / "copia"
    assert (directory / "json-form").read_text(encoding="utf-8") == raw
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["version"] == 1
    assert manifest["id"] == "copia"
    assert manifest["name"] == "copia"
    state = json.loads((directory / "state.json").read_text(encoding="utf-8"))
    assert state["status"] == "available"
    assert state["available"] is True
    assert state["max_uses"] == 1
    assert state["uses_remaining"] == 1
    assert state["uses_used"] == 0
    assert (directory / "responses").is_dir()
    assert info["url"] == "http://127.0.0.1:9999/form/copia"
    assert info["json_url"].endswith("/form/copia/json-form")
    assert "token=" in info["responses_url"]
    assert webform.load_access(paths, "copia")["token"]


def test_deploy_inline_json_preserves_text_but_overrides_canonicalize(paths: config.Paths) -> None:
    raw = json.dumps({"fields": [{"id": "a"}]}, ensure_ascii=False)
    info = webform.deploy_form(
        paths,
        {"id": "inline", "json_text": raw},
        public_url="http://127.0.0.1:9999",
    )
    assert (paths.forms_dir / "inline" / "json-form").read_text(encoding="utf-8") == raw
    info2 = webform.deploy_form(
        paths,
        {"id": "inline", "json_text": raw, "title": "Nuevo"},
        public_url="http://127.0.0.1:9999",
    )
    stored = json.loads((paths.forms_dir / "inline" / "json-form").read_text(encoding="utf-8"))
    assert stored["title"] == "Nuevo"
    assert info2["action"] == "update"
    assert info2["updated"] is True


def test_reject_id_override_with_raw_copy(paths: config.Paths) -> None:
    raw = json.dumps({"id": "uno", "fields": [{"id": "a"}]})
    webform.deploy_form(
        paths,
        {"id": "dos", "json_text": raw},
        public_url="http://127.0.0.1:9999",
    )
    stored = json.loads((paths.forms_dir / "dos" / "json-form").read_text(encoding="utf-8"))
    assert stored["id"] == "dos"


def _submit(paths: config.Paths, form_id: str, values: dict, *, sid: str, client: str = "c1"):
    return webform.submit_response(
        paths,
        form_id,
        {"values": values, "submission_id": sid, "client_id": client},
    )


def test_submission_uses_idempotency_and_reopen(paths: config.Paths) -> None:
    webform.deploy_form(
        paths,
        {
            "id": "usos",
            "spec": {
                "name": "usos",
                "max_uses": 2,
                "fields": [
                    {"id": "nombre", "type": "text", "label": "Nombre", "required": True},
                    {"id": "color", "type": "select", "label": "Color", "options": ["rojo", "azul"]},
                ],
            },
        },
        public_url="http://127.0.0.1:9999",
    )
    first = _submit(paths, "usos", {"nombre": "Ana", "color": "rojo"}, sid="resp-00000001")
    assert first["uses_remaining"] == 1
    assert first["status"] == "available"
    assert first["idempotent"] is False
    again = _submit(paths, "usos", {"nombre": "Ana", "color": "rojo"}, sid="resp-00000001")
    assert again["idempotent"] is True
    assert again["uses_remaining"] == 1
    second = _submit(paths, "usos", {"nombre": "Beto", "color": "azul"}, sid="resp-00000002", client="c2")
    assert second["uses_remaining"] == 0
    assert second["status"] == "completed"
    with pytest.raises(webform.WebformError):
        _submit(paths, "usos", {"nombre": "Caro", "color": "rojo"}, sid="resp-00000003")
    # El reintento idempotente de la última respuesta sigue devolviendo éxito.
    retry = _submit(paths, "usos", {"nombre": "Beto", "color": "azul"}, sid="resp-00000002", client="c2")
    assert retry["idempotent"] is True
    # Reabrir con --id reinicia el ciclo pero conserva las respuestas.
    reopened = webform.deploy_form(
        paths,
        {"id": "usos", "action": "reuse"},
        public_url="http://127.0.0.1:9999",
    )
    assert reopened["reopened"] is True
    assert reopened["uses_remaining"] == 2
    assert len(list((paths.forms_dir / "usos" / "responses").glob("*.json"))) == 2
    # Cancelar y reabrir con --id.
    webform.deploy_form(
        paths, {"id": "usos", "action": "cancel"}, public_url="http://127.0.0.1:9999"
    )
    assert webform.load_state(paths, "usos")["status"] == "cancelled"
    with pytest.raises(webform.WebformError):
        _submit(paths, "usos", {"nombre": "Dani", "color": "rojo"}, sid="resp-00000004")
    again_open = webform.deploy_form(
        paths, {"id": "usos", "action": "reuse"}, public_url="http://127.0.0.1:9999"
    )
    assert again_open["reopened"] is True
    assert again_open["available"] is True
    more_uses = webform.deploy_form(
        paths,
        {"id": "usos", "action": "reuse", "uses": 4},
        public_url="http://127.0.0.1:9999",
    )
    assert more_uses["max_uses"] == 4
    assert more_uses["uses_remaining"] == 4
    assert more_uses["reopened"] is True


def test_submission_validation_errors(paths: config.Paths) -> None:
    webform.deploy_form(
        paths,
        {
            "id": "valid",
            "spec": {
                "fields": [
                    {"id": "nombre", "type": "text", "required": True, "min_length": 3},
                    {"id": "edad", "type": "number", "min": 0, "max": 120},
                    {"id": "opcion", "type": "select", "options": ["a", "b"]},
                    {"id": "temas", "type": "multiselect", "options": ["x", "y"], "required": True},
                    {
                        "id": "comentario",
                        "type": "textarea",
                        "required": True,
                        "min_length": 10,
                        "max_length": 50,
                    },
                    {"id": "foto", "type": "image", "required": True, "max_mb": 1},
                ],
            },
        },
        public_url="http://127.0.0.1:9999",
    )
    with pytest.raises(webform.WebformValidationError) as excinfo:
        _submit(
            paths,
            "valid",
            {
                "nombre": "Al",
                "edad": 200,
                "opcion": "z",
                "temas": [],
                "comentario": "corto",
                "foto": [],
            },
            sid="resp-00000010",
        )
    errors_map = excinfo.value.errors
    assert set(errors_map) == {"nombre", "edad", "opcion", "temas", "comentario", "foto"}
    assert "máximo" in errors_map["edad"]
    assert "al menos 10" in errors_map["comentario"]


def test_uploads_are_saved_and_listed(paths: config.Paths) -> None:
    webform.deploy_form(
        paths,
        {
            "id": "archivos",
            "spec": {
                "fields": [
                    {
                        "id": "foto",
                        "type": "image",
                        "label": "Foto",
                        "required": True,
                        "max_mb": 2,
                    },
                    {"id": "nota", "type": "signature", "label": "Firma"},
                ]
            },
        },
        public_url="http://127.0.0.1:9999",
    )
    image_bytes = b"\x89PNG\r\n\x1a\nfake"
    signature = "data:image/png;base64," + base64.b64encode(b"firma").decode()
    result = _submit(
        paths,
        "archivos",
        {
            "foto": [
                {
                    "name": "foto.png",
                    "type": "image/png",
                    "data": "data:image/png;base64," + base64.b64encode(image_bytes).decode(),
                }
            ],
            "nota": signature,
        },
        sid="resp-00000020",
    )
    response = webform.get_response(paths, "archivos", "resp-00000020")
    photo_meta = response["values"]["foto"][0]
    assert photo_meta["name"] == "foto.png"
    assert photo_meta["size"] == len(image_bytes)
    saved = paths.forms_dir / "archivos" / photo_meta["path"]
    assert saved.read_bytes() == image_bytes
    assert response["values"]["nota"]["type"] == "image/png"
    listed = webform.list_responses(paths, "archivos")
    assert listed["count"] == 1
    assert listed["responses"][0]["id"] == "resp-00000020"
    assert result["status"] == "completed"


def test_assets_and_media_flags(paths: config.Paths) -> None:
    image = paths.root / "imagen.png"
    image.write_bytes(b"imagen")
    audio = paths.root / "audio.mp3"
    audio.write_bytes(b"audio")
    asset = paths.root / "logo.png"
    asset.write_bytes(b"logo")
    info = webform.deploy_form(
        paths,
        {
            "id": "recursos",
            "spec": {
                "fields": [{"id": "a"}],
                "content": [
                    {"type": "image", "src": "asset://logo.png", "caption": "Logo"},
                ],
            },
            "media_files": [
                {"kind": "image", "path": str(image), "caption": "Adjunta"},
                {"kind": "audio", "path": str(audio)},
            ],
            "asset_files": [{"name": "logo.png", "path": str(asset)}],
        },
        public_url="http://127.0.0.1:9999",
    )
    assert info["created"] is True
    assets = paths.forms_dir / "recursos" / "assets"
    assert (assets / "logo.png").read_bytes() == b"logo"
    assert any(item.name.startswith("imagen") for item in assets.iterdir())
    html = webform.render_form_page(paths, "recursos", base_url="http://127.0.0.1:9999")
    assert "/form/recursos/assets/logo.png" in html
    assert "/form/recursos/assets/audio" in html
    assert "Adjunta" in html
    # asset:// faltante debe fallar antes de dejar un formulario a medias.
    with pytest.raises(errors.UsageError):
        webform.deploy_form(
            paths,
            {
                "id": "sinasset",
                "spec": {
                    "fields": [{"id": "a"}],
                    "content": [{"type": "image", "src": "asset://no-existe.png"}],
                },
            },
            public_url="http://127.0.0.1:9999",
        )
    assert not (paths.forms_dir / "sinasset").exists()


def test_render_pages_escape_content(paths: config.Paths) -> None:
    webform.deploy_form(
        paths,
        {
            "id": "xss",
            "spec": {
                "title": "<script>alert(1)</script>",
                "description": "**hola** <img src=x onerror=alert(1)>",
                "fields": [{"id": "a", "label": "<b>Campo</b>"}],
                "content": [{"type": "text", "text": "<script>x</script>"}],
            },
        },
        public_url="http://127.0.0.1:9999",
    )
    html = webform.render_form_page(paths, "xss", base_url="http://127.0.0.1:9999")
    assert "<script>alert(1)</script>" not in html
    assert "<script>x</script>" not in html
    assert "&lt;script&gt;" in html
    assert "onerror=alert(1)" in html  # queda como texto escapado, no como HTML
    assert "<img src=x onerror" not in html
    assert "<strong>hola</strong>" in html
    # Las etiquetas de campos viajan en el JSON de arranque (escape \u003c) y
    # se insertan con textContent en el navegador; nunca como HTML.
    assert "<b>Campo</b>" not in html
    assert "\\u003cb>Campo\\u003c/b>" in html


def test_telegram_message_and_markup() -> None:
    info = {
        "form_id": "x",
        "title": "Encuesta",
        "description": "Contame cómo te fue.",
        "url": "http://127.0.0.1:8787/form/x",
        "status": "available",
        "state": {"max_uses": 2, "uses_remaining": 2},
    }
    text = webform.telegram_form_message(info)
    assert "Encuesta" in text
    assert "http://127.0.0.1:8787/form/x" in text
    markup = webform.telegram_form_markup(info)
    assert markup["inline_keyboard"][0][0]["url"] == info["url"]
    assert "web_app" not in markup["inline_keyboard"][0][0]
    secure = dict(info, url="https://example.test/form/x")
    markup_secure = webform.telegram_form_markup(secure)
    assert markup_secure["inline_keyboard"][0][0]["web_app"]["url"] == secure["url"]
    assert any("url" in button for row in markup_secure["inline_keyboard"] for button in row)


def test_manifest_state_and_raw_routes_files_exist(paths: config.Paths) -> None:
    webform.deploy_form(
        paths,
        {
            "id": "meta",
            "spec": {
                "name": "meta",
                "title": "Meta",
                "fields": [{"id": "a"}],
                "uses": 0,
            },
        },
        public_url="http://127.0.0.1:9999",
    )
    directory = paths.forms_dir / "meta"
    assert (directory / "manifest.json").is_file()
    assert (directory / "state.json").is_file()
    assert (directory / "json-form").is_file()
    if os.name == "posix":
        assert (directory / "access.json").stat().st_mode & 0o077 == 0
    state = webform.load_state(paths, "meta")
    assert state["uses_remaining"] is None
    definition = webform.load_form_definition(paths, "meta")
    assert definition.max_uses == 0
