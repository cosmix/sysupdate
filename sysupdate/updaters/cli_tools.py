"""Updaters for self-updating command line tools (Claude Code, Codex, Antigravity)."""

import asyncio
import re
import shutil
from typing import Any

from sysupdate.utils.user_exec import user_exec_context

from .base import (
    BaseUpdater,
    Package,
    ProgressCallback,
    UpdatePhase,
    UpdateProgress,
    read_process_lines,
)
from .tool_install import (
    InstallKind,
    classify_install,
    root_update_command,
    with_local_bin,
)

_VERSION_PATTERN = re.compile(r"\d+(?:\.\d+)+\S*")

# Output that means a system package manager owns the install, so the tool
# cannot update itself and that package manager's updater handles it.
_PACKAGE_MANAGED_MARKERS = (
    "managed by a package manager",
    "could not detect the codex installation method",
)

# npm 12 skips install scripts by default. Claude Code's fetches its binary, so
# without this a root update of an npm install leaves the tool unable to run.
_ROOT_UPDATE_ENV = {
    "claude": ("npm_config_allow_scripts=@anthropic-ai/claude-code",),
}


class CliToolUpdater(BaseUpdater):
    """Runs ``<command> update`` for a CLI tool that updates itself."""

    def __init__(self, command: str, display_name: str) -> None:
        super().__init__()
        self._command = command
        self._display_name = display_name
        exec_kwargs, search_path = user_exec_context()
        env = exec_kwargs.get("env")
        if env and env.get("PATH"):
            path = with_local_bin(env["PATH"])
            exec_kwargs = {**exec_kwargs, "env": {**env, "PATH": path}}
        self._exec_kwargs: dict[str, Any] = exec_kwargs
        self._search_path = with_local_bin(search_path)
        self._executable = command
        self._kind = InstallKind.USER

    @property
    def name(self) -> str:
        """Display name for this tool."""
        return self._display_name

    @property
    def _logger_name(self) -> str:
        return self._command

    async def check_available(self) -> bool:
        """Check if the tool is installed, and record who updates it.

        Returns:
            True when the tool is installed.
        """
        resolved = shutil.which(self._command, path=self._search_path)
        if resolved is None:
            return False
        self._executable = resolved
        # Classify here, before any updater starts: a package manager midway
        # through replacing the package could answer "not owned" for its files.
        self._kind = await classify_install(
            resolved, self._exec_kwargs, self._search_path
        )
        return True

    async def check_updates(self) -> list[Package]:
        """Report nothing: these tools have no check-only mode.

        Returns:
            Empty list; these tools report no pending updates.
        """
        return []

    async def _get_version(self) -> str:
        """Return the version printed by ``<command> --version``, or ``""``."""
        proc = await asyncio.create_subprocess_exec(
            self._executable,
            "--version",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            **self._exec_kwargs,
        )
        stdout, _ = await proc.communicate()
        match = _VERSION_PATTERN.search(stdout.decode(errors="replace"))
        return match.group(0) if match else ""

    async def _spawn_update(self) -> asyncio.subprocess.Process:
        """Start ``<command> update`` with the privileges the install needs.

        Returns:
            The running update process.
        """
        if self._kind is InstallKind.ROOT:
            # Drop the user's kwargs: their environment (an nvm node) and their
            # directory (a local .npmrc) must not influence a root process.
            command = root_update_command(
                self._executable, _ROOT_UPDATE_ENV.get(self._command, ())
            )
            options: dict[str, Any] = {"cwd": "/"}
        else:
            command = (self._executable, "update")
            options = self._exec_kwargs
        return await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            **options,
        )

    async def _run_tool_update(
        self,
        report: ProgressCallback,
    ) -> tuple[bool, bool, str]:
        """Run ``<command> update`` and inspect its output.

        Returns:
            Tuple of (ok, package_managed, error message).
        """
        self._process = await self._spawn_update()
        stdout = self._process.stdout
        if not stdout:
            return False, False, "Failed to create subprocess stdout pipe"

        report(
            UpdateProgress(
                phase=UpdatePhase.INSTALLING,
                progress=0.5,
                current_package=self._command,
            )
        )
        last_line = ""
        package_managed = False
        async for line in read_process_lines(stdout):
            last_line = line
            lowered = line.lower()
            if any(marker in lowered for marker in _PACKAGE_MANAGED_MARKERS):
                package_managed = True
            if self._logger:
                self._logger.log(line)
        await self._process.wait()

        if package_managed:
            return True, True, ""
        if self._process.returncode != 0:
            return False, False, last_line or f"{self._command} update failed"
        return True, False, ""

    async def _do_upgrade(
        self,
        report: ProgressCallback,
    ) -> tuple[list[Package], bool, str]:
        """Run ``<command> update`` and report the version change, if any.

        Returns:
            Tuple of (packages, success, error message).
        """
        if self._kind is InstallKind.PACKAGE:
            return [], True, ""

        before = await self._get_version()
        ok, package_managed, error = await self._run_tool_update(report)
        if not ok or package_managed:
            return [], ok, error

        after = await self._get_version()
        if before and not after:
            return [], False, f"{self._command} no longer runs after its update"
        if after and after != before:
            return (
                [Package(name=self._command, old_version=before, new_version=after)],
                True,
                "",
            )
        return [], True, ""
