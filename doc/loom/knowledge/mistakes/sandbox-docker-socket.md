# Sandbox Docker Socket

> Run docker with BypassSandbox; seed with -Syu and pass --cap-add SYS_ADMIN

## Docker needs BypassSandbox

The command sandbox hides `/var/run/docker.sock`, so `docker` reports no daemon. That is not true: run `docker` commands with `BypassSandbox: true`. `cachyos/cachyos`, `cachyos/cachyos-v3`, `archlinux`, `debian`, `ubuntu`, `fedora` and `almalinux` images are cached locally for distro testing. Seed e2e containers with `pacman -Syu`, never `-Sy` plus `-S` (a partial upgrade breaks on soname bumps such as openssl 3→4). Pacman's post-transaction hook sandbox also needs `--cap-add SYS_ADMIN` in Docker. `archlinux:latest` ships without `sudo`, `/etc/sudoers.d` and `fakeroot` (`checkupdates` needs it); install them in the `-Syu` seed and `mkdir /etc/sudoers.d`.
