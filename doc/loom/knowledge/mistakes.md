# Mistakes & Lessons Learned

> Record mistakes made during development and how to avoid them.
> This file is append-only - agents add discoveries, never delete.
>
> Format: Describe what went wrong, why, and how to avoid it next time.

(Add mistakes and lessons as you encounter them)

## Promoted from Memory [2026-01-30 20:16]

### Notes

- Added tests for dry-run indicator (header shows DRY RUN text), ASCII fallback (Console.encoding mocking via PropertyMock), and exit codes (0 on success, 1 on failure, 130 on keyboard interrupt)

### Decisions

- **Used PropertyMock pattern for Console.encoding tests because Rich Console.encoding is a read-only property**
  - _Rationale:_ Standard patch.object doesn't work on properties without setters

## Hand-assembled ASCII-art wordmark corruption (banner, 2026-07-17)

**What happened:** The ANSI Shadow "sysupdate" wordmark in banner.py was assembled by hand-concatenating per-letter rows; row 5 duplicated the D's bottom row into the A's slot and dropped the E's row entirely, corrupting A/T/E on screen.
**Why:** Manual concatenation of 9 letters x 6 rows of visually similar box-drawing strings; the uniform-width test could not catch it because the wrong row happened to have the correct total width.
**Prevention:** Generate multi-letter figlet/ANSI-Shadow art with a script that joins a per-letter glyph table (see the generator snippet approach), then paste the output. Verify by rendering the plain text and reading the actual letters, not just checking row widths.
**Fix:** Rebuilt the rows letter-by-letter programmatically and replaced row 5.

## DNF test mock ordering bug (integration-verify, 2026-03-14)

**What happened:** test_run_update_progress_callback had 4 entries in mock side_effect but only 3 subprocess calls are made by \_do_upgrade(). The duplicate mock_check_proc caused wrong mocks to be used for \_get_current_versions and upgrade process.
**Why:** Comment said "First check in run_update, Second check in \_run_dnf_upgrade" but BaseUpdater.run_update() doesn't call check_updates() for non-dry-run — it delegates directly to \_do_upgrade().
**How to avoid:** Count actual subprocess calls in the code path being tested before setting up side_effect lists. Also set `process.kill = MagicMock()` (not AsyncMock) since Process.kill() is synchronous.

## Per-user CLI updaters ran as root (cli_tools, 2026-10-07)

**What happened:** The Claude Code / Codex updaters (`sysupdate/updaters/cli_tools.py`) ran `claude update` and `codex update` as the process user. sysupdate is normally run as root (`sudo sysupdate`), so the tools would be updated (or not found) in root's environment instead of the invoking user's.
**Why:** Assumed sysupdate runs unprivileged and escalates via `sudo` per command; never confirmed how it is launched.
**Prevention:** sysupdate runs as root. Anything installed per-user (under `~/.local/bin` etc.) must run as `SUDO_USER` with that user's HOME and PATH. A login shell (`zsh -lc`) does not find `~/.local/bin` on this machine (PATH is set in .zshrc), so resolve binaries explicitly.
**Fix:** cli_tools drops to `SUDO_USER` (uid/gid/groups, HOME, PATH with `~/.local/bin`) when euid is 0.

## Orbit preview alignment

**What happened:** The Orbit concept looks lopsided and its lowercase letters are unevenly spaced, especially the gap between the final t and e.
**Why:** The final view retains a tilt and the wordmark puts every glyph on the same advance regardless of its contours. The short crossbar and open right side of the t exaggerate the gap.
**Prevention:** Check the silhouette at rest and compare gaps between adjacent glyphs on the terminal dot grid.
**Fix:** Use a face-on resting view and set the horizontal positions per letter pair in the preview, tucking the e toward the t.

## Orbit preview leaves dots after animation

**What happened:** Dots remain below Orbit after the preview settles.
**Why:** The preview trims trailing blank cells, so shorter rows can leave parts of earlier frames visible.
**Prevention:** Check the terminal state after replaying every cursor movement as well as the final frame in isolation.
**Fix:** Clear the unused portion of each animated row and compare the replayed screen with the static render.

## Forced color on piped banners

**What happened:** With FORCE_COLOR=1, a piped Orbit header emitted cursor sequences and all animation frames.
**Why:** Rich treats forced color as terminal capability even when the stream is a pipe.
**Prevention:** Include forced-color output in headless regression tests.
**Fix:** Check the output stream for a TTY before starting the banner or summary animation.

## Compact preview and development version length

**What happened:** A 40-column terminal showed only the plain header in the checkout even though the compact preview fits.
**Why:** The generated development version is longer than the release version used in the preview and cannot sit beside the knot.
**Prevention:** Include both release and development version lengths in narrow terminal checks.
**Fix:** Put a long version below the compact knot when a spare row is available and the label fits on that row.

## Root execution without sudo

**What happened:** A user running sysupdate directly as root reported failure when sudo is absent.
**Why:** The privilege path assumes sudo is installed even when the effective user already has root privileges.
**Prevention:** Test a root process with no sudo executable as well as an unprivileged user.
**Fix:** Skip redundant elevation for root and retain it for unprivileged callers.

## Non-AVX VM crashes on the first HTTPS download

**What happened:** The v2.5.3 Linux x86_64 binary raised SIGILL on a QEMU CPU with SSE4.2 and AES but no AVX. All four kernel reports identified reqwest-interna at mapping offset 0xe5790. The official executable has vmovd at ELF address 0x217790. A cold QEMU run reproduced exit 132 there.
**Why:** PYAPP_DISTRIBUTION_VARIANT=v1 selects the Python runtime only. The native launcher used AVX in its TLS CPU detection before it could download Python. A cached runtime bypassed that path.
**Prevention:** Exercise the final launcher with empty XDG cache and data directories under a non-AVX CPU model before publishing it.
**Fix:** Compile the x86_64 launcher and its C dependencies for baseline x86-64, keeping the v1 Python selection.

## Non-AVX release check on an amd64v3 runner

**What happened:** The first v2.5.4 build failed the Westmere startup test with SIGILL on ubuntu-latest (Ubuntu 26.04), despite passing locally.
**Why:** The runner selected amd64v3 packages. User-mode QEMU also loads the host dynamic linker and shared libraries, which the launcher compiler flags do not control. The log does not identify the faulting library.
**Prevention:** Use a baseline runner for the x86-64 build and cold-start check. Keep the emulator check in place.
**Fix:** Pin that job to Ubuntu 24.04 and verify the resulting release artifact with an empty cache on a non-AVX CPU model.

## README demo clutter

**What happened:** The README explained Orbit sizing in detail below the animated GIF.
**Why:** The demo section included terminal layout rules that distracted from the example.
**Prevention:** Keep the example focused on the output. Leave banner layout rules in the architecture notes.
**Fix:** Remove the sizing table and banner explanation below the GIF.
