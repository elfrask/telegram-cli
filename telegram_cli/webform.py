"""Formularios web desplegables por la mini app local.

Este modulo es la logica *sin red* de ``tgc webform``: valida la especificacion
JSON del formulario, normaliza los campos, persiste definiciones, estado,
recursos y respuestas bajo ``<home>/form/<id>/`` y genera las paginas HTML que
sirve :mod:`telegram_cli.miniapp`.

Estructura de un formulario::

    <home>/form/<id>/
        json-form              # copia literal del JSON del agente (o generado)
        manifest.json          # version, id, name, title, fechas...
        state.json             # usos disponibles, available, cancelled, status
        access.json            # token privado para /responses/*
        assets/                # imagenes/audios adjuntos al formulario
        responses/<rid>.json   # una respuesta (JSON normalizado)
        responses/<rid>/files/ # archivos subidos por el owner

Reglas:

* Los IDs se validan (``[A-Za-z0-9][A-Za-z0-9._-]{0,63}``) y nunca se usan
  directamente como rutas sin comprobacion.
* Los archivos se guardan con nombre saneado y bajo el directorio exacto del
  formulario; no se aceptan rutas absolutas ni ``..``.
* Cada escritura es atomica (JSON) o se hace a un temporal y se reemplaza.
* El token de acceso a respuestas nunca se incluye en el JSON publico del
  formulario; solo lo devuelve la CLI local (o se entrega por IPC al agente).
* Las respuestas se validan por tipo, opcion, rango, obligatoriedad, cantidad y
  tamano. Un formulario con ``max_uses == 0`` admite usos ilimitados.

El modulo no abre sockets ni hace I/O al importarse.
"""

from __future__ import annotations

import base64
import binascii
import copy
import html
import json
import math
import mimetypes
import os
import re
import secrets
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping
from urllib.parse import quote

from . import config, errors
from .protocol import VERSION, EXIT_ERROR, now

__all__ = [
    "WebformError",
    "WebformValidationError",
    "FormDefinition",
    "normalize_spec",
    "normalize_form",
    "deploy_form",
    "cancel_form",
    "reopen_form",
    "submit_response",
    "list_responses",
    "get_response",
    "load_form_definition",
    "load_manifest",
    "load_state",
    "load_access",
    "get_access_token",
    "form_url",
    "form_dir",
    "telegram_form_message",
    "telegram_form_markup",
    "render_form_page",
    "render_home_page",
    "render_error_page",
    "markdown_to_html",
    "FIELD_TYPES",
]

FORM_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
FIELD_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
ASSET_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ ()\-]{0,127}$")
SUBMISSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{7,63}$")
_MAX_SPEC_BYTES = 2 * 1024 * 1024
_MAX_FIELDS = 120
_MAX_CONTENT_BLOCKS = 80
_MAX_OPTIONS = 120
_DEFAULT_MAX_FIELD_MB = 20

#: Tipos canonicos que entiende el renderizador web. Los alias se traducen
#: antes de validar; ``files``/``images`` activan ``multiple`` por defecto.
FIELD_TYPES = frozenset(
    {
        "text",
        "textarea",
        "number",
        "email",
        "url",
        "tel",
        "password",
        "select",
        "radio",
        "multiselect",
        "checkbox",
        "date",
        "time",
        "datetime-local",
        "range",
        "rating",
        "color",
        "file",
        "image",
        "audio",
        "video",
        "camera",
        "motion",
        "location",
        "signature",
    }
)

TYPE_ALIASES: dict[str, str] = {
    "string": "text",
    "str": "text",
    "longtext": "textarea",
    "long-text": "textarea",
    "multiline": "textarea",
    "int": "number",
    "integer": "number",
    "float": "number",
    "decimal": "number",
    "dropdown": "select",
    "selector": "select",
    "choice": "select",
    "combobox": "select",
    "multi": "multiselect",
    "multi-select": "multiselect",
    "multiselector": "multiselect",
    "checkboxes": "multiselect",
    "checkbox-group": "multiselect",
    "bool": "checkbox",
    "boolean": "checkbox",
    "confirm": "checkbox",
    "switch": "checkbox",
    "photo": "image",
    "imagen": "image",
    "image-upload": "image",
    "images": "image",
    "photos": "image",
    "fotos": "image",
    "document": "file",
    "documents": "file",
    "files": "file",
    "uploads": "file",
    "upload": "file",
    "sound": "audio",
    "voice": "audio",
    "record": "audio",
    "recording": "audio",
    "videos": "video",
    "audios": "audio",
    "voices": "audio",
    "recordings": "audio",
    "cameras": "camera",
    "signatures": "signature",
    "locations": "location",
    "film": "video",
    "clip": "video",
    "webcam": "camera",
    "cam": "camera",
    "movement": "motion",
    "gesture": "motion",
    "accelerometer": "motion",
    "geolocation": "location",
    "geo": "location",
    "map": "location",
    "sign": "signature",
    "firma": "signature",
    "date-time": "datetime-local",
    "datetime": "datetime-local",
}

_PLURAL_TYPES = {"files", "documents", "uploads", "images", "photos", "fotos", "videos", "audios"}
_FILE_FIELD_TYPES = {"file", "image", "audio", "video", "camera"}
_CONTENT_ALIASES = {
    "md": "markdown",
    "paragraph": "text",
    "p": "text",
    "callout": "legend",
    "note": "legend",
    "tip": "legend",
    "img": "image",
    "picture": "image",
    "sound": "audio",
    "hr": "divider",
    "title": "heading",
}
_ACCEPT_DEFAULTS = {
    "file": None,
    "image": "image/*",
    "audio": "audio/*",
    "video": "video/*",
    "camera": "image/*,video/*",
}

_FORMS_LOCK = threading.RLock()


class WebformError(errors.TgcError):
    """Error de almacenamiento/operacion de un formulario web."""

    default_exit_code = EXIT_ERROR


class WebformValidationError(errors.TgcError):
    """Respuesta invalida contra la definicion del formulario (HTTP 422)."""

    default_exit_code = EXIT_ERROR

    def __init__(self, field_errors: Mapping[str, str]) -> None:
        self.errors = {str(k): str(v) for k, v in field_errors.items()}
        summary = next(iter(self.errors.values()), "La respuesta no es valida.")
        super().__init__(summary)


def _usage(message: str, *, hint: str | None = None) -> None:
    raise errors.UsageError(message, hint=hint)


def _stable_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=False) + "\n"


# ---------------------------------------------------------------------------
# Normalizacion de la especificacion
# ---------------------------------------------------------------------------
def validate_form_id(value: Any) -> str:
    text = str(value or "").strip()
    if not FORM_ID_RE.match(text):
        _usage(
            "id de formulario inválido: usá letras, números, '.', '_' o '-' "
            "(1 a 64 caracteres)"
        )
    return text


def _validate_asset_name(value: Any) -> str:
    text = str(value or "").strip()
    if (
        not text
        or text in {".", ".."}
        or "/" in text
        or "\\" in text
        or ":" in text
        or "\x00" in text
        or "\r" in text
        or "\n" in text
        or text.startswith(".")
        or not ASSET_NAME_RE.match(text)
    ):
        _usage(f"nombre de asset inválido: {text!r}")
    return text


def _coerce_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, str):
        low = value.strip().lower()
        if low in {"1", "true", "yes", "si", "sí", "on"}:
            return True
        if low in {"0", "false", "no", "off", ""}:
            return False
    return bool(value)


