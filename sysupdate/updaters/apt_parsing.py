"""APT-specific progress tracking for upgrade and update operations."""

from __future__ import annotations

import re

# Precompiled regex patterns for APT upgrade progress tracking
_COUNT_PATTERN = re.compile(r"(\d+)\s+upgraded")
_GET_PATTERN = re.compile(r"Get:(\d+)\s+\S+\s+(\S+)\s+")
_UNPACK_SIMPLE_PATTERN = re.compile(r"Unpacking\s+(\S+)")
_SETUP_SIMPLE_PATTERN = re.compile(r"Setting up\s+(\S+)")
_TRIGGER_PATTERN = re.compile(r"Processing triggers for\s+(\S+)")


class AptUpgradeProgressTracker:
    """Tracks progress during apt upgrade by parsing output lines.

    This class encapsulates the state and logic for tracking APT upgrade progress,
    parsing lines to detect downloads, unpacking, and installation phases.

    Progress is allocated as follows:
    - Normal mode: Downloading 0-50%, Installing 50-100%
    - Cache mode (no downloads): Unpacking 0-50%, Installing 50-100%

    Handles edge cases:
    - Unknown total: Uses estimation based on seen package count
    - Cached packages: Detects when packages are installed from cache
    """

    def __init__(self) -> None:
        """Initialize the progress tracker."""
        self.total_packages = 0
        self.download_count = 0
        self.install_count = 0
        self.unpack_count = 0
        self.current_package = ""
        self.last_progress = 0.0
        self._is_up_to_date = False
        self._pending_downloads: list[str] = []  # Track downloads before total known
        self._using_cache = False  # True if packages come from cache (no downloads)
        self._first_unpack_seen = False

    def parse_line(self, line: str) -> dict | None:
        """Parse a line of apt output and return progress info if applicable.

        Args:
            line: A single line of apt output.

        Returns:
            Dict with keys: phase, progress, current_package, total_packages,
            completed_packages, message. Returns None if no progress update.

        """
        # Each handler updates tracker state; the first one that has a progress
        # report to give wins, otherwise the line falls through to the next.
        return (
            self._on_summary(line)
            or self._on_up_to_date(line)
            or self._on_download(line)
            or self._on_unpack(line)
            or self._on_setup(line)
            or self._on_trigger(line)
        )

    def _report(
        self,
        progress: float,
        phase: str,
        completed: int,
        total: int | None = None,
        message: str | None = None,
    ) -> dict | None:
        """Record ``progress`` and build the report, or None if it did not advance.

        Returns:
            Progress report dict, or None when progress did not advance.
        """
        if progress <= self.last_progress:
            return None
        self.last_progress = progress
        info: dict = {
            "phase": phase,
            "progress": progress,
            "current_package": self.current_package,
            "total_packages": self.total_packages if total is None else total,
            "completed_packages": completed,
        }
        if message is not None:
            info["message"] = message
        return info

    def _on_summary(self, line: str) -> dict | None:
        """Handle the summary line carrying the total package count.

        Returns:
            Progress report dict, or None when the line produces no report.
        """
        count_match = _COUNT_PATTERN.search(line)
        if not count_match:
            return None
        new_total = int(count_match.group(1))
        if new_total <= 0:
            return None
        self.total_packages = new_total
        # If we had pending downloads, recalculate and report progress
        if not self._pending_downloads:
            return None
        self.download_count = len(self._pending_downloads)
        progress = (self.download_count / self.total_packages) * 0.5
        return self._report(progress, "downloading", self.download_count)

    def _on_up_to_date(self, line: str) -> dict | None:
        """Handle the "already up to date" message.

        Returns:
            Progress report dict, or None when the line produces no report.
        """
        if "up to date" not in line.lower():
            return None
        self._is_up_to_date = True
        return {
            "phase": "complete",
            "progress": 1.0,
            "message": "Already up to date",
        }

    def _on_download(self, line: str) -> dict | None:
        """Track download progress via ``Get:`` lines.

        Returns:
            Progress report dict, or None when the line produces no report.
        """
        get_match = _GET_PATTERN.match(line)
        if not get_match:
            return None
        pkg_num = int(get_match.group(1))
        self.download_count = pkg_num
        self.current_package = get_match.group(2).split(":")[0]

        if self.total_packages > 0:
            progress = (self.download_count / self.total_packages) * 0.5
            return self._report(progress, "downloading", self.download_count)

        # Total not yet known - track and use estimated progress
        self._pending_downloads.append(self.current_package)
        # Conservative estimate: assume at least 2 more packages
        estimated = max(pkg_num + 2, len(self._pending_downloads) + 2)
        progress = (pkg_num / estimated) * 0.4  # Cap at 40% until total known
        return self._report(
            progress,
            "downloading",
            pkg_num,
            total=0,  # Unknown
            message=f"Downloading {self.current_package}...",
        )

    def _on_unpack(self, line: str) -> dict | None:
        """Track unpacking progress (reported only when installing from cache).

        Returns:
            Progress report dict, or None when the line produces no report.
        """
        unpack_match = _UNPACK_SIMPLE_PATTERN.search(line)
        if not unpack_match:
            return None
        self.current_package = unpack_match.group(1).split(":")[0]
        self.unpack_count += 1

        if not self._first_unpack_seen:
            self._first_unpack_seen = True
            # If we never saw downloads but are unpacking, packages were cached
            if self.download_count == 0 and self.total_packages > 0:
                self._using_cache = True
                # Start at 0% for unpacking phase in cache mode
                self.last_progress = 0.0

        if not (self._using_cache and self.total_packages > 0):
            return None
        # In cache mode: unpacking is 0-50%, setting up is 50-100%
        progress = (self.unpack_count / self.total_packages) * 0.5
        return self._report(
            progress,
            "installing",
            self.unpack_count,
            message=f"Unpacking {self.current_package}...",
        )

    def _on_setup(self, line: str) -> dict | None:
        """Track installation progress via ``Setting up`` lines.

        Returns:
            Progress report dict, or None when the line produces no report.
        """
        setup_match = _SETUP_SIMPLE_PATTERN.search(line)
        if not setup_match:
            return None
        self.install_count += 1
        self.current_package = setup_match.group(1).split(":")[0]

        if self.total_packages > 0:
            # Setting up is 50-100% in both modes (downloading or cache unpack
            # fills the first half).
            progress = 0.5 + (self.install_count / self.total_packages) * 0.5
            return self._report(progress, "installing", self.install_count)

        # Total not known, but we're installing - estimate progress
        estimated = max(self.install_count + 2, self.unpack_count)
        progress = 0.5 + (self.install_count / estimated) * 0.4
        return self._report(progress, "installing", self.install_count, total=0)

    def _on_trigger(self, line: str) -> dict | None:
        """Track the post-install ``Processing triggers`` lines.

        Returns:
            Progress report dict, or None when the line produces no report.
        """
        trigger_match = _TRIGGER_PATTERN.search(line)
        if not trigger_match:
            return None
        self.current_package = trigger_match.group(1).split(":")[0]
        progress = 0.95 + (self.install_count / max(self.total_packages, 1)) * 0.05
        if progress > 1.0:
            return None
        info = self._report(
            progress,
            "installing",
            self.install_count,
            message="Processing triggers...",
        )
        if info is not None:
            info["progress"] = min(progress, 0.99)
        return info

    @property
    def is_up_to_date(self) -> bool:
        """Check if the system was already up to date."""
        return self._is_up_to_date


