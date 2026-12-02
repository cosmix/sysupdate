"""Self-update functionality for sysupdate."""

from __future__ import annotations

from typing import NamedTuple

from rich.console import Console
from rich.markup import escape
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.text import Text

from sysupdate import __version__
from sysupdate.banner import (
    DEFAULT_ACCENT,
    ERROR_STYLE,
    SUCCESS_STYLE,
    WARNING_STYLE,
    gradient_rule,
)
from sysupdate.summary import version_diff_text
from sysupdate.ui import GradientBarColumn

from .binary import (
    can_write_to_path,
    get_architecture,
    get_binary_path,
    get_expected_asset_name,
    replace_binary,
)
from .github import (
    GITHUB_API_BASE,
    REPO_NAME,
    REPO_OWNER,
    GitHubClient,
    Release,
    ReleaseAsset,
)
from .updater import UPDATE_ERRORS, SelfUpdater, UpdateCheckResult, UpdateResult

__all__ = [
    "GITHUB_API_BASE",
    "REPO_NAME",
    "REPO_OWNER",
    "GitHubClient",
    "Release",
    "ReleaseAsset",
    "SelfUpdater",
    "UpdateCheckResult",
    "UpdateResult",
    "can_write_to_path",
    "get_architecture",
    "get_binary_path",
    "get_expected_asset_name",
    "replace_binary",
    "run_self_update",
]


_RULE_WIDTH = 48
_PROGRESS_BAR_WIDTH = 24
_PROGRESS_DESCRIPTION_WIDTH = 28


class _Glyphs(NamedTuple):
    """Console symbols, with ASCII fallbacks for non-UTF-8 terminals."""

    use_ascii: bool
    sep: str
    arrow: str
    check: str
    cross: str
    up: str

    @classmethod
    def for_console(cls, console: Console) -> _Glyphs:
        """Pick Unicode or ASCII symbols from the console encoding.

        Returns:
            Glyph set using ASCII symbols when the console is not UTF-capable.
        """
        use_ascii = "utf" not in (console.encoding or "").lower()
        return cls(
            use_ascii=use_ascii,
            sep="|" if use_ascii else "·",
            arrow="->" if use_ascii else "→",
            check="+" if use_ascii else "✓",
            cross="x" if use_ascii else "✗",
            up="^" if use_ascii else "⬆",
        )


def _version_arrow(old: str, new: str, arrow: str, accent: str) -> Text:
    """Render 'vOLD → vNEW' with only the changed part of NEW highlighted.

    Returns:
        Rich Text containing the styled version arrow.
    """
    line = Text()
    line.append(f"v{old}", style="dim")
    line.append(f" {arrow} ", style=accent)
    line.append("v", style="bold white")
    line.append_text(version_diff_text(old, new))
    return line


def _report_check(
    console: Console,
    glyphs: _Glyphs,
    check_result: UpdateCheckResult,
    *,
    check_only: bool,
) -> int | None:
    """Print the update-check outcome.

    Returns:
        An exit code when the run ends here, None when the update should proceed.

    """
    if check_result.error_message:
        console.print(
            f"  [bold {ERROR_STYLE}]{glyphs.cross}[/] "
            f"{escape(check_result.error_message)}"
        )
        return 1

    if not check_result.update_available:
        console.print(
            f"  [bold {SUCCESS_STYLE}]{glyphs.check}[/] Up to date"
            f" [dim]{glyphs.sep} v{check_result.current_version}"
            " is the latest version[/]"
        )
        console.print()
        return 0

    latest = check_result.latest_version or ""
    console.print(f"  [bold {WARNING_STYLE}]{glyphs.up} Update available[/]")
    version_line = Text("  ")
    version_line.append_text(
        _version_arrow(
            check_result.current_version, latest, glyphs.arrow, DEFAULT_ACCENT
        )
    )
    console.print(version_line)
    console.print()

    if check_only:
        console.print(
            "  [dim]Run[/] [bold]sysupdate self-update[/] [dim]to install the update[/]"
        )
        console.print()
        return 0

    return None


