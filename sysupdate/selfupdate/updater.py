"""Main self-update orchestration and coordination."""

from __future__ import annotations

import logging
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import aiohttp
from packaging.version import InvalidVersion, Version

from .binary import (
    get_architecture,
    get_binary_path,
    get_expected_asset_name,
    replace_binary,
)
from .checksum import compute_sha256, parse_sha256sums, verify_checksum
from .github import GitHubClient, Release, ReleaseAsset

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

# Failures the update flow can legitimately hit (network, filesystem, subprocess,
# malformed release data, missing binary). TimeoutError is covered by OSError.
UPDATE_ERRORS = (aiohttp.ClientError, OSError, RuntimeError, ValueError)

CHECKSUMS_ASSET_NAME = "SHA256SUMS.txt"


class _UpdateError(Exception):
    """A failed update step carrying the message shown to the user."""


def _no_progress(message: str, percent: float) -> None:
    """Ignore progress reports when the caller supplied no callback."""


def _find_assets(
    release: Release, binary_name: str, arch: str
) -> tuple[ReleaseAsset, ReleaseAsset]:
    """Locate the binary and checksum assets of a release.

    Returns:
        Tuple of (binary asset, checksums asset).

    Raises:
        _UpdateError: If either asset is missing.

    """
    binary_asset = None
    checksums_asset = None
    for asset in release.assets:
        if asset.name == binary_name:
            binary_asset = asset
        elif asset.name == CHECKSUMS_ASSET_NAME:
            checksums_asset = asset

    if binary_asset is None:
        msg = (
            f"Binary asset '{binary_name}' not found in release. "
            f"Your architecture ({arch}) may not be supported."
        )
        raise _UpdateError(msg)
    if checksums_asset is None:
        msg = f"{CHECKSUMS_ASSET_NAME} not found in release assets"
        raise _UpdateError(msg)
    return binary_asset, checksums_asset


@dataclass
class UpdateCheckResult:
    """Result of checking for available updates."""

    current_version: str
    latest_version: str | None
    update_available: bool
    release: Release | None
    error_message: str


@dataclass
class UpdateResult:
    """Result of performing a self-update."""

    success: bool
    old_version: str
    new_version: str
    error_message: str


