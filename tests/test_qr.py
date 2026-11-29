"""Tests del encoder QR y verificación con un decodificador independiente.

El decodificador vive en ``tests/qr_decoder.py`` y no importa ``telegram_cli.qr``:
relee la matriz, comprueba la información de formato BCH y sus dos copias, la
información de versión, los síndromes Reed-Solomon y recupera el texto UTF-8.
"""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from telegram_cli import qr
from qr_decoder import (
    QRDecodeError,
    decode_ascii,
    decode_matrix,
    decode_png,
    function_map,
)

PAYLOADS = [
    "HOLA",
    "hola mundo",
    "canción ñandú",
    "🚀 Telegram ✅",
    "https://t.me/tgc_fake_bot?start=ABCD2345",
    "linea1\nlinea2",
    "",
    "x" * 100,
]


# ---------------------------------------------------------------------------
# Roundtrip básico con el decodificador independiente
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("text", PAYLOADS)
def test_encode_decode_roundtrip(text: str) -> None:
    code = qr.encode(text)
    decoded = decode_matrix(code.modules)
    assert decoded.text == text
    assert decoded.version == code.version
    assert decoded.ecl == code.ecl
    assert decoded.mask == code.mask
    assert decoded.size == code.size == code.version * 4 + 17


@pytest.mark.parametrize("ecl", ["L", "M", "Q", "H"])
def test_all_error_correction_levels(ecl: str) -> None:
    text = "https://t.me/tgc_fake_bot?start=ABCD2345"
    code = qr.encode(text, ecl=ecl)
    assert code.ecl == ecl
    decoded = decode_matrix(code.modules)
    assert decoded.text == text
    assert decoded.ecl == ecl


@pytest.mark.parametrize("mask", list(range(8)))
def test_all_masks(mask: int) -> None:
    code = qr.encode("mascara " + str(mask), mask=mask)
    assert code.mask == mask
    decoded = decode_matrix(code.modules)
    assert decoded.mask == mask
    assert decoded.text == f"mascara {mask}"


@pytest.mark.parametrize("version", list(range(1, 11)))
def test_explicit_versions(version: int) -> None:
    text = f"version={version}"
    code = qr.encode(text, version=version)
    assert code.version == version
    decoded = decode_matrix(code.modules)
    assert decoded.version == version
    assert decoded.text == text


def test_auto_version_grows_with_payload() -> None:
    small = qr.encode("a" * 10)
    large = qr.encode("a" * 200)
    assert small.version < large.version
    assert decode_matrix(small.modules).text == "a" * 10
    assert decode_matrix(large.modules).text == "a" * 200


# ---------------------------------------------------------------------------
# Capacidad y errores de la API
# ---------------------------------------------------------------------------
VERSION_ECL_SAMPLES = [
    (version, ecl) for version in (1, 5, 10) for ecl in ("L", "M", "Q", "H")
]


@pytest.mark.parametrize(("version", "ecl"), VERSION_ECL_SAMPLES)
def test_capacity_is_exact(version: int, ecl: str) -> None:
    capacity = qr.data_capacity_bytes(version, ecl)
    assert capacity > 0
    text = "a" * capacity
    code = qr.encode(text, version=version, ecl=ecl)
    assert decode_matrix(code.modules).text == text
    with pytest.raises(qr.QRError):
        qr.encode("a" * (capacity + 1), version=version, ecl=ecl)


def test_encode_invalid_arguments() -> None:
    with pytest.raises(qr.QRError):
        qr.encode("x", ecl="Z")
    with pytest.raises(qr.QRError):
        qr.encode("x", version=0)
    with pytest.raises(qr.QRError):
        qr.encode("x", version=11)
    with pytest.raises(qr.QRError):
        qr.encode("x", mask=8)
    with pytest.raises(qr.QRError):
        qr.encode("x", mask=-1)
    with pytest.raises(qr.QRError):
        qr.encode(b"no es str")  # type: ignore[arg-type]
    with pytest.raises(qr.QRError):
        qr.encode("x" * 5000, version=10, ecl="H")
    assert issubclass(qr.QRError, ValueError)


