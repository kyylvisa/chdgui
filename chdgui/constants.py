"""Constants shared by the chdGUI modules."""

from __future__ import annotations

import re

MIB = 1024 * 1024
GIB = 1024 * MIB

# Input types accepted by the queue.
DISC_EXTENSIONS = (".iso", ".cue", ".toc", ".gdi")
ARCHIVE_EXTENSIONS = (".zip",)
VALID_EXTENSIONS = DISC_EXTENSIONS + ARCHIVE_EXTENSIONS

# ISOs larger than a Mode 1 CD are assumed to be DVDs.
MAX_CD_ISO_BYTES = 700 * MIB

# Archive extraction limits.  Extracted data always goes to real disk; see
# ``chdgui.extraction`` for the rationale (tmpfs extraction was the cause of
# multi-GB "RAM" growth on top of the LZMA encoder footprint).
COPY_CHUNK_SIZE = 1 * MIB
DISK_HEADROOM_BYTES = 512 * MIB
MAX_ARCHIVE_MEMBERS = 10_000
MAX_EXTRACT_BYTES = 256 * GIB

# Sentinel used to identify scratch directories owned by chdGUI so that stale
# cleanup can never delete unrelated user directories.
TEMP_DIR_PREFIX = ".chdgui_tmp_"
TEMP_MARKER_NAME = ".chdgui-scratch-owner"

# UI / process supervision.
MAX_STDOUT_BUFFER_BYTES = 1 * MIB
CANCEL_GRACE_MS = 2000
WORKER_SHUTDOWN_WAIT_MS = 3000
PROCESS_START_TIMEOUT_MS = 5000
PROCESS_KILL_TIMEOUT_MS = 2000

# Memory governance for the chdman child process.  0 means "auto".
MAX_CHDMAN_MEMORY_LIMIT_GIB = 256
DEFAULT_CHDMAN_MEMORY_LIMIT_GIB = 0

COMMANDS = ("auto", "createcd", "createdvd", "createhd")
REAL_COMMANDS = ("createcd", "createdvd", "createhd")
CODECS = ("zstd", "lzma", "flac", "none", "huff")

# createcd uses CD-specific codec names; map the shared UI choices onto them.
CD_CODEC_MAP = {
    "zstd": "cdzl",
    "lzma": "cdlz",
    "flac": "cdfl",
    "none": "none",
}

# Matches "(Disc N)" / "(Disk N)" plus any trailing Redump subtitle tags.
DISC_PATTERN = re.compile(
    r"(?i)\s*\((?:disk|disc)\s*(\d+)\).*$|\s*(?:disk|disc)\s*(\d+).*$"
)

# chdman prints " 42.5% complete" style progress lines.
PROGRESS_PATTERN = re.compile(r"(\d+(?:\.\d+)?)%\s*complete")
# chdman separates progress updates with both \r and \n depending on version.
LINE_SPLIT_PATTERN = re.compile(r"[\r\n]+")
