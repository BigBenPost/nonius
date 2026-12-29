import sqlite3
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from nonius.aida64 import SensorReading, SourceError
from nonius.ring_buffer import MinuteAggregate
from nonius.storage import (
    PowerRecorder,
    Settings,
    Store,
    day_bounds,
    read_max_interval_seconds,
)


def _pwr(sid: str, watts: float, label: str | None = None) -> SensorReading:
    return SensorReading("pwr", sid, label or sid, watts, "W", "power")


def _temp(sid: str, celsius: float, label: str | None = None) -> SensorReading:
    return SensorReading("temp", sid, label or sid, celsius, "°C", "thermals")


@pytest.fixture
def store(tmp_path):
    result = Store(tmp_path / "nonius.sqlite3")
    result.save_settings(Settings(energy_sensor_ids=("CPU",)))
    yield result
    result.close()


def test_one_hour_constant_power(store):
    recorder = PowerRecorder(store)
    start = datetime(2026, 12, 20, 8, tzinfo=UTC)
    for minute in range(61):
        recorder.record([_pwr("CPU", 100.0)], start + timedelta(minutes=minute))
    total = store.daily(start.date(), UTC)
    assert total.kwh == pytest.approx(0.1)
    assert total.recorded_seconds == 3600
    assert total.peak_watts == 100.0


def test_variable_power_and_midnight_split(store):
    recorder = PowerRecorder(store)
    start = datetime(2026, 12, 20, 23, 59, 30, tzinfo=UTC)
    recorder.record([_pwr("CPU", 0.0)], start)
    recorder.record([_pwr("CPU", 120.0)], start + timedelta(minutes=1))
    before = store.daily(start.date(), UTC)
    after = store.daily(start.date() + timedelta(days=1), UTC)
    assert before.kwh == pytest.approx(0.00025)
    assert after.kwh == pytest.approx(0.00075)
    assert before.recorded_seconds == after.recorded_seconds == 30
    assert before.kwh + after.kwh == pytest.approx(0.001)


@pytest.mark.parametrize("gap", [91, 3600, 86400])
def test_sleep_gaps_are_not_billed(store, gap):
    recorder = PowerRecorder(store)
    start = datetime(2026, 12, 20, 8, tzinfo=UTC)
    sensors = [_pwr("CPU", 100.0)]
    recorder.record(sensors, start)
    recorder.record(sensors, start + timedelta(seconds=gap))
    assert store.db.execute("SELECT COUNT(*) FROM power_intervals").fetchone()[0] == 0
    recorder.record(sensors, start + timedelta(seconds=gap + 60))
    assert store.db.execute("SELECT COUNT(*) FROM power_intervals").fetchone()[0] == 1


def test_missing_selected_sensor_never_uses_partial_total(store):
    store.save_settings(Settings(energy_sensor_ids=("CPU", "GPU")))
    recorder = PowerRecorder(store)
    now = datetime(2026, 12, 20, 8, tzinfo=UTC)
    both = [_pwr("CPU", 50.0), _pwr("GPU", 150.0)]
    recorder.record(both, now)
    with pytest.raises(SourceError, match="GPU"):
        recorder.record(both[:1], now + timedelta(minutes=1))
    recorder.record(both, now + timedelta(minutes=2))
    assert store.daily(now.date(), UTC).recorded_seconds == 0
    assert store.db.execute("SELECT COUNT(*) FROM power_samples").fetchone()[0] == 2


def test_manual_break_and_config_change_do_not_bridge(store):
    recorder = PowerRecorder(store)
    now = datetime(2026, 12, 20, 8, tzinfo=UTC)
    sensors = [_pwr("CPU", 60.0)]
    recorder.record(sensors, now)
    recorder.break_chain()
    recorder.record(sensors, now + timedelta(minutes=1))
    store.save_settings(Settings(energy_sensor_ids=("CPU",), overhead_watts=40.0))
    recorder.record(sensors, now + timedelta(minutes=2))
    recorder.record(sensors, now + timedelta(minutes=3))
    total = store.daily(now.date(), UTC)
    assert total.recorded_seconds == 60
    assert total.kwh == pytest.approx(100.0 / 60000.0)


