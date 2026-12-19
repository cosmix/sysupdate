"""Binary detection and replacement utilities for self-update."""

import asyncio
import os
import platform
import shutil
import sys
from pathlib import Path

from sysupdate.utils.user_exec import is_root


def get_architecture() -> str:
    """Detect system architecture.

    Returns:
        "x86_64" or "aarch64"

    Raises:
        RuntimeError: If architecture is not supported

    """
    machine = platform.machine().lower()

    arch_map = {
        "x86_64": "x86_64",
        "amd64": "x86_64",
        "aarch64": "aarch64",
        "arm64": "aarch64",
    }

    arch = arch_map.get(machine)
    if arch is None:
        msg = (
            f"Unsupported architecture: {machine}. "
            "Supported architectures: x86_64, aarch64"
        )
        raise RuntimeError(msg)

    return arch


def get_binary_path() -> Path:
    """Find the current sysupdate binary path.

    Detection order:
    1. PYAPP environment variable (set by PyApp when PYAPP_PASS_LOCATION=true)
    2. Parent process /proc/<ppid>/exe (for some PyApp configurations)
    3. sys.executable (for direct PyApp or venv installs)
    4. PATH lookup via shutil.which

    Returns:
        Path to current binary

    Raises:
        RuntimeError: If binary cannot be found

    """
    # Check PYAPP environment variable first (PyApp sets this to the binary path
    # when PYAPP_PASS_LOCATION=true is enabled during build)
    pyapp_path = os.environ.get("PYAPP", "")
    if pyapp_path and pyapp_path != "1":
        # PYAPP contains an actual path, not just the flag "1"
        pyapp_binary = Path(pyapp_path)
        if "sysupdate" not in pyapp_binary.name:
            msg = (
                f"PYAPP environment variable points to '{pyapp_binary}' which "
                "does not appear to be a sysupdate binary. "
                "The filename must contain 'sysupdate'."
            )
            raise RuntimeError(msg)
        if not pyapp_binary.exists() or not pyapp_binary.is_file():
            msg = (
                f"PYAPP environment variable points to '{pyapp_binary}' which "
                "does not exist or is not a regular file."
            )
            raise RuntimeError(msg)
        if not os.access(pyapp_binary, os.X_OK):
            msg = (
                f"PYAPP environment variable points to '{pyapp_binary}' which "
                "is not executable."
            )
            raise RuntimeError(msg)
        return pyapp_binary

    # Check parent process (for PyApp: the wrapper that spawned Python)
    # Note: This may not work if PyApp uses exec() which replaces the process
    ppid = os.getppid()
    try:
        parent_exe = Path(f"/proc/{ppid}/exe").resolve()
        if parent_exe.name == "sysupdate":
            return parent_exe
    except (OSError, PermissionError):
        pass

    # Check sys.executable (for direct PyApp or venv installs)
    if sys.executable:
        exe_path = Path(sys.executable)
        if exe_path.name in {"sysupdate", "sysupdate.exe"}:
            return exe_path

    # Check PATH
    which_result = shutil.which("sysupdate")
    if which_result:
        return Path(which_result).resolve()

    msg = (
        "Could not locate sysupdate binary. "
        "Please ensure sysupdate is installed and in PATH."
    )
    raise RuntimeError(msg)


def get_expected_asset_name(arch: str) -> str:
    """Get expected GitHub release asset name for architecture.

    Args:
        arch: Architecture string ("x86_64" or "aarch64")

    Returns:
        Expected asset name format: "sysupdate-linux-{arch}"

    """
    return f"sysupdate-linux-{arch}"


def can_write_to_path(path: Path) -> bool:
    """Check if we have write permission to a path.

    Args:
        path: Path to check

    Returns:
        True if writable, False otherwise

    """
    if not path.exists():
        # Check parent directory
        return can_write_to_path(path.parent) if path.parent != path else False

    # For existing files/directories, check write permission
    return os.access(path, os.W_OK)


def _check_replacement_paths(current_path: Path, new_binary_path: Path) -> str:
    """Validate both binaries and make the new one executable.

    Returns:
        An error message, or an empty string when replacement may proceed.

    """
    # Validate current_path points to an actual sysupdate binary
    if "sysupdate" not in current_path.name:
        return (
            f"Refusing to replace '{current_path}': filename does not contain "
            "'sysupdate'. This safety check prevents overwriting unrelated binaries."
        )

    if not new_binary_path.exists():
        return f"New binary does not exist: {new_binary_path}"

    if not new_binary_path.is_file():
        return f"New binary path is not a file: {new_binary_path}"

    if not current_path.exists():
        return f"Current binary does not exist: {current_path}"

    # Make new binary executable
    try:
        new_binary_path.chmod(0o755)
    except PermissionError:
        return f"Cannot make new binary executable: {new_binary_path}"
    return ""