class AptUpdateProgressTracker:
    """Tracks progress during apt update by counting repository lines.

    During 'apt update', APT outputs lines like:
    - "Hit:1 http://archive.ubuntu.com/ubuntu jammy InRelease"
    - "Get:2 http://security.ubuntu.com/ubuntu jammy-security InRelease [110 kB]"

    This class counts these lines to provide progress updates during the
    checking phase, which otherwise would show 0% until complete.
    """

    def __init__(self, estimated_repos: int = 10) -> None:
        """Initialize the progress tracker.

        Args:
            estimated_repos: Estimated number of repositories. Used for
                initial progress calculation before we know the actual count.

        """
        self.estimated_repos = estimated_repos
        self.seen_repos = 0
        self.last_progress = 0.0

    def parse_line(self, line: str) -> float | None:
        """Parse a line and return progress (0.0-1.0) if applicable.

        Args:
            line: A single line of apt update output.

        Returns:
            Progress value (0.0-0.95) if this line indicates a repository
            being checked, None otherwise. Never returns 1.0 as completion
            is signaled separately when the process exits successfully.

        """
        if line.startswith(("Hit:", "Get:")):
            self.seen_repos += 1
            # Use asymptotic approach: never claim 100% until done
            # As we see more repos, we increase our estimate
            estimated = max(self.estimated_repos, self.seen_repos + 2)
            progress = min(0.95, self.seen_repos / estimated)
            if progress > self.last_progress:
                self.last_progress = progress
                return progress
        return None
