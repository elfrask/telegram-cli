"""Unitarios de ``telegram_cli.formats`` (Markdown/HTML, split, plantillas)."""

from __future__ import annotations

import io
import re

import pytest

from telegram_cli import formats as f
from telegram_cli.protocol import MAX_CAPTION_LEN, MAX_MESSAGE_LEN, Settings


# ---------------------------------------------------------------------------
# escape_html
# ---------------------------------------------------------------------------
def test_escape_html() -> None:
    assert f.escape_html("a < b & c > d") == "a &lt; b &amp; c &gt; d"
    assert f.escape_html(None) == ""
    assert f.escape_html("sin nada") == "sin nada"
    # Las comillas no se escapan (no hay atributos en el texto del usuario).
    assert f.escape_html('dijo "hola"') == 'dijo "hola"'


# ---------------------------------------------------------------------------
# markdown_to_html
# ---------------------------------------------------------------------------
def test_markdown_inline() -> None:
    assert f.markdown_to_html("**negrita**") == "<b>negrita</b>"
    assert f.markdown_to_html("__negrita__") == "<b>negrita</b>"
    assert f.markdown_to_html("*cursiva*") == "<i>cursiva</i>"
    assert f.markdown_to_html("_cursiva_") == "<i>cursiva</i>"
    assert f.markdown_to_html("~~tachado~~") == "<s>tachado</s>"
    assert f.markdown_to_html("`code`") == "<code>code</code>"
    # Negrita y cursiva combinadas en secuencia (el anidamiento de marcas no
    # está soportado: el regex de negrita no admite '*' dentro).
    assert f.markdown_to_html("**negrita** y *cursiva*") == "<b>negrita</b> y <i>cursiva</i>"


def test_markdown_escapes_user_html() -> None:
    assert f.markdown_to_html("<script>alert(1)</script>") == (
        "&lt;script&gt;alert(1)&lt;/script&gt;"
    )
    assert f.markdown_to_html("a & b") == "a &amp; b"
    # El escape ocurre antes del formato: no se puede inyectar HTML con **.
    assert f.markdown_to_html("**<b>x</b>**") == "<b>&lt;b&gt;x&lt;/b&gt;</b>"


def test_markdown_links() -> None:
    assert f.markdown_to_html("[web](https://example.com)") == (
        '<a href="https://example.com">web</a>'
    )
    assert f.markdown_to_html("[mail](mailto:a@b.c)") == '<a href="mailto:a@b.c">mail</a>'
    # Esquemas no permitidos se dejan como texto literal.
    literal = f.markdown_to_html("[x](javascript:alert)")
    assert "javascript:alert" in literal
    assert "<a href" not in literal


def test_markdown_fenced_code() -> None:
    html = f.markdown_to_html("```python\nprint('hola')\n```")
    assert html == '<pre><code class="language-python">print(\'hola\')</code></pre>'
    plain_fence = f.markdown_to_html("```\nlinea\n```")
    assert plain_fence == "<pre><code>linea</code></pre>"
    # Bloque sin cerrar: se trata como texto (no se inventa el cierre).
    assert "<pre>" not in f.markdown_to_html("```\nsin cerrar")


def test_markdown_block_structure() -> None:
    assert f.markdown_to_html("# Título") == "<b>Título</b>"
    assert f.markdown_to_html("- uno") == "• uno"
    assert f.markdown_to_html("* dos") == "• dos"
    assert f.markdown_to_html("1. primero") == "1. primero"
    assert f.markdown_to_html("- [x] hecho") == "☑ hecho"
    assert f.markdown_to_html("- [ ] pendiente") == "☐ pendiente"
    assert f.markdown_to_html("> cita") == "▎ cita"
    assert f.markdown_to_html("---") == "──────────"
    assert f.markdown_to_html("linea1\nlinea2") == "linea1\nlinea2"
    assert f.markdown_to_html("") == ""
    assert f.markdown_to_html(None) == ""
    # CRLF se normaliza.
    assert f.markdown_to_html("a\r\nb") == "a\nb"


# ---------------------------------------------------------------------------
# markdown_to_plain
# ---------------------------------------------------------------------------
def test_markdown_to_plain() -> None:
    assert f.markdown_to_plain("**negrita** y *cursiva*") == "negrita y cursiva"
    assert f.markdown_to_plain("__b__ ~~s~~") == "b s"
    assert f.markdown_to_plain("`codigo`") == "codigo"
    assert f.markdown_to_plain("# Titulo") == "Titulo"
    assert f.markdown_to_plain("- item") == "• item"
    assert f.markdown_to_plain("[web](https://example.com)") == "web (https://example.com)"
    assert f.markdown_to_plain("[https://x.y](https://x.y)") == "https://x.y"
    assert f.markdown_to_plain("```py\nx = 1\n```") == "x = 1"
    assert f.markdown_to_plain("") == ""
    assert f.markdown_to_plain(None) == ""


