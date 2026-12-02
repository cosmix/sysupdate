"""Output parsing utilities for APT and Flatpak."""

from __future__ import annotations

import importlib
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # Static-only imports: they give the lazy re-exports below their real types.
    from sysupdate.updaters.apt_parsing import (
        AptUpdateProgressTracker,
        AptUpgradeProgressTracker,
    )
    from sysupdate.updaters.base import Package
    from sysupdate.updaters.dnf_parsing import (
        DnfUpgradeProgressTracker,
        parse_dnf_check_output,
    )

__all__ = [
    "AptUpdateProgressTracker",
    "AptUpgradeProgressTracker",
    "DnfUpgradeProgressTracker",
    "clean_flatpak_ref",
    "parse_apt_output",
    "parse_dnf_check_output",
    "parse_flatpak_output",
]

# Import at runtime to avoid circular import - use lazy import in function
# FLATPAK_SKIP_PATTERNS will be imported from flatpak module when needed


# Precompiled regex patterns shared by APT output parsing
_UNPACK_PATTERN = re.compile(r"Unpacking\s+(\S+)\s+\(([^)]+)\)\s+over\s+\(([^)]+)\)")
_SETUP_PATTERN = re.compile(r"Setting up\s+(\S+)\s+\(([^)]+)\)")
_NUMBERED_PATTERN = re.compile(r"^\s*\d+\.\s+(\S+)\s+(\S+)(?:\s+(\S+))?")
_ACTION_PATTERN = re.compile(r"(?:Installing|Updating)\s+(\S+)")


def clean_flatpak_ref(ref: str) -> str:
    """Reduce a Flatpak ref to a display-friendly name.

    Handles the variety of ref shapes flatpak emits in different commands:
    bare app IDs (``org.mozilla.firefox``), partial refs with arch/branch
    (``ai_rocks/x86_64/stable``), refs missing the branch
    (``ai_rocks/x86_64``), and full refs with an ``app/`` or ``runtime/``
    kind prefix (``app/org.mozilla.firefox/x86_64/stable``). Returns the
    final dotted segment of the app ID, or the bare name if undotted.


    Returns:
        Display-friendly app name: the final dotted segment of the app ID.
    """
    ref = ref.strip()
    if not ref:
        return ref
    if ref.startswith(("app/", "runtime/")):
        ref = ref.split("/", 1)[1]
    base = ref.split("/", 1)[0].rstrip(".")
    return base.rsplit(".", 1)[-1] if "." in base else base


def parse_apt_output(output: str) -> list[Package]:
    """Parse APT output to extract package information.

    Looks for patterns like:
    - "Unpacking package (version) over (old_version)"
    - "Setting up package (version)"

    Args:
        output: Raw APT output text

    Returns:
        List of Package objects

    """
    # Deferred: sysupdate.updaters imports this module, so a top-level import cycles.
    from sysupdate.updaters.base import Package, PackageStatus  # noqa: PLC0415

    packages: dict[str, Package] = {}

    for line in output.splitlines():
        # Check for unpack line (has old and new version)
        match = _UNPACK_PATTERN.search(line)
        if match:
            name, new_ver, old_ver = match.groups()
            # Remove architecture suffix like :amd64
            name = name.split(":")[0]
            packages[name] = Package(
                name=name,
                old_version=old_ver,
                new_version=new_ver,
                status=PackageStatus.COMPLETE,
            )
            continue

        # Check for setup line (only has new version)
        match = _SETUP_PATTERN.search(line)
        if match:
            name, version = match.groups()
            name = name.split(":")[0]
            if name not in packages:
                packages[name] = Package(
                    name=name,
                    new_version=version,
                    status=PackageStatus.COMPLETE,
                )

    return list(packages.values())


def parse_flatpak_output(output: str) -> list[Package]:
    r"""Parse Flatpak output to extract application information.

    Looks for patterns like:
    - Numbered list: "1. org.mozilla.Firefox stable"
    - Tab-separated: "org.mozilla.Firefox\tstable\t124.5 MB"

    Args:
        output: Raw Flatpak output text

    Returns:
        List of Package objects

    """
    # Deferred: sysupdate.updaters imports this module, so a top-level import cycles.
    from sysupdate.updaters.base import Package, PackageStatus  # noqa: PLC0415
    from sysupdate.updaters.flatpak import FLATPAK_SKIP_PATTERNS  # noqa: PLC0415

    packages: dict[str, Package] = {}

    for line in output.splitlines():
        # Skip runtime/extension lines
        if any(skip in line for skip in FLATPAK_SKIP_PATTERNS):
            continue

        # Check numbered list format
        match = _NUMBERED_PATTERN.match(line)
        if match:
            name, branch = match.group(1), match.group(2)
            size = match.group(3) or ""

            display_name = clean_flatpak_ref(name)

            packages[name] = Package(
                name=display_name,
                new_version=branch,
                size=size,
                status=PackageStatus.COMPLETE,
            )
            continue

        # Check action line format
        match = _ACTION_PATTERN.search(line)
        if match:
            name = match.group(1)
            display_name = clean_flatpak_ref(name)
            if name not in packages:
                packages[name] = Package(
                    name=display_name,
                    status=PackageStatus.COMPLETE,
                )

    return list(packages.values())


# Re-exports for backwards compatibility: test imports and other modules that
# import these classes from sysupdate.utils.parsing will continue to work.
# Lazy imports via __getattr__ to avoid circular import with updaters package.
_COMPAT_REEXPORTS = {
    "AptUpgradeProgressTracker": (
        "sysupdate.updaters.apt_parsing",
        "AptUpgradeProgressTracker",
    ),
    "AptUpdateProgressTracker": (
        "sysupdate.updaters.apt_parsing",
        "AptUpdateProgressTracker",
    ),
    "DnfUpgradeProgressTracker": (
        "sysupdate.updaters.dnf_parsing",
        "DnfUpgradeProgressTracker",
    ),
    "parse_dnf_check_output": (
        "sysupdate.updaters.dnf_parsing",
        "parse_dnf_check_output",
    ),
}


def __getattr__(name: str) -> object:
    """Lazy re-exports for backwards compatibility.

    Returns:
        The attribute re-exported from the module that defines it.

    Raises:
        AttributeError: If the name is not a lazy re-export.
    """
    if name in _COMPAT_REEXPORTS:
        module_path, attr_name = _COMPAT_REEXPORTS[name]
        module = importlib.import_module(module_path)
        return getattr(module, attr_name)
    msg = f"module {__name__!r} has no attribute {name!r}"
    raise AttributeError(msg)
