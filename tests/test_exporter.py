import csv
import json
from datetime import UTC, date, datetime, timedelta

import pytest

from nonius.aida64 import SensorReading
from nonius.domains import TOTAL_POWER_KEY, TOTAL_POWER_LABEL, TOTAL_POWER_SENSOR_ID
from nonius.exporter import ExportWorker, export_daily_energy_csv, export_telemetry_file
from nonius.ring_buffer import MinuteAggregate
from nonius.storage import PowerRecorder, Settings, Store, day_bounds


@pytest.fixture
def populated_store(tmp_path):
    store = Store(tmp_path / "export.sqlite3")
    store.save_settings(Settings(energy_sensor_ids=("PCPUPKG",), tariff=0.6))
    start = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
    readings = [
        SensorReading("temp", "TCPUPKG", "CPU Package", 72.0, "°C", "thermals"),
        SensorReading("pwr", "PCPUPKG", "CPU Package", 60.0, "W", "power"),
    ]
    catalog = store.upsert_sensors(readings, int(start.timestamp()))
    rec = PowerRecorder(store)
    aggs = []
    for i in range(5):
        at = start + timedelta(minutes=i)
        rec.record(readings, at)
        bts = (int(at.timestamp()) // 60) * 60
        aggs.append(MinuteAggregate(("temp", "TCPUPKG"), bts, 68.0, 76.0, 720.0, 10, 75.0))
        aggs.append(MinuteAggregate(("pwr", "PCPUPKG"), bts, 55.0, 65.0, 600.0, 10, 64.0))
    store.flush_rollups(aggs, readings=readings, now_ts=int(start.timestamp()) + 300)
    yield store, start, catalog
    store.close()


def test_export_daily_energy_csv_uses_utf8_bom_and_english_headers(populated_store, tmp_path):
    store, start, _ = populated_store
    out = tmp_path / "energy.csv"
    count = export_daily_energy_csv(
        store.path, out, end_day=start.date(), days=3, tariff=0.6, zone=UTC
    )
    assert count == 3
    raw = out.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    with out.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.reader(stream))
    assert rows[0] == [
        "Date",
        "Energy_kWh",
        "Estimated_Cost_RMB",
        "Recorded_Minutes",
        "Peak_W",
        "Tariff_RMB_per_kWh",
    ]
    assert rows[1][1] == ""
    assert float(rows[-1][1]) == pytest.approx(60.0 * 240.0 / 3_600_000.0)


def test_export_telemetry_csv_and_json_over_readonly_wal(populated_store, tmp_path):
    store, start, catalog = populated_store
    keys = [catalog[("temp", "TCPUPKG")].sensor_key, catalog[("pwr", "PCPUPKG")].sensor_key]
    csv_out = tmp_path / "telemetry.csv"
    written = export_telemetry_file(
        store.path,
        csv_out,
        fmt="csv",
        resolution="1m",
        sensor_keys=keys,
        start_ts=start.timestamp() - 60,
        end_ts=start.timestamp() + 600,
    )
    assert written == 10
    assert csv_out.read_bytes().startswith(b"\xef\xbb\xbf")

    json_out = tmp_path / "telemetry.json"
    written_j = export_telemetry_file(
        store.path,
        json_out,
        fmt="json",
        resolution="15m",
        sensor_keys=keys,
        start_ts=start.timestamp() - 900,
        end_ts=start.timestamp() + 900,
    )
    assert written_j == 2
    data = json.loads(json_out.read_text(encoding="utf-8"))
    assert data["resolution"] == "15m"
    assert len(data["sensors"]) == 2
    assert len(data["sensors"][0]["points"]) == 1


