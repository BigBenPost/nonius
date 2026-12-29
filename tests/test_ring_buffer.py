import pytest

from nonius.aida64 import SensorReading
from nonius.ring_buffer import MAX_PENDING_BUCKETS, RingBuffer, percentile_r7


def _r(val: float, sid: str = "TCPUPKG", cat: str = "temp", unit: str = "°C") -> SensorReading:
    group = "thermals" if cat == "temp" else "power"
    return SensorReading(cat, sid, sid, val, unit, group)


def test_percentile_r7():
    assert percentile_r7([42.0]) == 42.0
    assert percentile_r7([10.0, 20.0, 30.0, 40.0, 50.0], 0.5) == 30.0
    assert percentile_r7([float(i) for i in range(1, 21)], 0.95) == pytest.approx(19.05)
    with pytest.raises(ValueError):
        percentile_r7([])


def test_ring_buffer_evicts_past_horizon_and_aggregates_minutes():
    ring = RingBuffer(horizon_seconds=900)
    base = 1_700_000_040.0  # Aligned to a minute boundary.
    for i in range(30):
        ring.record_snapshot([_r(50.0 + i)], base + i * 2)
    # Still inside same minute -> no completed buckets yet.
    assert ring.pop_completed_buckets(base + 58) == []
    # Advance into next minute.
    ring.record_snapshot([_r(90.0)], base + 60)
    completed = ring.pop_completed_buckets(base + 60)
    assert len(completed) == 1
    agg = completed[0]
    assert agg.bucket_ts == int(base)
    assert agg.min_val == 50.0
    assert agg.max_val == 79.0
    assert agg.sample_count == 30
    # 50..79 (n=30): pos = 0.95 * 29 = 27.55 -> 77 + 0.55 = 77.55.
    assert agg.p95_val == pytest.approx(77.55)

    # Forced flush drains in-progress minute too.
    flushed = ring.pop_completed_buckets(flush_all=True)
    assert len(flushed) == 1
    assert flushed[0].bucket_ts == int(base + 60)
    assert flushed[0].max_val == 90.0

    # Advancing > 900s evicts old high-res samples from RAM.
    ring.record_snapshot([_r(60.0)], base + 1200)
    series = ring.query_series(("temp", "TCPUPKG"), base, base + 1200)
    assert len(series) == 1
    assert series[0] == (base + 1200, 60.0)


def test_ring_buffer_respects_enabled_filter():
    ring = RingBuffer(horizon_seconds=900)
    ring.record_snapshot(
        [_r(60.0, "T1"), _r(70.0, "T2")],
        1_700_000_000.0,
        record_identities={("temp", "T1")},
    )
    # Both live readings remain visible in memory, while only T1 queues for SQLite.
    assert len(ring.latest_readings()) == 2
    flushed = ring.pop_completed_buckets(flush_all=True)
    assert [a.identity for a in flushed] == [("temp", "T1")]


def test_vanished_sensor_disappears_from_latest_while_keeping_history():
    ring = RingBuffer(horizon_seconds=900)
    base = 1_700_000_040.0
    ring.record_snapshot([_r(60.0, "TCPUPKG"), _r(65.0, "TGPU1DIO")], base)
    assert ("temp", "TGPU1DIO") in ring.latest_readings()
    assert ring.latest_reading(("temp", "TGPU1DIO")) is not None

    # dGPU sleeps and vanishes from next snapshot while CPU continues.
    ring.record_snapshot([_r(61.0, "TCPUPKG")], base + 2)
    assert ("temp", "TGPU1DIO") not in ring.latest_readings()
    assert ring.latest_reading(("temp", "TGPU1DIO")) is None
    assert ring.latest_timestamp(("temp", "TGPU1DIO")) == base
    assert ring.query_series(("temp", "TGPU1DIO"), base, base + 2) == [(base, 65.0)]


def test_wall_clock_rollback_truncates_all_series_including_absent_sensors():
    ring = RingBuffer(horizon_seconds=900)
    base = 1_700_000_040.0
    ring.record_snapshot([_r(60.0, "TCPUPKG"), _r(70.0, "TGPU1DIO")], base)
    ring.record_snapshot([_r(62.0, "TCPUPKG"), _r(72.0, "TGPU1DIO")], base + 20)

    # Wall clock rolls back 10 s while GPU is absent in the rollback snapshot.
    ring.record_snapshot([_r(58.0, "TCPUPKG")], base + 10)
    assert ring.query_series(("temp", "TCPUPKG"), base, base + 100) == [
        (base, 60.0),
        (base + 10, 58.0),
    ]
    assert ring.query_series(("temp", "TGPU1DIO"), base, base + 100) == [(base, 70.0)]


