"""Capturas de pantalla y archivos bajo ``<home>/captures``.

Sin dependencias obligatorias:

* Windows: GDI (``user32``/``gdi32`` via ``ctypes``) para enumerar monitores y
  leer el region deseada; PNG y BMP se codifican con ``zlib``/``struct``.
* Otros SO: se usa ``Pillow.ImageGrab`` si esta instalado (opcional).

Las capturas se guardan siempre dentro de ``Paths.captures_dir`` y se pueden
referenciar desde otros comandos con la variable ``$captures``:

```bash
tgc screenshot --display 0 --offset 100,200 --size 800,600 --output panel.png
tgc send --file '$captures/panel.png' "Estado del panel"
```

Este modulo no hace I/O al importarse.
"""

from __future__ import annotations

import io
import os
import struct
import time
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import config, errors
from .protocol import EXIT_ERROR

__all__ = [
    "Display",
    "CaptureError",
    "parse_pair",
    "list_displays",
    "describe_displays",
    "capture",
    "encode_png",
    "encode_bmp",
    "output_path",
]

_SUPPORTED_EXTENSIONS = {".png", ".bmp", ".jpg", ".jpeg"}


class CaptureError(errors.TgcError):
    """Fallo al capturar, codificar o guardar una imagen."""

    default_exit_code = EXIT_ERROR


@dataclass(frozen=True)
class Display:
    """Un monitor (o el escritorio virtual) en coordenadas de pantalla."""

    index: int
    name: str
    left: int
    top: int
    width: int
    height: int
    primary: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "name": self.name,
            "left": self.left,
            "top": self.top,
            "width": self.width,
            "height": self.height,
            "primary": self.primary,
        }


def parse_pair(raw: str, flag: str) -> tuple[int, int]:
    """Parsea ``x,y`` para ``--offset``/``--size`` con error de uso claro."""
    text = str(raw).strip()
    if text.count(",") != 1:
        raise errors.UsageError(f"--{flag} espera 'x,y'; recibido {raw!r}.")
    first, second = (part.strip() for part in text.split(",", 1))
    try:
        return int(first), int(second)
    except ValueError as exc:
        raise errors.UsageError(f"--{flag} espera enteros 'x,y'; recibido {raw!r}.") from exc


# ---------------------------------------------------------------------------
# Monitores (Windows GDI; Pillow como alternativa opcional)
# ---------------------------------------------------------------------------
def _windows_displays() -> list[Display]:
    import ctypes
    from ctypes import wintypes

    class RECT(ctypes.Structure):
        _fields_ = [
            ("left", wintypes.LONG),
            ("top", wintypes.LONG),
            ("right", wintypes.LONG),
            ("bottom", wintypes.LONG),
        ]

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", RECT),
            ("rcWork", RECT),
            ("dwFlags", wintypes.DWORD),
            ("szDevice", wintypes.WCHAR * 32),
        ]

    user32 = ctypes.windll.user32
    callback_type = ctypes.WINFUNCTYPE(
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(RECT),
        ctypes.c_void_p,
    )
    found: list[Display] = []

    @callback_type
    def on_monitor(hmonitor, _hdc, _rect, _data):  # pragma: no cover - plataforma
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(info)
        if user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
            found.append(
                Display(
                    index=len(found),
                    name=str(info.szDevice),
                    left=int(info.rcMonitor.left),
                    top=int(info.rcMonitor.top),
                    width=int(info.rcMonitor.right - info.rcMonitor.left),
                    height=int(info.rcMonitor.bottom - info.rcMonitor.top),
                    primary=bool(info.dwFlags & 1),  # MONITORINFOF_PRIMARY
                )
            )
        return 1

    # Hay que conservar la referencia al callback mientras EnumDisplayMonitors
    # lo usa: el GC no puede recogerlo a mitad de la llamada.
    user32.EnumDisplayMonitors(None, None, on_monitor, 0)
    del on_monitor
    if not found:
        found.append(
            Display(
                index=0,
                name="primary",
                left=0,
                top=0,
                width=int(user32.GetSystemMetrics(0)),
                height=int(user32.GetSystemMetrics(1)),
                primary=True,
            )
        )
    return found