# ---------------------------------------------------------------------------
# prepare_text
# ---------------------------------------------------------------------------
def test_prepare_text_modes() -> None:
    assert f.prepare_text("**b**") == ("<b>b</b>", "HTML")
    assert f.prepare_text("**b**", "html") == ("<b>b</b>", "HTML")
    assert f.prepare_text("**b**", "markdown") == ("<b>b</b>", "HTML")
    assert f.prepare_text("**b**", "md") == ("<b>b</b>", "HTML")
    assert f.prepare_text("**b**", "markdownv2") == ("**b**", "MarkdownV2")
    assert f.prepare_text("**b**", "plain") == ("b", None)
    assert f.prepare_text("**b**", "text") == ("b", None)
    assert f.prepare_text("**b**", "none") == ("b", None)
    assert f.prepare_text("**b**", None) == ("**b**", None)
    assert f.prepare_text("", "html") == ("", None)
    assert f.prepare_text(None) == ("", None)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# split_message
# ---------------------------------------------------------------------------
def test_split_message_short_and_empty() -> None:
    assert f.split_message("hola") == ["hola"]
    assert f.split_message("") == []
    assert f.split_message(None) == []  # type: ignore[arg-type]
    assert f.split_message("x" * MAX_MESSAGE_LEN) == ["x" * MAX_MESSAGE_LEN]


def test_split_message_respects_limit_and_paragraphs() -> None:
    paragraph = "palabra " * 100
    text = paragraph + "\n\n" + paragraph
    chunks = f.split_message(text, limit=200)
    assert len(chunks) > 1
    assert all(len(chunk) <= 200 for chunk in chunks)
    assert all(chunk.strip() == chunk.strip() for chunk in chunks)
    assert "".join(chunk.replace("\n", "") for chunk in chunks).replace(" ", "") == (
        text.replace("\n", "").replace(" ", "")
    )


def test_split_message_long_word_is_cut() -> None:
    chunks = f.split_message("a" * 500, limit=100)
    assert len(chunks) == 5
    assert all(len(chunk) <= 100 for chunk in chunks)
    assert "".join(chunks) == "a" * 500


def test_split_message_reopens_code_fences() -> None:
    code = "```python\n" + "\n".join(f"linea_{index} = {index}" for index in range(80)) + "\n```"
    chunks = f.split_message(code, limit=120)
    assert len(chunks) > 1
    assert all(len(chunk) <= 120 for chunk in chunks)
    for chunk in chunks:
        assert chunk.startswith("```python")
        assert chunk.rstrip().endswith("```")


def test_split_message_does_not_break_html_tags_or_entities() -> None:
    text = "<b>" + ("contenido " * 40) + "</b> &amp; " + ("mas " * 40)
    chunks = f.split_message(text, limit=80)
    assert len(chunks) > 1
    for chunk in chunks:
        # Ningún trozo puede terminar dentro de una etiqueta HTML.
        if "<" in chunk:
            assert chunk.rfind("<") < chunk.rfind(">")
        # Ni dentro de una entidad &...;
        if chunk.rfind("&") > chunk.rfind(";"):
            assert False, f"entidad partida en {chunk!r}"


# ---------------------------------------------------------------------------
# truncate / split_caption
# ---------------------------------------------------------------------------
def test_truncate() -> None:
    assert f.truncate("hola", 10) == "hola"
    assert f.truncate("hola mundo", 5) == "hola…"
    assert f.truncate("hola", 0) == ""
    assert f.truncate("hola", 1) == "…"
    assert f.truncate(None, 5) == ""
    assert f.truncate("abcdef", 3) == "ab…"


def test_split_caption() -> None:
    assert f.split_caption("corto") == "corto"
    assert f.split_caption(None) == ""
    long_caption = "x" * (MAX_CAPTION_LEN + 500)
    caption = f.split_caption(long_caption)
    assert len(caption) <= MAX_CAPTION_LEN
    assert caption.endswith("…")