def test_tariff_change_and_id_reorder_do_not_break_energy(store):
    recorder = PowerRecorder(store)
    now = datetime(2026, 12, 20, 8, tzinfo=UTC)
    store.save_settings(Settings(energy_sensor_ids=("CPU", "GPU"), tariff=0.6))
    sensors = [_pwr("CPU", 60.0), _pwr("GPU", 40.0)]
    recorder.record(sensors, now)
    store.save_settings(Settings(energy_sensor_ids=("GPU", "CPU"), tariff=1.2))
    recorder.record(sensors, now + timedelta(seconds=60))
    assert store.daily(now.date(), UTC).recorded_seconds == 60


def test_restart_retains_history_but_does_not_fill_downtime(tmp_path):
    path = tmp_path / "history.sqlite3"
    now = datetime(2026, 12, 20, 8, tzinfo=UTC)
    sensors = [_pwr("CPU", 100.0)]
    first_store = Store(path)
    first_store.save_settings(Settings(energy_sensor_ids=("CPU",)))
    first = PowerRecorder(first_store)
    first.record(sensors, now)
    first.record(sensors, now + timedelta(minutes=1))
    first_store.close()

    reopened = Store(path)
    try:
        PowerRecorder(reopened).record(sensors, now + timedelta(minutes=2))
        assert reopened.daily(now.date(), UTC).recorded_seconds == 60
        assert reopened.load_settings().energy_sensor_ids == ("CPU",)
    finally:
        reopened.close()


def test_clock_rollback_cannot_double_count(store):
    sensors = [_pwr("CPU", 100.0)]
    now = datetime(2026, 12, 20, 8, tzinfo=UTC)
    recorder = PowerRecorder(store)
    recorder.record(sensors, now)
    recorder.record(sensors, now + timedelta(minutes=1))
    with pytest.raises(SourceError, match="backward"):
        recorder.record(sensors, now - timedelta(minutes=2))
    recorder = PowerRecorder(store)
    with pytest.raises(SourceError, match="backward"):
        recorder.record(sensors, now + timedelta(seconds=30))
    recorder.record(sensors, now + timedelta(minutes=2))
    assert store.daily(now.date(), UTC).recorded_seconds == 60


def test_zero_power_is_valid_but_empty_selection_is_not(store):
    recorder = PowerRecorder(store)
    now = datetime(2026, 12, 20, 8, tzinfo=UTC)
    recorder.record([_pwr("CPU", 0.0)], now)
    recorder.record([_pwr("CPU", 0.0)], now + timedelta(seconds=60))
    assert store.daily(now.date(), UTC).kwh == 0.0
    assert store.daily(now.date(), UTC).recorded_seconds == 60.0
    store.save_settings(Settings())
    with pytest.raises(SourceError, match="Select power sensors"):
        recorder.record([_pwr("CPU", 100.0)], now + timedelta(minutes=2))


@pytest.mark.parametrize("watts", [-1.0, float("inf"), float("nan")])
def test_invalid_power_does_not_enter_database(store, watts):
    with pytest.raises(SourceError):
        PowerRecorder(store).record([_pwr("CPU", watts)], datetime.now(UTC))
    assert store.db.execute("SELECT COUNT(*) FROM power_samples").fetchone()[0] == 0


def test_overflowing_total_does_not_enter_database(store):
    store.save_settings(Settings(energy_sensor_ids=("CPU", "GPU")))
    with pytest.raises(SourceError, match="combined power"):
        PowerRecorder(store).record(
            [_pwr("CPU", 1e308), _pwr("GPU", 1e308)],
            datetime.now(UTC),
        )
    assert store.db.execute("SELECT COUNT(*) FROM power_samples").fetchone()[0] == 0


def test_naive_timestamp_breaks_chain_and_rejects(store):
    recorder = PowerRecorder(store)
    now = datetime(2026, 12, 20, 8, tzinfo=UTC)
    recorder.record([_pwr("CPU", 100.0)], now)
    assert recorder.previous is not None
    with pytest.raises(ValueError, match="timezone-aware"):
        recorder.record([_pwr("CPU", 100.0)], datetime(2026, 12, 20, 8, 1))
    assert recorder.previous is None


def test_signature_normalizes_equivalent_numeric_overhead():
    assert (
        Settings(energy_sensor_ids=("CPU",), overhead_watts=0).signature
        == Settings(energy_sensor_ids=("CPU",), overhead_watts=0.0).signature
    )


