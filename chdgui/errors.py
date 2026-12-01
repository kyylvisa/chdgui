"""Typed exceptions used across chdGUI.

Using dedicated exception types instead of bare ``ValueError``/``RuntimeError``
lets the Qt layer distinguish recoverable per-job failures from programming
errors that should abort the batch.
"""

from __future__ import annotations

__all__ = [
    "ArchiveValidationError",
    "ChdGuiError",
    "ExtractionCancelled",
    "ExtractionError",
    "InsufficientSpaceError",
    "PlanningError",
    "SettingsError",
]


class ChdGuiError(Exception):
    """Base class for all expected, user-reportable chdGUI errors."""


class SettingsError(ChdGuiError):
    """Raised when settings cannot be read or written."""


class PlanningError(ChdGuiError):
    """Raised when an input batch cannot be mapped to conversion jobs safely."""


class ExtractionError(ChdGuiError):
    """Raised when an archive cannot be extracted."""


class ArchiveValidationError(ExtractionError):
    """Raised for malformed or hostile archive content (e.g. Zip-Slip)."""


class InsufficientSpaceError(ExtractionError):
    """Raised when the scratch filesystem cannot hold the extracted data."""


class ExtractionCancelled(ExtractionError):
    """Raised internally when a running extraction honours a cancel request."""
