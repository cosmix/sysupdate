# Updater Ordering

> Updater run order (OrderGate), user-level updaters, Omarchy handling

## Run order and user-level updaters

Updaters run concurrently except where UpdaterConfig.after (sysupdate/app.py) names predecessors. OrderGate (sysupdate/ordering.py) waits for those that are running and reports a skipped update as a failure if a predecessor failed. Pacman, Omarchy migrations and AUR run in that order because they share the pacman database lock.

AUR, mise, Omarchy and per-user CLI tools use user_exec_context() from sysupdate/utils/user_exec.py to run as the invoking user. Under sudo this drops privileges to SUDO_USER. AUR is unavailable when the command would run as root because makepkg refuses root.

On Omarchy, Pacman runs with env OMARCHY_ALLOW_DIRECT_PACMAN=1 and --overwrite /usr/share/omarchy/*. sudo_prefix() adds sudo before env only for non-root processes. This passes the guard variable through sudo to the pre-transaction hook. The Omarchy updater adds the script directory to PATH and sets OMARCHY_PATH for migrations.

classify_install() in sysupdate/updaters/tool_install.py sorts each CLI tool into an InstallKind. PACKAGE (pacman -Qo, dpkg-query -S or rpm -qf owns a path resolved outside the user's home): CliToolUpdater runs nothing and leaves it to that package manager. ROOT (root-owned, no package owns it): <command> update runs as root with HOME=/root, a fixed system PATH and cwd /. USER (everything else): it runs as the invoking user. Package-manager ownership output from Claude and Codex also counts as success. /usr/local/bin is appended to the search path because sudo's secure_path omits it on RHEL-family systems.

CliToolUpdater classifies in check_available(), before any updater starts, because a package manager replacing the package could answer 'not owned'. ROOT needs every installed package manager to answer exit 1: an inconclusive query (other exit code or spawn error) could hide an owner, and a root update would overwrite a packaged file. It also needs is_root_controlled(): any user-owned or group- or world-writable directory, symlink or file on the way to the binary would let a non-root user choose what runs as root.

npm 12 skips install scripts by default, and Claude Code fetches its binary in one. A root update of an npm install passes npm_config_allow_scripts=@anthropic-ai/claude-code, because without it claude update exits 1 and leaves claude unable to run. A tool that printed a version before its update and prints none after is reported as failed.
