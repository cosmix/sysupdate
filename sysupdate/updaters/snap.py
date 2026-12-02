"""Snap package manager updater."""

import asyncio
import re

from sysupdate.utils import command_on_path

from .base import (
    BaseUpdater,
    Package,
    PackageStatus,
    ProgressCallback,
    UpdatePhase,
    UpdateProgress,
    read_process_lines,
)

# Skip patterns for filtering system/core snaps that shouldn't be shown
SNAP_SKIP_PATTERNS = frozenset(
    [
        "snapd",
        "core",
        "core18",
        "core20",
        "core22",
        "core24",
        "bare",
        "gnome-",
        "gtk-common-themes",
    ]
)


# A "snap refresh --list" / "snap list" line has at least name and version.
_LIST_FIELDS = 2

# Progress allocation within the refresh.
_FOUND_PROGRESS = 0.05
# Minimum progress step worth reporting while downloading.
_PROGRESS_REPORT_STEP = 0.01

_NAMED_PERCENT = re.compile(r"(\S+)\s+(\d+)\s*%")
_PERCENT = re.compile(r"(\d+)\s*%")
_REFRESHED_LINE = re.compile(r"^(\S+)\s+\([^)]+\)\s+(\S+)\s+from\s+.+\s+refreshed")


def _is_system_snap(text: str) -> bool:
    """Return True for system/core snaps that shouldn't be shown."""
    return any(skip in text for skip in SNAP_SKIP_PATTERNS)


def _parse_refresh_list(output: str) -> list[Package]:
    """Parse ``snap refresh --list`` output into pending packages.

    Returns:
        Packages listed in the refresh output.
    """
    packages: list[Package] = []
    for line in output.splitlines():
        # Skip header line (Name Version Rev Size Publisher Notes)
        if line.startswith("Name") or not line.strip():
            continue

        # Skip "All snaps up to date" message and system snaps
        if "All snaps up to date" in line or _is_system_snap(line):
            continue

        parts = line.split()
        if len(parts) >= _LIST_FIELDS:
            packages.append(
                Package(name=parts[0].strip(), new_version=parts[1].strip())
            )
    return packages


def _parse_installed(output: str, package_names: list[str]) -> dict[str, str]:
    """Parse ``snap list`` output into versions of ``package_names``.

    Returns:
        Mapping of package name to installed version.
    """
    name_set = set(package_names)
    versions: dict[str, str] = {}
    for line in output.splitlines():
        if line.startswith("Name") or not line.strip():
            continue
        parts = line.split()
        if len(parts) >= _LIST_FIELDS and parts[0].strip() in name_set:
            versions[parts[0].strip()] = parts[1].strip()
    return versions


def _find_refresh_error(lines: list[str]) -> str:
    """Return the last error-looking output line, or a generic message."""
    for line in reversed(lines):
        if "error" in line.lower():
            return line
    return "snap refresh failed"


class _RefreshProgress:
    """Turns ``snap refresh`` output lines into progress reports and packages."""

    def __init__(
        self,
        total_snaps: int,
        old_versions: dict[str, str],
        report: ProgressCallback,
    ) -> None:
        self.packages: list[Package] = []
        self._total_snaps = total_snaps
        self._old_versions = old_versions
        self._report = report
        self._completed = 0
        self._current_snap = ""
        self._last_progress = 0.0

    def handle(self, line: str) -> bool:
        """Process one output line.

        Returns:
            True when snap reported that everything is up to date.

        """
        if "All snaps up to date" in line:
            self._report(
                UpdateProgress(
                    phase=UpdatePhase.COMPLETE,
                    progress=1.0,
                    message="All snaps up to date",
                )
            )
            return True

        self._on_percent(line)
        self._on_refreshed(line)
        return False

    def _percent(self, line: str) -> int | None:
        """Extract a download percentage, tracking the snap it belongs to.

        Returns:
            Download percentage, or None when the line has none.
        """
        named = _NAMED_PERCENT.search(line)
        if named:
            if not _is_system_snap(named.group(1)):
                self._current_snap = named.group(1)
            return int(named.group(2))
        # Fallback: just percentage
        plain = _PERCENT.search(line)
        return int(plain.group(1)) if plain else None

    def _on_percent(self, line: str) -> None:
        """Report download progress from a percentage in the line."""
        pct = self._percent(line)
        if pct is None:
            return
        progress = (self._completed + (pct / 100.0)) / max(self._total_snaps, 1)
        if progress > self._last_progress + _PROGRESS_REPORT_STEP:
            self._last_progress = progress
            self._report(
                UpdateProgress(
                    phase=UpdatePhase.DOWNLOADING,
                    progress=progress,
                    total_packages=self._total_snaps,
                    completed_packages=self._completed,
                    current_package=self._current_snap,
                )
            )

    def _on_refreshed(self, line: str) -> None:
        """Record a snap from a ``<name> (<channel>) <version> ... refreshed`` line."""
        match = _REFRESHED_LINE.match(line)
        if not match or _is_system_snap(match.group(1)):
            return
        snap_name = match.group(1)
        self._completed += 1
        self._current_snap = snap_name
        self.packages.append(
            Package(
                name=snap_name,
                old_version=self._old_versions.get(snap_name, ""),
                new_version=match.group(2),
                status=PackageStatus.COMPLETE,
            )
        )
        progress = self._completed / max(self._total_snaps, 1)
        self._last_progress = max(self._last_progress, progress)
        self._report(
            UpdateProgress(
                phase=UpdatePhase.INSTALLING,
                progress=progress,
                total_packages=self._total_snaps,
                completed_packages=self._completed,
                current_package=snap_name,
            )
        )


