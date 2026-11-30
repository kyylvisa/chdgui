import json
import os
import re
import shutil
import sys
import tempfile
import threading
import zipfile
from pathlib import Path
from PySide6.QtCore import QLoggingCategory, QProcess, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QApplication,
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


def get_available_ram_bytes() -> int:
    """Return available system memory in bytes, or 0 if unavailable."""
    meminfo = Path("/proc/meminfo")
    if meminfo.exists():
        try:
            with open(meminfo, "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("MemAvailable:"):
                        return int(line.split()[1]) * 1024
        except (OSError, ValueError, IndexError):
            pass

    if hasattr(os, "sysconf"):
        try:
            pages = os.sysconf("SC_AVPHYS_PAGES")
            page_size = os.sysconf("SC_PAGE_SIZE")
            if pages > 0 and page_size > 0:
                return pages * page_size
        except (ValueError, OSError):
            pass

    return 0


class ZipExtractWorker(QThread):
    DESCRIPTOR_PRIORITY = (".cue", ".gdi", ".toc")
    FALLBACK_IMAGE_EXTS = (".iso",)
    # Keep multi-GB DVDs off tmpfs so chdman + tmpfs cannot trigger systemd-oomd
    MAX_TMPFS_ARCHIVE_BYTES = int(1.2 * 1024 * 1024 * 1024)  # 1.2 GiB cap for /tmp
    RAM_HEADROOM_BYTES = 6 * 1024 * 1024 * 1024              # 6 GiB free RAM buffer
    TMP_HEADROOM_BYTES = 1 * 1024 * 1024 * 1024              # 1 GiB free /tmp buffer
    CHUNK_SIZE = 1024 * 1024                                 # 1 MiB copy chunks

    progress = Signal(int)
    status_note = Signal(str)
    finished_extract = Signal(str, str)  # (descriptor_path, temp_dir)
    failed_extract = Signal(str)
    cancelled_extract = Signal()

    def __init__(self, zip_path: Path, fallback_dir: Path, parent=None):
        super().__init__(parent)
        self.zip_path = zip_path
        self.fallback_dir = fallback_dir
        self._cancel_event = threading.Event()

    def cancel(self):
        self._cancel_event.set()

    @staticmethod
    def _is_tmpfs(path: Path) -> bool:
        """Return True if the filesystem containing path is tmpfs (per /proc/mounts)."""
        try:
            with open("/proc/mounts", "r", encoding="utf-8") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) >= 3 and parts[1] == str(path):
                        return parts[2] == "tmpfs"
        except OSError:
            pass
        return False

    def _choose_extract_root(self, required_bytes: int) -> tuple[Path, str]:
        # A central directory that reports less than the zip's own on-disk size
        # is untrustworthy (malformed/streamed zip); never route such an archive
        # to tmpfs — fall through to disk-based extraction instead.
        try:
            zip_size = self.zip_path.stat().st_size
        except OSError:
            zip_size = 0
        sizes_trustworthy = zip_size == 0 or required_bytes >= zip_size

        if sizes_trustworthy and required_bytes <= self.MAX_TMPFS_ARCHIVE_BYTES:
            avail_ram = get_available_ram_bytes()
            tmp_root = Path(tempfile.gettempdir())
            try:
                tmp_free = shutil.disk_usage(tmp_root).free
            except OSError:
                tmp_free = 0

            ram_ok = avail_ram >= (required_bytes + self.RAM_HEADROOM_BYTES)
            tmp_ok = tmp_free >= (required_bytes + self.TMP_HEADROOM_BYTES)
            if ram_ok and tmp_ok:
                label = "RAM (/tmp)" if self._is_tmpfs(tmp_root) else "/tmp"
                return tmp_root, label

        pwd = Path.cwd()
        try:
            if shutil.disk_usage(pwd).free >= required_bytes + (512 * 1024 * 1024):
                return pwd, "$PWD"
        except OSError:
            pass

        return self.fallback_dir, "output drive"

    def run(self):
        temp_dir = None
        try:
            with zipfile.ZipFile(self.zip_path, "r") as zf:
                members = [m for m in zf.infolist() if not m.is_dir()]
                if not members:
                    self.failed_extract.emit(f"Archive is empty: {self.zip_path.name}")
                    return

                total_bytes = sum(m.file_size for m in members)

                extract_root, location_label = self._choose_extract_root(total_bytes)

                free_bytes = shutil.disk_usage(extract_root).free
                if free_bytes < total_bytes:
                    self.failed_extract.emit(
                        f"Insufficient disk space in {location_label} for {self.zip_path.name}"
                    )
                    return

                temp_dir = Path(
                    tempfile.mkdtemp(prefix=".chdgui_tmp_", dir=extract_root)
                )
                temp_dir_resolved = temp_dir.resolve()
                self.status_note.emit(
                    f"Status: Extracting {self.zip_path.name} via {location_label}..."
                )

                extracted_bytes = 0
                extracted_files = []
                last_pct = -1

                for member in members:
                    if self._cancel_event.is_set():
                        shutil.rmtree(temp_dir, ignore_errors=True)
                        self.cancelled_extract.emit()
                        return

                    dest_path = (temp_dir / member.filename).resolve()
                    if not dest_path.is_relative_to(temp_dir_resolved):
                        raise ValueError(f"Unsafe path in archive: {member.filename}")

                    dest_path.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(member, "r") as src, open(dest_path, "wb") as dst:
                        while True:
                            if self._cancel_event.is_set():
                                break
                            chunk = src.read(self.CHUNK_SIZE)
                            if not chunk:
                                break
                            dst.write(chunk)
                            extracted_bytes += len(chunk)
                            if total_bytes > 0:
                                pct = min(int((extracted_bytes / total_bytes) * 100), 100)
                                if pct != last_pct:
                                    last_pct = pct
                                    self.progress.emit(pct)

                    if self._cancel_event.is_set():
                        shutil.rmtree(temp_dir, ignore_errors=True)
                        self.cancelled_extract.emit()
                        return

                    extracted_files.append(dest_path)

                descriptor = None
                for ext in self.DESCRIPTOR_PRIORITY + self.FALLBACK_IMAGE_EXTS:
                    matches = [p for p in extracted_files if p.suffix.lower() == ext]
                    if matches:
                        descriptor = sorted(matches)[0]
                        break

                if descriptor is None:
                    shutil.rmtree(temp_dir, ignore_errors=True)
                    self.failed_extract.emit(
                        f"No .cue, .gdi, .toc, or .iso found inside {self.zip_path.name}"
                    )
                    return

                self.finished_extract.emit(str(descriptor), str(temp_dir))

        except Exception as e:
            if temp_dir is not None:
                shutil.rmtree(temp_dir, ignore_errors=True)
            self.failed_extract.emit(f"{self.zip_path.name} ({e})")