def test_version_too_small_raises() -> None:
    with pytest.raises(qr.QRError):
        qr.encode("a" * 100, version=1)


# ---------------------------------------------------------------------------
# Render ASCII (puro texto)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("border", [2, 4])
def test_ascii_render_roundtrip(border: int) -> None:
    text = "https://t.me/tgc_fake_bot?start=ABCD2345"
    code = qr.encode(text)
    rendered = qr.render_ascii(code, charset="ascii", border=border)
    lines = rendered.splitlines()
    expected_side = code.size + border * 2
    assert len(lines) == expected_side
    assert all(len(line) == expected_side * 2 for line in lines)
    assert set(rendered) <= set("# \n")
    decoded = decode_ascii(rendered, border=border)
    assert decoded.text == text
    assert decoded.version == code.version


def test_ascii_render_invert_roundtrip_fails_cleanly() -> None:
    code = qr.encode("invertido")
    rendered = qr.render_ascii(code, charset="ascii", border=2, invert=True)
    with pytest.raises(QRDecodeError):
        decode_ascii(rendered, border=2)


def test_unicode_render_shape_and_roundtrip() -> None:
    text = "unicode ñ 🚀"
    code = qr.encode(text)
    border = 2
    rendered = qr.render_ascii(code, charset="unicode", border=border)
    lines = rendered.splitlines()
    grid_side = code.size + border * 2
    assert len(lines) == math.ceil(grid_side / 2)
    assert all(len(line) == grid_side for line in lines)
    assert set("".join(lines)) <= set("▀▄█ ")

    # Reconstruye la matriz desde los medios bloques y decodifica.
    rows: list[list[bool]] = []
    for line in lines:
        top: list[bool] = []
        bottom: list[bool] = []
        for char in line:
            if char == "█":
                top.append(True)
                bottom.append(True)
            elif char == "▀":
                top.append(True)
                bottom.append(False)
            elif char == "▄":
                top.append(False)
                bottom.append(True)
            else:
                top.append(False)
                bottom.append(False)
        rows.append(top)
        rows.append(bottom)
    rows = rows[:grid_side]
    decoded = decode_matrix(rows, border=border)
    assert decoded.text == text


def test_render_ascii_invalid_arguments() -> None:
    code = qr.encode("x")
    with pytest.raises(qr.QRError):
        qr.render_ascii(code, charset="emoji")
    with pytest.raises(qr.QRError):
        qr.render_ascii(code, border=-1)
    with pytest.raises(qr.QRError):
        qr.render_ascii("no es QRCode")  # type: ignore[arg-type]


def test_pick_charset() -> None:
    class Cp1252Stream:
        encoding = "cp1252"

    class Utf8Stream:
        encoding = "utf-8"

    assert qr.pick_charset(Cp1252Stream()) == "ascii"
    assert qr.pick_charset(Utf8Stream()) == "unicode"
    assert qr.pick_charset() in {"ascii", "unicode"}
    assert isinstance(qr.has_pillow(), bool)


def test_render_ascii_auto_charset_uses_pick_charset(monkeypatch: pytest.MonkeyPatch) -> None:
    code = qr.encode("auto")
    monkeypatch.setattr(qr, "pick_charset", lambda stream=None: "ascii")
    rendered = qr.render_ascii(code, charset="auto", border=2)
    assert "##" in rendered
    decoded = decode_ascii(rendered, border=2)
    assert decoded.text == "auto"


