"""Qt wrapper around :func:`chdgui.extraction.extract_archive`.

Kept in a separate module so the extraction logic remains importable (and
testable) without PySide6.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from .errors import ChdGuiError, ExtractionCancelled
from .extraction import extract_archive

log = logging.getLogger(__name__)

__all__ = ["ZipExtractWorker"]


class ZipExtractWorker(QThread):
    """Extract a single archive on a background thread."""

    progress = Signal(int)
    succeeded = Signal(str, str)  # (descriptor_path, scratch_dir)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, zip_path: Path, scratch_root: Path, parent=None) -> None:
        super().__init__(parent)
        self.zip_path = Path(zip_path)
        self.scratch_root = Path(scratch_root)
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        """Request cancellation; the worker finishes cleanly and deletes its scratch dir."""
        self._cancel_event.set()

    def _emit_progress(self, percent: int) -> None:
        self.progress.emit(int(percent))

    def run(self) -> None:
        try:
            result = extract_archive(
                self.zip_path,
                self.scratch_root,
                cancel_event=self._cancel_event,
                progress=self._emit_progress,
            )
        except ExtractionCancelled:
            self.cancelled.emit()
        except ChdGuiError as exc:
            log.warning("Extraction failed for %s: %s", self.zip_path, exc)
            self.failed.emit(f"{self.zip_path.name}: {exc}")
        except Exception as exc:  # last-resort guard for the worker thread
            log.exception("Unexpected extraction error for %s", self.zip_path)
            self.failed.emit(f"{self.zip_path.name}: unexpected error: {exc}")
        else:
            self.succeeded.emit(str(result.descriptor), str(result.temp_dir))
