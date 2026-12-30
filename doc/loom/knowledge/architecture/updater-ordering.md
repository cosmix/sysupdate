# Updater Ordering

> Updater run order (OrderGate), user-level updaters, Omarchy handling

## Run order and user-level updaters

Updaters run concurrently except where UpdaterConfig.after (sysupdate/app.py) names predecessors. OrderGate (sysupdate/ordering.py) waits for those that are running and reports a skipped update as a failure if a predecessor failed. Pacman, Omarchy migrations and AUR run in that order because they share the pacman database lock.

AUR, mise, Omarchy and per-user CLI tools use user_exec_context() from sysupdate/utils/user_exec.py to run as the invoking user. Under sudo this drops privileges to SUDO_USER. AUR is unavailable when the command would run as root because makepkg refuses root.

On Omarchy, Pacman runs with env OMARCHY_ALLOW_DIRECT_PACMAN=1 and --overwrite /usr/share/omarchy/*. sudo_prefix() adds sudo before env only for non-root processes. This passes the guard variable through sudo to the pre-transaction hook. The Omarchy updater adds the script directory to PATH and sets OMARCHY_PATH for migrations.

CliToolUpdater skips running <command> update when a system package manager (pacman -Qo, dpkg-query -S, or rpm -qf) owns an executable resolved outside the user's home directory, and also treats package-manager ownership output from Claude and Codex as success.
