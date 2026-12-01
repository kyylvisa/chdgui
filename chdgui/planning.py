"""Pure conversion-planning logic (no Qt imports).

Given a list of user-selected files and an output directory this module
produces an immutable :class:`ConversionPlan` containing:

* one :class:`Job` per input file (source -> output ``.chd``), and
* any ``.m3u`` playlists required for multi-disc groups.

Keeping this separate from the UI makes the trickiest business rule -- the
"Disc N" grouping and output-path deduplication -- directly unit-testable.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from .constants import DISC_PATTERN, VALID_EXTENSIONS
from .errors import PlanningError

log = logging.getLogger(__name__)

__all__ = ["ConversionPlan", "Job", "Playlist", "build_plan", "write_playlists"]


@dataclass(frozen=True)
class Job:
    """A single source -> ``.chd`` conversion."""

    source: Path
    output: Path

    def __post_init__(self) -> None:
        source = Path(self.source)
        output = Path(self.output)
        object.__setattr__(self, "source", source)
        object.__setattr__(self, "output", output)

        if not source.is_absolute():
            raise PlanningError(f"Input path must be absolute: {source}")
        if not output.is_absolute():
            raise PlanningError(f"Output path must be absolute: {output}")
        if source.suffix.lower() not in VALID_EXTENSIONS:
            raise PlanningError(f"Unsupported input type: {source}")
        if output.suffix.lower() != ".chd":
            raise PlanningError(f"Output must end in .chd: {output}")
        if source.resolve() == output.resolve():
            raise PlanningError(f"Refusing to overwrite input file: {source}")


@dataclass(frozen=True)
class Playlist:
    """A ``.m3u`` file to write for a multi-disc group."""

    path: Path
    content: str

    def __post_init__(self) -> None:
        path = Path(self.path)
        object.__setattr__(self, "path", path)
        if not path.is_absolute():
            raise PlanningError(f"Playlist path must be absolute: {path}")


@dataclass(frozen=True)
class ConversionPlan:
    """The complete, validated batch to execute."""

    jobs: tuple[Job, ...]
    playlists: tuple[Playlist, ...] = ()

    def __post_init__(self) -> None:
        jobs = tuple(self.jobs)
        playlists = tuple(self.playlists)
        object.__setattr__(self, "jobs", jobs)
        object.__setattr__(self, "playlists", playlists)

        if not jobs:
            raise PlanningError("No conversion jobs were produced")

        seen: dict[Path, Job] = {}
        for job in jobs:
            if job.output in seen:
                raise PlanningError(
                    f"Both '{seen[job.output].source}' and '{job.source}' "
                    f"map to the same output '{job.output}'"
                )
            seen[job.output] = job

        playlist_paths: set[Path] = set()
        for playlist in playlists:
            if playlist.path in playlist_paths:
                raise PlanningError(f"Duplicate playlist path: {playlist.path}")
            playlist_paths.add(playlist.path)


def _validate_inputs(input_files: Iterable[Path], output_dir: Path) -> tuple[list[Path], Path]:
    out_dir = Path(output_dir)
    if not out_dir.is_absolute():
        raise PlanningError(f"Output directory must be absolute: {out_dir}")

    files: list[Path] = []
    for item in input_files:
        path = Path(item)
        if not path.is_absolute():
            raise PlanningError(f"Input path must be absolute: {path}")
        if path.suffix.lower() not in VALID_EXTENSIONS:
            raise PlanningError(f"Unsupported input type: {path}")
        files.append(path)

    if not files:
        raise PlanningError("No input files selected")

    return files, out_dir


def build_plan(input_files: Sequence[Path], output_dir: Path) -> ConversionPlan:
    """Map *input_files* into a validated :class:`ConversionPlan`.

    Multi-disc titles (``Game (Disc 1)``, ``Game (Disc 2)`` ...) are placed in
    a ``Game/`` subdirectory and a ``Game.m3u`` playlist is generated in the
    output root.  Everything else lands directly in the output root.
    """
    files, out_dir = _validate_inputs(input_files, output_dir)

    groups: dict[str, list[tuple[int, Path]]] = {}
    singles: list[Path] = []

    for path in files:
        match = DISC_PATTERN.search(path.stem)
        if not match:
            singles.append(path)
            continue

        disc_number = int(match.group(1) or match.group(2))
        base_name = path.stem[: match.start()].strip(" -_")
        if not base_name:
            raise PlanningError(
                f"Cannot derive a game name from '{path.name}' (empty disc title)"
            )
        groups.setdefault(base_name, []).append((disc_number, path))

    jobs: list[Job] = []
    playlists: list[Playlist] = []

    for base_name in sorted(groups, key=str.lower):
        entries = groups[base_name]
        entries.sort(key=lambda item: (item[0], item[1].name.lower()))

        if len(entries) == 1:
            # A lone "Game (Disc 1)" stays a normal single-file conversion.
            singles.append(entries[0][1])
            continue

        subfolder = out_dir / base_name
        playlist_lines: list[str] = []
        for _, source in entries:
            output = subfolder / f"{source.stem}.chd"
            jobs.append(Job(source, output))
            playlist_lines.append(f"{base_name}/{output.name}")

        playlists.append(
            Playlist(
                path=out_dir / f"{base_name}.m3u",
                content="\n".join(playlist_lines) + "\n",
            )
        )

    for source in sorted(singles, key=lambda item: (item.name.lower(), str(item))):
        jobs.append(Job(source, out_dir / f"{source.stem}.chd"))

    return ConversionPlan(tuple(jobs), tuple(playlists))


def write_playlists(plan: ConversionPlan) -> None:
    """Write every playlist in *plan*, raising :class:`PlanningError` on failure."""
    for playlist in plan.playlists:
        tmp_path = playlist.path.with_name(f".{playlist.path.name}.{os.getpid()}.tmp")
        try:
            playlist.path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path.write_text(playlist.content, encoding="utf-8")
            os.replace(tmp_path, playlist.path)
        except OSError as exc:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise PlanningError(
                f"Cannot write playlist '{playlist.path}': {exc}"
            ) from exc
