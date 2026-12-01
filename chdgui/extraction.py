"""Disk-only ZIP extraction.

Historical behaviour (and the source of the >60 GB RSS spikes) was to extract
archives into ``/tmp`` when it was tmpfs.  On a typical Linux desktop tmpfs is
RAM-backed, so the extracted image, its page cache, and chdman's LZMA encoder
all competed for the same memory.  This module never chooses a RAM-backed
location: the caller supplies the output filesystem as scratch space, and the
free-space check is performed there with headroom.

The extraction itself is implemented as a plain function so it can be tested
without Qt.  ``chdgui.workers`` wraps it in a ``QThread`` for the GUI.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from .constants import (
    COPY_CHUNK_SIZE,
    DISK_HEADROOM_BYTES,
    MAX_ARCHIVE_MEMBERS,
    MAX_EXTRACT_BYTES,
    TEMP_DIR_PREFIX,
    TEMP_MARKER_NAME,
)
from .errors import (
    ArchiveValidationError,
    ExtractionCancelled,
    ExtractionError,
    InsufficientSpaceError,
)
from .system import free_space_bytes

log = logging.getLogger(__name__)

__all__ = [
    "ExtractionResult",
    "choose_scratch_root",
    "extract_archive",
    "is_owned_scratch_dir",
    "process_alive",
    "purge_stale_scratch",
    "read_scratch_marker",
]

_DESCRIPTOR_PRIORITY = (".cue", ".gdi", ".toc", ".iso")


@dataclass(frozen=True)
class ExtractionResult:
    """Successful extraction outcome."""

    descriptor: Path
    temp_dir: Path


def _check_cancel(cancel_event: object | None) -> None:
    if cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)():
        raise ExtractionCancelled("Extraction cancelled")


def _write_marker(temp_dir: Path) -> None:
    marker = {
        "pid": os.getpid(),
        "uid": getattr(os, "getuid", lambda: -1)(),
    }
    try:
        (temp_dir / TEMP_MARKER_NAME).write_text(
            json.dumps(marker), encoding="utf-8"
        )
    except OSError as exc:  # non-fatal: the extraction itself can proceed
        log.warning("Could not write scratch marker in %s: %s", temp_dir, exc)


def read_scratch_marker(directory: Path) -> dict | None:
    """Return the parsed marker of a scratch directory, or None."""
    try:
        data = json.loads((Path(directory) / TEMP_MARKER_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def is_owned_scratch_dir(directory: Path) -> bool:
    """True only for directories carrying a chdGUI scratch marker."""
    marker = read_scratch_marker(directory)
    return marker is not None and type(marker.get("pid")) is int


def process_alive(pid: int) -> bool:
    """Best-effort liveness check for *pid* without sending a signal."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True
    return True


def purge_stale_scratch(roots: Iterable[Path]) -> int:
    """Remove scratch directories left behind by dead chdGUI processes.

    Only directories that (a) match the ``.chdgui_tmp_*`` prefix, (b) contain a
    chdGUI marker file and (c) belong to a PID that is no longer alive are
    removed.  This makes the purge safe even if the configured output
    directory happens to contain unrelated directories with a similar name.
    """
    removed = 0
    current_pid = os.getpid()

    for root in roots:
        root_path = Path(root)
        try:
            if not root_path.is_absolute() or not root_path.is_dir():
                continue
            candidates = list(root_path.glob(TEMP_DIR_PREFIX + "*"))
        except OSError:
            continue

        for item in candidates:
            try:
                if item.is_symlink() or not item.is_dir():
                    continue
            except OSError:
                continue

            marker = read_scratch_marker(item)
            if marker is None:
                continue

            pid = marker.get("pid")
            if type(pid) is not int or pid == current_pid:
                continue
            if process_alive(pid):
                continue

            log.info("Removing stale scratch directory %s", item)
            shutil.rmtree(item, ignore_errors=True)
            removed += 1

    return removed


def choose_scratch_root(
    preferred: Path,
    required_bytes: int,
    *,
    headroom: int = DISK_HEADROOM_BYTES,
) -> Path:
    """Validate that *preferred* has room for *required_bytes* plus headroom.

    The caller is expected to pass the output directory so extraction happens
    on a real disk next to the final ``.chd``.
    """
    root = Path(preferred)
    if not root.is_absolute():
        raise ExtractionError(f"Scratch directory must be absolute: {root}")

    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ExtractionError(f"Cannot use scratch directory '{root}': {exc}") from exc

    available = free_space_bytes(root)
    if available <= 0:
        raise ExtractionError(f"Cannot determine free space for '{root}'")

    required = int(required_bytes)
    if required < 0:
        raise ArchiveValidationError("Archive reports a negative size")

    needed = required + int(headroom)
    if available < needed:
        raise InsufficientSpaceError(
            f"Not enough free space in '{root}': need {needed} bytes, have {available}"
        )

    return root


