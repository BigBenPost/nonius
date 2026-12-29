from __future__ import annotations

import json
import math
import os
import shutil
import socket
import sqlite3
import sys
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from PySide6.QtCore import QLockFile, QSysInfo

from nonius.ring_buffer import percentile_r7
from nonius.storage import MIN_INTERVAL_BOUND, Settings, Store, read_max_interval_seconds

_PYTHON_HOSTS = frozenset({"python", "pythonw", "python3", "pytest", "uv"})


@dataclass(frozen=True)
class MigrationResult:
    status: str  # not_found | already_migrated | target_not_empty | locked | completed | failed
    message: str
    imported_samples: int = 0
    imported_intervals: int = 0


def default_legacy_powerlog_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        if base:
            return Path(base) / "Powerlog"
    return Path.home() / ".local" / "share" / "Powerlog"


def _hostname_matches_local(lock_hostname: str) -> bool:
    cleaned = lock_hostname.strip().lower()
    if not cleaned:
        return True
    candidates = {
        socket.gethostname().strip().lower(),
        QSysInfo.machineHostName().strip().lower(),
    }
    short_lock = cleaned.split(".", 1)[0]
    for local in candidates:
        if not local:
            continue
        if cleaned == local or short_lock == local.split(".", 1)[0]:
            return True
    return False


def _image_matches_lock_app(image_path: str, expected_appname: str) -> bool:
    if not image_path or not expected_appname:
        return True
    expected = expected_appname.strip().lower()
    if not expected:
        return True
    expected_stem = Path(expected).stem.lower()
    stem = Path(image_path).stem.lower()
    name = Path(image_path).name.lower()
    if stem == expected_stem or name == expected or expected_stem in stem:
        return True
    # Source-launched Powerlog/Python processes can report applicationName="Powerlog" on python.exe.
    if stem in _PYTHON_HOSTS or any(stem.startswith(p) for p in ("python3.", "python3")):
        return True
    return False


def _pid_is_running(pid: int, *, expected_appname: str = "") -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel.GetExitCodeProcess.restype = wintypes.BOOL
        kernel.QueryFullProcessImageNameW.argtypes = (
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        )
        kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel.CloseHandle.restype = wintypes.BOOL

        # PROCESS_QUERY_LIMITED_INFORMATION = 0x1000, STILL_ACTIVE = 259.
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return ctypes.get_last_error() == 5  # Access denied means process exists.
        try:
            code = wintypes.DWORD(0)
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:
                return False
            if expected_appname:
                buf = ctypes.create_unicode_buffer(1024)
                size = wintypes.DWORD(len(buf))
                if kernel.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                    return _image_matches_lock_app(buf.value, expected_appname)
            return True
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    if expected_appname:
        comm_path = Path(f"/proc/{pid}/comm")
        cmdline_path = Path(f"/proc/{pid}/cmdline")
        try:
            comm = comm_path.read_text(encoding="utf-8", errors="ignore").strip()
            cmdline = cmdline_path.read_bytes().replace(b"\0", b" ").decode("utf-8", "ignore")
            if comm and not (
                _image_matches_lock_app(comm, expected_appname)
                or expected_appname.strip().lower() in cmdline.lower()
            ):
                return False
        except OSError:
            pass
    return True


def _parse_lock_info(info: object) -> tuple[bool, int, str, str]:
    if not info or not isinstance(info, tuple):
        return False, 0, "", ""
    if len(info) >= 4 and isinstance(info[0], bool):
        return bool(info[0]), int(info[1]), str(info[2] or ""), str(info[3] or "")
    if len(info) >= 3 and not isinstance(info[0], bool):
        return int(info[0]) > 0, int(info[0]), str(info[1] or ""), str(info[2] or "")
    if len(info) >= 2:
        ok = bool(info[0]) if isinstance(info[0], bool) else int(info[0]) > 0
        pid = int(info[1]) if isinstance(info[0], bool) else int(info[0])
        return ok, pid, "", ""
    return False, 0, "", ""


def is_legacy_locked(legacy_dir: Path, *, retry_delay: float = 0.05) -> bool:
    """Detect an active Powerlog lock without creating or modifying files in legacy_dir."""
    lock_path = legacy_dir / "powerlog.lock"
    if not lock_path.exists():
        return False
    lock = QLockFile(str(lock_path))
    for attempt in range(3):
        if not lock_path.exists():
            return False
        ok, pid, hostname, appname = _parse_lock_info(lock.getLockInfo())
        if ok and pid > 0:
            if hostname and not _hostname_matches_local(hostname):
                return False
            return _pid_is_running(pid, expected_appname=appname)
        if attempt < 2 and retry_delay > 0:
            time.sleep(retry_delay)
    # Fail closed if an existing lockfile remains unreadable or mid-write.
    return lock_path.exists()


