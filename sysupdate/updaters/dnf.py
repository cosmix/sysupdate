"""DNF package manager updater."""

import asyncio
import re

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

# A check-update line has name.arch, version and repository.
_CHECK_UPDATE_FIELDS = 3
# A "list installed" line has at least name.arch and version.
_INSTALLED_FIELDS = 2

# Progress allocation within the upgrade: downloads fill 10%-50%, installs 50%-100%.
_FOUND_PROGRESS = 0.05
_DOWNLOAD_START = 0.1
_DOWNLOAD_SPAN = 0.4
_INSTALL_START = 0.5
# Minimum progress step worth reporting while downloading.
_DOWNLOAD_REPORT_STEP = 0.01

_DOWNLOAD_LINE = re.compile(r"\((\d+)/(\d+)\):\s*(\S+)\s+(\d+)\s*%")
_COMPLETED_LINE = re.compile(r"^(Upgraded|Installed):\s+(\S+)")
_NAME_BEFORE_VERSION = re.compile(r"^(.+?)-[0-9]")


def _parse_check_update(output: str) -> list[Package]:
    """Parse ``dnf check-update`` output (``package.arch  version  repository``).

    Returns:
        Packages listed in the check-update output.
    """
    packages: list[Package] = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        # Skip informational lines (last metadata check, etc.)
        if "Last metadata expiration" in line or "Metadata cache created" in line:
            continue

        parts = line.split()
        if len(parts) >= _CHECK_UPDATE_FIELDS:
            # Package name may include arch suffix like "package.x86_64"
            packages.append(
                Package(name=parts[0].strip(), new_version=parts[1].strip())
            )
    return packages


def _parse_installed(output: str, package_names: list[str]) -> dict[str, str]:
    """Parse ``dnf list installed`` output into versions of ``package_names``.

    Returns:
        Mapping of package name to installed version.
    """
    full_names = set(package_names)
    base_names = {pkg.split(".")[0] for pkg in package_names}
    versions: dict[str, str] = {}

    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        # Skip informational lines
        if "Installed Packages" in line or "Last metadata" in line:
            continue

        parts = line.split()
        if len(parts) >= _INSTALLED_FIELDS:
            name = parts[0].strip()
            # Match against the full name (with arch suffix) or base name
            if name in full_names or name.split(".")[0] in base_names:
                versions[name] = parts[1].strip()
    return versions


def _find_upgrade_error(lines: list[str], dnf_command: str) -> str:
    """Return the last error-looking output line, or a generic message."""
    for line in reversed(lines):
        if "error" in line.lower() or "failed" in line.lower():
            return line
    return f"{dnf_command} upgrade failed"