async def replace_binary(
    current_path: Path,
    new_binary_path: Path,
) -> tuple[bool, str]:
    """Replace the current binary with a new one atomically.

    Uses sudo only for a non-root caller without write permission.
    Replacement is atomic using rename to avoid corruption.

    Args:
        current_path: Path to current binary
        new_binary_path: Path to new binary (will be moved, not copied)

    Returns:
        Tuple of (success, error_message)
        On success, error_message is empty string

    """
    precheck_error = _check_replacement_paths(current_path, new_binary_path)
    if precheck_error:
        return False, precheck_error

    needs_sudo = not is_root() and not can_write_to_path(current_path)

    # Create backup path (same directory as current)
    backup_path = current_path.with_suffix(".bak")

    replace = _replace_with_sudo if needs_sudo else _replace_direct
    try:
        return await replace(current_path, new_binary_path, backup_path)
    except (OSError, UnicodeDecodeError) as e:
        return False, f"Unexpected error during binary replacement: {e}"


async def _replace_with_sudo(
    current_path: Path,
    new_binary_path: Path,
    backup_path: Path,
) -> tuple[bool, str]:
    """Replace binary using sudo commands.

    Args:
        current_path: Path to current binary
        new_binary_path: Path to new binary
        backup_path: Path to backup current binary

    Returns:
        Tuple of (success, error_message)

    """
    # Step 1: Backup current binary
    proc = await asyncio.create_subprocess_exec(
        "sudo",
        "mv",
        str(current_path),
        str(backup_path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await proc.communicate()

    if proc.returncode != 0:
        error = stderr.decode().strip() if stderr else "Failed to backup current binary"
        return False, f"Backup failed: {error}"

    # Step 2: Move new binary to target location
    proc = await asyncio.create_subprocess_exec(
        "sudo",
        "mv",
        str(new_binary_path),
        str(current_path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await proc.communicate()

    if proc.returncode != 0:
        error = stderr.decode().strip() if stderr else "Failed to move new binary"
        # Restore backup
        restore_proc = await asyncio.create_subprocess_exec(
            "sudo",
            "mv",
            str(backup_path),
            str(current_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await restore_proc.communicate()
        return False, f"Move failed: {error}. Backup restored."

    # Step 3: Remove backup on success
    proc = await asyncio.create_subprocess_exec(
        "sudo",
        "rm",
        str(backup_path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    await proc.communicate()

    return True, ""


def _move_with_backup(
    current_path: Path, new_binary_path: Path, backup_path: Path
) -> tuple[bool, str]:
    """Back up the current binary, move the new one in, drop the backup.

    Returns:
        Tuple of (success, error message); the message is empty on success.
    """
    try:
        # Step 1: Backup current binary
        shutil.move(str(current_path), str(backup_path))

        # Step 2: Move new binary to target location
        try:
            shutil.move(str(new_binary_path), str(current_path))
        except OSError as e:
            # Restore backup on failure
            shutil.move(str(backup_path), str(current_path))
            return False, f"Move failed: {e}. Backup restored."

        # Step 3: Remove backup on success
        backup_path.unlink(missing_ok=True)
    except OSError as e:
        return False, f"Direct replacement failed: {e}"
    else:
        return True, ""


def _replace_direct_blocking(
    current_path: Path,
    new_binary_path: Path,
    backup_path: Path,
) -> tuple[bool, str]:
    """Replace binary without sudo using blocking filesystem calls.

    Returns:
        Tuple of (success, error message); the message is empty on success.
    """
    # Try atomic rename first (works on same filesystem, POSIX atomic)
    try:
        new_binary_path.replace(current_path)
    except OSError:
        # Rename fails across filesystems; fall back to backup-move-restore
        return _move_with_backup(current_path, new_binary_path, backup_path)
    return True, ""


async def _replace_direct(
    current_path: Path,
    new_binary_path: Path,
    backup_path: Path,
) -> tuple[bool, str]:
    """Replace binary directly without sudo.

    Args:
        current_path: Path to current binary
        new_binary_path: Path to new binary
        backup_path: Path to backup current binary

    Returns:
        Tuple of (success, error_message)

    """
    return await asyncio.to_thread(
        _replace_direct_blocking, current_path, new_binary_path, backup_path
    )
