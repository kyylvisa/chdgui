from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from chdgui import extraction
from chdgui.constants import TEMP_DIR_PREFIX, TEMP_MARKER_NAME
from chdgui.errors import (
    ArchiveValidationError,
    ExtractionCancelled,
    ExtractionError,
    InsufficientSpaceError,
)


def make_zip(path: Path, entries: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return path


def _scratch_dirs(root: Path) -> list[Path]:
    return list(root.glob(TEMP_DIR_PREFIX + "*"))


def test_extracts_and_prefers_descriptor(tmp_path: Path) -> None:
    archive = make_zip(
        tmp_path / "game.zip",
        {
            "track.iso": b"x" * 100,
            "Game (Disc 1).cue": b"FILE \"track.iso\" BINARY\n",
            "readme.txt": b"hello",
        },
    )
    scratch = tmp_path / "scratch"

    result = extraction.extract_archive(archive, scratch)

    assert result.descriptor.name == "Game (Disc 1).cue"
    assert result.temp_dir.parent == scratch
    assert (result.temp_dir / "track.iso").read_bytes() == b"x" * 100
    assert (result.temp_dir / "readme.txt").read_bytes() == b"hello"
    assert (result.temp_dir / TEMP_MARKER_NAME).is_file()


def test_nested_directories_are_recreated(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "nested.zip", {"disc/game.cue": b"cue"})

    result = extraction.extract_archive(archive, tmp_path / "scratch")

    assert (result.temp_dir / "disc" / "game.cue").is_file()


def test_zip_slip_is_rejected(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "evil.zip", {"../evil.txt": b"pwned"})
    scratch = tmp_path / "scratch"

    with pytest.raises(ArchiveValidationError, match="Unsafe path"):
        extraction.extract_archive(archive, scratch)

    assert not (tmp_path / "evil.txt").exists()
    assert _scratch_dirs(scratch) == []


def test_absolute_member_path_is_rejected(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "abs.zip", {"/tmp/chdgui-evil": b"pwned"})

    with pytest.raises(ArchiveValidationError):
        extraction.extract_archive(archive, tmp_path / "scratch")


def test_empty_archive_is_rejected(tmp_path: Path) -> None:
    archive = tmp_path / "empty.zip"
    with zipfile.ZipFile(archive, "w"):
        pass

    with pytest.raises(ExtractionError, match="empty"):
        extraction.extract_archive(archive, tmp_path / "scratch")


def test_archive_without_descriptor_is_rejected(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "docs.zip", {"readme.txt": b"hello"})
    scratch = tmp_path / "scratch"

    with pytest.raises(ExtractionError, match=r"No \.cue"):
        extraction.extract_archive(archive, scratch)

    assert _scratch_dirs(scratch) == []


def test_insufficient_space_is_reported(tmp_path: Path, monkeypatch) -> None:
    archive = make_zip(tmp_path / "game.zip", {"game.cue": b"x" * 1024})
    monkeypatch.setattr(extraction, "free_space_bytes", lambda _path: 1)

    with pytest.raises(InsufficientSpaceError):
        extraction.extract_archive(archive, tmp_path / "scratch")


def test_max_extract_bytes_is_enforced(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "game.zip", {"game.iso": b"x" * 1024})

    with pytest.raises(ExtractionError, match="safety limit"):
        extraction.extract_archive(archive, tmp_path / "scratch", max_bytes=10)


def test_too_many_members_is_rejected(tmp_path: Path) -> None:
    archive = make_zip(
        tmp_path / "many.zip",
        {f"file{i}.bin": b"x" for i in range(5)},
    )

    with pytest.raises(ExtractionError, match="too many members"):
        extraction.extract_archive(archive, tmp_path / "scratch", max_members=2)


def test_cancellation_cleans_up(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "game.zip", {"game.iso": b"x" * 1024})
    scratch = tmp_path / "scratch"

    class CancelToken:
        def __init__(self) -> None:
            self.cancelled = False

        def is_set(self) -> bool:
            return self.cancelled

    token = CancelToken()

    def on_progress(_percent: int) -> None:
        token.cancelled = True

    with pytest.raises(ExtractionCancelled):
        extraction.extract_archive(
            archive,
            scratch,
            cancel_event=token,
            progress=on_progress,
            chunk_size=1,
        )

    assert _scratch_dirs(scratch) == []


def test_choose_scratch_root_rejects_relative_path() -> None:
    with pytest.raises(ExtractionError, match="must be absolute"):
        extraction.choose_scratch_root(Path("relative"), 1)


def _dead_pid() -> int:
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    return process.pid


def _make_marked_dir(root: Path, name: str, pid: int) -> Path:
    directory = root / name
    directory.mkdir()
    (directory / TEMP_MARKER_NAME).write_text(
        json.dumps({"pid": pid, "uid": os.getuid()}),
        encoding="utf-8",
    )
    return directory


def test_purge_only_removes_dead_marked_scratch_dirs(tmp_path: Path) -> None:
    dead = _make_marked_dir(tmp_path, TEMP_DIR_PREFIX + "dead", _dead_pid())
    live = _make_marked_dir(tmp_path, TEMP_DIR_PREFIX + "live", os.getpid())
    unmarked = tmp_path / (TEMP_DIR_PREFIX + "unmarked")
    unmarked.mkdir()

    removed = extraction.purge_stale_scratch([tmp_path])

    assert removed == 1
    assert not dead.exists()
    assert live.exists()
    assert unmarked.exists()


def test_purge_ignores_relative_and_missing_roots(tmp_path: Path) -> None:
    assert extraction.purge_stale_scratch([Path("relative"), tmp_path / "missing"]) == 0
