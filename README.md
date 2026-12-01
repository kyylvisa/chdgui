# chdGUI

A lightweight Qt6 desktop frontend for MAME's `chdman` utility. It batch-converts
disc images and `.zip` archives into compressed `.chd` files, with safe temporary
extraction, multi-disc playlist generation, and non-destructive output handling.

![chdGUI main window](img/chdGUI.png)

## Features

- **Broad Disc & Archive Support:** Accepts `.cue`, `.gdi`, `.toc`, `.iso`, and
  `.zip` inputs via individual file selection or whole-folder scanning, avoiding
  duplicate queue entries.
- **Non-Destructive Outputs (default):** Existing `.chd` files are skipped and
  reported as *skipped*, not failed. Extraction and chdman are not even started,
  and `-f` is never passed. Enable **Overwrite existing .chd** to opt in to
  replacement; only then does chdGUI pass `chdman -f`.
- **Configurable `chdman` Modes:** Supports `auto`, `createcd`, `createdvd`, and
  `createhd`, with selectable codecs (`zstd`, `lzma`, `flac`, `none`, `huff`),
  CPU thread allocation (`-np`), and an optional address-space cap for the
  chdman child process.
- **Multi-Disc Grouping & `.m3u` Playlists:** Detects `Disc N` / `Disk N` naming,
  sorts numerically (`Disc 2` before `Disc 10`), places `.chd` files in a
  `<Game Name>/` subdirectory, and writes a ready-to-use `<Game Name>.m3u` in the
  output root.
- **Disk-Only Archive Extraction:** `.zip` contents are extracted to a scratch
  directory **on the output filesystem**; chdGUI never selects tmpfs/RAM
  automatically. Free space plus a 512 MiB headroom is checked before writing;
  Zip-Slip paths, oversized archives, and size mismatches abort the job.
- **PAL PS1 LibCrypt (`.sbi`) Preservation:** `.sbi` subchannel files found in a
  `.zip` are copied next to the resulting `.chd`.
- **Responsive, Fault-Tolerant Batching:**
  - Extraction runs on a `QThread`; chdman runs via `QProcess`; progress bars
    report per-file and overall batch progress.
  - Threads are always cancelled, waited for, and deleted. The window refuses to
    close while extraction is still unwinding.
  - `QProcess.errorOccurred` and start timeouts are handled, so a missing or
    unexecutable chdman fails the current job instead of hanging the batch.
  - Cancellation sends `SIGTERM`, then escalates to `SIGKILL` after two seconds;
    incomplete `.chd` outputs are removed.
  - A failed item does not stop the batch; errors are summarized at the end.
- **XDG Settings:** Output directory, command, codec, CPU cores, memory limit,
  and the overwrite preference persist in
  `$XDG_CONFIG_HOME/chdgui/settings.json` (falling back to
  `~/.config/chdgui/settings.json`). Settings are validated field-by-field and
  written atomically.

## Requirements

### System

- **`chdman`** from MAME tools (`mame-tools` or `mame` on most distributions),
  available in `PATH`.
- **Python 3.10+**.
- **Linux** is the primary target (`/proc/meminfo`, POSIX signals, `prlimit`).
- **`prlimit`** from util-linux (optional but recommended). PySide6 does not
  expose `QProcess.setChildProcessModifier`, so chdGUI uses `prlimit` to enforce
  the chdman address-space limit. Without it, conversions run uncapped and a
  warning is logged.

### Python

- [`PySide6`](https://pypi.org/project/PySide6/) >= 6.4.
- Standard library only for all non-GUI logic (`zipfile`, `tempfile`, `shutil`,
  `threading`, `pathlib`, `re`, `json`, `os`, `sys`, `resource`).

## Installation

From a checkout:

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"   # dev extras include pytest, mypy, ruff
python -m chdgui
```

Or install the package and use the console script:

```bash
pip install .
chdgui
```

With pipx:

```bash
pipx install .
chdgui
```

## Usage

1. Run with `python -m chdgui`.
2. **Add inputs** with **Add Files** or **Add Folder**.
3. **Choose the output directory** with **Browse**.
4. **Configure the job:**
   - **Command:** `auto` (CD/DVD detection for ISOs), `createcd`,
     `createdvd`, or `createhd`.
   - **Codec:** `zstd`, `lzma`, `flac`, `none`, or `huff`. For `createcd`,
     chdGUI maps the shared choices to chdman's CD names (`zstd` → `cdzl`,
     `lzma` → `cdlz`, `flac` → `cdfl`); `huff` falls back to `cdzl` for CD.
   - **CPU Cores:** chdman `-np` value.
   - **Mem limit:** address-space cap for chdman; `auto` derives a value from the
     codec and thread count (`0` in the config file means auto).
   - **Overwrite existing .chd:** unchecked by default; see below.
5. **Convert** starts the batch. **Cancel** stops extraction or chdman and
   removes incomplete outputs.

### Overwrite policy

With **Overwrite existing .chd** unchecked:

- an existing output is reported as `skipped` (not `failed`);
- chdman is **not** launched and archives are **not** extracted for that item;
- chdman is invoked **without `-f`**, so it cannot replace a file even if one
  appears between the existence check and process start;
- the final status distinguishes outcomes, e.g.
  `Converted 3 file(s). Skipped 2 existing.`

With the checkbox enabled:

- chdman runs with `-f` and existing `.chd` files are replaced;
- the choice is persisted in the settings file.

A pre-existing **truncated or partial** `.chd` is also skipped while overwrite
is disabled. Enable overwrite once to replace it.

### Output layout

- Single-disc input: `<output>/Game.chd`
- Inputs named `Game (Disc 1).cue`, `Game (Disc 2).cue`:
  - `<output>/Game/Game (Disc 1).chd`
  - `<output>/Game/Game (Disc 2).chd`
  - `<output>/Game.m3u` containing `Game/Game (Disc 1).chd` etc.
- Matching `.sbi` files are copied as `<output>/Game.sbi` (or next to the
  relevant multi-disc `.chd`).

Duplicate output paths within one batch are rejected before conversion starts.

### Settings file

`$XDG_CONFIG_HOME/chdgui/settings.json` (or `~/.config/chdgui/settings.json`)
contains:

```json
{
    "output_directory": "/absolute/path",
    "command": "auto",
    "codec": "zstd",
    "cpu_cores": 4,
    "memory_limit_gb": 0,
    "overwrite_existing": false
}
```

Invalid or dangerous values are ignored: non-absolute output paths are discarded,
unknown commands/codecs fall back to defaults, and cores/memory are clamped.

# AI Disclosure
This tool was made with a combination of Google's Gemini Pro (initial creation and XDG support), Qwen3.8 27B (core functionality work) and DeepSeek Flash (code reviews, bug fixes). If AI usage is a problem for you, don't use this.