def _file_fingerprint(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None


def _is_finite_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _parse_legacy_settings(raw_json: str) -> Settings:
    raw_prefs = json.loads(raw_json)
    if not isinstance(raw_prefs, dict):
        raise ValueError("Legacy preferences must be a JSON object.")
    raw_ids = raw_prefs.get("sensor_ids", [])
    if not isinstance(raw_ids, list):
        raise ValueError("Legacy sensor_ids must be a list.")
    raw_tariff = raw_prefs.get("tariff", 0.6)
    raw_overhead = raw_prefs.get("overhead_watts", 0.0)
    raw_tray = raw_prefs.get("close_to_tray", True)
    if not _is_finite_number(raw_tariff):
        raise ValueError("Legacy tariff must be a finite number.")
    if not _is_finite_number(raw_overhead):
        raise ValueError("Legacy overhead_watts must be a finite number.")
    if not isinstance(raw_tray, bool):
        raise ValueError("Legacy close_to_tray must be a boolean.")
    return Settings(
        energy_sensor_ids=tuple(raw_ids),
        tariff=float(raw_tariff),
        overhead_watts=float(raw_overhead),
        close_to_tray=raw_tray,
    )


def migrate_from_powerlog(
    store: Store,
    legacy_dir: Path | None = None,
    *,
    now_ts: int | None = None,
    allow_merge: bool = False,
) -> MigrationResult:
    """One-time, idempotent, zero-mutation import from %LOCALAPPDATA%\\Powerlog."""
    existing_meta = store.get_meta("legacy_migration")
    if existing_meta and existing_meta.get("status") == "completed":
        return MigrationResult(
            "already_migrated",
            "Legacy Powerlog data was already imported.",
            int(existing_meta.get("imported_samples", 0)),
            int(existing_meta.get("imported_intervals", 0)),
        )

    earliest_power_row = store.db.execute("SELECT MIN(ts) FROM power_samples").fetchone()
    earliest_power_ts: float | None = (
        float(earliest_power_row[0])
        if earliest_power_row and earliest_power_row[0] is not None
        else None
    )
    has_rollups = bool(
        store.db.execute("SELECT 1 FROM rollup_1m LIMIT 1").fetchone()
        or store.db.execute("SELECT 1 FROM rollup_15m LIMIT 1").fetchone()
    )
    has_data = earliest_power_ts is not None or has_rollups
    if not allow_merge and has_data:
        return MigrationResult(
            "target_not_empty",
            "Skipped automatic migration because this Nonius database already contains data.",
        )

    source_dir = legacy_dir if legacy_dir is not None else default_legacy_powerlog_dir()
    source_db = source_dir / "powerlog.sqlite3"
    if not source_db.exists():
        return MigrationResult("not_found", "No legacy Powerlog database found.")

    if is_legacy_locked(source_dir):
        return MigrationResult(
            "locked",
            "Powerlog is currently running. Close Powerlog and click Import Legacy Data in "
            "Settings to import your historical power records.",
        )

    temp_dir = store.path.parent / f".import-tmp-{uuid.uuid4().hex}"
    legacy_conn: sqlite3.Connection | None = None
    try:
        temp_dir.mkdir(parents=True, exist_ok=True)
        source_wal = source_dir / "powerlog.sqlite3-wal"
        before_db_fp = _file_fingerprint(source_db)
        before_wal_fp = _file_fingerprint(source_wal)

        copied_db = temp_dir / "powerlog.sqlite3"
        shutil.copy2(source_db, copied_db)
        # Copy optional -wal only (omit -shm so SQLite reconstructs the WAL index cleanly).
        if source_wal.exists():
            shutil.copy2(source_wal, temp_dir / "powerlog.sqlite3-wal")

        if (
            is_legacy_locked(source_dir)
            or _file_fingerprint(source_db) != before_db_fp
            or _file_fingerprint(source_wal) != before_wal_fp
        ):
            return MigrationResult(
                "locked",
                "Powerlog became active while copying legacy data. Close Powerlog and click "
                "Import Legacy Data in Settings to retry safely.",
            )

        legacy_conn = sqlite3.connect(copied_db, timeout=5)
        qc = legacy_conn.execute("PRAGMA quick_check(1)").fetchone()
        if not qc or qc[0] != "ok":
            return MigrationResult(
                "failed",
                f"Legacy Powerlog snapshot failed integrity check ({qc[0] if qc else 'unknown'}).",
            )
        version = legacy_conn.execute("PRAGMA user_version").fetchone()[0]
        if version != 1:
            return MigrationResult(
                "failed",
                f"Unsupported legacy Powerlog schema version ({version}).",
            )

        pref_row = legacy_conn.execute(
            "SELECT value FROM settings WHERE key='preferences'"
        ).fetchone()
        legacy_settings = _parse_legacy_settings(pref_row[0]) if pref_row else Settings()

        raw_samples = legacy_conn.execute(
            "SELECT ts, watts, components, signature FROM samples ORDER BY ts"
        ).fetchall()
        raw_intervals = legacy_conn.execute(
            "SELECT start, end, w0, w1 FROM intervals ORDER BY start"
        ).fetchall()

        samples: list[tuple[float, float, str, str]] = []
        for ts, watts, comp_json, sig in raw_samples:
            if not _is_finite_number(ts) or not _is_finite_number(watts):
                continue
            fts = float(ts)
            if allow_merge and earliest_power_ts is not None and fts >= earliest_power_ts:
                continue
            samples.append((fts, float(watts), str(comp_json), str(sig)))

        intervals: list[tuple[float, float, float, float]] = []
        for start, end, w0, w1 in raw_intervals:
            if not (
                _is_finite_number(start)
                and _is_finite_number(end)
                and _is_finite_number(w0)
                and _is_finite_number(w1)
            ):
                continue
            fstart, fend = float(start), float(end)
            if fend <= fstart:
                continue
            if allow_merge and earliest_power_ts is not None and fend > earliest_power_ts:
                continue
            intervals.append((fstart, fend, float(w0), float(w1)))

        stamp = int(now_ts if now_ts is not None else datetime.now(UTC).timestamp())
        existing_settings = store.load_settings()
        had_saved_prefs = (
            store.db.execute("SELECT 1 FROM settings WHERE key='preferences'").fetchone()
            is not None
        )
        retention_days = (
            existing_settings.retention_days_1m
            if had_saved_prefs
            else legacy_settings.retention_days_1m
        )
        retention_cutoff = stamp - retention_days * 86400

        existing_max = read_max_interval_seconds(store.db)
        max_interval = max(
            (end - start for start, end, _, _ in intervals),
            default=MIN_INTERVAL_BOUND,
        )
        max_interval = max(MIN_INTERVAL_BOUND, existing_max, max_interval)

        # Aggregate legacy per-component power readings into sensors + rollup_1m + rollup_15m.
        sensor_bounds: dict[str, tuple[int, int]] = {}
        buckets_1m: dict[tuple[str, int], list[float]] = {}
        buckets_15m: dict[tuple[str, int], list[float]] = {}
        for ts, _watts, comp_json, _sig in samples:
            ts_int = int(ts)
            try:
                comps = json.loads(comp_json)
            except (TypeError, json.JSONDecodeError):
                continue
            if not isinstance(comps, dict):
                continue
            b1m = (ts_int // 60) * 60
            b15m = (ts_int // 900) * 900
            for sid, val in comps.items():
                if (
                    not isinstance(sid, str)
                    or not sid
                    or sid == "__overhead__"
                    or not _is_finite_number(val)
                ):
                    continue
                first_ts, last_ts = sensor_bounds.get(sid, (ts_int, ts_int))
                sensor_bounds[sid] = (min(first_ts, ts_int), max(last_ts, ts_int))
                fval = float(val)
                if b1m >= retention_cutoff:
                    buckets_1m.setdefault((sid, b1m), []).append(fval)
                buckets_15m.setdefault((sid, b15m), []).append(fval)

        should_apply_legacy_settings = earliest_power_ts is None and (
            not had_saved_prefs or not existing_settings.energy_sensor_ids
        )
        merged_settings = (
            Settings(
                energy_sensor_ids=legacy_settings.energy_sensor_ids,
                tariff=legacy_settings.tariff,
                overhead_watts=legacy_settings.overhead_watts,
                close_to_tray=legacy_settings.close_to_tray,
                poll_interval_seconds=existing_settings.poll_interval_seconds,
                ring_window_minutes=existing_settings.ring_window_minutes,
                retention_days_1m=existing_settings.retention_days_1m,
                source_temp_unit=existing_settings.source_temp_unit,
                onboarding_dismissed=existing_settings.onboarding_dismissed,
            )
            if should_apply_legacy_settings
            else None
        )

        with store.db:
            if merged_settings is not None:
                store.db.execute(
                    "INSERT OR REPLACE INTO settings VALUES ('preferences', ?)",
                    (json.dumps(asdict(merged_settings)),),
                )

            meta_payload = store.get_meta("meta") or {}
            meta_payload["max_interval_seconds"] = max_interval
            store.db.execute(
                "INSERT OR REPLACE INTO settings VALUES ('meta', ?)",
                (json.dumps(meta_payload),),
            )

            store.db.executemany(
                "INSERT OR IGNORE INTO power_samples VALUES (?, ?, ?, ?)",
                samples,
            )
            store.db.executemany(
                "INSERT OR IGNORE INTO power_intervals VALUES (?, ?, ?, ?)",
                intervals,
            )

            key_map: dict[str, int] = {}
            earliest_1m_by_key: dict[int, int | None] = {}
            earliest_15m_by_key: dict[int, int | None] = {}
            for sid, (first_ts, last_ts) in sorted(sensor_bounds.items()):
                store.db.execute(
                    "INSERT INTO sensors (category, sensor_id, ui_group, label, alias, unit, "
                    "enabled, pinned, archived, first_seen_ts, last_seen_ts) "
                    "VALUES ('pwr', ?, 'power', ?, '', 'W', 1, 1, 0, ?, ?) "
                    "ON CONFLICT(category, sensor_id) DO UPDATE SET "
                    "first_seen_ts = MIN(sensors.first_seen_ts, excluded.first_seen_ts), "
                    "last_seen_ts = MAX(sensors.last_seen_ts, excluded.last_seen_ts), "
                    "archived = 0",
                    (sid, sid, first_ts, last_ts),
                )
                skey = int(
                    store.db.execute(
                        "SELECT sensor_key FROM sensors WHERE category = 'pwr' AND sensor_id = ?",
                        (sid,),
                    ).fetchone()[0]
                )
                key_map[sid] = skey
                if allow_merge and has_rollups:
                    r1 = store.db.execute(
                        "SELECT bucket_ts FROM rollup_1m WHERE sensor_key = ? "
                        "ORDER BY bucket_ts LIMIT 1",
                        (skey,),
                    ).fetchone()
                    r15 = store.db.execute(
                        "SELECT bucket_ts FROM rollup_15m WHERE sensor_key = ? "
                        "ORDER BY bucket_ts LIMIT 1",
                        (skey,),
                    ).fetchone()
                    earliest_1m_by_key[skey] = int(r1[0]) if r1 is not None else None
                    earliest_15m_by_key[skey] = int(r15[0]) if r15 is not None else None

            if buckets_1m:
                rows_1m = []
                for (sid, bts), vals in buckets_1m.items():
                    skey = key_map[sid]
                    cut_1m = earliest_1m_by_key.get(skey)
                    if cut_1m is not None and bts >= cut_1m:
                        continue
                    svals = sorted(vals)
                    p95 = percentile_r7(svals, 0.95)
                    rows_1m.append((skey, bts, svals[0], svals[-1], sum(svals), len(svals), p95))
                if rows_1m:
                    store.db.executemany(
                        "INSERT OR IGNORE INTO rollup_1m VALUES (?, ?, ?, ?, ?, ?, ?)",
                        rows_1m,
                    )

            if buckets_15m:
                rows_15m = []
                for (sid, bts), vals in buckets_15m.items():
                    skey = key_map[sid]
                    cut_15m = earliest_15m_by_key.get(skey)
                    if cut_15m is not None and bts >= cut_15m:
                        continue
                    rows_15m.append((skey, bts, min(vals), max(vals), sum(vals), len(vals)))
                if rows_15m:
                    store.db.executemany(
                        "INSERT OR IGNORE INTO rollup_15m VALUES (?, ?, ?, ?, ?, ?)",
                        rows_15m,
                    )

            migration_meta = {
                "status": "completed",
                "imported_samples": len(samples),
                "imported_intervals": len(intervals),
                "migrated_at": datetime.fromtimestamp(stamp, UTC).isoformat(),
            }
            store.db.execute(
                "INSERT OR REPLACE INTO settings VALUES ('legacy_migration', ?)",
                (json.dumps(migration_meta),),
            )

        store._check_cache()
        return MigrationResult(
            "completed",
            f"Imported {len(samples):,} samples and {len(intervals):,} energy intervals from "
            "Powerlog (original Powerlog folder untouched).",
            len(samples),
            len(intervals),
        )
    except (OSError, sqlite3.Error, ValueError, TypeError, json.JSONDecodeError) as exc:
        return MigrationResult("failed", f"Legacy Powerlog import failed: {exc}")
    finally:
        if legacy_conn is not None:
            try:
                legacy_conn.close()
            except sqlite3.Error:
                pass
        shutil.rmtree(temp_dir, ignore_errors=True)
