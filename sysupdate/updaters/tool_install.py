"""Where a command line tool is installed, and who is allowed to update it."""

import asyncio
import os
import shutil
import stat
from enum import Enum
from pathlib import Path
from typing import Any

from sysupdate.utils.user_exec import runs_as_root, sudo_prefix, user_home

LOCAL_BIN = "/usr/local/bin"
SYSTEM_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

# Commands that exit 0 when a system package manager owns the given file path,
# and 1 when it does not.
_OWNERSHIP_QUERIES = (
    ("pacman", "-Qo"),
    ("dpkg-query", "-S"),
    ("rpm", "-qf"),
)
_NOT_OWNED = 1
_MAX_SYMLINK_HOPS = 40
_GROUP_OTHER_WRITE = stat.S_IWGRP | stat.S_IWOTH


class InstallKind(Enum):
    """Who updates an installed tool."""

    PACKAGE = "package"  # a system package manager owns it and updates it
    ROOT = "root"  # root-owned with no package owner: update as root
    USER = "user"  # everything else: update as the invoking user


def with_local_bin(path: str | None) -> str:
    """Append ``/usr/local/bin`` to a search path that lacks it.

    sudo's ``secure_path`` omits it on RHEL-family systems.

    Returns:
        The search path, with existing entries in their original order.

    """
    if path is None:
        path = os.defpath
    if LOCAL_BIN in path.split(os.pathsep):
        return path
    return f"{path}{os.pathsep}{LOCAL_BIN}" if path else LOCAL_BIN


def _only_root_can_write(info: os.stat_result) -> bool:
    # Group write is refused whatever the group: with POSIX ACLs the group bits
    # hold the ACL mask, so this also catches named users granted write access.
    return info.st_uid == 0 and not info.st_mode & _GROUP_OTHER_WRITE


def _walk_is_root_controlled(path: Path) -> bool:
    """Follow ``path`` one component at a time, checking each one on the way.

    Returns:
        True when every component passes and the target is a regular file.

    """
    current = Path(path.anchor)
    info = os.lstat(current)
    if not _only_root_can_write(info):
        return False
    pending = list(path.parts[1:])
    hops = 0
    while pending:
        part = pending.pop(0)
        if part == "..":
            # ``current`` holds no symlinks, so its parent is the real parent.
            current = current.parent
            info = os.lstat(current)
            continue
        entry = current / part
        info = os.lstat(entry)
        if not stat.S_ISLNK(info.st_mode):
            if not _only_root_can_write(info):
                return False
            current = entry
            continue
        hops += 1
        if info.st_uid != 0 or hops > _MAX_SYMLINK_HOPS:
            return False
        target = entry.readlink()
        if target.is_absolute():
            current = Path(target.anchor)
            pending[:0] = target.parts[1:]
        else:
            pending[:0] = target.parts
    return stat.S_ISREG(info.st_mode)


def is_root_controlled(path: Path) -> bool:
    """Return True when only root can change what executing ``path`` runs.

    Every directory, symlink and file on the way to the final regular file
    must be owned by root, and none of the directories or files may be group-
    or world-writable. Anything that cannot be inspected counts as unsafe.
    """
    if not path.is_absolute():
        return False
    try:
        return _walk_is_root_controlled(path)
    except OSError:
        return False


def _system_candidates(executable: str, home: str) -> list[str]:
    """Return unique resolved and raw paths outside ``home``."""
    path = Path(executable)
    if not path.is_absolute():
        return []
    try:
        resolved = path.resolve()
    except (OSError, RuntimeError):  # RuntimeError: symlink loop before 3.13
        resolved = path
    candidates: list[str] = []
    for candidate in (resolved, path):
        if candidate.is_relative_to(home):
            continue
        text = str(candidate)
        if text not in candidates:
            candidates.append(text)
    return candidates


async def _ownership_exit_code(binary: str, flag: str, target: str) -> int | None:
    """Return the exit code of ``binary flag target``, or None if it cannot run."""
    try:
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
    except OSError:
        return None
    return proc.returncode


async def classify_install(
    executable: str,
    exec_kwargs: dict[str, Any],
    search_path: str | None,
) -> InstallKind:
    """Decide who updates the tool at ``executable``.

    ROOT requires a definite "not owned" answer from every installed package
    manager, since updating as root could otherwise overwrite a packaged file.

    Returns:
        The install kind.

    """
    candidates = _system_candidates(executable, user_home(exec_kwargs))
    answers: list[int | None] = []
    for manager, flag in _OWNERSHIP_QUERIES:
        binary = shutil.which(manager, path=search_path)
        if binary is None:
            continue
        for target in candidates:
            answer = await _ownership_exit_code(binary, flag, target)
            if answer == 0:
                return InstallKind.PACKAGE
            answers.append(answer)
    if (
        answers
        and all(answer == _NOT_OWNED for answer in answers)
        and not runs_as_root(exec_kwargs)
        and is_root_controlled(Path(executable))
    ):
        return InstallKind.ROOT
    return InstallKind.USER


def root_update_command(
    executable: str, extra_env: tuple[str, ...] = ()
) -> tuple[str, ...]:
    """Return the command that updates a root-owned install.

    HOME and PATH are fixed so the update leaves no root-owned files in the
    user's home and never picks up programs the user controls. ``extra_env``
    holds further ``NAME=value`` settings.

    Returns:
        Command arguments, prefixed with ``sudo`` when not already root.

    """
    return (
        *sudo_prefix(),
        "env",
        "HOME=/root",
        f"PATH={SYSTEM_PATH}",
        *extra_env,
        executable,
        "update",
    )
