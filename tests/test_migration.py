import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from PySide6.QtCore import QLockFile, QSysInfo

from nonius.aida64 import SensorReading
from nonius.migration import is_legacy_locked, migrate_from_powerlog
from nonius.ring_buffer import MinuteAggregate
from nonius.storage import PowerRecorder, Settings, Store, day_bounds


def _create_legacy_powerlog_db(
    legacy_dir: Path,
    base_ts: float,
    *,
    close: bool = True,
    prefs: dict | None = None,
    extra_samples: list[tuple[float, float, str, str]] | None = None,
    extra_intervals: list[tuple[float, float, float, float]] | None = None,
    schema_version: int = 1,
) -> tuple[Path, sqlite3.Connection | None]:
    legacy_dir.mkdir(parents=True, exist_ok=True)
    db_path = legacy_dir / "powerlog.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.executescript(f"""
        PRAGMA journal_mode=WAL;
        PRAGMA wal_autocheckpoint=0;
        CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE samples (
            ts REAL PRIMARY KEY, watts REAL NOT NULL, components TEXT NOT NULL,
            signature TEXT NOT NULL
        );
        CREATE TABLE intervals (
            start REAL PRIMARY KEY, end REAL NOT NULL, w0 REAL NOT NULL, w1 REAL NOT NULL
        );
        PRAGMA user_version={schema_version};
    """)
    pref_payload = (
        prefs
        if prefs is not None
        else {
            "sensor_ids": ["PCPUPKG", "PGPU1"],
            "tariff": 0.72,
            "overhead_watts": 10.0,
            "close_to_tray": False,
        }
    )
    conn.execute("INSERT INTO settings VALUES ('preferences', ?)", (json.dumps(pref_payload),))
    sig = '[["PCPUPKG","PGPU1"],10.0]'
    for i in range(6):
        ts = base_ts + i * 60.0
        comps = {"PCPUPKG": 40.0 + i, "PGPU1": 60.0 + i, "__overhead__": 10.0}
        total = 110.0 + 2 * i
        conn.execute(
            "INSERT INTO samples VALUES (?, ?, ?, ?)",
            (ts, total, json.dumps(comps), sig),
        )
        if i > 0:
            conn.execute(
                "INSERT INTO intervals VALUES (?, ?, ?, ?)",
                (base_ts + (i - 1) * 60.0, ts, 110.0 + 2 * (i - 1), total),
            )
    if extra_samples:
        conn.executemany("INSERT INTO samples VALUES (?, ?, ?, ?)", extra_samples)
    if extra_intervals:
        conn.executemany("INSERT INTO intervals VALUES (?, ?, ?, ?)", extra_intervals)
    conn.commit()
    if close:
        conn.close()
        return db_path, None
    return db_path, conn


def test_zero_mutation_migration_preserves_energy_and_backfills_rollups(tmp_path):
    legacy_dir = tmp_path / "Powerlog"
    base = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
    db_path, _ = _create_legacy_powerlog_db(legacy_dir, base.timestamp())
    before_mtime = db_path.stat().st_mtime_ns
    before_files = sorted(p.name for p in legacy_dir.iterdir())

    store = Store(tmp_path / "Nonius" / "nonius.sqlite3")
    try:
        res = migrate_from_powerlog(store, legacy_dir, now_ts=int(base.timestamp() + 3600))
        assert res.status == "completed"
        assert res.imported_samples == 6
        assert res.imported_intervals == 5

        assert db_path.stat().st_mtime_ns == before_mtime
        assert sorted(p.name for p in legacy_dir.iterdir()) == before_files

        settings = store.load_settings()
        assert settings.energy_sensor_ids == ("PCPUPKG", "PGPU1")
        assert settings.tariff == pytest.approx(0.72)
        assert settings.overhead_watts == pytest.approx(10.0)
        assert settings.close_to_tray is False

        day_total = store.daily(base.date(), UTC)
        assert day_total.recorded_seconds == pytest.approx(300.0)
        assert day_total.kwh == pytest.approx(115.0 * 300.0 / 3_600_000.0)

        catalog = store.load_sensors()
        assert ("pwr", "PCPUPKG") in catalog
        assert ("pwr", "PGPU1") in catalog
        assert ("pwr", "__overhead__") not in catalog
        assert store.db.execute("SELECT COUNT(*) FROM rollup_1m").fetchone()[0] == 12
        assert store.db.execute("SELECT COUNT(*) FROM rollup_15m").fetchone()[0] == 2

        second = migrate_from_powerlog(store, legacy_dir, now_ts=int(base.timestamp() + 3600))
        assert second.status == "already_migrated"
    finally:
        store.close()


def test_migration_imports_uncheckpointed_wal_sidecar_without_mutation(tmp_path):
    legacy_dir = tmp_path / "Powerlog"
    base = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
    # Keep source connection open with wal_autocheckpoint=0 so rows remain in -wal on disk!
    db_path, live_conn = _create_legacy_powerlog_db(legacy_dir, base.timestamp(), close=False)
    wal_path = legacy_dir / "powerlog.sqlite3-wal"
    store = Store(tmp_path / "Nonius" / "nonius.sqlite3")
    try:
        assert wal_path.exists() and wal_path.stat().st_size > 0
        before_db_mtime = db_path.stat().st_mtime_ns
        before_wal_mtime = wal_path.stat().st_mtime_ns

        res = migrate_from_powerlog(store, legacy_dir, now_ts=int(base.timestamp() + 3600))
        assert res.status == "completed"
        assert res.imported_samples == 6
        assert res.imported_intervals == 5
        assert db_path.stat().st_mtime_ns == before_db_mtime
        assert wal_path.stat().st_mtime_ns == before_wal_mtime
    finally:
        store.close()
        if live_conn is not None:
            live_conn.close()


def test_deferred_manual_merge_succeeds_after_live_sensors_and_rollups_exist(tmp_path):
    legacy_dir = tmp_path / "Powerlog"
    base = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)  # 10:00..10:05
    _create_legacy_powerlog_db(legacy_dir, base.timestamp())

    # Case A: 0-59s after startup — live sensors already exist in `sensors`, no rollups yet.
    store_a = Store(tmp_path / "NoniusA" / "nonius.sqlite3")
    try:
        live_ts = int((base + timedelta(minutes=20)).timestamp())
        store_a.upsert_sensors(
            [
                SensorReading("pwr", "PCPUPKG", "CPU Package", 45.0, "W", "power"),
                SensorReading("pwr", "PGPU1", "GPU1 Power", 65.0, "W", "power"),
            ],
            live_ts,
        )
        res = migrate_from_powerlog(store_a, legacy_dir, now_ts=live_ts + 60, allow_merge=True)
        assert res.status == "completed"
        assert res.imported_samples == 6
        # Live human-friendly label preserved; first_seen_ts expanded backward.
        cpu = store_a.load_sensors()[("pwr", "PCPUPKG")]
        assert cpu.label == "CPU Package"
        assert cpu.first_seen_ts == int(base.timestamp())
        assert cpu.last_seen_ts == live_ts
        assert store_a.load_settings().energy_sensor_ids == ("PCPUPKG", "PGPU1")
    finally:
        store_a.close()

    # Case B: >= 60s after startup — Nonius already wrote rollups & power samples starting at 10:03.
    # Legacy has 10:00..10:05; allow_merge=True must bound strictly before Nonius data and
    # NEVER double-count the overlapping 10:00 15-minute bucket!
    store_b = Store(tmp_path / "NoniusB" / "nonius.sqlite3")
    try:
        custom_settings = Settings(energy_sensor_ids=("PCPUPKG",), tariff=0.95)
        store_b.save_settings(custom_settings)
        live_readings = [SensorReading("pwr", "PCPUPKG", "CPU Package", 55.0, "W", "power")]
        nonius_start = base + timedelta(minutes=3)
        PowerRecorder(store_b).record(live_readings, nonius_start)
        bts_10_03 = int(nonius_start.timestamp())
        store_b.flush_rollups(
            [MinuteAggregate(("pwr", "PCPUPKG"), bts_10_03, 50.0, 60.0, 1650.0, 30, 59.0)],
            readings=live_readings,
            now_ts=bts_10_03 + 60,
        )

        # Auto-migration (allow_merge=False) still skips non-empty DB.
        auto_res = migrate_from_powerlog(store_b, legacy_dir, now_ts=bts_10_03 + 120)
        assert auto_res.status == "target_not_empty"

        # Manual migration (allow_merge=True) imports strictly earlier legacy rows (< 10:03).
        merge_res = migrate_from_powerlog(
            store_b, legacy_dir, now_ts=bts_10_03 + 120, allow_merge=True
        )
        assert merge_res.status == "completed"
        assert merge_res.imported_samples == 3  # 10:00, 10:01, 10:02 only
        assert merge_res.imported_intervals == 3  # (10:00->10:01), (10:01->10:02), (10:02->10:03)
        # Existing customized settings preserved because target already had power_samples.
        assert store_b.load_settings() == custom_settings
        # Overlapping 10:00 15m bucket for PCPUPKG must keep Nonius's exact sample_count (30),
        # never double-counted with legacy rows!
        cpu_key = store_b.load_sensors()[("pwr", "PCPUPKG")].sensor_key
        r15 = store_b.db.execute(
            "SELECT sample_count FROM rollup_15m WHERE sensor_key = ? AND bucket_ts = ?",
            (cpu_key, int(base.timestamp())),
        ).fetchone()
        assert r15 == (30,)
    finally:
        store_b.close()


def test_active_stale_recycled_and_corrupt_lockfiles(tmp_path, monkeypatch):
    legacy_dir = tmp_path / "Powerlog"
    base = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
    _create_legacy_powerlog_db(legacy_dir, base.timestamp())

    # Active lock held by current process.
    lock = QLockFile(str(legacy_dir / "powerlog.lock"))
    assert lock.tryLock(0)
    store = Store(tmp_path / "Nonius" / "nonius.sqlite3")
    try:
        assert is_legacy_locked(legacy_dir, retry_delay=0)
        res = migrate_from_powerlog(store, legacy_dir)
        assert res.status == "locked"
        assert store.db.execute("SELECT COUNT(*) FROM power_samples").fetchone()[0] == 0
    finally:
        lock.unlock()
        store.close()

    # Corrupt / empty lockfile fails closed.
    lock_path = legacy_dir / "powerlog.lock"
    lock_path.write_text("", encoding="utf-8")
    assert is_legacy_locked(legacy_dir, retry_delay=0)

    # Stale lockfile with dead PID is NOT locked and file is untouched.
    local_host = QSysInfo.machineHostName()
    lock_path.write_text(f"99999999\nPowerlog\n{local_host}\n", encoding="utf-8")
    before = lock_path.read_text(encoding="utf-8")
    assert not is_legacy_locked(legacy_dir, retry_delay=0)
    assert lock_path.read_text(encoding="utf-8") == before

    # Recycled PID whose executable doesn't match appname is NOT locked.
    monkeypatch.setattr("nonius.migration._pid_is_running", lambda pid, expected_appname="": False)
    lock_path.write_text(f"4242\nPowerlog\n{local_host}\n", encoding="utf-8")
    assert not is_legacy_locked(legacy_dir, retry_delay=0)


def test_migration_resilience_on_malformed_json_nan_n2_p95_and_long_intervals(tmp_path):
    legacy_dir = tmp_path / "Powerlog"
    day = datetime(2026, 12, 26, 0, 0, tzinfo=UTC)
    lower, _ = day_bounds(day.date(), UTC)
    sig = '[["PCPUPKG"],0.0]'
    # Include: duplicate timestamps in same minute (n=2 -> R-7 P95 = 78.0, NOT 40.0),
    # NaN / bool values in components JSON, and a 300s interval straddling midnight.
    extra_samples = [
        (lower + 10.0, 40.0, '{"PCPUPKG": 40.0, "BADNAN": NaN, "BADBOOL": true}', sig),
        (lower + 40.0, 80.0, '{"PCPUPKG": 80.0}', sig),
    ]
    extra_intervals = [(lower - 240.0, lower + 60.0, 100.0, 100.0)]
    _create_legacy_powerlog_db(
        legacy_dir,
        (day + timedelta(hours=10)).timestamp(),
        extra_samples=extra_samples,
        extra_intervals=extra_intervals,
    )

    store = Store(tmp_path / "Nonius" / "nonius.sqlite3")
    try:
        res = migrate_from_powerlog(
            store, legacy_dir, now_ts=int((day + timedelta(hours=11)).timestamp())
        )
        assert res.status == "completed"
        catalog = store.load_sensors()
        assert ("pwr", "BADNAN") not in catalog
        assert ("pwr", "BADBOOL") not in catalog
        cpu_key = catalog[("pwr", "PCPUPKG")].sensor_key
        p95_row = store.db.execute(
            "SELECT p95_val FROM rollup_1m WHERE sensor_key = ? AND bucket_ts = ?",
            (cpu_key, int(lower)),
        ).fetchone()
        assert p95_row is not None
        assert p95_row[0] == pytest.approx(78.0)
        # 300s midnight-straddling interval updates max_interval_seconds accurately.
        assert store.max_interval_seconds() == pytest.approx(300.0)
        assert store.daily(day.date(), UTC).recorded_seconds >= 60.0
    finally:
        store.close()


@pytest.mark.parametrize(
    "bad_prefs",
    [
        {"tariff": None},
        {"sensor_ids": "PCPUPKG"},
        {"overhead_watts": None},
        {"close_to_tray": "false"},
    ],
)
def test_migration_handles_malformed_legacy_preferences_without_crashing(tmp_path, bad_prefs):
    legacy_dir = tmp_path / "Powerlog"
    base = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
    _create_legacy_powerlog_db(legacy_dir, base.timestamp(), prefs=bad_prefs)
    store = Store(tmp_path / "Nonius" / "nonius.sqlite3")
    try:
        res = migrate_from_powerlog(store, legacy_dir)
        assert res.status == "failed"
    finally:
        store.close()


def test_migration_rejects_unsupported_schema_version(tmp_path):
    legacy_dir = tmp_path / "Powerlog"
    base = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
    _create_legacy_powerlog_db(legacy_dir, base.timestamp(), schema_version=2)
    store = Store(tmp_path / "Nonius" / "nonius.sqlite3")
    try:
        res = migrate_from_powerlog(store, legacy_dir)
        assert res.status == "failed"
        assert "schema version" in res.message
    finally:
        store.close()


def test_migration_skips_non_empty_target(tmp_path):
    legacy_dir = tmp_path / "Powerlog"
    base = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
    _create_legacy_powerlog_db(legacy_dir, base.timestamp())
    store = Store(tmp_path / "Nonius" / "nonius.sqlite3")
    try:
        with store.db:
            store.db.execute(
                "INSERT INTO power_samples VALUES (?, 50.0, '{}', 'sig')",
                ((base + timedelta(hours=1)).timestamp(),),
            )
        res = migrate_from_powerlog(store, legacy_dir)
        assert res.status == "target_not_empty"
    finally:
        store.close()
