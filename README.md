# chdGUI

A lightweight Qt6 desktop frontend for MAME's `chdman` utility that batch-converts disc images and `.zip` archives into compressed `.chd` files.

![chdGUI main window](img/chdGUI.jpg)

## Features

- **Broad Disc & Archive Support:** Accepts `.cue`, `.gdi`, `.toc`, `.iso`, and `.zip` inputs via individual file selection or whole-folder scanning, automatically avoiding duplicate queue entries.
- **Configurable `chdman` Modes:** Supports `createcd`, `createdvd`, and `createhd` commands with adjustable CPU thread allocation (`-np`, defaulting to available logical cores).
- **Multi-Disc Grouping & `.m3u` Playlists:** Automatically detects `Disc N` / `Disk N` naming patterns, sorts multi-disc titles numerically (e.g., `Disc 2` before `Disc 10`), places converted `.chd` files into a `<Game Name>/` subdirectory, and generates a ready-to-use `<Game Name>.m3u` playlist in the output root.
- **RAM-Aware `.zip` Extraction:**
  - Reads uncompressed archive size upfront and checks available memory (`/proc/meminfo` / `sysconf`) and `/tmp` free space before extracting.
  - Extracts in RAM-backed `/tmp` when sufficient headroom exists (at least 1 GiB RAM and 256 MiB `/tmp` buffer), falling back to a temporary directory in `$PWD` for large images.
  - Validates archive paths against directory traversal (Zip-Slip) and prioritizes `.cue`, `.gdi`, and `.toc` descriptors over `.iso` tracks.
  - Automatically deletes temporary extracted files after each conversion, failure, cancellation, or application exit.
- **PAL PS1 LibCrypt (`.sbi`) Preservation:** Detects `.sbi` subchannel files inside `.zip` archives and copies them alongside the resulting `.chd` so LibCrypt-protected titles work out of the box in emulators.
- **Non-Blocking Execution & Fault-Tolerant Batching:**
  - Runs extraction on a background `QThread` and `chdman` via `QProcess`, keeping the UI responsive with real-time per-file and overall batch progress bars.
  - Supports graceful cancellation (`SIGTERM` with an asynchronous 2-second `SIGKILL` fallback) and removes incomplete `.chd` outputs on cancel or crash.
  - Continues processing remaining queued items if an individual conversion fails, summarizing errors once the batch finishes.
- **XDG Config Persistence:** Remembers the last-used output directory in `$XDG_CONFIG_HOME/chdgui/settings.json` (falling back to `~/.config/chdgui/settings.json`).

## Libraries & Dependencies

### System Requirements
- **`chdman`** (provided by `mame-tools` or `mame` on most Linux distributions) available in `PATH`
- **Python 3.10+**

### Python Packages
- **`PySide6`** (`QtWidgets`, `QtCore`): GUI layout, signal/slot state management, `QProcess` execution, `QThread` archive extraction, and `QTimer` process supervision.
- **Python Standard Library:** `zipfile`, `tempfile`, `shutil`, `threading`, `pathlib`, `re`, `json`, `os`, and `sys` (no external archive utilities required).

## Usage

```bash
pip install PySide6
python chdgui.py
```