"""Pacman package manager updater for Arch-based systems."""

import asyncio
import re
from collections.abc import Sequence

from sysupdate.utils import command_on_path
from sysupdate.utils.user_exec import sudo_prefix

from .base import (
    BaseUpdater,
    Package,
    PackageStatus,
    ProgressCallback,
    UpdatePhase,
    UpdateProgress,
    read_process_lines,
)

# checkupdates returns 2 when no updates, pacman -Qu returns 1; both return 0
# when updates are available.
_CHECK_EXIT_CODES = (0, 1, 2)
# A "pacman -Q" line has the package name and its version.
_QUERY_FIELDS = 2

# Progress allocation within the upgrade: downloads at 10%, installs 50%-100%.
_FOUND_PROGRESS = 0.05
_DOWNLOAD_PROGRESS = 0.1
_INSTALL_START = 0.5
# Minimum progress step worth reporting while installing.
_PROGRESS_REPORT_STEP = 0.01

_ARROW_LINE = re.compile(r"^(\S+)\s+(\S+)\s+->\s+(\S+)$")
_SIMPLE_LINE = re.compile(r"^(\S+)\s+(\S+)$")
_INSTALL_LINE = re.compile(
    r"^\((\d+)/(\d+)\)\s+(upgrading|installing|reinstalling)\s+(\S+)",
    re.IGNORECASE,
)
# Without a TTY pacman disables its progress bar and prints "upgrading foo..."
_PLAIN_INSTALL_LINE = re.compile(
    r"^(upgrading|installing|reinstalling)\s+(\S+?)\.\.\.$", re.IGNORECASE
)


def _parse_check_updates(output: str) -> list[Package]:
    """Parse ``checkupdates`` / ``pacman -Qu`` output into pending packages.

    Returns:
        Packages listed in the output.
    """
    packages: list[Package] = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        # checkupdates format: "package oldver -> newver"
        arrow_match = _ARROW_LINE.match(line)
        if arrow_match:
            packages.append(
                Package(
                    name=arrow_match.group(1),
                    old_version=arrow_match.group(2),
                    new_version=arrow_match.group(3),
                )
            )
            continue

        # pacman -Qu format: "package newver"
        simple_match = _SIMPLE_LINE.match(line)
        if simple_match:
            packages.append(
                Package(
                    name=simple_match.group(1),
                    new_version=simple_match.group(2),
                )
            )
    return packages


def _parse_query(output: str) -> dict[str, str]:
    """Parse ``pacman -Q`` output (``package version`` lines).

    Returns:
        Mapping of package name to installed version.
    """
    versions: dict[str, str] = {}
    for raw_line in output.splitlines():
        parts = raw_line.strip().split()
        if len(parts) >= _QUERY_FIELDS:
            versions[parts[0]] = parts[1]
    return versions


def _find_upgrade_error(lines: list[str]) -> str:
    """Return the last error-looking output line, or a generic message."""
    for line in reversed(lines):
        if "error" in line.lower() or "failed" in line.lower():
            return line
    return "pacman upgrade failed"


class _UpgradeProgress:
    """Turns ``pacman -Syu`` output lines into progress reports and packages."""

    def __init__(
        self,
        pending: list[Package],
        old_versions: dict[str, str],
        report: ProgressCallback,
    ) -> None:
        self.packages: list[Package] = []
        self._pending = pending
        self._pending_by_name = {p.name: p for p in pending}
        self._old_versions = old_versions
        self._report = report
        self._added: set[str] = set()
        self._last_progress = 0.0
        self._seen = 0

    def handle(self, line: str) -> bool:
        """Process one output line.

        Returns:
            True when pacman reported there is nothing to do.

        """
        lowered = line.lower()
        if "there is nothing to do" in lowered:
            self._report(
                UpdateProgress(
                    phase=UpdatePhase.COMPLETE,
                    progress=1.0,
                    message="All packages up to date",
                )
            )
            return True

        # Detect phase: ":: Retrieving packages..."
        if "retrieving packages" in lowered or "downloading" in lowered:
            self._report(
                UpdateProgress(
                    phase=UpdatePhase.DOWNLOADING,
                    progress=_DOWNLOAD_PROGRESS,
                    message="Downloading packages...",
                )
            )
            return False

        # Detect install phase: "(x/y) upgrading" or plain "upgrading pkg..."
        install_match = _INSTALL_LINE.search(line)
        if install_match:
            self._on_install(
                int(install_match.group(1)),
                int(install_match.group(2)),
                install_match.group(3),
                install_match.group(4),
            )
            return False

        plain_match = _PLAIN_INSTALL_LINE.match(line.strip())
        if plain_match:
            self._seen += 1
            self._on_install(
                self._seen,
                max(len(self._pending), self._seen),
                plain_match.group(1),
                plain_match.group(2),
            )
        return False

    def _on_install(
        self,
        current_idx: int,
        total_idx: int,
        action: str,
        pkg_name: str,
    ) -> None:
        """Report install progress and record upgraded packages."""
        action = action.lower()

        # Progress: 50-100% for install phase
        progress = _INSTALL_START + (current_idx / max(total_idx, 1)) * (
            1.0 - _INSTALL_START
        )
        if progress > self._last_progress + _PROGRESS_REPORT_STEP:
            self._last_progress = progress
            self._report(
                UpdateProgress(
                    phase=UpdatePhase.INSTALLING,
                    progress=progress,
                    total_packages=len(self._pending),
                    completed_packages=current_idx,
                    current_package=pkg_name,
                )
            )

        if action in ("upgrading", "reinstalling"):
            self._record(pkg_name)

    def _record(self, pkg_name: str) -> None:
        """Add the pending package matching ``pkg_name`` once."""
        matched_pkg = self._pending_by_name.get(pkg_name)
        if not matched_pkg:
            # Fallback: check if pkg_name starts with any pending name
            matched_pkg = next(
                (p for p in self._pending if pkg_name.startswith(p.name)), None
            )
        if matched_pkg and matched_pkg.name not in self._added:
            self._added.add(matched_pkg.name)
            self.packages.append(
                Package(
                    name=matched_pkg.name,
                    old_version=self._old_versions.get(matched_pkg.name, ""),
                    new_version=matched_pkg.new_version,
                    status=PackageStatus.COMPLETE,
                )
            )


