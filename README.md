# chdGUI

A lightweight Qt6 desktop frontend for MAME's `chdman` utility that batch-converts disc images and `.zip` archives into compressed `.chd` files.

![chdGUI main window](img/chdGUI.jpg)

## Features

- **Broad Disc & Archive Support:** Accepts `.cue`, `.gdi`, `.toc`, `.iso`, and `.zip` inputs via individual file selection or whole-folder scanning, automatically avoiding duplicate queue entries.
- **Non-Destructive Outputs:** Existing `.chd` files are skipped by default and reported as "skipped" rather than "failed"; `chdman` is run without `-f`, so it cannot replace them. Enable **Overwrite existing .chd** to opt in; only then is `-f` passed.
- **Configurable `chdman` Modes:** Supports `createcd`, `createdvd`, and `createhd` commands with adjustable CPU thread allocation (`-np`, defaulting to 4 or the number of logical cores) and an optional address-space cap for the `chdman` child process.
- **Multi-Disc Grouping & `.m3u` Playlists:** Automatically detects `Disc N` / `Disk N` naming patterns, sorts multi-disc titles numerically (e.g., `Disc 2` before `Disc 10`), places converted `.chd` files into a `<Game Name>/` subdirectory, and generates a ready-to-use `<Game Name>.m3u` playlist in the output root.
- **Disk-Only Archive Extraction:** `.zip` archives are extracted to a scratch directory **on the output filesystem**; extraction never targets tmpfs/RAM. Free space and a safety cap are checked before any bytes are written. Zip-Slip paths are rejected and an extracted size that disagrees with the central directory aborts the job.
- **PAL PS1 LibCrypt (`.sbi`) Preservation:** Detects `.sbi` subchannel files inside `.zip` archives and copies them alongside the resulting `.chd` so LibCrypt-protected titles work out of the box in emulators.
- **Non-Blocking Execution & Fault-Tolerant Batching:**
  - Runs extraction on a background `QThread` and `chdman` via `QProcess`, keeping the UI responsive with real-time per-file and overall batch progress bars.
  - Every `QThread` is cancelled, waited for, and deleted; the window refuses to close while an extraction is still unwinding, so a running thread can never be destroyed with its parent.
  - `QProcess.errorOccurred` is handled, so a missing or unexecutable `chdman` fails the job instead of leaving the batch stuck with a disabled UI.
  - Supports graceful cancellation (`SIGTERM` with an asynchronous 2-second `SIGKILL` fallback) and removes incomplete `.chd` outputs on cancel or crash.
  - Continues processing remaining queued items if an individual conversion fails, summarizing errors once the batch finishes.
- **XDG Config Persistence:** Remembers the last-used output directory and encoding settings in `$XDG_CONFIG_HOME/chdgui/settings.json` (falling back to `~/.config/chdgui/settings.json`). Settings are validated field-by-field and written atomically.

## Libraries & Dependencies

### System Requirements
- **`chdman`** (provided by `mame-tools` or `mame` on most Linux distributions) available in `PATH`
- **Python 3.10+**
- **`prlimit`** from util-linux (optional, strongly recommended): PySide6 does not expose `QProcess.setChildProcessModifier`, so chdGUI uses `prlimit` to enforce the per-process memory cap.

### Python Packages
- **`PySide6`** (`QtWidgets`, `QtCore`): GUI layout, signal/slot state management, `QProcess` execution, `QThread` archive extraction, and `QTimer` process supervision.
- **Python Standard Library** only for all non-GUI logic (`zipfile`, `tempfile`, `shutil`, `threading`, `pathlib`, `re`, `json`, `os`, `sys`, `resource`).

## Installation & Usage

```bash
pip install PySide6
python -m chdgui
```

or install the package and use the console script:

```bash
pip install .
chdgui
```

## Memory behaviour

The previous implementation extracted archives into `/tmp` whenever it was tmpfs, which is RAM-backed on most distributions. Combined with chdman's per-thread LZMA encoder state, a 4-thread job could consume tens of gigabytes of RAM. That path has been removed:

1. Scratch data always goes to the output filesystem.
2. `MemAvailable` is no longer used to justify a RAM-backed extraction; disk free space is checked with a 512 MiB headroom.
3. `chdman` is started under an address-space limit. The default ("auto") is derived from the codec and thread count (e.g. ~6 GiB per LZMA thread for DVD images) and clamped to 90% of available RAM. The UI's **Mem limit** field overrides it.

If a large conversion is rejected by the cap, raise the **Mem limit** value or reduce **CPU Cores**; LZMA encoder memory scales roughly linearly with threads.

## Project layout

```text
chdgui/
  __main__.py        # python -m chdgui
  app.py             # QApplication bootstrap + logging
  chdman.py          # argv construction, codec/command resolution, stdout parsing
  constants.py       # shared sizes, extensions, patterns
  errors.py          # typed, user-reportable exceptions
  extraction.py      # disk-only ZIP extraction + stale-scratch cleanup (no Qt)
  planning.py        # Job/ConversionPlan, disc grouping, .m3u generation (no Qt)
  settings.py        # validated, atomic XDG settings (no Qt)
  system.py          # RAM/disk probing, memory estimate, prlimit helper
  workers.py         # QThread wrapper around extraction
  ui/main_window.py  # Qt window and batch state machine
tests/               # pytest suite for the non-GUI modules
```

The non-GUI modules do not import PySide6, so they can be tested headlessly.

## Tests and static checks

```bash
python -m pytest
.venv/bin/python -m mypy chdgui
uvx ruff check chdgui tests
```

## Security

See [SECURITY.md](SECURITY.md). Do not commit private keys; `*.pem`, `*.key`, `id_*`, and `githubssh` are ignored.
