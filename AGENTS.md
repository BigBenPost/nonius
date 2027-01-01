# Nonius development

This standalone repository owns **Nonius**, a quiet Windows desktop AIDA64 hardware companion and local power diary. Read [README](README.md), [CHANGELOG](CHANGELOG.md), `pyproject.toml`, and `.github/workflows/ci.yml`.

`src/nonius` separates read-only AIDA64 shared-memory acquisition (`aida64.py`), high-resolution in-memory buffering (`ring_buffer.py`), multi-resolution SQLite storage (`storage.py`), one-time legacy Powerlog migration (`migration.py`), persistent background polling (`controller.py`), async export (`exporter.py`), and modular Qt UI/charts (`ui/`, `widgets/`).

Preserve these core invariants:
- `AIDA64_SensorValues` shared memory is the sole hardware sensor source and must stay strictly read-only.
- High-resolution 2 s samples live strictly in memory (15m / 1h ring buffer; zero 2 s disk writes); SQLite persistence starts at 1-minute buckets (`rollup_1m`) plus permanent 15-minute rollups (`rollup_15m`).
- General sensor logging stays decoupled from selected power-sensor energy accounting: missing or unconfigured energy sensors pause energy integration only without interrupting thermal/fan/clock/voltage logging.
- Preserve trapezoidal energy integration, gap handling, clock rollback rejection, midnight/DST boundaries (`max(90, max_recorded_interval_seconds)`), and Windows suspend/resume flush & chain-break semantics.
- Keep SQLite write-connection ownership on its owning thread; exports run on a worker thread over a separate read-only WAL connection without blocking sampling; preserve unsaved drafts and zero-SQL hidden-window/tray behavior.

Real AIDA64 shared-memory acquisition is Windows-only. Linux offscreen tests/demo rendering do not establish Windows acquisition, suspend/resume, or packaged application acceptance. Never read or modify real user databases for tests; use synthetic temporary data. Back up a real database only after recording has stopped.

Use Python 3.12+ through `uv` with the committed lockfile:

```sh
uv sync --locked --all-groups
uv run --locked ruff check src tests scripts
uv run --locked ruff format --check src tests scripts
uv run --locked pytest -q
QT_QPA_PLATFORM=offscreen uv run --locked python scripts/benchmark_refresh.py --days 365
```

On Windows, use `build-windows.ps1` and the CI bundle smoke procedure to verify version metadata, startup, and demo rendering. The executable requires its adjacent `_internal` directory. Measure repeated query/render workloads before adding indexes or caches; inspect actual SQL plans and preserve energy semantics.

Keep all repository documentation, comments, filenames, and user-facing text strictly in English. Default ongoing development targets the `develop` branch (or short-lived feature/fix branches off `develop`); `main` is reserved for verified releases merged from `develop` and tagged `vX.Y.Z`. Stage named paths, review diffs, and use a single-line Conventional Commits subject (`type[(scope)][!]: description`, no body or trailers). Push only with user authorization; report unperformed platform acceptance separately.