def _pillow_display() -> Display:
    try:
        from PIL import ImageGrab  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - dependencia opcional
        raise CaptureError(
            "Las capturas requieren Windows (GDI) o Pillow (`pip install pillow`) "
            "en otros sistemas."
        ) from exc
    size = ImageGrab.grab().size
    return Display(0, "primary", 0, 0, int(size[0]), int(size[1]), True)


def list_displays() -> list[Display]:
    """Devuelve los monitores disponibles (o uno sintetico con Pillow)."""
    if os.name == "nt":
        return _windows_displays()
    return [_pillow_display()]


def describe_displays(displays: list[Display] | None = None) -> dict[str, Any]:
    """Payload de ``tgc display list``: cuenta, monitores y escritorio virtual."""
    items = list(displays) if displays is not None else list_displays()
    if not items:
        raise CaptureError("No se detectaron monitores conectados.")
    primary_index: int | None = next(
        (item.index for item in items if item.primary), None
    )
    left = min(item.left for item in items)
    top = min(item.top for item in items)
    right = max(item.left + item.width for item in items)
    bottom = max(item.top + item.height for item in items)
    return {
        "ok": True,
        "count": len(items),
        "displays": [item.to_dict() for item in items],
        "primary_index": primary_index,
        "virtual": {
            "index": len(items),
            "name": "all",
            "left": left,
            "top": top,
            "width": right - left,
            "height": bottom - top,
            "primary": False,
        },
    }


def select_display(spec: str | None, displays: list[Display]) -> Display:
    """Selecciona ``primary`` (default), ``all``, indice o nombre de dispositivo."""
    raw = str(spec or "primary").strip()
    if raw.lower() in ("primary", "principal"):
        for display in displays:
            if display.primary:
                return display
        return displays[0]
    if raw.lower() in ("all", "todo", "todos", "virtual"):
        if not displays:
            raise CaptureError("No se detectaron monitores.")
        left = min(item.left for item in displays)
        top = min(item.top for item in displays)
        right = max(item.left + item.width for item in displays)
        bottom = max(item.top + item.height for item in displays)
        return Display(len(displays), "all", left, top, right - left, bottom - top, False)
    if raw.isdigit():
        index = int(raw)
        for display in displays:
            if display.index == index:
                return display
        raise errors.UsageError(
            f"No existe el monitor {index}. Monitores: "
            + ", ".join(f"{item.index}={item.name}" for item in displays)
        )
    for display in displays:
        if display.name.lower() == raw.lower():
            return display
    raise errors.UsageError(
        f"Monitor desconocido {raw!r}. Usa primary, all, un indice (0, 1...) o el nombre."
    )


# ---------------------------------------------------------------------------
# Codificadores de imagen (stdlib)
# ---------------------------------------------------------------------------
def _chunk(kind: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data))
        + kind
        + data
        + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    )


def encode_png(width: int, height: int, rgb: bytes) -> bytes:
    """Codifica RGB top-down a PNG (8-bit, sin filtro, solo zlib/struct)."""
    if width <= 0 or height <= 0 or len(rgb) != width * height * 3:
        raise CaptureError("Los datos RGB no coinciden con el tamano de la imagen.")
    stride = width * 3
    scanlines = bytearray()
    for row in range(height):
        scanlines.append(0)  # filter type 0 (None)
        scanlines.extend(rgb[row * stride : (row + 1) * stride])
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(bytes(scanlines), 6))
        + _chunk(b"IEND", b"")
    )


