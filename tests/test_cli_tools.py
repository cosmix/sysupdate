"""Tests for the CLI tool updaters (Claude Code, Codex, Antigravity)."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sysupdate.updaters.cli_tools import CliToolUpdater
from sysupdate.updaters.tool_install import SYSTEM_PATH, InstallKind


def _version_proc(text: str) -> AsyncMock:
    proc = AsyncMock()
    proc.communicate = AsyncMock(return_value=(text.encode(), b""))
    return proc


def _update_proc(chunks: list[bytes], returncode: int = 0) -> AsyncMock:
    proc = AsyncMock()
    proc.returncode = returncode
    proc.stdout = AsyncMock()
    proc.stdout.read = AsyncMock(side_effect=chunks)
    proc.wait = AsyncMock()
    proc.kill = MagicMock()
    return proc


def _owner_proc(returncode: int) -> AsyncMock:
    proc = AsyncMock()
    proc.returncode = returncode
    proc.wait = AsyncMock()
    proc.kill = MagicMock()
    return proc


@pytest.fixture
def updater() -> CliToolUpdater:
    with patch("os.geteuid", return_value=1000):
        return CliToolUpdater("claude", "Claude Code")


_PW = SimpleNamespace(
    pw_name="alice",
    pw_uid=1000,
    pw_gid=1001,
    pw_dir="/home/alice",
    pw_shell="/bin/zsh",
)


def _root_updater() -> CliToolUpdater:
    with (
        patch("os.geteuid", return_value=0),
        patch.dict("os.environ", {"SUDO_USER": "alice", "PATH": "/usr/bin"}),
        patch("pwd.getpwnam", return_value=_PW),
        patch("os.getgrouplist", return_value=[1001, 27]),
    ):
        return CliToolUpdater("claude", "Claude Code")


class TestCliToolUpdater:
    def test_names(self, updater):
        assert updater.name == "Claude Code"
        assert updater._logger_name == "claude"

    @pytest.mark.asyncio
    async def test_available(self, updater):
        with (
            patch("shutil.which", return_value="/usr/bin/claude") as which,
            patch(
                "sysupdate.updaters.cli_tools.classify_install",
                return_value=InstallKind.USER,
            ),
        ):
            assert await updater.check_available() is True
        assert which.call_args.args == ("claude",)
        assert updater._executable == "/usr/bin/claude"

    @pytest.mark.asyncio
    async def test_unavailable(self, updater):
        with patch("shutil.which", return_value=None):
            assert await updater.check_available() is False

    @pytest.mark.asyncio
    async def test_non_root_passes_no_user_kwargs(self, updater):
        procs = [_version_proc("1.0.0\n")]
        with patch("asyncio.create_subprocess_exec", side_effect=procs) as mock_exec:
            await updater._get_version()
        kwargs = mock_exec.call_args.kwargs
        for key in ("user", "group", "extra_groups", "cwd", "env"):
            assert key not in kwargs

    @pytest.mark.asyncio
    async def test_sudo_user_runs_as_that_user(self):
        updater = _root_updater()
        procs = [
            _version_proc("1.0.0\n"),
            _update_proc([b""]),
            _version_proc("1.0.0\n"),
        ]
        with (
            patch(
                "shutil.which", return_value="/home/alice/.local/bin/claude"
            ) as which,
            patch("asyncio.create_subprocess_exec", side_effect=procs) as mock_exec,
        ):
            assert await updater.check_available() is True
            await updater._do_upgrade(lambda _: None)
        assert which.call_args.kwargs["path"].startswith("/home/alice/.local/bin:")
        assert mock_exec.call_count == 3
        for call in mock_exec.call_args_list:
            assert call.args[0] == "/home/alice/.local/bin/claude"
            kwargs = call.kwargs
            assert kwargs["user"] == 1000
            assert kwargs["group"] == 1001
            assert kwargs["extra_groups"] == [1001, 27]
            assert kwargs["cwd"] == "/home/alice"
            assert kwargs["env"]["HOME"] == "/home/alice"
            assert kwargs["env"]["USER"] == "alice"
            assert kwargs["env"]["PATH"].startswith("/home/alice/.local/bin:")

    @pytest.mark.asyncio
    async def test_dry_run_reports_nothing(self, updater):
        assert await updater.check_updates() == []

    @pytest.mark.asyncio
    async def test_version_changed(self, updater):
        procs = [
            _version_proc("2.1.3 (Claude Code)\n"),
            _update_proc([b"Updating...\n", b"Done\n", b""]),
            _version_proc("2.1.4 (Claude Code)\n"),
        ]
        with patch("asyncio.create_subprocess_exec", side_effect=procs):
            packages, success, error = await updater._do_upgrade(lambda _: None)
        assert success is True
        assert error == ""
        assert [(p.name, p.old_version, p.new_version) for p in packages] == [
            ("claude", "2.1.3", "2.1.4")
        ]

    @pytest.mark.asyncio
    async def test_version_unchanged(self):
        updater = CliToolUpdater("codex", "Codex CLI")
        procs = [
            _version_proc("codex-cli 0.40.0\n"),
            _update_proc([b"Already up to date\n", b""]),
            _version_proc("codex-cli 0.40.0\n"),
        ]
        with patch("asyncio.create_subprocess_exec", side_effect=procs):
            packages, success, _ = await updater._do_upgrade(lambda _: None)
        assert packages == []
        assert success is True

    @pytest.mark.asyncio
    async def test_nonzero_exit_returns_last_line(self, updater):
        procs = [
            _version_proc("2.1.3 (Claude Code)\n"),
            _update_proc([b"starting\n", b"permission denied\n", b""], returncode=1),
        ]
        with patch("asyncio.create_subprocess_exec", side_effect=procs):
            packages, success, error = await updater._do_upgrade(lambda _: None)
        assert packages == []
        assert success is False
        assert error == "permission denied"

    @pytest.mark.asyncio
    async def test_package_managed_install_is_not_a_failure(self):
        updater = CliToolUpdater("codex", "Codex CLI")
        procs = [
            _version_proc("codex-cli 0.40.0\n"),
            _update_proc(
                [
                    b"Error: Could not detect the Codex installation method. "
                    b"Please update manually: https://developers.openai.com/codex/cli/\n",
                    b"",
                ],
                returncode=1,
            ),
        ]
        with patch("asyncio.create_subprocess_exec", side_effect=procs):
            packages, success, error = await updater._do_upgrade(lambda _: None)
        assert (packages, success, error) == ([], True, "")

    @pytest.mark.asyncio
    async def test_nonzero_exit_without_output(self, updater):
        procs = [
            _version_proc("2.1.3 (Claude Code)\n"),
            _update_proc([b""], returncode=2),
        ]
        with patch("asyncio.create_subprocess_exec", side_effect=procs):
            _, success, error = await updater._do_upgrade(lambda _: None)
        assert success is False
        assert error == "claude update failed"

    @pytest.mark.asyncio
    async def test_pacman_owned_agy_skips_self_update(self):
        with (
            patch("os.geteuid", return_value=0),
            patch.dict("os.environ", {"SUDO_USER": "alice", "PATH": "/usr/bin"}),
            patch("pwd.getpwnam", return_value=_PW),
            patch("os.getgrouplist", return_value=[1001, 27]),
        ):
            updater = CliToolUpdater("agy", "Antigravity CLI")
        paths = {"agy": "/usr/bin/agy", "pacman": "/usr/bin/pacman"}
        with (
            patch("shutil.which", side_effect=lambda cmd, **_kw: paths.get(cmd)),
            patch(
                "asyncio.create_subprocess_exec", side_effect=[_owner_proc(0)]
            ) as mock_exec,
        ):
            assert await updater.check_available() is True
            result = await updater._do_upgrade(lambda _: None)
        assert result == ([], True, "")
        assert mock_exec.call_count == 1
        assert mock_exec.call_args.args == ("/usr/bin/pacman", "-Qo", "/usr/bin/agy")

    @pytest.mark.asyncio
    async def test_pacman_owned_agy_as_direct_root_skips_self_update(self):
        with (
            patch("os.geteuid", return_value=0),
            patch.dict("os.environ", {"PATH": "/usr/bin"}, clear=True),
        ):
            updater = CliToolUpdater("agy", "Antigravity CLI")
        paths = {"agy": "/usr/bin/agy", "pacman": "/usr/bin/pacman"}
        with (
            patch("pathlib.Path.home", return_value=Path("/root")),
            patch("shutil.which", side_effect=lambda cmd, **_kw: paths.get(cmd)),
            patch(
                "asyncio.create_subprocess_exec", side_effect=[_owner_proc(0)]
            ) as mock_exec,
        ):
            assert await updater.check_available() is True
            result = await updater._do_upgrade(lambda _: None)
        assert result == ([], True, "")
        assert mock_exec.call_count == 1
        assert mock_exec.call_args.args == ("/usr/bin/pacman", "-Qo", "/usr/bin/agy")

    @pytest.mark.asyncio
    async def test_unowned_system_path_runs_self_update(self):
        with patch("os.geteuid", return_value=1000):
            updater = CliToolUpdater("agy", "Antigravity CLI")
        paths = {"agy": "/usr/local/bin/agy", "pacman": "/usr/bin/pacman"}
        procs = [
            _owner_proc(1),
            _version_proc("1.6.5\n"),
            _update_proc([b"Updated\n", b""]),
            _version_proc("1.6.6\n"),
        ]
        with (
            patch("shutil.which", side_effect=lambda cmd, **_kw: paths.get(cmd)),
            patch(
                "sysupdate.updaters.tool_install.is_root_controlled",
                return_value=False,
            ),
            patch("asyncio.create_subprocess_exec", side_effect=procs) as mock_exec,
        ):
            assert await updater.check_available() is True
            packages, success, error = await updater._do_upgrade(lambda _: None)
        assert success is True
        assert error == ""
        assert [(p.name, p.old_version, p.new_version) for p in packages] == [
            ("agy", "1.6.5", "1.6.6")
        ]
        assert mock_exec.call_args_list[0].args == (
            "/usr/bin/pacman",
            "-Qo",
            "/usr/local/bin/agy",
        )

    @pytest.mark.asyncio
    async def test_user_symlink_to_system_package_skips_self_update(self, tmp_path):
        home = tmp_path / "home" / "alice"
        user_bin = home / ".local" / "bin"
        sys_bin = tmp_path / "usr" / "bin"
        user_bin.mkdir(parents=True)
        sys_bin.mkdir(parents=True)
        sys_agy = sys_bin / "agy"
        sys_agy.write_text("", encoding="utf-8")
        user_agy = user_bin / "agy"
        user_agy.symlink_to(sys_agy)
        pw = SimpleNamespace(**{**_PW.__dict__, "pw_dir": str(home)})
        with (
            patch("os.geteuid", return_value=0),
            patch.dict("os.environ", {"SUDO_USER": "alice", "PATH": "/usr/bin"}),
            patch("pwd.getpwnam", return_value=pw),
            patch("os.getgrouplist", return_value=[1001, 27]),
        ):
            updater = CliToolUpdater("agy", "Antigravity CLI")
        paths = {"agy": str(user_agy), "pacman": "/usr/bin/pacman"}
        with (
            patch("shutil.which", side_effect=lambda cmd, **_kw: paths.get(cmd)),
            patch(
                "asyncio.create_subprocess_exec", side_effect=[_owner_proc(0)]
            ) as mock_exec,
        ):
            assert await updater.check_available() is True
            result = await updater._do_upgrade(lambda _: None)
        assert result == ([], True, "")
        assert mock_exec.call_count == 1
        assert mock_exec.call_args.args == ("/usr/bin/pacman", "-Qo", str(sys_agy))


def _upgrade_procs(update: AsyncMock) -> list[AsyncMock]:
    return [_version_proc("1.0.0\n"), update, _version_proc("1.0.1\n")]


class TestRootOwnedInstall:
    @pytest.mark.asyncio
    async def test_under_sudo_updates_as_root_and_reads_version_as_user(self):
        updater = _root_updater()
        updater._executable = "/usr/local/bin/claude"
        updater._kind = InstallKind.ROOT
        procs = _upgrade_procs(_update_proc([b""]))
        with (
            patch("os.geteuid", return_value=0),
            patch("asyncio.create_subprocess_exec", side_effect=procs) as mock_exec,
        ):
            packages, success, _ = await updater._do_upgrade(lambda _: None)
        assert success is True
        assert [p.new_version for p in packages] == ["1.0.1"]
        before, update, after = mock_exec.call_args_list
        assert update.args == (
            "env",
            "HOME=/root",
            f"PATH={SYSTEM_PATH}",
            "npm_config_allow_scripts=@anthropic-ai/claude-code",
            "/usr/local/bin/claude",
            "update",
        )
        assert update.kwargs["cwd"] == "/"
        for key in ("user", "group", "extra_groups", "env"):
            assert key not in update.kwargs
        for call in (before, after):
            assert call.args == ("/usr/local/bin/claude", "--version")
            assert call.kwargs["user"] == 1000
            assert call.kwargs["env"]["HOME"] == "/home/alice"

    @pytest.mark.asyncio
    async def test_as_normal_user_updates_through_sudo(self, updater):
        updater._kind = InstallKind.ROOT
        procs = _upgrade_procs(_update_proc([b""]))
        with (
            patch("os.geteuid", return_value=1000),
            patch("asyncio.create_subprocess_exec", side_effect=procs) as mock_exec,
        ):
            await updater._do_upgrade(lambda _: None)
        assert mock_exec.call_args_list[1].args[:3] == ("sudo", "env", "HOME=/root")

    @pytest.mark.asyncio
    async def test_failed_root_update_reports_last_line(self, updater):
        updater._kind = InstallKind.ROOT
        procs = _upgrade_procs(
            _update_proc([b"starting\n", b"disk full\n", b""], returncode=1)
        )
        with patch("asyncio.create_subprocess_exec", side_effect=procs):
            result = await updater._do_upgrade(lambda _: None)
        assert result == ([], False, "disk full")

    @pytest.mark.asyncio
    async def test_only_claude_gets_its_install_script_allowed(self):
        with patch("os.geteuid", return_value=1000):
            updater = CliToolUpdater("codex", "Codex CLI")
        updater._kind = InstallKind.ROOT
        procs = _upgrade_procs(_update_proc([b""]))
        with patch("asyncio.create_subprocess_exec", side_effect=procs) as mock_exec:
            await updater._do_upgrade(lambda _: None)
        assert not any("allow_scripts" in a for a in mock_exec.call_args_list[1].args)

    @pytest.mark.asyncio
    async def test_tool_broken_by_its_update_is_a_failure(self, updater):
        procs = [_version_proc("1.0.0\n"), _update_proc([b""]), _version_proc("")]
        with patch("asyncio.create_subprocess_exec", side_effect=procs):
            result = await updater._do_upgrade(lambda _: None)
        assert result == ([], False, "claude no longer runs after its update")

    @pytest.mark.asyncio
    async def test_package_owned_spawns_nothing(self, updater):
        updater._kind = InstallKind.PACKAGE
        with patch("asyncio.create_subprocess_exec") as mock_exec:
            result = await updater._do_upgrade(lambda _: None)
        assert result == ([], True, "")
        mock_exec.assert_not_called()

    def test_sudo_user_env_path_gains_local_bin(self):
        updater = _root_updater()
        assert updater._exec_kwargs["env"]["PATH"].endswith(":/usr/local/bin")
        assert updater._search_path.endswith(":/usr/local/bin")
