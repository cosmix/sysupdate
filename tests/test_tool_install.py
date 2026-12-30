"""Tests for install classification of the self-updating CLI tools."""

import os
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sysupdate.updaters import tool_install
from sysupdate.updaters.cli_tools import CliToolUpdater
from sysupdate.updaters.tool_install import (
    InstallKind,
    classify_install,
    is_root_controlled,
    with_local_bin,
)

TOOLS = ("claude", "codex", "agy")
MANAGERS = (("pacman", "-Qo"), ("dpkg-query", "-S"), ("rpm", "-qf"))
# A sudo invocation: commands run as alice, so ROOT is a possible answer.
AS_ALICE = {"user": 1000, "env": {"HOME": "/home/alice"}}


@contextmanager
def faked_owners(root: Path, users: tuple[Path, ...] = ()):
    """Report everything as root-owned except ``users``.

    Directories above ``root`` are also given safe modes, because the temporary
    directory of the host is usually world-writable.
    """
    real_lstat = os.lstat

    def fake(path, *args, **kwargs):
        info = real_lstat(path, *args, **kwargs)
        entry = Path(path)
        mode = info.st_mode
        if root.is_relative_to(entry) and entry != root:
            mode &= ~0o022
        return SimpleNamespace(st_mode=mode, st_uid=1000 if entry in users else 0)

    with patch("os.lstat", side_effect=fake):
        yield


@pytest.fixture
def root(tmp_path: Path) -> Path:
    base = tmp_path.resolve() / "fs"
    base.mkdir()
    base.chmod(0o755)
    return base