class ChdGui(QMainWindow):
    DISC_EXTENSIONS = (".iso", ".cue", ".toc", ".gdi")
    VALID_EXTENSIONS = DISC_EXTENSIONS + (".zip",)
    MAX_CD_ISO_BYTES = 700 * 1024 * 1024  # 700 MiB ceiling for Mode 1 CD ISOs
    # createcd uses CD-specific codec names; map the shared UI choices onto them.
    CD_CODEC_MAP = {
        "zstd": "cdzl",   # CD Zstd+LZMA interleaved
        "lzma": "cdlz",   # CD LZMA
        "flac": "cdfl",   # CD FLAC
        "none": "none",
    }

    def __init__(self):
        super().__init__()
        self.setWindowTitle("chdGUI")
        self.resize(600, 500)

        self.central_widget = QWidget()
        self.setCentralWidget(self.central_widget)
        self.main_layout = QVBoxLayout(self.central_widget)

        self.conversion_queue = []
        self.current_job = None
        self.current_temp_dir = None
        self.extract_worker = None
        self.total_jobs = 0
        self.completed_jobs = 0
        self.failed_jobs = []
        self.is_cancelled = False
        self._started_outputs = set()

        self._stdout_buffer = ""

        self.setup_ui()
        self.purge_stale_temp_dirs()

    def setup_ui(self):
        # --- Settings Group ---
        self.settings_group = QGroupBox("Settings")
        settings_layout = QHBoxLayout()

        self.compression_label = QLabel("Command:")
        self.compression_combo = QComboBox()
        self.compression_combo.addItems(["auto", "createcd", "createdvd", "createhd"])

        self.codec_label = QLabel("Codec:")
        self.codec_combo = QComboBox()
        self.codec_combo.addItems(["zstd", "lzma", "flac", "none", "huff"])

        self.cpu_label = QLabel("CPU Cores:")
        self.cpu_spinbox = QSpinBox()
        self.cpu_spinbox.setMinimum(1)
        max_cpus = os.cpu_count() or 1
        self.cpu_spinbox.setMaximum(max_cpus)
        self.cpu_spinbox.setValue(min(4, max_cpus))

        settings_layout.addWidget(self.compression_label)
        settings_layout.addWidget(self.compression_combo)
        settings_layout.addSpacing(20)
        settings_layout.addWidget(self.codec_label)
        settings_layout.addWidget(self.codec_combo)
        settings_layout.addSpacing(20)
        settings_layout.addWidget(self.cpu_label)
        settings_layout.addWidget(self.cpu_spinbox)
        settings_layout.addStretch()
        self.settings_group.setLayout(settings_layout)
        self.main_layout.addWidget(self.settings_group)

        # --- File Selection Group ---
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

        # --- Execution Controls ---
        controls_layout = QHBoxLayout()
        self.convert_btn = QPushButton("Convert")
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setEnabled(False)

        self.convert_btn.clicked.connect(self.start_conversion)
        self.cancel_btn.clicked.connect(self.cancel_conversion)

        controls_layout.addWidget(self.convert_btn)
        controls_layout.addWidget(self.cancel_btn)
        self.main_layout.addLayout(controls_layout)

        # --- Feedback System ---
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

        # Process & kill-timer management
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.MergedChannels)
        self.process.readyReadStandardOutput.connect(self.handle_stdout)
        self.process.finished.connect(self.process_finished)

        self.kill_timer = QTimer(self)
        self.kill_timer.setSingleShot(True)
        self.kill_timer.timeout.connect(self.force_kill_if_running)

        self.load_settings()

    def purge_stale_temp_dirs(self):
        """Clean up orphaned .chdgui_tmp_* folders if a previous run was SIGKILLed."""
        roots = {Path(tempfile.gettempdir()), Path.cwd()}
        if self.output_edit.text():
            roots.add(Path(self.output_edit.text()))
        for root in roots:
            if root.is_dir():
                for item in root.glob(".chdgui_tmp_*"):
                    if item.is_dir():
                        shutil.rmtree(item, ignore_errors=True)

    def get_settings_path(self):
        xdg_config = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
        config_dir = Path(xdg_config) / "chdgui"
        config_dir.mkdir(parents=True, exist_ok=True)
        return config_dir / "settings.json"

    def load_settings(self):
        settings_path = self.get_settings_path()
        if settings_path.exists():
            try:
                with open(settings_path, "r", encoding="utf-8") as f:
                    settings = json.load(f)
                    if "output_directory" in settings:
                        self.output_edit.setText(settings["output_directory"])
                    if "command" in settings:
                        idx = self.compression_combo.findText(settings["command"])
                        if idx >= 0:
                            self.compression_combo.setCurrentIndex(idx)
                    if "codec" in settings:
                        idx = self.codec_combo.findText(settings["codec"])
                        if idx >= 0:
                            self.codec_combo.setCurrentIndex(idx)
                    if "cpu_cores" in settings:
                        self.cpu_spinbox.setValue(
                            min(int(settings["cpu_cores"]), self.cpu_spinbox.maximum())
                        )
            except Exception as e:
                print(f"Failed to load settings: {e}")

    def save_settings(self):
        settings_path = self.get_settings_path()
        settings = {
            "output_directory": self.output_edit.text(),
            "command": self.compression_combo.currentText(),
            "codec": self.codec_combo.currentText(),
            "cpu_cores": self.cpu_spinbox.value(),
        }
        try:
            with open(settings_path, "w", encoding="utf-8") as f:
                json.dump(settings, f, indent=4)
        except Exception as e:
            print(f"Failed to save settings: {e}")

    def cleanup_partial_output(self):
        if self.current_job:
            _, out_file = self.current_job
            try:
                out_file.unlink(missing_ok=True)
            except OSError as e:
                print(f"Failed to remove partial file {out_file}: {e}")

    def cleanup_all_partial_outputs(self):
        """Remove every output file that was started but never completed."""
        for out_file in self._started_outputs:
            try:
                out_file.unlink(missing_ok=True)
            except OSError as e:
                print(f"Failed to remove partial file {out_file}: {e}")
        self._started_outputs.clear()

    def cleanup_temp_dir(self):
        if self.current_temp_dir:
            shutil.rmtree(self.current_temp_dir, ignore_errors=True)
            self.current_temp_dir = None

    def preserve_sbi_files(self, out_chd: Path):
        if not self.current_temp_dir:
            return
        sbi_files = list(Path(self.current_temp_dir).rglob("*.sbi"))
        if len(sbi_files) == 1:
            shutil.copy2(sbi_files[0], out_chd.with_suffix(".sbi"))
        else:
            for sbi in sbi_files:
                shutil.copy2(sbi, out_chd.parent / sbi.name)

    def closeEvent(self, event):
        self.kill_timer.stop()
        self.is_cancelled = True

        if self.extract_worker and self.extract_worker.isRunning():
            self.extract_worker.cancel()
            self.extract_worker.wait(2000)

        if self.process.state() != QProcess.NotRunning:
            try:
                self.process.finished.disconnect(self.process_finished)
            except (RuntimeError, TypeError):
                pass
            self.process.terminate()
            if not self.process.waitForFinished(1000):
                self.process.kill()
                self.process.waitForFinished(1000)

        self.cleanup_all_partial_outputs()
        self.cleanup_temp_dir()
        self.save_settings()
        super().closeEvent(event)

    def _existing_items_set(self) -> set[str]:
        return {self.input_list.item(i).text() for i in range(self.input_list.count())}

    @Slot()
    def add_input_files(self):
        ext_filter = " ".join(f"*{ext}" for ext in self.VALID_EXTENSIONS)
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Select Disc Images or Archives",
            "",
            f"Supported Files ({ext_filter});;All Files (*)",
        )
        existing = self._existing_items_set()
        for f in files:
            if f not in existing:
                self.input_list.addItem(f)
                existing.add(f)

    @Slot()
    def add_input_folder(self):
        directory = QFileDialog.getExistingDirectory(self, "Select Folder with Disc Images")
        if directory:
            existing = self._existing_items_set()
            folder_path = Path(directory)
            for f in sorted(folder_path.iterdir()):
                if f.is_file() and f.suffix.lower() in self.VALID_EXTENSIONS:
                    file_path = str(f)
                    if file_path not in existing:
                        self.input_list.addItem(file_path)
                        existing.add(file_path)

    @Slot()
    def clear_input_files(self):
        self.input_list.clear()

    @Slot()
    def browse_output_dir(self):
        directory = QFileDialog.getExistingDirectory(self, "Select Output Directory")
        if directory:
            self.output_edit.setText(directory)

    def set_ui_enabled(self, enabled):
        self.settings_group.setEnabled(enabled)
        self.file_group.setEnabled(enabled)
        self.convert_btn.setEnabled(enabled)
        self.cancel_btn.setEnabled(not enabled)

    @staticmethod
    def _iso_has_udf(iso_path: Path) -> bool:
        """Check ISO Volume Recognition Sequence (starting at sector 16) for UDF descriptors."""
        try:
            with open(iso_path, "rb") as f:
                f.seek(0x8000)
                vrs = f.read(0x10000)
            for offset in range(0, len(vrs) - 5, 2048):
                if vrs[offset + 1 : offset + 6] in (b"NSR02", b"NSR03", b"BEA01"):
                    return True
            return False
        except OSError:
            return False

    def resolve_command(self, source_image: Path) -> str:
        selected = self.compression_combo.currentText()
        if selected != "auto":
            return selected

        if source_image.suffix.lower() == ".iso":
            try:
                if (
                    self._iso_has_udf(source_image)
                    or source_image.stat().st_size > self.MAX_CD_ISO_BYTES
                ):
                    return "createdvd"
            except OSError:
                pass

        return "createcd"

    def resolve_codec(self, command: str) -> str:
        selected = self.codec_combo.currentText()
        if command == "createcd":
            return self.CD_CODEC_MAP.get(selected, "cdzl")
        return selected  # createdvd / createhd take the names verbatim

    @Slot()
    def start_conversion(self):
        if self.input_list.count() == 0:
            QMessageBox.warning(self, "Error", "No input files selected.")
            return

        output_dir = self.output_edit.text()
        if not output_dir:
            QMessageBox.warning(self, "Error", "No output directory selected.")
            return

        if not shutil.which("chdman"):
            QMessageBox.critical(self, "Error", "chdman executable not found in system PATH.")
            return

        input_files = []
        for i in range(self.input_list.count()):
            file_path = self.input_list.item(i).text()
            if not file_path.lower().endswith(self.VALID_EXTENSIONS):
                QMessageBox.warning(self, "Error", f"Unsupported file type: {file_path}")
                return
            input_files.append(Path(file_path))

        out_dir_path = Path(output_dir)
        out_dir_path.mkdir(parents=True, exist_ok=True)

        if not os.access(out_dir_path, os.W_OK):
            QMessageBox.critical(
                self, "Error", f"Output directory is not writable: {output_dir}"
            )
            return

        # Strip "(Disc N)" and any trailing Redump disc subtitle tags for grouping
        disk_pattern = re.compile(
            r"(?i)\s*\((?:disk|disc)\s*(\d+)\).*$|\s*(?:disk|disc)\s*(\d+).*$"
        )
        multi_groups = {}
        single_files = []

        for f in input_files:
            match = disk_pattern.search(f.stem)
            if match:
                disc_num = int(match.group(1) or match.group(2))
                base_name = f.stem[: match.start()].strip(" -_")
                multi_groups.setdefault(base_name, []).append((disc_num, f))
            else:
                single_files.append(f)

        self.conversion_queue = []

        for base_name, entries in multi_groups.items():
            entries.sort(key=lambda item: (item[0], item[1].name.lower()))
            if len(entries) > 1:
                subfolder = out_dir_path / base_name
                subfolder.mkdir(parents=True, exist_ok=True)

                m3u_path = out_dir_path / f"{base_name}.m3u"
                m3u_lines = []

                for _, f in entries:
                    out_chd = subfolder / f"{f.stem}.chd"
                    self.conversion_queue.append((f, out_chd))
                    m3u_lines.append(f"{base_name}/{out_chd.name}")

                with open(m3u_path, "w", encoding="utf-8") as m3u_file:
                    m3u_file.write("\n".join(m3u_lines) + "\n")
            else:
                _, f = entries[0]
                single_files.append(f)

        for f in single_files:
            out_chd = out_dir_path / f"{f.stem}.chd"
            self.conversion_queue.append((f, out_chd))

        self.total_jobs = len(self.conversion_queue)
        self.completed_jobs = 0
        self.failed_jobs = []
        self.current_job = None
        self.current_temp_dir = None
        self.is_cancelled = False

        self.batch_progress.setValue(0)
        self.current_progress.setValue(0)
        self.set_ui_enabled(False)

        self.run_next_job()

    def run_next_job(self):
        self.cleanup_temp_dir()

        if self.is_cancelled:
            self.current_job = None
            self.status_label.setText("Status: Cancelled")
            self.set_ui_enabled(True)
            return

        if not self.conversion_queue:
            self.current_job = None
            self.batch_progress.setValue(100)
            self.set_ui_enabled(True)

            if not self.failed_jobs:
                self.status_label.setText(
                    f"Status: Success! Converted {self.completed_jobs} file(s)."
                )
            elif self.completed_jobs == 0:
                self.status_label.setText(
                    f"Status: Failed ({len(self.failed_jobs)} file(s) failed)."
                )
                QMessageBox.warning(
                    self,
                    "Conversion Failed",
                    "All conversions failed:\n\n" + "\n".join(self.failed_jobs),
                )
            else:
                self.status_label.setText(
                    f"Status: Completed with errors "
                    f"({self.completed_jobs} succeeded, {len(self.failed_jobs)} failed)."
                )
                QMessageBox.warning(
                    self,
                    "Completed with Errors",
                    "The following files failed to convert:\n\n"
                    + "\n".join(self.failed_jobs),
                )
            return

        self.current_job = self.conversion_queue.pop(0)
        in_file, out_file = self.current_job

        self.current_progress.setValue(0)
        processed = self.completed_jobs + len(self.failed_jobs)
        batch_percent = int((processed / self.total_jobs) * 100) if self.total_jobs else 0
        self.batch_progress.setValue(batch_percent)

        if in_file.suffix.lower() == ".zip":
            self.extract_worker = ZipExtractWorker(in_file, out_file.parent, self)
            self.extract_worker.progress.connect(self.current_progress.setValue)
            self.extract_worker.status_note.connect(self.status_label.setText)
            self.extract_worker.status_note.connect(lambda msg: print(msg, flush=True))
            self.extract_worker.finished_extract.connect(self.on_extract_finished)
            self.extract_worker.failed_extract.connect(self.on_extract_failed)
            self.extract_worker.cancelled_extract.connect(self.on_extract_cancelled)
            self.extract_worker.start()
        else:
            self.start_chdman(in_file, out_file)

    def start_chdman(self, source_image: Path, out_file: Path):
        display_name = self.current_job[0].name if self.current_job else source_image.name
        command = self.resolve_command(source_image)
        codec = self.resolve_codec(command)
        self.status_label.setText(f"Status: Converting {display_name} ({command})...")
        self.current_progress.setValue(0)
        self._stdout_buffer = ""
        self._started_outputs.add(out_file)

        cpu_cores = str(self.cpu_spinbox.value())

        args = [
            command,
            "-f",
            "-np",
            cpu_cores,
            "-c",
            codec,
            "-i",
            str(source_image),
            "-o",
            str(out_file),
        ]

        self.process.start("chdman", args)

    @Slot(str, str)
    def on_extract_finished(self, descriptor_path: str, temp_dir: str):
        self.extract_worker = None
        self.current_temp_dir = Path(temp_dir)

        if self.is_cancelled or not self.current_job:
            self.cleanup_temp_dir()
            self.current_job = None
            self.status_label.setText("Status: Cancelled")
            self.set_ui_enabled(True)
            return

        _, out_file = self.current_job
        self.start_chdman(Path(descriptor_path), out_file)

    @Slot(str)
    def on_extract_failed(self, error_msg: str):
        self.extract_worker = None
        self.failed_jobs.append(error_msg)
        self.status_label.setText(f"Status: Extraction failed ({error_msg}), skipping...")
        self.run_next_job()

    @Slot()
    def on_extract_cancelled(self):
        self.extract_worker = None
        self.cleanup_temp_dir()
        self.current_job = None
        self.status_label.setText("Status: Cancelled")
        self.set_ui_enabled(True)

    @Slot()
    def cancel_conversion(self):
        self.is_cancelled = True
        self.cancel_btn.setEnabled(False)

        if self.extract_worker and self.extract_worker.isRunning():
            self.status_label.setText("Status: Cancelling extraction...")
            self.extract_worker.cancel()
        elif self.process.state() != QProcess.NotRunning:
            self.status_label.setText("Status: Cancelling...")
            self.process.terminate()
            self.kill_timer.start(2000)
        else:
            self.cleanup_temp_dir()
            self.status_label.setText("Status: Cancelled")
            self.set_ui_enabled(True)

        # Remove partial outputs from this and any earlier jobs in the batch.
        self.cleanup_all_partial_outputs()

    @Slot()
    def force_kill_if_running(self):
        if self.process.state() != QProcess.NotRunning:
            self.process.kill()

    @Slot()
    def handle_stdout(self):
        chunk = self.process.readAllStandardOutput().data().decode("utf-8", errors="replace")
        self._stdout_buffer += chunk

        # Split on carriage returns/newlines; keep any trailing partial line for the next read
        lines = re.split(r"[\r\n]+", self._stdout_buffer)
        self._stdout_buffer = lines.pop()

        for line in lines:
            if not line.strip():
                continue

            # Drive the GUI progress bar from chdman's "N% complete" lines.
            match = re.search(r"(\d+(?:\.\d+)?)%\s*complete", line)
            if match:
                try:
                    self.current_progress.setValue(int(float(match.group(1))))
                except ValueError:
                    pass
                # Progress lines arrive every few percent; skip echoing them
                # so the terminal stays readable (the bar shows the progress).
                continue

            # Echo all other chdman output to the launching terminal.
            print(line, flush=True)

    @Slot(int, QProcess.ExitStatus)
    def process_finished(self, exitCode, exitStatus):
        self.kill_timer.stop()

        # The job is done (success, failure, or cancel); its output is no
        # longer a "partial" file that a later cancel should remove.
        if self.current_job:
            self._started_outputs.discard(self.current_job[1])

        if self.is_cancelled:
            self.cleanup_partial_output()
            self.cleanup_temp_dir()
            self.current_job = None
            self.status_label.setText("Status: Cancelled")
            self.set_ui_enabled(True)
            return

        if exitStatus == QProcess.CrashExit or exitCode != 0:
            failed_name = self.current_job[0].name if self.current_job else "Unknown"
            self.failed_jobs.append(failed_name)
            self.cleanup_partial_output()
            print(f"Error: chdman failed for {failed_name}")
            self.status_label.setText(f"Status: Failed {failed_name}, skipping...")
        else:
            if self.current_job:
                self.preserve_sbi_files(self.current_job[1])
            self.completed_jobs += 1
            self.current_progress.setValue(100)

        self.cleanup_temp_dir()
        self.run_next_job()


if __name__ == "__main__":
    QLoggingCategory.setFilterRules(
        "kf.kio.widgets.kdirmodel.warning=false\n"
        "kf.iconthemes.warning=false"
    )
    app = QApplication(sys.argv)
    window = ChdGui()
    window.show()
    sys.exit(app.exec())
