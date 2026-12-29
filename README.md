<div align="center">

# Nonius

**A quiet hardware telemetry companion and local power diary for Windows.**

Reads AIDA64 shared memory strictly read-only, charts live 2-second hardware telemetry with zero disk churn, and tracks daily electricity usage and cost (`¥` / `RMB / kWh`) with a 24-hour radial sundial.

![Version](https://img.shields.io/badge/Version-2.0.0-3D5A47?style=flat-square)
![Platform](https://img.shields.io/badge/Platform-Windows%2010%20%2F%2011-3D5A47?style=flat-square)
![Python](https://img.shields.io/badge/Python-3.12%2B-1E2922?style=flat-square)
![UI](https://img.shields.io/badge/UI-PySide6%20(Light%20%2F%20Dark)-5F6B63?style=flat-square)
![Storage](https://img.shields.io/badge/Storage-Local%20SQLite%20WAL-3D5A47?style=flat-square)
![License](https://img.shields.io/badge/License-GPL--3.0-C9995A?style=flat-square)

![Nonius Monitor](media/preview-monitor.png)

</div>

<details>
<summary><strong>More screenshots</strong> — Night Fog (Dark), CPU Detail, Power &amp; Energy, Sensors, and Settings</summary>

| Night Fog (Dark) | CPU Detail | Power &amp; Energy | Sensors | Settings |
| --- | --- | --- | --- | --- |
| ![Night Fog Dark](media/preview-monitor-dark.png) | ![CPU Detail](media/preview-cpu.png) | ![Power &amp; Energy](media/preview-power.png) | ![Sensors](media/preview-sensors.png) | ![Settings](media/preview-settings.png) |

</details>

---

## Why Nonius

- **Zero-touch AIDA64 acquisition** — Reads `AIDA64_SensorValues` shared memory strictly read-only with zero AIDA64 or Windows configuration changes, zero network access, and zero non-AIDA64 fallback polling.
- **High-resolution telemetry, minimal disk wear** — Streams 2-second live samples in RAM and persists compact 1-minute and permanent 15-minute rollups in local SQLite WAL.
- **Honest energy & cost accounting** — Integrates selected power rails into exact trapezoidal `kWh` intervals (`¥` / `RMB / kWh`), breaking cleanly across sleep, gaps, or config changes without inventing missing energy—while thermal, fan, clock, memory, and voltage logging continues uninterrupted.
- **Dual-theme Fog Stone workbench** — Defaults to **Inkhead** (warm Fog Stone surfaces with a dark-moss header) and switches instantaneously to **Night Fog** (low-glare dark mode) from the header bar or **Settings**, persisted across restarts.

---

## Inside the Workbench

### Monitor
A master-detail workspace pairing an aligned hardware-subsystem sidebar (`Overview`, `CPU`, `GPU`, `Storage`, `Fans`, `Memory`, `Network`, `System`, and `Power & Energy`) with live sparklines and dedicated detail views:

- **Overview** — Summarizes live thermals, power, cost, and peer cards, with auto-collapsing onboarding hints for unexported AIDA64 categories.
- **Subsystem views** — Combine live metrics, single-row adaptive sensor chips, and pure-`QPainter` unit-grouped synchronized charts across `15m`, `1h`, `Today`, `7d`, `30d`, and `Custom` windows. Charts include right-gutter end-value tags, hover crosshairs, drag / `Ctrl+wheel` zoom and reset, toggleable `min–max` envelope bands, `Min / Avg / P95 / Max` summaries, and background streaming CSV (UTF-8 BOM) / JSON export.
- **Power & Energy** — Pairs the ornamental 24-hour **Power Sundial** (`kWh` & `¥` cost) with live power curves, 7-day / 30-day energy bars, and a clickable **30-Day Energy Ledger**.

### Sensors
- Toggle recording, pinning, and energy-accounting participation per sensor, and double-click any **Display Name** to assign a custom alias.
- Preserves archived sensors for historical review.
- Includes a live **Energy Formula** double-counting guard that highlights overlapping power rails (for example, keeping `CPU Package` + `GPU1 Power` without double-counting sub-rails such as `CPU IA Cores`).

### Settings
- Clean two-column form covering polling interval, 1-minute rollup retention, source temperature unit (`°C` / `°F`), electricity tariff (`RMB / kWh`), fixed overhead wattage, instant UI language selection (`English` / `简体中文`), dark-theme preference, quiet memory-fed system tray behavior, and local database / legacy Powerlog import controls.

---

## Quick Start

### 1. Enable AIDA64 shared memory

Use an AIDA64 edition that supports external-program shared memory (x64 recommended on Windows 10/11).

1. Open **File → Preferences → Hardware Monitoring → External Applications**.
2. Enable **Enable shared memory**.
3. Check the sensor groups you want to track (Thermals, Power, Voltages, Fans/Duty, Clocks/Utilization, Memory/VRAM, Network).

### 2. Run Nonius

**Standalone release:** Download the latest Windows x64 archive from [GitHub Releases](https://github.com/BigBenPost/nonius/releases) (or use a locally built `dist\Nonius\Nonius.exe`), keeping its adjacent `_internal` folder intact.

**From source (with [uv](https://docs.astral.sh/uv/getting-started/installation/)):**

```powershell
winget install --id astral-sh.uv -e
git clone https://github.com/BigBenPost/nonius.git
cd nonius
uv run --locked nonius
```

After initial setup, you can launch Nonius with `run-windows.bat`.

### 3. Tune sensors and tariff

Open **Sensors** to pin headline metrics to **Monitor**, double-click any **Display Name** to rename it, and choose non-overlapping `pwr` sensors for daily `kWh` accounting. Then open **Settings** to set your polling interval, 1-minute retention window, electricity tariff (`RMB / kWh`), and fixed overhead wattage.

---

## Demo Mode

Explore every view without AIDA64 installed:

```powershell
uv run --locked nonius --demo
```

| Flag | Effect |
| --- | --- |
| `--demo` | Launches with synthetic multi-subsystem telemetry and history. |
| `--sparse-demo` | Previews sparse-category auto-collapse (`Thermals`, `Power`, `Voltages` only) with the inline AIDA64 onboarding strip. |
| `--theme dark` | Launches directly in **Night Fog** dark mode (`light` or `dark`). |
| `--lang zh_CN` | Launches directly in Simplified Chinese UI (`en` or `zh_CN`). |
| `--data-dir .\preview` | Persists a separate `demo.sqlite3` without triggering legacy Powerlog migration. |

---

## Telemetry & Energy Architecture

### Acquisition & Multi-Resolution Storage

| Layer | Behavior |
| --- | --- |
| **AIDA64 shared memory** | Reads all `AIDA64_SensorValues` XML categories (`temp`, `pwr`, `fan`, `duty`, `volt`, `curr`, `flow`, `sys`) with explicit `<sys>` ID unit/category mapping, source temperature unit normalization (`°C` / `°F`), and 15 ms torn-read retry backoff. |
| **In-memory ring buffer** | A single persistent background thread polls every 2 seconds (configurable 1–10 s; 5–10 s disconnected backoff) into a zero-disk-write 15m/1h ring buffer. |
| **1-minute rollups (`rollup_1m`)** | Written to SQLite WAL starting at 1-minute buckets, retained 30 days by default, storing `min / max / avg / p95`. |
| **15-minute rollups (`rollup_15m`)** | Permanent exact 15-minute rollups storing mergeable `min / max / avg`. |
| **Decoupled logging** | Thermal, fan, clock, memory, and voltage logging runs independently—unconfigured power sensors or a sleeping discrete GPU never interrupt sensor recording. |

### Energy Estimation Model

Selected power sensors are integrated in memory between consecutive live ticks into exact piecewise-linear trapezoidal intervals (`power_intervals`), flushed at 1-minute boundaries, disconnect, suspend, or exit:

```text
energy (kWh) = (previous watts + current watts) / 2 × elapsed seconds / 3,600,000
```

- **Gap & integrity handling:** The energy chain breaks cleanly—without inventing missing energy or interrupting general sensor logging—on any live gap exceeding `max(15 s, 3 × poll interval)` (or 90 seconds between persisted checkpoints), Windows suspend/resume (`WM_POWERBROADCAST`), missing selected energy sensor, changed energy sensor selection, changed fixed overhead, or a wall-vs-monotonic clock discrepancy over 2 seconds.
- **Midnight splitting:** Intervals straddling local midnight split proportionally by time with linearly interpolated power, bounded by `max(90, max_recorded_interval_seconds)`.
- **Non-destructive tariffs:** Updating the electricity tariff recalculates displayed and exported `¥` costs on the fly without altering recorded `kWh`.

---

## Data, Migration & Privacy

- **Local-only storage:** Windows data defaults to `%LOCALAPPDATA%\Nonius\nonius.sqlite3` (single-instance lock: `nonius.lock`). Open the folder directly from **Settings → Open Folder →**, or pass `--data-dir PATH` to use a custom directory.
- **Safe backups & non-blocking exports:** Before copying the database manually, select **Quit & Stop Logging** from the tray menu so pending 1-minute buckets flush cleanly. CSV and JSON exports run on a background worker over a separate read-only WAL connection and never stall live sampling.
- **Automatic one-time Powerlog migration:** On first launch with the default data directory, Nonius automatically imports historical energy records and settings from `%LOCALAPPDATA%\Powerlog\powerlog.sqlite3` via an isolated temporary copy—verifying `powerlog.lock` first and never modifying the legacy folder. Automatic migration is disabled under `--demo` and custom `--data-dir`.

---

## Build & Development

Build the standalone Windows bundle:

```powershell
pwsh -NoProfile -ExecutionPolicy Bypass -File .\build-windows.ps1
```

Install development dependencies, lint, format-check, and run tests:

```sh
uv sync --locked --all-groups
uv run --locked ruff check src tests scripts
uv run --locked ruff format --check src tests scripts
uv run --locked pytest -q
```

Run the 365-day multi-sensor SQLite and refresh benchmark:

```sh
QT_QPA_PLATFORM=offscreen uv run --locked python scripts/benchmark_refresh.py --days 365 --repeat 3
```

Render headless demo screenshots for any page (`monitor`, `sensors`, `settings`), Monitor domain (`overview`, `cpu`, `gpu`, `storage`, `fans`, `memory`, `network`, `system`, `power`), and theme (`light`, `dark`):

```sh
QT_QPA_PLATFORM=offscreen uv run --locked nonius --demo --page monitor --domain overview --theme light --screenshot preview.png
```

> **Note:** Offscreen test runs do not establish real Windows AIDA64 acquisition, suspend/resume handling, or packaged bundle acceptance. CI separately verifies Windows bundle version metadata and demo rendering.

---

## License

GNU General Public License v3.0 (GPL-3.0); see [LICENSE](LICENSE). Bundled Simplified Chinese font **LXGW Neo XiHei** is redistributed unmodified under the IPA Font License Agreement v1.0 (`assets/fonts/LXGWNeoXiHei-LICENSE.txt`).