class SelfUpdater:
    """Orchestrates self-update operations."""

    def __init__(self) -> None:
        """Initialize self-updater."""
        self._github_client = GitHubClient()

    async def check_for_update(self, current_version: str) -> UpdateCheckResult:
        """Check if a newer version is available on GitHub.

        Args:
            current_version: Current installed version string

        Returns:
            UpdateCheckResult with availability information

        """
        try:
            async with self._github_client as client:
                release = await client.get_latest_release()

                if release is None:
                    return UpdateCheckResult(
                        current_version=current_version,
                        latest_version=None,
                        update_available=False,
                        release=None,
                        error_message="Failed to fetch latest release from GitHub",
                    )

                latest_version = release.version
                is_newer = self._is_newer_version(current_version, latest_version)

                return UpdateCheckResult(
                    current_version=current_version,
                    latest_version=latest_version,
                    update_available=is_newer,
                    release=release if is_newer else None,
                    error_message="",
                )

        except UPDATE_ERRORS as e:
            return UpdateCheckResult(
                current_version=current_version,
                latest_version=None,
                update_available=False,
                release=None,
                error_message=f"Error checking for updates: {e}",
            )

    def _is_newer_version(self, current: str, latest: str) -> bool:
        """Compare version strings to determine if latest is newer.

        Uses PEP 440 version comparison via packaging library. Falls back to
        numeric dot-separated comparison if PEP 440 parsing fails. Returns
        False for non-numeric version components to avoid unsafe comparisons.

        Args:
            current: Current version string
            latest: Latest available version string

        Returns:
            True if latest is newer than current, False otherwise

        """
        try:
            current_ver = Version(current)
            latest_ver = Version(latest)
        except InvalidVersion:
            return self._compare_dotted_versions(current, latest)
        else:
            return latest_ver > current_ver

    @staticmethod
    def _compare_dotted_versions(current: str, latest: str) -> bool:
        """Compare dot-separated version strings numerically.

        Splits each version on dots and compares integer components.
        Returns False if any component is non-numeric, logging a warning.

        Args:
            current: Current version string
            latest: Latest available version string

        Returns:
            True if latest is newer than current, False otherwise

        """
        current_parts = current.split(".")
        latest_parts = latest.split(".")

        # Pad shorter version with zeros
        max_len = max(len(current_parts), len(latest_parts))
        current_parts.extend(["0"] * (max_len - len(current_parts)))
        latest_parts.extend(["0"] * (max_len - len(latest_parts)))

        for cur_part, lat_part in zip(current_parts, latest_parts, strict=True):
            try:
                cur_num = int(cur_part)
                lat_num = int(lat_part)
            except ValueError:
                logger.warning(
                    "Cannot compare non-numeric version components: "
                    "current=%r, latest=%r (parts: %r vs %r)",
                    current,
                    latest,
                    cur_part,
                    lat_part,
                )
                return False

            if lat_num > cur_num:
                return True
            if lat_num < cur_num:
                return False

        return False

    async def perform_update(
        self,
        current_version: str,
        release: Release,
        progress_callback: Callable[[str, float], None] | None = None,
    ) -> UpdateResult:
        """Perform the self-update by downloading and replacing the binary.

        Args:
            current_version: Current installed version string
            release: GitHub release to update to
            progress_callback: Optional callback(status_message, progress_percent)

        Returns:
            UpdateResult with success status and version information

        """
        current_binary_path = get_binary_path()
        report = progress_callback or _no_progress

        def result(*, success: bool, error_message: str) -> UpdateResult:
            return UpdateResult(
                success=success,
                old_version=current_version,
                new_version=release.version,
                error_message=error_message,
            )

        try:
            await self._download_verify_replace(current_binary_path, release, report)
        except _UpdateError as e:
            return result(success=False, error_message=str(e))
        except UPDATE_ERRORS as e:
            return result(
                success=False, error_message=f"Unexpected error during update: {e}"
            )
        else:
            return result(success=True, error_message="")

    async def _download_verify_replace(
        self,
        current_binary_path: Path,
        release: Release,
        report: Callable[[str, float], None],
    ) -> None:
        """Download the release binary, verify its SHA256, and swap it in.

        Raises:
            _UpdateError: With a user-facing message when a step fails.

        """
        report("Detecting system architecture", 5.0)
        arch = get_architecture()
        expected_binary_name = get_expected_asset_name(arch)

        report("Finding release assets", 10.0)
        binary_asset, checksums_asset = _find_assets(
            release, expected_binary_name, arch
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            new_binary_path = Path(tmpdir) / binary_asset.name
            expected_hash = await self._download_binary(
                binary_asset, checksums_asset, new_binary_path, report
            )

            report("Verifying checksum", 75.0)
            if not verify_checksum(new_binary_path, expected_hash):
                actual_hash = compute_sha256(new_binary_path)
                msg = (
                    "Checksum verification failed. "
                    f"Expected: {expected_hash}, Got: {actual_hash}"
                )
                raise _UpdateError(msg)

            report("Replacing binary", 85.0)
            replace_success, replace_error = await replace_binary(
                current_binary_path,
                new_binary_path,
            )
            if not replace_success:
                raise _UpdateError(replace_error)

            report("Update complete", 100.0)

    async def _download_binary(
        self,
        binary_asset: ReleaseAsset,
        checksums_asset: ReleaseAsset,
        dest_path: Path,
        report: Callable[[str, float], None],
    ) -> str:
        """Download SHA256SUMS.txt and the binary in a single session.

        Returns:
            The expected SHA256 of the binary, from SHA256SUMS.txt.

        Raises:
            _UpdateError: If the checksum is missing or the download fails.

        """
        report("Downloading checksums", 20.0)

        async with self._github_client as client:
            checksums_text = await client.download_text(checksums_asset.download_url)
            expected_hash = parse_sha256sums(checksums_text).get(binary_asset.name)

            if expected_hash is None:
                msg = (
                    f"No checksum found for '{binary_asset.name}' "
                    f"in {CHECKSUMS_ASSET_NAME}"
                )
                raise _UpdateError(msg)

            report("Downloading binary", 30.0)

            def download_progress(percent: float, message: str) -> None:
                """Map download progress to 30-70% range."""
                report(f"Downloading: {message}", 30.0 + (percent * 0.4))

            download_success = await client.download_asset(
                binary_asset.download_url,
                dest_path,
                download_progress,
            )

        if not download_success:
            msg = "Failed to download binary"
            raise _UpdateError(msg)
        return expected_hash
