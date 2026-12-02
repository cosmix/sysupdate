"""Wrapper for python3-apt to extract package metadata for parallel downloads."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeAlias

# Shared path constants for APT cache directories
APT_ARCHIVES_DIR = Path("/var/cache/apt/archives")
APT_PARTIAL_DIR = APT_ARCHIVES_DIR / "partial"

# python3-apt is a system package, imported conditionally
# Type checkers can't find type stubs for these system packages
try:
    import apt  # type: ignore[import-untyped]

    APT_AVAILABLE = True
except ImportError:
    APT_AVAILABLE = False
    apt = None  # type: ignore[assignment]

# python3-apt ships no type stubs, so its cache and package objects are untyped.
AptCache: TypeAlias = Any
AptPackage: TypeAlias = Any


@dataclass
class PackageInfo:
    """Package information extracted from APT cache."""

    name: str
    version: str
    old_version: str
    uris: list[str] = field(default_factory=list)
    filename: str = ""
    size: int = 0
    sha256: str = ""
    sha1: str = ""
    md5: str = ""

    @property
    def destfile(self) -> str:
        """Get the destination filename for the package."""
        if self.filename:
            return Path(self.filename).name
        # Encode colons in version as %3a (APT convention)
        version_encoded = self.version.replace(":", "%3a")
        return f"{self.name}_{version_encoded}_amd64.deb"


class AptCacheWrapper:
    """Wrapper around python3-apt for package metadata extraction."""

    # Reference module-level constants for backwards compatibility
    APT_ARCHIVES_DIR = APT_ARCHIVES_DIR
    APT_PARTIAL_DIR = APT_PARTIAL_DIR

    def __init__(self) -> None:
        if not APT_AVAILABLE:
            msg = "python3-apt is not available"
            raise RuntimeError(msg)
        self._cache: AptCache | None = None

    def _get_cache(self) -> AptCache:
        """Get or create the APT cache.

        Returns:
            The shared apt.Cache instance, created on first use.
        """
        if self._cache is None:
            self._cache = apt.Cache()  # type: ignore[union-attr]
        return self._cache

    def get_upgradable_packages(self) -> list[PackageInfo]:
        """Get list of upgradable packages with download information.

        Returns:
            List of PackageInfo objects for packages that can be upgraded.

        """
        cache = self._get_cache()
        cache.upgrade(dist_upgrade=True)

        packages: list[PackageInfo] = []
        for pkg in cache.get_changes():
            info = self._package_info(pkg)
            if info is not None:
                packages.append(info)
        return packages

    @staticmethod
    def _package_info(pkg: AptPackage) -> PackageInfo | None:
        """Build a PackageInfo for a package marked for upgrade or install.

        Returns:
            PackageInfo, or None when the package has no usable candidate.
        """
        if not pkg.marked_upgrade and not pkg.marked_install:
            return None

        candidate = pkg.candidate
        if candidate is None:
            return None

        # Get all URIs from configured mirrors
        try:
            uris = [uri for uri in candidate.uris if uri]
        except (AttributeError, TypeError):
            # Some packages may not have URIs available
            return None
        if not uris:
            return None

        # Get hash values (prefer SHA256)
        sha256 = sha1 = md5 = ""
        try:
            sha256 = candidate.sha256 or ""
            sha1 = candidate.sha1 or ""
            md5 = candidate.md5 or ""
        except (AttributeError, TypeError):
            pass  # Hash attributes may be unavailable for some packages

        # Get old version if upgrading
        old_version = pkg.installed.version if pkg.installed else ""

        return PackageInfo(
            name=pkg.shortname,
            version=candidate.version,
            old_version=old_version,
            uris=uris,
            filename=Path(uris[0]).name,
            size=candidate.size,
            sha256=sha256,
            sha1=sha1,
            md5=md5,
        )


def is_apt_available() -> bool:
    """Check if python3-apt is available.

    Returns:
        True when python3-apt imported successfully.
    """
    return APT_AVAILABLE
