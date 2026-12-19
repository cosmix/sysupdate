"""Braille geometry for the Orbit banner, independent of terminal control."""

from functools import cache
from itertools import pairwise
from math import atan2, cos, sin, tau
from typing import NamedTuple


class Layout(NamedTuple):
    """Minimum width, frame height and dot scale for a banner."""

    width: int
    height: int
    scale: float


FULL = Layout(80, 10, 1.0)
NARROW = Layout(60, 8, 0.75)
COMPACT = Layout(32, 6, 0.58)

# Each terminal cell is two dots wide and four high. Unicode numbers the
# bottom pair separately from the original six-dot Braille alphabet.
_BITS = ((1, 2, 4, 64), (8, 16, 32, 128))
Position = tuple[int, int]
# Dot mask and the two shading parameters for its frontmost surface.
Cells = dict[Position, tuple[int, float, float]]


def _dot(x: float, y: float) -> tuple[Position, int]:
    """Map a dot into the Braille grid.

    Returns:
        The cell coordinates and Unicode bit for the dot.

    """
    col, row = round(x), round(y)
    return (col // 2, row // 4), _BITS[col % 2][row % 4]


@cache
def _mesh() -> list[tuple[float, float, float, float]]:
    """Sample a tube along a trefoil.

    Returns:
        Surface points with a local lighting term for each point.

    """
    points = []
    for i in range(192):
        u = tau * i / 192
        a = 6.1 * (sin(u) + 1.7 * sin(2 * u))
        b = 6.1 * (cos(u) - 1.7 * cos(2 * u))
        theta = atan2(-sin(u) + 3.4 * sin(2 * u), cos(u) + 3.4 * cos(2 * u))
        for j in range(20):
            v = tau * j / 20
            x = a - 1.95 * sin(theta) * cos(v)
            y = b + 1.95 * cos(theta) * cos(v)
            z = -6 * sin(3 * u) + 1.95 * sin(v)
            points.append((x, y, z, 0.32 * sin(v)))
    return points


def knot(layout: Layout, progress: float) -> Cells:
    """Rotate the knot, easing both axes to a face-on resting pose.

    Returns:
        Cell masks, color positions and brightness values.

    """
    turn = (1 - progress) ** 2 * 4.5
    tilt = 0.25 * sin(turn)
    ct, st = cos(turn), sin(turn)
    cp, sp = cos(tilt), sin(tilt)
    cells: Cells = {}
    depths: dict[Position, float] = {}
    for x, y, z, light in _mesh():
        across = ct * x - st * z
        away = st * x + ct * z
        down = y * cp + away * sp
        depth = away * cp - y * sp
        pos, bit = _dot((across + 21.5) * layout.scale, (down + 21.5) * layout.scale)
        mask, tint, brightness = cells.get(pos, (0, 0.0, 0.0))
        # One foreground color per cell. Keep all dots but light the nearest one.
        if pos not in depths or depth >= depths[pos]:
            depths[pos] = depth
            tint = 0.52 - across / 27
            brightness = 0.58 + 0.047 * depth + light
        cells[pos] = mask | bit, tint, brightness
    return cells


# Letter outlines in dot coordinates. None lifts the pen between strokes.
_CURVES = {
    "s": [
        (8, 2),
        (6, 1),
        (3, 1),
        (1, 3),
        (1, 4),
        (2, 5),
        (7, 6),
        (8, 7),
        (8, 9),
        (6, 11),
        (3, 11),
        (1, 10),
    ],
    "y": [(0, 1), (4, 11), None, (9, 1), (3, 14), (1, 16), (0, 16)],
    "u": [(1, 1), (1, 8), (2, 10), (4, 11), (6, 11), (8, 9), (8, 11), (8, 1)],
    "p": [
        (1, 16),
        (1, 1),
        (1, 3),
        (3, 1),
        (6, 1),
        (8, 3),
        (9, 6),
        (8, 9),
        (6, 11),
        (3, 11),
        (1, 9),
    ],
    "d": [
        (9, -4),
        (9, 11),
        (9, 9),
        (7, 11),
        (4, 11),
        (2, 9),
        (1, 6),
        (2, 3),
        (4, 1),
        (7, 1),
        (9, 3),
    ],
    "a": [
        (1, 2),
        (3, 1),
        (6, 1),
        (8, 3),
        (8, 11),
        (8, 9),
        (6, 11),
        (3, 11),
        (1, 9),
        (1, 8),
        (3, 6),
        (8, 6),
    ],
    "t": [(3, -2), (3, 9), (5, 11), (8, 11), None, (0, 1), (8, 1)],
    "e": [
        (1, 6),
        (9, 6),
        (8, 3),
        (6, 1),
        (4, 1),
        (2, 3),
        (1, 6),
        (2, 9),
        (4, 11),
        (7, 11),
        (9, 10),
    ],
}


@cache
def wordmark(layout: Layout) -> Cells:
    """Rasterize two-dot strokes with optical spacing for each wordmark size.

    Returns:
        Cell masks, within-letter tints and reveal positions.

    """
    origins = (49, 61, 72, 84, 96, 108, 120, 132, 142)
    if layout == NARROW:
        origins = (48, 60, 72, 84, 96, 108, 120, 133, 144)
    cells: Cells = {}
    for origin, letter in zip(origins, "sysupdate", strict=True):
        for start, end in pairwise(_CURVES[letter]):
            if start is None or end is None:
                continue
            for step in range(30):
                x = start[0] + (end[0] - start[0]) * step / 30
                y = start[1] + (end[1] - start[1]) * step / 30
                col = origin + x
                sweep = col / 160
                if layout == NARROW:
                    # Compress the paths before applying the fixed stroke width.
                    col, y = round(col * layout.scale), (y - 5) * 0.85 + 1
                for dx, dy in ((0, 0), (1, 0), (0, 1), (1, 1)):
                    pos, bit = _dot(col + dx, y + 12 + dy)
                    mask = cells.get(pos, (0, 0.0, 0.0))[0]
                    cells[pos] = mask | bit, x / 10, sweep
    return cells