def _file(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    for parent in path.parents:
        if parent.name == "fs":
            break
        parent.chmod(0o755)
    path.write_text("", encoding="utf-8")
    path.chmod(0o755)
    return path


def _link(link: Path, target: str | Path) -> Path:
    link.parent.mkdir(parents=True, exist_ok=True)
    link.parent.chmod(0o755)
    link.symlink_to(target)
    return link


def _npm_install(root: Path, tool: str) -> Path:
    _file(root / "lib" / "node_modules" / tool / "cli.js")
    return _link(root / "bin" / tool, f"../lib/node_modules/{tool}/cli.js")


def _query(answer: int | OSError) -> AsyncMock | OSError:
    if isinstance(answer, OSError):
        return answer
    proc = AsyncMock()
    proc.returncode = answer
    proc.kill = MagicMock()
    return proc


async def _classify(
    executable: Path | str,
    answers: list[int | OSError],
    managers: tuple[str, ...] = ("dpkg-query",),
    exec_kwargs: dict | None = None,
) -> tuple[InstallKind, list[tuple[str, ...]]]:
    """Classify ``executable`` with the given managers and query answers."""

    def which(name, **_kwargs):
        return f"/usr/bin/{name}" if name in managers else None

    with (
        patch("shutil.which", side_effect=which),
        patch(
            "asyncio.create_subprocess_exec",
            side_effect=[_query(answer) for answer in answers],
        ) as spawn,
    ):
        kind = await classify_install(
            str(executable),
            AS_ALICE if exec_kwargs is None else exec_kwargs,
            "/usr/bin",
        )
    return kind, [call.args for call in spawn.call_args_list]


class TestClassifyInstall:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("tool", TOOLS)
    @pytest.mark.parametrize(("manager", "flag"), MANAGERS)
    async def test_owned_path_is_package(self, root, tool, manager, flag):
        executable = _file(root / "bin" / tool)
        kind, queries = await _classify(executable, [0], (manager,))
        assert kind is InstallKind.PACKAGE
        assert queries == [(f"/usr/bin/{manager}", flag, str(executable))]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("tool", TOOLS)
    async def test_unowned_npm_symlink_is_root(self, root, tool):
        executable = _npm_install(root, tool)
        with faked_owners(root):
            kind, queries = await _classify(executable, [1, 1])
        assert kind is InstallKind.ROOT
        assert len(queries) == 2

    @pytest.mark.asyncio
    @pytest.mark.parametrize("tool", TOOLS)
    async def test_unowned_standalone_binary_is_root(self, root, tool):
        executable = _file(root / "bin" / tool)
        with faked_owners(root):
            kind, _ = await _classify(executable, [1])
        assert kind is InstallKind.ROOT

    @pytest.mark.asyncio
    async def test_install_under_user_home_is_user(self, root):
        executable = _file(root / "home" / ".local" / "bin" / "claude")
        kwargs = {"user": 1000, "env": {"HOME": str(root / "home")}}
        with faked_owners(root):
            kind, queries = await _classify(executable, [], exec_kwargs=kwargs)
        assert (kind, queries) == (InstallKind.USER, [])

    @pytest.mark.asyncio
    async def test_install_writable_by_user_is_user(self, root):
        executable = _file(root / "bin" / "codex")
        with faked_owners(root, users=(executable,)):
            kind, _ = await _classify(executable, [1])
        assert kind is InstallKind.USER

    @pytest.mark.asyncio
    async def test_no_package_manager_is_user(self, root):
        executable = _file(root / "bin" / "codex")
        with faked_owners(root):
            kind, queries = await _classify(executable, [], managers=())
        assert (kind, queries) == (InstallKind.USER, [])

    @pytest.mark.asyncio
    async def test_invoking_user_root_is_user(self, root):
        executable = _file(root / "bin" / "codex")
        with faked_owners(root), patch("os.geteuid", return_value=0):
            kind, _ = await _classify(executable, [1], exec_kwargs={})
        assert kind is InstallKind.USER

    @pytest.mark.asyncio
    @pytest.mark.parametrize("answer", [2, OSError("cannot spawn")])
    async def test_inconclusive_query_is_user(self, root, answer):
        executable = _file(root / "bin" / "codex")
        with faked_owners(root):
            kind, _ = await _classify(executable, [answer])
        assert kind is InstallKind.USER

    @pytest.mark.asyncio
    @pytest.mark.parametrize("answer", [2, OSError("cannot spawn")])
    async def test_owner_found_after_inconclusive_query(self, root, answer):
        executable = _file(root / "bin" / "codex")
        kind, _ = await _classify(executable, [answer, 0], ("dpkg-query", "rpm"))
        assert kind is InstallKind.PACKAGE

    @pytest.mark.asyncio
    async def test_snap_launcher_is_package(self, root):
        snap = _file(root / "usr" / "bin" / "snap")
        executable = _link(root / "snap" / "bin" / "codex", snap)
        kind, queries = await _classify(executable, [0])
        assert kind is InstallKind.PACKAGE
        assert queries[0][-1] == str(snap)


class TestIsRootControlled:
    def test_root_chain_passes(self, root):
        executable = _npm_install(root, "codex")
        with faked_owners(root):
            assert is_root_controlled(executable) is True

    @pytest.mark.parametrize("owned", ["lib/tool", "bin/tool", "lib", "bin"])
    def test_user_owned_component_fails(self, root, owned):
        _file(root / "lib" / "tool")
        executable = _link(root / "bin" / "tool", root / "lib" / "tool")
        with faked_owners(root, users=(root / owned,)):
            assert is_root_controlled(executable) is False

    @pytest.mark.parametrize("mode", [0o775, 0o1757])
    def test_writable_parent_fails(self, root, mode):
        executable = _file(root / "bin" / "tool")
        executable.parent.chmod(mode)
        with faked_owners(root):
            assert is_root_controlled(executable) is False

    def test_user_directory_reached_only_through_symlink_fails(self, root):
        _file(root / "other" / "real" / "tool")
        _link(root / "safe" / "hop", root / "other" / "real")
        executable = _link(root / "bin" / "tool", root / "safe" / "hop" / "tool")
        with faked_owners(root, users=(root / "other",)):
            assert is_root_controlled(executable) is False

    def test_relative_symlink_with_dotdot_checks_the_target(self, root):
        target = _file(root / "lib" / "tool")
        executable = _link(root / "bin" / "tool", "../lib/tool")
        with faked_owners(root):
            assert is_root_controlled(executable) is True
        with faked_owners(root, users=(target,)):
            assert is_root_controlled(executable) is False

    def test_symlink_loop_fails(self, root):
        first = _link(root / "bin" / "a", "b")
        _link(root / "bin" / "b", "a")
        with faked_owners(root):
            assert is_root_controlled(first) is False

    def test_missing_file_fails(self, root):
        with faked_owners(root):
            assert is_root_controlled(root / "missing") is False

    def test_directory_fails(self, root):
        with faked_owners(root):
            assert is_root_controlled(root) is False

    def test_relative_path_fails(self, root, monkeypatch):
        _file(root / "tool")
        _file(root / "bin" / "tool")
        monkeypatch.chdir(root)
        with faked_owners(root):
            assert is_root_controlled(Path("bin/tool")) is False


class TestLocalBin:
    def test_appended_when_absent(self):
        assert with_local_bin("/a:/usr/bin") == "/a:/usr/bin:/usr/local/bin"

    def test_present_path_is_unchanged(self):
        assert with_local_bin("/usr/local/bin:/a") == "/usr/local/bin:/a"

    def test_none_uses_default_path(self):
        assert with_local_bin(None) == f"{os.defpath}:/usr/local/bin"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("user_copy", [False, True])
    async def test_search_falls_back_to_local_bin(self, root, monkeypatch, user_copy):
        system = _file(root / "local" / "codex")
        (root / "user").mkdir()
        expected = _file(root / "user" / "codex") if user_copy else system
        monkeypatch.setattr(tool_install, "LOCAL_BIN", str(system.parent))
        monkeypatch.setenv("PATH", str(root / "user"))
        with patch("os.geteuid", return_value=1000):
            updater = CliToolUpdater("codex", "Codex CLI")
        with patch(
            "sysupdate.updaters.cli_tools.classify_install",
            return_value=InstallKind.USER,
        ):
            assert await updater.check_available() is True
        assert updater._executable == str(expected)