def test_export_handles_windows_special_path_characters(tmp_path):
    # Path containing spaces, '#', '%', and non-ASCII characters must work over SQLite URI.
    special_dir = tmp_path / "Bench #1 100% caf\u00e9"
    store = Store(special_dir / "nonius.sqlite3")
    try:
        store.save_settings(Settings(energy_sensor_ids=("PCPUPKG",)))
        start = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
        readings = [SensorReading("pwr", "PCPUPKG", "CPU Package", 50.0, "W", "power")]
        catalog = store.upsert_sensors(readings, int(start.timestamp()))
        rec = PowerRecorder(store)
        rec.record(readings, start)
        rec.record(readings, start + timedelta(minutes=1))
        store.flush_rollups(
            [
                MinuteAggregate(
                    ("pwr", "PCPUPKG"), int(start.timestamp()), 48.0, 52.0, 500.0, 10, 51.0
                )
            ],
            readings=readings,
            now_ts=int(start.timestamp()) + 60,
        )

        daily_out = special_dir / "daily.csv"
        assert (
            export_daily_energy_csv(store.path, daily_out, end_day=start.date(), days=1, zone=UTC)
            == 1
        )

        tel_out = special_dir / "tel.json"
        written = export_telemetry_file(
            store.path,
            tel_out,
            fmt="json",
            resolution="1m",
            sensor_keys=[catalog[("pwr", "PCPUPKG")].sensor_key],
            start_ts=start.timestamp() - 60,
            end_ts=start.timestamp() + 120,
        )
        assert written == 1
        assert json.loads(tel_out.read_text(encoding="utf-8"))["resolution"] == "1m"
    finally:
        store.close()


def test_export_pruned_custom_day_falls_back_to_15m_and_excludes_next_midnight(tmp_path):
    store = Store(tmp_path / "pruned.sqlite3")
    try:
        day1 = date(2026, 11, 15)
        day2 = date(2026, 11, 16)
        l1, u1 = day_bounds(day1, UTC)
        l2, _ = day_bounds(day2, UTC)
        readings = [SensorReading("temp", "TCPUPKG", "CPU Package", 65.0, "°C", "thermals")]
        catalog = store.upsert_sensors(readings, int(l1))
        key = catalog[("temp", "TCPUPKG")].sensor_key
        store.flush_rollups(
            [
                MinuteAggregate(("temp", "TCPUPKG"), int(l1 + 3600), 60.0, 70.0, 650.0, 10, 69.0),
                MinuteAggregate(("temp", "TCPUPKG"), int(l2), 80.0, 90.0, 850.0, 10, 89.0),
            ],
            readings=readings,
            now_ts=int(l2 + 60),
        )
        # Prune all 1m rows so only rollup_15m remains.
        store.prune_old_rollups(now_ts=int(l2 + 40 * 86400), retention_days=30)

        csv_out = tmp_path / "pruned.csv"
        written = export_telemetry_file(
            store.path,
            csv_out,
            fmt="csv",
            resolution="1m",
            sensor_keys=[key],
            start_ts=l1,
            end_ts=u1,
        )
        assert written == 1  # day2's 00:00 bucket excluded!
        with csv_out.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream))
        assert rows[0][7] == "P95_Archived"
        assert rows[1][7] == ""

        json_out = tmp_path / "pruned.json"
        written_j = export_telemetry_file(
            store.path,
            json_out,
            fmt="json",
            resolution="1m",
            sensor_keys=[key],
            start_ts=l1,
            end_ts=u1,
        )
        assert written_j == 1
        payload = json.loads(json_out.read_text(encoding="utf-8"))
        assert payload["resolution"] == "15m"
        assert len(payload["sensors"][0]["points"]) == 1
    finally:
        store.close()