# ---------------------------------------------------------------------------
# Render PNG (Pillow) y decodificación desde píxeles
# ---------------------------------------------------------------------------
@pytest.mark.skipif(not qr.has_pillow(), reason="Pillow no disponible")
@pytest.mark.parametrize(("scale", "border"), [(4, 4), (2, 4), (3, 2)])
def test_png_render_roundtrip(tmp_path: Path, scale: int, border: int) -> None:
    text = "https://t.me/tgc_fake_bot?start=ABCD2345"
    code = qr.encode(text)
    path = qr.render_png(code, tmp_path / "qr.png", scale=scale, border=border)
    assert path.is_file() and path.stat().st_size > 0
    decoded = decode_png(path, border=border)
    assert decoded.text == text
    assert decoded.version == code.version
    assert decoded.mask == code.mask


@pytest.mark.skipif(not qr.has_pillow(), reason="Pillow no disponible")
def test_png_large_version_roundtrip(tmp_path: Path) -> None:
    text = "https://t.me/tgc_fake_bot?start=" + "A" * 120
    code = qr.encode(text, ecl="M")
    assert code.version >= 7
    path = qr.render_png(code, tmp_path / "grande.png", scale=3, border=4)
    decoded = decode_png(path, border=4)
    assert decoded.text == text
    assert decoded.version == code.version


@pytest.mark.skipif(not qr.has_pillow(), reason="Pillow no disponible")
def test_render_png_invalid_arguments(tmp_path: Path) -> None:
    code = qr.encode("x")
    with pytest.raises(qr.QRError):
        qr.render_png(code, tmp_path / "q.png", scale=0)
    with pytest.raises(qr.QRError):
        qr.render_png(code, tmp_path / "q.png", border=-1)
    with pytest.raises(qr.QRError):
        qr.render_png("no qr", tmp_path / "q.png")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# El decodificador detecta matrices manipuladas (no es complaciente)
# ---------------------------------------------------------------------------
def _first_data_module(version: int) -> tuple[int, int]:
    function = function_map(version)
    for row in range(len(function)):
        for column in range(len(function)):
            if not function[row][column]:
                return row, column
    raise AssertionError("no hay módulos de datos")  # pragma: no cover


def test_decoder_detects_flipped_data_module() -> None:
    code = qr.encode("deteccion de errores", ecl="M")
    row, column = _first_data_module(code.version)
    tampered = [list(module_row) for module_row in code.modules]
    tampered[row][column] = not tampered[row][column]
    with pytest.raises(QRDecodeError):
        decode_matrix(tampered)


def test_decoder_detects_mismatched_format_copies() -> None:
    code = qr.encode("formato roto")
    row, column = 8, 0  # bit 14 de la primera copia del formato
    tampered = [list(module_row) for module_row in code.modules]
    tampered[row][column] = not tampered[row][column]
    with pytest.raises(QRDecodeError):
        decode_matrix(tampered)


def test_decoder_detects_corrupt_version_info() -> None:
    code = qr.encode("version info", version=7)
    row, column = code.size - 11, 0
    tampered = [list(module_row) for module_row in code.modules]
    tampered[row][column] = not tampered[row][column]
    with pytest.raises(QRDecodeError):
        decode_matrix(tampered)


def test_decoder_rejects_bad_shapes() -> None:
    with pytest.raises(QRDecodeError):
        decode_matrix([])
    with pytest.raises(QRDecodeError):
        decode_matrix([[False] * 10 for _ in range(10)])
    with pytest.raises(QRDecodeError):
        decode_matrix([[False] * 21 for _ in range(20)])
    code = qr.encode("x")
    with pytest.raises(QRDecodeError):
        decode_matrix(code.modules, border=100)


def test_decoder_does_not_trust_encoder_attributes() -> None:
    """Decodifica una matriz copiada y comprueba que ECL/máscara salen del formato."""
    text = "atributos"
    for ecl in ("L", "Q"):
        for mask in (0, 3, 5):
            code = qr.encode(text, ecl=ecl, mask=mask)
            copied = [[bool(value) for value in row] for row in code.modules]
            decoded = decode_matrix(copied)
            assert (decoded.ecl, decoded.mask) == (ecl, mask)
            assert decoded.text == text
