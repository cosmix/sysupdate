"""PacmanUpdater against real pacman output captured on CachyOS (non-TTY)."""

from unittest.mock import MagicMock, patch

from sysupdate.updaters.base import UpdatePhase, UpdateProgress
from sysupdate.updaters.pacman import PacmanUpdater
from tests.proc_helpers import fake_proc

CHECKUPDATES = (
    "linux-cachyos 6.12.1-2 -> 6.12.2-1\n"
    "mesa 1:25.0.1-1.1 -> 1:25.0.2-1.1\n"
    "cachyos-settings 1:1.1.0-1 -> 1:1.1.1-1\n"
)

EXPECTED = [
    ("linux-cachyos", "6.12.1-2", "6.12.2-1"),
    ("mesa", "1:25.0.1-1.1", "1:25.0.2-1.1"),
    ("cachyos-settings", "1:1.1.0-1", "1:1.1.1-1"),
]

SYU = (
    ":: Synchronizing package databases...\n"
    "cachyos-v3 downloading...\n"
    "cachyos-core-v3 downloading...\n"
    "cachyos-extra-v3 downloading...\n"
    "cachyos downloading...\n"
    "core downloading...\n"
    "extra downloading...\n"
    "multilib downloading...\n"
    ":: Starting full system upgrade...\n"
    "warning: binutils: local (2.47-4) is newer than cachyos-v3 (2.47-2)\n"
    "resolving dependencies...\n"
    "looking for conflicting packages...\n"
    "Package (3)  Old Version  New Version  Net Change  Download Size\n"
    "cachyos-core-v3/linux-cachyos  6.12.1-2  6.12.2-1  0.50 MiB  130.00 MiB\n"
    "cachyos-extra-v3/mesa  1:25.0.1-1.1  1:25.0.2-1.1  0.10 MiB  20.00 MiB\n"
    "cachyos/cachyos-settings  1:1.1.0-1  1:1.1.1-1  0.01 MiB  0.05 MiB\n"
    "Total Download Size:   150.05 MiB\n"
    "Total Installed Size:  180.00 MiB\n"
    "Net Upgrade Size:      0.61 MiB\n"
    ":: Proceed with installation? [Y/n]\n"
    ":: Retrieving packages...\n"
    "linux-cachyos-6.12.2-1-x86_64_v3 downloading...\n"
    "mesa-1:25.0.2-1.1-x86_64_v3 downloading...\n"
    "cachyos-settings-1:1.1.1-1-any downloading...\n"
    "checking keyring...\n"
    "checking package integrity...\n"
    "loading package files...\n"
    "checking for file conflicts...\n"
    ":: Processing package changes...\n"
    "upgrading linux-cachyos...\n"
    "upgrading mesa...\n"
    "installing newdep...\n"
    "upgrading cachyos-settings...\n"
    ":: Running post-transaction hooks...\n"
    "(1/2) Updating CachyOS specific configuration.\n"
    "(2/2) Arming ConditionNeedsUpdate...\n"
)


async def test_check_updates_keeps_cachyos_versions() -> None:
    """Keep epochs and rebuilt pkgrel suffixes from checkupdates output."""
    with (
        patch("sysupdate.updaters.pacman.command_on_path", return_value=True),
        patch("asyncio.create_subprocess_exec", return_value=fake_proc(CHECKUPDATES)),
    ):
        packages = await PacmanUpdater().check_updates()

    assert [(p.name, p.old_version, p.new_version) for p in packages] == EXPECTED


async def test_upgrade_records_cachyos_packages() -> None:
    """Record CachyOS upgrades and run plain pacman -Syu without Omarchy args."""
    updater = PacmanUpdater()
    progress_updates: list[UpdateProgress] = []

    def track(update: UpdateProgress) -> None:
        progress_updates.append(update)

    with (
        patch("os.geteuid", return_value=1000),
        patch("sysupdate.updaters.pacman.command_on_path", return_value=True),
        patch("sysupdate.updaters.base.UpdateLogger", return_value=MagicMock()),
        patch(
            "asyncio.create_subprocess_exec",
            side_effect=[fake_proc(CHECKUPDATES), fake_proc(SYU)],
        ) as mock_exec,
    ):
        result = await updater.run_update(callback=track, dry_run=False)

    assert result.success
    assert [(p.name, p.old_version, p.new_version) for p in result.packages] == EXPECTED
    phases = {update.phase for update in progress_updates}
    assert {
        UpdatePhase.DOWNLOADING,
        UpdatePhase.INSTALLING,
        UpdatePhase.COMPLETE,
    } <= phases
    assert mock_exec.call_args_list[1].args == (
        "sudo",
        "pacman",
        "-Syu",
        "--noconfirm",
        "--color",
        "never",
    )


async def test_plain_lines_report_install_progress() -> None:
    """Strip trailing dots from plain install lines and clamp progress at 1.0."""
    updater = PacmanUpdater()
    progress_updates: list[UpdateProgress] = []

    def track(update: UpdateProgress) -> None:
        progress_updates.append(update)

    with (
        patch("sysupdate.updaters.pacman.command_on_path", return_value=True),
        patch("sysupdate.updaters.base.UpdateLogger", return_value=MagicMock()),
        patch(
            "asyncio.create_subprocess_exec",
            side_effect=[fake_proc(CHECKUPDATES), fake_proc(SYU)],
        ),
    ):
        result = await updater.run_update(callback=track, dry_run=False)

    assert result.success
    install_updates = [u for u in progress_updates if u.phase == UpdatePhase.INSTALLING]
    assert install_updates
    assert all(u.progress <= 1.0 for u in install_updates)
    assert all(not u.current_package.endswith("...") for u in install_updates)
    completed = [u.completed_packages for u in install_updates]
    assert completed == sorted(completed)
    reported_pkgs = {u.current_package for u in install_updates}
    assert {"linux-cachyos", "mesa", "newdep"} <= reported_pkgs
    assert "cachyos-settings" in {p.name for p in result.packages}
