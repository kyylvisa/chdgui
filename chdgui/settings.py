"""Persistent settings with strict validation.

The old implementation used a broad ``except Exception`` around ``json.load``
and then trusted whatever types came back.  A hand-edited or corrupted file
could therefore inject a non-absolute output directory which was later used by
the recursive stale-directory purge.  Every field is now validated
individually and invalid values fall back to safe defaults.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .constants import (
    CODECS,
    COMMANDS,
    MAX_CHDMAN_MEMORY_LIMIT_GIB,
)
from .errors import SettingsError
from .system import default_cpu_count

log = logging.getLogger(__name__)

__all__ = ["Settings", "load_settings", "save_settings", "settings_path"]

_DEFAULT_CODEC = "zstd"


def settings_path() -> Path:
    """Return the XDG settings file path (not created on disk)."""
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(base) / "chdgui" / "settings.json"


def _as_int(value: Any) -> int | None:
    """Return *value* as a strict int, rejecting bools and non-numbers."""
    if type(value) is int:
        return value
    if isinstance(value, str):
        try:
            return int(value.strip(), 10)
        except ValueError:
            return None
    return None


@dataclass(frozen=True)
class Settings:
    """Validated settings snapshot."""

    output_directory: str = ""
    command: str = "auto"
    codec: str = _DEFAULT_CODEC
    cpu_cores: int = 0  # 0 == auto (resolved by :meth:`normalized`)
    memory_limit_gb: int = 0  # 0 == auto
    overwrite_existing: bool = False

    def normalized(self) -> Settings:
        """Return a copy with every field forced into a safe range."""
        cpus = default_cpu_count()

        cores = _as_int(self.cpu_cores)
        if cores is None or cores <= 0:
            cores = min(4, cpus)
        cores = max(1, min(cores, cpus))

        command = self.command if self.command in COMMANDS else "auto"
        codec = self.codec if self.codec in CODECS else _DEFAULT_CODEC

        memory = _as_int(self.memory_limit_gb)
        if memory is None or memory < 0:
            memory = 0
        memory = min(memory, MAX_CHDMAN_MEMORY_LIMIT_GIB)

        overwrite = (
            self.overwrite_existing
            if type(self.overwrite_existing) is bool
            else False
        )

        output = self.output_directory if isinstance(self.output_directory, str) else ""
        if output and not Path(output).is_absolute():
            # Relative paths are rejected: the stale-scratch purge must never
            # operate on a path whose meaning depends on the working directory.
            log.warning("Ignoring non-absolute output directory %r", output)
            output = ""

        return Settings(
            output_directory=output,
            command=command,
            codec=codec,
            cpu_cores=cores,
            memory_limit_gb=memory,
            overwrite_existing=overwrite,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "output_directory": self.output_directory,
            "command": self.command,
            "codec": self.codec,
            "cpu_cores": self.cpu_cores,
            "memory_limit_gb": self.memory_limit_gb,
            "overwrite_existing": self.overwrite_existing,
        }


def _from_mapping(data: Mapping[str, Any]) -> Settings:
    """Build settings from a mapping, validating each field in isolation."""
    output = data.get("output_directory", "")
    if not isinstance(output, str):
        log.warning("settings: output_directory is not a string; ignoring")
        output = ""

    command = data.get("command", "auto")
    if command not in COMMANDS:
        log.warning("settings: unknown command %r; using auto", command)
        command = "auto"

    codec = data.get("codec", _DEFAULT_CODEC)
    if codec not in CODECS:
        log.warning("settings: unknown codec %r; using %s", codec, _DEFAULT_CODEC)
        codec = _DEFAULT_CODEC

    cores = _as_int(data.get("cpu_cores", 0))
    memory = _as_int(data.get("memory_limit_gb", 0))

    overwrite = data.get("overwrite_existing", False)
    if type(overwrite) is not bool:
        log.warning("settings: overwrite_existing is not a bool; using False")
        overwrite = False

    return Settings(
        output_directory=output,
        command=command,
        codec=codec,
        cpu_cores=cores if cores is not None else 0,
        memory_limit_gb=memory if memory is not None else 0,
        overwrite_existing=overwrite,
    ).normalized()


def load_settings(path: Path | None = None) -> Settings:
    """Load settings, returning defaults for missing or malformed files."""
    target = path or settings_path()
    try:
        with open(target, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return Settings().normalized()
    except (OSError, ValueError) as exc:
        log.warning("Could not read settings from %s: %s", target, exc)
        return Settings().normalized()

    if not isinstance(data, Mapping):
        log.warning("Settings file %s does not contain an object", target)
        return Settings().normalized()

    try:
        return _from_mapping(data)
    except Exception:  # defensive: validation must never crash startup
        log.exception("Failed to interpret settings from %s", target)
        return Settings().normalized()


def save_settings(settings: Settings, path: Path | None = None) -> None:
    """Atomically persist *settings*.

    The write goes to a sibling temporary file and is then ``os.replace``d so a
    crash mid-write cannot truncate the existing configuration.
    """
    target = path or settings_path()
    payload = settings.normalized()

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise SettingsError(f"Cannot create settings directory: {exc}") from exc

    tmp_path = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        with open(tmp_path, "w", encoding="utf-8") as handle:
            json.dump(payload.to_dict(), handle, indent=4)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except OSError as exc:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise SettingsError(f"Cannot write settings to {target}: {exc}") from exc
