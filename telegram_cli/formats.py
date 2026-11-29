"""Formatos de texto, teclados inline, plantillas y utilidades de presentacion.

Este modulo es puro (sin red ni estado global): convierte Markdown simple a
HTML de Telegram, trocea mensajes respetando limites, detecta tipos de archivo
por extension y compone los mensajes de notificacion.

Notas de diseno:

* El HTML que se envia a Telegram se construye **siempre escapando primero** el
  texto del usuario; despues se aplican las marcas Markdown. Asi un texto con
  ``<`` o ``&`` nunca rompe el ``parse_mode``.
* ``split_message`` evita cortar etiquetas HTML y entidades: los fragmentos que
  produce se pueden enviar tal cual con ``parse_mode="HTML"``.
* ``safe_write``/``safe_print`` nunca lanzan ``UnicodeEncodeError`` (consola
  Windows cp1252).
* Nada de efectos colaterales al importar.
"""

from __future__ import annotations

import html
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

from .protocol import (
    CALLBACK_MAX_BYTES,
    CALLBACK_PREFIX,
    MAX_CAPTION_LEN,
    MAX_MESSAGE_LEN,
    MediaKind,
    Settings,
)

__all__ = [
    "DEFAULT_TEMPLATES",
    "ICONS",
    "escape_html",
    "markdown_to_html",
    "markdown_to_plain",
    "prepare_text",
    "split_message",
    "split_caption",
    "detect_media_kind",
    "human_bytes",
    "human_duration",
    "safe_filename",
    "truncate",
    "inline_keyboard",
    "callback_data",
    "parse_callback_data",
    "progress_bar",
    "template",
    "notify_message",
    "safe_write",
    "safe_print",
]


# ---------------------------------------------------------------------------
# Escape / Markdown -> HTML
# ---------------------------------------------------------------------------
def escape_html(text: str | None) -> str:
    """Escapa ``&``, ``<`` y ``>`` para ``parse_mode="HTML"``.

    No escapa comillas (no hacen falta fuera de atributos; los atributos se
    escapan en ``markdown_to_html``).
    """
    if text is None:
        return ""
    return html.escape(str(text), quote=False)


_FENCE_RE = re.compile(r"^\s*(?P<fence>`{3,}|~{3,})\s*(?P<lang>[A-Za-z0-9_+#.-]*)\s*$")
_HEADING_RE = re.compile(r"^\s*#{1,6}\s+(?P<text>.+?)\s*$")
_HR_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
_QUOTE_RE = re.compile(r"^\s*>\s?(?P<text>.*)$")
_CHECK_RE = re.compile(r"^(?P<indent>\s*)[-*+]\s+\[(?P<mark>[ xX])\]\s+(?P<text>.*)$")
_UL_RE = re.compile(r"^(?P<indent>\s*)[-*+]\s+(?P<text>.*)$")
_OL_RE = re.compile(r"^(?P<indent>\s*)(?P<num>\d{1,3}[.)])\s+(?P<text>.*)$")

_INLINE_RE = re.compile(
    r"`(?P<code>[^`\n]+)`"
    r"|\[(?P<link_text>[^\]\n]+)\]\((?P<link_url>[^()\s]+)\)"
    r"|\*\*(?P<bold>[^*\n]+?)\*\*"
    r"|(?<!\w)__(?P<bold2>[^_\n]+?)__(?!\w)"
    r"|~~(?P<strike>[^~\n]+?)~~"
    r"|\*(?P<italic>[^*\n]+?)\*"
    r"|(?<!\w)_(?P<italic2>[^_\n]+?)_(?!\w)"
)

_ALLOWED_URL_RE = re.compile(r"^(?:https?://|tg://|mailto:)", re.IGNORECASE)


def _url_attr(url: str) -> str:
    return url.replace('"', "&quot;").replace("'", "&#39;")