# ---------------------------------------------------------------------------
# Tipos de archivo y magnitudes
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("foto.JPG", "photo"),
        ("foto.jpeg", "photo"),
        ("foto.png", "photo"),
        ("video.mp4", "video"),
        ("video.MOV", "video"),
        ("audio.mp3", "audio"),
        ("voz.oga", "voice"),
        ("anim.gif", "animation"),
        ("informe.pdf", "document"),
        ("sin_extension", "document"),
        ("raro.xyz", "document"),
    ],
)
def test_detect_media_kind(name: str, kind: str) -> None:
    assert f.detect_media_kind(name) == kind


def test_human_bytes() -> None:
    assert f.human_bytes(0) == "0 B"
    assert f.human_bytes(512) == "512 B"
    assert f.human_bytes(1024) == "1 KB"
    assert f.human_bytes(1536) == "1.5 KB"
    assert f.human_bytes(1024 * 1024) == "1 MB"
    assert f.human_bytes(-2048) == "-2 KB"
    assert f.human_bytes("no-numero") == "no-numero"  # tolerante


def test_human_duration() -> None:
    assert f.human_duration(0) == "0s"
    assert f.human_duration(8) == "8s"
    assert f.human_duration(42) == "42s"
    assert f.human_duration(83) == "1m 23s"
    assert f.human_duration(3600) == "1h"
    assert f.human_duration(3660) == "1h 1m"
    assert f.human_duration(90000) == "1d 1h"


# ---------------------------------------------------------------------------
# Nombres seguros
# ---------------------------------------------------------------------------
def test_safe_filename() -> None:
    assert f.safe_filename("C:\\Users\\ana\\informe final.pdf") == "informe final.pdf"
    assert f.safe_filename("../../etc/passwd") == "passwd"
    # Se queda con el último componente de la ruta y sanea lo prohibido.
    assert f.safe_filename('malo<>:"/\\|?*.txt') == "___.txt"
    assert f.safe_filename('malo<>:"|?*.txt') == "malo_______.txt"
    assert f.safe_filename("CON") == "_CON"
    assert f.safe_filename("nul.txt") == "_nul.txt"
    assert f.safe_filename("") == "file"
    assert f.safe_filename(None) == "file"
    assert f.safe_filename("...") == "file"
    long_name = "a" * 300 + ".pdf"
    safe = f.safe_filename(long_name)
    assert len(safe) <= 120 and safe.endswith(".pdf")


# ---------------------------------------------------------------------------
# Teclados y callbacks
# ---------------------------------------------------------------------------
def test_inline_keyboard() -> None:
    keyboard = f.inline_keyboard(
        [
            [{"text": "A", "callback_data": "tgc:r:0"}],
            [{"text": "B", "url": "https://x.y"}],
            [],  # fila vacía se descarta
            [{"text": ""}, {"sin": "texto"}],  # botones sin texto se descartan
        ]
    )
    assert keyboard == {
        "inline_keyboard": [
            [{"text": "A", "callback_data": "tgc:r:0"}],
            [{"text": "B", "url": "https://x.y"}],
        ]
    }
    assert f.inline_keyboard([]) == {"inline_keyboard": []}
    assert f.inline_keyboard(None) == {"inline_keyboard": []}


def test_inline_keyboard_removes_none_values_and_limits_callback() -> None:
    keyboard = f.inline_keyboard([[{"text": "A", "callback_data": "x", "url": None}]])
    assert keyboard["inline_keyboard"][0][0] == {"text": "A", "callback_data": "x"}
    with pytest.raises(ValueError):
        f.inline_keyboard([[{"text": "A", "callback_data": "x" * 100}]])


def test_callback_data_roundtrip() -> None:
    data = f.callback_data("abc123", 2)
    assert data == "tgc:abc123:2"
    assert f.parse_callback_data(data) == ("abc123", 2)
    assert f.parse_callback_data("tgc:abc123") == ("abc123", None)
    assert len(data.encode("utf-8")) <= 64

    assert f.parse_callback_data(None) is None
    assert f.parse_callback_data("") is None
    assert f.parse_callback_data("otro:rid:0") is None
    assert f.parse_callback_data("tgc::0") is None
    assert f.parse_callback_data("tgc:rid:no-numero") == ("rid", None)

    with pytest.raises(ValueError):
        f.callback_data("", 0)
    with pytest.raises(ValueError):
        f.callback_data("con:dos", 0)
    with pytest.raises(ValueError):
        f.callback_data("r" * 64, 0)


def test_progress_bar() -> None:
    def filled(bar: str) -> int:
        return bar.count("█")

    assert f.progress_bar(0) == "░" * 10
    assert f.progress_bar(100) == "█" * 10
    assert filled(f.progress_bar(50)) == 5
    assert filled(f.progress_bar(-10)) == 0
    assert filled(f.progress_bar(200)) == 10
    assert len(f.progress_bar(33, width=1)) == 1
    assert f.progress_bar("malo") == "░" * 10  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Plantillas y notificaciones
