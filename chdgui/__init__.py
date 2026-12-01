"""chdGUI - a small Qt6 frontend for MAME's ``chdman`` utility.

The package is intentionally import-light: importing :mod:`chdgui` must not
pull in PySide6 so that the pure logic modules (planning, extraction,
settings) can be unit-tested without a display server.
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "2.0.0"
