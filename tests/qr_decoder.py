"""Decodificador QR **independiente**, escrito solo para verificar el encoder.

No importa ``telegram_cli.qr`` ni reutiliza sus tablas o su aritmética: vuelve a
implementar desde el estándar ISO/IEC 18004 lo necesario para comprobar que la
matriz que produce el producto es un QR real y legible:

* información de formato BCH(15,5) en sus **dos** copias (generador ``0x537``,
  máscara ``0x5412``): verifica nivel de corrección y máscara;
* información de versión BCH(18,6) en sus dos copias para v >= 7 (``0x1F25``);
* mapas de función (finder/separador/timing/alignment/format/version);
* lectura de codewords en zigzag, desentrelazado por bloques y comprobación de
  los síndromes Reed-Solomon (GF(256), polinomio primitivo ``0x11D``);
* interpretación de segmentos en modo byte UTF-8.

Uso en tests::

    decoded = decode_matrix(qr.modules)
    assert decoded.text == texto
    assert decoded.mask == qr.mask and decoded.ecl == qr.ecl

    decoded = decode_ascii(render_ascii(qr, charset="ascii", border=2))
    decoded = decode_png(ruta_png, border=4)
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

__all__ = [
    "QRDecodeError",
    "DecodedQR",
    "decode_matrix",
    "decode_ascii",
    "decode_png",
    "matrix_from_ascii",
    "function_map",
]


class QRDecodeError(ValueError):
    """La matriz no es un QR válido o no se puede decodificar."""


@dataclass
class DecodedQR:
    text: str
    version: int
    ecl: str
    mask: int
    size: int


# ---------------------------------------------------------------------------
# Tablas del estándar (independientes del encoder)
# ---------------------------------------------------------------------------
# Codewords totales por versión (1-10).
_TOTAL_CODEWORDS: tuple[int, ...] = (0, 26, 44, 70, 100, 134, 172, 196, 242, 292, 346)

# Codewords de corrección por bloque, tabla 9 del estándar.
_ECC_PER_BLOCK: dict[str, tuple[int, ...]] = {
    "L": (0, 7, 10, 15, 20, 26, 18, 20, 24, 30, 18),
    "M": (0, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26),
    "Q": (0, 13, 22, 18, 26, 18, 24, 18, 22, 20, 24),
    "H": (0, 17, 28, 22, 16, 22, 28, 26, 26, 24, 28),
}

# Número de bloques RS, tabla 9 del estándar.
_NUM_BLOCKS: dict[str, tuple[int, ...]] = {
    "L": (0, 1, 1, 1, 1, 1, 2, 2, 2, 2, 4),
    "M": (0, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5),
    "Q": (0, 1, 1, 2, 2, 4, 4, 6, 6, 8, 8),
    "H": (0, 1, 1, 2, 4, 4, 4, 5, 6, 8, 8),
}

# Centros de los patrones de alineación por versión.
_ALIGNMENT: dict[int, tuple[int, ...]] = {
    1: (),
    2: (6, 18),
    3: (6, 22),
    4: (6, 26),
    5: (6, 30),
    6: (6, 34),
    7: (6, 22, 38),
    8: (6, 24, 42),
    9: (6, 26, 46),
    10: (6, 28, 50),
}

# Indicador de nivel de corrección dentro de los 5 bits de datos del formato.
_ECL_FROM_BITS = {0b01: "L", 0b00: "M", 0b11: "Q", 0b10: "H"}
_FORMAT_BCH_GENERATOR = 0x537  # x^10 + x^8 + x^5 + x^4 + x^2 + x + 1
_FORMAT_MASK = 0x5412
_VERSION_BCH_GENERATOR = 0x1F25  # x^12 + x^11 + x^10 + x^9 + x^8 + x^5 + x^2 + 1
_GF_PRIMITIVE = 0x11D


# ---------------------------------------------------------------------------
# GF(256) para comprobar Reed-Solomon
# ---------------------------------------------------------------------------
def _gf_tables() -> tuple[list[int], list[int]]:
    exp = [0] * 512
    log = [0] * 256
    value = 1
    for index in range(255):
        exp[index] = value
        log[value] = index
        value <<= 1
        if value & 0x100:
            value ^= _GF_PRIMITIVE
    for index in range(255, 512):
        exp[index] = exp[index - 255]
    return exp, log


_GF_EXP, _GF_LOG = _gf_tables()


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _syndromes(block: Sequence[int], ecc_len: int) -> list[int]:
    """Síndromes S_j = bloque(α^j), j=0..ecc_len-1 (todos deben ser 0)."""
    result: list[int] = []
    length = len(block)
    for j in range(ecc_len):
        accumulator = 0
        for index, coefficient in enumerate(block):
            if coefficient:
                exponent = (j * (length - 1 - index)) % 255
                accumulator ^= _GF_EXP[(_GF_LOG[coefficient] + exponent) % 255]
        result.append(accumulator)
    return result


# ---------------------------------------------------------------------------
# BCH
# ---------------------------------------------------------------------------
def _bch_remainder(value: int, generator: int, data_bits: int) -> int:
    """Resto de dividir ``value`` (bits de datos + BCH) por ``generator``."""
    degree = generator.bit_length() - 1
    remainder = value
    for shift in range(value.bit_length() - 1, degree - 1, -1):
        if (remainder >> shift) & 1:
            remainder ^= generator << (shift - degree)
    return remainder


# ---------------------------------------------------------------------------
# Máscaras
# ---------------------------------------------------------------------------
def _mask_predicate(mask: int, row: int, column: int) -> bool:
    product = row * column
    if mask == 0:
        return (row + column) % 2 == 0
    if mask == 1:
        return row % 2 == 0
    if mask == 2:
        return column % 3 == 0
    if mask == 3:
        return (row + column) % 3 == 0
    if mask == 4:
        return (row // 2 + column // 3) % 2 == 0
    if mask == 5:
        return (product % 2) + (product % 3) == 0
    if mask == 6:
        return ((product % 2) + (product % 3)) % 2 == 0
    if mask == 7:
        return ((row + column) % 2 + (product % 3)) % 2 == 0
    raise QRDecodeError(f"máscara inválida: {mask}")


# ---------------------------------------------------------------------------
# Mapas de función
# ---------------------------------------------------------------------------
def function_map(version: int) -> list[list[bool]]:
    """Matriz ``[fila][col]`` con ``True`` en los módulos de función."""
    if not 1 <= int(version) <= 10:
        raise QRDecodeError(f"versión fuera de rango: {version}")
    version = int(version)
    size = version * 4 + 17
    grid = [[False] * size for _ in range(size)]

    def mark(row: int, column: int) -> None:
        if 0 <= row < size and 0 <= column < size:
            grid[row][column] = True

    # Finder + separador + zona de formato de las tres esquinas.
    # Arriba-izquierda: 9x9 (finder 7x7 + separador + fila/columna 8 de formato).
    for row in range(9):
        for column in range(9):
            mark(row, column)
    # Arriba-derecha: filas 0..8, columnas size-8..size-1 (8 de ancho).
    for row in range(9):
        for column in range(8):
            mark(row, size - 1 - column)
    # Abajo-izquierda: filas size-8..size-1 (8 de alto), columnas 0..8.
    for row in range(8):
        for column in range(9):
            mark(size - 1 - row, column)

    # Timing patterns (fila 6 y columna 6).
    for index in range(size):
        mark(6, index)
        mark(index, 6)

    # Módulo oscuro.
    mark(size - 8, 8)

    # Patrones de alineación.
    positions = _ALIGNMENT[version]
    corners = {(6, 6), (6, size - 7), (size - 7, 6)}
    for row in positions:
        for column in positions:
            if (row, column) in corners:
                continue
            for delta_row in range(-2, 3):
                for delta_column in range(-2, 3):
                    mark(row + delta_row, column + delta_column)

    # Información de versión (v >= 7): dos bloques de 3x6.
    if version >= 7:
        for index in range(18):
            row = size - 11 + (index % 3)
            column = index // 3
            mark(row, column)
            mark(column, row)

    return grid


# ---------------------------------------------------------------------------
# Lectura de formato y versión
# ---------------------------------------------------------------------------
def _format_positions(size: int) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """Posiciones (fila, col) de los bits 0..14 en cada una de las dos copias."""
    first: list[tuple[int, int]] = []
    for index in range(6):
        first.append((index, 8))  # bits 0..5, columna 8
    first.append((7, 8))  # bit 6
    first.append((8, 8))  # bit 7
    first.append((8, 7))  # bit 8
    for index in range(9, 15):
        first.append((8, 14 - index))  # bits 9..14, fila 8

    second: list[tuple[int, int]] = []
    for index in range(8):
        second.append((8, size - 1 - index))  # bits 0..7, fila 8 por la derecha
    for index in range(8, 15):
        second.append((size - 15 + index, 8))  # bits 8..14, columna 8 abajo
    return first, second


def _read_bits(modules: Sequence[Sequence[bool]], positions: Iterable[tuple[int, int]]) -> int:
    value = 0
    for bit_index, (row, column) in enumerate(positions):
        if modules[row][column]:
            value |= 1 << bit_index
    return value


def _read_format(modules: Sequence[Sequence[bool]], size: int) -> tuple[str, int]:
    first, second = _format_positions(size)
    raw_first = _read_bits(modules, first)
    raw_second = _read_bits(modules, second)
    if raw_first != raw_second:
        raise QRDecodeError(
            "las dos copias de la información de formato no coinciden "
            f"(0x{raw_first:04x} != 0x{raw_second:04x})"
        )
    unmasked = raw_first ^ _FORMAT_MASK
    if _bch_remainder(unmasked, _FORMAT_BCH_GENERATOR, 5) != 0:
        raise QRDecodeError(f"BCH de formato inválido (0x{unmasked:04x})")
    data = unmasked >> 10
    ecl_bits = (data >> 3) & 0b11
    mask = data & 0b111
    ecl = _ECL_FROM_BITS.get(ecl_bits)
    if ecl is None or mask > 7:
        raise QRDecodeError("formato decodificado fuera de rango")
    return ecl, mask


def _read_version(modules: Sequence[Sequence[bool]], version: int) -> int:
    size = version * 4 + 17
    bottom_left = 0
    top_right = 0
    for index in range(18):
        row = size - 11 + (index % 3)
        column = index // 3
        if modules[row][column]:
            bottom_left |= 1 << index
        if modules[column][row]:
            top_right |= 1 << index
    if bottom_left != top_right:
        raise QRDecodeError("las dos copias de la información de versión no coinciden")
    if _bch_remainder(bottom_left, _VERSION_BCH_GENERATOR, 6) != 0:
        raise QRDecodeError(f"BCH de versión inválido (0x{bottom_left:05x})")
    return bottom_left >> 12


# ---------------------------------------------------------------------------
# Codewords
# ---------------------------------------------------------------------------
def _unmask_in_place(
    modules: list[list[bool]], function: Sequence[Sequence[bool]], mask: int
) -> None:
    size = len(modules)
    for row in range(size):
        for column in range(size):
            if not function[row][column] and _mask_predicate(mask, row, column):
                modules[row][column] = not modules[row][column]


def _read_codewords(
    modules: Sequence[Sequence[bool]],
    function: Sequence[Sequence[bool]],
    total_codewords: int,
) -> bytes:
    size = len(modules)
    bits: list[int] = []
    target = total_codewords * 8
    column = size - 1
    while column >= 1 and len(bits) < target:
        if column == 6:  # la columna 6 es timing: se salta entera
            column = 5
        upward = ((column + 1) & 2) == 0
        for step in range(size):
            row = (size - 1 - step) if upward else step
            for offset in range(2):
                current_column = column - offset
                if not function[row][current_column]:
                    bits.append(1 if modules[row][current_column] else 0)
        column -= 2
    if len(bits) < target:
        raise QRDecodeError(
            f"faltan bits de datos: {len(bits)} < {target} (matriz incompleta)"
        )
    codewords = bytearray()
    for index in range(0, target, 8):
        value = 0
        for bit in bits[index:index + 8]:
            value = (value << 1) | bit
        codewords.append(value)
    return bytes(codewords)


def _deinterleave(
    codewords: bytes, version: int, ecl: str
) -> tuple[list[bytes], bytes]:
    total = _TOTAL_CODEWORDS[version]
    blocks = _NUM_BLOCKS[ecl][version]
    ecc_len = _ECC_PER_BLOCK[ecl][version]
    short_len = total // blocks
    num_short = blocks - (total % blocks)
    short_data = short_len - ecc_len
    layout = [short_data] * num_short + [short_data + 1] * (blocks - num_short)
    if total != sum(layout) + ecc_len * blocks:  # pragma: no cover - tablas malas
        raise QRDecodeError("estructura de bloques incoherente")

    data_blocks: list[list[int]] = [[] for _ in range(blocks)]
    position = 0
    for index in range(max(layout)):
        for block_index in range(blocks):
            if index < layout[block_index]:
                data_blocks[block_index].append(codewords[position])
                position += 1
    ecc_blocks: list[list[int]] = [[] for _ in range(blocks)]
    for index in range(ecc_len):
        for block_index in range(blocks):
            ecc_blocks[block_index].append(codewords[position])
            position += 1
    if position != len(codewords):  # pragma: no cover
        raise QRDecodeError("sobran codewords tras el desentrelazado")

    full_blocks = [
        bytes(data_blocks[index] + ecc_blocks[index]) for index in range(blocks)
    ]
    data = b"".join(bytes(block) for block in data_blocks)
    return full_blocks, data


# ---------------------------------------------------------------------------
# Segmentos (modo byte)
# ---------------------------------------------------------------------------
def _bytes_to_bits(data: bytes) -> list[int]:
    bits: list[int] = []
    for byte in data:
        for shift in range(7, -1, -1):
            bits.append((byte >> shift) & 1)
    return bits


def _take(bits: Sequence[int], position: int, count: int) -> tuple[int, int]:
    if position + count > len(bits):
        raise QRDecodeError("datos truncados")
    value = 0
    for bit in bits[position:position + count]:
        value = (value << 1) | bit
    return value, position + count


def _parse_segments(data: bytes, version: int) -> str:
    bits = _bytes_to_bits(data)
    count_bits = 8 if version <= 9 else 16
    position = 0
    pieces: list[str] = []
    while position + 4 <= len(bits):
        mode, position = _take(bits, position, 4)
        if mode == 0:  # terminador
            break
        if mode == 0b0111:  # ECI: se ignora el designador (8 bits)
            _, position = _take(bits, position, 8)
            continue
        if mode != 0b0100:
            raise QRDecodeError(f"modo de segmento no soportado: {mode:04b}")
        length, position = _take(bits, position, count_bits)
        if length == 0:
            continue
        if position + length * 8 > len(bits):
            raise QRDecodeError("segmento byte truncado")
        payload = bytearray()
        for _ in range(length):
            value, position = _take(bits, position, 8)
            payload.append(value)
        try:
            pieces.append(payload.decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise QRDecodeError(f"texto no es UTF-8 válido: {exc}") from exc
    return "".join(pieces)


# ---------------------------------------------------------------------------
# API pública
# ---------------------------------------------------------------------------
def _crop(matrix: Sequence[Sequence[bool]], border: int) -> list[list[bool]]:
    rows = [list(row) for row in matrix]
    if border <= 0:
        return rows
    if len(rows) <= border * 2 or any(len(row) <= border * 2 for row in rows):
        raise QRDecodeError(f"borde {border} mayor que la matriz")
    return [row[border:len(row) - border] for row in rows[border:len(rows) - border]]


def decode_matrix(
    modules: Sequence[Sequence[bool]],
    *,
    border: int = 0,
) -> DecodedQR:
    """Decodifica una matriz QR (True = oscuro) validando formato, versión y ECC."""
    matrix = _crop(modules, border)
    size = len(matrix)
    if size == 0 or any(len(row) != size for row in matrix):
        raise QRDecodeError("la matriz no es cuadrada")
    if not (21 <= size <= 57) or (size - 17) % 4 != 0:
        raise QRDecodeError(f"tamaño de matriz inválido: {size}")
    version = (size - 17) // 4
    if not 1 <= version <= 10:
        raise QRDecodeError(f"versión fuera de rango: {version}")

    ecl, mask = _read_format(matrix, size)
    if version >= 7:
        declared = _read_version(matrix, version)
        if declared != version:
            raise QRDecodeError(
                f"la información de versión dice v{declared} pero la matriz es v{version}"
            )

    function = function_map(version)
    plain = [row[:] for row in matrix]
    _unmask_in_place(plain, function, mask)
    codewords = _read_codewords(plain, function, _TOTAL_CODEWORDS[version])
    full_blocks, data = _deinterleave(codewords, version, ecl)

    ecc_len = _ECC_PER_BLOCK[ecl][version]
    for index, block in enumerate(full_blocks):
        syndromes = _syndromes(block, ecc_len)
        if any(syndromes):
            raise QRDecodeError(
                f"ECC Reed-Solomon inválido en el bloque {index}: {syndromes}"
            )

    text = _parse_segments(data, version)
    return DecodedQR(text=text, version=version, ecl=ecl, mask=mask, size=size)


def matrix_from_ascii(rendered: str) -> list[list[bool]]:
    """Convierte la salida de ``render_ascii(charset="ascii")`` en matriz."""
    lines = rendered.splitlines()
    # OJO: una fila del borde es todo espacios ("  "), no cadena vacía; solo se
    # descartan líneas realmente vacías (final del render).
    while lines and lines[-1] == "":
        lines.pop()
    if not lines:
        raise QRDecodeError("representación ASCII vacía")
    width = len(lines[0])
    if width == 0 or width % 2:
        raise QRDecodeError("ancho ASCII impar o cero")
    matrix: list[list[bool]] = []
    for line in lines:
        if len(line) != width:
            raise QRDecodeError("líneas ASCII de distinto ancho")
        row: list[bool] = []
        for start in range(0, width, 2):
            pair = line[start:start + 2]
            if pair == "##":
                row.append(True)
            elif pair == "  ":
                row.append(False)
            else:
                raise QRDecodeError(f"par de módulos inválido: {pair!r}")
        matrix.append(row)
    return matrix


def decode_ascii(rendered: str, *, border: int = 2) -> DecodedQR:
    """Decodifica un QR renderizado con ``charset="ascii"``."""
    return decode_matrix(matrix_from_ascii(rendered), border=border)


def decode_png(path: str | Path, *, border: int = 4) -> DecodedQR:
    """Decodifica un PNG de QR infiriendo escala y versión (requiere Pillow)."""
    from PIL import Image  # import local: helper de tests

    image = Image.open(str(path)).convert("L")
    width, height = image.size
    if width != height:
        raise QRDecodeError("la imagen no es cuadrada")
    pixels = image.load()
    last_error: QRDecodeError | None = None
    for version in range(1, 11):
        side = version * 4 + 17 + border * 2
        if width % side:
            continue
        scale = width // side
        if scale < 1:
            continue
        matrix = [
            [
                pixels[column * scale + scale // 2, row * scale + scale // 2] < 128
                for column in range(side)
            ]
            for row in range(side)
        ]
        try:
            return decode_matrix(matrix, border=border)
        except QRDecodeError as exc:  # prueba la siguiente escala/versión
            last_error = exc
    raise last_error or QRDecodeError("no se pudo inferir la geometría del PNG")
