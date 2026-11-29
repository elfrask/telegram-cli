"""Codificador QR en Python puro (modo byte UTF-8, versiones 1-10).

Sin dependencias obligatorias: solo ``stdlib``. ``Pillow`` es opcional y solo se
usa para ``render_png``; el QR ASCII funciona siempre.

El codigo sigue ISO/IEC 18004:

* modo byte (``0100``) con los datos UTF-8 tal cual (sin ECI),
* correccion de errores Reed-Solomon sobre GF(256) (polinomio 0x11D),
* informacion de formato BCH(15,5) (generador 0x537, mascara 0x5412),
* informacion de version BCH(18,6) (generador 0x1F25),
* patrones finder/separador/timing/alignment, modulo oscuro y version,
* mascaras 0-7 y penalizacion ISO/IEC 18004 para elegir la mejor.

Notas de diseno:

* Se indexa siempre ``modules[fila][columna]``; ``True`` = modulo oscuro.
* ``render_ascii`` es la salida "siempre disponible": mitad de bloques Unicode
  (``▀▄█``) o ASCII puro con ``##``. En consolas cp1252 (Windows por defecto)
  ``pick_charset`` degrada automaticamente a ``ascii``.
* Nada de efectos colaterales al importar.
"""

from __future__ import annotations

import locale
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

__all__ = [
    "QRError",
    "QRCode",
    "encode",
    "render_ascii",
    "render_png",
    "pick_charset",
    "has_pillow",
    "MAX_VERSION",
]

# Versiones soportadas (1-10): suficiente para deep links y codigos de pairing.
MIN_VERSION = 1
MAX_VERSION = 10


class QRError(ValueError):
    """Error de codificacion/representacion del QR."""


# ---------------------------------------------------------------------------
# Tablas del estandar (valor por version, indice 0 sin uso)
# ---------------------------------------------------------------------------
_ECL_NAMES = ("L", "M", "Q", "H")

# Bits que van en la informacion de formato para cada nivel de correccion.
_ECL_FORMAT_BITS = {"L": 0b01, "M": 0b00, "Q": 0b11, "H": 0b10}

# Codewords de correccion de errores por bloque (tabla 9 del estandar).
_ECC_CODEWORDS_PER_BLOCK: dict[str, tuple[int, ...]] = {
    "L": (0, 7, 10, 15, 20, 26, 18, 20, 24, 30, 18),
    "M": (0, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26),
    "Q": (0, 13, 22, 18, 26, 18, 24, 18, 22, 20, 24),
    "H": (0, 17, 28, 22, 16, 22, 28, 26, 26, 24, 28),
}

# Numero de bloques RS por version y nivel (tabla 9 del estandar).
_NUM_ERROR_CORRECTION_BLOCKS: dict[str, tuple[int, ...]] = {
    "L": (0, 1, 1, 1, 1, 1, 2, 2, 2, 2, 4),
    "M": (0, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5),
    "Q": (0, 1, 1, 2, 2, 4, 4, 6, 6, 8, 8),
    "H": (0, 1, 1, 2, 4, 4, 4, 5, 6, 8, 8),
}

