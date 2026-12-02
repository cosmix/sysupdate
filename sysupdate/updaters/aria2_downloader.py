"""Parallel package downloader using aria2c with Metalink XML format."""

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET

from sysupdate.utils import command_available

from .apt_cache import APT_ARCHIVES_DIR, APT_PARTIAL_DIR, PackageInfo


@dataclass
class DownloadProgress:
    """Progress information for a single download."""

    filename: str
    progress: float  # 0.0 to 1.0
    speed: str  # Human-readable speed (e.g., "2.5 MB/s")
    eta: str  # Human-readable ETA (e.g., "30s")


@dataclass
class DownloadResult:
    """Result of a download operation."""

    success: bool
    downloaded_files: list[str] = field(default_factory=list)
    failed_files: list[str] = field(default_factory=list)
    error_message: str = ""


class Aria2Downloader:
    """Parallel package downloader using aria2c."""

    METALINK_NAMESPACE = "urn:ietf:params:xml:ns:metalink"

    def __init__(self) -> None:
        """Initialize the downloader."""
        self._progress_pattern = re.compile(
            r"\[#[a-f0-9]+\s+(\d+)%.*?DL:([\d.]+[KMGT]?i?B/s).*?ETA:([\d]+[smh])\]"
        )
        self._complete_pattern = re.compile(r"Download complete: (.+)")

    async def check_available(self) -> bool:
        """Check if aria2c is installed.

        Returns:
            True if aria2c is available, False otherwise.

        """
        return await command_available("aria2c", "--version")

    async def download_packages(
        self,
        packages: list[PackageInfo],
        callback: Callable[[DownloadProgress], None] | None = None,
    ) -> DownloadResult:
        """Download packages in parallel using aria2c.

        Args:
            packages: List of packages to download.
            callback: Optional callback for progress updates, called with
                DownloadProgress.

        Returns:
            DownloadResult with success status and file lists.

        """
        if not packages:
            return DownloadResult(success=True)

        # Ensure partial directory exists
        APT_PARTIAL_DIR.mkdir(parents=True, exist_ok=True)

        metalink_xml = self._generate_metalink_xml(packages)

        try:
            process = await asyncio.create_subprocess_exec(
                *self._aria2_command(),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            if process.stdin:
                process.stdin.write(metalink_xml.encode("utf-8"))
                await process.stdin.drain()
                process.stdin.close()

            downloaded_files = await self._monitor_output(process, callback)
            returncode = await process.wait()
            result = self._collect_result(packages, downloaded_files, returncode)
        except OSError as e:
            return DownloadResult(
                success=False,
                error_message=f"Download error: {e}",
            )
        else:
            return result

    @staticmethod
    def _aria2_command() -> list[str]:
        """Build the aria2c command line; the Metalink is read from stdin.

        Returns:
            The aria2c argv list.
        """
        return [
            "aria2c",
            "--metalink-file=-",
            f"--dir={APT_PARTIAL_DIR}",
            "--max-concurrent-downloads=5",
            "--file-allocation=none",
            "--continue=true",
            "--summary-interval=1",
            "--console-log-level=notice",
            "--enable-color=false",
        ]

    async def _monitor_output(
        self,
        process: asyncio.subprocess.Process,
        callback: Callable[[DownloadProgress], None] | None,
    ) -> list[str]:
        """Read aria2c output, report progress and return completed filenames.

        Returns:
            Filenames of the downloads aria2c reported as complete.
        """
        downloaded_files: list[str] = []
        if not process.stdout:
            return downloaded_files

        async for line_bytes in process.stdout:
            line = line_bytes.decode("utf-8", errors="replace").strip()

            complete_match = self._complete_pattern.search(line)
            if complete_match:
                downloaded_files.append(Path(complete_match.group(1)).name)
                continue

            progress_match = self._progress_pattern.search(line)
            if progress_match and callback:
                callback(
                    DownloadProgress(
                        filename="",  # aria2c doesn't show filename in progress
                        progress=int(progress_match.group(1)) / 100.0,
                        speed=progress_match.group(2),
                        eta=progress_match.group(3),
                    )
                )
        return downloaded_files

    def _collect_result(
        self,
        packages: list[PackageInfo],
        downloaded_files: list[str],
        returncode: int,
    ) -> DownloadResult:
        """Move finished files into the archives and build the result.

        Returns:
            DownloadResult built from the moved files.
        """
        expected_files = {pkg.destfile for pkg in packages}
        failed_files = list(expected_files - set(downloaded_files))

        # Move downloaded files from partial to archives
        for filename in downloaded_files:
            self._move_from_partial(filename)

        success = returncode == 0 and len(failed_files) == 0
        return DownloadResult(
            success=success,
            downloaded_files=downloaded_files,
            failed_files=failed_files,
            error_message="" if success else "Some downloads failed",
        )

    def _generate_metalink_xml(self, packages: list[PackageInfo]) -> str:
        """Generate Metalink XML for package downloads.

        Args:
            packages: List of packages to include in the Metalink.

        Returns:
            XML string in Metalink format.

        """
        # Create root element with namespace
        metalink = ET.Element(
            "metalink",
            xmlns=self.METALINK_NAMESPACE,
        )
        for pkg in packages:
            self._add_file_element(metalink, pkg)

        # Convert to string with XML declaration
        xml_str = ET.tostring(
            metalink,
            encoding="unicode",
            method="xml",
        )
        return f'<?xml version="1.0" encoding="UTF-8"?>\n{xml_str}'

    @staticmethod
    def _add_file_element(metalink: ET.Element, pkg: PackageInfo) -> None:
        """Add the ``<file>`` entry (size, hash, mirror URLs) for ``pkg``."""
        file_elem = ET.SubElement(metalink, "file", name=pkg.destfile)

        if pkg.size > 0:
            size_elem = ET.SubElement(file_elem, "size")
            size_elem.text = str(pkg.size)

        # Add hash (prefer SHA-256)
        if pkg.sha256:
            hash_elem = ET.SubElement(file_elem, "hash", type="sha-256")
            hash_elem.text = pkg.sha256
        elif pkg.sha1:
            hash_elem = ET.SubElement(file_elem, "hash", type="sha-1")
            hash_elem.text = pkg.sha1
        elif pkg.md5:
            hash_elem = ET.SubElement(file_elem, "hash", type="md5")
            hash_elem.text = pkg.md5

        # Add URLs with priority
        for i, uri in enumerate(pkg.uris):
            url_elem = ET.SubElement(file_elem, "url", priority=str(i + 1))
            url_elem.text = uri

    def _move_from_partial(self, filename: str) -> bool:
        """Move a downloaded file from partial to archives directory.

        Validates that *filename* is a bare name (no path separators) and that
        the resolved paths stay within the expected directories to prevent
        path-traversal attacks.

        Args:
            filename: Name of the file to move.

        Returns:
            True if successful, False otherwise.

        """
        # Ensure filename is a bare basename (no directory components)
        safe_name = Path(filename).name
        if safe_name != filename:
            return False  # Reject filenames containing path separators

        partial_path = (APT_PARTIAL_DIR / safe_name).resolve()
        archive_path = (APT_ARCHIVES_DIR / safe_name).resolve()

        # Verify resolved paths stay within expected directories
        if not str(partial_path).startswith(str(APT_PARTIAL_DIR.resolve())):
            return False
        if not str(archive_path).startswith(str(APT_ARCHIVES_DIR.resolve())):
            return False

        if not partial_path.exists():
            return False

        try:
            partial_path.rename(archive_path)
        except OSError:
            return False  # Permission denied, file locked, or other OS-level failure
        return True
