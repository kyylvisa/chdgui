"""Application bootstrap.

Run with ``python -m chdgui`` (or the ``chdgui`` console script once the
project is installed).
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Sequence

from PySide6.QtCore import QLoggingCategory
from PySide6.QtWidgets import QApplication

from .ui.main_window import ChdGui

__all__ = ["configure_logging", "main"]


def configure_logging() -> None:
    """Send INFO-and-above logs to stderr in a stable, parseable format."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
        stream=sys.stderr,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Create the Qt application and run the event loop."""
    configure_logging()
    QLoggingCategory.setFilterRules(
        "kf.kio.widgets.kdirmodel.warning=false\n"
        "kf.iconthemes.warning=false"
    )

    application = QApplication(list(argv) if argv is not None else sys.argv)
    application.setApplicationName("chdGUI")
    application.setApplicationDisplayName("chdGUI")
    application.setOrganizationName("chdGUI")

    window = ChdGui()
    window.show()
    return int(application.exec())
