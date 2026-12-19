"""Tests for the animated startup banner (sysupdate/banner.py)."""

import re
from io import StringIO
from typing import cast

import pytest
from rich.cells import cell_len
from rich.console import Console

from sysupdate import _orbit, banner
from sysupdate.banner import (
    GRADIENT_STOPS,
    gradient_rgb,
    gradient_rule,
    hex_to_rgb,
    sheen_sweep_line,
    show_banner,
)

ANSI_PATTERN = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")


class TerminalBuffer(StringIO):
    def isatty(self):
        return True


def make_console(width: int = 100, terminal: bool = False) -> Console:
    """Create a Console writing to a StringIO buffer."""
    return Console(
        file=TerminalBuffer() if terminal else StringIO(),
        width=width,
        force_terminal=terminal,
        color_system="truecolor",
    )


def raw_output(console: Console) -> str:
    """Raw console output, including ANSI escape sequences.

    Returns:
        Everything written to the StringIO the console was built with.
    """
    return cast("StringIO", console.file).getvalue()


def console_text(console: Console) -> str:
    """Console output with ANSI escape sequences stripped."""
    return ANSI_PATTERN.sub("", raw_output(console))


class TestGradientMath:
    """Shared gradient sampling."""

    def test_gradient_endpoints(self):
        assert gradient_rgb(0.0) == GRADIENT_STOPS[0]
        assert gradient_rgb(1.0) == GRADIENT_STOPS[-1]

    def test_gradient_clamps_out_of_range(self):
        assert gradient_rgb(-5.0) == GRADIENT_STOPS[0]
        assert gradient_rgb(5.0) == GRADIENT_STOPS[-1]

    def test_gradient_midpoint_is_interior_stop(self):
        # With 5 stops, t=0.5 lands exactly on the middle stop
        assert gradient_rgb(0.5) == GRADIENT_STOPS[2]

    def test_gradient_rule_width_and_style(self):
        rule = gradient_rule(40, use_ascii=False, indent=3)
        assert rule.plain == " " * 3 + "─" * 40
        rule_ascii = gradient_rule(40, use_ascii=True, indent=3)
        assert rule_ascii.plain == " " * 3 + "-" * 40


class TestOrbit:
    @pytest.mark.parametrize(
        ("columns", "lines", "expected"),
        [
            (100, 24, _orbit.FULL),
            (80, 11, _orbit.FULL),
            (79, 24, _orbit.NARROW),
            (60, 9, _orbit.NARROW),
            (59, 24, _orbit.COMPACT),
            (32, 7, _orbit.COMPACT),
            (31, 24, None),
            (80, 10, _orbit.NARROW),
            (80, 8, _orbit.COMPACT),
            (80, 6, None),
        ],
    )
    def test_layout(self, columns, lines, expected):
        console = make_console(columns, terminal=True)
        console.height = lines
        assert banner._layout(console, "v2.5.0") == expected

    @pytest.mark.parametrize("size", [_orbit.FULL, _orbit.NARROW, _orbit.COMPACT])
    def test_frames_fit_and_rotate(self, size):
        poses = set()
        for index in range(21):
            frame = banner._frame(size, "v2.5.0", index / 20)
            rows = frame.plain.split("\n")
            assert len(rows) == size.height
            assert all(cell_len(row) < size.width for row in rows)
            assert frame.plain.count("v2.5.0") == 1
            poses.add(tuple(row[:14] for row in rows))
        assert len(poses) > 10

    def test_resting_pose_and_wordmark(self):
        rows = banner._frame(_orbit.FULL, "v2.5.0", 1.0).plain.split("\n")
        assert rows[0] == "         ⢀⣀⣀⡀"
        assert rows[3][25:] == "⣠⡶⠶⣶⡄⢰⣦  ⢠⣶⢀⣴⠶⢶⣦ ⢰⡆  ⣶ ⢰⣶⠶⢶⣄  ⣠⡶⠶⣾⡇⢠⣶⠶⢶⣄ ⠶⢾⡷⠶⠶ ⣠⡶⢶⣄"
        assert rows[-1] == ""

    @pytest.mark.parametrize("width", [80, 60, 40])
    def test_live_clears_previous_frame(self, monkeypatch, width):
        # Even when the last lobe lifts off the bottom row it must be erased.
        monkeypatch.setenv("TERM", "xterm-256color")
        monkeypatch.setattr(banner, "_ORBIT_FRAMES", 1)
        monkeypatch.setattr(banner.time, "sleep", lambda _seconds: None)
        animated = make_console(width, terminal=True)
        static = make_console(width, terminal=True)
        show_banner(animated, "2.5.0", dry_run=False, use_ascii=False)
        show_banner(static, "2.5.0", dry_run=False, use_ascii=False, animate=False)
        still = console_text(static)
        assert "\033[?25l" not in raw_output(static)
        assert "\u2800" <= still.lstrip()[0] <= "\u28ff"
        assert raw_output(animated).count("\033[2K") >= still.count("\n")
        assert console_text(animated).endswith(still)
        assert ("sysupdate" in still) == (width == 40)


