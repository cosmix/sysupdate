"""APT package manager updater."""

import asyncio
import logging
import os

from sysupdate.utils import command_available, command_on_path
from sysupdate.utils.logging import UpdateLogger
from sysupdate.utils.parsing import parse_apt_output
from sysupdate.utils.user_exec import sudo_prefix

from .apt_cache import is_apt_available
from .apt_output import (
    find_apt_error,
    install_progress,
    parse_upgradable,
    report_update_line,
    report_upgrade_line,
)
from .apt_parallel import AptStepRunners, run_parallel_apt_update
from .apt_parsing import AptUpdateProgressTracker, AptUpgradeProgressTracker
from .base import (
    CHECKING_PROGRESS_END,
    BaseUpdater,
    Package,
    ProgressCallback,
    UpdatePhase,
    UpdateProgress,
    UpdateResult,
    create_scaled_callback,
    local_now,
)

logger = logging.getLogger(__name__)

# In the sequential flow the upgrade (download + install) fills the bar from
# the end of the checking phase up to this value.
SEQUENTIAL_UPGRADE_END = 0.5


def _noninteractive_env() -> dict[str, str]:
    """Return the environment with debconf prompts disabled."""
    env = os.environ.copy()
    env["DEBIAN_FRONTEND"] = "noninteractive"
    return env


