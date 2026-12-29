# Changelog

All notable changes to **Nonius** (formerly Powerlog) are documented in this file.

## v2.0.0

### Rebranding & Localization
- Renamed the application, Python package, CLI, Windows executable, and data store from **Powerlog** to **Nonius** (`src/nonius/`, `Nonius.exe`, `%LOCALAPPDATA%\Nonius\nonius.sqlite3`, `AppUserModelID = Nonius.Desktop`).
- Converted all UI copy, error messages, CSV/JSON headers, date formats, and documentation strictly to English, displaying electricity costs in `¥` with `RMB / kWh` tariffs.

### Telemetry & Storage Engine
- Generalized read-only `AIDA64_SensorValues` ingestion across all XML sensor categories (`temp`, `pwr`, `fan`, `duty`, `volt`, `curr`, `flow`, `sys`) with explicit `<sys>` ID unit/category mapping (including per-core clocks, disk/drive I/O, and battery level/wear), leaf-field XML escaping for unescaped AIDA64 strings, calendar/clock counter filtering, category-aware validation, temperature unit normalization, and 15 ms torn-read retry backoff.
- Replaced per-poll threads with a single persistent background reader thread (2 s default poll, 5–10 s disconnected backoff) feeding a zero-disk-write 1-hour in-memory ring buffer and batched 60 s SQLite persistence (`sensors`, `rollup_1m`, permanent `rollup_15m`, and exact trapezoidal `power_samples` / `power_intervals`), with immediate sensor unit/group metadata healing across upgrades.
- Decoupled general hardware logging from selected-power-sensor energy accounting so unconfigured power sensors or sleeping GPUs never interrupt thermal, fan, clock, or voltage recording.

### Desktop UI & Experience
- Redesigned the desktop app as a dual-theme Fog Stone master-detail workbench across **Monitor**, **Sensors**, and **Settings**:
  - **Inkhead** (default light) and **Night Fog** (dark) themes with an instant header/Settings toggle and `--theme` CLI flag.
  - Instant UI language switching in **Settings → Language** (`English` default and `简体中文` Simplified Chinese, plus `--lang` CLI override), persisted across restarts, bundling **LXGW Neo XiHei** (IPA Font License v1.0) with softer Chinese typography weights and 95% UI scale paired with `Segoe UI Variable`.
  - Aligned hardware-subsystem sidebar (`Overview`, `CPU`, `GPU`, `Storage`, `Fans`, `Memory`, `Network`, `System`, `Power & Energy`) featuring solid-accent selection, live sparklines, live utilization/clock/RAM/battery summaries, and sparse-category auto-collapse with AIDA64 setup guidance.
  - Pure-`QPainter` unit-grouped synchronized charts with single-row adaptive sensor chips, right-gutter live end-value tags, hover crosshairs, drag / `Ctrl+wheel` zoom, and `min–max` envelope bands.
  - Overview headline strip, `Compute & Storage` summary, and quick chips surfacing CPU/GPU utilization and clocks, RAM/VRAM, and Battery Level alongside thermals and power.
  - Ornamental 24-hour **Power Sundial**, full battery telemetry controls (Level, Wear, Voltage, Charge Rate), and clickable **30-Day Energy Ledger** inside `Power & Energy`.
  - Live **Energy Formula** double-counting guard and per-sensor alias, pin, and record management in `Sensors`.
  - Two-column `Settings` form, memory-fed quiet tray tooltip, and background streaming CSV/JSON export.

### Migration
- Added safe, read-only, one-time migration from legacy `%LOCALAPPDATA%\Powerlog\powerlog.sqlite3` without modifying the legacy folder.

## v1.3.1

- **Fixed:** Resolved a `PowerChart` painter brush leak where an isolated single-point sample caused subsequent curve spans to fill solidly.

## v1.3.0

- **Changed:** Redesigned the desktop UI in the Fog Stone style with smoothed daily power curves.

## v1.2.0

- **Changed:** Tuned SQLite WAL storage pragmas, improved daily cache invalidation, and benchmarked 365-day queries.

## v1.1.0

- **Added:** Introduced the Sundial desktop UI design.
