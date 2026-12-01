from __future__ import annotations

from pathlib import Path

import pytest

from chdgui.chdman import (
    build_args,
    iso_has_udf,
    parse_progress,
    resolve_codec,
    resolve_command,
    split_stream,
)
from chdgui.constants import MAX_CD_ISO_BYTES
from chdgui.errors import PlanningError


def _write_iso(path: Path, length: int, identifier: bytes | None = None) -> Path:
    data = bytearray(length)
    if identifier is not None:
        data[0x8000 + 1 : 0x8000 + 6] = identifier
    path.write_bytes(bytes(data))
    return path


def test_cd_codec_mapping() -> None:
    assert resolve_codec("zstd", "createcd") == "cdzl"
    assert resolve_codec("lzma", "createcd") == "cdlz"
    assert resolve_codec("flac", "createcd") == "cdfl"
    assert resolve_codec("none", "createcd") == "none"


def test_dvd_codec_is_passed_through() -> None:
    assert resolve_codec("lzma", "createdvd") == "lzma"
    assert resolve_codec("zstd", "createhd") == "zstd"


def test_unknown_codec_is_rejected() -> None:
    with pytest.raises(PlanningError, match="Unknown codec"):
        resolve_codec("bogus", "createdvd")


def test_build_args_layout(tmp_path: Path) -> None:
    source = tmp_path / "game.cue"
    output = tmp_path / "game.chd"

    args = build_args("createcd", "cdzl", 4, source, output)

    assert args == [
        "createcd",
        "-np",
        "4",
        "-c",
        "cdzl",
        "-i",
        str(source),
        "-o",
        str(output),
    ]
    assert "-f" not in args


def test_build_args_overwrite_adds_force(tmp_path: Path) -> None:
    source = tmp_path / "game.cue"
    output = tmp_path / "game.chd"

    args = build_args(
        "createcd", "cdzl", 4, source, output, overwrite=True
    )

    assert args[:2] == ["createcd", "-f"]
    assert args.count("-f") == 1


@pytest.mark.parametrize("threads", [0, -1, 5000])
def test_build_args_rejects_bad_thread_counts(tmp_path: Path, threads: int) -> None:
    with pytest.raises(PlanningError, match="Thread count out of range"):
        build_args("createcd", "cdzl", threads, tmp_path / "a.cue", tmp_path / "a.chd")


def test_build_args_rejects_non_numeric_threads(tmp_path: Path) -> None:
    with pytest.raises(PlanningError, match="Invalid thread count"):
        build_args("createcd", "cdzl", "four", tmp_path / "a.cue", tmp_path / "a.chd")


def test_iso_udf_detection(tmp_path: Path) -> None:
    iso = _write_iso(tmp_path / "dvd.iso", 0x18000, b"NSR02")
    assert iso_has_udf(iso) is True


def test_iso_without_udf(tmp_path: Path) -> None:
    iso = _write_iso(tmp_path / "cd.iso", 0x18000)
    assert iso_has_udf(iso) is False


def test_iso_missing_file_returns_false(tmp_path: Path) -> None:
    assert iso_has_udf(tmp_path / "missing.iso") is False


def test_resolve_command_auto_detects_udf(tmp_path: Path) -> None:
    iso = _write_iso(tmp_path / "dvd.iso", 0x18000, b"NSR03")
    assert resolve_command(iso, "auto") == "createdvd"


def test_resolve_command_auto_small_iso_is_cd(tmp_path: Path) -> None:
    iso = _write_iso(tmp_path / "cd.iso", 0x10000)
    assert resolve_command(iso, "auto") == "createcd"


def test_resolve_command_auto_large_iso_is_dvd(tmp_path: Path) -> None:
    iso = tmp_path / "big.iso"
    with open(iso, "wb") as handle:
        handle.truncate(MAX_CD_ISO_BYTES + 1)
    assert resolve_command(iso, "auto") == "createdvd"


def test_resolve_command_explicit_value_wins(tmp_path: Path) -> None:
    assert resolve_command(tmp_path / "x.iso", "createhd") == "createhd"


def test_parse_progress() -> None:
    assert parse_progress(" 42.5% complete") == 42
    assert parse_progress("100% complete") == 100
    assert parse_progress("120% complete") == 100
    assert parse_progress("no progress here") is None


def test_split_stream_handles_cr_and_lf() -> None:
    lines, remainder = split_stream("", "10% complete\r20% complete\r")
    assert lines == ["10% complete", "20% complete"]
    assert remainder == ""

    lines, remainder = split_stream("", "first\nsecond\nthird")
    assert lines == ["first", "second"]
    assert remainder == "third"


def test_split_stream_keeps_partial_line() -> None:
    lines, remainder = split_stream("abc", "def")
    assert lines == []
    assert remainder == "abcdef"


def test_split_stream_caps_unbounded_output() -> None:
    lines, remainder = split_stream("", "x" * 100, max_bytes=10)
    assert lines == []
    assert remainder == "x" * 10
