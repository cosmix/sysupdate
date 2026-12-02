"""Line-level parsing and progress reporting for APT command output."""

import re

from .apt_parsing import AptUpdateProgressTracker, AptUpgradeProgressTracker
from .base import Package, ProgressCallback, UpdatePhase, UpdateProgress

_UPGRADABLE_LINE = re.compile(r"(\S+)/\S+\s+(\S+)\s+\S+\s+\[upgradable from:\s+(\S+)\]")
_UPDATE_LINE_MESSAGES = (
    ("Hit:", "Syncing package sources"),
    ("Get:", "Fetching package lists"),
)
_UPGRADE_PHASES = {
    "downloading": UpdatePhase.DOWNLOADING,
    "installing": UpdatePhase.INSTALLING,
    "complete": UpdatePhase.COMPLETE,
}


def parse_upgradable(output: str) -> list[Package]:
    """Parse ``apt list --upgradable`` output into packages.

    Returns:
        Packages listed as upgradable in the output.
    """
    packages: list[Package] = []
    for line in output.splitlines():
        if "/" not in line:
            continue
        match = _UPGRADABLE_LINE.match(line)
        if match:
            packages.append(
                Package(
                    name=match.group(1),
                    new_version=match.group(2),
                    old_version=match.group(3),
                )
            )
    return packages


def find_apt_error(lines: list[str]) -> str:
    """Return the last error-looking output line, or a generic message."""
    for line in reversed(lines):
        if "E:" in line or "error" in line.lower():
            return line
    return "apt full-upgrade failed"


def install_progress(
    decoded: str, completed: int, total_packages: int
) -> UpdateProgress:
    """Build the progress report for a ``Setting up <pkg>`` output line.

    Returns:
        UpdateProgress for the package named in the line.
    """
    match = re.search(r"Setting up\s+(\S+)", decoded)
    pkg_name = match.group(1).split(":")[0] if match else ""
    progress = completed / total_packages if total_packages > 0 else 0.0
    return UpdateProgress(
        phase=UpdatePhase.INSTALLING,
        progress=progress,
        completed_packages=completed,
        total_packages=total_packages,
        current_package=pkg_name,
    )


def report_update_line(
    tracker: AptUpdateProgressTracker, decoded: str, report: ProgressCallback
) -> None:
    """Report progress for one ``apt update`` output line."""
    progress = tracker.parse_line(decoded)
    msg = next((m for key, m in _UPDATE_LINE_MESSAGES if key in decoded), None)
    if progress is not None:
        if msg is None:
            msg = (
                "Checking for upgrades"
                if "Reading" in decoded
                else "Refreshing package lists"
            )
        report(
            UpdateProgress(phase=UpdatePhase.CHECKING, progress=progress, message=msg)
        )
    elif msg is not None:
        report(UpdateProgress(phase=UpdatePhase.CHECKING, message=msg))


def report_upgrade_line(
    tracker: AptUpgradeProgressTracker, decoded: str, report: ProgressCallback
) -> bool:
    """Report progress for one upgrade output line.

    Returns:
        True when the tracker saw that everything is already up to date.

    """
    progress_info = tracker.parse_line(decoded)
    if not progress_info:
        return False
    phase = _UPGRADE_PHASES.get(progress_info.get("phase", ""), UpdatePhase.DOWNLOADING)
    report(
        UpdateProgress(
            phase=phase,
            progress=progress_info.get("progress", 0.0),
            total_packages=progress_info.get("total_packages", 0),
            completed_packages=progress_info.get("completed_packages", 0),
            current_package=progress_info.get("current_package", ""),
            message=progress_info.get("message", ""),
        )
    )
    return tracker.is_up_to_date
