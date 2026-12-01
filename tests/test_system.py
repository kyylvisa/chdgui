from __future__ import annotations

import sys

import pytest

from chdgui import system
from chdgui.constants import GIB


def test_estimate_grows_with_threads() -> None:
    one = system.estimate_chdman_memory_bytes("createdvd", "lzma", 1)
    four = system.estimate_chdman_memory_bytes("createdvd", "lzma", 4)

    assert four > one > 0


def test_configured_limit_wins() -> None:
    assert system.resolve_memory_limit_bytes(2, "createdvd", "lzma", 8) == 2 * GIB


def test_auto_limit_is_bounded_by_available_ram(monkeypatch) -> None:
    monkeypatch.setattr(system, "available_ram_bytes", lambda: 4 * GIB)

    limit = system.resolve_memory_limit_bytes(0, "createdvd", "lzma", 8)

    assert 0 < limit <= int(4 * GIB * 0.9)


def test_estimate_used_when_ram_unknown(monkeypatch) -> None:
    monkeypatch.setattr(system, "available_ram_bytes", lambda: 0)

    assert system.resolve_memory_limit_bytes(0, "createcd", "cdlz", 2) == (
        system.estimate_chdman_memory_bytes("createcd", "cdlz", 2)
    )


def test_wrap_with_prlimit_is_a_noop_without_limit() -> None:
    program, args = system.wrap_with_prlimit("chdman", ["createcd"], 0)

    assert program == "chdman"
    assert args == ["createcd"]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="prlimit is Linux-only")
def test_wrap_with_prlimit_prefixes_command(monkeypatch) -> None:
    monkeypatch.setattr(system.shutil, "which", lambda name: "/usr/bin/prlimit")

    program, args = system.wrap_with_prlimit("chdman", ["createcd"], 1234)

    assert program == "/usr/bin/prlimit"
    assert args == ["--as=1234", "--core=0", "--", "chdman", "createcd"]


def test_wrap_with_prlimit_falls_back_when_missing(monkeypatch) -> None:
    monkeypatch.setattr(system.shutil, "which", lambda name: None)

    program, args = system.wrap_with_prlimit("chdman", ["createcd"], 1234)

    assert program == "chdman"
    assert args == ["createcd"]


def test_make_child_modifier_disabled_for_zero() -> None:
    assert system.make_child_modifier(0) is None


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="POSIX-only")
def test_make_child_modifier_returns_callable() -> None:
    modifier = system.make_child_modifier(1024 * 1024 * 1024)

    assert callable(modifier)
