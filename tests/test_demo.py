from collections import Counter
from datetime import UTC, datetime, timedelta

from nonius.demo import DemoSource
from nonius.domains import classify_hardware_domain
from nonius.ring_buffer import MinuteAggregate, RingBuffer
from nonius.storage import PowerRecorder, Settings, Store


def test_demo_seeds_multi_sensor_rollups_and_reopen_preserves_settings(tmp_path):
    path = tmp_path / "demo.sqlite3"
    now = datetime(2026, 12, 27, 18, 42, tzinfo=UTC)
    store = Store(path)
    source = DemoSource(store, now=now)
    catalog = store.load_sensors()
    assert len(catalog) >= 15
    assert store.db.execute("SELECT COUNT(*) FROM rollup_1m").fetchone()[0] > 0
    assert store.db.execute("SELECT COUNT(*) FROM rollup_15m").fetchone()[0] > 0

    # All seeded sensors carry fresh last_seen_ts matching self.base and realistic pin caps.
    assert all(m.last_seen_ts == int(source.base.timestamp()) for m in catalog.values())
    assert catalog[("sys", "SMEMUTI")].ui_group == "memory"
    pinned_counts = Counter(m.ui_group for m in catalog.values() if m.pinned)
    assert all(count <= 3 for count in pinned_counts.values())
    assert any(not m.pinned for m in catalog.values())

    # Synthetic percentage rollups must never exceed 100%.
    pct_keys = [m.sensor_key for m in catalog.values() if m.unit == "%"]
    assert pct_keys
    for key in pct_keys:
        row = store.db.execute(
            "SELECT MIN(min_val), MAX(p95_val), MAX(max_val) FROM rollup_1m WHERE sensor_key = ?",
            (key,),
        ).fetchone()
        assert row[0] >= 0.0
        assert row[1] <= 100.0
        assert row[2] <= 100.0

    # First live tick at exact source.base must succeed (no backward-clock error) and
    # flushing minute 18:42:00 must NOT collide/double-count with seeded rollups.
    first_reading = PowerRecorder(store).record(source.read(), source.base)
    assert first_reading.timestamp == source.base.timestamp()
    cpu_key = catalog[("temp", "TCPUPKG")].sensor_key
    base_bucket = int(source.base.timestamp())
    assert (
        store.db.execute(
            "SELECT sample_count FROM rollup_1m WHERE sensor_key = ? AND bucket_ts = ?",
            (cpu_key, base_bucket),
        ).fetchone()
        is None
    )
    store.flush_rollups(
        [MinuteAggregate(("temp", "TCPUPKG"), base_bucket, 60.0, 62.0, 1830.0, 30, 61.5)],
        now_ts=base_bucket + 60,
    )
    assert store.db.execute(
        "SELECT sample_count FROM rollup_1m WHERE sensor_key = ? AND bucket_ts = ?",
        (cpu_key, base_bucket),
    ).fetchone() == (30,)

    ring = RingBuffer(3600)
    source.seed_ring_buffer(ring, minutes=60)
    assert len(ring.latest_readings()) >= 15

    last = now + timedelta(minutes=10)
    PowerRecorder(store).record(source.read(), last)
    settings = Settings(
        energy_sensor_ids=("PCPUPKG",), tariff=0.9, overhead_watts=10.0, close_to_tray=False
    )
    store.save_settings(settings)
    count = store.db.execute("SELECT COUNT(*) FROM power_samples").fetchone()[0]
    store.close()

    store = Store(path)
    try:
        source = DemoSource(store, now=now)
        assert store.load_settings() == settings
        assert source.base.timestamp() == last.timestamp() + 60
        assert store.db.execute("SELECT COUNT(*) FROM power_samples").fetchone()[0] == count
        reading = PowerRecorder(store).record(source.read(), source.clock())
        assert reading.timestamp > last.timestamp()
        assert reading.components["__overhead__"] == 10.0
    finally:
        store.close()


def test_demo_uses_default_signature_even_with_preexisting_preferences(tmp_path):
    store = Store(tmp_path / "pref.sqlite3")
    try:
        store.save_settings(Settings(energy_sensor_ids=("PCPUPKG",), overhead_watts=25.0))
        DemoSource(store, now=datetime(2026, 12, 27, 18, 42, tzinfo=UTC))
        expected_sig = Settings(energy_sensor_ids=("PCPUPKG", "PGPU1")).signature
        sigs = {r[0] for r in store.db.execute("SELECT DISTINCT signature FROM power_samples")}
        assert sigs == {expected_sig}
    finally:
        store.close()


def test_sparse_demo_exports_only_three_categories(tmp_path):
    store = Store(tmp_path / "sparse.sqlite3")
    try:
        source = DemoSource(store, sparse=True)
        readings = source.read()
        groups = {r.ui_group for r in readings}
        assert groups == {"thermals", "power", "voltages"}
        # Mirrors the 24-sensor real-PC hardware profile: 15 CPU + 4 GPU + 2 Storage + 3 Power.
        assert len(readings) == 24
        domain_counts = Counter(
            classify_hardware_domain(r.category, r.sensor_id, r.ui_group, r.label) for r in readings
        )
        assert domain_counts == {"cpu": 15, "gpu": 4, "storage": 2, "power": 3}
    finally:
        store.close()


def test_full_demo_adds_fans_memory_and_clocks(tmp_path):
    store = Store(tmp_path / "full.sqlite3")
    try:
        source = DemoSource(store, sparse=False)
        readings = source.read()
        assert len(readings) == 34
        domain_counts = Counter(
            classify_hardware_domain(r.category, r.sensor_id, r.ui_group, r.label) for r in readings
        )
        assert domain_counts["cpu"] == 17
        assert domain_counts["gpu"] == 6
        assert domain_counts["storage"] == 2
        assert domain_counts["power"] == 3
        assert domain_counts["fans"] == 3
        assert domain_counts["memory"] == 3
    finally:
        store.close()