class AptUpdater(BaseUpdater):
    """Updater for APT packages.

    APT has both a sequential and a parallel (aria2c) code path,
    so it overrides :meth:`run_update` instead of using the base template.
    """

    def __init__(self, *, use_parallel: bool = True) -> None:
        super().__init__()
        self._use_parallel = use_parallel

    @property
    def name(self) -> str:
        """Display name for this updater."""
        return "APT Packages"

    async def check_available(self) -> bool:
        """Check if APT is available.

        Returns:
            True when the apt command is on PATH.
        """
        return command_on_path("apt")

    async def check_updates(self) -> list[Package]:
        """Check for available updates without installing.

        Returns:
            List of pending packages; empty when none are found or the check fails.
        """
        try:
            proc = await asyncio.create_subprocess_exec(
                *sudo_prefix(),
                "apt",
                "update",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await proc.communicate()

            proc = await asyncio.create_subprocess_exec(
                "apt",
                "list",
                "--upgradable",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await proc.communicate()
            return parse_upgradable(stdout.decode())
        except FileNotFoundError:
            return []
        except (OSError, UnicodeDecodeError) as e:
            if self._logger:
                self._logger.log(f"Error checking updates: {e}")
            return []

    async def _do_upgrade(
        self, report: ProgressCallback
    ) -> tuple[list[Package], bool, str]:
        """Delegate to _run_apt_upgrade (required by BaseUpdater ABC).

        Returns:
            Tuple of (packages, success, error message).
        """
        return await self._run_apt_upgrade(report)

    async def _can_use_parallel(self) -> bool:
        """Check if parallel downloads are available.

        Returns:
            True when aria2c is available to run.
        """
        if not is_apt_available():
            return False
        return await command_available("aria2c", "--version")

    async def run_update(
        self,
        callback: ProgressCallback | None = None,
        *,
        dry_run: bool = False,
    ) -> UpdateResult:
        """Run the APT update process, dispatching to parallel or sequential.

        Returns:
            UpdateResult of the parallel or sequential run.
        """
        if self._use_parallel and await self._can_use_parallel():
            return await self._run_parallel_update(callback, dry_run=dry_run)
        return await self._run_sequential_update(callback, dry_run=dry_run)

    async def _run_sequential_update(
        self,
        callback: ProgressCallback | None = None,
        *,
        dry_run: bool = False,
    ) -> UpdateResult:
        """Run the APT update process using sequential apt full-upgrade.

        Returns:
            UpdateResult of the sequential run.
        """
        result = UpdateResult(success=False)
        self._logger = UpdateLogger("apt")

        def report(progress: UpdateProgress) -> None:
            if callback:
                callback(progress)

        try:
            await self._sequential_phases(result, report, dry_run=dry_run)
        except Exception as e:
            # Boundary: one failing updater must not stop the concurrent ones.
            logger.exception("APT update failed")
            result.error_message = str(e)
            report(UpdateProgress(phase=UpdatePhase.ERROR, message=str(e)))
        finally:
            self._cleanup()

        result.end_time = local_now()
        return result

    async def _sequential_phases(
        self,
        result: UpdateResult,
        report: ProgressCallback,
        *,
        dry_run: bool,
    ) -> None:
        """Refresh package lists, then check (dry run) or upgrade."""
        report(
            UpdateProgress(
                phase=UpdatePhase.CHECKING,
                progress=0.0,
                message="Refreshing package lists",
            )
        )
        checking_callback = create_scaled_callback(
            report,
            scale_start=0.0,
            scale_end=CHECKING_PROGRESS_END,
            phases_to_scale={UpdatePhase.CHECKING},
        )
        if not await self._run_apt_update(checking_callback):
            result.error_message = "Failed to update package lists"
            return

        report(
            UpdateProgress(
                phase=UpdatePhase.DOWNLOADING,
                progress=CHECKING_PROGRESS_END,
                message="Downloading and installing updates...",
            )
        )
        if dry_run:
            await self._run_dry(result, report)
            return

        upgrade_callback = create_scaled_callback(
            report,
            scale_start=CHECKING_PROGRESS_END,
            scale_end=SEQUENTIAL_UPGRADE_END,
            phases_to_scale={UpdatePhase.DOWNLOADING},
        )
        packages, success, error = await self._run_apt_upgrade(upgrade_callback)
        self._record_outcome(result, report, packages, success=success, error=error)

    async def _run_parallel_update(
        self,
        callback: ProgressCallback | None = None,
        *,
        dry_run: bool = False,
    ) -> UpdateResult:
        """Run the APT update process using parallel downloads via aria2c.

        Returns:
            UpdateResult of the parallel run.
        """
        self._logger = UpdateLogger("apt")
        try:
            return await run_parallel_apt_update(
                AptStepRunners(
                    update=self._run_apt_update,
                    install_from_cache=self._run_apt_install_from_cache,
                    sequential=self._run_sequential_update,
                ),
                callback,
                dry_run=dry_run,
                update_logger=self._logger,
            )
        finally:
            self._cleanup()

    async def _spawn_apt_get(self, *args: str) -> None:
        """Start apt-get with merged, piped output."""
        self._process = await asyncio.create_subprocess_exec(
            *sudo_prefix(),
            "apt-get",
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=_noninteractive_env(),
        )

    async def _next_line(self) -> str | None:
        """Read, log and return the next output line, or None at end of output.

        Returns:
            Next decoded output line, or None at end of output.
        """
        if self._process is None or self._process.stdout is None:
            return None
        line = await self._process.stdout.readline()
        if not line:
            return None
        decoded = line.decode().strip()
        if self._logger:
            self._logger.log(decoded)
        return decoded

    async def _run_apt_install_from_cache(
        self,
        report: ProgressCallback,
        total_packages: int,
    ) -> tuple[bool, str]:
        """Install packages from the APT cache using apt-get --no-download.

        Returns:
            Tuple of (success, error message); the message is empty on success.
        """
        try:
            await self._spawn_apt_get("-y", "--no-download", "dist-upgrade")
            if not self._process or not self._process.stdout:
                return False, "Failed to create subprocess stdout pipe"

            completed = 0
            while (decoded := await self._next_line()) is not None:
                if "Setting up" in decoded:
                    completed += 1
                    report(install_progress(decoded, completed, total_packages))

            await self._process.wait()
        except (OSError, UnicodeDecodeError) as e:
            if self._logger:
                self._logger.log(f"Error installing from cache: {e}")
            return False, str(e)
        if self._process.returncode != 0:
            return False, "apt-get dist-upgrade failed"
        return True, ""

    async def _run_apt_update(self, report: ProgressCallback) -> bool:
        """Run apt update command with progress tracking.

        Returns:
            True when apt update exited with status 0.
        """
        try:
            self._process = await asyncio.create_subprocess_exec(
                *sudo_prefix(),
                "apt",
                "update",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            if not self._process.stdout:
                return False

            tracker = AptUpdateProgressTracker()
            while (decoded := await self._next_line()) is not None:
                report_update_line(tracker, decoded, report)

            await self._process.wait()
        except (OSError, UnicodeDecodeError) as e:
            if self._logger:
                self._logger.log(f"Error: {e}")
            return False
        return self._process.returncode == 0

    async def _run_apt_upgrade(
        self,
        report: ProgressCallback,
    ) -> tuple[list[Package], bool, str]:
        """Run apt full-upgrade command with progress reporting.

        Returns:
            Tuple of (packages, success, error message).
        """
        collected_output: list[str] = []
        up_to_date = False

        try:
            await self._spawn_apt_get("full-upgrade", "-y")
            if not self._process or not self._process.stdout:
                return [], False, "Failed to create subprocess stdout pipe"

            tracker = AptUpgradeProgressTracker()
            while (decoded := await self._next_line()) is not None:
                collected_output.append(decoded)
                if report_upgrade_line(tracker, decoded, report):
                    up_to_date = True
                    break

            await self._process.wait()
        except (OSError, UnicodeDecodeError) as e:
            if self._logger:
                self._logger.log(f"Error: {e}")
            return [], False, str(e)

        if up_to_date:
            return [], True, ""
        if self._process.returncode != 0:
            return [], False, find_apt_error(collected_output)
        return parse_apt_output("\n".join(collected_output)), True, ""