def encode_bmp(width: int, height: int, bgra: bytes) -> bytes:
    """Codifica BGRA top-down a BMP de 32 bits (filas bottom-up)."""
    if width <= 0 or height <= 0 or len(bgra) != width * height * 4:
        raise CaptureError("Los datos BGRA no coinciden con el tamano de la imagen.")
    image_size = width * height * 4
    file_header = struct.pack("<2sIHHI", b"BM", 14 + 40 + image_size, 0, 0, 54)
    info_header = struct.pack(
        "<IiiHHIIiiII", 40, width, height, 1, 32, 0, image_size, 0, 0, 0, 0
    )
    stride = width * 4
    rows = b"".join(
        bgra[row * stride : (row + 1) * stride] for row in range(height - 1, -1, -1)
    )
    return file_header + info_header + rows


def _encode_jpeg(width: int, height: int, rgb: bytes) -> bytes:
    try:
        from PIL import Image  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - dependencia opcional
        raise CaptureError(
            "Las capturas .jpg requieren Pillow (`pip install pillow`); "
            "usa .png o .bmp sin dependencias."
        ) from exc
    buffer = io.BytesIO()
    Image.frombytes("RGB", (width, height), rgb).save(buffer, format="JPEG", quality=85)
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Captura de la region
# ---------------------------------------------------------------------------
def _grab_windows(x: int, y: int, width: int, height: int) -> tuple[str, bytes]:
    import ctypes
    from ctypes import wintypes

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    class BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    screen = user32.GetDC(0)
    if not screen:
        raise CaptureError("No se pudo abrir el contexto de pantalla (GetDC).")
    memory = gdi32.CreateCompatibleDC(screen)
    bitmap = gdi32.CreateCompatibleBitmap(screen, width, height)
    if not memory or not bitmap:
        if memory:
            gdi32.DeleteDC(memory)
        user32.ReleaseDC(0, screen)
        raise CaptureError("No se pudo crear el bitmap compatible para la captura.")
    old_bitmap = gdi32.SelectObject(memory, bitmap)
    try:
        # SRCCOPY | CAPTUREBLT (0x00C00000 | 0x40000000): incluye ventanas
        # translucidas/capas cuando el sistema lo permite.
        if not gdi32.BitBlt(memory, 0, 0, width, height, screen, x, y, 0x40C00000):
            raise CaptureError("BitBlt fallo al capturar la region solicitada.")
        info = BITMAPINFO()
        info.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        info.bmiHeader.biWidth = width
        info.bmiHeader.biHeight = -height  # top-down
        info.bmiHeader.biPlanes = 1
        info.bmiHeader.biBitCount = 32
        info.bmiHeader.biCompression = 0  # BI_RGB
        info.bmiHeader.biSizeImage = width * height * 4
        buffer = (ctypes.c_ubyte * (width * height * 4))()
        read = gdi32.GetDIBits(
            memory, bitmap, 0, height, buffer, ctypes.byref(info), 0
        )
        if read != height:
            raise CaptureError("GetDIBits no pudo leer la imagen capturada.")
        return "bgra", bytes(buffer)
    finally:
        gdi32.SelectObject(memory, old_bitmap)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(memory)
        user32.ReleaseDC(0, screen)


def _grab_pillow(x: int, y: int, width: int, height: int) -> tuple[str, bytes]:
    try:
        from PIL import ImageGrab  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - dependencia opcional
        raise CaptureError(
            "Las capturas requieren Windows (GDI) o Pillow (`pip install pillow`)."
        ) from exc
    image = ImageGrab.grab(bbox=(x, y, x + width, y + height)).convert("RGB")
    return "rgb", image.tobytes()


def grab_region(x: int, y: int, width: int, height: int) -> tuple[str, bytes]:
    """Devuelve ``(formato, pixeles)`` con formato ``bgra`` o ``rgb`` top-down."""
    if width <= 0 or height <= 0:
        raise errors.UsageError("--size debe tener valores mayores que 0.")
    if os.name == "nt":
        return _grab_windows(x, y, width, height)
    return _grab_pillow(x, y, width, height)


