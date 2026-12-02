"""Flatpak package manager updater."""

import asyncio
import os
import re

from sysupdate.utils import command_on_path
from sysupdate.utils.parsing import clean_flatpak_ref, parse_flatpak_output

from .base import (
    BaseUpdater,
    Package,
    ProgressCallback,
    UpdatePhase,
    UpdateProgress,
    read_process_lines,
)

# Skip patterns for filtering runtime/extension packages
FLATPAK_SKIP_PATTERNS = frozenset(
    [
        "Locale",
        "Extension",
        "Platform",
        "GL.",
        "Sdk",
        "Runtime",
    ]
)


# Minimum progress step worth reporting while downloading.
_PROGRESS_REPORT_STEP = 0.01
# An app being installed counts as half done until its completion line.
_INSTALLING_FRACTION = 0.5
# A check-update line has the ref and the branch, tab-separated.
_REMOTE_LS_FIELDS = 2

_NUMBERED_LINE = re.compile(r"^\s*(\d+)\.\s+(\S+)")
_PERCENT = re.compile(r"(\d+)\s*%")
_DOWNLOAD_APP = re.compile(r"(?:Downloading|Fetching)\s+(\S+)")
_ACTION_APP = re.compile(r"(?:Installing|Updating|Deploying)\s+(\S+)")
_COMPLETION_MARKERS = ("done", "installed", "updated")


def _is_skipped(text: str) -> bool:
    """Return True for runtime/extension refs that are not user-facing apps."""
    return any(skip in text for skip in FLATPAK_SKIP_PATTERNS)


def _no_progress_bar_env() -> dict[str, str]:
    """Return the environment with Flatpak's interactive progress bar disabled."""
    env = os.environ.copy()
    env["FLATPAK_TTY_MODE"] = "none"
    return env


class _UpgradeProgress:
    """Turns ``flatpak update`` output lines into progress reports."""

    def __init__(self, report: ProgressCallback) -> None:
        self._report = report
        self._total_apps = 0
        self._completed = 0
        self._current_app = ""
        self._last_progress = 0.0

    def handle(self, line: str) -> bool:
        """Process one output line.

        Returns:
            True when flatpak reported there is nothing to do.

        """
        if "Nothing to do" in line:
            self._report(
                UpdateProgress(
                    phase=UpdatePhase.COMPLETE,
                    progress=1.0,
                    message="Already up to date",
                )
            )
            return True

        self._count_total(line)
        self._on_download(line)
        self._on_action(line)
        self._on_completion(line)
        return False

    def _emit(self, phase: UpdatePhase, progress: float) -> None:
        """Report ``progress`` with the current app and counters."""
        self._report(
            UpdateProgress(
                phase=phase,
                progress=progress,
                total_packages=self._total_apps,
                completed_packages=self._completed,
                current_package=self._current_app,
            )
        )

    def _count_total(self, line: str) -> None:
        """Count apps from the numbered transaction list (skipping runtimes)."""
        match = _NUMBERED_LINE.match(line)
        if match and not _is_skipped(match.group(2)):
            self._total_apps += 1

    def _on_download(self, line: str) -> None:
        """Report download progress from a percentage in the line."""
        match = _PERCENT.search(line)
        if not match:
            return
        pct = int(match.group(1))

        # Try to extract current app name
        app_match = _DOWNLOAD_APP.search(line)
        if app_match:
            self._current_app = clean_flatpak_ref(app_match.group(1))

        # Calculate overall progress
        if self._total_apps > 0:
            progress = (self._completed + pct / 100.0) / self._total_apps
        else:
            progress = pct / 100.0

        if progress > self._last_progress + _PROGRESS_REPORT_STEP:
            self._last_progress = progress
            self._emit(UpdatePhase.DOWNLOADING, progress)

    def _on_action(self, line: str) -> None:
        """Detect installation/updating actions on an app."""
        match = _ACTION_APP.search(line)
        if not match or _is_skipped(match.group(1)):
            return
        self._current_app = clean_flatpak_ref(match.group(1))
        progress = (self._completed + _INSTALLING_FRACTION) / max(self._total_apps, 1)
        self._emit(UpdatePhase.INSTALLING, progress)

    def _on_completion(self, line: str) -> None:
        """Count a completed app."""
        lowered = line.lower()
        if any(marker in lowered for marker in _COMPLETION_MARKERS) and not (
            _is_skipped(line)
        ):
            self._completed += 1
            self._emit(
                UpdatePhase.INSTALLING, self._completed / max(self._total_apps, 1)
            )


class FlatpakUpdater(BaseUpdater):
    """Updater for Flatpak applications."""

    @property
    def name(self) -> str:
        """Display name for this updater."""
        return "Flatpak Apps"

    async def check_available(self) -> bool:
        """Check if Flatpak is available.

        Returns:
            True when flatpak is on PATH.
        """
        return command_on_path("flatpak")

    async def check_updates(self) -> list[Package]:
        """Check for available Flatpak updates.

        Returns:
            Pending packages; empty when none are found or Flatpak is missing.
        """
        packages: list[Package] = []

        try:
            proc = await asyncio.create_subprocess_exec(
                "flatpak",
                "remote-ls",
                "--updates",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await proc.communicate()

            for line in stdout.decode().splitlines():
                # Skip technical entries
                if _is_skipped(line):
                    continue

                parts = line.split("\t")
                if len(parts) >= _REMOTE_LS_FIELDS:
                    packages.append(
                        Package(
                            name=clean_flatpak_ref(parts[0].strip()),
                            new_version=parts[1].strip(),
                        )
                    )
        except FileNotFoundError:
            return []  # Package manager not installed
        except (OSError, UnicodeDecodeError) as e:
            if self._logger:
                self._logger.log(f"Error checking updates: {e}")
            return []

        return packages

    async def _do_upgrade(
        self,
        report: ProgressCallback,
    ) -> tuple[list[Package], bool, str]:
        """Run flatpak update command.

        Returns:
            Tuple of (packages, success, error message).
        """
        try:
            outcome = await self._stream_update(report)
        except OSError as e:
            if self._logger:
                self._logger.log(f"Error: {e}")
            return [], False, str(e)
        return outcome

    async def _stream_update(
        self,
        report: ProgressCallback,
    ) -> tuple[list[Package], bool, str]:
        r"""Run ``flatpak update -y`` and track its output.

        Flatpak uses carriage returns for in-place progress updates,
        so we use read_process_lines which handles both \n and \r.


        Returns:
            Tuple of (packages, success, error message).
        """
        self._process = await asyncio.create_subprocess_exec(
            "flatpak",
            "update",
            "-y",
            "--noninteractive",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=_no_progress_bar_env(),
        )
        stdout = self._process.stdout
        if not stdout:
            return [], False, "Failed to create subprocess stdout pipe"

        progress = _UpgradeProgress(report)
        collected_output: list[str] = []
        async for line in read_process_lines(stdout):
            # Log all lines for final parsing
            collected_output.append(line)
            if self._logger:
                self._logger.log(line)
            if progress.handle(line):
                await self._process.wait()
                return [], True, ""

        await self._process.wait()
        if self._process.returncode != 0:
            error_msg = next(
                (
                    line
                    for line in reversed(collected_output)
                    if "error" in line.lower()
                ),
                "flatpak update failed",
            )
            return [], False, error_msg

        # Parse final package list
        return parse_flatpak_output("\n".join(collected_output)), True, ""
