from __future__ import annotations

import json
from pathlib import Path

from chdgui.settings import Settings, load_settings, save_settings, settings_path
from chdgui.system import default_cpu_count


def test_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    original = Settings(
        output_directory=str(tmp_path),
        command="createdvd",
        codec="lzma",
        cpu_cores=2,
        memory_limit_gb=8,
    )

    save_settings(original, path)

    assert load_settings(path) == original


def test_overwrite_existing_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    original = Settings(
        output_directory=str(tmp_path),
        overwrite_existing=True,
    )

    save_settings(original, path)

    loaded = load_settings(path)
    assert loaded.overwrite_existing is True


def test_overwrite_existing_rejects_non_bool(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps({"overwrite_existing": "yes"}), encoding="utf-8"
    )

    assert load_settings(path).overwrite_existing is False


def test_missing_file_returns_defaults(tmp_path: Path) -> None:
    loaded = load_settings(tmp_path / "nope.json")

    assert loaded.output_directory == ""
    assert loaded.command == "auto"
    assert loaded.codec == "zstd"
    assert 1 <= loaded.cpu_cores <= default_cpu_count()


def test_malformed_json_returns_defaults(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text("{not valid json", encoding="utf-8")

    loaded = load_settings(path)

    assert loaded.command == "auto"
    assert loaded.codec == "zstd"


def test_non_object_json_returns_defaults(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps([1, 2, 3]), encoding="utf-8")

    assert load_settings(path).command == "auto"


def test_relative_output_directory_is_discarded(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"output_directory": "relative/dir"}), encoding="utf-8")

    assert load_settings(path).output_directory == ""


def test_unknown_command_and_codec_are_replaced(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps({"command": "explode", "codec": "rot13"}),
        encoding="utf-8",
    )

    loaded = load_settings(path)

    assert loaded.command == "auto"
    assert loaded.codec == "zstd"


def test_cpu_cores_are_clamped(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"

    path.write_text(json.dumps({"cpu_cores": 9999}), encoding="utf-8")
    assert load_settings(path).cpu_cores == default_cpu_count()

    path.write_text(json.dumps({"cpu_cores": -5}), encoding="utf-8")
    assert 1 <= load_settings(path).cpu_cores <= default_cpu_count()


def test_memory_limit_is_clamped(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"memory_limit_gb": 10_000}), encoding="utf-8")

    assert load_settings(path).memory_limit_gb == 256


def test_bool_is_not_accepted_as_integer(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"cpu_cores": True}), encoding="utf-8")

    assert 1 <= load_settings(path).cpu_cores <= default_cpu_count()


def test_save_creates_parent_and_leaves_no_temp_file(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "deeper" / "settings.json"

    save_settings(Settings(output_directory=str(tmp_path)), path)

    assert path.is_file()
    assert list(path.parent.glob(".*.tmp")) == []


def test_settings_path_respects_xdg(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    assert settings_path() == tmp_path / "chdgui" / "settings.json"
