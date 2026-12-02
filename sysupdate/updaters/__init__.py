"""Package manager update backends."""

from .apt import AptUpdater
from .aur import AurUpdater
from .base import BaseUpdater, Package, UpdateResult, UpdaterProtocol
from .cli_tools import CliToolUpdater
from .dnf import DnfUpdater
from .flatpak import FlatpakUpdater
from .mise import MiseUpdater
from .omarchy import OmarchyMigrateUpdater
from .pacman import PacmanUpdater
from .snap import SnapUpdater

__all__ = [
    "AptUpdater",
    "AurUpdater",
    "BaseUpdater",
    "CliToolUpdater",
    "DnfUpdater",
    "FlatpakUpdater",
    "MiseUpdater",
    "OmarchyMigrateUpdater",
    "Package",
    "PacmanUpdater",
    "SnapUpdater",
    "UpdateResult",
    "UpdaterProtocol",
]
