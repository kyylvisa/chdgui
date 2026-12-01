"""Main window for chdGUI.

Design notes / invariants
-------------------------
* ``_job_finalized`` is a one-shot guard: exactly one of
  :meth:`ChdGui._on_process_finished`, :meth:`ChdGui._on_process_error`,
  :meth:`ChdGui._on_extract_failed`, :meth:`ChdGui._on_extract_cancelled`
  and :meth:`ChdGui._fail_current_job` may complete a job.  ``QProcess`` can
  emit both ``errorOccurred`` and ``finished`` for the same crash, and slot
  exceptions used to leave the batch permanently stuck; the guard makes the
  batch advance exactly once.
* The extraction ``QThread`` is always waited for and ``deleteLater``-ed.  A
  running QThread must never be garbage-collected or destroyed with its parent
  window, which aborts the process ("QThread: Destroyed while thread is still
  running").
* Every slot that can raise is wrapped by :func:`guarded`, which converts an
  unexpected exception into a clean batch abort instead of a half-disabled UI.
"""

from __future__ import annotations

import functools
import logging
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QProcess, QTimer, Slot
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..chdman import (
    build_args,
    parse_progress,
    resolve_codec,
    resolve_command,
    split_stream,
)
from ..constants import (
    CANCEL_GRACE_MS,
    CODECS,
    COMMANDS,
    MAX_CHDMAN_MEMORY_LIMIT_GIB,
    PROCESS_KILL_TIMEOUT_MS,
    PROCESS_START_TIMEOUT_MS,
    VALID_EXTENSIONS,
    WORKER_SHUTDOWN_WAIT_MS,
)
from ..errors import ChdGuiError, PlanningError, SettingsError
from ..extraction import purge_stale_scratch
from ..planning import ConversionPlan, Job, build_plan, write_playlists
from ..settings import Settings, load_settings, save_settings
from ..system import (
    default_cpu_count,
    make_child_modifier,
    resolve_memory_limit_bytes,
    wrap_with_prlimit,
)
from ..workers import ZipExtractWorker

log = logging.getLogger(__name__)

__all__ = ["ChdGui"]


def guarded(method: Callable[..., Any]) -> Callable[..., Any]:
    """Turn an unexpected exception in a slot into a clean batch abort."""

    @functools.wraps(method)
    def wrapper(self: ChdGui, *args: Any, **kwargs: Any) -> Any:
        try:
            return method(self, *args, **kwargs)
        except Exception:
            log.exception("Unhandled exception in %s", method.__name__)
            self._abort_after_internal_error()
            return None

    return wrapper


