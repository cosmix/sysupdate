# sysupdate

![Orbit knot logo and sysupdate wordmark](docs/sysupdate.png)

A fast, beautiful CLI for managing system updates on Linux. Runs package manager updates concurrently with real-time progress tracking.

![Python](https://img.shields.io/badge/python-3.11+-blue)
![License](https://img.shields.io/badge/license-MIT-green)

## Supported Package Managers

| Package Manager | Distribution                              |
| --------------- | ----------------------------------------- |
| APT             | Debian, Ubuntu, Linux Mint, Pop!\_OS      |
| DNF             | Fedora, RHEL, CentOS, Rocky Linux         |
| Pacman          | Arch Linux, Manjaro, EndeavourOS, CachyOS |
| Flatpak         | All distributions                         |
| Snap            | All distributions                         |
| AUR             | Arch-based, with yay or paru              |
| mise            | All distributions                         |
| Omarchy         | Omarchy (migrations)                      |

When installed, Claude Code, Codex CLI, and Antigravity CLI are updated with `claude update`, `codex update`, and `agy update`, respectively. Under `sudo` they run as the invoking user, so per-user installs in `~/.local/bin` are found and stay owned by that user. These tools are skipped during dry runs.

AUR updates use `yay` (or `paru` when yay is missing) and run as the invoking user, since makepkg refuses to run as root; they are skipped when sysupdate runs as root without `sudo`. mise tools are upgraded with `mise upgrade`, also as the invoking user. On Omarchy, pending migrations are applied with `omarchy-migrate`, and Pacman runs with `--overwrite /usr/share/omarchy/*` as Omarchy's own updater does. CachyOS needs no special handling: its pacman, its optimized repositories, and paru (its default AUR helper) are used just as on Arch.

Pacman runs first. Omarchy migrations start after Pacman finishes, and AUR after both, because of the pacman lock and because migrations need the new packages. If Pacman fails, the updaters that wait for it are skipped and reported as failures. Everything else runs concurrently.

## Features

- **Concurrent Updates**: All available package managers run in parallel
- **Multi-Distro Support**: Works on Debian, Fedora, Arch-based systems and more
- **Parallel Downloads**: Uses aria2c for faster APT package downloads (optional)
- **Real-time Progress**: Live progress bars with package names and speed
- **Self-Update**: Built-in command to update sysupdate itself from GitHub Releases
- **Terminal UI**: Animated Orbit startup banner, truecolor gradient progress bars,
  and per-manager accent colors
- **Detailed Logging**: Timestamped logs saved for troubleshooting

## Installation

### Pre-built binary (recommended)

Grab a self-contained binary from the [latest release](https://github.com/cosmix/sysupdate/releases/latest) — no Python or `uv` required. Replace `x86_64` with `aarch64` on ARM systems.

```bash
# Download the binary for your architecture
curl -LO https://github.com/cosmix/sysupdate/releases/latest/download/sysupdate-linux-x86_64

# (Optional) verify the checksum
curl -LO https://github.com/cosmix/sysupdate/releases/latest/download/SHA256SUMS.txt
sha256sum --check --ignore-missing SHA256SUMS.txt

# Install onto your PATH (the filename must stay 'sysupdate' for self-update to work)
chmod +x sysupdate-linux-x86_64
sudo mv sysupdate-linux-x86_64 /usr/local/bin/sysupdate

# Run
sysupdate
```

Once installed this way, `sysupdate self-update` upgrades the binary in place from future releases.

### From source

```bash
# Clone the repository
git clone https://github.com/cosmix/sysupdate.git
cd sysupdate

# Install with uv
uv sync

# Run
uv run sysupdate
```

### Optional: Parallel Downloads

Install aria2 for faster parallel package downloads:

```bash
sudo apt install aria2
```

## Usage

```bash
# Run updates
sysupdate

# Dry run (show what would be updated)
sysupdate --dry-run

# Verbose mode (detailed package info)
sysupdate --verbose

# Disable banner/summary animations (or set SYSUPDATE_NO_ANIMATION=1)
sysupdate --no-animation

# Show version
sysupdate --version

# Check for sysupdate updates
sysupdate self-update --check-only

# Update sysupdate to latest version
sysupdate self-update
```

### Example Output

![Animated Orbit banner followed by APT and Flatpak progress bars and a package update summary](docs/demo.gif)

The demo shows a simulated APT and Flatpak run. On Fedora, the system package manager is DNF. On Arch, it's Pacman.

Orbit adapts to the available terminal space.

| Columns | Startup header |
| --- | --- |
| 80 or more | Full Orbit knot and wordmark |
| 60–79 | Smaller knot and wordmark |
| 32–59 | Compact knot with the name in plain text |
| Below 32 | Plain `sysupdate v…` header |

Short windows and long version strings may require a smaller layout.
Redirected output, ASCII-only terminals and `TERM=dumb` get the plain header.
Use `--no-animation` or `SYSUPDATE_NO_ANIMATION=1` for a static banner.

## Requirements

- Python 3.11+
- Linux (Debian/Ubuntu, Fedora/RHEL, Arch, or derivatives)
- Root access for system updates. When running as root, sysupdate runs
  privileged commands directly. Other users need `sudo`.
- At least one supported package manager (APT, DNF, or Pacman)
- `flatpak` (optional)
- `snap` (optional)
- `claude` / `codex` / `agy` (optional, updated via their own `update` command)
- `aria2` (optional, for parallel APT downloads)

## Log Files

Logs are saved to `/var/log/sysupdate/` when running as root, or `~/.local/state/sysupdate/logs/` for non-root users:

```text
sysupdate_YYYYMMDD_HHMMSS_main.log
sysupdate_YYYYMMDD_HHMMSS_apt.log      # Debian/Ubuntu
sysupdate_YYYYMMDD_HHMMSS_dnf.log      # Fedora/RHEL
sysupdate_YYYYMMDD_HHMMSS_pacman.log   # Arch-based (Arch, CachyOS, Manjaro, ...)
sysupdate_YYYYMMDD_HHMMSS_flatpak.log
sysupdate_YYYYMMDD_HHMMSS_snap.log
sysupdate_YYYYMMDD_HHMMSS_aur.log
sysupdate_YYYYMMDD_HHMMSS_mise.log
sysupdate_YYYYMMDD_HHMMSS_omarchy.log
sysupdate_YYYYMMDD_HHMMSS_claude.log
sysupdate_YYYYMMDD_HHMMSS_codex.log
sysupdate_YYYYMMDD_HHMMSS_agy.log
```

## Testing

```bash
# Run tests
uv run pytest

# Run with verbose output
uv run pytest -v

# Test with downgraded packages
./test_downgrade.sh --count 3
uv run sysupdate
```

### test_downgrade.sh

Utility to simulate package downgrades for testing:

```bash
./test_downgrade.sh --dry-run    # Preview
./test_downgrade.sh --count 5    # Downgrade 5 packages
./test_downgrade.sh              # Downgrade 3 packages (default)
```

### Testing on Arch-family containers

Pacman and AUR behavior can be checked against real Arch Linux or CachyOS images (`archlinux:latest`, `cachyos/cachyos:latest`, `cachyos/cachyos-v3:latest`).

```bash
./build-binary.sh --embed
docker run --rm -it --cap-add SYS_ADMIN \
  -v "$PWD/sysupdate-local:/opt/sysupdate:ro" cachyos/cachyos:latest bash

# inside the container
pacman -Syu --noconfirm --needed sudo pacman-contrib fakeroot
useradd -m tester
mkdir -p /etc/sudoers.d && echo 'tester ALL=(ALL) NOPASSWD: ALL' > /etc/sudoers.d/tester
pacman -U --noconfirm https://archive.archlinux.org/packages/n/nano/nano-9.3-1-x86_64.pkg.tar.zst
su - tester -c '/opt/sysupdate --no-animation'
```

- Seed with `pacman -Syu`, never `-Sy` followed by `-S`. A partial upgrade breaks on soname bumps.
- `--cap-add SYS_ADMIN` lets pacman's hook sandbox run the post-transaction hooks.
- `checkupdates` needs `fakeroot`.
- The first run of the binary needs network access to install its Python dependencies.

## Legacy Script

The original bash script is available as `sysupdate-legacy.sh`:

```bash
./sysupdate-legacy.sh
```

## License

MIT - See [LICENSE](LICENSE)