def output_path(paths: config.Paths, output: str | None) -> Path:
    """Resuelve ``--output`` y garantiza que quede dentro de ``captures/``."""
    raw = str(output or time.strftime("capture-%Y%m%dT%H%M%S.png")).strip()
    if not raw:
        raw = "capture.png"
    expanded = config.expand_variables(raw, paths)
    candidate = Path(os.path.expanduser(expanded))
    base = Path(paths.captures_dir).resolve()
    if not candidate.is_absolute():
        candidate = base / candidate
    resolved = candidate.resolve()
    try:
        resolved.relative_to(base)
    except ValueError as exc:
        raise errors.UsageError(
            "--output debe quedar dentro de $captures (usa un nombre relativo)."
        ) from exc
    if not resolved.suffix:
        resolved = resolved.with_suffix(".png")
    if resolved.suffix.lower() not in _SUPPORTED_EXTENSIONS:
        supported = ", ".join(sorted(_SUPPORTED_EXTENSIONS))
        raise errors.UsageError(
            f"Extension {resolved.suffix} no soportada. Usa {supported}."
        )
    if resolved.name in (".", ".."):
        raise errors.UsageError("--output necesita un nombre de archivo.")
    return resolved


def capture(
    paths: config.Paths,
    *,
    display: str | None = None,
    offset: tuple[int, int] | None = None,
    size: tuple[int, int] | None = None,
    output: str | None = None,
) -> dict[str, Any]:
    """Captura una region, la guarda en ``captures/`` y devuelve el payload."""
    displays = list_displays()
    selected = select_display(display, displays)
    # Flags opcionales: display=primary, offset=(0,0) y size=resto del monitor.
    ox, oy = offset or (0, 0)
    if ox < 0 or oy < 0 or ox >= selected.width or oy >= selected.height:
        raise errors.UsageError(
            "--offset debe estar dentro del monitor seleccionado "
            f"({selected.width}x{selected.height})."
        )
    if size is None:
        width, height = selected.width - ox, selected.height - oy
    else:
        width, height = size
        if ox + width > selected.width or oy + height > selected.height:
            raise errors.UsageError(
                "--offset + --size excede el monitor seleccionado "
                f"({selected.width}x{selected.height})."
            )
    pixel_format, pixels = grab_region(
        selected.left + ox, selected.top + oy, width, height
    )
    if pixel_format == "bgra":
        bgra = pixels
        rgb = bytearray(width * height * 3)
        for row in range(height):
            source = bgra[row * width * 4 : (row + 1) * width * 4]
            start = row * width * 3
            end = start + width * 3
            rgb[start:end:3] = source[2::4]
            rgb[start + 1 : end : 3] = source[1::4]
            rgb[start + 2 : end : 3] = source[0::4]
        rgb = bytes(rgb)
    else:
        rgb = pixels
        bgra = bytearray(width * height * 4)
        bgra[0::4] = rgb[2::3]
        bgra[1::4] = rgb[1::3]
        bgra[2::4] = rgb[0::3]
        bgra[3::4] = b"\xff" * (width * height)
        bgra = bytes(bgra)

    destination = output_path(paths, output)
    suffix = destination.suffix.lower()
    if suffix == ".png":
        data = encode_png(width, height, rgb)
    elif suffix == ".bmp":
        data = encode_bmp(width, height, bgra)
    else:
        data = _encode_jpeg(width, height, rgb)
    config.atomic_write_bytes(destination, data, mode=0o600)

    try:
        relative = destination.relative_to(Path(paths.captures_dir).resolve())
    except ValueError:  # pragma: no cover - output_path ya lo garantiza
        relative = Path(destination.name)
    return {
        "ok": True,
        "path": str(destination),
        "file": f"captures/{relative.as_posix()}",
        "variable": f"$captures/{relative.as_posix()}",
        "display": selected.to_dict(),
        "offset": {"x": ox, "y": oy},
        "size": {"width": width, "height": height},
        "format": suffix.lstrip("."),
        "bytes": len(data),
        "captures_dir": str(paths.captures_dir),
    }