@pytest.mark.parametrize("day,hours", [(date(2026, 3, 8), 23), (date(2026, 11, 1), 25)])
def test_dst_local_day_boundaries(day, hours):
    lower, upper = day_bounds(day, ZoneInfo("America/New_York"))
    assert upper - lower == hours * 3600


def test_daily_cache_invalidates_both_sides_of_midnight_and_timezone(store):
    recorder = PowerRecorder(store)
    start = datetime(2026, 12, 20, 23, 59, 30, tzinfo=UTC)
    next_day = start.date() + timedelta(days=1)
    tokyo = ZoneInfo("Asia/Tokyo")
    assert store.daily(start.date(), UTC).kwh == 0.0
    assert store.daily(next_day, UTC).kwh == 0.0
    assert store.daily(next_day, tokyo).kwh == 0.0
    sensors = [_pwr("CPU", 100.0)]
    recorder.record(sensors, start)
    recorder.record(sensors, start + timedelta(seconds=60))
    assert store.daily(start.date(), UTC).recorded_seconds == 30.0
    assert store.daily(next_day, UTC).recorded_seconds == 30.0
    assert store.daily(next_day, tokyo).recorded_seconds == 60.0
    queries = []
    store.db.set_trace_callback(queries.append)
    store.daily(start.date(), UTC)
    store.daily(next_day, UTC)
    store.daily(next_day, tokyo)
    store.db.set_trace_callback(None)
    assert queries == []


def test_failed_interval_insert_rolls_back_sample_and_recovers(store):
    recorder = PowerRecorder(store)
    start = datetime(2026, 12, 20, 8, tzinfo=UTC)
    sensors = [_pwr("CPU", 100.0)]
    recorder.record(sensors, start)
    store.db.execute(
        """CREATE TRIGGER fail_interval BEFORE INSERT ON power_intervals
           BEGIN SELECT RAISE(FAIL, 'test interval failure'); END"""
    )
    with pytest.raises(sqlite3.Error, match="interval failure"):
        recorder.record(sensors, start + timedelta(seconds=60))
    assert store.db.execute("SELECT COUNT(*) FROM power_samples").fetchone()[0] == 1
    assert recorder.previous is None
    assert store.daily(start.date(), UTC).recorded_seconds == 0.0
    store.db.execute("DROP TRIGGER fail_interval")
    recorder.record(sensors, start + timedelta(seconds=120))
    assert store.daily(start.date(), UTC).recorded_seconds == 0.0
    recorder.record(sensors, start + timedelta(seconds=180))
    assert store.daily(start.date(), UTC).recorded_seconds == 60.0


def test_wal_pragmas_configured_on_open(tmp_path):
    store = Store(tmp_path / "pragmas.sqlite3")
    try:
        assert store.db.execute("PRAGMA user_version").fetchone()[0] == 2
        assert store.db.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert store.db.execute("PRAGMA synchronous").fetchone()[0] == 1
        assert store.db.execute("PRAGMA journal_size_limit").fetchone()[0] == 4194304
        assert store.db.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert store.db.execute("PRAGMA temp_store").fetchone()[0] == 2
    finally:
        store.close()


def test_settings_and_meta_caches_hit_and_invalidate(store):
    assert store.load_settings() == Settings(energy_sensor_ids=("CPU",))
    queries = []
    store.db.set_trace_callback(queries.append)
    assert store.load_settings() == Settings(energy_sensor_ids=("CPU",))
    store.db.set_trace_callback(None)
    assert queries == []

    # Direct DB write invalidates cache.
    with store.db:
        store.db.execute(
            "INSERT OR REPLACE INTO settings VALUES ('preferences', ?)",
            ('{"energy_sensor_ids":["GPU"],"tariff":1.2,"overhead_watts":0,"close_to_tray":true}',),
        )
    assert store.load_settings() == Settings(energy_sensor_ids=("GPU",), tariff=1.2)

    # set_meta() must invalidate max_interval_seconds cache immediately.
    assert store.max_interval_seconds() == pytest.approx(90.0)
    store.set_meta("meta", {"max_interval_seconds": 360.0})
    assert store.max_interval_seconds() == pytest.approx(360.0)
    assert read_max_interval_seconds(store.db) == pytest.approx(360.0)