def _inline_html(text: str, depth: int = 0) -> str:
    """Aplica formato inline a un texto **ya escapado**."""
    if not text or depth > 3:
        return text
    pieces: list[str] = []
    pos = 0
    for match in _INLINE_RE.finditer(text):
        pieces.append(text[pos:match.start()])
        groups = match.groupdict()
        if groups.get("code") is not None:
            pieces.append(f"<code>{groups['code']}</code>")
        elif groups.get("link_text") is not None and groups.get("link_url"):
            label = groups["link_text"]
            url = groups["link_url"]
            if _ALLOWED_URL_RE.match(url):
                pieces.append(f'<a href="{_url_attr(url)}">{label}</a>')
            else:
                pieces.append(match.group(0))
        elif groups.get("bold") is not None:
            pieces.append(f"<b>{_inline_html(groups['bold'], depth + 1)}</b>")
        elif groups.get("bold2") is not None:
            pieces.append(f"<b>{_inline_html(groups['bold2'], depth + 1)}</b>")
        elif groups.get("strike") is not None:
            pieces.append(f"<s>{_inline_html(groups['strike'], depth + 1)}</s>")
        elif groups.get("italic") is not None:
            pieces.append(f"<i>{_inline_html(groups['italic'], depth + 1)}</i>")
        elif groups.get("italic2") is not None:
            pieces.append(f"<i>{_inline_html(groups['italic2'], depth + 1)}</i>")
        pos = match.end()
    pieces.append(text[pos:])
    return "".join(pieces)


def _render_text_line(line: str) -> str:
    """Convierte una linea Markdown (fuera de bloque de codigo) a HTML."""
    if not line.strip():
        return ""
    heading = _HEADING_RE.match(line)
    if heading:
        inner = _inline_html(escape_html(heading.group("text")))
        if "<b>" in inner or "<strong>" in inner:
            return inner
        return f"<b>{inner}</b>"
    if _HR_RE.match(line):
        return "──────────"
    quote = _QUOTE_RE.match(line)
    if quote:
        return "▎ " + _inline_html(escape_html(quote.group("text")))
    check = _CHECK_RE.match(line)
    if check:
        mark = "☑" if check.group("mark").lower() == "x" else "☐"
        return f"{check.group('indent')}{mark} {_inline_html(escape_html(check.group('text')))}"
    unordered = _UL_RE.match(line)
    if unordered:
        return f"{unordered.group('indent')}• {_inline_html(escape_html(unordered.group('text')))}"
    ordered = _OL_RE.match(line)
    if ordered:
        return (
            f"{ordered.group('indent')}{ordered.group('num')} "
            f"{_inline_html(escape_html(ordered.group('text')))}"
        )
    return _inline_html(escape_html(line))


def _iter_blocks(text: str) -> list[tuple[str, str, str]]:
    """Trocea en bloques: ``("text", contenido, "")`` o ``("code", contenido, lang)``.

    Un fence sin cerrar se trata como texto (asi no inventamos un cierre).
    """
    lines = text.split("\n")
    blocks: list[tuple[str, str, str]] = []
    text_lines: list[str] = []
    fence: str | None = None
    fence_lang = ""
    code_lines: list[str] = []

    def flush_text() -> None:
        if text_lines:
            blocks.append(("text", "\n".join(text_lines), ""))
            text_lines.clear()

    for line in lines:
        match = _FENCE_RE.match(line)
        if fence is None and match:
            flush_text()
            fence = match.group("fence")
            fence_lang = match.group("lang") or ""
            code_lines = []
            continue
        if fence is not None:
            stripped = line.strip()
            if (
                stripped
                and stripped[0] == fence[0]
                and len(stripped) >= len(fence)
                and stripped == fence[0] * len(stripped)
            ):
                blocks.append(("code", "\n".join(code_lines), fence_lang))
                fence = None
                fence_lang = ""
                code_lines = []
            else:
                code_lines.append(line)
            continue
        text_lines.append(line)

    if fence is not None:  # fence sin cerrar: mejor texto que un bloque roto
        text_lines.append(fence + fence_lang)
        text_lines.extend(code_lines)
    flush_text()
    return blocks


def markdown_to_html(text: str | None) -> str:
    """Convierte Markdown simple al HTML aceptado por Telegram.

    Soporta:

    * ``**negrita**`` / ``__negrita__``
    * ``*cursiva*`` / ``_cursiva_``
    * ``~~tachado~~``
    * ```` `codigo` ```` inline
    * bloques ```` ```lenguaje ... ``` ```` (``<pre><code class="language-x">``)
    * ``[texto](https://url)`` (solo http/https/tg/mailto)
    * listas ``-``, ``*``, ``+`` y numeradas; ``- [ ]`` / ``- [x]``
    * encabezados ``#``...``######`` (se convierten en negrita, Telegram no
      tiene headers)
    * ``> cita`` (se marca con ``▎``) y ``---`` (linea horizontal)

    El texto se escapa antes de aplicar las marcas, por lo que es seguro con
    ``parse_mode="HTML"``.
    """
    if not text:
        return ""
    source = str(text).replace("\r\n", "\n").replace("\r", "\n")
    parts: list[str] = []
    for kind, content, lang in _iter_blocks(source):
        if kind == "code":
            body = escape_html(content)
            language = f' class="language-{escape_html(lang)}"' if lang else ""
            parts.append(f"<pre><code{language}>{body}</code></pre>")
        else:
            parts.append("\n".join(_render_text_line(line) for line in content.split("\n")))
    return "\n".join(part for part in parts if part != "")