# Patrones de mascara 0-7: (fila, columna) -> bool "aplicar XOR".
_MASKS: tuple[Any, ...] = (
    lambda r, c: (r + c) % 2 == 0,
    lambda r, c: r % 2 == 0,
    lambda r, c: c % 3 == 0,
    lambda r, c: (r + c) % 3 == 0,
    lambda r, c: (r // 2 + c // 3) % 2 == 0,
    lambda r, c: (r * c) % 2 + (r * c) % 3 == 0,
    lambda r, c: ((r * c) % 2 + (r * c) % 3) % 2 == 0,
    lambda r, c: ((r + c) % 2 + (r * c) % 3) % 2 == 0,
)

# Padding de la secuencia de datos (modo byte).
_PAD_BYTES = (0xEC, 0x11)


# ---------------------------------------------------------------------------
# Modelo publico
# ---------------------------------------------------------------------------
@dataclass
class QRCode:
    """Matriz QR ya codificada (modulos mascara aplicada)."""

    text: str
    version: int
    ecl: str
    mask: int
    size: int
    modules: list[list[bool]]


# ---------------------------------------------------------------------------
# Aritmetica GF(256) y Reed-Solomon
# ---------------------------------------------------------------------------
def _build_gf_tables() -> tuple[list[int], list[int]]:
    exp = [0] * 512
    log = [0] * 256
    value = 1
    for i in range(255):
        exp[i] = value
        log[value] = i
        value <<= 1
        if value & 0x100:
            value ^= 0x11D  # x^8 + x^4 + x^3 + x^2 + 1
    for i in range(255, 512):
        exp[i] = exp[i - 255]
    return exp, log


_GF_EXP, _GF_LOG = _build_gf_tables()


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_divisor(degree: int) -> list[int]:
    """Coeficientes (mayor grado primero) del polinomio generador RS."""
    result = [1]
    root = 1
    for _ in range(degree):
        # multiplicar por (x + root)
        nxt = [0] * (len(result) + 1)
        for index, coef in enumerate(result):
            nxt[index] ^= coef
            nxt[index + 1] ^= _gf_mul(coef, root)
        result = nxt
        root = _GF_EXP[_GF_LOG[root] + 1] if root else 1
    return result


def _rs_remainder(data: bytes | bytearray, divisor: Sequence[int]) -> bytes:
    """Resto de ``data * x^n`` dividido por el generador (los ``n`` ECC)."""
    degree = len(divisor) - 1
    remainder = list(data) + [0] * degree
    for index in range(len(data)):
        coef = remainder[index]
        if coef:
            for offset in range(1, degree + 1):
                remainder[index + offset] ^= _gf_mul(divisor[offset], coef)
    return bytes(remainder[len(data):])


# ---------------------------------------------------------------------------
# Capacidad y estructura de bloques
# ---------------------------------------------------------------------------
def _raw_data_modules(version: int) -> int:
    """Modulos de datos (sin contar funcion) para una version."""
    result = (16 * version + 128) * version + 64
    if version >= 2:
        num_align = version // 7 + 2
        result -= (25 * num_align - 10) * num_align - 55
        if version >= 7:
            result -= 36
    return result


def _total_codewords(version: int) -> int:
    return _raw_data_modules(version) // 8


def _ecc_per_block(version: int, ecl: str) -> int:
    return _ECC_CODEWORDS_PER_BLOCK[ecl][version]


def _num_blocks(version: int, ecl: str) -> int:
    return _NUM_ERROR_CORRECTION_BLOCKS[ecl][version]


def _data_codewords(version: int, ecl: str) -> int:
    return _total_codewords(version) - _ecc_per_block(version, ecl) * _num_blocks(version, ecl)


def _count_bits(version: int) -> int:
    """Bits del indicador de longitud en modo byte (8 hasta v9, 16 desde v10)."""
    return 8 if version <= 9 else 16


def _capacity_bits(version: int, ecl: str) -> int:
    return _data_codewords(version, ecl) * 8


def data_capacity_bytes(version: int, ecl: str) -> int:
    """Bytes maximos en modo byte para version/nivel (util para tests y CLI)."""
    ecl = _normalize_ecl(ecl)
    _check_version(version)
    overhead = 4 + _count_bits(version)
    return max(0, (_capacity_bits(version, ecl) - overhead) // 8)


def _block_layout(version: int, ecl: str) -> list[int]:
    """Longitud de datos (codewords) de cada bloque RS, en orden."""
    total = _total_codewords(version)
    blocks = _num_blocks(version, ecl)
    ecc = _ecc_per_block(version, ecl)
    short_len = total // blocks
    num_short = blocks - (total % blocks)
    short_data = short_len - ecc
    return [short_data] * num_short + [short_data + 1] * (blocks - num_short)


def _interleave_codewords(data: bytes, version: int, ecl: str) -> bytes:
    """Reparte los datos en bloques, calcula ECC y entrelaza todo."""
    layout = _block_layout(version, ecl)
    if len(data) != sum(layout):  # pragma: no cover - error interno
        raise QRError("capacidad de datos incoherente con la version")
    ecc_len = _ecc_per_block(version, ecl)
    divisor = _rs_divisor(ecc_len)
    blocks: list[bytes] = []
    eccs: list[bytes] = []
    position = 0
    for length in layout:
        block = data[position:position + length]
        position += length
        blocks.append(block)
        eccs.append(_rs_remainder(block, divisor))

    result = bytearray()
    for index in range(max(layout)):
        for block in blocks:
            if index < len(block):
                result.append(block[index])
    for index in range(ecc_len):
        for ecc in eccs:
            result.append(ecc[index])
    return bytes(result)


# ---------------------------------------------------------------------------
# Buffer de bits
# ---------------------------------------------------------------------------
class _BitBuffer:
    def __init__(self) -> None:
        self.bits: list[int] = []

    def __len__(self) -> int:
        return len(self.bits)

    def append(self, value: int, length: int) -> None:
        if length < 0 or value < 0 or value >> length:
            raise QRError(f"valor {value} no cabe en {length} bits")
        for shift in range(length - 1, -1, -1):
            self.bits.append((value >> shift) & 1)

    def extend_bytes(self, data: bytes) -> None:
        for byte in data:
            self.append(byte, 8)

    def to_bytes(self) -> bytes:
        if len(self.bits) % 8:  # pragma: no cover - siempre se rellena antes
            raise QRError("buffer de bits no alineado")
        out = bytearray()
        for index in range(0, len(self.bits), 8):
            value = 0
            for bit in self.bits[index:index + 8]:
                value = (value << 1) | bit
            out.append(value)
        return bytes(out)


# ---------------------------------------------------------------------------
# Construccion de la matriz
# ---------------------------------------------------------------------------
def _alignment_positions(version: int) -> tuple[int, ...]:
    if version == 1:
        return ()
    count = version // 7 + 2
    if version == 32:  # no cubierto por versiones 1-10, se deja por completitud
        step = 26
    else:
        step = (version * 4 + count * 2 + 1) // (count * 2 - 2) * 2
    positions = [6]
    position = version * 4 + 10
    for _ in range(count - 1):
        positions.append(position)
        position -= step
    return tuple(sorted(positions))


class _Matrix:
    """Matriz en construccion con seguimiento de modulos de funcion."""

    def __init__(self, version: int, ecl: str) -> None:
        self.version = version
        self.ecl = ecl
        self.size = version * 4 + 17
        self.modules = [[False] * self.size for _ in range(self.size)]
        self.is_function = [[False] * self.size for _ in range(self.size)]
        self._draw_function_patterns()

    def _set(self, row: int, column: int, dark: bool, *, function: bool = True) -> None:
        if not (0 <= row < self.size and 0 <= column < self.size):
            raise QRError("modulo fuera de la matriz")
        self.modules[row][column] = bool(dark)
        if function:
            self.is_function[row][column] = True

    def _draw_finder(self, center_row: int, center_column: int) -> None:
        for delta_row in range(-4, 5):
            for delta_col in range(-4, 5):
                row = center_row + delta_row
                column = center_column + delta_col
                if 0 <= row < self.size and 0 <= column < self.size:
                    distance = max(abs(delta_row), abs(delta_col))
                    self._set(row, column, distance not in (2, 4))

    def _draw_alignment(self, center_row: int, center_column: int) -> None:
        for delta_row in range(-2, 3):
            for delta_col in range(-2, 3):
                distance = max(abs(delta_row), abs(delta_col))
                self._set(center_row + delta_row, center_column + delta_col, distance != 1)

    def _draw_function_patterns(self) -> None:
        size = self.size
        # timing patterns
        for index in range(size):
            self._set(6, index, index % 2 == 0)
            self._set(index, 6, index % 2 == 0)
        # finders + separadores
        self._draw_finder(3, 3)
        self._draw_finder(3, size - 4)
        self._draw_finder(size - 4, 3)
        # alignment patterns (excepto los que pisan finders)
        positions = _alignment_positions(self.version)
        corners = {(6, 6), (6, size - 7), (size - 7, 6)}
        for row in positions:
            for column in positions:
                if (row, column) in corners:
                    continue
                self._draw_alignment(row, column)
        # reserva de modulo oscuro + formato (se redibuja con la mascara final)
        self._set(size - 8, 8, True)
        self.draw_format_bits(0)
        if self.version >= 7:
            self._draw_version()

    def draw_format_bits(self, mask: int) -> None:
        data = (_ECL_FORMAT_BITS[self.ecl] << 3) | mask
        remainder = data
        for _ in range(10):
            remainder = (remainder << 1) ^ ((remainder >> 9) * 0x537)
        bits = ((data << 10) | remainder) ^ 0x5412
        size = self.size

        def bit(index: int) -> bool:
            return bool((bits >> index) & 1)

        # copia 1: columna 8 arriba + fila 8 a la izquierda
        for index in range(6):
            self._set(index, 8, bit(index))
        self._set(7, 8, bit(6))
        self._set(8, 8, bit(7))
        self._set(8, 7, bit(8))
        for index in range(9, 15):
            self._set(8, 14 - index, bit(index))
        # copia 2: fila 8 a la derecha + columna 8 abajo
        for index in range(8):
            self._set(8, size - 1 - index, bit(index))
        for index in range(8, 15):
            self._set(size - 15 + index, 8, bit(index))

    def _draw_version(self) -> None:
        bits = self.version
        for _ in range(12):
            bits = (bits << 1) ^ ((bits >> 11) * 0x1F25)
        bits = (self.version << 12) | bits
        for index in range(18):
            dark = bool((bits >> index) & 1)
            a = self.size - 11 + (index % 3)
            b = index // 3
            self._set(a, b, dark)  # bloque inferior izquierdo
            self._set(b, a, dark)  # bloque superior derecho

    def draw_codewords(self, codewords: bytes) -> None:
        total_bits = len(codewords) * 8
        index = 0
        right = self.size - 1
        while right >= 1:
            if right == 6:  # la columna 6 es timing
                right = 5
            for vertical in range(self.size):
                for offset in range(2):
                    column = right - offset
                    upward = ((right + 1) & 2) == 0
                    row = (self.size - 1 - vertical) if upward else vertical
                    if not self.is_function[row][column] and index < total_bits:
                        byte = codewords[index >> 3]
                        self.modules[row][column] = bool((byte >> (7 - (index & 7))) & 1)
                        index += 1
            right -= 2
        if index != total_bits:  # pragma: no cover - error interno
            raise QRError("no caben todos los codewords en la matriz")

    def clone(self) -> "_Matrix":
        other = _Matrix.__new__(_Matrix)
        other.version = self.version
        other.ecl = self.ecl
        other.size = self.size
        other.modules = [row[:] for row in self.modules]
        other.is_function = [row[:] for row in self.is_function]
        return other

    def apply_mask(self, mask: int) -> None:
        predicate = _MASKS[mask]
        for row in range(self.size):
            for column in range(self.size):
                if not self.is_function[row][column] and predicate(row, column):
                    self.modules[row][column] = not self.modules[row][column]

    def penalty(self) -> int:
        return _penalty(self.modules, self.size)


def _penalty(modules: list[list[bool]], size: int) -> int:
    """Penalizacion ISO/IEC 18004 (reglas N1-N4)."""
    score = 0
    # N1: rachas de 5+ modulos iguales en fila/columna.
    for line_index in range(size):
        row = [modules[line_index][column] for column in range(size)]
        column = [modules[row_index][line_index] for row_index in range(size)]
        for line in (row, column):
            run_color = line[0]
            run_length = 1
            for value in line[1:]:
                if value == run_color:
                    run_length += 1
                else:
                    if run_length >= 5:
                        score += 3 + (run_length - 5)
                    run_color = value
                    run_length = 1
            if run_length >= 5:
                score += 3 + (run_length - 5)
    # N2: bloques 2x2 del mismo color.
    for row in range(size - 1):
        for column in range(size - 1):
            value = modules[row][column]
            if (
                modules[row][column + 1] == value
                and modules[row + 1][column] == value
                and modules[row + 1][column + 1] == value
            ):
                score += 3
    # N3: patron 1:1:3:1:1 con 4 modulos claros a un lado (como escaneo de 11).
    pattern_a = "10111010000"
    pattern_b = "00001011101"
    for row in range(size):
        line = "".join("1" if modules[row][column] else "0" for column in range(size))
        score += 40 * (line.count(pattern_a) + line.count(pattern_b))
    for column in range(size):
        line = "".join("1" if modules[row][column] else "0" for row in range(size))
        score += 40 * (line.count(pattern_a) + line.count(pattern_b))
    # N4: proporcion de modulos oscuros (50% +- 5%).
    dark = sum(1 for row in modules for value in row if value)
    total = size * size
    deviation = abs(dark * 100.0 / total - 50.0)
    score += int(deviation // 5) * 10
    return score


# ---------------------------------------------------------------------------
# API publica
# ---------------------------------------------------------------------------
def _normalize_ecl(ecl: str) -> str:
    value = str(ecl).strip().upper()
    if value not in _ECL_FORMAT_BITS:
        raise QRError(f"nivel de correccion invalido: {ecl!r} (usa L, M, Q o H)")
    return value


def _check_version(version: int) -> int:
    try:
        value = int(version)
    except (TypeError, ValueError):
        raise QRError(f"version invalida: {version!r}") from None
    if not MIN_VERSION <= value <= MAX_VERSION:
        raise QRError(
            f"version {value} fuera de rango (soportadas {MIN_VERSION}-{MAX_VERSION})"
        )
    return value


def _choose_version(num_bytes: int, ecl: str, version: int | None) -> int:
    if version is not None:
        candidate = _check_version(version)
        needed = 4 + _count_bits(candidate) + 8 * num_bytes
        if needed > _capacity_bits(candidate, ecl):
            raise QRError(
                f"el texto no cabe en la version {candidate} con ECC {ecl} "
                f"({num_bytes} bytes, max {data_capacity_bytes(candidate, ecl)})"
            )
        return candidate
    for candidate in range(MIN_VERSION, MAX_VERSION + 1):
        needed = 4 + _count_bits(candidate) + 8 * num_bytes
        if needed <= _capacity_bits(candidate, ecl):
            return candidate
    raise QRError(
        f"texto demasiado largo para QR v{MAX_VERSION} con ECC {ecl} "
        f"({num_bytes} bytes, max {data_capacity_bytes(MAX_VERSION, ecl)})"
    )


def encode(
    text: str,
    *,
    ecl: str = "M",
    version: int | None = None,
    mask: int | None = None,
) -> QRCode:
    """Codifica ``text`` en un QR (modo byte UTF-8).

    Args:
        text: contenido a codificar (se guarda en UTF-8).
        ecl: nivel de correccion ``L``/``M``/``Q``/``H``.
        version: version 1-10; ``None`` elige la menor que quepa.
        mask: mascara 0-7; ``None`` elige la de menor penalizacion ISO.

    Raises:
        QRError: nivel/version/mascara invalidos o texto que no cabe.
    """
    if not isinstance(text, str):
        raise QRError("el texto del QR debe ser str")
    ecl = _normalize_ecl(ecl)
    if mask is not None:
        try:
            mask = int(mask)
        except (TypeError, ValueError):
            raise QRError(f"mascara invalida: {mask!r}") from None
        if not 0 <= mask <= 7:
            raise QRError(f"mascara {mask} fuera de rango (0-7)")
    data = text.encode("utf-8")
    chosen_version = _choose_version(len(data), ecl, version)
    capacity = _capacity_bits(chosen_version, ecl)

    buffer = _BitBuffer()
    buffer.append(0b0100, 4)  # modo byte
    buffer.append(len(data), _count_bits(chosen_version))
    buffer.extend_bytes(data)
    remaining = capacity - len(buffer)
    if remaining < 0:  # pragma: no cover - garantizado por _choose_version
        raise QRError("el texto no cabe en la version elegida")
    buffer.append(0, min(4, remaining))
    if len(buffer) % 8:
        buffer.append(0, 8 - (len(buffer) % 8))
    raw = bytearray(buffer.to_bytes())
    pad_index = 0
    while len(raw) * 8 < capacity:
        raw.append(_PAD_BYTES[pad_index % 2])
        pad_index += 1
    if len(raw) != _data_codewords(chosen_version, ecl):  # pragma: no cover
        raise QRError("relleno de datos incoherente")

    codewords = _interleave_codewords(bytes(raw), chosen_version, ecl)
    base = _Matrix(chosen_version, ecl)
    base.draw_codewords(codewords)

    if mask is not None:
        chosen_mask = mask
        final = base.clone()
        final.apply_mask(chosen_mask)
        final.draw_format_bits(chosen_mask)
    else:
        best: _Matrix | None = None
        best_mask = 0
        best_score: int | None = None
        for candidate in range(8):
            trial = base.clone()
            trial.apply_mask(candidate)
            trial.draw_format_bits(candidate)
            score = trial.penalty()
            if best_score is None or score < best_score:
                best, best_mask, best_score = trial, candidate, score
        assert best is not None
        final, chosen_mask = best, best_mask

    return QRCode(
        text=text,
        version=chosen_version,
        ecl=ecl,
        mask=chosen_mask,
        size=final.size,
        modules=final.modules,
    )


# ---------------------------------------------------------------------------
# Representacion en terminal / PNG
# ---------------------------------------------------------------------------
def pick_charset(stream: Any | None = None) -> str:
    """Devuelve ``"unicode"`` o ``"ascii"`` segun lo que pueda pintar el stream."""
    target = stream if stream is not None else sys.stdout
    encoding = getattr(target, "encoding", None) or locale.getpreferredencoding(False)
    if not encoding:
        return "ascii"
    try:
        "▀▄█".encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return "ascii"
    return "unicode"


def _framed_modules(qr: QRCode, border: int, invert: bool) -> list[list[bool]]:
    if border < 0:
        raise QRError("el borde no puede ser negativo")
    side = qr.size + border * 2
    grid = [[False] * side for _ in range(side)]
    for row in range(qr.size):
        for column in range(qr.size):
            grid[row + border][column + border] = qr.modules[row][column]
    if invert:
        grid = [[not value for value in row] for row in grid]
    return grid


def render_ascii(
    qr: QRCode,
    *,
    charset: str = "auto",
    border: int = 2,
    invert: bool = False,
) -> str:
    """Pinta el QR como texto.

    ``charset="unicode"`` usa medios bloques (``▀▄█``) con 1 modulo por columna y
    2 filas por linea; ``charset="ascii"`` usa ``##``/``  `` (2 columnas por
    modulo). ``"auto"`` delega en :func:`pick_charset`.
    """
    if not isinstance(qr, QRCode):
        raise QRError("render_ascii espera un QRCode")
    mode = str(charset or "auto").strip().lower()
    if mode == "auto":
        mode = pick_charset()
    if mode not in ("unicode", "ascii"):
        raise QRError(f"charset invalido: {charset!r} (unicode, ascii o auto)")
    grid = _framed_modules(qr, border, invert)

    if mode == "ascii":
        lines = []
        for row in grid:
            lines.append("".join("##" if value else "  " for value in row))
        return "\n".join(lines) + "\n"

    # Unicode: dos filas por linea con medios bloques.
    if len(grid) % 2:
        grid = grid + [[False] * len(grid)]
    lines = []
    for row_index in range(0, len(grid), 2):
        top = grid[row_index]
        bottom = grid[row_index + 1]
        chars = []
        for column in range(len(top)):
            up, down = top[column], bottom[column]
            if up and down:
                chars.append("█")
            elif up:
                chars.append("▀")
            elif down:
                chars.append("▄")
            else:
                chars.append(" ")
        lines.append("".join(chars))
    return "\n".join(lines) + "\n"


def has_pillow() -> bool:
    """Indica si Pillow esta disponible para ``render_png``."""
    try:  # pragma: no cover - depende del entorno
        from PIL import Image  # noqa: F401
    except Exception:
        return False
    return True


def render_png(
    qr: QRCode,
    path: Path | str,
    *,
    scale: int = 8,
    border: int = 4,
) -> Path:
    """Guarda el QR como PNG (requiere Pillow)."""
    if not isinstance(qr, QRCode):
        raise QRError("render_png espera un QRCode")
    if scale < 1:
        raise QRError("scale debe ser >= 1")
    if border < 0:
        raise QRError("el borde no puede ser negativo")
    try:
        from PIL import Image
    except Exception as exc:  # pragma: no cover - depende del entorno
        raise QRError(
            "Pillow no esta instalado: no se puede generar el QR PNG. "
            "El QR ASCII del terminal siempre funciona (usa --no-qr o charset=ascii)."
        ) from exc
    grid = _framed_modules(qr, border, False)
    side = len(grid)
    image = Image.new("L", (side * scale, side * scale), 255)
    pixels = image.load()
    for row in range(side):
        for column in range(side):
            if grid[row][column]:
                x0 = column * scale
                y0 = row * scale
                for y in range(y0, y0 + scale):
                    for x in range(x0, x0 + scale):
                        pixels[x, y] = 0
    destination = Path(path)
    if destination.parent and not destination.parent.exists():
        destination.parent.mkdir(parents=True, exist_ok=True)
    image.save(destination, format="PNG")
    return destination
