"""Orbit startup banner and shared Rich color and summary helpers."""

import math
import time

from rich.cells import cell_len
from rich.console import Console
from rich.live import Live
from rich.text import Text

from . import _orbit

RGB = tuple[int, int, int]

# Gradient stops shared by progress bars and summary rules
GRADIENT_STOPS: tuple[RGB, ...] = (
    (34, 211, 238),  # electric cyan
    (59, 130, 246),  # azure
    (139, 92, 246),  # violet
    (217, 70, 239),  # fuchsia
    (244, 114, 182),  # hot pink
)

# Sheen highlight (icy white)
SHEEN_RGB: RGB = (240, 251, 255)

# Shared identity colors used across the UI
DEFAULT_ACCENT = "#8b5cf6"
INFO_STYLE = "#22d3ee"
SUCCESS_STYLE = "#4ade80"
WARNING_STYLE = "#fbbf24"
ERROR_STYLE = "#f87171"

FPS = 30
ANIMATION_SECONDS = 0.8
_ORBIT_FRAMES = 20
_COMPACT_TEXT_COL = 15


def hex_to_rgb(value: str) -> RGB:
    """Parse a '#rrggbb' color string into an RGB tuple.

    Returns:
        Tuple of (red, green, blue) channel values in 0-255.

    """
    v = value.lstrip("#")
    return (int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16))


def blend_rgb(c1: RGB, c2: RGB, t: float) -> RGB:
    """Linearly interpolate between two RGB colors (t clamped to [0, 1]).

    Returns:
        Blended RGB tuple with each channel rounded to an integer.

    """
    t = min(max(t, 0.0), 1.0)
    return (
        round(c1[0] + (c2[0] - c1[0]) * t),
        round(c1[1] + (c2[1] - c1[1]) * t),
        round(c1[2] + (c2[2] - c1[2]) * t),
    )


def scale_rgb(color: RGB, luma: float) -> RGB:
    """Scale a color toward black by a luminance factor.

    Returns:
        RGB tuple with each channel multiplied by luma and rounded.

    """
    return (round(color[0] * luma), round(color[1] * luma), round(color[2] * luma))


def gradient_rgb(t: float) -> RGB:
    """Sample the shared gradient at position t in [0, 1].

    Returns:
        RGB color interpolated from the gradient stops at position t.

    """
    t = min(max(t, 0.0), 1.0)
    segments = len(GRADIENT_STOPS) - 1
    x = t * segments
    i = min(int(x), segments - 1)
    return blend_rgb(GRADIENT_STOPS[i], GRADIENT_STOPS[i + 1], x - i)


def gradient_rule(width: int, *, use_ascii: bool, indent: int = 3) -> Text:
    """Build a dimmed gradient hairline, used as a section rule in the summary.

    Returns:
        Rich Text rule of the given width, indented by indent spaces.

    """
    char = "-" if use_ascii else "─"
    rule = Text(" " * indent, no_wrap=True)
    span = max(width - 1, 1)
    for i in range(width):
        r, g, b = scale_rgb(gradient_rgb(i / span), 0.55)
        rule.append(char, style=f"#{r:02x}{g:02x}{b:02x}")
    return rule


# Segment of a sweepable line: (text, base color, extra style like "bold")
Segment = tuple[str, RGB, str]

# Sheen band sigma (cells) for single-line sweeps
LINE_SHEEN_SIGMA = 3.0


def _sweep_line_frame(
    segments: list[Segment], indent: int, sweep: float | None
) -> Text:
    """Render one frame of a sheen sweep across a single styled line.

    Returns:
        Styled Rich Text for the frame.

    """
    line = Text(" " * indent, no_wrap=True)
    pos = 0
    for text, base, extra in segments:
        for char in text:
            rgb = base
            if sweep is not None:
                glow = math.exp(-(((pos - sweep) / LINE_SHEEN_SIGMA) ** 2))
                rgb = blend_rgb(base, SHEEN_RGB, glow * 0.9)
            style = f"{extra} #{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}".strip()
            line.append(char, style=style)
            pos += 1
    return line


def _interactive(console: Console) -> bool:
    """Distinguish a real terminal from a pipe with FORCE_COLOR enabled.

    Returns:
        Whether it is safe to redraw terminal lines.

    """
    isatty = getattr(console.file, "isatty", None)
    return (
        console.is_terminal
        and not console.is_dumb_terminal
        and getattr(console, "is_interactive", True)
        and isatty is not None
        and isatty()
    )