def test_live_export_csv_and_unified_json_schema_and_formula_neutralization(tmp_path):
    store = Store(tmp_path / "live.sqlite3")
    try:
        t0 = datetime(2026, 12, 26, 12, 0, tzinfo=UTC).timestamp()
        ring_series = [
            {
                "category": "volt",
                "sensor_id": "-12V",
                "name": '=SUM(A1), "Rail"\nLine2',
                "unit": "V",
                "points": [(t0, -12.05), (t0 + 2.0, -12.1)],
            },
            {
                "category": "volt",
                "sensor_id": "+12V",
                "name": "+12V Rail",
                "unit": "V",
                "points": [(t0, 12.04)],
            },
        ]

        # Missing ring_series must raise ValueError instead of falling through to rollup_1m.
        with pytest.raises(ValueError, match="ring_series"):
            export_telemetry_file(
                store.path,
                tmp_path / "bad.csv",
                fmt="csv",
                resolution="live",
                sensor_keys=[],
                start_ts=t0,
                end_ts=t0 + 10.0,
            )

        csv_out = tmp_path / "live.csv"
        count = export_telemetry_file(
            store.path,
            csv_out,
            fmt="csv",
            resolution="live",
            sensor_keys=[],
            start_ts=t0,
            end_ts=t0 + 10.0,
            ring_series=ring_series,
        )
        assert count == 3
        with csv_out.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream))
        # Formula prefixes neutralized on string metadata, but numeric Value stays numeric!
        assert rows[1][2] == "'-12V"
        assert rows[1][3].startswith("'=SUM(A1)")
        assert rows[1][5] == "-12.0500"
        assert rows[3][2] == "'+12V"
        assert rows[3][3] == "'+12V Rail"
        assert rows[3][5] == "12.0400"

        json_out = tmp_path / "live.json"
        count_j = export_telemetry_file(
            store.path,
            json_out,
            fmt="json",
            resolution="live",
            sensor_keys=[],
            start_ts=t0,
            end_ts=t0 + 10.0,
            ring_series=ring_series,
            resolution_label="live_5s",
        )
        assert count_j == 3
        data = json.loads(json_out.read_text(encoding="utf-8"))
        assert data["resolution"] == "live_5s"
        assert data["start_utc"] == datetime.fromtimestamp(t0, UTC).isoformat()
        assert data["end_utc"] == datetime.fromtimestamp(t0 + 10.0, UTC).isoformat()
        first_pt = data["sensors"][0]["points"][0]
        assert first_pt == {
            "timestamp": datetime.fromtimestamp(t0, UTC).isoformat(),
            "value": -12.05,
        }
    finally:
        store.close()


def test_export_daily_energy_csv_falls_back_when_meta_missing_or_corrupt(tmp_path):
    store = Store(tmp_path / "nometa.sqlite3")
    try:
        day = date(2026, 12, 21)
        lower, _ = day_bounds(day, UTC)
        with store.db:
            store.db.execute(
                "INSERT INTO power_intervals VALUES (?, ?, 100.0, 100.0)",
                (lower - 240.0, lower + 60.0),
            )
            store.db.execute(
                "INSERT INTO power_samples VALUES (?, 100.0, '{}', 'sig')",
                (lower + 30.0,),
            )
            store.db.execute("INSERT OR REPLACE INTO settings VALUES ('meta', '[1,2,3]')")
        out = tmp_path / "daily.csv"
        export_daily_energy_csv(store.path, out, end_day=day, days=1, tariff=0.5, zone=UTC)
        with out.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream))
        assert float(rows[1][1]) == pytest.approx(100.0 * 60.0 / 3_600_000.0, abs=1e-6)
        assert float(rows[1][3]) == pytest.approx(1.0)
    finally:
        store.close()