_CODE_SEGMENT_RE = re.compile(r"```[^\n]*\n?(?P<block>.*?)(?:```|$)|`(?P<inline>[^`\n]+)`", re.DOTALL)
_LINK_RE = re.compile(r"\[(?P<label>[^\]\n]+)\]\((?P<url>[^()\s]+)\)")


def markdown_to_plain(text: str | None) -> str:
    """Quita las marcas Markdown dejando texto legible.

    Los codigos se conservan tal cual, los enlaces pasan a ``texto (url)`` y los
    encabezados pierden las ``#``. Util para ``parse_mode=None``.
    """
    if not text:
        return ""
    source = str(text).replace("\r\n", "\n").replace("\r", "\n")
    placeholders: list[str] = []

    def protect(match: re.Match[str]) -> str:
        block = match.group("block")
        inline = match.group("inline")
        if block is not None:
            placeholders.append(block.strip("\n"))
        else:
            placeholders.append(inline)
        return f"\x00{len(placeholders) - 1}\x00"

    protected = _CODE_SEGMENT_RE.sub(protect, source)

    def link(match: re.Match[str]) -> str:
        label = match.group("label")
        url = match.group("url")
        return url if label == url else f"{label} ({url})"

    protected = _LINK_RE.sub(link, protected)
    protected = re.sub(r"\*\*(.+?)\*\*", r"\1", protected, flags=re.DOTALL)
    protected = re.sub(r"__(.+?)__", r"\1", protected, flags=re.DOTALL)
    protected = re.sub(r"~~(.+?)~~", r"\1", protected, flags=re.DOTALL)
    protected = re.sub(r"(?<!\*)\*(?!\*)([^*\n]+?)\*(?!\*)", r"\1", protected)
    protected = re.sub(r"(?<!\w)_(?!_)([^_\n]+?)_(?!\w)", r"\1", protected)

    lines: list[str] = []
    for line in protected.split("\n"):
        heading = _HEADING_RE.match(line)
        if heading:
            line = heading.group("text")
        if _HR_RE.match(line):
            line = "──────────"
        else:
            quote = _QUOTE_RE.match(line)
            if quote:
                line = quote.group("text")
            else:
                check = _CHECK_RE.match(line)
                if check:
                    mark = "☑" if check.group("mark").lower() == "x" else "☐"
                    line = f"{check.group('indent')}{mark} {check.group('text')}"
                else:
                    unordered = _UL_RE.match(line)
                    if unordered:
                        line = f"{unordered.group('indent')}• {unordered.group('text')}"
        lines.append(line)
    result = "\n".join(lines)

    def restore(match: re.Match[str]) -> str:
        return placeholders[int(match.group(1))]

    return re.sub(r"\x00(\d+)\x00", restore, result)


def prepare_text(text: str, parse_mode: str | None = "html") -> tuple[str, str | None]:
    """Prepara un texto para la Bot API.

    Devuelve ``(texto, parse_mode_para_telegram)``:

    * ``"html"`` (por defecto): convierte Markdown a HTML y devuelve ``"HTML"``.
    * ``"markdown"`` / ``"md"``: el mismo camino que ``html`` (preferimos HTML
      porque es mas predecible en Telegram).
    * ``"markdownv2"``: se envia tal cual como ``"MarkdownV2"`` (el usuario ya
      escapo las marcas).
    * ``"plain"`` / ``"text"`` / ``"none"``: quita el Markdown y no usa modo.
    * ``None``: devuelve el texto tal cual y ``None`` (sin parse mode).
    """
    if text is None:
        return "", None
    source = str(text)
    if not source:
        return "", None
    if parse_mode is None:
        return source, None
    mode = str(parse_mode).strip().lower()
    if mode in ("plain", "text", "none", "raw"):
        return markdown_to_plain(source), None
    if mode in ("markdownv2", "mdv2"):
        return source, "MarkdownV2"
    return markdown_to_html(source), "HTML"