def _coerce_int(
    value: Any,
    *,
    name: str,
    default: int | None = None,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int | None:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        _usage(f"{name} debe ser un número entero")
    try:
        number = int(value)
    except (TypeError, ValueError):
        _usage(f"{name} debe ser un número entero")
    if isinstance(value, float) and not value.is_integer():
        _usage(f"{name} debe ser un número entero")
    if minimum is not None and number < minimum:
        _usage(f"{name} debe ser >= {minimum}")
    if maximum is not None and number > maximum:
        _usage(f"{name} debe ser <= {maximum}")
    return number


def _coerce_number(value: Any, *, name: str) -> float | int:
    if isinstance(value, bool):
        _usage(f"{name} debe ser un número")
    try:
        number = float(value)
    except (TypeError, ValueError):
        _usage(f"{name} debe ser un número")
    if not math.isfinite(number):
        _usage(f"{name} debe ser un número finito")
    return int(number) if number.is_integer() else number


def _normalize_options(raw: Any, *, field_id: str) -> list[dict[str, str]]:
    if raw is None:
        return []
    items: Iterable[Any]
    if isinstance(raw, Mapping):
        items = [{"label": str(k), "value": v} for k, v in raw.items()]
    elif isinstance(raw, (list, tuple)):
        items = raw
    else:
        _usage(f"options de {field_id!r} debe ser una lista u objeto")
    options: list[dict[str, str]] = []
    for index, item in enumerate(items):
        if index >= _MAX_OPTIONS:
            _usage(f"options de {field_id!r} supera el máximo de {_MAX_OPTIONS}")
        if isinstance(item, Mapping):
            value_raw = item.get("value", item.get("id"))
            label_raw = item.get("label", item.get("text", value_raw))
        else:
            value_raw = item
            label_raw = item
        if value_raw is None:
            value_raw = label_raw
        if label_raw is None:
            label_raw = value_raw
        value = str(value_raw)
        label = str(label_raw)
        if not value or not label:
            _usage(f"options de {field_id!r} no admite valores vacíos")
        options.append({"label": label, "value": value})
    return options


def _validate_media_src(src: Any, *, where: str) -> str:
    text = str(src or "").strip()
    if not text:
        _usage(f"{where} necesita 'src'")
    if text.startswith("asset://"):
        _validate_asset_name(text[len("asset://") :])
        return text
    if text.startswith(("http://", "https://")):
        return text
    if text.startswith("/form/"):
        return text
    _usage(
        f"{where}: 'src' debe ser asset://NOMBRE, http(s)://... o /form/... "
        "(no se permiten data: ni javascript:)"
    )
    return text  # pragma: no cover - _usage lanza


def _normalize_content(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if isinstance(raw, str):
        items: list[Any] = [raw]
    elif isinstance(raw, Mapping):
        items = [raw]
    elif isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        _usage("content debe ser una lista, objeto o texto")
    blocks: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        if index >= _MAX_CONTENT_BLOCKS:
            _usage(f"content supera el máximo de {_MAX_CONTENT_BLOCKS} bloques")
        if isinstance(item, str):
            item = {"type": "markdown", "text": item}
        if not isinstance(item, Mapping):
            _usage(f"content[{index}] debe ser un objeto o texto")
        kind = str(item.get("type") or item.get("kind") or "markdown").strip().lower()
        kind = _CONTENT_ALIASES.get(kind, kind)
        if kind in {"text", "markdown", "legend", "heading"}:
            text = item.get("text", item.get("content", item.get("title")))
            if text is None or str(text) == "":
                _usage(f"content[{index}] ({kind}) necesita 'text'")
            block: dict[str, Any] = {"type": kind, "text": str(text)}
            if kind == "heading":
                block["level"] = _coerce_int(
                    item.get("level"), name="heading.level", default=2, minimum=2, maximum=4
                )
            blocks.append(block)
        elif kind == "divider":
            blocks.append({"type": "divider"})
        elif kind in {"image", "audio", "video"}:
            src = _validate_media_src(
                item.get("src", item.get("url", item.get("path"))),
                where=f"content[{index}] ({kind})",
            )
            block = {"type": kind, "src": src}
            if item.get("alt") is not None:
                block["alt"] = str(item.get("alt"))
            if item.get("caption") is not None:
                block["caption"] = str(item.get("caption"))
            if item.get("title") is not None:
                block["title"] = str(item.get("title"))
            blocks.append(block)
        else:
            _usage(
                f"content[{index}]: tipo desconocido {kind!r}; "
                "tipos: text, markdown, legend, heading, image, audio, video, divider"
            )
    return blocks


def _normalize_field(raw: Any, index: int, used: set[str]) -> dict[str, Any]:
    if isinstance(raw, str):
        raw = {"label": raw}
    if not isinstance(raw, Mapping):
        _usage(f"fields[{index}] debe ser un objeto o texto")
    data = dict(raw)
    raw_type = str(data.get("type") or data.get("kind") or data.get("widget") or "text").strip().lower()
    if not raw_type:
        raw_type = "text"
    plural = raw_type in _PLURAL_TYPES
    canonical = TYPE_ALIASES.get(raw_type, raw_type)
    if canonical not in FIELD_TYPES:
        allowed = ", ".join(sorted(FIELD_TYPES))
        _usage(f"fields[{index}]: tipo desconocido {raw_type!r}. Tipos: {allowed}")

    field_id = str(data.get("id") or data.get("name") or f"field{index + 1}").strip()
    if not FIELD_ID_RE.match(field_id):
        _usage(
            f"fields[{index}]: id inválido {field_id!r}; usá letras, números, '_' o '-'"
        )
    if field_id in used:
        _usage(f"fields[{index}]: id duplicado {field_id!r}")
    used.add(field_id)
    label = str(data.get("label") or data.get("text") or data.get("title") or field_id)
    required = _coerce_bool(data.get("required"), False)
    help_text = data.get("help", data.get("description"))
    placeholder = data.get("placeholder")

    field: dict[str, Any] = {
        "id": field_id,
        "type": canonical,
        "label": label,
        "required": required,
    }
    if help_text is not None:
        field["help"] = str(help_text)
    if placeholder is not None:
        field["placeholder"] = str(placeholder)
    if "default" in data:
        field["default"] = data.get("default")
    if data.get("autocomplete") is not None:
        field["autocomplete"] = str(data.get("autocomplete"))
    if data.get("inputmode") is not None:
        field["inputmode"] = str(data.get("inputmode"))

    if canonical in {"select", "radio", "multiselect"}:
        options = _normalize_options(data.get("options"), field_id=field_id)
        if not options:
            _usage(f"fields[{index}] ({field_id}): {canonical} necesita 'options'")
        field["options"] = options
        if canonical == "multiselect":
            field["multiple"] = True
    elif canonical in {"number", "range", "rating"}:
        if canonical == "range":
            min_v = _coerce_number(data.get("min", 0), name=f"{field_id}.min")
            max_v = _coerce_number(data.get("max", 100), name=f"{field_id}.max")
            step_v = _coerce_number(data.get("step", 1), name=f"{field_id}.step")
        elif canonical == "rating":
            min_v = _coerce_number(data.get("min", 1), name=f"{field_id}.min")
            max_v = _coerce_number(data.get("max", 5), name=f"{field_id}.max")
            step_v = _coerce_number(data.get("step", 1), name=f"{field_id}.step")
        else:
            min_v = (
                _coerce_number(data["min"], name=f"{field_id}.min")
                if data.get("min") is not None
                else None
            )
            max_v = (
                _coerce_number(data["max"], name=f"{field_id}.max")
                if data.get("max") is not None
                else None
            )
            step_v = (
                _coerce_number(data["step"], name=f"{field_id}.step")
                if data.get("step") is not None
                else None
            )
        if min_v is not None and max_v is not None and min_v > max_v:
            _usage(f"{field_id}: min no puede ser mayor que max")
        if step_v is not None and step_v <= 0:
            _usage(f"{field_id}: step debe ser > 0")
        if min_v is not None:
            field["min"] = min_v
        if max_v is not None:
            field["max"] = max_v
        if step_v is not None:
            field["step"] = step_v
        if canonical == "rating":
            min_i = int(math.ceil(float(min_v if min_v is not None else 1)))
            max_i = int(math.floor(float(max_v if max_v is not None else 5)))
            if max_i - min_i > 10:
                _usage(f"{field_id}: rating admite como máximo 11 valores")
            field["min"], field["max"] = min_i, max_i
            field["step"] = 1
    elif canonical in {"text", "textarea", "email", "url", "tel", "password"}:
        min_len = _coerce_int(
            data.get("min_length", data.get("minLength")),
            name=f"{field_id}.min_length",
            minimum=0,
            maximum=200000,
        )
        max_len = _coerce_int(
            data.get("max_length", data.get("maxLength")),
            name=f"{field_id}.max_length",
            minimum=1,
            maximum=200000,
        )
        if min_len is not None and max_len is not None and min_len > max_len:
            _usage(f"{field_id}: min_length no puede ser mayor que max_length")
        if min_len is not None:
            field["min_length"] = min_len
        if max_len is not None:
            field["max_length"] = max_len
        pattern = data.get("pattern", data.get("validate"))
        if pattern:
            pattern_text = str(pattern)
            try:
                re.compile(pattern_text)
            except re.error as exc:
                _usage(f"{field_id}: pattern inválido ({exc})")
            field["pattern"] = pattern_text
        if canonical == "textarea":
            field["rows"] = _coerce_int(
                data.get("rows"), name=f"{field_id}.rows", default=4, minimum=1, maximum=40
            )
    elif canonical in _FILE_FIELD_TYPES:
        multiple = bool(data.get("multiple", plural))
        if canonical == "camera" and "multiple" not in data:
            multiple = False
        if not multiple:
            max_files = 1
        else:
            max_files = _coerce_int(
                data.get("max_files", data.get("maxFiles")),
                name=f"{field_id}.max_files",
                default=5,
                minimum=1,
                maximum=20,
            ) or 5
        max_mb = _coerce_int(
            data.get("max_mb", data.get("max_size_mb", data.get("maxMB"))),
            name=f"{field_id}.max_mb",
            default=_DEFAULT_MAX_FIELD_MB,
            minimum=1,
            maximum=1024,
        ) or _DEFAULT_MAX_FIELD_MB
        accept = data.get("accept")
        if accept is None:
            accept = _ACCEPT_DEFAULTS.get(canonical)
        field["multiple"] = bool(multiple)
        field["max_files"] = int(max_files)
        field["max_mb"] = int(max_mb)
        if accept:
            field["accept"] = str(accept)
        if canonical == "camera":
            mode = str(data.get("mode") or "photo").strip().lower()
            if mode not in {"photo", "video", "both"}:
                _usage(f"{field_id}: camera.mode debe ser photo, video o both")
            facing = str(data.get("facing") or "environment").strip().lower()
            if facing not in {"environment", "user", "left", "right"}:
                _usage(f"{field_id}: camera.facing debe ser environment o user")
            field["mode"] = mode
            field["facing"] = facing
        if canonical == "audio":
            mode = str(data.get("mode") or "both").strip().lower()
            if mode not in {"record", "upload", "both"}:
                _usage(f"{field_id}: audio.mode debe ser record, upload o both")
            field["mode"] = mode
            max_seconds = _coerce_int(
                data.get("max_seconds"),
                name=f"{field_id}.max_seconds",
                default=120,
                minimum=5,
                maximum=1800,
            )
            field["max_seconds"] = int(max_seconds or 120)
        if canonical == "video":
            max_seconds = _coerce_int(
                data.get("max_seconds"),
                name=f"{field_id}.max_seconds",
                default=120,
                minimum=5,
                maximum=1800,
            )
            field["max_seconds"] = int(max_seconds or 120)
        if canonical == "image" and data.get("capture") is not None:
            field["capture"] = bool(data.get("capture"))
    elif canonical == "motion":
        mode = str(data.get("mode") or "both").strip().lower()
        if mode not in {"sensor", "video", "both"}:
            _usage(f"{field_id}: motion.mode debe ser sensor, video o both")
        duration = _coerce_int(
            data.get("duration_ms"),
            name=f"{field_id}.duration_ms",
            default=3000,
            minimum=500,
            maximum=30000,
        )
        field["mode"] = mode
        field["duration_ms"] = int(duration or 3000)
        field["max_mb"] = _coerce_int(
            data.get("max_mb"), name=f"{field_id}.max_mb", default=30, minimum=1, maximum=1024
        ) or 30
    elif canonical == "signature":
        field["width"] = _coerce_int(
            data.get("width"), name=f"{field_id}.width", default=600, minimum=200, maximum=2000
        ) or 600
        field["height"] = _coerce_int(
            data.get("height"), name=f"{field_id}.height", default=180, minimum=80, maximum=800
        ) or 180
    elif canonical == "checkbox":
        field["default"] = _coerce_bool(data.get("default"), False)
    elif canonical == "color":
        default = data.get("default")
        if default is not None and not re.fullmatch(r"#[0-9A-Fa-f]{6}", str(default)):
            _usage(f"{field_id}: color por defecto inválido (formato #RRGGBB)")
    return field


def _normalize_theme(raw: Any) -> dict[str, Any]:
    theme = dict(raw) if isinstance(raw, Mapping) else {}
    result: dict[str, Any] = {}
    accent = theme.get("accent", theme.get("color"))
    if accent is not None:
        accent_text = str(accent).strip()
        if not re.fullmatch(r"#(?:[0-9A-Fa-f]{3}|[0-9A-Fa-f]{6})", accent_text):
            _usage("theme.accent debe ser un color hexadecimal (#RRGGBB)")
        result["accent"] = accent_text
    mode = str(theme.get("mode") or "auto").strip().lower()
    if mode not in {"auto", "light", "dark"}:
        _usage("theme.mode debe ser auto, light o dark")
    result["mode"] = mode
    return result


def _normalize_reconnect(raw: Any, spec: Mapping[str, Any]) -> dict[str, Any]:
    value = raw if raw is not None else spec.get("autosave", True)
    if isinstance(value, Mapping):
        return {
            "autosave": _coerce_bool(value.get("autosave"), True),
            "poll_ms": max(2000, min(60000, int(value.get("poll_ms") or 6000))),
        }
    return {"autosave": _coerce_bool(value, True), "poll_ms": 6000}


@dataclass
class FormDefinition:
    """Especificacion normalizada y lista para renderizar/validar."""

    id: str
    name: str
    title: str
    description: str
    fields: list[dict[str, Any]] = field(default_factory=list)
    content: list[dict[str, Any]] = field(default_factory=list)
    max_uses: int = 1
    submit_label: str = "Enviar"
    success_message: str = "Respuesta recibida."
    closed_message: str = "Este formulario ya no está disponible."
    theme: dict[str, Any] = field(default_factory=lambda: {"mode": "auto"})
    reconnect: dict[str, Any] = field(default_factory=lambda: {"autosave": True, "poll_ms": 6000})
    lang: str = "es"

    def public_dict(self) -> dict[str, Any]:
        return {
            "version": 1,
            "id": self.id,
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "fields": self.fields,
            "content": self.content,
            "max_uses": self.max_uses,
            "submit_label": self.submit_label,
            "success_message": self.success_message,
            "closed_message": self.closed_message,
            "theme": self.theme,
            "reconnect": self.reconnect,
            "lang": self.lang,
        }

    def as_spec(self) -> dict[str, Any]:
        """JSON canonico para guardar cuando el formulario se genero por flags."""
        return {
            "version": 1,
            "id": self.id,
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "content": self.content,
            "fields": self.fields,
            "max_uses": self.max_uses,
            "submit": {
                "label": self.submit_label,
                "success_message": self.success_message,
                "closed_message": self.closed_message,
            },
            "theme": self.theme,
            "reconnect": self.reconnect,
            "lang": self.lang,
        }


def normalize_spec(spec: Any, *, form_id: str | None = None) -> FormDefinition:
    """Valida y normaliza una especificacion de formulario.

    Acepta ``{"fields": [...]}``, ``{"questions": [...]}`` o directamente una
    lista de campos. El JSON crudo no se modifica; el llamante decide si lo
    guarda tal cual.
    """
    if isinstance(spec, (list, tuple)):
        spec = {"fields": list(spec)}
    if not isinstance(spec, Mapping):
        _usage("el JSON del formulario debe ser un objeto o una lista de campos")
    raw: dict[str, Any] = dict(spec)
    chosen_id = str(form_id or raw.get("id") or "").strip()
    if chosen_id:
        chosen_id = validate_form_id(chosen_id)
    name = raw.get("name")
    if name is None or str(name).strip() == "":
        name = chosen_id or "formulario"
    name = str(name).strip()[:120]
    title_raw = raw.get("title")
    title = str(title_raw).strip()[:200] if title_raw is not None else name
    description = raw.get("description", raw.get("intro", ""))
    if description is None:
        description = ""
    if not isinstance(description, str):
        _usage("description debe ser texto (markdown)")
    raw_fields = raw.get("fields", raw.get("questions"))
    if raw_fields is None:
        raw_fields = []
    if not isinstance(raw_fields, (list, tuple)):
        _usage("fields debe ser una lista")
    if len(raw_fields) > _MAX_FIELDS:
        _usage(f"fields supera el máximo de {_MAX_FIELDS}")
    if not raw_fields:
        _usage("el formulario necesita al menos un campo en 'fields'")
    used: set[str] = set()
    fields = [
        _normalize_field(item, index, used) for index, item in enumerate(raw_fields)
    ]
    content = _normalize_content(raw.get("content", raw.get("blocks")))
    max_uses_value = raw.get("max_uses")
    if max_uses_value is None:
        max_uses_value = raw.get("uses", raw.get("max_submissions", raw.get("submissions")))
    if max_uses_value is None:
        max_uses_value = 1
    if _coerce_bool(raw.get("one_time"), False):
        max_uses_value = 1
    max_uses = _coerce_int(
        max_uses_value,
        name="max_uses",
        default=1,
        minimum=0,
        maximum=100000,
    )
    assert max_uses is not None
    submit = raw.get("submit") if isinstance(raw.get("submit"), Mapping) else {}
    submit_label = str(
        submit.get("label", raw.get("submit_label", raw.get("button", "Enviar")))
        or "Enviar"
    )
    success_message = str(
        submit.get(
            "success_message",
            raw.get("success_message", "Respuesta recibida."),
        )
        or "Respuesta recibida."
    )
    closed_message = str(
        submit.get(
            "closed_message",
            raw.get("closed_message", "Este formulario ya no está disponible."),
        )
        or "Este formulario ya no está disponible."
    )
    theme = _normalize_theme(raw.get("theme"))
    reconnect = _normalize_reconnect(raw.get("reconnect"), raw)
    lang = str(raw.get("lang") or "es").strip().lower()
    if not re.fullmatch(r"[a-z]{2}(?:-[a-z]{2})?", lang):
        lang = "es"
    return FormDefinition(
        id=chosen_id,
        name=name[:120],
        title=title,
        description=description,
        fields=fields,
        content=content,
        max_uses=max_uses,
        submit_label=submit_label[:80],
        success_message=success_message[:400],
        closed_message=closed_message[:400],
        theme=theme,
        reconnect=reconnect,
        lang=lang,
    )


def normalize_form(spec: Any, *, form_id: str | None = None) -> FormDefinition:
    """Alias publico de :func:`normalize_spec`."""
    return normalize_spec(spec, form_id=form_id)


def _resolve_asset_refs(definition: FormDefinition) -> FormDefinition:
    """Devuelve una copia con ``asset://NOMBRE`` convertido a URL publica."""
    clone = copy.deepcopy(definition)

    def resolve(src: str) -> str:
        if src.startswith("asset://"):
            name = src[len("asset://") :]
            return f"/form/{quote(clone.id, safe='')}/assets/{quote(name, safe='')}"
        return src

    for block in clone.content:
        if block.get("type") in {"image", "audio", "video"} and block.get("src"):
            block["src"] = resolve(str(block["src"]))
    return clone


# ---------------------------------------------------------------------------
# Rutas y persistencia
# ---------------------------------------------------------------------------
def form_dir(paths: config.Paths, form_id: str) -> Path:
    clean = validate_form_id(form_id)
    root = Path(paths.forms_dir)
    target = (root / clean).resolve()
    try:
        target.relative_to(root.resolve())
    except ValueError:  # pragma: no cover - defensivo
        raise WebformError("id de formulario fuera del directorio permitido") from None
    return target


def _atomic_write_text(path: Path, text: str, *, mode: int = 0o600) -> None:
    config.atomic_write_bytes(path, text.encode("utf-8"), mode=mode)


def _read_json_file(path: Path) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        raise WebformError(f"no se pudo leer {path.name}: {exc}") from exc


def load_manifest(paths: config.Paths, form_id: str) -> dict[str, Any]:
    raw = _read_json_file(form_dir(paths, form_id) / "manifest.json")
    if not isinstance(raw, dict):
        raise WebformError(f"el formulario {form_id!r} no tiene manifest.json válido")
    return raw


def load_state(paths: config.Paths, form_id: str) -> dict[str, Any]:
    raw = _read_json_file(form_dir(paths, form_id) / "state.json")
    if not isinstance(raw, dict):
        raise WebformError(f"el formulario {form_id!r} no tiene state.json válido")
    return raw


def load_access(paths: config.Paths, form_id: str) -> dict[str, Any]:
    raw = _read_json_file(form_dir(paths, form_id) / "access.json")
    if not isinstance(raw, dict):
        return {}
    return raw


def get_access_token(paths: config.Paths, form_id: str) -> str:
    token = str(load_access(paths, form_id).get("token") or "")
    if not token:
        token = secrets.token_urlsafe(32)
        data = load_access(paths, form_id)
        data.update({"version": 1, "token": token, "created_at": now()})
        config.atomic_write_json(form_dir(paths, form_id) / "access.json", data, mode=0o600)
    return token


def _ensure_access(paths: config.Paths, form_id: str) -> str:
    with _FORMS_LOCK:
        return get_access_token(paths, form_id)


def _read_raw_spec(paths: config.Paths, form_id: str) -> tuple[bytes, Any]:
    path = form_dir(paths, form_id) / "json-form"
    try:
        raw_bytes = path.read_bytes()
    except FileNotFoundError:
        raise WebformError(f"no existe json-form para el formulario {form_id!r}") from None
    except OSError as exc:
        raise WebformError(f"no se pudo leer json-form: {exc}") from exc
    try:
        spec = json.loads(raw_bytes.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise WebformError(f"json-form no es JSON válido: {exc}") from exc
    return raw_bytes, spec


def load_form_definition(paths: config.Paths, form_id: str) -> FormDefinition:
    clean = validate_form_id(form_id)
    _, spec = _read_raw_spec(paths, clean)
    try:
        return normalize_spec(spec, form_id=clean)
    except errors.UsageError as exc:
        raise WebformError(f"el json-form de {clean!r} no es válido: {exc}") from exc


def public_state(state: Mapping[str, Any]) -> dict[str, Any]:
    """Copia publica (sin datos internos) del estado de un formulario."""
    allowed = (
        "version",
        "id",
        "status",
        "available",
        "cancelled",
        "max_uses",
        "uses_remaining",
        "uses_used",
        "total_responses",
        "created_at",
        "updated_at",
        "reopened_at",
        "reopen_count",
    )
    return {key: state.get(key) for key in allowed if key in state}


def _new_state(form_id: str, max_uses: int, timestamp: float) -> dict[str, Any]:
    return {
        "version": 1,
        "id": form_id,
        "status": "available",
        "available": True,
        "cancelled": False,
        "max_uses": int(max_uses),
        "uses_remaining": None if int(max_uses) == 0 else int(max_uses),
        "uses_used": 0,
        "total_responses": 0,
        "created_at": timestamp,
        "updated_at": timestamp,
        "reopened_at": None,
        "reopen_count": 0,
    }


def _reset_cycle(state: dict[str, Any], max_uses: int, timestamp: float) -> None:
    state["max_uses"] = int(max_uses)
    state["uses_used"] = 0
    state["uses_remaining"] = None if int(max_uses) == 0 else int(max_uses)
    state["status"] = "available"
    state["available"] = True
    state["cancelled"] = False
    state["updated_at"] = timestamp
    state["reopened_at"] = timestamp
    try:
        state["reopen_count"] = int(state.get("reopen_count") or 0) + 1
    except (TypeError, ValueError):
        state["reopen_count"] = 1


def _count_responses(paths: config.Paths, form_id: str) -> int:
    directory = form_dir(paths, form_id) / "responses"
    if not directory.is_dir():
        return 0
    try:
        return sum(1 for item in directory.iterdir() if item.is_file() and item.suffix == ".json")
    except OSError:  # pragma: no cover
        return 0


def _safe_filename(name: Any, *, fallback: str = "archivo") -> str:
    text = Path(str(name or "")).name
    text = re.sub(r"[^A-Za-z0-9._()\- ]+", "-", text).strip(" .-")
    if not text:
        text = fallback
    if len(text) > 120:
        stem, dot, suffix = text.rpartition(".")
        if dot and len(suffix) <= 15:
            text = (stem[: 120 - len(suffix) - 1] + "." + suffix).strip(".")
        else:
            text = text[:120]
    return text or fallback


def _unique_asset_name(assets_dir: Path, original: str, used: set[str]) -> str:
    base = _safe_filename(original, fallback="recurso")
    candidate = base
    stem, dot, suffix = base.rpartition(".")
    counter = 2
    while candidate in used or (assets_dir / candidate).exists():
        if dot:
            candidate = f"{stem}-{counter}.{suffix}"
        else:
            candidate = f"{base}-{counter}"
        counter += 1
    used.add(candidate)
    return candidate


def _copy_file_atomic(source: Path, target: Path) -> None:
    if not source.is_file():
        raise errors.UsageError(f"no se encontró el archivo: {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        shutil.copyfile(source, temp)
        try:
            os.chmod(temp, 0o600)
        except OSError:  # pragma: no cover - Windows
            pass
        os.replace(temp, target)
    finally:
        try:
            if temp.exists():
                temp.unlink()
        except OSError:
            pass


def _normalize_asset_files(raw: Any) -> list[tuple[str, Path]]:
    if raw is None:
        return []
    result: list[tuple[str, Path]] = []
    if not isinstance(raw, (list, tuple)):
        _usage("asset_files debe ser una lista")
    for item in raw:
        if isinstance(item, str):
            source = Path(item)
            name = source.name
        elif isinstance(item, Mapping):
            source_value = item.get("path")
            if not source_value:
                _usage("cada asset_file necesita 'path'")
            source = Path(str(source_value))
            name = str(item.get("name") or source.name)
        else:
            _usage("cada asset_file debe ser una ruta u objeto {name, path}")
        name = _validate_asset_name(name)
        result.append((name, source.expanduser()))
    return result


def _normalize_media_files(raw: Any) -> list[dict[str, str]]:
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        _usage("media_files debe ser una lista")
    result: list[dict[str, str]] = []
    for item in raw:
        if isinstance(item, str):
            item = {"kind": "image", "path": item}
        if not isinstance(item, Mapping):
            _usage("cada media_file debe ser un objeto {kind, path}")
        kind = str(item.get("kind") or "image").strip().lower()
        if kind not in {"image", "audio", "video"}:
            _usage("media_files[].kind debe ser image, audio o video")
        path_value = item.get("path")
        if not path_value:
            _usage("cada media_file necesita 'path'")
        source = Path(str(path_value)).expanduser()
        if not source.is_file():
            raise errors.UsageError(f"no se encontró el archivo: {source}")
        entry = {"kind": kind, "path": str(source), "caption": str(item.get("caption") or "")}
        result.append(entry)
    return result


def _form_info(
    paths: config.Paths,
    form_id: str,
    *,
    public_url: str,
    local_url: str = "",
    action: str = "",
    created: bool = False,
    updated: bool = False,
    reused: bool = False,
    reopened: bool = False,
) -> dict[str, Any]:
    directory = form_dir(paths, form_id)
    manifest = load_manifest(paths, form_id)
    state = load_state(paths, form_id)
    definition = load_form_definition(paths, form_id)
    token = get_access_token(paths, form_id)
    base = str(public_url or "").rstrip("/")

    def url(suffix: str = "") -> str:
        return f"{base}{form_url(form_id, suffix) if suffix else form_url(form_id)}"

    responses_url = f"{url('/responses')}?token={quote(token, safe='')}"
    return {
        "ok": True,
        "action": action or None,
        "form_id": form_id,
        "id": form_id,
        "name": manifest.get("name") or form_id,
        "title": manifest.get("title") or manifest.get("name") or form_id,
        "description": definition.description,
        "created": bool(created),
        "updated": bool(updated),
        "reused": bool(reused),
        "reopened": bool(reopened),
        "url": url(),
        "local_url": (f"{str(local_url).rstrip('/')}{form_url(form_id)}" if local_url else None),
        "json_url": url("/json-form"),
        "manifest_url": url("/manifest.json"),
        "state_url": url("/state.json"),
        "responses_url": responses_url,
        "manifest": manifest,
        "state": public_state(state),
        "form_dir": str(directory),
        "json_form_path": str(directory / "json-form"),
        "manifest_path": str(directory / "manifest.json"),
        "state_path": str(directory / "state.json"),
        "responses_dir": str(directory / "responses"),
        "max_uses": state.get("max_uses"),
        "uses_remaining": state.get("uses_remaining"),
        "uses_used": state.get("uses_used"),
        "status": state.get("status"),
        "available": bool(state.get("available")),
    }


def _prepare_assets(
    paths: config.Paths,
    form_id: str,
    asset_files: list[tuple[str, Path]],
    media_files: list[dict[str, str]],
) -> tuple[list[dict[str, str]], list[tuple[str, Path]], set[str]]:
    """Valida y planifica assets/media. Devuelve contenido extra y copias."""
    directory = form_dir(paths, form_id)
    assets_dir = directory / "assets"
    planned: list[tuple[str, Path]] = []
    used: set[str] = set()
    names: set[str] = set()
    for name, source in asset_files:
        if not source.is_file():
            raise errors.UsageError(f"no se encontró el asset: {source}")
        if name in names:
            raise errors.UsageError(f"asset duplicado: {name!r}")
        names.add(name)
        planned.append((name, source))
        used.add(name)
    extra_content: list[dict[str, str]] = []
    for media in media_files:
        source = Path(media["path"])
        name = _unique_asset_name(assets_dir, source.name, used)
        planned.append((name, source))
        block: dict[str, str] = {
            "type": media["kind"],
            "src": f"/form/{quote(form_id, safe='')}/assets/{quote(name, safe='')}",
        }
        if media.get("caption"):
            block["caption"] = media["caption"]
        extra_content.append(block)
    return extra_content, planned, used


def _collect_asset_refs(spec: Any) -> set[str]:
    refs: set[str] = set()
    if isinstance(spec, Mapping):
        for key, value in spec.items():
            if key == "src" and isinstance(value, str) and value.startswith("asset://"):
                refs.add(value[len("asset://") :])
            else:
                refs.update(_collect_asset_refs(value))
    elif isinstance(spec, (list, tuple)):
        for item in spec:
            refs.update(_collect_asset_refs(item))
    return refs


def _parse_source(params: Mapping[str, Any]) -> tuple[dict[str, Any] | None, bytes | None, bool]:
    """Devuelve ``(spec, raw_bytes, from_external_source)``."""
    spec_path = params.get("spec_path")
    if spec_path:
        path = Path(str(spec_path)).expanduser()
        try:
            raw_bytes = path.read_bytes()
        except OSError as exc:
            raise errors.UsageError(f"no se pudo leer el JSON de entrada: {exc}") from exc
        if len(raw_bytes) > _MAX_SPEC_BYTES:
            _usage(f"el JSON de entrada supera {_MAX_SPEC_BYTES // (1024 * 1024)} MB")
        try:
            spec = json.loads(raw_bytes.decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise errors.UsageError(f"el JSON de entrada no es válido: {exc}") from exc
        return spec, raw_bytes, True
    json_text = params.get("json_text")
    if json_text is not None:
        text = str(json_text)
        raw_bytes = text.encode("utf-8")
        if len(raw_bytes) > _MAX_SPEC_BYTES:
            _usage(f"el JSON de entrada supera {_MAX_SPEC_BYTES // (1024 * 1024)} MB")
        try:
            spec = json.loads(text)
        except ValueError as exc:
            raise errors.UsageError(f"el JSON de entrada no es válido: {exc}") from exc
        return spec, raw_bytes, True
    spec = params.get("spec")
    if spec is not None:
        return dict(spec) if isinstance(spec, Mapping) else spec, None, False
    return None, None, False


def deploy_form(
    paths: config.Paths,
    params: Mapping[str, Any],
    *,
    public_url: str,
    local_url: str = "",
) -> dict[str, Any]:
    """Crea, actualiza, reutiliza (y reabre) o cancela un formulario.

    ``params`` es el mismo diccionario que envia el daemon:

    * ``action``: ``create`` (por defecto si hay spec), ``reuse`` o ``cancel``.
    * ``id``: id explicito; si falta y se crea, se genera un UUID.
    * ``spec`` / ``spec_path`` / ``json_text``: definicion.
    * ``name``, ``title``, ``description``, ``uses``: overrides opcionales.
    * ``media_files``: ``[{kind, path, caption?}]`` para adjuntar
      imagenes/audios/videos desde flags.
    * ``asset_files``: ``[{name, path}]`` para resolver ``asset://name``.
    * ``reopen``: al reutilizar, reabrir un formulario cancelado/agotado.
    """
    action = str(params.get("action") or "").strip().lower()
    if action not in {"", "create", "update", "reuse", "cancel"}:
        _usage(f"accion de webform no soportada: {action!r}")
    explicit_id = str(params.get("id") or "").strip()
    if explicit_id:
        explicit_id = validate_form_id(explicit_id)
    raw_spec, raw_bytes, from_source = _parse_source(params)
    declared_id = ""
    if isinstance(raw_spec, Mapping) and raw_spec.get("id"):
        try:
            declared_id = validate_form_id(raw_spec["id"])
        except errors.UsageError:
            declared_id = ""
    id_override = bool(explicit_id and declared_id and explicit_id != declared_id)

    if action == "cancel" or (params.get("cancel") and raw_spec is None):
        if not explicit_id:
            _usage("para cancelar un formulario necesitás --id")
        if raw_spec is not None:
            _usage("--cancel no se puede combinar con la construcción de un formulario")
        return cancel_form(paths, explicit_id, public_url=public_url, local_url=local_url)

    if raw_spec is None:
        # Reutilizar un formulario existente por id.
        if not explicit_id:
            _usage("falta --id o una definicion de formulario (--field/--json-input)")
        if action in {"create", "update"}:
            _usage("falta la definicion del formulario para crear/actualizar")
        directory = form_dir(paths, explicit_id)
        if not directory.is_dir():
            raise errors.UsageError(
                f"no existe el formulario {explicit_id!r}",
                hint="crealo primero con `tgc webform ...` o revisá el id",
            )
        with _FORMS_LOCK:
            state = load_state(paths, explicit_id)
            manifest = load_manifest(paths, explicit_id)
            timestamp = now()
            reopened = False
            uses_override = params.get("uses")
            if uses_override is not None:
                max_uses = _coerce_int(
                    uses_override,
                    name="uses",
                    default=int(state.get("max_uses") or 1),
                    minimum=0,
                    maximum=100000,
                )
                assert max_uses is not None
                _reset_cycle(state, max_uses, timestamp)
                reopened = True
                manifest["max_uses"] = max_uses
                manifest["updated_at"] = timestamp
                config.atomic_write_json(directory / "manifest.json", manifest, mode=0o600)
            elif not bool(state.get("available")):
                if _coerce_bool(params.get("reopen"), True):
                    max_uses = int(state.get("max_uses") or manifest.get("max_uses") or 1)
                    _reset_cycle(state, max_uses, timestamp)
                    reopened = True
            state["total_responses"] = _count_responses(paths, explicit_id)
            state["updated_at"] = timestamp if reopened else state.get("updated_at") or timestamp
            config.atomic_write_json(directory / "state.json", state, mode=0o600)
            if not (directory / "access.json").exists():
                _ensure_access(paths, explicit_id)
            return _form_info(
                paths,
                explicit_id,
                public_url=public_url,
                local_url=local_url,
                action="reuse",
                reused=True,
                reopened=reopened,
            )

    if from_source and raw_spec is not None and not explicit_id:
        if isinstance(raw_spec, Mapping) and raw_spec.get("id"):
            explicit_id = validate_form_id(raw_spec["id"])
        else:
            explicit_id = str(uuid.uuid4())
    elif from_source and explicit_id:
        # El id explicito manda sobre el del JSON.
        pass
    elif isinstance(raw_spec, Mapping) and raw_spec.get("id") and not explicit_id:
        explicit_id = validate_form_id(raw_spec["id"])
    elif not explicit_id:
        explicit_id = str(uuid.uuid4())

    explicit_id = validate_form_id(explicit_id)
    media_files = _normalize_media_files(params.get("media_files"))
    asset_files = _normalize_asset_files(params.get("asset_files"))
    if raw_bytes is not None and media_files:
        _usage("no se puede combinar un JSON literal con --image/--audio; usá bloques content en el JSON")

    directory = form_dir(paths, explicit_id)
    existed = directory.is_dir()
    if action == "create" and existed and raw_spec is not None and params.get("create_only"):
        raise errors.UsageError(f"ya existe un formulario con id {explicit_id!r}")

    # Pre-normalizar para detectar errores antes de tocar disco. Los assets que
    # agregan las flags se resuelven despues de copiarlos.
    work_spec: Any = copy.deepcopy(raw_spec)
    if isinstance(work_spec, Mapping):
        if params.get("name") is not None:
            work_spec["name"] = str(params["name"])
        if params.get("title") is not None:
            work_spec["title"] = str(params["title"])
        if params.get("description") is not None:
            work_spec["description"] = str(params["description"])
        if params.get("uses") is not None:
            work_spec["max_uses"] = params["uses"]
    else:
        work_spec = {"fields": list(work_spec) if isinstance(work_spec, (list, tuple)) else work_spec}
        if params.get("name") is not None:
            work_spec["name"] = str(params["name"])
        if params.get("title") is not None:
            work_spec["title"] = str(params["title"])
        if params.get("description") is not None:
            work_spec["description"] = str(params["description"])
        if params.get("uses") is not None:
            work_spec["max_uses"] = params["uses"]

    # Validacion inicial (con id real) antes de crear directorios/copiar assets.
    normalize_spec(work_spec, form_id=explicit_id)

    with _FORMS_LOCK:
        created_dir = False
        try:
            if not existed:
                config.mkdir_private(directory)
                config.mkdir_private(directory / "responses")
                config.mkdir_private(directory / "assets")
                created_dir = True
            else:
                config.mkdir_private(directory / "responses")
                config.mkdir_private(directory / "assets")
            existing_state = load_state(paths, explicit_id) if existed else None
            existing_manifest = load_manifest(paths, explicit_id) if existed else None
            # El id lo fija el manifiesto/estado; si el JSON trae otro, no se
            # reemplaza el directorio.
            if isinstance(work_spec, Mapping):
                work_spec["id"] = explicit_id
            extra_content, planned_assets, _used = _prepare_assets(
                paths, explicit_id, asset_files, media_files
            )
            if extra_content:
                if not isinstance(work_spec, dict):
                    work_spec = {"fields": work_spec}
                work_spec["content"] = list(work_spec.get("content") or []) + extra_content
            # Comprobar referencias asset:// contra lo que existira.
            available_assets = {name for name, _source in planned_assets}
            assets_dir = directory / "assets"
            if assets_dir.is_dir():
                available_assets.update(item.name for item in assets_dir.iterdir() if item.is_file())
            missing = sorted(_collect_asset_refs(work_spec) - available_assets)
            if missing:
                _usage(
                    "faltan assets referenciados con asset://: "
                    + ", ".join(missing)
                    + " (adjuntalos con --asset ARCHIVO)"
                )
            for name, source in planned_assets:
                _copy_file_atomic(source, assets_dir / name)
            definition = normalize_spec(work_spec, form_id=explicit_id)
            timestamp = now()
            # Si el origen fue un archivo/texto literal y no hubo overrides ni
            # media, se copia tal cual. Si hubo overrides, se guarda la
            # definicion canonica para que /json-form refleje lo desplegado.
            overrides = bool(
                id_override
                or
                any(
                    params.get(key) is not None
                    for key in ("name", "title", "description", "uses")
                )
                or media_files
            )
            if from_source and raw_bytes is not None and not overrides and not extra_content:
                form_bytes = raw_bytes
            else:
                form_bytes = _stable_json(definition.as_spec()).encode("utf-8")
            config.atomic_write_bytes(directory / "json-form", form_bytes, mode=0o600)
            previous_manifest = existing_manifest or {}
            created_at = float(previous_manifest.get("created_at") or timestamp)
            manifest = {
                "version": 1,
                "tgc_version": VERSION,
                "id": explicit_id,
                "name": definition.name,
                "title": definition.title,
                "created_at": created_at,
                "updated_at": timestamp,
                "max_uses": definition.max_uses,
                "field_count": len(definition.fields),
                "form_version": timestamp,
            }
            previous_state = existing_state or _new_state(explicit_id, definition.max_uses, timestamp)
            state = dict(previous_state)
            state["version"] = 1
            state["id"] = explicit_id
            state["total_responses"] = _count_responses(paths, explicit_id)
            state["created_at"] = float(previous_state.get("created_at") or created_at)
            if existed:
                # Actualizar definicion reinicia el ciclo de usos, conserva
                # todas las respuestas y registra la reapertura.
                _reset_cycle(state, definition.max_uses, timestamp)
                state["reopen_count"] = int(state.get("reopen_count") or 1)
                state["reopened_at"] = timestamp
            else:
                state = _new_state(explicit_id, definition.max_uses, timestamp)
            config.atomic_write_json(directory / "manifest.json", manifest, mode=0o600)
            config.atomic_write_json(directory / "state.json", state, mode=0o600)
            if not (directory / "access.json").exists():
                _ensure_access(paths, explicit_id)
            return _form_info(
                paths,
                explicit_id,
                public_url=public_url,
                local_url=local_url,
                action="update" if existed else "create",
                created=not existed,
                updated=existed,
                reopened=bool(existed),
            )
        except BaseException:
            if created_dir:
                shutil.rmtree(directory, ignore_errors=True)
            raise


def cancel_form(
    paths: config.Paths,
    form_id: str,
    *,
    public_url: str,
    local_url: str = "",
) -> dict[str, Any]:
    clean = validate_form_id(form_id)
    directory = form_dir(paths, clean)
    if not directory.is_dir():
        raise errors.UsageError(f"no existe el formulario {clean!r}")
    with _FORMS_LOCK:
        state = load_state(paths, clean)
        state["available"] = False
        state["cancelled"] = True
        state["status"] = "cancelled"
        state["updated_at"] = now()
        config.atomic_write_json(directory / "state.json", state, mode=0o600)
    return _form_info(
        paths,
        clean,
        public_url=public_url,
        local_url=local_url,
        action="cancel",
        reused=True,
    )


def reopen_form(
    paths: config.Paths,
    form_id: str,
    *,
    public_url: str,
    local_url: str = "",
    uses: int | None = None,
) -> dict[str, Any]:
    """Reabre un formulario cancelado/agotado (reinicia el ciclo de usos)."""
    clean = validate_form_id(form_id)
    directory = form_dir(paths, clean)
    if not directory.is_dir():
        raise errors.UsageError(f"no existe el formulario {clean!r}")
    with _FORMS_LOCK:
        state = load_state(paths, clean)
        manifest = load_manifest(paths, clean)
        max_uses = int(uses if uses is not None else (state.get("max_uses") or manifest.get("max_uses") or 1))
        timestamp = now()
        _reset_cycle(state, max_uses, timestamp)
        state["total_responses"] = _count_responses(paths, clean)
        manifest["max_uses"] = max_uses
        manifest["updated_at"] = timestamp
        config.atomic_write_json(directory / "manifest.json", manifest, mode=0o600)
        config.atomic_write_json(directory / "state.json", state, mode=0o600)
    return _form_info(
        paths,
        clean,
        public_url=public_url,
        local_url=local_url,
        action="reuse",
        reused=True,
        reopened=True,
    )


def form_url(form_id: str, suffix: str = "") -> str:
    """Ruta relativa publica de un formulario (``/form/<id>``)."""
    base = f"/form/{quote(validate_form_id(form_id), safe='')}"
    if not suffix:
        return base
    return base + (suffix if suffix.startswith("/") else "/" + suffix)


# ---------------------------------------------------------------------------
# Recepcion y validacion de respuestas
# ---------------------------------------------------------------------------
@dataclass
class _Upload:
    field_id: str
    index: int
    name: str
    media_type: str
    data: bytes
    record: dict[str, Any]


def _parse_data_url(value: str, *, fallback_type: str = "application/octet-stream") -> tuple[bytes, str]:
    text = value.strip()
    media_type = fallback_type
    payload = text
    if text.startswith("data:"):
        header, sep, payload = text[5:].partition(",")
        if not sep:
            raise ValueError("data URL inválida")
        pieces = header.split(";")
        if pieces and pieces[0]:
            media_type = pieces[0] or fallback_type
        if "base64" not in [piece.lower() for piece in pieces[1:]]:
            raise ValueError("solo se admite base64 en data URLs")
    try:
        raw = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        try:
            raw = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        except Exception:
            raise ValueError("archivo en base64 inválido") from exc
    return raw, media_type


def _decode_upload(
    raw: Any,
    *,
    field_id: str,
    max_mb: int,
    fallback_name: str = "archivo",
    fallback_type: str = "application/octet-stream",
) -> tuple[str, str, bytes]:
    if isinstance(raw, Mapping):
        data_value = raw.get("data", raw.get("content", raw.get("base64")))
        name = str(raw.get("name") or fallback_name)
        media_type = str(raw.get("type") or fallback_type)
        size = raw.get("size")
    elif isinstance(raw, str):
        data_value = raw
        name = fallback_name
        media_type = fallback_type
        size = None
    else:
        raise ValueError("archivo inválido")
    if not isinstance(data_value, str) or not data_value.strip():
        raise ValueError("archivo sin datos")
    try:
        data, detected_type = _parse_data_url(data_value, fallback_type=media_type or fallback_type)
    except ValueError as exc:
        raise ValueError(str(exc)) from None
    if media_type and media_type != "application/octet-stream":
        pass
    elif detected_type:
        media_type = detected_type
    if not data:
        raise ValueError("archivo vacío")
    max_bytes = int(max_mb) * 1024 * 1024
    if len(data) > max_bytes:
        raise ValueError(f"el archivo supera el máximo de {max_mb} MB")
    if isinstance(size, (int, float)) and size > 0 and int(size) != len(data):
        # El tamano declarado por el cliente no es autoridad; se ignora si no
        # coincide (p. ej. conversiones de cámara).
        pass
    safe_name = _safe_filename(name, fallback=fallback_name)
    return safe_name, media_type or fallback_type, data


def _looks_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip() == ""
    if isinstance(value, (list, tuple, dict)):
        return len(value) == 0
    return False


def _option_values(field: Mapping[str, Any]) -> set[str]:
    return {str(option.get("value")) for option in field.get("options") or []}


def _add_upload_file_record(
    field_id: str,
    index: int,
    name: str,
    media_type: str,
    data: bytes,
    uploads: list[_Upload],
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "field_id": field_id,
        "name": name,
        "type": media_type,
        "size": len(data),
    }
    uploads.append(_Upload(field_id, index, name, media_type, data, record))
    return record


def _validate_scalar(field: Mapping[str, Any], value: Any) -> tuple[Any, str | None]:
    field_type = field["type"]
    field_id = field["id"]
    required = bool(field.get("required"))
    if field_type == "checkbox":
        if value is None:
            value = False
        if not isinstance(value, bool):
            return None, "Debe ser verdadero o falso."
        if required and not value:
            return None, "Marcá esta opción para continuar."
        return value, None
    if field_type in {"select", "radio"}:
        if _looks_empty(value):
            if required:
                return None, "Elegí una opción."
            return "", None
        text = str(value)
        if text not in _option_values(field):
            return None, "La opción elegida no es válida."
        return text, None
    if field_type == "multiselect":
        if value is None:
            value = []
        if not isinstance(value, list):
            return None, "Debe ser una lista de opciones."
        values = [str(item) for item in value]
        allowed = _option_values(field)
        if any(item not in allowed for item in values):
            return None, "Una de las opciones elegidas no es válida."
        if required and not values:
            return None, "Elegí al menos una opción."
        return values, None
    if field_type == "number":
        if _looks_empty(value):
            if required:
                return None, "Ingresá un número."
            return None, None
        if isinstance(value, bool):
            return None, "Debe ser un número."
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None, "Debe ser un número válido."
        if not math.isfinite(number):
            return None, "Debe ser un número válido."
        if field.get("min") is not None and number < float(field["min"]):
            return None, f"El valor mínimo es {field['min']}."
        if field.get("max") is not None and number > float(field["max"]):
            return None, f"El valor máximo es {field['max']}."
        step = field.get("step")
        minimum = float(field.get("min") or 0)
        if step and step > 0:
            ratio = (number - minimum) / float(step)
            if abs(ratio - round(ratio)) > 1e-6:
                return None, f"El valor debe ir en pasos de {step}."
        return int(number) if number.is_integer() else number, None
    if field_type in {"range", "rating"}:
        if _looks_empty(value):
            if required:
                return None, "Elegí un valor."
            return None, None
        if isinstance(value, bool):
            return None, "Debe ser un número."
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None, "Debe ser un número válido."
        if not math.isfinite(number):
            return None, "Debe ser un número válido."
        if field.get("min") is not None and number < float(field["min"]):
            return None, f"El valor mínimo es {field['min']}."
        if field.get("max") is not None and number > float(field["max"]):
            return None, f"El valor máximo es {field['max']}."
        return int(number) if number.is_integer() else number, None
    if field_type == "signature":
        # Se procesa aparte (archivo PNG); aqui solo se valida presencia.
        if _looks_empty(value):
            if required:
                return None, "Firmá en el recuadro."
            return None, None
        return None, None
    if field_type == "location":
        if _looks_empty(value):
            if required:
                return None, "Indicá una ubicación."
            return None, None
        if not isinstance(value, Mapping):
            return None, "La ubicación debe incluir latitud y longitud."
        try:
            lat = float(value.get("lat"))
            lng = float(value.get("lng"))
        except (TypeError, ValueError):
            return None, "La ubicación debe incluir latitud y longitud."
        if not (-90 <= lat <= 90 and -180 <= lng <= 180):
            return None, "La latitud o longitud está fuera de rango."
        result = {"lat": lat, "lng": lng}
        accuracy = value.get("accuracy")
        if isinstance(accuracy, (int, float)) and math.isfinite(float(accuracy)):
            result["accuracy"] = float(accuracy)
        return result, None
    if field_type == "motion":
        return None, None  # validado en _validate_motion
    if field_type == "password":
        if value is None:
            value = ""
        if not isinstance(value, str):
            return None, "Debe ser texto."
        if required and not value:
            return None, "Completá este campo."
        min_len = field.get("min_length")
        max_len = field.get("max_length")
        if min_len is not None and len(value) < int(min_len):
            return None, f"Debe tener al menos {min_len} caracteres."
        if max_len is not None and len(value) > int(max_len):
            return None, f"No puede superar {max_len} caracteres."
        return value, None
    # Campos de texto (y variantes).
    if value is None:
        value = ""
    if field_type in {"email", "url", "tel", "text", "textarea", "date", "time", "datetime-local", "color"}:
        if not isinstance(value, str):
            return None, "Debe ser texto."
        text = value
        if required and text.strip() == "":
            return None, "Completá este campo."
        if field_type != "password":
            min_len = field.get("min_length")
            max_len = field.get("max_length")
            if min_len is not None and len(text) < int(min_len):
                return None, f"Debe tener al menos {min_len} caracteres."
            if max_len is not None and len(text) > int(max_len):
                return None, f"No puede superar {max_len} caracteres."
        pattern = field.get("pattern")
        if pattern and text:
            try:
                if not re.search(str(pattern), text):
                    return None, "El formato no es válido."
            except re.error:
                pass
        if field_type == "email" and text.strip() and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", text.strip()):
            return None, "Ingresá un correo válido."
        if field_type == "url" and text.strip():
            if not re.match(r"^https?://[^\s]+$", text.strip(), re.IGNORECASE):
                return None, "Ingresá una URL válida (http:// o https://)."
        if field_type == "color" and text and not re.fullmatch(r"#[0-9A-Fa-f]{6}", text):
            return None, "Elegí un color válido."
        if field_type == "date" and text and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            return None, "Fecha inválida."
        if field_type == "time" and text and not re.fullmatch(r"\d{2}:\d{2}(?::\d{2})?", text):
            return None, "Hora inválida."
        if field_type == "datetime-local" and text and not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?", text):
            return None, "Fecha y hora inválidas."
        return text, None
    return value, None


def _validate_submission(
    definition: FormDefinition,
    values: Any,
    *,
    max_upload_mb: int,
) -> tuple[dict[str, Any], list[_Upload]]:
    if not isinstance(values, Mapping):
        raise WebformValidationError({"__form__": "La respuesta debe ser un objeto con 'values'."})
    errors_map: dict[str, str] = {}
    clean: dict[str, Any] = {}
    uploads: list[_Upload] = []
    for field in definition.fields:
        field_id = field["id"]
        field_type = field["type"]
        raw_value = values.get(field_id)
        required = bool(field.get("required"))
        if field_type in _FILE_FIELD_TYPES:
            if isinstance(raw_value, Mapping) and "files" in raw_value:
                raw_value = raw_value.get("files")
            if raw_value is None:
                raw_value = []
            if isinstance(raw_value, (str, Mapping)):
                raw_value = [raw_value]
            if not isinstance(raw_value, list):
                errors_map[field_id] = "Los archivos deben enviarse como una lista."
                continue
            if not raw_value:
                if required:
                    errors_map[field_id] = "Adjuntá al menos un archivo."
                else:
                    clean[field_id] = []
                continue
            max_files = int(field.get("max_files") or 1)
            if len(raw_value) > max_files:
                errors_map[field_id] = f"Se admiten como máximo {max_files} archivo(s)."
                continue
            max_mb = min(int(field.get("max_mb") or _DEFAULT_MAX_FIELD_MB), int(max_upload_mb or 50))
            records: list[dict[str, Any]] = []
            field_uploads: list[_Upload] = []
            failed = False
            for index, item in enumerate(raw_value):
                try:
                    name, media_type, data = _decode_upload(
                        item,
                        field_id=field_id,
                        max_mb=max_mb,
                        fallback_name=f"{field_id}-{index + 1}",
                    )
                except ValueError as exc:
                    errors_map[field_id] = str(exc)
                    failed = True
                    break
                record = _add_upload_file_record(
                    field_id, len(field_uploads), name, media_type, data, field_uploads
                )
                records.append(record)
            if failed:
                continue
            uploads.extend(field_uploads)
            clean[field_id] = records
            continue
        if field_type == "motion":
            value, error = _validate_motion(
                field,
                raw_value,
                uploads=uploads,
                max_upload_mb=max_upload_mb,
            )
            if error:
                errors_map[field_id] = error
            else:
                clean[field_id] = value
            continue
        if field_type == "signature":
            if _looks_empty(raw_value):
                if required:
                    errors_map[field_id] = "Firmá en el recuadro."
                else:
                    clean[field_id] = None
                continue
            if not isinstance(raw_value, str):
                errors_map[field_id] = "La firma debe ser una imagen PNG."
                continue
            try:
                name, media_type, data = _decode_upload(
                    {"name": f"{field_id}.png", "type": "image/png", "data": raw_value},
                    field_id=field_id,
                    max_mb=min(10, int(max_upload_mb or 50)),
                    fallback_name=f"{field_id}.png",
                    fallback_type="image/png",
                )
            except ValueError as exc:
                errors_map[field_id] = str(exc)
                continue
            record = _add_upload_file_record(
                field_id, 0, name, media_type, data, uploads
            )
            clean[field_id] = record
            continue
        value, error = _validate_scalar(field, raw_value)
        if error:
            errors_map[field_id] = error
        else:
            clean[field_id] = value
    if errors_map:
        raise WebformValidationError(errors_map)
    return clean, uploads


def _validate_motion(
    field: Mapping[str, Any],
    raw: Any,
    *,
    uploads: list[_Upload],
    max_upload_mb: int,
) -> tuple[Any, str | None]:
    field_id = field["id"]
    required = bool(field.get("required"))
    if _looks_empty(raw):
        if required:
            return None, "Capturá movimiento o adjuntá un video."
        return None, None
    if not isinstance(raw, Mapping):
        return None, "La captura de movimiento no es válida."
    mode = str(field.get("mode") or "sensor")
    result: dict[str, Any] = {"kind": "sensor"}
    has_content = False
    samples = raw.get("samples")
    if samples is not None and mode in {"sensor", "both"}:
        if not isinstance(samples, list):
            return None, "Las muestras de movimiento deben ser una lista."
        if len(samples) > 20000:
            return None, "Demasiadas muestras de movimiento (máximo 20000)."
        result["samples"] = samples
        result["kind"] = "sensor"
        try:
            if raw.get("duration_ms") is not None:
                result["duration_ms"] = float(raw.get("duration_ms"))
        except (TypeError, ValueError):
            pass
        if raw.get("captured_at") is not None:
            result["captured_at"] = str(raw.get("captured_at"))
        has_content = True
    files_raw = raw.get("files")
    if isinstance(files_raw, Mapping):
        files_raw = [files_raw]
    if files_raw is not None and mode in {"video", "both"}:
        if not isinstance(files_raw, list):
            return None, "Los archivos de movimiento deben ser una lista."
        if len(files_raw) > 1:
            return None, "Solo se admite un video de movimiento."
        if files_raw:
            try:
                name, media_type, data = _decode_upload(
                    files_raw[0],
                    field_id=field_id,
                    max_mb=min(int(field.get("max_mb") or 30), int(max_upload_mb or 50)),
                    fallback_name="movimiento.webm",
                    fallback_type="video/webm",
                )
            except ValueError as exc:
                return None, str(exc)
            record = _add_upload_file_record(field_id, 0, name, media_type, data, uploads)
            result["files"] = [record]
            if result.get("kind") == "sensor" and "samples" not in result:
                result["kind"] = "file"
            has_content = True
    if not has_content:
        if required:
            return None, "Capturá movimiento o adjuntá un video."
        return None, None
    return result, None


def submit_response(
    paths: config.Paths,
    form_id: str,
    payload: Mapping[str, Any],
    *,
    max_upload_mb: int = 50,
) -> dict[str, Any]:
    """Valida y guarda una respuesta; descuenta un uso de forma atomica."""
    clean_id = validate_form_id(form_id)
    directory = form_dir(paths, clean_id)
    with _FORMS_LOCK:
        definition = load_form_definition(paths, clean_id)
        state = load_state(paths, clean_id)
        if not isinstance(payload, Mapping):
            raise WebformValidationError({"__form__": "La respuesta debe ser un objeto JSON."})
        values = payload.get("values")
        submission_id = str(payload.get("submission_id") or "").strip()
        if not SUBMISSION_ID_RE.match(submission_id):
            submission_id = str(uuid.uuid4())
        response_path = directory / "responses" / f"{submission_id}.json"
        client_id = str(payload.get("client_id") or "")[:128]
        if response_path.is_file():
            existing = _read_json_file(response_path)
            if isinstance(existing, dict):
                if client_id and existing.get("client_id") and existing.get("client_id") != client_id:
                    raise WebformError("Ya existe una respuesta con ese identificador.")
                return _submit_result(existing, state, idempotent=True)
        if not bool(state.get("available")) or state.get("status") != "available":
            raise WebformError("El formulario ya no está disponible.")
        clean_values, uploads = _validate_submission(
            definition, values, max_upload_mb=int(max_upload_mb or 50)
        )
        timestamp = now()
        started_at = payload.get("started_at")
        if not isinstance(started_at, (int, float)):
            started_at = None
        response = {
            "version": 1,
            "id": submission_id,
            "form_id": clean_id,
            "form_name": definition.name,
            "form_title": definition.title,
            "submitted_at": timestamp,
            "started_at": started_at,
            "client_id": client_id or None,
            "values": clean_values,
            "files": [upload.record for upload in uploads],
        }
        next_state = dict(state)
        next_state["uses_used"] = int(state.get("uses_used") or 0) + 1
        max_uses = int(state.get("max_uses") or 0)
        if max_uses > 0:
            remaining = max(0, max_uses - next_state["uses_used"])
            next_state["uses_remaining"] = remaining
            if remaining <= 0:
                next_state["available"] = False
                next_state["status"] = "completed"
        else:
            next_state["uses_remaining"] = None
        next_state["total_responses"] = _count_responses(paths, clean_id) + 1
        next_state["updated_at"] = timestamp
        response_dir = directory / "responses" / submission_id
        try:
            config.atomic_write_json(directory / "state.json", next_state, mode=0o600)
            config.mkdir_private(response_dir)
            for upload in uploads:
                field_dir = response_dir / "files" / upload.field_id
                config.mkdir_private(field_dir)
                filename = f"{upload.index + 1:02d}-{_safe_filename(upload.name, fallback='archivo')}"
                target = field_dir / filename
                config.atomic_write_bytes(target, upload.data, mode=0o600)
                upload.record["path"] = str(target.relative_to(directory)).replace(os.sep, "/")
            config.atomic_write_json(response_path, response, mode=0o600)
        except BaseException:
            try:
                config.atomic_write_json(directory / "state.json", state, mode=0o600)
            except Exception:
                pass
            shutil.rmtree(response_dir, ignore_errors=True)
            try:
                if response_path.exists():
                    response_path.unlink()
            except OSError:
                pass
            raise
        return _submit_result(response, next_state, idempotent=False)


def _submit_result(
    response: Mapping[str, Any],
    state: Mapping[str, Any],
    *,
    idempotent: bool,
) -> dict[str, Any]:
    return {
        "ok": True,
        "response_id": response.get("id"),
        "receipt": response.get("id"),
        "submitted_at": response.get("submitted_at"),
        "idempotent": bool(idempotent),
        "uses_remaining": state.get("uses_remaining"),
        "uses_used": state.get("uses_used"),
        "status": state.get("status"),
        "available": bool(state.get("available")),
        "state": public_state(state),
    }


def list_responses(paths: config.Paths, form_id: str) -> dict[str, Any]:
    clean = validate_form_id(form_id)
    directory = form_dir(paths, clean) / "responses"
    items: list[dict[str, Any]] = []
    if directory.is_dir():
        for path in sorted(directory.glob("*.json")):
            raw = _read_json_file(path)
            if not isinstance(raw, dict):
                continue
            items.append(
                {
                    "id": raw.get("id") or path.stem,
                    "submitted_at": raw.get("submitted_at"),
                    "started_at": raw.get("started_at"),
                    "value_count": len(raw.get("values") or {}),
                    "file_count": len(raw.get("files") or []),
                }
            )
    items.sort(key=lambda item: float(item.get("submitted_at") or 0), reverse=True)
    return {
        "ok": True,
        "form_id": clean,
        "count": len(items),
        "responses": items,
    }


def get_response(paths: config.Paths, form_id: str, response_id: str) -> dict[str, Any]:
    clean = validate_form_id(form_id)
    rid = str(response_id or "").strip()
    if not SUBMISSION_ID_RE.match(rid):
        raise errors.UsageError("id de respuesta inválido")
    path = form_dir(paths, clean) / "responses" / f"{rid}.json"
    raw = _read_json_file(path)
    if not isinstance(raw, dict):
        raise WebformError("respuesta no encontrada")
    return raw


def _public_definition_for_page(definition: FormDefinition) -> dict[str, Any]:
    resolved = _resolve_asset_refs(definition)
    return resolved.public_dict()


# ---------------------------------------------------------------------------
# Mensaje de Telegram
# ---------------------------------------------------------------------------
def telegram_form_message(info: Mapping[str, Any], *, description_limit: int = 500) -> str:
    title = str(info.get("title") or info.get("name") or "Formulario")
    state = info.get("state") if isinstance(info.get("state"), Mapping) else {}
    lines = [f"Formulario: {title}"]
    manifest = info.get("manifest") if isinstance(info.get("manifest"), Mapping) else None
    description = ""
    if manifest:
        # El manifest no guarda la descripcion; el llamante puede pasarla.
        description = str(info.get("description") or "")
    if description:
        clean = " ".join(description.split())
        if len(clean) > description_limit:
            clean = clean[: description_limit - 1].rstrip() + "…"
        lines.append(clean)
    max_uses = state.get("max_uses")
    remaining = state.get("uses_remaining")
    if max_uses == 0:
        lines.append("Usos: ilimitados")
    elif remaining is not None:
        lines.append(f"Usos disponibles: {remaining}")
    if info.get("status") == "cancelled":
        lines.append("Estado: cancelado")
    lines.append(f"Abrilo acá: {info.get('url')}")
    return "\n".join(lines)


def telegram_form_markup(info: Mapping[str, Any]) -> dict[str, Any]:
    url = str(info.get("url") or "")
    rows: list[list[dict[str, Any]]] = []
    if url.startswith("https://"):
        rows.append([{"text": "Abrir mini app", "web_app": {"url": url}}])
        rows.append([{"text": "Abrir en el navegador", "url": url}])
    else:
        rows.append([{"text": "Abrir formulario", "url": url}])
    return {"inline_keyboard": rows}


def _app_url(base_url: str, suffix: str = "") -> str:
    base = str(base_url or "").rstrip("/")
    return base + (suffix if suffix.startswith("/") else "/" + suffix if suffix else "/")


# ---------------------------------------------------------------------------
# Markdown minimo y paginas HTML
# ---------------------------------------------------------------------------
def _escape(text: Any) -> str:
    return html.escape(str(text if text is not None else ""), quote=True)


def _safe_href(raw: str) -> str | None:
    value = raw.strip()
    if re.match(r"^(?:https?:|mailto:|/)[^\s]*$", value, re.IGNORECASE):
        return value
    return None


def _inline_markdown(text: str) -> str:
    """Aplica formato inline sobre texto ya escapado."""
    out = _escape(text)
    out = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", out)
    out = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)\)", lambda m: m.group(0), out)

    def link(match: re.Match[str]) -> str:
        label = match.group(1)
        href = _safe_href(html.unescape(match.group(2)))
        if not href:
            return label
        return f'<a href="{_escape(href)}" rel="noopener noreferrer">{label}</a>'

    out = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", link, out)
    out = re.sub(r"\*\*([^*\n]+)\*\*", r"<strong>\1</strong>", out)
    out = re.sub(r"__([^_\n]+)__", r"<strong>\1</strong>", out)
    out = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<em>\1</em>", out)
    out = re.sub(r"(?<!_)_([^_\n]+)_(?!_)", r"<em>\1</em>", out)
    return out


def markdown_to_html(source: str) -> str:
    """Markdown seguro (sin HTML crudo) para descripciones y bloques md."""
    text = str(source or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return ""
    lines = text.split("\n")
    out: list[str] = []
    paragraph: list[str] = []
    list_kind: str | None = None
    list_items: list[str] = []
    code_lines: list[str] | None = None

    def flush_paragraph() -> None:
        if paragraph:
            out.append("<p>" + "<br>".join(_inline_markdown(line) for line in paragraph) + "</p>")
            paragraph.clear()

    def flush_list() -> None:
        nonlocal list_kind, list_items
        if list_kind and list_items:
            tag = "ol" if list_kind == "ol" else "ul"
            out.append(f"<{tag}>" + "".join(f"<li>{_inline_markdown(item)}</li>" for item in list_items) + f"</{tag}>")
        list_kind = None
        list_items = []

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            flush_paragraph()
            flush_list()
            if code_lines is None:
                code_lines = []
            else:
                out.append("<pre><code>" + _escape("\n".join(code_lines)) + "</code></pre>")
                code_lines = None
            continue
        if code_lines is not None:
            code_lines.append(line)
            continue
        if not stripped:
            flush_paragraph()
            flush_list()
            continue
        heading = re.match(r"^(#{1,4})\s+(.+)$", stripped)
        if heading:
            flush_paragraph()
            flush_list()
            level = len(heading.group(1)) + 1  # h1 es el titulo; md empieza en h2
            level = min(6, level)
            out.append(f"<h{level}>{_inline_markdown(heading.group(2))}</h{level}>")
            continue
        bullet = re.match(r"^[-*+]\s+(.+)$", stripped)
        ordered = re.match(r"^\d+[.)]\s+(.+)$", stripped)
        if bullet or ordered:
            flush_paragraph()
            kind = "ul" if bullet else "ol"
            if list_kind and list_kind != kind:
                flush_list()
            list_kind = kind
            list_items.append((bullet or ordered).group(1))  # type: ignore[union-attr]
            continue
        if stripped.startswith(">"):
            flush_paragraph()
            flush_list()
            out.append("<blockquote>" + _inline_markdown(stripped.lstrip("> ").strip()) + "</blockquote>")
            continue
        if list_kind:
            list_items.append(stripped)
            continue
        paragraph.append(stripped)
    flush_paragraph()
    flush_list()
    if code_lines is not None:
        out.append("<pre><code>" + _escape("\n".join(code_lines)) + "</code></pre>")
    return "\n".join(out)


def _render_content_block(block: Mapping[str, Any]) -> str:
    kind = str(block.get("type") or "text")
    if kind == "markdown":
        return f'<div class="markdown">{markdown_to_html(str(block.get("text") or ""))}</div>'
    if kind == "text":
        return f'<p class="block-text">{_escape(block.get("text"))}</p>'
    if kind == "legend":
        return f'<aside class="legend">{_escape(block.get("text"))}</aside>'
    if kind == "heading":
        level = int(block.get("level") or 2)
        level = max(2, min(4, level))
        return f"<h{level}>{_escape(block.get('text'))}</h{level}>"
    if kind == "divider":
        return '<hr class="divider">'
    if kind == "image":
        caption = (
            f'<figcaption>{_escape(block.get("caption"))}</figcaption>'
            if block.get("caption")
            else ""
        )
        return (
            f'<figure class="media"><img src="{_escape(block.get("src"))}" '
            f'alt="{_escape(block.get("alt") or block.get("caption") or "")}" '
            f'loading="lazy">{caption}</figure>'
        )
    if kind == "audio":
        caption = (
            f'<figcaption>{_escape(block.get("caption") or block.get("title") or "")}</figcaption>'
            if (block.get("caption") or block.get("title"))
            else ""
        )
        return f'<figure class="media"><audio controls preload="metadata" src="{_escape(block.get("src"))}"></audio>{caption}</figure>'
    if kind == "video":
        caption = (
            f'<figcaption>{_escape(block.get("caption") or block.get("title") or "")}</figcaption>'
            if (block.get("caption") or block.get("title"))
            else ""
        )
        return f'<figure class="media"><video controls playsinline preload="metadata" src="{_escape(block.get("src"))}"></video>{caption}</figure>'
    return ""


def _theme_attrs(definition: FormDefinition) -> tuple[str, str]:
    theme = definition.theme or {}
    classes: list[str] = []
    mode = str(theme.get("mode") or "auto")
    if mode == "dark":
        classes.append("theme-dark")
    elif mode == "light":
        classes.append("theme-light")
    style = ""
    accent = theme.get("accent")
    if accent:
        style = f' style="--accent: {_escape(accent)};"'
    return (" ".join(classes), style)


def _load_assets_module() -> Any:
    from . import webform_assets

    return webform_assets


def _base_html(
    *,
    lang: str,
    title: str,
    body: str,
    classes: str = "",
    style: str = "",
    scripts: str = "",
) -> str:
    assets = _load_assets_module()
    return f"""<!doctype html>
<html lang="{_escape(lang)}" class="{_escape(classes).strip()}"{style}>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="theme-color" content="#f5f3ef">
  <meta name="color-scheme" content="light dark">
  <title>{_escape(title)}</title>
  <style>{assets.PAGE_CSS}</style>
</head>
<body>
  <a class="skip-link" href="#contenido">Saltar al contenido</a>
  {body}
  {scripts}
</body>
</html>
"""


def _nav_footer() -> str:
    return (
        '<footer class="page-footer">'
        "<span>Formulario alojado por tgc</span>"
        '<span aria-hidden="true">·</span>'
        "<span>Los enlaces son personales; no los compartas si el formulario es privado.</span>"
        "</footer>"
    )


def _content_html(definition: FormDefinition) -> str:
    parts: list[str] = []
    if definition.description.strip():
        parts.append(f'<div class="markdown description">{markdown_to_html(definition.description)}</div>')
    for block in definition.content:
        rendered = _render_content_block(block)
        if rendered:
            parts.append(rendered)
    return "\n".join(parts)


def render_form_page(
    paths: config.Paths, form_id: str, *, base_url: str, auto_init: bool = False
) -> str:
    """HTML del formulario (o de su estado cerrado) listo para servir.

    Con ``auto_init=True`` (la app todavía no está asociada) incluye el script
    que intenta inicializarla con el ``initData`` de Telegram si la página se
    abrió como Mini App. Así un botón ``web_app`` de un formulario ya
    desplegado también completa la asociación automáticamente.
    """
    definition = _resolve_asset_refs(load_form_definition(paths, form_id))
    manifest = load_manifest(paths, form_id)
    state = load_state(paths, form_id)
    classes, style = _theme_attrs(definition)
    if not bool(state.get("available")) or state.get("status") != "available":
        return render_closed_page(
            definition,
            state,
            classes=classes,
            style=style,
            auto_init=auto_init,
        )
    public_def = definition.public_dict()
    safe_bootstrap = json.dumps(
        {
            "form": public_def,
            "state": public_state(state),
            "form_id": form_id,
            "manifest": {
                "id": manifest.get("id"),
                "name": manifest.get("name"),
                "title": manifest.get("title"),
                "updated_at": manifest.get("updated_at"),
            },
            "endpoints": {
                "submit": f"/form/{quote(form_id, safe='')}/submit",
                "state": f"/form/{quote(form_id, safe='')}/state.json",
                "json_form": f"/form/{quote(form_id, safe='')}/json-form",
            },
        },
        ensure_ascii=False,
    ).replace("<", "\\u003c")
    uses = (
        "Usos ilimitados"
        if state.get("max_uses") == 0
        else f"Usos disponibles: {state.get('uses_remaining')} de {state.get('max_uses')}"
    )
    assets = _load_assets_module()
    init_status = (
        '<p class="form-uses" id="telegram-init-status" role="status" aria-live="polite" hidden></p>'
        if auto_init
        else ""
    )
    init_script = f"<script>{assets.INIT_JS}</script>" if auto_init else ""
    body = f"""
  <main id="contenido" class="shell">
    <article class="form-card" data-form-id="{_escape(form_id)}">
      <header class="form-header">
        <p class="form-kicker">Formulario</p>
        <h1>{_escape(definition.title)}</h1>
        {_content_html(definition)}
        <p class="form-uses" id="form-uses">{_escape(uses)}</p>
        {init_status}
      </header>
      <div id="form-status" class="form-status" role="status" aria-live="polite"></div>
      <div id="form-root"></div>
      <noscript>
        <p class="noscript">Este formulario necesita JavaScript para enviar respuestas. Podés habilitarlo o abrir el enlace en otro navegador.</p>
      </noscript>
    </article>
    {_nav_footer()}
  </main>
  <script type="application/json" id="form-bootstrap">{safe_bootstrap}</script>
  <script>{assets.FORM_JS}</script>
  {init_script}
"""
    return _base_html(
        lang=definition.lang,
        title=definition.title,
        body=body,
        classes=classes,
        style=style,
    )


def render_closed_page(
    definition: FormDefinition,
    state: Mapping[str, Any],
    *,
    classes: str = "",
    style: str = "",
    auto_init: bool = False,
) -> str:
    status = str(state.get("status") or "closed")
    message = definition.closed_message
    if status == "cancelled":
        heading = "Formulario cancelado"
        message = "El formulario fue cancelado. Pedile al agente un enlace nuevo si necesitás responder."
    elif status == "completed":
        heading = "Formulario completado"
        message = "Ya se recibieron todas las respuestas disponibles para este formulario."
    else:
        heading = "Formulario cerrado"
        message = str(state.get("closed_message") or message)
    init_status = (
        '<p class="form-uses" id="telegram-init-status" role="status" aria-live="polite" hidden></p>'
        if auto_init
        else ""
    )
    init_script = (
        f"<script>{_load_assets_module().INIT_JS}</script>" if auto_init else ""
    )
    body = f"""
  <main id="contenido" class="shell">
    <article class="form-card closed-card">
      <p class="form-kicker">Formulario</p>
      <h1>{_escape(heading)}</h1>
      <p class="block-text">{_escape(message)}</p>
      <p class="form-uses">Formulario: {_escape(definition.name)}</p>
      {init_status}
    </article>
    {_nav_footer()}
  </main>
  {init_script}
"""
    # ``_content_html`` no se usa aqui: el mensaje de cierre es intencional y
    # no debe exponer el contenido cuando el formulario esta cerrado.
    return _base_html(
        lang=definition.lang,
        title=heading,
        body=body,
        classes=classes,
        style=style,
    )


def render_error_page(title: str, message: str, *, status: int = 404) -> str:
    body = f"""
  <main id="contenido" class="shell">
    <article class="form-card closed-card">
      <p class="form-kicker">Mini app</p>
      <h1>{_escape(title)}</h1>
      <p class="block-text">{_escape(message)}</p>
      <p class="form-uses">HTTP {int(status)}</p>
    </article>
    {_nav_footer()}
  </main>
"""
    return _base_html(lang="es", title=title, body=body)


def render_home_page(
    *,
    available: bool,
    url: str | None,
    pending: bool,
    expires_at: float | None,
    verified: bool,
    error: str | None = None,
    attempts_left: int | None = None,
    forms_count: int | None = None,
) -> str:
    """Pagina principal de la mini app: verificacion o estado asociado."""
    if available:
        body = f"""
  <main id="contenido" class="shell">
    <article class="form-card home-card">
      <p class="form-kicker">Mini app</p>
      <h1>Mini app asociada</h1>
      <p class="block-text">La mini app de tgc está disponible en:</p>
      <p class="home-url"><a href="{_escape(url)}">{_escape(url)}</a></p>
      {f'<p class="form-uses">{int(forms_count)} formulario(s) desplegados.</p>' if forms_count is not None else ''}
      <p class="block-text">Los formularios se abren desde los enlaces que envíe el agente por Telegram.</p>
    </article>
    {_nav_footer()}
  </main>
"""
        return _base_html(lang="es", title="Mini app asociada", body=body)

    if pending:
        remaining_minutes = 0
        if expires_at:
            remaining_minutes = max(0, int(round((float(expires_at) - time.time()) / 60)))
        left = ""
        if attempts_left is not None:
            left = f"<p class=\"form-uses\">Intentos restantes: {int(attempts_left)}.</p>"
        error_html = f'<p class="form-error" role="alert">{_escape(error)}</p>' if error else ""
        confirmed = '<p class="form-success" role="status">Mini app verificada.</p>' if verified else ""
        body = f"""
  <main id="contenido" class="shell">
    <article class="form-card">
      <p class="form-kicker">Asociar mini app</p>
      <h1>Ingresá el código de 4 dígitos</h1>
      <p class="block-text">El agente ejecutó <code>tgc setup-app</code> y te dio un código. Ingresalo acá para asociar esta mini app a tu cuenta de tgc.</p>
      <p class="block-text">Si ya registraste esta URL en BotFather, también podés abrirla desde Telegram y se inicializa automáticamente con tu cuenta.</p>
      {confirmed}
      {error_html}
      <form class="verify-form" method="post" action="/verify">
        <label class="field-label" for="verify-code">Código de verificación</label>
        <input class="field-input code-input" id="verify-code" name="code" type="text" inputmode="numeric" pattern="[0-9]*" maxlength="4" autocomplete="one-time-code" placeholder="0000" required autofocus>
        <button class="btn btn-primary" type="submit">Verificar mini app</button>
      </form>
      {left}
      <p class="form-uses" id="telegram-init-status" role="status" aria-live="polite" hidden></p>
      <p class="form-uses">El código vence en aproximadamente {remaining_minutes} minuto(s).</p>
    </article>
    {_nav_footer()}
  </main>
"""
        assets = _load_assets_module()
        scripts = f"<script>{assets.INIT_JS}</script>"
        return _base_html(
            lang="es", title="Verificar mini app", body=body, scripts=scripts
        )

    assets = _load_assets_module()
    scripts = f"<script>{assets.INIT_JS}</script>"
    body = f"""
  <main id="contenido" class="shell">
    <article class="form-card home-card">
      <p class="form-kicker">Mini app</p>
      <h1>Mini app pendiente de inicialización</h1>
      <p class="block-text">Si ya registraste esta URL en BotFather, abrí la mini app desde Telegram: se asocia automáticamente con tu cuenta.</p>
      <p class="block-text">Si la abrís en un navegador normal, ejecutá <code>tgc setup-app --https</code> en la terminal para generar un código de 4 dígitos.</p>
      {f'<p class="form-error" role="alert">{_escape(error)}</p>' if error else ''}
      <p class="form-uses" id="telegram-init-status" role="status" aria-live="polite" hidden></p>
    </article>
    {_nav_footer()}
  </main>
"""
    return _base_html(lang="es", title="Mini app", body=body, scripts=scripts)
