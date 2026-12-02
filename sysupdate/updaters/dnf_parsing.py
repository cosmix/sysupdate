"""DNF-specific progress tracking and output parsing."""

from __future__ import annotations

import re

from .base import Package, PackageStatus

# DNF-specific regex patterns
_DNF_PKG_PATTERN = re.compile(r"^(\S+)\.(\S+)\s+(\S+)\s+(\S+)")
_DNF_DOWNLOAD_PATTERN = re.compile(r"\((\d+)/(\d+)\):\s+(\S+)")
_DNF_UPGRADING_PATTERN = re.compile(r"^\s+Upgrading\s+:\s+(\S+)")
_DNF_COMPLETED_LINE_PATTERN = re.compile(r"^(Upgraded|Installed):")


def parse_dnf_check_output(output: str) -> list[Package]:
    """Parse DNF check-update output to extract package information.

    Looks for patterns like:
    - "package.arch    version    repository"

    Args:
        output: Raw DNF check-update output text

    Returns:
        List of Package objects

    """
    packages: dict[str, Package] = {}

    for line in output.splitlines():
        # Skip empty lines and metadata lines
        if not line.strip() or line.startswith("Last metadata"):
            continue

        # Skip header separator lines
        if line.strip().startswith("===") or line.strip().startswith("---"):
            continue

        # Check for package line format: package.arch version repository
        match = _DNF_PKG_PATTERN.match(line)
        if match:
            name, _arch, version, _repository = match.groups()
            # Store with original name (without arch), version is new_version
            packages[name] = Package(
                name=name,
                new_version=version,
                status=PackageStatus.PENDING,
            )

    return list(packages.values())


class DnfUpgradeProgressTracker:
    """Tracks progress during dnf upgrade by parsing output lines.

    This class encapsulates the state and logic for tracking DNF upgrade progress,
    parsing lines to detect downloads and installation phases.

    Progress is allocated as follows:
    - Downloading: 0-50%
    - Installing: 50-100%

    Handles edge cases:
    - Unknown total: Uses estimation based on seen package count
    - Multiple packages in transaction: Tracks progress through download/install phases
    """

    def __init__(self) -> None:
        """Initialize the progress tracker."""
        self.total_packages = 0
        self.download_count = 0
        self.install_count = 0
        self.current_package = ""
        self.last_progress = 0.0
        self._in_download_phase = False
        self._in_install_phase = False
        self._download_total = 0

    def parse_line(self, line: str) -> dict | None:
        """Parse a line of dnf output and return progress info if applicable.

        Args:
            line: A single line of dnf output.

        Returns:
            Dict with keys: phase, progress, current_package, total_packages,
            completed_packages, message. Returns None if no progress update.

        """
        # Each handler updates tracker state; the first one that has a progress
        # report to give wins, otherwise the line falls through to the next.
        return (
            self._on_download_header(line)
            or self._on_download(line)
            or self._on_transaction(line)
            or self._on_upgrading(line)
            or self._on_completed_line(line)
            or self._on_complete(line)
        )

    def _info(
        self,
        phase: str,
        progress: float,
        completed: int,
        current_package: str = "",
        message: str | None = None,
    ) -> dict:
        """Build a progress report dict.

        Returns:
            Progress report dict for the phase.
        """
        info: dict = {
            "phase": phase,
            "progress": progress,
            "current_package": current_package,
            "total_packages": self.total_packages,
            "completed_packages": completed,
        }
        if message is not None:
            info["message"] = message
        return info

    def _advance(self, phase: str, progress: float, completed: int) -> dict | None:
        """Report ``progress`` for the current package only if it moved forward.

        Returns:
            Progress report dict, or None when progress did not advance.
        """
        if progress <= self.last_progress:
            return None
        self.last_progress = progress
        return self._info(phase, progress, completed, self.current_package)

    def _on_download_header(self, line: str) -> dict | None:
        """Handle the "Downloading Packages:" header.

        Returns:
            Progress report dict, or None when the line produces no report.
        """
        if "Downloading Packages:" not in line:
            return None
        self._in_download_phase = True
        return self._info("downloading", 0.0, 0, message="Starting download...")

    def _on_download(self, line: str) -> dict | None:
        """Handle a download progress line such as ``(1/5): package-name``.

        Returns:
            Progress report dict, or None when the line produces no report.
        """
        download_match = _DNF_DOWNLOAD_PATTERN.search(line)
        if not download_match or not self._in_download_phase:
            return None
        current = int(download_match.group(1))
        total = int(download_match.group(2))

        # Extract package name from filename (e.g., package-1.0.rpm -> package)
        pkg_name = download_match.group(3).removesuffix(".rpm")
        # Remove version info - split on first dash if present
        if "-" in pkg_name:
            pkg_name = pkg_name.rsplit("-", 2)[0]

        self.download_count = current
        self._download_total = total
        self.total_packages = total
        self.current_package = pkg_name

        # Progress: downloading is 0-50%
        return self._advance("downloading", (current / total) * 0.5, current)

    def _on_transaction(self, line: str) -> dict | None:
        """Handle the start of the install phase ("Running transaction").

        "Upgrading" lines are not used for this: they also appear in the
        transaction summary before downloads.


        Returns:
            Progress report dict, or None when the line produces no report.
        """
        if "Running transaction" not in line or self._in_install_phase:
            return None
        self._in_install_phase = True
        # If we never tracked downloads, start at 50%
        self.last_progress = max(self.last_progress, 0.5)
        return self._info("installing", 0.5, 0, message="Installing packages...")

    def _on_upgrading(self, line: str) -> dict | None:
        """Track individual package upgrades during the transaction.

        The line format is ``  Upgrading : <package-version.arch>  N/M``.


        Returns:
            Progress report dict, or None when the line produces no report.
        """
        upgrading_match = _DNF_UPGRADING_PATTERN.search(line)
        if not upgrading_match or not self._in_install_phase:
            return None
        pkg_name = upgrading_match.group(1)
        # Remove version info from package name
        if "-" in pkg_name:
            pkg_name = pkg_name.rsplit("-", 2)[0]

        self.install_count += 1
        self.current_package = pkg_name

        if self.total_packages <= 0:
            return None
        # Progress: installing is 50-100%
        progress = 0.5 + (self.install_count / self.total_packages) * 0.5
        return self._advance("installing", progress, self.install_count)

    def _on_completed_line(self, line: str) -> dict | None:
        """Handle the ``Upgraded:`` / ``Installed:`` summary at the end.

        Returns:
            Progress report dict, or None when the line produces no report.
        """
        # If we haven't reached 100% yet, do so now
        if _DNF_COMPLETED_LINE_PATTERN.match(line) and self.last_progress < 1.0:
            self.last_progress = 0.99
            return self._info(
                "installing", 0.99, self.total_packages, message="Finalizing..."
            )
        return None

    def _on_complete(self, line: str) -> dict | None:
        """Handle the final "Complete!" line.

        Returns:
            Progress report dict, or None when the line produces no report.
        """
        if "Complete!" not in line:
            return None
        return self._info(
            "complete", 1.0, self.total_packages, message="Update complete"
        )