# ---------------------------------------------------------------------------
# Troceado de mensajes
# ---------------------------------------------------------------------------
def _html_safe_cut(text: str, cut: int) -> int:
    """Retrocede ``cut`` para no partir una etiqueta HTML ni una entidad."""
    cut = max(1, min(int(cut), len(text) - 1))
    last_lt = text.rfind("<", 0, cut)
    last_gt = text.rfind(">", 0, cut)
    if last_lt > last_gt:
        closing = text.find(">", cut)
        if closing != -1 and closing - last_lt <= 200:
            cut = max(1, last_lt)
    last_amp = text.rfind("&", 0, cut)
    last_semi = text.rfind(";", 0, cut)
    if last_amp > last_semi:
        ending = text.find(";", cut)
        if ending != -1 and ending - last_amp <= 12:
            cut = max(1, last_amp)
    return max(1, cut)


def _choose_cut(text: str, limit: int) -> int:
    """Elige un punto de corte "bonito" para el primer trozo."""
    minimum = max(1, limit // 3)
    for separator in ("\n\n", "\n", " "):
        position = text.rfind(separator, 0, limit)
        if position >= minimum:
            cut = position if separator == "\n\n" else position + len(separator)
            return _html_safe_cut(text, cut)
    return _html_safe_cut(text, limit)


_HTML_TAG_RE = re.compile(
    r"<(?P<close>/)?(?P<name>[A-Za-z][A-Za-z0-9]*)(?P<attrs>(?:[^<>\"']|\"[^\"]*\"|'[^']*')*)>"
)
_VOID_TAGS = {"br", "hr", "img", "input", "meta", "link", "wbr"}


def _balance_tags(text: str) -> tuple[str, str]:
    """Devuelve ``(cierres, reaperturas)`` para dejar un trozo como HTML valido.

    Un fragmento que corta ``<b>texto`` se envia como ``<b>texto</b>`` y el
    siguiente trozo empieza reabriendo ``<b>``. Las etiquetas con atributos
    (``<a href=...>``, ``<pre><code class=...>``) conservan sus atributos.
    """
    if "<" not in text:
        return "", ""
    stack: list[tuple[str, str]] = []
    for match in _HTML_TAG_RE.finditer(text):
        name = match.group("name").lower()
        if match.group("close"):
            for index in range(len(stack) - 1, -1, -1):
                if stack[index][0] == name:
                    del stack[index:]
                    break
            continue
        attrs = match.group("attrs") or ""
        if name in _VOID_TAGS or attrs.rstrip().endswith("/"):
            continue
        stack.append((name, match.group(0)))
    closers = "".join(f"</{name}>" for name, _raw in reversed(stack))
    reopeners = "".join(raw for _name, raw in stack)
    return closers, reopeners


def _split_plain(segment: str, limit: int) -> list[str]:
    """Trocea texto plano/HTML en trozos validos (equilibra etiquetas)."""
    chunks: list[str] = []
    text = segment
    prefix = ""
    while text:
        if len(text) + len(prefix) <= limit:
            body = text.rstrip("\n")
            closers, _ = _balance_tags(body)
            if len(prefix) + len(body) + len(closers) <= limit:
                chunk = prefix + body + closers
                if chunk.strip():
                    chunks.append(chunk)
                break
        if len(prefix) >= limit - 8:  # anidamiento degenerado: mejor no perder texto
            chunks.append(truncate(prefix + text, limit))
            break
        budget = limit - len(prefix)
        # Si hay etiquetas HTML reservamos espacio para los cierres; el texto
        # plano (mayoria de los casos) aprovecha el limite completo.
        reserve = 24 if "<" in text else 0
        cut = _choose_cut(text, max(1, budget - reserve))
        for _ in range(8):
            body = text[:cut]
            closers, _reopen = _balance_tags(body)
            excess = len(prefix) + len(body) + len(closers) - limit
            if excess <= 0:
                break
            new_cut = _html_safe_cut(text, max(1, cut - excess))
            if new_cut >= cut:
                new_cut = cut - 1
            if new_cut < 1:
                cut = 1
                break
            cut = new_cut
        body = text[:cut]
        closers, reopeners = _balance_tags(body)
        chunk = prefix + body.rstrip(" \t\n") + closers
        if len(chunk) > limit:
            chunk = chunk[: _html_safe_cut(chunk, limit)]
        if chunk.strip():
            chunks.append(chunk)
        if cut >= len(text):
            break
        text = text[cut:].lstrip("\n")
        prefix = reopeners if text else ""
    return [chunk for chunk in chunks if chunk.strip()]


def _split_code(lang: str, content: str, limit: int) -> list[str]:
    opener = "```" + lang
    closer = "\n```"
    room = limit - len(opener) - 1 - len(closer)
    if room <= 8:
        return _split_plain(opener + "\n" + content + closer, limit)

    parts: list[str] = []
    current: list[str] = []
    current_len = 0
    for line in content.split("\n"):
        while len(line) > room:
            if current:
                parts.append("\n".join(current))
                current = []
                current_len = 0
            parts.append(line[:room])
            line = line[room:]
        added = len(line) + (1 if current else 0)
        if current and current_len + added > room:
            parts.append("\n".join(current))
            current = [line]
            current_len = len(line)
        else:
            current.append(line)
            current_len += added
    if current:
        parts.append("\n".join(current))
    if not parts:
        parts = [""]
    return [opener + "\n" + part + closer for part in parts]


def split_message(text: str, limit: int = MAX_MESSAGE_LEN) -> list[str]:
    """Trocea ``text`` en fragmentos de como maximo ``limit`` caracteres.

    Corta preferentemente en parrafos, luego en lineas, luego en espacios y solo
    como ultimo recurso dentro de una palabra. Respeta los bloques de codigo
    (los reabre si hay que partirlos) y no parte etiquetas HTML ni entidades.
    Devuelve ``[]`` si el texto esta vacio.
    """
    if not text:
        return []
    raw = str(text)
    limit = max(1, int(limit))
    if len(raw) <= limit:
        return [raw]
    chunks: list[str] = []
    for kind, content, lang in _iter_blocks(raw.replace("\r\n", "\n")):
        if kind == "code":
            chunks.extend(_split_code(lang, content, limit))
        else:
            chunks.extend(_split_plain(content, limit))
    return [chunk for chunk in chunks if chunk.strip()]


def truncate(text: str | None, limit: int) -> str:
    """Recorta ``text`` a ``limit`` caracteres anadiendo ``…`` si hace falta."""
    raw = "" if text is None else str(text)
    limit = int(limit)
    if limit <= 0:
        return ""
    if len(raw) <= limit:
        return raw
    if limit == 1:
        return "…"
    cut = _html_safe_cut(raw, limit - 1)
    return raw[:cut].rstrip() + "…"


def split_caption(text: str | None) -> str:
    """Devuelve una caption valida (<= 1024 caracteres).

    Si el texto es mas largo se recorta en un punto seguro y se anade ``…``;
    Telegram no acepta captions de mas de 1024 caracteres.
    """
    raw = "" if text is None else str(text)
    if len(raw) <= MAX_CAPTION_LEN:
        return raw
    return truncate(raw, MAX_CAPTION_LEN)


# ---------------------------------------------------------------------------
# Tipos de archivo por extension
# ---------------------------------------------------------------------------
_MEDIA_EXTENSIONS: dict[str, str] = {
    ".jpg": "photo",
    ".jpeg": "photo",
    ".png": "photo",
    ".webp": "photo",
    ".bmp": "photo",
    ".tif": "photo",
    ".tiff": "photo",
    ".heic": "photo",
    ".heif": "photo",
    ".avif": "photo",
    ".mp4": "video",
    ".mov": "video",
    ".m4v": "video",
    ".mkv": "video",
    ".webm": "video",
    ".avi": "video",
    ".wmv": "video",
    ".flv": "video",
    ".mpeg": "video",
    ".mpg": "video",
    ".3gp": "video",
    ".ts": "video",
    ".mp3": "audio",
    ".m4a": "audio",
    ".aac": "audio",
    ".flac": "audio",
    ".wav": "audio",
    ".wma": "audio",
    ".opus": "audio",
    ".ogg": "audio",
    ".oga": "voice",
    ".gif": "animation",
}


def detect_media_kind(path: Path | str) -> MediaKind:
    """Detecta como enviar un archivo segun su extension (default: documento).

    Reconoce ~32 extensiones de imagen, video, audio, voz y animacion. Lo que no
    reconoce se envia como ``document`` (la Bot API degrada solo si el formato
    no vale para el tipo pedido).
    """
    try:
        suffix = Path(str(path)).suffix.lower()
    except (OSError, ValueError):
        return "document"
    return _MEDIA_EXTENSIONS.get(suffix, "document")  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# Presentacion de magnitudes
# ---------------------------------------------------------------------------
def human_bytes(n: int | float) -> str:
    """Formatea bytes de forma humana: ``512 B``, ``1.5 KB``, ``2 MB``."""
    try:
        value = float(n)
    except (TypeError, ValueError):
        return str(n)
    sign = "-" if value < 0 else ""
    value = abs(value)
    units = ("B", "KB", "MB", "GB", "TB", "PB")
    index = 0
    while value >= 1024.0 and index < len(units) - 1:
        value /= 1024.0
        index += 1
    if index == 0:
        return f"{sign}{int(round(value))} B"
    if value >= 100:
        text = f"{value:.0f}"
    elif value >= 10:
        text = f"{value:.1f}".rstrip("0").rstrip(".")
    else:
        text = f"{value:.2f}".rstrip("0").rstrip(".")
    return f"{sign}{text} {units[index]}"


def human_duration(seconds: float | None) -> str:
    """Formatea una duracion: ``8s``, ``1m 23s``, ``2h 5m``, ``1d 3h``."""
    try:
        total = float(seconds)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return str(seconds)
    if total != total or total <= 0:  # NaN o <= 0
        return "0s"
    if total < 10:
        return f"{total:g}s"
    if total < 60:
        return f"{total:.0f}s"
    if total < 3600:
        minutes = int(total // 60)
        secs = int(round(total - minutes * 60))
        if secs == 60:
            minutes += 1
            secs = 0
        return f"{minutes}m {secs}s" if secs else f"{minutes}m"
    if total < 86400:
        hours = int(total // 3600)
        minutes = int(round((total - hours * 3600) // 60))
        if minutes == 60:
            hours += 1
            minutes = 0
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    days = int(total // 86400)
    hours = int(round((total - days * 86400) // 3600))
    if hours == 24:
        days += 1
        hours = 0
    return f"{days}d {hours}h" if hours else f"{days}d"


_WINDOWS_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_BAD_FILENAME_CHARS = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]')
_MAX_FILENAME_LEN = 120


def safe_filename(name: str | None) -> str:
    """Convierte un nombre arbitrario en un nombre de archivo seguro.

    Quita rutas, caracteres prohibidos en Windows, espacios sobrantes, nombres
    reservados (``CON``, ``NUL``...), puntos finales y limita a 120 caracteres
    conservando la extension. Si no queda nada devuelve ``"file"``.
    """
    raw = "" if name is None else str(name)
    raw = raw.replace("\\", "/")
    base = raw.rsplit("/", 1)[-1]
    base = _BAD_FILENAME_CHARS.sub("_", base)
    base = re.sub(r"\s+", " ", base).strip()
    base = base.strip(". ")
    if not base:
        return "file"

    stem, dot, extension = base.rpartition(".")
    has_extension = bool(dot) and bool(stem) and len(extension) <= 12
    if not has_extension:
        stem, extension = base, ""
    if stem.upper() in _WINDOWS_RESERVED:
        stem = f"_{stem}"
    base = f"{stem}.{extension}" if extension else stem

    if len(base) > _MAX_FILENAME_LEN:
        if extension:
            keep = _MAX_FILENAME_LEN - len(extension) - 1
            base = f"{stem[:keep]}.{extension}" if keep > 0 else stem[:_MAX_FILENAME_LEN]
        else:
            base = base[:_MAX_FILENAME_LEN]
    base = base.strip(". ") or "file"
    return base


# ---------------------------------------------------------------------------
# Teclados y callbacks
# ---------------------------------------------------------------------------
def inline_keyboard(rows: Sequence[Sequence[Mapping[str, Any]]] | None) -> dict:
    """Construye ``{"inline_keyboard": [...]}`` saneando filas y botones.

    Descarta filas/botones vacios, quita valores ``None`` y valida que
    ``callback_data`` no pase de 64 bytes. Una lista vacia produce
    ``{"inline_keyboard": []}``, que es como se **quita** el teclado.
    """
    keyboard: list[list[dict]] = []
    for row in rows or []:
        buttons: list[dict] = []
        for button in row or []:
            if not isinstance(button, Mapping):
                continue
            clean = {str(key): value for key, value in button.items() if value is not None}
            if not clean.get("text"):
                continue
            if "callback_data" in clean:
                data = str(clean["callback_data"])
                if len(data.encode("utf-8")) > CALLBACK_MAX_BYTES:
                    raise ValueError(
                        f"callback_data supera {CALLBACK_MAX_BYTES} bytes: {data!r}"
                    )
                clean["callback_data"] = data
            buttons.append(clean)
        if buttons:
            keyboard.append(buttons)
    return {"inline_keyboard": keyboard}


def callback_data(rid: str, idx: int) -> str:
    """Codifica un callback: ``"tgc:<rid>:<idx>"`` (<= 64 bytes)."""
    rid_text = "" if rid is None else str(rid)
    if not rid_text or ":" in rid_text:
        raise ValueError(f"rid invalido para callback_data: {rid_text!r}")
    try:
        idx_text = str(int(idx))
    except (TypeError, ValueError):
        idx_text = str(idx)
    data = f"{CALLBACK_PREFIX}:{rid_text}:{idx_text}"
    if len(data.encode("utf-8")) > CALLBACK_MAX_BYTES:
        raise ValueError(
            f"callback_data supera {CALLBACK_MAX_BYTES} bytes: {data!r}"
        )
    return data


def parse_callback_data(data: str | None) -> tuple[str, int | None] | None:
    """Decodifica ``"tgc:<rid>:<idx>"``; ``None`` si no es nuestro formato."""
    if not data or not isinstance(data, str):
        return None
    parts = data.split(":")
    if len(parts) < 2 or parts[0] != CALLBACK_PREFIX:
        return None
    rid = parts[1]
    if not rid:
        return None
    if len(parts) < 3:
        return rid, None
    try:
        return rid, int(parts[2])
    except (TypeError, ValueError):
        return rid, None


def progress_bar(percent: float, width: int = 10) -> str:
    """Barra de progreso de ancho fijo: ``████░░░░░░`` (percent 0..100)."""
    width = max(1, int(width))
    try:
        value = float(percent)
    except (TypeError, ValueError):
        value = 0.0
    if value != value:
        value = 0.0
    value = min(100.0, max(0.0, value))
    filled = int(round(value * width / 100.0))
    return "█" * filled + "░" * (width - filled)


# ---------------------------------------------------------------------------
# Plantillas y notificaciones
# ---------------------------------------------------------------------------
ICONS: dict[str, str] = {
    "done": "✅",
    "error": "❌",
    "info": "ℹ️",
    "progress": "⏳",
    "start": "👋",
    "ask": "❓",
    "menu": "📋",
    "cancelled": "🚫",
    "conflict": "⚠️",
}

DEFAULT_TEMPLATES: dict[str, dict[str, str]] = {
    "es": {
        "done": "✅ {title}\n{body}\n{details}\n⏱️ Duración: {duration}",
        "error": "❌ {title}\n{body}\n{details}",
        "info": "ℹ️ {title}\n{body}\n{details}",
        "progress": "⏳ {title}\n{progress}\n{body}\n{details}",
        "start": "👋 {title}\n{body}\n{details}",
        "ask": "❓ {title}\n{body}\n{details}",
        "menu": "📋 {title}\n{body}\n{details}",
        "cancelled": "🚫 {title}\n{body}\n{details}",
        "conflict": "⚠️ {title}\n{body}\n{details}",
    },
    "en": {
        "done": "✅ {title}\n{body}\n{details}\n⏱️ Duration: {duration}",
        "error": "❌ {title}\n{body}\n{details}",
        "info": "ℹ️ {title}\n{body}\n{details}",
        "progress": "⏳ {title}\n{progress}\n{body}\n{details}",
        "start": "👋 {title}\n{body}\n{details}",
        "ask": "❓ {title}\n{body}\n{details}",
        "menu": "📋 {title}\n{body}\n{details}",
        "cancelled": "🚫 {title}\n{body}\n{details}",
        "conflict": "⚠️ {title}\n{body}\n{details}",
    },
}

_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_PLACEHOLDER_LINE_RE = re.compile(r"^\{([A-Za-z_][A-Za-z0-9_]*)\}$")


def _locale(settings: Settings | None) -> str:
    locale = ""
    if settings is not None:
        ui = getattr(settings, "ui", None)
        locale = str(getattr(ui, "locale", "") or "")
    if not locale:
        locale = os.environ.get("TGC_LOCALE", "") or ""
    return "en" if locale.strip().lower().startswith("en") else "es"


def _render_template(template_text: str, fields: Mapping[str, Any]) -> str:
    def replace(match: re.Match[str]) -> str:
        value = fields.get(match.group(1), "")
        return "" if value is None else str(value)

    return _PLACEHOLDER_RE.sub(replace, template_text)


def _drop_empty_placeholder_lines(template_text: str, fields: Mapping[str, Any]) -> str:
    """Quita las lineas que consisten solo en un placeholder vacio.

    Asi ``{body}`` o ``{details}`` desaparecen sin dejar un hueco en blanco,
    pero un cuerpo multilinea conserva sus propios saltos de linea.
    """
    lines: list[str] = []
    for line in template_text.split("\n"):
        match = _PLACEHOLDER_LINE_RE.match(line.strip())
        if match is not None:
            value = fields.get(match.group(1), "")
            if value is None or not str(value).strip():
                continue
        lines.append(line)
    return "\n".join(lines)


def template(settings: Settings | None, name: str, **fields: Any) -> str:
    """Renderiza una plantilla por nombre con los ``fields`` dados.

    Prioridad: ``settings.templates[name]`` > plantilla del idioma
    (``settings.ui.locale``) > plantilla ``es``. Los placeholders desconocidos
    se sustituyen por cadena vacia y las lineas cuyo placeholder queda vacio se
    eliminan (nunca lanza ``KeyError``).
    """
    locale = _locale(settings)
    key = str(name or "info").strip().lower()
    text: str | None = None
    override: Mapping[str, str] | None = None
    if settings is not None:
        templates = getattr(settings, "templates", None)
        if isinstance(templates, Mapping):
            override = templates
    if override is not None:
        raw = override.get(key)
        if isinstance(raw, str) and raw.strip():
            text = raw
    if text is None:
        text = DEFAULT_TEMPLATES.get(locale, {}).get(key)
    if text is None:
        text = DEFAULT_TEMPLATES["es"].get(key)
    if text is None:
        text = DEFAULT_TEMPLATES["es"]["info"]
    return _render_template(_drop_empty_placeholder_lines(text, fields), fields)


def _format_details(details: Mapping[str, Any] | str | None) -> str:
    if details is None:
        return ""
    if isinstance(details, str):
        return details.strip()
    if not isinstance(details, Mapping):
        return str(details)
    lines: list[str] = []
    for key, value in details.items():
        if value is None:
            continue
        if isinstance(value, (list, tuple, set)):
            value_text = ", ".join(str(item) for item in value)
        else:
            value_text = str(value)
        if not value_text.strip():
            continue
        lines.append(f"• {key}: {value_text}")
    return "\n".join(lines)


def _clean_block(text: str) -> str:
    lines = [line.rstrip() for line in str(text).split("\n")]
    collapsed: list[str] = []
    for line in lines:
        if not line.strip() and collapsed and not collapsed[-1].strip():
            continue
        collapsed.append(line)
    while collapsed and not collapsed[0].strip():
        collapsed.pop(0)
    while collapsed and not collapsed[-1].strip():
        collapsed.pop()
    return "\n".join(collapsed)


def notify_message(
    settings: Settings | None,
    kind: str,
    title: str,
    *,
    body: str | None = None,
    details: Mapping[str, Any] | str | None = None,
    duration: float | None = None,
) -> str:
    """Compone un mensaje de notificacion listo para enviar.

    Usa las plantillas de :data:`DEFAULT_TEMPLATES` (o el override de
    ``settings.templates``), pone el icono del ``kind`` (✅/❌/ℹ️/⏳...), convierte
    la duracion a texto humano y presenta ``details`` como lineas
    ``• clave: valor``. Devuelve texto plano (enviar con ``parse_mode=None``).
    """
    key = str(kind or "info").strip().lower()
    known = key in DEFAULT_TEMPLATES["es"] or key in DEFAULT_TEMPLATES["en"]
    if not known:
        known = bool(
            settings is not None
            and isinstance(getattr(settings, "templates", None), Mapping)
            and key in settings.templates
        )
    if not known:
        key = "info"
    body_text = "" if body is None else str(body).strip()
    details_text = _format_details(details)
    fields: dict[str, Any] = {
        "title": "" if title is None else str(title).strip(),
        "body": body_text,
        "details": details_text,
        "duration": human_duration(duration) if duration is not None else "",
        "time": time.strftime("%H:%M"),
    }
    rendered = template(settings, key, **fields)
    return _clean_block(rendered)


# ---------------------------------------------------------------------------
# Salida segura en consola (Windows cp1252)
# ---------------------------------------------------------------------------
def safe_write(stream: Any, text: str) -> None:
    """Escribe ``text`` en ``stream`` sin lanzar ``UnicodeEncodeError``.

    Si la codificacion del stream no soporta algun caracter se sustituye por
    ``?`` (via ``errors="replace"``). Se usa en toda la salida del CLI.
    """
    if stream is None:
        return
    data = "" if text is None else str(text)
    try:
        stream.write(data)
        return
    except UnicodeEncodeError:
        pass
    encoding = getattr(stream, "encoding", None) or "utf-8"
    try:
        fallback = data.encode(encoding, errors="replace").decode(encoding, errors="replace")
    except (LookupError, TypeError):
        fallback = data.encode("ascii", errors="replace").decode("ascii")
    try:
        stream.write(fallback)
    except UnicodeEncodeError:
        stream.write(fallback.encode("ascii", errors="replace").decode("ascii"))


def safe_print(text: str = "", *, end: str = "\n", file: Any = None) -> None:
    """``print`` que nunca falla por codificacion (consola cp1252)."""
    stream = file if file is not None else sys.stdout
    safe_write(stream, str(text) + end)
