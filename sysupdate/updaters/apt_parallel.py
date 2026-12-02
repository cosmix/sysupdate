"""Parallel APT update implementation using aria2c."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sysupdate.utils.logging import UpdateLogger

from .apt_cache import AptCacheWrapper, PackageInfo
from .aria2_downloader import Aria2Downloader, DownloadProgress
from .base import (
    Package,
    ProgressCallback,
    UpdatePhase,
    UpdateProgress,
    UpdateResult,
    create_scaled_callback,
    local_now,
)

logger = logging.getLogger(__name__)

# Progress allocation:
# - Checking (apt update): 0% - 10%
# - Downloading: 10% - 50%
# - Installing: 50% - 100%
CHECKING_END = 0.1
DOWNLOAD_START = 0.1
DOWNLOAD_END = 0.5
INSTALL_START = 0.5


@dataclass(frozen=True)
class AptStepRunners:
    """Coroutine functions the parallel flow delegates APT operations to.

    Attributes:
        update: Runs ``apt update`` and returns whether it succeeded.
        install_from_cache: Installs already-downloaded packages; takes a
            progress callback and the package count, returns (success, error).
        sequential: Fallback sequential update; called with the progress
            callback and a keyword-only ``dry_run`` flag.

    """

    update: Callable[[ProgressCallback], Awaitable[bool]]
    install_from_cache: Callable[[ProgressCallback, int], Awaitable[tuple[bool, str]]]
    sequential: Callable[..., Awaitable[UpdateResult]]


def _to_packages(package_infos: list[PackageInfo]) -> list[Package]:
    """Convert APT cache package infos to updater packages.

    Returns:
        Packages built from the package infos.
    """
    return [
        Package(
            name=pkg.name,
            new_version=pkg.version,
            old_version=pkg.old_version,
        )
        for pkg in package_infos
    ]


class _ParallelRun:
    """State and phases of one parallel APT update."""

    def __init__(
        self,
        runners: AptStepRunners,
        callback: ProgressCallback | None,
        *,
        dry_run: bool,
        update_logger: UpdateLogger | None,
    ) -> None:
        self._runners = runners
        self._callback = callback
        self._dry_run = dry_run
        self._update_logger = update_logger
        self.result = UpdateResult(success=False)

    def report(self, progress: UpdateProgress) -> None:
        """Forward progress to the callback, if any."""
        if self._callback:
            self._callback(progress)

    def log(self, message: str) -> None:
        """Write to the per-updater log, if any."""
        if self._update_logger:
            self._update_logger.log(message)

    def finish(self) -> UpdateResult:
        """Stamp the end time and return the result.

        Returns:
            The run's UpdateResult, with its end time stamped.
        """
        self.result.end_time = local_now()
        return self.result

    async def _fallback(self) -> UpdateResult:
        """Run the sequential update instead.

        Returns:
            UpdateResult of the sequential run.
        """
        return await self._runners.sequential(self._callback, dry_run=self._dry_run)

    async def execute(self) -> UpdateResult:
        """Run all phases, falling back to sequential when parallel is unusable.

        Returns:
            UpdateResult of the parallel run or of the sequential fallback.
        """
        if not await self._refresh_package_lists():
            self.result.error_message = "Failed to update package lists"
            return self.finish()

        # Phase 2: get upgradable packages using AptCacheWrapper
        self.report(
            UpdateProgress(
                phase=UpdatePhase.CHECKING,
                progress=CHECKING_END,
                message="Analyzing packages...",
            )
        )
        package_infos = await self._get_upgradable()
        if package_infos is None:
            return await self._fallback()

        if not package_infos:
            self.result.success = True
            self.report(
                UpdateProgress(
                    phase=UpdatePhase.COMPLETE,
                    progress=1.0,
                    message="Already up to date",
                )
            )
            return self.finish()

        if self._dry_run:
            self._complete(package_infos)
            return self.finish()

        if not await self._download(package_infos):
            self.log("Parallel download failed, falling back to sequential update")
            return await self._fallback()

        await self._install(package_infos)
        return self.finish()

    async def _refresh_package_lists(self) -> bool:
        """Run ``apt update`` (0% - 10%); return success.

        Returns:
            True when the package lists refreshed successfully.
        """
        self.report(
            UpdateProgress(
                phase=UpdatePhase.CHECKING,
                progress=0.0,
                message="Updating package lists...",
            )
        )
        checking_callback = create_scaled_callback(
            self.report,
            scale_start=0.0,
            scale_end=CHECKING_END,
            phases_to_scale={UpdatePhase.CHECKING},
        )
        return await self._runners.update(checking_callback)

    async def _get_upgradable(self) -> list[PackageInfo] | None:
        """List upgradable packages, or None when the APT cache is unusable.

        Returns:
            Upgradable PackageInfo list, or None when the cache is unusable.
        """
        try:
            cache = AptCacheWrapper()
            return await asyncio.to_thread(cache.get_upgradable_packages)
        except Exception as e:
            # python3-apt can fail in many ways; any failure means "use sequential".
            logger.exception("Failed to get upgradable packages")
            self.log(f"Failed to get upgradable packages: {e}")
            return None

    def _complete(self, package_infos: list[PackageInfo]) -> None:
        """Record a successful result for ``package_infos`` and report completion."""
        packages = _to_packages(package_infos)
        self.result.packages = packages
        self.result.success = True
        self.report(
            UpdateProgress(
                phase=UpdatePhase.COMPLETE,
                progress=1.0,
                completed_packages=len(packages),
                total_packages=len(packages),
            )
        )

    async def _download(self, package_infos: list[PackageInfo]) -> bool:
        """Download all packages with aria2c (10% - 50%); return success.

        Returns:
            True when every package downloaded successfully.
        """
        total_packages = len(package_infos)
        self.report(
            UpdateProgress(
                phase=UpdatePhase.DOWNLOADING,
                progress=DOWNLOAD_START,
                message=f"Downloading {total_packages} packages in parallel...",
                total_packages=total_packages,
                completed_packages=0,
            )
        )

        def on_download_progress(progress_info: DownloadProgress) -> None:
            """Scale aria2 progress (0.0 - 1.0) into the download range."""
            raw_pct = progress_info.progress
            scaled_pct = DOWNLOAD_START + raw_pct * (DOWNLOAD_END - DOWNLOAD_START)
            self.report(
                UpdateProgress(
                    phase=UpdatePhase.DOWNLOADING,
                    progress=scaled_pct,
                    completed_packages=int(raw_pct * total_packages),
                    total_packages=total_packages,
                    current_package=progress_info.filename or "",
                    speed=progress_info.speed,
                    eta=progress_info.eta,
                )
            )

        outcome = await Aria2Downloader().download_packages(
            package_infos,
            callback=on_download_progress,
        )
        return outcome.success

    async def _install(self, package_infos: list[PackageInfo]) -> None:
        """Install the downloaded packages (50% - 100%) and record the outcome."""
        total_packages = len(package_infos)
        self.report(
            UpdateProgress(
                phase=UpdatePhase.INSTALLING,
                message="Installing downloaded packages...",
                progress=INSTALL_START,
                total_packages=total_packages,
                completed_packages=0,
            )
        )
        install_callback = create_scaled_callback(
            self.report,
            scale_start=INSTALL_START,
            scale_end=1.0,
            phases_to_scale={UpdatePhase.INSTALLING},
        )
        install_success, install_error = await self._runners.install_from_cache(
            install_callback, total_packages
        )
        if install_success:
            self._complete(package_infos)
        else:
            self.result.error_message = install_error
            self.result.success = False
            self.report(UpdateProgress(phase=UpdatePhase.ERROR, message=install_error))


async def run_parallel_apt_update(
    runners: AptStepRunners,
    callback: ProgressCallback | None = None,
    *,
    dry_run: bool = False,
    update_logger: UpdateLogger | None = None,
) -> UpdateResult:
    """Run the APT update process using parallel downloads via aria2c.

    Args:
        runners: Coroutine functions for apt update, install and the fallback.
        callback: Optional progress callback.
        dry_run: If True, don't actually install updates.
        update_logger: Optional per-updater log file.

    Returns:
        UpdateResult with success status and package list.

    """
    run = _ParallelRun(runners, callback, dry_run=dry_run, update_logger=update_logger)
    try:
        return await run.execute()
    except Exception as e:
        # Boundary: report any failure as a failed result so other updaters run on.
        logger.exception("Error in parallel update")
        run.result.error_message = str(e)
        run.log(f"Error in parallel update: {e}")
        run.report(UpdateProgress(phase=UpdatePhase.ERROR, message=str(e)))
        return run.finish()