def test_export_worker_runs_cancels_and_reports_errors_atomically(populated_store, tmp_path, qtbot):
    store, start, catalog = populated_store
    key = catalog[("temp", "TCPUPKG")].sensor_key
    out = tmp_path / "bg.csv"
    worker = ExportWorker(
        store.path,
        out,
        {
            "fmt": "csv",
            "resolution": "1m",
            "sensor_keys": [key],
            "start_ts": start.timestamp() - 60,
            "end_ts": start.timestamp() + 600,
        },
    )
    results = []
    worker.completed.connect(lambda p, c: results.append((p, c)))
    with qtbot.waitSignal(worker.completed, timeout=5000):
        worker.start()
    worker.wait(5000)
    assert results == [(str(out), 5)]
    assert out.exists()

    # Pre-cancelled worker preserves existing output, cleans up temp files, and stays silent.
    sentinel = tmp_path / "keep.csv"
    sentinel.write_text("original", encoding="utf-8")
    cancel_worker = ExportWorker(
        store.path,
        sentinel,
        {
            "fmt": "csv",
            "resolution": "1m",
            "sensor_keys": [key],
            "start_ts": start.timestamp() - 60,
            "end_ts": start.timestamp() + 600,
        },
    )
    events: list[str] = []
    cancel_worker.completed.connect(lambda *_: events.append("completed"))
    cancel_worker.failed.connect(lambda *_: events.append("failed"))
    cancel_worker.requestInterruption()
    cancel_worker.run()
    assert events == []
    assert sentinel.read_text(encoding="utf-8") == "original"
    assert not list(tmp_path.glob(".*.tmp"))

    # Error path emits `failed` and leaves no partial output or temp files.
    bad_out = tmp_path / "bad.xml"
    err_worker = ExportWorker(
        store.path,
        bad_out,
        {
            "fmt": "xml",
            "resolution": "1m",
            "sensor_keys": [key],
            "start_ts": start.timestamp() - 60,
            "end_ts": start.timestamp() + 600,
        },
    )
    errors: list[str] = []
    err_worker.failed.connect(errors.append)
    err_worker.run()
    assert len(errors) == 1
    assert "Unsupported export format" in errors[0]
    assert not bad_out.exists()
    assert not list(tmp_path.glob(".*.tmp"))


def test_export_includes_virtual_total_power_in_csv_json_and_live(populated_store, tmp_path):
    store, start, catalog = populated_store
    temp_key = catalog[("temp", "TCPUPKG")].sensor_key

    # DB rollup CSV with include_total_power=True alongside a real sensor.
    csv_out = tmp_path / "with_total.csv"
    written = export_telemetry_file(
        store.path,
        csv_out,
        fmt="csv",
        resolution="1m",
        sensor_keys=[temp_key],
        start_ts=start.timestamp() - 60,
        end_ts=start.timestamp() + 600,
        include_total_power=True,
    )
    assert written == 10  # 5 total-power 1m points + 5 temp 1m points
    with csv_out.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.reader(stream))
    assert rows[1][2] == TOTAL_POWER_SENSOR_ID
    assert rows[1][3] == TOTAL_POWER_LABEL
    assert rows[1][4] == "W"
    assert float(rows[1][6]) == pytest.approx(60.0)

    # DB rollup JSON via TOTAL_POWER_KEY in sensor_keys at 15m resolution.
    json_out = tmp_path / "with_total.json"
    written_j = export_telemetry_file(
        store.path,
        json_out,
        fmt="json",
        resolution="15m",
        sensor_keys=[TOTAL_POWER_KEY, temp_key],
        start_ts=start.timestamp() - 900,
        end_ts=start.timestamp() + 900,
    )
    assert written_j == 2
    payload = json.loads(json_out.read_text(encoding="utf-8"))
    assert payload["resolution"] == "15m"
    assert payload["sensors"][0]["sensor_id"] == TOTAL_POWER_SENSOR_ID
    assert payload["sensors"][0]["name"] == TOTAL_POWER_LABEL
    assert payload["sensors"][0]["unit"] == "W"
    assert payload["sensors"][0]["points"][0]["avg"] == pytest.approx(60.0)
    assert payload["sensors"][1]["sensor_id"] == "TCPUPKG"

    # Live export with live_total_power.
    live_out = tmp_path / "live_total.json"
    t0 = start.timestamp()
    written_live = export_telemetry_file(
        store.path,
        live_out,
        fmt="json",
        resolution="live",
        sensor_keys=[TOTAL_POWER_KEY],
        start_ts=t0,
        end_ts=t0 + 4.0,
        ring_series=[],
        include_total_power=True,
        live_total_power=[(t0, 120.5), (t0 + 2.0, 125.8)],
        resolution_label="live_2s",
    )
    assert written_live == 2
    live_data = json.loads(live_out.read_text(encoding="utf-8"))
    assert live_data["sensors"][0]["sensor_id"] == TOTAL_POWER_SENSOR_ID
    assert live_data["sensors"][0]["name"] == TOTAL_POWER_LABEL
    assert live_data["sensors"][0]["points"][1]["value"] == pytest.approx(125.8)