class ChdGui(QMainWindow):
    """Qt main window coordinating extraction and chdman processes."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("chdGUI")
        self.resize(620, 520)

        # ---- Run state ------------------------------------------------
        self.plan: ConversionPlan | None = None
        self.queue: list[Job] = []
        self.current_job: Job | None = None
        self.current_temp_dir: Path | None = None
        self.extract_worker: ZipExtractWorker | None = None
        self.total_jobs = 0
        self.completed_jobs = 0
        self.failed_jobs: list[str] = []
        self.skipped_jobs: list[str] = []
        self.is_cancelled = False
        self._batch_active = False
        self._job_finalized = True
        self._started_outputs: set[Path] = set()
        self._stdout_buffer = ""
        self._chdman_path = "chdman"
        self._process_signals_connected = False
        self._starting = False
        self._deferred_start_error: str | None = None
        self._deferred_finish: tuple[int, QProcess.ExitStatus] | None = None

        self.central_widget = QWidget()
        self.setCentralWidget(self.central_widget)
        self.main_layout = QVBoxLayout(self.central_widget)

        self.setup_ui()
        self._load_settings_into_ui()
        self._purge_stale_scratch()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------
    def setup_ui(self) -> None:
        # --- Settings ---
        self.settings_group = QGroupBox("Settings")
        settings_layout = QHBoxLayout()

        self.compression_label = QLabel("Command:")
        self.compression_combo = QComboBox()
        self.compression_combo.addItems(list(COMMANDS))

        self.codec_label = QLabel("Codec:")
        self.codec_combo = QComboBox()
        self.codec_combo.addItems(list(CODECS))

        self.cpu_label = QLabel("CPU Cores:")
        self.cpu_spinbox = QSpinBox()
        max_cpus = default_cpu_count()
        self.cpu_spinbox.setMinimum(1)
        self.cpu_spinbox.setMaximum(max_cpus)
        self.cpu_spinbox.setValue(min(4, max_cpus))

        self.memory_label = QLabel("Mem limit:")
        self.memory_spinbox = QSpinBox()
        self.memory_spinbox.setRange(0, MAX_CHDMAN_MEMORY_LIMIT_GIB)
        self.memory_spinbox.setSuffix(" GB")
        self.memory_spinbox.setSpecialValueText("auto")
        self.memory_spinbox.setToolTip(
            "Address-space limit for the chdman child process.\n"
            "0 (auto) derives a limit from the codec and thread count."
        )

        self.overwrite_checkbox = QCheckBox("Overwrite existing .chd")
        self.overwrite_checkbox.setToolTip(
            "When unchecked (default), existing .chd files are skipped and "
            "chdman runs without -f, so it cannot replace them."
        )

        settings_layout.addWidget(self.compression_label)
        settings_layout.addWidget(self.compression_combo)
        settings_layout.addSpacing(16)
        settings_layout.addWidget(self.codec_label)
        settings_layout.addWidget(self.codec_combo)
        settings_layout.addSpacing(16)
        settings_layout.addWidget(self.cpu_label)
        settings_layout.addWidget(self.cpu_spinbox)
        settings_layout.addSpacing(16)
        settings_layout.addWidget(self.memory_label)
        settings_layout.addWidget(self.memory_spinbox)
        settings_layout.addSpacing(16)
        settings_layout.addWidget(self.overwrite_checkbox)
        settings_layout.addStretch()
        self.settings_group.setLayout(settings_layout)
        self.main_layout.addWidget(self.settings_group)

        # --- Input files ---
        self.file_group = QGroupBox("File Selection")
        file_layout = QVBoxLayout()

        input_layout = QHBoxLayout()
        self.input_list = QListWidget()

        input_buttons_layout = QVBoxLayout()
        self.add_files_btn = QPushButton("Add Files")
        self.add_files_btn.clicked.connect(self.add_input_files)
        self.add_folder_btn = QPushButton("Add Folder")
        self.add_folder_btn.clicked.connect(self.add_input_folder)
        self.clear_files_btn = QPushButton("Clear List")
        self.clear_files_btn.clicked.connect(self.clear_input_files)

        input_buttons_layout.addWidget(self.add_files_btn)
        input_buttons_layout.addWidget(self.add_folder_btn)
        input_buttons_layout.addWidget(self.clear_files_btn)
        input_buttons_layout.addStretch()

        input_layout.addWidget(self.input_list)
        input_layout.addLayout(input_buttons_layout)
        file_layout.addLayout(input_layout)

        output_layout = QHBoxLayout()
        self.output_label = QLabel("Output Directory:")
        self.output_edit = QLineEdit()
        self.output_edit.setReadOnly(True)
        self.browse_output_btn = QPushButton("Browse")
        self.browse_output_btn.clicked.connect(self.browse_output_dir)

        output_layout.addWidget(self.output_label)
        output_layout.addWidget(self.output_edit)
        output_layout.addWidget(self.browse_output_btn)
        file_layout.addLayout(output_layout)

        self.file_group.setLayout(file_layout)
        self.main_layout.addWidget(self.file_group)

        # --- Controls ---
        controls_layout = QHBoxLayout()
        self.convert_btn = QPushButton("Convert")
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setEnabled(False)

        self.convert_btn.clicked.connect(self.start_conversion)
        self.cancel_btn.clicked.connect(self.cancel_conversion)

        controls_layout.addWidget(self.convert_btn)
        controls_layout.addWidget(self.cancel_btn)
        self.main_layout.addLayout(controls_layout)

        # --- Progress ---
        self.feedback_group = QGroupBox("Progress")
        feedback_layout = QVBoxLayout()

        self.status_label = QLabel("Status: Idle")

        self.current_progress_label = QLabel("Current File Progress:")
        self.current_progress = QProgressBar()
        self.current_progress.setRange(0, 100)
        self.current_progress.setValue(0)

        self.batch_progress_label = QLabel("Overall Batch Progress:")
        self.batch_progress = QProgressBar()
        self.batch_progress.setRange(0, 100)
        self.batch_progress.setValue(0)

        feedback_layout.addWidget(self.status_label)
        feedback_layout.addWidget(self.current_progress_label)
        feedback_layout.addWidget(self.current_progress)
        feedback_layout.addWidget(self.batch_progress_label)
        feedback_layout.addWidget(self.batch_progress)

        self.feedback_group.setLayout(feedback_layout)
        self.main_layout.addWidget(self.feedback_group)

        # --- Process & timers ---
        # finished/errorOccurred are connected per job (see
        # ``_connect_process_signals``) so a late signal from a finished job
        # can never be mistaken for a result of the next job.
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.MergedChannels)
        self.process.readyReadStandardOutput.connect(self.handle_stdout)

        self.kill_timer = QTimer(self)
        self.kill_timer.setSingleShot(True)
        self.kill_timer.timeout.connect(self.force_kill_if_running)

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------
    def _load_settings_into_ui(self) -> None:
        settings = load_settings()
        if settings.output_directory:
            self.output_edit.setText(settings.output_directory)
        self._select_combo_text(self.compression_combo, settings.command)
        self._select_combo_text(self.codec_combo, settings.codec)
        self.cpu_spinbox.setValue(settings.cpu_cores)
        self.memory_spinbox.setValue(settings.memory_limit_gb)
        self.overwrite_checkbox.setChecked(settings.overwrite_existing)

    @staticmethod
    def _select_combo_text(combo: QComboBox, text: str) -> None:
        index = combo.findText(text)
        if index >= 0:
            combo.setCurrentIndex(index)

    def _current_settings(self) -> Settings:
        return Settings(
            output_directory=self.output_edit.text().strip(),
            command=self.compression_combo.currentText(),
            codec=self.codec_combo.currentText(),
            cpu_cores=self.cpu_spinbox.value(),
            memory_limit_gb=self.memory_spinbox.value(),
            overwrite_existing=self.overwrite_checkbox.isChecked(),
        )

    def _purge_stale_scratch(self) -> None:
        roots: set[Path] = {Path.cwd()}
        output_text = self.output_edit.text().strip()
        if output_text:
            output_path = Path(output_text)
            if output_path.is_absolute():
                roots.add(output_path)
        try:
            removed = purge_stale_scratch(roots)
            if removed:
                log.info("Removed %d stale scratch director(ies)", removed)
        except Exception:
            log.exception("Stale scratch cleanup failed")

    # ------------------------------------------------------------------
    # File selection
    # ------------------------------------------------------------------
    def _existing_items_set(self) -> set[str]:
        return {self.input_list.item(i).text() for i in range(self.input_list.count())}

    @Slot()
    @guarded
    def add_input_files(self) -> None:
        extension_filter = " ".join(f"*{ext}" for ext in VALID_EXTENSIONS)
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Select Disc Images or Archives",
            "",
            f"Supported Files ({extension_filter});;All Files (*)",
        )
        existing = self._existing_items_set()
        for file_path in files:
            if file_path not in existing:
                self.input_list.addItem(file_path)
                existing.add(file_path)

    @Slot()
    @guarded
    def add_input_folder(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "Select Folder with Disc Images")
        if not directory:
            return

        folder_path = Path(directory)
        try:
            entries = sorted(folder_path.iterdir())
        except OSError as exc:
            QMessageBox.warning(self, "Cannot Read Folder", f"{directory}: {exc}")
            return

        existing = self._existing_items_set()
        for entry in entries:
            try:
                if not entry.is_file() or entry.suffix.lower() not in VALID_EXTENSIONS:
                    continue
            except OSError:
                continue
            text = str(entry)
            if text not in existing:
                self.input_list.addItem(text)
                existing.add(text)

    @Slot()
    @guarded
    def clear_input_files(self) -> None:
        self.input_list.clear()

    @Slot()
    @guarded
    def browse_output_dir(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "Select Output Directory")
        if directory:
            self.output_edit.setText(directory)

    def set_ui_enabled(self, enabled: bool) -> None:
        self.settings_group.setEnabled(enabled)
        self.file_group.setEnabled(enabled)
        self.convert_btn.setEnabled(enabled)
        self.cancel_btn.setEnabled(not enabled)

    # ------------------------------------------------------------------
    # Batch start
    # ------------------------------------------------------------------
    @Slot()
    @guarded
    def start_conversion(self) -> None:
        if self._batch_active:
            return

        if self.input_list.count() == 0:
            QMessageBox.warning(self, "Error", "No input files selected.")
            return

        output_text = self.output_edit.text().strip()
        if not output_text:
            QMessageBox.warning(self, "Error", "No output directory selected.")
            return

        output_dir = Path(output_text).expanduser()
        if not output_dir.is_absolute():
            QMessageBox.critical(
                self, "Error", f"Output directory must be absolute: {output_dir}"
            )
            return

        chdman_path = shutil.which("chdman")
        if not chdman_path:
            QMessageBox.critical(
                self, "Error", "chdman executable not found in system PATH."
            )
            return
        self._chdman_path = chdman_path

        inputs: list[Path] = []
        for index in range(self.input_list.count()):
            path = Path(self.input_list.item(index).text())
            if path.suffix.lower() not in VALID_EXTENSIONS:
                QMessageBox.warning(self, "Error", f"Unsupported file type: {path}")
                return
            inputs.append(path)

        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            QMessageBox.critical(
                self, "Error", f"Cannot create output directory '{output_dir}': {exc}"
            )
            return

        if not os.access(output_dir, os.W_OK):
            QMessageBox.critical(
                self, "Error", f"Output directory is not writable: {output_dir}"
            )
            return

        try:
            plan = build_plan(inputs, output_dir)
            write_playlists(plan)
        except PlanningError as exc:
            QMessageBox.warning(self, "Cannot Start", str(exc))
            return

        self.plan = plan
        self.queue = list(plan.jobs)
        self.total_jobs = len(self.queue)
        self.completed_jobs = 0
        self.failed_jobs = []
        self.skipped_jobs = []
        self.current_job = None
        self.current_temp_dir = None
        self.is_cancelled = False
        self._batch_active = True
        self._job_finalized = True
        self._started_outputs.clear()

        self.batch_progress.setValue(0)
        self.current_progress.setValue(0)
        self.set_ui_enabled(False)
        self.run_next_job()

    # ------------------------------------------------------------------
    # Job sequencing
    # ------------------------------------------------------------------
    def run_next_job(self) -> None:
        if not self._batch_active:
            return
        self._cleanup_temp_dir()

        if self.is_cancelled:
            self._finish_batch(cancelled=True)
            return

        if not self.queue:
            self._finish_batch(cancelled=False)
            return

        job = self.queue.pop(0)
        self.current_job = job
        self._job_finalized = False
        self.current_progress.setValue(0)

        processed = (
            self.completed_jobs + len(self.failed_jobs) + len(self.skipped_jobs)
        )
        batch_percent = int((processed / self.total_jobs) * 100) if self.total_jobs else 0
        self.batch_progress.setValue(batch_percent)

        if not self.overwrite_checkbox.isChecked() and job.output.exists():
            self._skip_current_job()
            return

        if job.source.suffix.lower() == ".zip":
            self._start_extraction(job)
        else:
            self._start_chdman(job.source, job.output)

    def _start_extraction(self, job: Job) -> None:
        try:
            worker = ZipExtractWorker(job.source, job.output.parent, self)
        except (RuntimeError, TypeError, ValueError) as exc:
            # QThread construction or Path conversion failed; fail this job
            # rather than the whole batch.
            self._fail_current_job(f"could not start extractor: {exc}")
            return

        self.extract_worker = worker
        worker.finished.connect(self._on_worker_finished)
        worker.progress.connect(self.current_progress.setValue)
        worker.succeeded.connect(self._on_extract_succeeded)
        worker.failed.connect(self._on_extract_failed)
        worker.cancelled.connect(self._on_extract_cancelled)

        self.status_label.setText(f"Status: Extracting {job.source.name}...")
        worker.start()

    def _connect_process_signals(self) -> None:
        """Connect process result signals for exactly one job."""
        if self._process_signals_connected:
            return
        self.process.finished.connect(self._on_process_finished)
        self.process.errorOccurred.connect(self._on_process_error)
        self._process_signals_connected = True

    def _disconnect_process_signals(self) -> None:
        """Drop process result signals so stale results cannot leak between jobs."""
        if not self._process_signals_connected:
            return
        for signal, slot in (
            (self.process.finished, self._on_process_finished),
            (self.process.errorOccurred, self._on_process_error),
        ):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        self._process_signals_connected = False

    def _start_chdman(self, source_image: Path, out_file: Path) -> None:
        job = self.current_job
        if job is None:
            log.error("start_chdman called without a current job")
            return

        self._disconnect_process_signals()

        try:
            command = resolve_command(source_image, self.compression_combo.currentText())
            codec = resolve_codec(self.codec_combo.currentText(), command)
            args = build_args(
                command,
                codec,
                self.cpu_spinbox.value(),
                source_image,
                out_file,
                overwrite=self.overwrite_checkbox.isChecked(),
            )
        except ChdGuiError as exc:
            self._fail_current_job(str(exc))
            return

        self.status_label.setText(f"Status: Converting {job.source.name} ({command})...")
        self.current_progress.setValue(0)
        self._stdout_buffer = ""
        self._started_outputs.add(out_file)

        limit_bytes = resolve_memory_limit_bytes(
            self.memory_spinbox.value(),
            command,
            codec,
            self.cpu_spinbox.value(),
        )

        program = self._chdman_path
        argv = list(args)
        modifier = make_child_modifier(limit_bytes)
        applied = False
        if modifier is not None:
            setter = getattr(self.process, "setChildProcessModifier", None)
            if setter is not None:
                try:
                    setter(modifier)
                    applied = True
                except (TypeError, RuntimeError):
                    log.warning("Could not install child process modifier", exc_info=True)
            if not applied:
                # PySide6 does not expose setChildProcessModifier; prlimit is
                # the portable Linux fallback for enforcing RLIMIT_AS.
                program, argv = wrap_with_prlimit(self._chdman_path, argv, limit_bytes)
                applied = program != self._chdman_path
            if not applied:
                log.warning(
                    "No memory-limit mechanism available; running chdman uncapped"
                )

        self._deferred_start_error = None
        self._deferred_finish = None
        self._starting = True
        self._connect_process_signals()
        try:
            # Discard any output still buffered from a previous job.
            self.process.readAllStandardOutput()
            self.process.start(program, argv)
            started = self.process.waitForStarted(PROCESS_START_TIMEOUT_MS)
        finally:
            self._starting = False

        if not started:
            message = (
                self._deferred_start_error
                or self.process.errorString()
                or "unknown error"
            )
            self._fail_current_job(f"failed to start chdman: {message}")
            return

        deferred = self._deferred_finish
        self._deferred_finish = None
        if deferred is not None:
            self._on_process_finished(*deferred)

    def _skip_current_job(self) -> None:
        """Mark a job skipped because its output already exists."""
        if self._job_finalized:
            return
        self._job_finalized = True

        job = self.current_job
        name = job.source.name if job is not None else "Unknown"
        output = str(job.output) if job is not None else "?"
        self.skipped_jobs.append(name)
        log.info("Skipping %s: output already exists (%s)", name, output)
        self.status_label.setText(f"Status: Skipping {name} (already exists)...")

        self._cleanup_temp_dir()
        self.current_job = None
        QTimer.singleShot(0, self.run_next_job)

    def _finish_batch(self, cancelled: bool) -> None:
        self._job_finalized = True
        self._disconnect_process_signals()
        self.current_job = None
        self._batch_active = False
        self._cleanup_temp_dir()
        self.set_ui_enabled(True)

        if cancelled or self.is_cancelled:
            self.status_label.setText("Status: Cancelled")
            return

        self.batch_progress.setValue(100)
        skipped = len(self.skipped_jobs)
        if not self.failed_jobs:
            if self.completed_jobs == 0 and skipped:
                self.status_label.setText(
                    f"Status: Skipped {skipped} file(s) that already exist."
                )
            else:
                suffix = f" Skipped {skipped} existing." if skipped else ""
                self.status_label.setText(
                    f"Status: Success! Converted {self.completed_jobs} file(s).{suffix}"
                )
        elif self.completed_jobs == 0:
            skipped_note = f", {skipped} skipped" if skipped else ""
            self.status_label.setText(
                f"Status: Failed ({len(self.failed_jobs)} file(s) failed{skipped_note})."
            )
            QMessageBox.warning(
                self,
                "Conversion Failed",
                "All conversions failed:\n\n" + "\n".join(self.failed_jobs),
            )
        else:
            skipped_note = f", {skipped} skipped" if skipped else ""
            self.status_label.setText(
                f"Status: Completed with errors "
                f"({self.completed_jobs} succeeded, "
                f"{len(self.failed_jobs)} failed{skipped_note})."
            )
            QMessageBox.warning(
                self,
                "Completed with Errors",
                "The following files failed to convert:\n\n"
                + "\n".join(self.failed_jobs),
            )

    def _fail_current_job(self, message: str) -> None:
        """Complete the current job as failed, then advance exactly once."""
        if self._job_finalized:
            return
        self._job_finalized = True
        self._disconnect_process_signals()

        job = self.current_job
        name = job.source.name if job is not None else "Unknown"
        entry = f"{name}: {message}" if message else name
        self.failed_jobs.append(entry)
        log.error("Job failed: %s", entry)
        self.status_label.setText(f"Status: Failed {name}, skipping...")

        self._cleanup_partial_output()
        self._cleanup_temp_dir()
        self.current_job = None
        # Advance via the event loop so a long run of synchronous start
        # failures cannot grow the Python call stack.
        QTimer.singleShot(0, self.run_next_job)

    # ------------------------------------------------------------------
    # Extraction signal handlers
    # ------------------------------------------------------------------
    def _detach_worker(self) -> ZipExtractWorker | None:
        worker = self.extract_worker
        self.extract_worker = None
        if worker is None:
            return None
        # run() emits its final signal as its last action, so this wait is
        # effectively instantaneous and guarantees the object can be deleted.
        if worker.isRunning():
            worker.wait(WORKER_SHUTDOWN_WAIT_MS)
        worker.deleteLater()
        return worker

    @Slot()
    def _on_worker_finished(self) -> None:
        """Backstop cleanup for a worker that emitted no result signal."""
        worker = self.extract_worker
        if worker is None:
            return
        if worker.isRunning():
            worker.wait(WORKER_SHUTDOWN_WAIT_MS)
        self.extract_worker = None
        worker.deleteLater()

    @Slot(str, str)
    @guarded
    def _on_extract_succeeded(self, descriptor_path: str, temp_dir: str) -> None:
        self._detach_worker()

        if self._job_finalized or self.current_job is None:
            shutil.rmtree(temp_dir, ignore_errors=True)
            return

        if self.is_cancelled:
            shutil.rmtree(temp_dir, ignore_errors=True)
            self._finish_batch(cancelled=True)
            return

        self.current_temp_dir = Path(temp_dir)
        self._start_chdman(Path(descriptor_path), self.current_job.output)

    @Slot(str)
    @guarded
    def _on_extract_failed(self, message: str) -> None:
        self._detach_worker()
        self._fail_current_job(message)

    @Slot()
    @guarded
    def _on_extract_cancelled(self) -> None:
        self._detach_worker()
        if self._job_finalized:
            return
        self._job_finalized = True
        self._cleanup_temp_dir()
        self.current_job = None
        self._finish_batch(cancelled=True)

    # ------------------------------------------------------------------
    # chdman process handlers
    # ------------------------------------------------------------------
    @Slot()
    @guarded
    def handle_stdout(self) -> None:
        data = self.process.readAllStandardOutput()
        chunk = bytes(data.data()).decode("utf-8", errors="replace")
        lines, self._stdout_buffer = split_stream(self._stdout_buffer, chunk)

        for line in lines:
            if not line.strip():
                continue
            percent = parse_progress(line)
            if percent is not None:
                self.current_progress.setValue(percent)
                continue
            log.info("chdman: %s", line)

    @Slot(int, QProcess.ExitStatus)
    @guarded
    def _on_process_finished(self, exit_code: int, exit_status: QProcess.ExitStatus) -> None:
        self.kill_timer.stop()
        if self._starting:
            # Process produced a result before ``waitForStarted`` returned;
            # replay it once the start sequence has completed.
            self._deferred_finish = (exit_code, exit_status)
            return
        self._disconnect_process_signals()
        if self._job_finalized:
            return

        if self.is_cancelled:
            self._job_finalized = True
            self._cleanup_partial_output()
            self._cleanup_temp_dir()
            self.current_job = None
            self._finish_batch(cancelled=True)
            return

        if exit_status == QProcess.ExitStatus.CrashExit or exit_code != 0:
            self._fail_current_job(f"chdman exited with status {exit_code}")
            return

        job = self.current_job
        if job is not None and not job.output.is_file():
            self._fail_current_job(
                "chdman reported success but no output file was produced"
            )
            return

        self._job_finalized = True
        if job is not None:
            self._preserve_sbi_files(job.output)
            self._started_outputs.discard(job.output)

        self.completed_jobs += 1
        self.current_progress.setValue(100)
        self._cleanup_temp_dir()
        self.current_job = None
        QTimer.singleShot(0, self.run_next_job)

    @Slot(QProcess.ProcessError)
    @guarded
    def _on_process_error(self, error: QProcess.ProcessError) -> None:
        if self._starting:
            if error == QProcess.ProcessError.FailedToStart:
                self._deferred_start_error = self.process.errorString()
            return

        if self._job_finalized:
            return

        if error == QProcess.ProcessError.FailedToStart:
            self.kill_timer.stop()
            self._fail_current_job(
                f"failed to start chdman: {self.process.errorString()}"
            )
            return

        log.warning("chdman process error %s: %s", error, self.process.errorString())
        # For a crash, ``finished`` normally follows.  If the process is
        # already gone and no ``finished`` arrives, do not leave the batch
        # hanging with a disabled UI: give the finished signal a short grace
        # period, then fail the job explicitly.
        if self.process.state() == QProcess.NotRunning:
            QTimer.singleShot(1000, self._on_process_error_timeout)

    @Slot()
    @guarded
    def _on_process_error_timeout(self) -> None:
        if self._job_finalized:
            return
        if self.process.state() == QProcess.NotRunning:
            self._fail_current_job(
                f"chdman process error: {self.process.errorString()}"
            )

    @Slot()
    @guarded
    def cancel_conversion(self) -> None:
        if not self._batch_active:
            return

        self.is_cancelled = True
        self.cancel_btn.setEnabled(False)

        if self.extract_worker is not None and self.extract_worker.isRunning():
            self.status_label.setText("Status: Cancelling extraction...")
            self.extract_worker.cancel()
            self._cleanup_all_partial_outputs()
            return

        if self.process.state() != QProcess.NotRunning:
            self.status_label.setText("Status: Cancelling...")
            self.process.terminate()
            self.kill_timer.start(CANCEL_GRACE_MS)
            return

        self._cleanup_all_partial_outputs()
        self._finish_batch(cancelled=True)

    @Slot()
    def force_kill_if_running(self) -> None:
        if self.process.state() != QProcess.NotRunning:
            self.process.kill()

    # ------------------------------------------------------------------
    # Cleanup helpers
    # ------------------------------------------------------------------
    def _cleanup_partial_output(self) -> None:
        job = self.current_job
        if job is None:
            return
        try:
            job.output.unlink(missing_ok=True)
        except OSError as exc:
            log.warning("Failed to remove partial file %s: %s", job.output, exc)
        self._started_outputs.discard(job.output)

    def _cleanup_all_partial_outputs(self) -> None:
        for out_file in list(self._started_outputs):
            try:
                out_file.unlink(missing_ok=True)
            except OSError as exc:
                log.warning("Failed to remove partial file %s: %s", out_file, exc)
        self._started_outputs.clear()

    def _cleanup_temp_dir(self) -> None:
        if self.current_temp_dir is not None:
            shutil.rmtree(self.current_temp_dir, ignore_errors=True)
            self.current_temp_dir = None

    def _preserve_sbi_files(self, out_chd: Path) -> None:
        if self.current_temp_dir is None:
            return

        try:
            sbi_files = sorted(
                path
                for path in Path(self.current_temp_dir).rglob("*.sbi")
                if path.is_file()
            )
        except OSError as exc:
            log.warning("Could not scan for .sbi files: %s", exc)
            return
        if not sbi_files:
            return

        if len(sbi_files) == 1:
            targets = [out_chd.with_suffix(".sbi")]
        else:
            targets = [out_chd.parent / path.name for path in sbi_files]

        for source, target in zip(sbi_files, targets, strict=True):
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
            except OSError as exc:
                # Losing a subchannel file must not fail the CHD conversion.
                log.warning("Could not preserve %s: %s", source, exc)

    def _abort_after_internal_error(self) -> None:
        """Best-effort recovery after an unexpected exception in a slot."""
        try:
            self.kill_timer.stop()
            self._disconnect_process_signals()

            worker = self.extract_worker
            if worker is not None and worker.isRunning():
                worker.cancel()
                worker.wait(WORKER_SHUTDOWN_WAIT_MS)
            self.extract_worker = None

            if self.process.state() != QProcess.NotRunning:
                self.process.kill()
                self.process.waitForFinished(PROCESS_KILL_TIMEOUT_MS)

            self._cleanup_all_partial_outputs()
            self._cleanup_temp_dir()
            self.current_job = None
            self._job_finalized = True
            self.is_cancelled = True
            self._batch_active = False
            self.set_ui_enabled(True)
            self.status_label.setText("Status: Stopped after an internal error")
            QMessageBox.critical(
                self,
                "Unexpected Error",
                "An unexpected error stopped the batch.\n"
                "See the log output for details.",
            )
        except Exception:
            log.exception("Failed to recover from internal error")

    # ------------------------------------------------------------------
    # Shutdown
    # ------------------------------------------------------------------
    def closeEvent(self, event) -> None:
        self.kill_timer.stop()
        previous_cancel_state = self.is_cancelled
        self.is_cancelled = True

        worker = self.extract_worker
        if worker is not None and worker.isRunning():
            worker.cancel()
            if not worker.wait(WORKER_SHUTDOWN_WAIT_MS):
                # Never let a running QThread be destroyed with the window.
                self.is_cancelled = previous_cancel_state
                QMessageBox.warning(
                    self,
                    "Still Extracting",
                    "An archive extraction is still finishing.\n"
                    "Please wait a moment and close the window again.",
                )
                event.ignore()
                return
        if worker is not None:
            self.extract_worker = None
            worker.deleteLater()

        self._disconnect_process_signals()
        if self.process.state() != QProcess.NotRunning:
            self.process.terminate()
            if not self.process.waitForFinished(PROCESS_KILL_TIMEOUT_MS):
                self.process.kill()
                self.process.waitForFinished(PROCESS_KILL_TIMEOUT_MS)

        self._cleanup_all_partial_outputs()
        self._cleanup_temp_dir()

        try:
            save_settings(self._current_settings())
        except SettingsError as exc:
            log.warning("Could not save settings: %s", exc)

        super().closeEvent(event)