def _safe_member_path(
    temp_dir: Path,
    temp_dir_resolved: Path,
    filename: str,
) -> Path:
    """Resolve *filename* inside the scratch dir, rejecting Zip-Slip attempts."""
    if not filename or "\x00" in filename:
        raise ArchiveValidationError(f"Invalid archive member name: {filename!r}")
    if filename.endswith("/"):
        raise ArchiveValidationError(f"Directory member reached file extractor: {filename!r}")

    destination = (temp_dir / filename).resolve()
    if destination == temp_dir_resolved or not destination.is_relative_to(
        temp_dir_resolved
    ):
        raise ArchiveValidationError(f"Unsafe path in archive: {filename!r}")
    return destination


def _select_descriptor(files: Iterable[Path]) -> Path | None:
    extracted = list(files)
    for extension in _DESCRIPTOR_PRIORITY:
        matches = sorted(path for path in extracted if path.suffix.lower() == extension)
        if matches:
            return matches[0]
    return None


def extract_archive(
    zip_path: Path,
    scratch_root: Path,
    *,
    cancel_event: object | None = None,
    progress: Callable[[int], None] | None = None,
    max_bytes: int = MAX_EXTRACT_BYTES,
    max_members: int | None = None,
    chunk_size: int = COPY_CHUNK_SIZE,
) -> ExtractionResult:
    """Extract *zip_path* into a scratch directory under *scratch_root*.

    Returns the highest-priority descriptor found (``.cue`` > ``.gdi`` >
    ``.toc`` > ``.iso``) and the scratch directory.  The caller owns that
    directory and must remove it when the conversion finishes.

    On any failure the partially created scratch directory is removed and a
    :class:`~chdgui.errors.ExtractionError` (or subclass) is raised.
    """
    zip_path = Path(zip_path)
    member_limit = MAX_ARCHIVE_MEMBERS if max_members is None else int(max_members)
    temp_dir: Path | None = None

    try:
        with zipfile.ZipFile(zip_path, "r") as archive:
            members = [info for info in archive.infolist() if not info.is_dir()]
            if not members:
                raise ExtractionError(f"Archive is empty: {zip_path.name}")
            if len(members) > member_limit:
                raise ExtractionError(
                    f"Archive has too many members ({len(members)} > {member_limit})"
                )

            total_bytes = 0
            for info in members:
                if info.file_size < 0:
                    raise ArchiveValidationError(
                        f"Invalid size for archive member: {info.filename!r}"
                    )
                total_bytes += info.file_size

            if total_bytes > max_bytes:
                raise ExtractionError(
                    f"Archive expands to {total_bytes} bytes, above the "
                    f"{max_bytes}-byte safety limit: {zip_path.name}"
                )

            root = choose_scratch_root(scratch_root, total_bytes)
            temp_dir = Path(tempfile.mkdtemp(prefix=TEMP_DIR_PREFIX, dir=root))
            _write_marker(temp_dir)
            temp_dir_resolved = temp_dir.resolve()

            extracted_bytes = 0
            last_percent = -1
            extracted_files: list[Path] = []

            def emit_progress() -> None:
                nonlocal last_percent
                if progress is None or total_bytes <= 0:
                    return
                percent = min(100, (extracted_bytes * 100) // total_bytes)
                if percent != last_percent:
                    last_percent = percent
                    progress(percent)

            for info in members:
                _check_cancel(cancel_event)

                destination = _safe_member_path(
                    temp_dir, temp_dir_resolved, info.filename
                )
                try:
                    destination.parent.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    raise ExtractionError(
                        f"Cannot create directory for '{info.filename}': {exc}"
                    ) from exc

                written = 0
                with archive.open(info, "r") as source, open(destination, "wb") as target:
                    while True:
                        _check_cancel(cancel_event)
                        chunk = source.read(chunk_size)
                        if not chunk:
                            break
                        target.write(chunk)
                        written += len(chunk)
                        extracted_bytes += len(chunk)
                        # Defence in depth: a lying central directory must not
                        # let extraction exceed the declared archive size.
                        if extracted_bytes > total_bytes:
                            raise ArchiveValidationError(
                                "Archive produced more data than its central "
                                "directory declared"
                            )
                        emit_progress()

                if written != info.file_size:
                    raise ArchiveValidationError(
                        f"Size mismatch for '{info.filename}': expected "
                        f"{info.file_size} bytes, wrote {written}"
                    )

                extracted_files.append(destination)

            if progress is not None and total_bytes > 0 and last_percent != 100:
                progress(100)

            descriptor = _select_descriptor(extracted_files)
            if descriptor is None:
                raise ExtractionError(
                    f"No .cue, .gdi, .toc, or .iso found inside {zip_path.name}"
                )

            return ExtractionResult(descriptor=descriptor, temp_dir=temp_dir)

    except ExtractionError:
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
        raise
    except zipfile.BadZipFile as exc:
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
        raise ExtractionError(f"Invalid or corrupt ZIP archive: {exc}") from exc
    except (NotImplementedError, RuntimeError) as exc:
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
        raise ExtractionError(f"Archive uses unsupported features: {exc}") from exc
    except OSError as exc:
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
        raise ExtractionError(f"I/O error while extracting {zip_path.name}: {exc}") from exc
    except Exception:
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
        raise