class _UpgradeProgress:
    """Turns ``dnf upgrade`` output lines into progress reports and packages."""

    def __init__(
        self,
        pending: list[Package],
        old_versions: dict[str, str],
        report: ProgressCallback,
    ) -> None:
        self.packages: list[Package] = []
        self._pending = pending
        self._old_versions = old_versions
        self._report = report
        self._total_packages = len(pending)
        self._completed = 0
        self._current_package = ""
        self._last_progress = 0.0
        self._downloading = False

    def handle(self, line: str) -> bool:
        """Process one output line.

        Returns:
            True when dnf reported there is nothing to do.

        """
        if "Nothing to do" in line:
            self._report(
                UpdateProgress(
                    phase=UpdatePhase.COMPLETE,
                    progress=1.0,
                    message="All packages up to date",
                )
            )
            return True

        # Detect phase transitions
        if "Downloading Packages:" in line:
            self._downloading = True
            self._report(
                UpdateProgress(
                    phase=UpdatePhase.DOWNLOADING,
                    progress=_DOWNLOAD_START,
                    message="Downloading packages...",
                )
            )
        elif "Installing:" in line or "Upgrading:" in line:
            self._downloading = False
            self._report(
                UpdateProgress(
                    phase=UpdatePhase.INSTALLING,
                    progress=_INSTALL_START,
                    message="Installing packages...",
                )
            )
        else:
            self._on_download_line(line)
            self._on_completed_line(line)
        return False

    def _on_download_line(self, line: str) -> None:
        """Report download progress for ``(n/m): file  pct%`` lines."""
        match = _DOWNLOAD_LINE.search(line)
        if not match or not self._downloading:
            return
        current_idx = int(match.group(1))
        total_idx = int(match.group(2))
        pct = int(match.group(4))

        # Extract package name from filename
        name_match = _NAME_BEFORE_VERSION.match(match.group(3))
        if name_match:
            self._current_package = name_match.group(1)

        fraction = (current_idx - 1 + pct / 100.0) / max(total_idx, 1)
        progress = _DOWNLOAD_START + fraction * _DOWNLOAD_SPAN
        if progress > self._last_progress + _DOWNLOAD_REPORT_STEP:
            self._last_progress = progress
            self._report(
                UpdateProgress(
                    phase=UpdatePhase.DOWNLOADING,
                    progress=progress,
                    total_packages=self._total_packages,
                    completed_packages=self._completed,
                    current_package=self._current_package,
                )
            )

    def _find_pending(self, pkg_name: str) -> Package | None:
        """Find the pending package a completion line refers to.

        Returns:
            The matching pending Package, or None when none matches.
        """
        return next(
            (
                p
                for p in self._pending
                if p.name.startswith(pkg_name) or pkg_name in p.name
            ),
            None,
        )

    def _on_completed_line(self, line: str) -> None:
        """Record a package from an ``Upgraded:`` / ``Installed:`` line."""
        match = _COMPLETED_LINE.search(line)
        if not match:
            return
        full_name = match.group(2)
        name_match = _NAME_BEFORE_VERSION.match(full_name)
        matched_pkg = self._find_pending(
            name_match.group(1) if name_match else full_name
        )
        if matched_pkg is None:
            return

        self._completed += 1
        self._current_package = matched_pkg.name
        self.packages.append(
            Package(
                name=matched_pkg.name,
                old_version=self._old_versions.get(matched_pkg.name, ""),
                new_version=matched_pkg.new_version,
                status=PackageStatus.COMPLETE,
            )
        )
        progress = _INSTALL_START + (self._completed / max(self._total_packages, 1)) * (
            1.0 - _INSTALL_START
        )
        self._last_progress = max(self._last_progress, progress)
        self._report(
            UpdateProgress(
                phase=UpdatePhase.INSTALLING,
                progress=progress,
                total_packages=self._total_packages,
                completed_packages=self._completed,
                current_package=self._current_package,
            )
        )


class DnfUpdater(BaseUpdater):
    """Updater for DNF packages."""

    def __init__(self) -> None:
        super().__init__()
        self._dnf_command: str = "dnf"

    @property
    def name(self) -> str:
        """Display name for this updater."""
        return "DNF Packages"

    async def check_available(self) -> bool:
        """Check if DNF is available (prefers dnf5 over dnf).

        Returns:
            True when dnf5 or dnf is installed.
        """
        if command_on_path("dnf5"):
            self._dnf_command = "dnf5"
            return True
        if command_on_path("dnf"):
            self._dnf_command = "dnf"
            return True
        return False

    async def check_updates(self) -> list[Package]:
        """Check for available DNF updates using dnf check-update.

        Returns:
            Pending packages; empty when none are found or DNF is missing.
        """
        try:
            proc = await asyncio.create_subprocess_exec(
                self._dnf_command,
                "check-update",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await proc.communicate()

            # DNF returns exit code 100 when updates are available, 0 when none
            # Both are "success" states for our purposes
            if proc.returncode not in (0, 100):
                return []
            packages = _parse_check_update(stdout.decode())
        except FileNotFoundError:
            return []  # Package manager not installed
        except (OSError, UnicodeDecodeError) as e:
            if self._logger:
                self._logger.log(f"Error checking updates: {e}")
            return []
        return packages

    async def _get_current_versions(self, package_names: list[str]) -> dict[str, str]:
        """Get current installed versions for packages via dnf list installed.

        Returns:
            Mapping of package name to installed version; empty when DNF is missing.
        """
        try:
            proc = await asyncio.create_subprocess_exec(
                self._dnf_command,
                "list",
                "installed",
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
        """Run dnf upgrade command.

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
        """Run ``dnf upgrade -y`` and track its output.

        Returns:
            Tuple of (packages, success, error message).
        """
        self._process = await asyncio.create_subprocess_exec(
            *sudo_prefix(),
            self._dnf_command,
            "upgrade",
            "-y",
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
            return [], False, _find_upgrade_error(collected_output, self._dnf_command)
        return progress.packages, True, ""
