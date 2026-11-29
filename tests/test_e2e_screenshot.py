"""E2E de ``tgc screenshot`` y del sistema de variables ``$captures``.

La captura real depende del escritorio, así que se prueba con ``grab_region``
simulado. El envío con ``$captures`` sí usa la Bot API falsa de extremo a extremo.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

import pytest

from conftest import TgcContext
from telegram_cli import config, errors, screenshot
from telegram_cli.screenshot import Display


def _paths(tmp_path: Path) -> config.Paths:
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    return config.Paths(home)


def test_paths_exposes_captures_dir(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    assert paths.captures_dir == paths.root / "captures"
    paths.ensure()
    assert paths.captures_dir.is_dir()


def test_expand_variables(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    assert Path(config.expand_variables("$captures/a.png", paths)) == (
        paths.captures_dir / "a.png"
    )
    assert Path(config.expand_variables("${inbox}/b.txt", paths)) == (
        paths.inbox_dir / "b.txt"
    )
    assert config.expand_variables("$$captures/archivo.png", paths) == (
        "$captures/archivo.png"
    )
    assert config.resolve_user_path("$home/x", paths) == paths.root / "x"


def test_expand_variables_unknown_is_an_error(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    with pytest.raises(config.ConfigError, match="Variable desconocida"):
        config.expand_variables("$secret/archivo.png", paths)


def test_output_path_stays_inside_captures(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    assert screenshot.output_path(paths, "panel.png") == paths.captures_dir / "panel.png"
    assert screenshot.output_path(paths, "sub/panel.bmp") == (
        paths.captures_dir / "sub" / "panel.bmp"
    )
    assert screenshot.output_path(paths, "$captures/x.jpg") == (
        paths.captures_dir / "x.jpg"
    )
    with pytest.raises(errors.UsageError):
        screenshot.output_path(paths, "../fuera.png")
    with pytest.raises(errors.UsageError):
        screenshot.output_path(paths, "archivo.gif")


def test_parse_pair() -> None:
    assert screenshot.parse_pair("10,20", "offset") == (10, 20)
    with pytest.raises(errors.UsageError):
        screenshot.parse_pair("10", "size")
    with pytest.raises(errors.UsageError):
        screenshot.parse_pair("a,b", "size")


def test_png_and_bmp_encoding() -> None:
    rgb = bytes(range(12))  # 2x2
    png = screenshot.encode_png(2, 2, rgb)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    width, height = struct.unpack(">II", png[16:24])
    assert (width, height) == (2, 2)
    idat = png[41 : 41 + struct.unpack(">I", png[33:37])[0]]
    scanlines = zlib.decompress(idat)
    assert scanlines == b"\x00" + rgb[:6] + b"\x00" + rgb[6:]

    bmp = screenshot.encode_bmp(2, 2, bytes(range(16)))
    assert bmp[:2] == b"BM"


def test_capture_writes_under_captures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = _paths(tmp_path)
    seen: dict[str, tuple[int, int, int, int]] = {}

    def fake_grab(x: int, y: int, width: int, height: int) -> tuple[str, bytes]:
        seen["region"] = (x, y, width, height)
        # BGRA top-down de 2x2: rojo, verde / azul, blanco
        return "bgra", bytes(
            [
                0, 0, 255, 255, 0, 255, 0, 255,
                255, 0, 0, 255, 255, 255, 255, 255,
            ]
        )

    monkeypatch.setattr(screenshot, "grab_region", fake_grab)
    monkeypatch.setattr(
        screenshot,
        "list_displays",
        lambda: [Display(0, "DISPLAY1", 0, 0, 100, 100, True)],
    )

    payload = screenshot.capture(
        paths,
        display="0",
        offset=(5, 7),
        size=(2, 2),
        output="mini.png",
    )
    assert payload["ok"] is True
    assert payload["variable"] == "$captures/mini.png"
    assert payload["size"] == {"width": 2, "height": 2}
    assert seen["region"] == (5, 7, 2, 2)
    destination = paths.captures_dir / "mini.png"
    assert destination.is_file()
    data = destination.read_bytes()
    assert struct.unpack(">II", data[16:24]) == (2, 2)


def test_send_with_captures_variable(tgc: TgcContext, fake_bot, linked: TgcContext) -> None:
    captures = tgc.home / "captures"
    captures.mkdir(parents=True, exist_ok=True)
    (captures / "prueba.txt").write_text("adjunto desde $captures\n", encoding="utf-8")

    result = tgc.run("send", "ARCHIVO DESDE CAPTURES", "--file", "$captures/prueba.txt", "--json")
    assert result.code == 0, f"{result.stdout}\n{result.stderr}"
    payload = result.json()
    assert payload["ok"] is True and payload["message_ids"]
    assert fake_bot.sent_with(method="sendDocument")


def test_send_with_unknown_variable_exits_2(tgc: TgcContext, linked: TgcContext) -> None:
    result = tgc.run("send", "x", "--file", "$secrets/archivo.png", "--json")
    assert result.code == 2
    payload = result.json()
    assert payload["error"]["code"] == "usage"
    assert "Variable desconocida" in payload["error"]["message"]
