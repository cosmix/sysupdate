"""Updaters for self-updating command line tools (Claude Code, Codex, Antigravity)."""

import asyncio
import re
import shutil
from pathlib import Path

from sysupdate.utils.user_exec import user_exec_context, user_home

from .base import (
    BaseUpdater,
    Package,
    ProgressCallback,
    UpdatePhase,
    UpdateProgress,
    read_process_lines,
)

_VERSION_PATTERN = re.compile(r"\d+(?:\.\d+)+\S*")

# Output that means a system package manager owns the install, so the tool
# cannot update itself and that package manager's updater handles it.
_PACKAGE_MANAGED_MARKERS = (
    "managed by a package manager",
    "could not detect the codex installation method",
)

# Commands that exit 0 when a system package manager owns the given file path.
_OWNERSHIP_QUERIES = (
    ("pacman", "-Qo"),
    ("dpkg-query", "-S"),
    ("rpm", "-qf"),
)


def _system_candidates(executable: str, home: str) -> list[str]:
    """Return unique resolved and raw paths outside ``home``."""
    path = Path(executable)
    if not path.is_absolute():
        return []
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    candidates: list[str] = []
    for candidate in (resolved, path):
        if candidate.is_relative_to(home):
            continue
        text = str(candidate)
        if text not in candidates:
            candidates.append(text)
    return candidates


async def _owns_path(binary: str, flag: str, target: str) -> bool:
    """Return True when ``binary flag target`` exits with status zero."""
    proc = await asyncio.create_subprocess_exec(
        binary,
        flag,
        target,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        await proc.wait()
    finally:
        if proc.returncode is None:
            proc.kill()
    return proc.returncode == 0


class CliToolUpdater(BaseUpdater):
    """Runs ``<command> update`` for a CLI tool that updates itself."""

    def __init__(self, command: str, display_name: str) -> None:
        super().__init__()
        self._command = command
        self._display_name = display_name
        self._exec_kwargs, self._search_path = user_exec_context()
        self._executable = command

    @property
    def name(self) -> str:
        """Display name for this tool."""
        return self._display_name

    @property
    def _logger_name(self) -> str:
        return self._command

    async def check_available(self) -> bool:
        """Check if the tool is installed.

        Returns:
            True when the tool is installed.
        """
        resolved = shutil.which(self._command, path=self._search_path)
        if resolved is None:
            return False
        self._executable = resolved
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

    async def _is_package_managed(self) -> bool:
        """Return True when a system package manager owns the resolved binary."""
        candidates = _system_candidates(self._executable, user_home(self._exec_kwargs))
        if not candidates:
            return False
        for manager, flag in _OWNERSHIP_QUERIES:
            binary = shutil.which(manager, path=self._search_path)
            if binary is None:
                continue
            for target in candidates:
                if await _owns_path(binary, flag, target):
                    return True
        return False

    async def _run_tool_update(
        self,
        report: ProgressCallback,
    ) -> tuple[bool, bool, str]:
        """Run ``<command> update`` and inspect its output.

        Returns:
            Tuple of (ok, package_managed, error message).
        """
        self._process = await asyncio.create_subprocess_exec(
            self._executable,
            "update",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            **self._exec_kwargs,
        )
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
        if await self._is_package_managed():
            return [], True, ""

        before = await self._get_version()
        ok, package_managed, error = await self._run_tool_update(report)
        if not ok or package_managed:
            return [], ok, error

        after = await self._get_version()
        if after and after != before:
            return (
                [Package(name=self._command, old_version=before, new_version=after)],
                True,
                "",
            )
        return [], True, ""
