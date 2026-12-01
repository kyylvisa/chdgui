"""Platform helpers: memory probing, disk usage and child-process limits.

Everything here is standard-library only.  The memory estimate is deliberately
conservative: it is used to derive a *default* ``RLIMIT_AS`` for the chdman
child so a runaway LZMA encoder cannot exhaust the host, and to warn the user
before starting a job that clearly cannot fit.
"""

from __future__ import annotations

import logging
import os
import shutil
from collections.abc import Callable
from pathlib import Path

from .constants import GIB, MIB

log = logging.getLogger(__name__)

__all__ = [
    "available_ram_bytes",
    "default_cpu_count",
    "estimate_chdman_memory_bytes",
    "free_space_bytes",
    "make_child_modifier",
    "resolve_memory_limit_bytes",
    "wrap_with_prlimit",
]


def available_ram_bytes() -> int:
    """Return *available* system memory in bytes, or 0 if it cannot be read.

    ``MemAvailable`` already subtracts unreclaimable memory and adds back
    reclaimable page cache, so it is a better fit than ``MemFree``.  Note that
    tmpfs pages are *not* reclaimable and are therefore already accounted for.
    """
    meminfo = Path("/proc/meminfo")
    try:
        with open(meminfo, encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass

    if hasattr(os, "sysconf"):
        try:
            pages = os.sysconf("SC_AVPHYS_PAGES")
            page_size = os.sysconf("SC_PAGE_SIZE")
            if pages > 0 and page_size > 0:
                return int(pages) * int(page_size)
        except (ValueError, OSError):
            pass

    return 0


def free_space_bytes(path: Path) -> int:
    """Return free bytes on the filesystem containing *path* (0 on error)."""
    try:
        return int(os.statvfs(path).f_bavail * os.statvfs(path).f_frsize)
    except (OSError, AttributeError, OverflowError):
        try:
            import shutil

            return int(shutil.disk_usage(path).free)
        except OSError:
            return 0


def default_cpu_count() -> int:
    """Return the number of logical CPUs, never less than 1."""
    return max(1, os.cpu_count() or 1)


# Heuristic per-thread encoder footprints.  These are intentionally on the
# high side; their purpose is to bound the child process, not to be exact.
_LZMA_PER_THREAD_REMOVABLE = 6 * GIB
_LZMA_PER_THREAD_CD = 2 * GIB
_ZSTD_PER_THREAD_REMOVABLE = 2 * GIB
_ZSTD_PER_THREAD_CD = 1 * GIB
_LOSSLESS_PER_THREAD = 512 * MIB
_BASE_OVERHEAD = 512 * MIB


def estimate_chdman_memory_bytes(command: str, codec: str, threads: int) -> int:
    """Estimate peak RSS for a chdman invocation (heuristic, see above)."""
    threads = max(1, int(threads))
    removable = command in ("createdvd", "createhd")

    if codec in ("lzma", "cdlz"):
        per_thread = _LZMA_PER_THREAD_REMOVABLE if removable else _LZMA_PER_THREAD_CD
    elif codec in ("zstd", "cdzl"):
        per_thread = _ZSTD_PER_THREAD_REMOVABLE if removable else _ZSTD_PER_THREAD_CD
    elif codec in ("flac", "huff"):
        per_thread = _LOSSLESS_PER_THREAD
    else:
        per_thread = 128 * MIB

    return _BASE_OVERHEAD + per_thread * threads


def resolve_memory_limit_bytes(
    configured_gib: int,
    command: str,
    codec: str,
    threads: int,
) -> int:
    """Return the address-space limit for chdman, or 0 for "unlimited".

    A positive user setting always wins.  Otherwise the heuristic estimate is
    used, clamped to 90% of currently available RAM so a transient low-memory
    condition cannot make the cap larger than the machine.  When RAM cannot
    be probed we fall back to the estimate alone.
    """
    if configured_gib and configured_gib > 0:
        return int(configured_gib) * GIB

    estimate = estimate_chdman_memory_bytes(command, codec, threads)
    available = available_ram_bytes()
    if available > 0:
        ceiling = int(available * 0.9)
        return min(estimate, ceiling) if estimate else ceiling
    return estimate


def make_child_modifier(limit_bytes: int) -> Callable[[], None] | None:
    """Return a ``QProcess`` child modifier applying resource limits.

    The returned callable runs *inside the forked child* before ``exec`` and
    therefore must not touch Qt state.  ``RLIMIT_CORE`` is set to zero so a
    segfault in chdman cannot leave a multi-GB core dump behind.
    """
    if limit_bytes <= 0:
        return None

    try:
        import resource  # POSIX only
    except ImportError:  # pragma: no cover - non-POSIX platform
        log.debug("resource module unavailable; not applying child limits")
        return None

    def _modifier() -> None:  # pragma: no cover - runs in the child process
        for resource_id, value in (
            (resource.RLIMIT_AS, int(limit_bytes)),
            (resource.RLIMIT_CORE, 0),
        ):
            try:
                resource.setrlimit(resource_id, (value, value))
            except (ValueError, OSError):
                # Hard limits cannot be raised above the parent's hard limit;
                # failing to apply a limit is not fatal for the conversion.
                pass

    return _modifier


def wrap_with_prlimit(
    program: str,
    args: list[str],
    limit_bytes: int,
) -> tuple[str, list[str]]:
    """Wrap *program* in ``prlimit`` when Qt cannot modify the child process.

    PySide6 does not expose ``QProcess::setChildProcessModifier``, so the
    util-linux ``prlimit`` helper is used instead.  If it is unavailable the
    original command is returned unchanged so conversion still works.
    """
    if limit_bytes <= 0:
        return program, args

    prlimit = shutil.which("prlimit")
    if not prlimit:
        return program, args

    return prlimit, [
        f"--as={int(limit_bytes)}",
        "--core=0",
        "--",
        program,
        *args,
    ]