class SnapUpdater(BaseUpdater):
    """Updater for Snap packages."""

    @property
    def name(self) -> str:
        """Display name for this updater."""
        return "Snap Packages"

    async def check_available(self) -> bool:
        """Check if Snap is available.

        Returns:
            True when snap is on PATH.
        """
        return command_on_path("snap")

    async def check_updates(self) -> list[Package]:
        """Check for available Snap updates using snap refresh --list.

        Returns:
            Pending packages; empty when none are found or snap is missing.
        """
        try:
            proc = await asyncio.create_subprocess_exec(
                "snap",
                "refresh",
                "--list",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await proc.communicate()
            packages = _parse_refresh_list(stdout.decode())
        except FileNotFoundError:
            return []  # Package manager not installed
        except (OSError, UnicodeDecodeError) as e:
            if self._logger:
                self._logger.log(f"Error checking updates: {e}")
            return []
        return packages

    async def _get_current_versions(self, package_names: list[str]) -> dict[str, str]:
        """Get current installed versions for packages via snap list.

        Returns:
            Mapping of package name to installed version; empty when snap is missing.
        """
        try:
            proc = await asyncio.create_subprocess_exec(
                "snap",
                "list",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await proc.communicate()
            versions = _parse_installed(stdout.decode(), package_names)
        except FileNotFoundError:
            return {}  # Package manager not installed
        except (OSError, UnicodeDecodeError) as e:
            if self._logger:
                self._logger.log(f"Error getting current versions: {e}")
            return {}
        return versions

    async def _do_upgrade(
        self,
        report: ProgressCallback,
    ) -> tuple[list[Package], bool, str]:
        """Run snap refresh command.

        Returns:
            Tuple of (packages, success, error message).
        """
        try:
            # First check what updates are available
            pending = await self.check_updates()
            if not pending:
                report(
                    UpdateProgress(
                        phase=UpdatePhase.COMPLETE,
                        progress=1.0,
                        message="All snaps up to date",
                    )
                )
                return [], True, ""

            # Report progress after finding updates (still in checking phase)
            report(
                UpdateProgress(
                    phase=UpdatePhase.CHECKING,
                    progress=_FOUND_PROGRESS,
                    message=f"Found {len(pending)} update(s)",
                )
            )

            # Get current versions before update
            old_versions = await self._get_current_versions([p.name for p in pending])
            outcome = await self._stream_refresh(len(pending), old_versions, report)
        except OSError as e:
            if self._logger:
                self._logger.log(f"Error: {e}")
            return [], False, str(e)
        return outcome

    async def _stream_refresh(
        self,
        total_snaps: int,
        old_versions: dict[str, str],
        report: ProgressCallback,
    ) -> tuple[list[Package], bool, str]:
        """Run ``snap refresh`` and track its output.

        Returns:
            Tuple of (packages, success, error message).
        """
        self._process = await asyncio.create_subprocess_exec(
            "snap",
            "refresh",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        stdout = self._process.stdout
        if not stdout:
            return [], False, "Failed to create subprocess stdout pipe"

        progress = _RefreshProgress(total_snaps, old_versions, report)
        collected_output: list[str] = []
        async for line in read_process_lines(stdout):
            collected_output.append(line)
            if self._logger:
                self._logger.log(line)
            if progress.handle(line):
                await self._process.wait()
                return [], True, ""

        await self._process.wait()
        if self._process.returncode != 0:
            return [], False, _find_refresh_error(collected_output)
        return progress.packages, True, ""
