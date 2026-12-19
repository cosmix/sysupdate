# Fake Pacman Fixtures

> Real piped pacman omits (x/y) prefix; invented fixtures hid empty summaries

## Invented pacman progress format hid an empty summary bug

Unit test fixtures invented `(1/2) upgrading foo` lines, whereas real piped (non-TTY) pacman prints `upgrading foo...` with no counter. As a result, `PacmanUpdater` reported 0 packages on every Arch-family system (Arch, Omarchy, CachyOS). Verify output parsers against real captured output from Docker containers before trusting unit-test fixtures.