async def _install_with_progress(
    console: Console,
    glyphs: _Glyphs,
    updater: SelfUpdater,
    check_result: UpdateCheckResult,
) -> UpdateResult | None:
    """Run the update behind a progress bar; None when it cannot proceed.

    Returns:
        The update result, or None when no release is known or the update
        raised an update error.
    """
    release = check_result.release
    if release is None:
        console.print(
            f"  [bold {ERROR_STYLE}]{glyphs.cross}[/] No release information available"
        )
        return None
    spinner = "line" if glyphs.use_ascii else "dots"
    with Progress(
        TextColumn("  "),
        SpinnerColumn(spinner_name=spinner, style=DEFAULT_ACCENT),
        TextColumn("{task.description}"),
        GradientBarColumn(bar_width=_PROGRESS_BAR_WIDTH, use_ascii=glyphs.use_ascii),
        TextColumn("[progress.percentage]{task.percentage:>3.0f}%"),
        console=console,
    ) as progress:
        task = progress.add_task("[dim]starting[/]".ljust(34), total=100)

        def progress_callback(message: str, percent: float) -> None:
            """Update progress bar with status and percentage."""
            width = _PROGRESS_DESCRIPTION_WIDTH
            desc = f"[dim]{message[:width]:<{width}}[/]"
            progress.update(task, completed=percent, description=desc)

        try:
            return await updater.perform_update(
                current_version=check_result.current_version,
                release=release,
                progress_callback=progress_callback,
            )
        except UPDATE_ERRORS as e:
            console.print(
                f"\n  [bold {ERROR_STYLE}]{glyphs.cross} Update failed[/]"
                f" [dim]{glyphs.sep}[/] {escape(str(e))}"
            )
            return None


def _report_update(
    console: Console, glyphs: _Glyphs, update_result: UpdateResult
) -> int:
    """Print the update outcome and return the exit code.

    Returns:
        Exit code: 0 when the update succeeded, 1 otherwise.
    """
    console.print()
    if update_result.success:
        done = Text("  ")
        done.append(f"{glyphs.check} Updated ", style=f"bold {SUCCESS_STYLE}")
        done.append_text(
            _version_arrow(
                update_result.old_version,
                update_result.new_version,
                glyphs.arrow,
                DEFAULT_ACCENT,
            )
        )
        console.print(done)
        console.print()
        console.print(gradient_rule(_RULE_WIDTH, use_ascii=glyphs.use_ascii, indent=2))
        console.print()
        return 0
    console.print(
        f"  [bold {ERROR_STYLE}]{glyphs.cross} Update failed[/]"
        f" [dim]{glyphs.sep}[/] {escape(update_result.error_message)}"
    )
    console.print()
    return 1


async def run_self_update(*, check_only: bool = False) -> int:
    """Run self-update process with Rich CLI output.

    Args:
        check_only: If True, only check for updates without installing

    Returns:
        Exit code: 0 for success, 1 for error

    """
    console = Console()
    glyphs = _Glyphs.for_console(console)
    updater = SelfUpdater()

    console.print()
    console.print(gradient_rule(_RULE_WIDTH, use_ascii=glyphs.use_ascii, indent=2))
    console.print()
    console.print(
        f"  [bold]self-update[/] [dim]{glyphs.sep} Checking for new releases[/]"
    )
    console.print()

    try:
        check_result = await updater.check_for_update(__version__)
    except UPDATE_ERRORS as e:
        console.print(
            f"  [bold {ERROR_STYLE}]{glyphs.cross} Update check failed[/]"
            f" [dim]{glyphs.sep}[/] {escape(str(e))}"
        )
        return 1

    exit_code = _report_check(console, glyphs, check_result, check_only=check_only)
    if exit_code is not None:
        return exit_code

    update_result = await _install_with_progress(console, glyphs, updater, check_result)
    if update_result is None:
        return 1
    return _report_update(console, glyphs, update_result)
