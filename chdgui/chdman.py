"""chdman command construction and console parsing.

All functions are pure/standard-library only so they can be exercised by the
test suite without Qt or a real ``chdman`` binary.
"""

from __future__ import annotations

import logging
from pathlib import Path

from .constants import (
    CD_CODEC_MAP,
    CODECS,
    LINE_SPLIT_PATTERN,
    MAX_CD_ISO_BYTES,
    MAX_STDOUT_BUFFER_BYTES,
    PROGRESS_PATTERN,
    REAL_COMMANDS,
)
from .errors import PlanningError

log = logging.getLogger(__name__)

__all__ = [
    "build_args",
    "iso_has_udf",
    "parse_progress",
    "resolve_codec",
    "resolve_command",
    "split_stream",
]

# Codec names accepted by chdman, including the CD-specific aliases.
_ALL_CODECS = set(CODECS) | set(CD_CODEC_MAP.values())


def iso_has_udf(iso_path: Path) -> bool:
    """Return True if the ISO Volume Recognition Sequence advertises UDF.

    The VRS starts at sector 16 (offset ``0x8000``) and each descriptor begins
    with a one-byte type followed by the 5-byte identifier.  A malformed or
    unreadable file simply reports False; the caller then treats it as a CD.
    """
    try:
        with open(iso_path, "rb") as handle:
            handle.seek(0x8000)
            vrs = handle.read(0x10000)
    except OSError:
        return False

    if len(vrs) < 6:
        return False

    for offset in range(0, len(vrs) - 5, 2048):
        if vrs[offset + 1 : offset + 6] in (b"NSR02", b"NSR03", b"BEA01"):
            return True
    return False


def resolve_command(source_image: Path, selected: str) -> str:
    """Resolve the UI ``auto`` option into a concrete chdman subcommand."""
    if selected not in ("auto", *REAL_COMMANDS):
        raise PlanningError(f"Unknown chdman command: {selected!r}")
    if selected != "auto":
        return selected

    if source_image.suffix.lower() == ".iso":
        try:
            if iso_has_udf(source_image) or source_image.stat().st_size > MAX_CD_ISO_BYTES:
                return "createdvd"
        except OSError as exc:
            log.warning("Could not inspect ISO %s: %s", source_image, exc)

    return "createcd"


def resolve_codec(selected: str, command: str) -> str:
    """Resolve a UI codec choice into the name chdman expects for *command*."""
    if command not in REAL_COMMANDS:
        raise PlanningError(f"Unknown chdman command: {command!r}")
    if selected not in CODECS:
        raise PlanningError(f"Unknown codec: {selected!r}")
    if command == "createcd":
        return CD_CODEC_MAP.get(selected, "cdzl")
    return selected


def build_args(
    command: str,
    codec: str,
    threads: int,
    source_image: Path,
    out_file: Path,
    *,
    overwrite: bool = False,
) -> list[str]:
    """Build the argv (excluding the program name) for a chdman invocation.

    ``-f`` (force overwrite) is only passed when *overwrite* is true.  Without
    it chdman refuses to replace an existing output, which is also the final
    backstop if a file appears between the existence check and process start.
    """
    if command not in REAL_COMMANDS:
        raise PlanningError(f"Unknown chdman command: {command!r}")
    if codec not in _ALL_CODECS:
        raise PlanningError(f"Unknown chdman codec: {codec!r}")

    try:
        thread_count = int(threads)
    except (TypeError, ValueError) as exc:
        raise PlanningError(f"Invalid thread count: {threads!r}") from exc
    if not 1 <= thread_count <= 4096:
        raise PlanningError(f"Thread count out of range: {thread_count}")

    if not source_image or not out_file:
        raise PlanningError("Both source and output paths are required")
    if Path(source_image).suffix.lower() == ".chd":
        raise PlanningError(f"Input is already a CHD: {source_image}")

    args = [command]
    if overwrite:
        args.append("-f")
    args.extend(
        [
            "-np",
            str(thread_count),
            "-c",
            codec,
            "-i",
            str(source_image),
            "-o",
            str(out_file),
        ]
    )
    return args


def parse_progress(line: str) -> int | None:
    """Return the integer percentage in a chdman progress line, if any."""
    match = PROGRESS_PATTERN.search(line)
    if not match:
        return None
    try:
        percent = float(match.group(1))
    except ValueError:
        return None
    return max(0, min(100, int(percent)))


def split_stream(
    buffer: str,
    chunk: str,
    max_bytes: int = MAX_STDOUT_BUFFER_BYTES,
) -> tuple[list[str], str]:
    """Split combined ``buffer + chunk`` into complete lines and a remainder.

    ``chdman`` uses ``\\r`` for progress updates and ``\\n`` for normal output,
    sometimes both.  The remainder (a line without a terminator yet) is kept
    for the next read, but is capped so a child that never emits a newline
    cannot grow the UI's memory without bound.  When the cap is exceeded the
    oldest bytes are dropped.
    """
    data = buffer + chunk
    if len(data) > max_bytes:
        data = data[-max_bytes:]

    parts = LINE_SPLIT_PATTERN.split(data)
    remainder = parts.pop() if parts else ""
    return parts, remainder
