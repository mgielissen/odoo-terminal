"""QR codes in text, to scan from the screen."""

from __future__ import annotations

from typing import Callable

#: per version, from 1: data bytes in total, check bytes per block, blocks and the places of the alignment patterns;
#: always the lowest level of error correction, because a screen has no stains and a small code fits in a small window
VERSIONS = [(19, 7, 1, ()), (34, 10, 1, (6, 18)), (55, 15, 1, (6, 22)), (80, 20, 1, (6, 26)), (108, 26, 1, (6, 30)),
            (136, 18, 2, (6, 34)), (156, 20, 2, (6, 22, 38)), (194, 24, 2, (6, 24, 42)), (232, 30, 2, (6, 26, 46))]
MASKS: list[Callable[[int, int], bool]] = [
    lambda y, x: (y + x) % 2 == 0, lambda y, x: y % 2 == 0, lambda y, x: x % 3 == 0, lambda y, x: (y + x) % 3 == 0,
    lambda y, x: (y // 2 + x // 3) % 2 == 0, lambda y, x: y * x % 2 + y * x % 3 == 0,
    lambda y, x: (y * x % 2 + y * x % 3) % 2 == 0, lambda y, x: ((y + x) % 2 + y * x % 3) % 2 == 0]


def _times(a: int, b: int) -> int:
    """Multiplication in the field of 256 elements that QR codes use."""
    result = 0
    while b:
        if b & 1:
            result ^= a
        a = a << 1 ^ (0x11D if a & 0x80 else 0)
        b >>= 1
    return result


def _check_bytes(data: list[int], count: int) -> list[int]:
    """The Reed-Solomon bytes with which a reader corrects errors."""
    divisor, root = [0] * (count - 1) + [1], 1
    for _ in range(count):
        for i in range(count):
            divisor[i] = _times(divisor[i], root) ^ (divisor[i + 1] if i + 1 < count else 0)
        root = _times(root, 2)
    rest = [0] * count
    for byte in data:
        factor = byte ^ rest[0]
        rest = [value ^ _times(part, factor) for value, part in zip([*rest[1:], 0], divisor)]
    return rest


def _remainder(value: int, polynomial: int, bits: int) -> int:
    """The value with its check bits behind it."""
    rest = value
    for _ in range(bits):
        rest = rest << 1 ^ (polynomial if rest >> (bits - 1) & 1 else 0)
    return value << bits | rest


def _codewords(data: bytes, version: int) -> list[int]:
    total, checks, blocks, _ = VERSIONS[version - 1]
    bits = f"0100{len(data):08b}" + "".join(f"{byte:08b}" for byte in data) + "0000"
    bits = bits[:total * 8]
    bits += "0" * (-len(bits) % 8)
    words = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    words += [(0xEC, 0x11)[i % 2] for i in range(total - len(words))]
    size = total // blocks
    parts = [words[i:i + size] for i in range(0, total, size)]
    ends = [_check_bytes(part, checks) for part in parts]
    return [word for group in (parts, ends) for row in zip(*group) for word in row]


def _penalty(grid: list[list[bool]]) -> int:
    """How hard the pattern is to read, by the rules of the standard."""
    size, result = len(grid), 0
    for lines in (grid, list(zip(*grid))):
        for line in lines:
            text = "".join("1" if dark else "0" for dark in line)
            result += sum(len(run) - 2 for run in text.replace("01", "0 1").replace("10", "1 0").split() if len(run) >= 5)
            result += 40 * sum(text.startswith(("10111010000", "00001011101"), i) for i in range(size - 10))
    result += 3 * sum(grid[y][x] == grid[y][x + 1] == grid[y + 1][x] == grid[y + 1][x + 1]
                      for y in range(size - 1) for x in range(size - 1))
    dark = sum(map(sum, grid)) * 100 / size ** 2
    return result + 10 * int(abs(dark - 50) / 5)


def matrix(text: str) -> list[list[bool]]:
    """The squares of the code, ``True`` for a dark one. A text that is too long raises ``ValueError``."""
    data = text.encode()
    version = next((i for i, row in enumerate(VERSIONS, 1) if len(data) + 2 <= row[0]), None)
    if version is None:
        raise ValueError("text too long for a QR code")
    size = 17 + 4 * version
    fixed: dict[tuple[int, int], bool] = {}
    for top, left in ((0, 0), (0, size - 7), (size - 7, 0)):  # the three corners, with a light edge
        for y in range(-1, 8):
            for x in range(-1, 8):
                if 0 <= top + y < size and 0 <= left + x < size:
                    ring = max(abs(y - 3), abs(x - 3))
                    fixed[top + y, left + x] = ring not in (2, 4)
    for i in range(8, size - 8):
        fixed[6, i] = fixed[i, 6] = i % 2 == 0
    places = VERSIONS[version - 1][3]
    for y in places:
        for x in places:
            if (y, x) not in ((6, 6), (6, size - 7), (size - 7, 6)):
                fixed.update({(y + i, x + j): max(abs(i), abs(j)) != 1 for i in range(-2, 3) for j in range(-2, 3)})
    if version >= 7:
        bits = _remainder(version, 0x1F25, 12)
        for i in range(18):
            fixed[size - 11 + i % 3, i // 3] = fixed[i // 3, size - 11 + i % 3] = bool(bits >> i & 1)

    def layout(mask: int) -> dict[tuple[int, int], bool]:
        """The two copies of the number of the mask."""
        bits = _remainder(0b01000 | mask, 0x537, 10) ^ 0x5412
        first = [(i, 8) for i in (0, 1, 2, 3, 4, 5, 7, 8)] + [(8, i) for i in (7, 5, 4, 3, 2, 1, 0)]
        second = [(8, size - 1 - i) for i in range(8)] + [(size - 7 + i, 8) for i in range(7)]
        return {place: bool(bits >> i & 1) for places in (first, second) for i, place in enumerate(places)} | {(size - 8, 8): True}

    reserved = fixed.keys() | layout(0).keys()
    stream = "".join(f"{word:08b}" for word in _codewords(data, version))
    free = []  # in pairs of columns from the right, up and down in turn
    for number, right in enumerate([*range(size - 1, 6, -2), 5, 3, 1]):
        for y in range(size) if number % 2 else range(size - 1, -1, -1):
            free += [(y, x) for x in (right, right - 1) if (y, x) not in reserved]
    bits = dict(zip(free, (bit == "1" for bit in stream)))
    grids = []
    for number, mask in enumerate(MASKS):
        squares = {place: bits.get(place, False) != mask(*place) for place in free} | fixed | layout(number)
        grids.append([[squares[y, x] for x in range(size)] for y in range(size)])
    return min(grids, key=_penalty)


def lines(text: str, rows: int, columns: int) -> list[str]:
    """The code in half blocks, dark on light, with a light edge as wide as fits; empty if there is no room."""
    grid = matrix(text)
    size = len(grid)
    edge = min(4, (2 * rows - size) // 2, (columns - size) // 2)
    if edge < 1:
        return []
    full = size + 2 * edge
    dark = lambda y, x: 0 <= y - edge < size and 0 <= x - edge < size and grid[y - edge][x - edge]
    return ["".join(" ▄▀█"[2 * dark(y, x) + dark(y + 1, x)] for x in range(full)) for y in range(0, full, 2)]