def sheen_sweep_line(
    console: Console,
    segments: list[Segment],
    indent: int = 3,
    *,
    animate: bool = True,
    duration: float = 0.55,
) -> None:
    """Print a styled line, sweeping a sheen across it on live terminals."""
    if not (animate and _interactive(console)):
        console.print(_sweep_line_frame(segments, indent, None))
        return
    total = sum(len(text) for text, _, _ in segments)
    start = -2.0 * LINE_SHEEN_SIGMA
    end = total + 2.0 * LINE_SHEEN_SIGMA
    with Live(console=console, refresh_per_second=FPS, transient=False) as live:
        t0 = time.monotonic()
        while (elapsed := time.monotonic() - t0) < duration:
            frac = 1.0 - (1.0 - elapsed / duration) ** 3
            live.update(
                _sweep_line_frame(segments, indent, start + frac * (end - start))
            )
            time.sleep(1.0 / FPS)
        live.update(_sweep_line_frame(segments, indent, None))


def _layout(console: Console, label: str) -> _orbit.Layout | None:
    """Allow space for a newline and the full version.

    Returns:
        The largest layout that fits, or None for a plain header.

    """
    length = cell_len(label)
    for size in (_orbit.FULL, _orbit.NARROW, _orbit.COMPACT):
        if console.width < size.width or console.height <= size.height:
            continue
        if size == _orbit.COMPACT:
            # A development version can take a separate row below the knot.
            beside = length + _COMPACT_TEXT_COL < console.width
            below = length < console.width and console.height > size.height + 1
            if beside or below:
                return size
        elif length <= round(75 * size.scale) - round(25 * size.scale):
            return size
    return None


def _art(
    size: _orbit.Layout, progress: float
) -> dict[_orbit.Position, tuple[int, RGB]]:
    """Shade the projected knot and reveal the lettering from left to right.

    Returns:
        Occupied terminal cells with their Braille masks and RGB colors.

    """
    cells = {}
    for pos, (mask, tint, brightness) in _orbit.knot(size, progress).items():
        base = blend_rgb((255, 86, 184), (54, 246, 255), tint)
        shaded = blend_rgb((51, 25, 96), base, brightness)
        cells[pos] = mask, blend_rgb(shaded, (255, 255, 255), (brightness - 1) * 1.6)
    if size != _orbit.COMPACT:
        for pos, (mask, tint, sweep) in _orbit.wordmark(size).items():
            base = blend_rgb((186, 188, 255), (233, 255, 255), tint)
            glow = (progress * 1.6 - sweep) * 3 + 0.4
            cells[pos] = mask, blend_rgb((64, 52, 97), base, glow)
    return cells


def _frame(size: _orbit.Layout, label: str, progress: float) -> Text:
    """Keep the frame height fixed so Live erases vacated rows.

    Returns:
        A Rich text frame with the version in its own style.

    """
    cells = _art(size, progress)
    rows = [Text(no_wrap=True) for _ in range(size.height)]
    for (x, y), (mask, (r, g, b)) in sorted(cells.items()):
        row = rows[y]
        row.append(" " * (x - len(row)))
        row.append(chr(0x2800 + mask), style=f"#{r:02x}{g:02x}{b:02x}")
    if size == _orbit.COMPACT:
        rows[2].pad_right(_COMPACT_TEXT_COL - len(rows[2]))
        rows[2].append("sysupdate", style="#e9ffff")
        version_row, col = rows[3], _COMPACT_TEXT_COL
    else:
        version_row = rows[-2]
        col = round(75 * size.scale) - cell_len(label)
    version_row.pad_right(col - len(version_row))
    version_row.append(label, style="#a497d9")
    return Text("\n", no_wrap=True).join(rows)


def _animate(console: Console, size: _orbit.Layout, label: str) -> None:
    """Display a single turn, leaving Live to paint the final frame on exit."""
    with Live(console=console, auto_refresh=False) as live:
        start = time.monotonic()
        for index in range(_ORBIT_FRAMES):
            deadline = start + ANIMATION_SECONDS * (index + 1) / _ORBIT_FRAMES
            if time.monotonic() >= deadline:
                continue
            live.update(_frame(size, label, index / _ORBIT_FRAMES), refresh=True)
            time.sleep(max(0.0, deadline - time.monotonic()))
        live.update(_frame(size, label, 1.0))


def show_banner(
    console: Console,
    version: str,
    *,
    dry_run: bool,
    use_ascii: bool,
    animate: bool = True,
) -> None:
    """Show Orbit on capable terminals or a single plain version line."""
    label = f"v{version}"
    interactive = _interactive(console)
    size = _layout(console, label) if interactive and not use_ascii else None
    if size is None:
        console.print(Text(f"sysupdate {label}"), soft_wrap=True)
    else:
        below = (
            size == _orbit.COMPACT
            and cell_len(label) + _COMPACT_TEXT_COL >= console.width
        )
        inline = "" if below else label
        if animate:
            _animate(console, size, inline)
        else:
            console.print(_frame(size, inline, 1.0))
        if below:
            console.print(Text(label, style="#a497d9"))
    if dry_run:
        dash = "--" if use_ascii or not interactive else "—"
        console.print()
        console.print(
            f"   [bold {WARNING_STYLE}]DRY RUN[/]"
            f" [dim]{dash} no changes will be made[/]"
        )