# ---------------------------------------------------------------------------
def test_template_defaults_and_override() -> None:
    settings = Settings()
    done = f.template(settings, "done", title="Build", duration="2s")
    assert "✅ Build" in done
    assert "Duración: 2s" in done

    settings.templates = {"done": "CUSTOM: {title}"}
    assert f.template(settings, "done", title="X") == "CUSTOM: X"
    # Plantilla vacía no pisa el default.
    settings.templates = {"done": "   "}
    assert "✅" in f.template(settings, "done", title="X")
    # Nombre desconocido degrada a "info", nunca lanza KeyError.
    assert f.template(settings, "inexistente", title="T").startswith("ℹ️ T")


def test_template_locale_en() -> None:
    settings = Settings()
    settings.ui.locale = "en"
    rendered = f.template(settings, "done", title="Build", duration="1m 2s")
    assert "Duration: 1m 2s" in rendered


def test_template_drops_empty_placeholder_lines() -> None:
    settings = Settings()
    rendered = f.template(settings, "done", title="Solo título")
    assert rendered.startswith("✅ Solo título")
    assert "{body}" not in rendered and "{details}" not in rendered


def test_notify_message_full() -> None:
    settings = Settings()
    message = f.notify_message(
        settings,
        "done",
        "Build terminado",
        body="Todo en verde",
        details={"repo": "tgc", "ramas": ["main", "dev"], "vacio": ""},
        duration=83,
    )
    assert message.startswith("✅ Build terminado")
    assert "Todo en verde" in message
    assert "• repo: tgc" in message
    assert "• ramas: main, dev" in message
    assert "vacio" not in message
    assert "⏱️ Duración: 1m 23s" in message
    assert "\n\n\n" not in message


def test_notify_message_kinds_and_locale() -> None:
    settings = Settings()
    assert f.notify_message(settings, "error", "Fallo").startswith("❌ Fallo")
    assert f.notify_message(settings, "info", "Dato").startswith("ℹ️ Dato")
    assert f.notify_message(settings, "desconocido", "X").startswith("ℹ️ X")
    settings.ui.locale = "en"
    assert "Duration: 8s" in f.notify_message(settings, "done", "T", duration=8)
    # Sin settings funciona igual.
    assert f.notify_message(None, "done", "T").startswith("✅ T")


def test_template_constants_exported() -> None:
    assert f.ICONS["done"] == "✅"
    assert "es" in f.DEFAULT_TEMPLATES and "en" in f.DEFAULT_TEMPLATES
    for kind in ("done", "error", "info", "progress", "start", "ask", "menu",
                 "cancelled", "conflict"):
        assert kind in f.DEFAULT_TEMPLATES["es"]
        assert kind in f.ICONS


# ---------------------------------------------------------------------------
# Salida segura en Windows (cp1252)
# ---------------------------------------------------------------------------
def test_safe_write_survives_ascii_console() -> None:
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding="ascii", errors="strict")
    f.safe_write(stream, "canción 😀 → ok")
    stream.flush()
    written = buffer.getvalue().decode("ascii")
    assert "ok" in written
    assert "canci" in written
    # No lanza y no deja el carácter unicode original.
    assert "😀" not in written


def test_safe_write_handles_none_and_plain_streams() -> None:
    stream = io.StringIO()
    f.safe_write(stream, "texto")
    f.safe_write(stream, None)  # type: ignore[arg-type]
    f.safe_write(None, "x")  # type: ignore[arg-type]
    assert stream.getvalue() == "texto"


def test_safe_print() -> None:
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding="ascii", errors="strict")
    f.safe_print("emoji 😀", file=stream)
    stream.write("\n")
    f.safe_print("fin", file=stream)
    stream.flush()
    text = buffer.getvalue().decode("ascii")
    assert "emoji" in text and "fin" in text


def test_no_unicode_encode_error_on_cp1252() -> None:
    """Reproduce la consola cp1252 de Windows: safe_write nunca debe fallar."""
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding="cp1252", errors="strict")
    text = "✅ ❌ ℹ️ ⏳ 🚫 ⚠️ ██ ░░ « Atrás ✖ Cancelar — 日本語"
    f.safe_write(stream, text)
    stream.flush()
    written = buffer.getvalue().decode("cp1252")
    assert "« Atrás" in written  # lo representable se conserva