def test_non_destructive_peek_and_commit_and_partial_minute_follow_up():
    ring = RingBuffer(horizon_seconds=900)
    base = 1_700_000_040.0
    ring.record_snapshot([_r(50.0)], base)
    ring.record_snapshot([_r(60.0)], base + 2)

    # Peek without commit (simulating failed SQLite write) keeps pending data intact.
    aggs, keys = ring.peek_completed_buckets(flush_all=True)
    assert len(aggs) == 1
    assert aggs[0].sample_count == 2
    assert ring.pending_count() == 1

    # Commit removes only committed keys; subsequent ticks in same minute accumulate disjointly.
    ring.commit_buckets(keys)
    assert ring.pending_count() == 0
    ring.record_snapshot([_r(70.0)], base + 20)
    ring.record_snapshot([_r(80.0)], base + 60)
    completed = ring.pop_completed_buckets(base + 60)
    assert len(completed) == 1
    assert completed[0].bucket_ts == int(base)
    assert completed[0].sample_count == 1
    assert completed[0].sum_val == pytest.approx(70.0)


def test_clear_category_and_horizon_shrink_and_summary():
    ring = RingBuffer(horizon_seconds=3600)
    base = 1_700_000_040.0
    ring.record_snapshot([_r(70.0, "T1", "temp", "°C"), _r(50.0, "P1", "pwr", "W")], base)
    ring.record_snapshot([_r(80.0, "T1", "temp", "°C"), _r(55.0, "P1", "pwr", "W")], base + 2000)

    ring.clear_category("temp")
    assert ring.query_series(("temp", "T1"), base, base + 2000) == []
    assert ring.latest_reading(("temp", "T1")) is None
    assert ring.latest_reading(("pwr", "P1")) is not None

    # Shrinking horizon to 900 s prunes base sample (2000 s old) while keeping recent one.
    ring.set_horizon(900, base + 2000)
    stats = ring.summary(("pwr", "P1"), base, base + 2000)
    assert stats is not None
    assert stats.sample_count == 1
    assert stats.max_val == 55.0
    assert stats.peak_ts == base + 2000
    assert ring.summary(("temp", "T1"), base, base + 2000) is None


def test_pending_buckets_are_bounded_under_prolonged_flush_failure():
    ring = RingBuffer(horizon_seconds=900)
    base = 1_700_000_040.0
    for minute in range(MAX_PENDING_BUCKETS + 25):
        ring.record_snapshot([_r(50.0)], base + minute * 60)
    assert ring.pending_count() == MAX_PENDING_BUCKETS


def test_query_total_power_sums_aligned_rails_and_preserves_gaps():
    ring = RingBuffer(horizon_seconds=900)
    base = 1_700_000_040.0
    ring.record_snapshot(
        [_r(35.0, "PCPUPKG", "pwr", "W"), _r(75.0, "PGPU1", "pwr", "W"), _r(60.0, "TCPUPKG")],
        base,
    )
    # Only CPU power sampled at base + 2; GPU sleeping.
    ring.record_snapshot([_r(30.0, "PCPUPKG", "pwr", "W"), _r(58.0, "TCPUPKG")], base + 2)
    # Non-energy snapshot at base + 4 (no matched energy rails -> gap, not emitted!).
    ring.record_snapshot([_r(55.0, "TCPUPKG")], base + 4)
    # After gap at base + 120, both return.
    ring.record_snapshot(
        [_r(40.0, "PCPUPKG", "pwr", "W"), _r(80.0, "PGPU1", "pwr", "W")],
        base + 120,
    )

    # Duplicate identity in input must not double-count.
    pts = ring.query_total_power(
        [("pwr", "PCPUPKG"), ("pwr", "PGPU1"), ("pwr", "PCPUPKG")],
        overhead_watts=10.0,
        start_ts=base,
        end_ts=base + 120,
    )
    assert pts == [
        (base, pytest.approx(120.0)),
        (base + 2, pytest.approx(40.0)),
        (base + 120, pytest.approx(130.0)),
    ]
    assert ring.query_total_power([], 10.0, base, base + 120) == []
