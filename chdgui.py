import json
import os
import re
import shutil
import sys
from pathlib import Path
from PySide6.QtCore import QProcess, Qt, QTimer, Slot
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


class ChdGui(QMainWindow):
    VALID_EXTENSIONS = (".iso", ".cue", ".toc", ".gdi")

    def __init__(self):
        super().__init__()
        self.setWindowTitle("chdGUI")
        self.resize(600, 500)

        self.central_widget = QWidget()
        self.setCentralWidget(self.central_widget)
        self.main_layout = QVBoxLayout(self.central_widget)

        self.conversion_queue = []
        self.current_job = None
        self.total_jobs = 0
        self.completed_jobs = 0
        self.failed_jobs = []
        self.is_cancelled = False

        self.setup_ui()

    def setup_ui(self):
        # --- Settings Group ---
        self.settings_group = QGroupBox("Settings")
        settings_layout = QHBoxLayout()

        self.compression_label = QLabel("Command:")
        self.compression_combo = QComboBox()
        self.compression_combo.addItems(["createcd", "createdvd", "createhd"])

        self.cpu_label = QLabel("CPU Cores:")
        self.cpu_spinbox = QSpinBox()
        self.cpu_spinbox.setMinimum(1)
        max_cpus = os.cpu_count() or 1
        self.cpu_spinbox.setMaximum(max_cpus)
        self.cpu_spinbox.setValue(max_cpus)

        settings_layout.addWidget(self.compression_label)
        settings_layout.addWidget(self.compression_combo)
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
            except Exception as e:
                print(f"Failed to load settings: {e}")

    def save_settings(self):
        settings_path = self.get_settings_path()
        settings = {"output_directory": self.output_edit.text()}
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

    def closeEvent(self, event):
        self.kill_timer.stop()
        if self.process.state() != QProcess.NotRunning:
            self.is_cancelled = True
            try:
                self.process.finished.disconnect(self.process_finished)
            except (RuntimeError, TypeError):
                pass
            self.process.terminate()
            if not self.process.waitForFinished(1000):
                self.process.kill()
                self.process.waitForFinished(1000)
            self.cleanup_partial_output()

        self.save_settings()
        super().closeEvent(event)

    @Slot()
    def add_input_files(self):
        ext_filter = " ".join(f"*{ext}" for ext in self.VALID_EXTENSIONS)
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Select Disc Images",
            "",
            f"Disc Images ({ext_filter});;All Files (*)",
        )
        for f in files:
            if not self.input_list.findItems(f, Qt.MatchExactly):
                self.input_list.addItem(f)

    @Slot()
    def add_input_folder(self):
        directory = QFileDialog.getExistingDirectory(self, "Select Folder with Disc Images")
        if directory:
            folder_path = Path(directory)
            for f in sorted(folder_path.iterdir()):
                if f.is_file() and f.suffix.lower() in self.VALID_EXTENSIONS:
                    file_path = str(f)
                    if not self.input_list.findItems(file_path, Qt.MatchExactly):
                        self.input_list.addItem(file_path)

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

        disk_pattern = re.compile(r"(?i)\s*\(?(?:disk|disc)\s*(\d+)\)?")
        multi_groups = {}
        single_files = []

        for f in input_files:
            match = disk_pattern.search(f.stem)
            if match:
                disc_num = int(match.group(1))
                base_name = disk_pattern.sub("", f.stem).strip()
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
        self.is_cancelled = False

        self.batch_progress.setValue(0)
        self.current_progress.setValue(0)
        self.set_ui_enabled(False)

        self.run_next_job()

    def run_next_job(self):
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

        self.status_label.setText(f"Status: Converting {in_file.name}...")
        self.current_progress.setValue(0)

        processed = self.completed_jobs + len(self.failed_jobs)
        batch_percent = int((processed / self.total_jobs) * 100) if self.total_jobs else 0
        self.batch_progress.setValue(batch_percent)

        command = self.compression_combo.currentText()
        cpu_cores = str(self.cpu_spinbox.value())

        args = [
            command,
            "-f",
            "-np",
            cpu_cores,
            "-i",
            str(in_file),
            "-o",
            str(out_file),
        ]

        self.process.start("chdman", args)

    @Slot()
    def cancel_conversion(self):
        self.is_cancelled = True
        self.cancel_btn.setEnabled(False)
        if self.process.state() != QProcess.NotRunning:
            self.status_label.setText("Status: Cancelling...")
            self.process.terminate()
            self.kill_timer.start(2000)
        else:
            self.status_label.setText("Status: Cancelled")
            self.set_ui_enabled(True)

    @Slot()
    def force_kill_if_running(self):
        if self.process.state() != QProcess.NotRunning:
            self.process.kill()

    @Slot()
    def handle_stdout(self):
        data = self.process.readAllStandardOutput().data().decode("utf-8", errors="replace")
        matches = re.findall(r"(\d+(?:\.\d+)?)%", data)
        if matches:
            try:
                percent = float(matches[-1])
                self.current_progress.setValue(int(percent))
            except ValueError:
                pass

    @Slot(int, QProcess.ExitStatus)
    def process_finished(self, exitCode, exitStatus):
        self.kill_timer.stop()

        if self.is_cancelled:
            self.cleanup_partial_output()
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
            self.completed_jobs += 1
            self.current_progress.setValue(100)

        self.run_next_job()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = ChdGui()
    window.show()
    sys.exit(app.exec())