class PacmanUpdater(BaseUpdater):
    """Updater for Pacman packages (Arch Linux, CachyOS, Manjaro, EndeavourOS, etc.)."""

    def __init__(self, extra_args: Sequence[str] = (), env: Sequence[str] = ()) -> None:
        super().__init__()
        self._extra_args = tuple(extra_args)
        # sudo resets the environment, so variables go through ``env``.
        self._env_prefix = ("env", *env) if env else ()

    @property
    def name(self) -> str:
        """Display name for this updater."""
        return "Pacman Packages"

    async def check_available(self) -> bool:
        """Check if Pacman is available on the system.

        Returns:
            True when pacman is on PATH.
        """
        return command_on_path("pacman")

    async def check_updates(self) -> list[Package]:
        """Check for available Pacman updates using pacman -Qu.

        Returns:
            Pending packages; empty when none are found or pacman is missing.
        """
        try:
            # Use checkupdates if available (pacman-contrib); it needs no root
            if command_on_path("checkupdates"):
                proc = await asyncio.create_subprocess_exec(
                    "checkupdates",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            else:
                # Fall back to pacman -Qu (may show stale results without -Sy)
                proc = await asyncio.create_subprocess_exec(
                    "pacman",
                    "-Qu",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )

            stdout, _ = await proc.communicate()

            if proc.returncode not in _CHECK_EXIT_CODES:
                return []
            packages = _parse_check_updates(stdout.decode())
        except FileNotFoundError:
            return []  # Package manager not installed
        except (OSError, UnicodeDecodeError) as e:
            if self._logger:
                self._logger.log(f"Error checking updates: {e}")
            return []
        return packages

    async def _get_current_versions(self, package_names: list[str]) -> dict[str, str]:
        """Get current installed versions for packages via pacman -Q.

        Returns:
            Mapping of package name to installed version; empty when pacman is missing.
        """
        if not package_names:
            return {}

        try:
            # Use -- separator to prevent option injection from package names
            proc = await asyncio.create_subprocess_exec(
                "pacman",
                "-Q",
                "--",
                *package_names,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await proc.communicate()
            versions = _parse_query(stdout.decode())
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
        """Run pacman -Syu command.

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
                        message="All packages up to date",
                    )
                )
                return [], True, ""

            report(
                UpdateProgress(
                    phase=UpdatePhase.CHECKING,
                    progress=_FOUND_PROGRESS,
                    message=f"Found {len(pending)} update(s)",
                )
            )

            # Current versions before the update, unless checkupdates gave them
            old_versions = {p.name: p.old_version for p in pending if p.old_version}
            missing_versions = [p.name for p in pending if not p.old_version]
            if missing_versions:
                old_versions.update(await self._get_current_versions(missing_versions))

            outcome = await self._stream_upgrade(pending, old_versions, report)
        except OSError as e:
            if self._logger:
                self._logger.log(f"Error: {e}")
            return [], False, str(e)
        return outcome

    async def _stream_upgrade(
        self,
        pending: list[Package],
        old_versions: dict[str, str],
        report: ProgressCallback,
    ) -> tuple[list[Package], bool, str]:
        """Run ``pacman -Syu --noconfirm`` and track its output.

        Returns:
            Tuple of (packages, success, error message).
        """
        self._process = await asyncio.create_subprocess_exec(
            *sudo_prefix(),
            *self._env_prefix,
            "pacman",
            "-Syu",
            "--noconfirm",
            "--color",
            "never",
            *self._extra_args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        stdout = self._process.stdout
        if not stdout:
            return [], False, "Failed to create subprocess stdout pipe"

        progress = _UpgradeProgress(pending, old_versions, report)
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
            return [], False, _find_upgrade_error(collected_output)
        return progress.packages, True, ""