class TestShowBanner:
    def test_forced_color_pipe_is_still_headless(self, monkeypatch):
        monkeypatch.setenv("FORCE_COLOR", "1")
        console = Console(file=StringIO(), width=80)
        show_banner(console, "2.5.0", dry_run=False, use_ascii=False)
        assert raw_output(console) == "sysupdate v2.5.0\n"
        sheen_sweep_line(console, [("done", (74, 222, 128), "")])
        assert "?25l" not in raw_output(console)

    @pytest.mark.parametrize(
        ("width", "terminal", "use_ascii"),
        [(100, False, False), (24, True, False), (80, True, True), (12, False, True)],
    )
    def test_plain_header(self, width, terminal, use_ascii):
        console = make_console(width, terminal=terminal)
        show_banner(console, "2.5.0", dry_run=False, use_ascii=use_ascii)
        assert raw_output(console) == "sysupdate v2.5.0\n"

    def test_long_version_never_overlaps_knot(self):
        console = make_console(32, terminal=True)
        version = "2.5.1.dev8+g8b2d4a375.d20261219"
        show_banner(console, version, dry_run=False, use_ascii=False)
        assert raw_output(console) == f"sysupdate v{version}\n"

    def test_development_version_below_compact_knot(self, monkeypatch):
        monkeypatch.setenv("TERM", "xterm-256color")
        console = make_console(40, terminal=True)
        version = "2.5.1.dev8+g8b2d4a375.d20261219"
        show_banner(console, version, dry_run=False, use_ascii=False, animate=False)
        rows = console_text(console).splitlines()
        assert len(rows) == 7
        assert rows[2].endswith("sysupdate")
        assert rows[-1] == f"v{version}"
        assert all(cell_len(row) < 40 for row in rows)

    def test_dumb_terminal(self, monkeypatch):
        monkeypatch.setenv("TERM", "dumb")
        console = make_console(terminal=True)
        show_banner(console, "2.5.0", dry_run=False, use_ascii=False)
        assert raw_output(console) == "sysupdate v2.5.0\n"

    def test_dry_run_indicator(self):
        console = make_console()
        show_banner(console, "2.1.0", dry_run=True, use_ascii=True)
        assert "DRY RUN -- no changes will be made" in console_text(console)


class TestColorHelpers:
    """Shared color primitives."""

    def test_hex_to_rgb(self):
        assert hex_to_rgb("#22d3ee") == (34, 211, 238)
        assert hex_to_rgb("ffffff") == (255, 255, 255)


class TestSheenSweepLine:
    """Single-line sheen sweep."""

    def test_static_path_prints_segments(self):
        console = make_console()
        segments = [("✓ ", (74, 222, 128), "bold"), ("done", (226, 232, 240), "")]
        sheen_sweep_line(console, segments, indent=3)
        raw = raw_output(console)
        assert "✓ done" in ANSI_PATTERN.sub("", raw)
        assert "?25l" not in raw

    def test_animate_false_never_uses_live(self):
        console = make_console(terminal=True)
        sheen_sweep_line(console, [("hi", (255, 255, 255), "")], animate=False)
        assert "?25l" not in raw_output(console)