def test_midnight_query_honors_custom_max_recorded_interval_seconds(store):
    day = date(2026, 12, 21)
    lower, _ = day_bounds(day, UTC)
    with store.db:
        store.db.execute(
            "INSERT INTO power_intervals VALUES (?, ?, 100.0, 100.0)",
            (lower - 240.0, lower + 60.0),
        )
        store.db.execute(
            "INSERT OR REPLACE INTO settings VALUES ('meta', '{\"max_interval_seconds\": 300.0}')"
        )
    total = store.daily(day, UTC)
    assert total.recorded_seconds == pytest.approx(60.0)
    assert total.kwh == pytest.approx(100.0 * 60.0 / 3_600_000.0)

    # Ensure _update_max_interval_in_tx never shrinks an existing larger persisted bound.
    store._max_interval_cache = None
    with store.db:
        store._update_max_interval_in_tx(120.0, current_bound=90.0)
    assert store.max_interval_seconds() == pytest.approx(300.0)


def test_rollups_1m_merge_exactly_into_15m_and_prune_losslessly(store):
    base = (1_700_000_700 // 900) * 900
    readings = [_temp("TCPUPKG", 65.0), _temp("THDD1", 40.0)]
    catalog = store.upsert_sensors(readings, base)
    key = catalog[("temp", "TCPUPKG")].sensor_key
    disabled_key = catalog[("temp", "THDD1")].sensor_key
    store.update_sensor_preferences([(disabled_key, False, False, "Disabled SSD")])

    aggs = [
        MinuteAggregate(("temp", "TCPUPKG"), base, 50.0, 70.0, 600.0, 10, 69.0),
        MinuteAggregate(("temp", "TCPUPKG"), base + 60, 55.0, 80.0, 1400.0, 20, 78.0),
        MinuteAggregate(("temp", "THDD1"), base, 39.0, 41.0, 400.0, 10, 41.0),
        MinuteAggregate(("temp", "TCPUPKG"), base + 40 * 86400, 60.0, 62.0, 610.0, 10, 62.0),
    ]
    store.flush_rollups(aggs, readings=readings, now_ts=base + 40 * 86400)
    # Disabled sensor was excluded from rollups.
    assert (
        store.db.execute(
            "SELECT COUNT(*) FROM rollup_1m WHERE sensor_key = ?", (disabled_key,)
        ).fetchone()[0]
        == 0
    )

    # Disjoint partial flush into the same 1m bucket merges into both 1m and 15m cleanly.
    store.flush_rollups(
        [MinuteAggregate(("temp", "TCPUPKG"), base, 48.0, 72.0, 300.0, 5, 71.0)],
        now_ts=base + 40 * 86400,
    )
    tier_15m, res_15m = store.query_rollups([key], base, base + 900, prefer_15m=True)
    assert tier_15m == "15m"
    pt = res_15m[key][0]
    assert pt.min_val == 48.0
    assert pt.max_val == 80.0
    assert pt.sample_count == 35
    assert pt.avg_val == pytest.approx(2300.0 / 35.0)
    assert pt.p95_val is None

    deleted = store.prune_old_rollups(now_ts=base + 40 * 86400, retention_days=30)
    assert deleted == 2
    _, after_prune = store.query_rollups([key], base, base + 900, prefer_15m=True)
    assert len(after_prune[key]) == 1
    assert after_prune[key][0].max_val == 80.0


def test_query_rollups_day1_stays_1m_and_uses_indexed_pk_seeks(store):
    # Fresh Day 1 install starting mid-15m-slot at 10:05 UTC (well after 00:00).
    day_start = int(datetime(2026, 12, 26, 0, 0, tzinfo=UTC).timestamp())
    first_bucket = int(datetime(2026, 12, 26, 10, 5, tzinfo=UTC).timestamp())
    readings = [_temp("TCPUPKG", 65.0)]
    catalog = store.upsert_sensors(readings, first_bucket)
    key = catalog[("temp", "TCPUPKG")].sensor_key
    aggs = [
        MinuteAggregate(("temp", "TCPUPKG"), first_bucket + i * 60, 60.0, 70.0, 650.0, 10, 69.0)
        for i in range(20)
    ]
    store.flush_rollups(aggs, readings=readings, now_ts=first_bucket + 1200)

    traced: list[str] = []
    store.db.set_trace_callback(traced.append)
    # Day 1 Today [00:00, 11:00) AND Days 1-6 7d window must stay on '1m'!
    tier_today, res_today = store.query_rollups([key], day_start, first_bucket + 3600)
    tier_7d, _ = store.query_rollups([key], day_start - 6 * 86400, first_bucket + 3600)
    store.db.set_trace_callback(None)

    assert tier_today == "1m"
    assert tier_7d == "1m"
    assert len(res_today[key]) == 20

    # Every query on rollup_1m/rollup_15m must use an indexed PK seek predicate (no full scan).
    for sql in traced:
        if "rollup_1m" not in sql and "rollup_15m" not in sql:
            continue
        plan = [r[3] for r in store.db.execute(f"EXPLAIN QUERY PLAN {sql}").fetchall()]
        assert not any("SCAN" in step for step in plan), f"Unexpected scan: {sql} -> {plan}"
        assert any("SEARCH" in step and "PRIMARY KEY (" in step for step in plan), (
            f"Missing PK seek predicate: {sql} -> {plan}"
        )


def test_query_rollups_falls_back_when_pruned_or_empty_1m_and_respects_half_open_end(store):
    day1 = date(2026, 11, 20)
    day2 = date(2026, 11, 21)
    lower1, upper1 = day_bounds(day1, UTC)
    lower2, upper2 = day_bounds(day2, UTC)
    readings = [_temp("TCPUPKG", 65.0)]
    catalog = store.upsert_sensors(readings, int(lower1))
    key = catalog[("temp", "TCPUPKG")].sensor_key

    # Seed buckets on day1 (10:00..10:09) and exact midnight of day2 (00:00).
    t_mid = int(lower1 + 10 * 3600)
    aggs = [
        MinuteAggregate(("temp", "TCPUPKG"), t_mid + i * 60, 50.0, 60.0, 550.0, 10, 59.0)
        for i in range(10)
    ] + [
        MinuteAggregate(("temp", "TCPUPKG"), int(lower2), 70.0, 80.0, 750.0, 10, 79.0),
    ]
    store.flush_rollups(aggs, readings=readings, now_ts=int(lower2 + 60))

    # Half-open [lower1, upper1) must NOT bleed day2's 00:00 bucket into day1!
    tier, res = store.query_rollups([key], lower1, upper1)
    assert tier == "1m"
    assert all(pt.bucket_ts < int(upper1) for pt in res[key])
    assert len(res[key]) == 10

    # Explicit end_inclusive=True includes bucket_ts == upper1.
    _, res_inc = store.query_rollups([key], lower1, upper1, end_inclusive=True)
    assert len(res_inc[key]) == 11

    # Prune mid-slot (drop 10:00..10:04, keep 10:05..10:09 + day2) -> day1 falls back to 15m!
    with store.db:
        store.db.execute(
            "DELETE FROM rollup_1m WHERE sensor_key = ? AND bucket_ts < ?",
            (key, t_mid + 5 * 60),
        )
    tier_partial, res_partial = store.query_rollups([key], lower1, upper1)
    assert tier_partial == "15m"
    assert len(res_partial[key]) == 1
    assert res_partial[key][0].sample_count == 100

    # Empty rollup_1m completely (PC off > retention) -> day2 still served from rollup_15m!
    store.prune_old_rollups(now_ts=int(upper2 + 40 * 86400), retention_days=30)
    assert store.db.execute("SELECT COUNT(*) FROM rollup_1m").fetchone()[0] == 0
    tier_empty, res_empty = store.query_rollups([key], lower2, upper2)
    assert tier_empty == "15m"
    assert len(res_empty[key]) == 1
    assert res_empty[key][0].max_val == 80.0


def test_day_peak_temps_batches_and_preserves_disabled_sensors(store):
    d1, d2, d3 = date(2026, 12, 18), date(2026, 12, 19), date(2026, 12, 20)
    l1, _ = day_bounds(d1, UTC)
    l3, _ = day_bounds(d3, UTC)
    readings = [_temp("TCPUPKG", 70.0), _temp("TGPU1DIO", 85.0)]
    catalog = store.upsert_sensors(readings, int(l1))
    gpu_key = catalog[("temp", "TGPU1DIO")].sensor_key
    aggs = [
        MinuteAggregate(("temp", "TCPUPKG"), int(l1 + 3600), 50.0, 72.0, 600.0, 10, 71.0),
        MinuteAggregate(("temp", "TGPU1DIO"), int(l1 + 3600), 60.0, 88.5, 700.0, 10, 87.0),
        MinuteAggregate(("temp", "TCPUPKG"), int(l3 + 3600), 55.0, 76.0, 620.0, 10, 75.0),
    ]
    store.flush_rollups(aggs, readings=readings, now_ts=int(l3 + 3660))
    # Disable GPU sensor later: historical peaks must remain intact!
    store.update_sensor_preferences([(gpu_key, False, False, "")])

    queries = []
    store.db.set_trace_callback(queries.append)
    peaks = store.day_peak_temps([d1, d2, d3], zone=UTC)
    store.db.set_trace_callback(None)
    assert peaks == {d1: pytest.approx(88.5), d2: None, d3: pytest.approx(76.0)}
    assert store.day_peak_temp(d1, UTC) == pytest.approx(88.5)
    # Single batched rollup_15m query across all requested days.
    assert sum("rollup_15m" in q for q in queries) == 1


def test_two_pass_auto_pinning_and_unarchiving(store):
    base = 1_700_000_000
    readings = [
        _temp("TCORE0", 50.0),
        _temp("TCORE1", 51.0),
        _temp("TCPUPKG", 65.0),
        _temp("TGPU1DIO", 60.0),
        _temp("TGPU1HOT", 70.0),
        _temp("THDD1", 40.0),
        SensorReading("volt", "VUNK1", "Rail 1", 1.1, "V", "voltages"),
        SensorReading("volt", "VUNK2", "Rail 2", 1.2, "V", "voltages"),
        SensorReading("volt", "VUNK3", "Rail 3", 1.3, "V", "voltages"),
    ]
    catalog = store.upsert_sensors(readings, base)
    # DEFAULT_PINNED_IDS win over earlier non-default TCORE*, capped at 3 per group.
    pinned_thermals = {
        m.sensor_id for m in catalog.values() if m.ui_group == "thermals" and m.pinned
    }
    assert pinned_thermals == {"TCPUPKG", "TGPU1DIO", "TGPU1HOT"}
    # Unrecognized group gets fallback auto-pinning capped at 2.
    pinned_volts = {m.sensor_id for m in catalog.values() if m.ui_group == "voltages" and m.pinned}
    assert pinned_volts == {"VUNK1", "VUNK2"}

    # Archive stale sensor, then confirm it immediately un-archives upon returning.
    store.mark_missing_archived({("temp", "TCPUPKG")}, stale_before_ts=base + 10)
    assert store.load_sensors()[("temp", "TGPU1DIO")].archived is True
    store.upsert_sensors([_temp("TGPU1DIO", 62.0)], base + 20)
    assert store.load_sensors()[("temp", "TGPU1DIO")].archived is False


def test_newer_v1_negative_and_foreign_databases_preserved_and_rejected(tmp_path, monkeypatch):
    future = tmp_path / "future.sqlite3"
    with sqlite3.connect(future) as db:
        db.execute("PRAGMA user_version=99")
    with pytest.raises(ValueError, match="upgrade"):
        Store(future)
    with sqlite3.connect(future) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 99

    v1 = tmp_path / "v1.sqlite3"
    with sqlite3.connect(v1) as db:
        db.execute("PRAGMA user_version=1")
    with pytest.raises(ValueError, match="Powerlog v1"):
        Store(v1)

    neg = tmp_path / "neg.sqlite3"
    with sqlite3.connect(neg) as db:
        db.execute("PRAGMA user_version=-5")
    with pytest.raises(ValueError, match="Unsupported database schema version"):
        Store(neg)

    # Foreign/incompatible version=0 DB must fail WITHOUT mutating WAL, tables, or user_version,
    # and must close the SQLite connection on initialization failure.
    broken = tmp_path / "broken.sqlite3"
    with sqlite3.connect(broken) as db:
        db.execute("CREATE TABLE power_intervals (incompatible TEXT)")
    connect = sqlite3.connect
    connections: list[sqlite3.Connection] = []

    def track(*args, **kwargs):
        conn = connect(*args, **kwargs)
        connections.append(conn)
        return conn

    monkeypatch.setattr("nonius.storage.sqlite3.connect", track)
    with pytest.raises(sqlite3.Error):
        Store(broken)
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connections[0].execute("SELECT 1")
    with connect(broken) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0
        assert db.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal"
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert tables == {"power_intervals"}

    foreign = tmp_path / "foreign.sqlite3"
    with connect(foreign) as db:
        db.execute("CREATE TABLE unrelated_app (x TEXT)")
    with pytest.raises(ValueError, match="Incompatible SQLite database"):
        Store(foreign)
    with connect(foreign) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert tables == {"unrelated_app"}


@pytest.mark.parametrize(
    "kwargs",
    [
        {"energy_sensor_ids": ("CPU", "CPU")},
        {"tariff": -1},
        {"tariff": float("nan")},
        {"tariff": True},
        {"overhead_watts": -1},
        {"overhead_watts": float("inf")},
        {"overhead_watts": False},
        {"poll_interval_seconds": 0},
        {"poll_interval_seconds": True},
        {"ring_window_minutes": 30},
        {"retention_days_1m": 2},
        {"retention_days_1m": True},
        {"source_temp_unit": "K"},
        {"close_to_tray": "false"},
        {"onboarding_dismissed": "no"},
        {"theme": "sepia"},
        {"theme": 123},
    ],
)
def test_invalid_settings_rejected(kwargs):
    with pytest.raises(ValueError):
        Settings(**kwargs)


@pytest.mark.parametrize(
    "raw_json",
    [
        "not-json",
        "[]",
        '{"close_to_tray": "false"}',
        '{"poll_interval_seconds": 2.9}',
        '{"poll_interval_seconds": true}',
        '{"tariff": null}',
        '{"energy_sensor_ids": "CPU"}',
    ],
)
def test_corrupt_settings_json_rejected(store, raw_json):
    with store.db:
        store.db.execute("INSERT OR REPLACE INTO settings VALUES ('preferences', ?)", (raw_json,))
    with pytest.raises(ValueError, match="Unable to read preferences"):
        store.load_settings()


def test_query_total_power_aggregates_and_uses_indexed_pk_seek(store):
    base = int(datetime(2026, 12, 20, 10, 0, tzinfo=UTC).timestamp())
    # Seed power_samples directly (including multiple samples in one minute + next-day boundary)
    # to mirror both live and migrated Powerlog history.
    with store.db:
        store.db.executemany(
            "INSERT INTO power_samples VALUES (?, ?, ?, ?)",
            [
                (float(base + 10), 100.0, '{"CPU":100.0}', "sig"),
                (float(base + 40), 140.0, '{"CPU":140.0}', "sig"),
                (float(base + 65), 160.0, '{"CPU":160.0}', "sig"),
                (float(base + 900), 200.0, '{"CPU":200.0}', "sig"),
            ],
        )

    traced: list[str] = []
    store.db.set_trace_callback(traced.append)
    tier_1m, pts_1m = store.query_total_power(base, base + 900, preferred="1m")
    tier_inc, pts_inc = store.query_total_power(
        base, base + 900, preferred="1m", end_inclusive=True
    )
    tier_15m, pts_15m = store.query_total_power(base, base + 1800, preferred="15m")
    tier_auto_15m, _ = store.query_total_power(base, base + 20 * 86400, preferred="1m")
    store.db.set_trace_callback(None)

    assert tier_1m == "1m"
    assert len(pts_1m) == 2  # ts == base + 900 excluded under half-open [start, end)
    assert pts_1m[0].bucket_ts == base
    assert pts_1m[0].min_val == 100.0
    assert pts_1m[0].max_val == 140.0
    assert pts_1m[0].avg_val == pytest.approx(120.0)
    assert pts_1m[0].sample_count == 2
    assert pts_1m[0].p95_val == pytest.approx(138.0)

    assert tier_inc == "1m"
    assert len(pts_inc) == 3

    assert tier_15m == "15m"
    assert len(pts_15m) == 2
    assert pts_15m[0].bucket_ts == base
    assert pts_15m[0].min_val == 100.0
    assert pts_15m[0].max_val == 160.0
    assert pts_15m[0].avg_val == pytest.approx(400.0 / 3.0)
    assert pts_15m[0].sample_count == 3
    assert pts_15m[0].p95_val is None
    assert tier_auto_15m == "15m"

    assert traced
    for sql in traced:
        if "power_samples" not in sql:
            continue
        plan = [r[3] for r in store.db.execute(f"EXPLAIN QUERY PLAN {sql}").fetchall()]
        assert not any("SCAN" in step for step in plan), f"Unexpected scan: {sql} -> {plan}"
        assert any("SEARCH" in step and "sqlite_autoindex_power_samples_" in step for step in plan)
