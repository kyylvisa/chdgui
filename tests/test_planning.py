from __future__ import annotations

from pathlib import Path

import pytest

from chdgui.errors import PlanningError
from chdgui.planning import build_plan, write_playlists


def test_multi_disc_grouping_is_numeric_and_writes_playlist(tmp_path: Path) -> None:
    output_dir = tmp_path / "out"
    output_dir.mkdir()

    inputs = [
        tmp_path / "Game (Disc 10).cue",
        tmp_path / "Game (Disc 2).cue",
    ]

    plan = build_plan(inputs, output_dir)

    assert [job.output.name for job in plan.jobs] == [
        "Game (Disc 2).chd",
        "Game (Disc 10).chd",
    ]
    assert all(job.output.parent == output_dir / "Game" for job in plan.jobs)
    assert len(plan.playlists) == 1
    assert plan.playlists[0].path == output_dir / "Game.m3u"
    assert plan.playlists[0].content == (
        "Game/Game (Disc 2).chd\n"
        "Game/Game (Disc 10).chd\n"
    )


def test_playlist_is_written_to_disk(tmp_path: Path) -> None:
    output_dir = tmp_path / "out"
    output_dir.mkdir()
    plan = build_plan(
        [tmp_path / "Game (Disc 1).cue", tmp_path / "Game (Disc 2).cue"],
        output_dir,
    )

    write_playlists(plan)

    assert (output_dir / "Game.m3u").read_text(encoding="utf-8") == (
        "Game/Game (Disc 1).chd\n"
        "Game/Game (Disc 2).chd\n"
    )


def test_lone_disc_file_is_treated_as_single(tmp_path: Path) -> None:
    output_dir = tmp_path / "out"
    output_dir.mkdir()

    plan = build_plan([tmp_path / "Game (Disc 1).cue"], output_dir)

    assert len(plan.jobs) == 1
    assert plan.jobs[0].output == output_dir / "Game (Disc 1).chd"
    assert plan.playlists == ()


def test_single_files_are_sorted_case_insensitively(tmp_path: Path) -> None:
    output_dir = tmp_path / "out"
    output_dir.mkdir()

    plan = build_plan([tmp_path / "beta.iso", tmp_path / "Alpha.iso"], output_dir)

    assert [job.output.name for job in plan.jobs] == ["Alpha.chd", "beta.chd"]


def test_duplicate_output_paths_are_rejected(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()

    with pytest.raises(PlanningError, match="same output"):
        build_plan(
            [tmp_path / "a" / "Game.iso", tmp_path / "b" / "Game.iso"],
            tmp_path / "out",
        )


def test_empty_disc_base_name_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(PlanningError, match="empty disc title"):
        build_plan([tmp_path / " (Disc 1).cue"], tmp_path / "out")


def test_unsupported_input_extension_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(PlanningError, match="Unsupported input type"):
        build_plan([tmp_path / "notes.txt"], tmp_path / "out")


def test_relative_output_directory_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(PlanningError, match="must be absolute"):
        build_plan([tmp_path / "Game.iso"], Path("relative-out"))


def test_relative_input_path_is_rejected() -> None:
    with pytest.raises(PlanningError, match="must be absolute"):
        build_plan([Path("Game.iso")], Path("/tmp/out"))


def test_empty_input_list_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(PlanningError, match="No input files"):
        build_plan([], tmp_path / "out")


def test_disc_subtitle_suffix_is_grouped(tmp_path: Path) -> None:
    output_dir = tmp_path / "out"
    output_dir.mkdir()

    plan = build_plan(
        [
            tmp_path / "Game (Disc 1) (Rev A).cue",
            tmp_path / "Game (Disc 2) (Rev A).cue",
        ],
        output_dir,
    )

    assert [job.output.name for job in plan.jobs] == [
        "Game (Disc 1) (Rev A).chd",
        "Game (Disc 2) (Rev A).chd",
    ]
    assert plan.playlists[0].path == output_dir / "Game.m3u"
