import ctypes
import sys
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest
import shiboken6

from nonius.aida64 import SensorReading, SourceError
from nonius.controller import Controller, ReaderThread, Snapshot
from nonius.power_events import PowerEventFilter
from nonius.storage import Settings, Store

READINGS = [
    SensorReading("temp", "TCPUPKG", "CPU Package", 72.0, "°C", "thermals"),
    SensorReading("pwr", "PCPUPKG", "CPU Package", 45.0, "W", "power"),
    SensorReading("pwr", "PGPU1", "GPU1", 55.0, "W", "power"),
]


class Clock:
    def __init__(self):
        self.wall = datetime(2026, 12, 26, 23, 59, tzinfo=UTC)
        self.tick = 0.0

    def advance(self, seconds, elapsed=None):
        self.wall += timedelta(seconds=seconds)
        self.tick += seconds if elapsed is None else elapsed


class StaticSource:
    def read(self, *, source_temp_unit="C"):
        return READINGS


@pytest.fixture
def controller(tmp_path):
    store = Store(tmp_path / "controller.sqlite3")
    store.save_settings(Settings(energy_sensor_ids=("PCPUPKG", "PGPU1")))
    clock = Clock()
    ctrl = Controller(store, StaticSource(), lambda: clock.wall, lambda: clock.tick)
    yield ctrl, clock
    ctrl.stop()
    store.close()


def snap(ctrl, clock, *, readings=None, error=""):
    return Snapshot(
        READINGS if readings is None else readings,
        error,
        clock.wall,
        clock.tick,
        ctrl.generation,
    )


def _readings_with_power(cpu_w: float, gpu_w: float, temp_c: float = 72.0) -> list[SensorReading]:
    return [
        SensorReading("temp", "TCPUPKG", "CPU Package", temp_c, "°C", "thermals"),
        SensorReading("pwr", "PCPUPKG", "CPU Package", cpu_w, "W", "power"),
        SensorReading("pwr", "PGPU1", "GPU1", gpu_w, "W", "power"),
    ]


def test_decoupled_logging_continues_when_energy_sensor_missing_or_unconfigured(controller):
    ctrl, clock = controller
    # Optimus dGPU sleeps (PGPU1 disappears), thermals + CPU power still live.
    no_gpu = [READINGS[0], READINGS[1]]
    ctrl.receive(snap(ctrl, clock, readings=no_gpu))
    assert ctrl.connected
    assert ctrl.error == ""
    assert "PGPU1" in ctrl.energy_error
    assert ctrl.live_power_watts is None

    clock.advance(60)
    ctrl.receive(snap(ctrl, clock, readings=no_gpu))
    # General 1m rollup flushed despite energy being paused.
    assert ctrl.store.db.execute("SELECT COUNT(*) FROM rollup_1m").fetchone()[0] >= 2
    assert ctrl.store.db.execute("SELECT COUNT(*) FROM power_intervals").fetchone()[0] == 0

    # Empty energy_sensor_ids also pauses only energy.
    old = ctrl.store.load_settings()
    new = Settings(energy_sensor_ids=())
    ctrl.store.save_settings(new)
    ctrl.apply_settings(old, new)
    clock.advance(2)
    ctrl.receive(snap(ctrl, clock))
    assert ctrl.connected
    assert ctrl.live_power_watts is None
    assert "Sensors" in ctrl.energy_error


def test_two_second_ticks_integrate_trapezoidally_without_spike_distortion(controller):
    ctrl, clock = controller
    # Start at 100 W (45 + 55), hold steady for 58 s, then a 2 s 400 W spike at :00.
    ctrl.receive(snap(ctrl, clock, readings=_readings_with_power(45.0, 55.0)))
    assert ctrl.live_power_watts == pytest.approx(100.0)
    assert ctrl.store.db.execute("SELECT COUNT(*) FROM rollup_1m").fetchone()[0] == 0
    assert ctrl.store.db.execute("SELECT COUNT(*) FROM power_samples").fetchone()[0] == 1

    for _ in range(29):
        clock.advance(2)
        ctrl.receive(snap(ctrl, clock, readings=_readings_with_power(45.0, 55.0)))
    assert ctrl.store.db.execute("SELECT COUNT(*) FROM rollup_1m").fetchone()[0] == 0
    assert ctrl.store.db.execute("SELECT COUNT(*) FROM power_samples").fetchone()[0] == 1

    # At t = 60 s: 400 W spike -> minute 1 integral = 58 * 100 + 2 * (100 + 400)/2 = 6300 Ws.
    clock.advance(2)
    ctrl.receive(snap(ctrl, clock, readings=_readings_with_power(150.0, 250.0)))
    assert ctrl.store.db.execute("SELECT COUNT(*) FROM rollup_1m").fetchone()[0] == 3
    assert ctrl.store.db.execute("SELECT COUNT(*) FROM rollup_15m").fetchone()[0] == 3
    intervals = ctrl.store.db.execute("SELECT start, end, w0, w1 FROM power_intervals").fetchall()
    assert len(intervals) == 1
    assert intervals[0][1] - intervals[0][0] == pytest.approx(60.0)
    assert intervals[0][2] == pytest.approx(105.0)
    assert intervals[0][3] == pytest.approx(105.0)

    # Next minute returns to 100 W at t = 62 s -> exact continuity from 400 W down to 100 W.
    for _ in range(30):
        clock.advance(2)
        ctrl.receive(snap(ctrl, clock, readings=_readings_with_power(45.0, 55.0)))
    intervals = ctrl.store.db.execute(
        "SELECT start, end, w0, w1 FROM power_intervals ORDER BY start"
    ).fetchall()
    assert len(intervals) == 2
    assert intervals[1][2] == pytest.approx(105.0)
    assert intervals[1][3] == pytest.approx(105.0)


def test_zero_watts_and_tick_gap_exclusion(controller):
    ctrl, clock = controller
    zero = _readings_with_power(0.0, 0.0)
    ctrl.receive(snap(ctrl, clock, readings=zero))
    for _ in range(5):
        clock.advance(2)
        ctrl.receive(snap(ctrl, clock, readings=zero))
    # Stall > max(15, 2 * 3) = 15 s flushes the 10 s segment and excludes the 20 s gap.
    clock.advance(20)
    ctrl.receive(snap(ctrl, clock, readings=zero))
    rows = ctrl.store.db.execute("SELECT start, end, w0, w1 FROM power_intervals").fetchall()
    assert len(rows) == 1
    assert rows[0][1] - rows[0][0] == pytest.approx(10.0)
    assert rows[0][2] == 0.0
    assert rows[0][3] == 0.0


def test_expired_queued_snapshot_breaks_energy_chain(controller):
    ctrl, clock = controller
    ctrl.receive(snap(ctrl, clock))
    clock.advance(60)
    queued = snap(ctrl, clock)
    clock.advance(91)
    ctrl.receive(queued)
    assert ctrl.reading is None
    assert "expired" in ctrl.error.lower()
    assert ctrl.store.db.execute("SELECT COUNT(*) FROM power_samples").fetchone()[0] == 1


@pytest.mark.parametrize("wall,elapsed", [(30, 60), (80, 60), (60, 100), (20, 20)])
def test_clock_discontinuity_or_gap_does_not_bridge_intervals(controller, wall, elapsed):
    ctrl, clock = controller
    ctrl.receive(snap(ctrl, clock))
    clock.advance(wall, elapsed)
    ctrl.receive(snap(ctrl, clock))
    assert ctrl.store.db.execute("SELECT COUNT(*) FROM power_intervals").fetchone()[0] == 0
    for _ in range(30):
        clock.advance(2)
        ctrl.receive(snap(ctrl, clock))
    assert ctrl.store.db.execute("SELECT COUNT(*) FROM power_intervals").fetchone()[0] == 1


def test_suspend_and_stop_flush_partial_energy_and_rollups_and_suppress_duplicate_resume(
    controller,
):
    ctrl, clock = controller
    ctrl.receive(snap(ctrl, clock))
    for _ in range(10):
        clock.advance(2)
        ctrl.receive(snap(ctrl, clock))
    old = snap(ctrl, clock)

    ctrl.suspend()
    # Suspend flushes partial 1m rollups AND the 20 s partial energy interval.
    assert ctrl.store.db.execute("SELECT COUNT(*) FROM rollup_1m").fetchone()[0] == 3
    rows = ctrl.store.db.execute("SELECT start, end, w0, w1 FROM power_intervals").fetchall()
    assert len(rows) == 1
    assert rows[0][1] - rows[0][0] == pytest.approx(20.0)

    clock.advance(3600)
    ctrl.receive(old)
    ctrl.resume()
    gen_after_resume = ctrl.generation
    # Duplicate resume while already awake is an idempotent no-op.
    ctrl.resume()
    assert ctrl.generation == gen_after_resume

    ctrl.receive(old)
    assert ctrl.reading is None
    ctrl.receive(snap(ctrl, clock))
    for _ in range(5):
        clock.advance(2)
        ctrl.receive(snap(ctrl, clock))
    # Stop flushes the 10 s partial segment before exit.
    ctrl.stop()
    rows = ctrl.store.db.execute("SELECT start, end FROM power_intervals ORDER BY start").fetchall()
    assert len(rows) == 2
    assert rows[1][1] - rows[1][0] == pytest.approx(10.0)


def test_disconnect_flushes_pending_buckets_without_fabricating_last_seen_ts(controller):
    ctrl, clock = controller
    ctrl.receive(snap(ctrl, clock))
    first_seen_ts = int(clock.wall.timestamp())
    clock.advance(2)
    ctrl.receive(snap(ctrl, clock))
    last_good_ts = int(clock.wall.timestamp())

    # Disconnect 2 hours later: pending rollups & 2 s energy flush without inflating last_seen_ts.
    clock.advance(7200)
    ctrl.receive(snap(ctrl, clock, readings=[], error="AIDA64 shared memory not found."))
    assert not ctrl.connected
    assert ctrl.live_power_watts is None
    assert ctrl.store.db.execute("SELECT COUNT(*) FROM rollup_1m").fetchone()[0] == 3
    assert ctrl.store.db.execute("SELECT COUNT(*) FROM power_intervals").fetchone()[0] == 1
    max_seen = ctrl.store.db.execute("SELECT MAX(last_seen_ts) FROM sensors").fetchone()[0]
    assert first_seen_ts <= max_seen <= last_good_ts


def test_read_and_write_failures_preserve_rollups_clear_live_power_and_recover(controller):
    ctrl, clock = controller
    ctrl.receive(snap(ctrl, clock))
    clock.advance(2)
    ctrl.receive(snap(ctrl, clock))
    # Force SQLite read-only failure across minute rollover.
    ctrl.store.db.execute("PRAGMA query_only=ON")
    clock.advance(58)
    ctrl.receive(snap(ctrl, clock))
    assert ctrl.error.startswith("Database write error:")
    assert ctrl.live_power_watts is None
    assert ctrl.reading is None
    # Pending 1m buckets remain safely buffered instead of being dropped!
    assert ctrl.ring.pending_count() >= 3

    ctrl.store.db.execute("PRAGMA query_only=OFF")
    clock.advance(2)
    ctrl.receive(snap(ctrl, clock))
    assert ctrl.error == ""
    assert ctrl.is_live_fresh()
    assert ctrl.store.db.execute("SELECT COUNT(*) FROM rollup_1m").fetchone()[0] >= 3
    # No interval bridged across the write failure.
    assert ctrl.store.db.execute("SELECT COUNT(*) FROM power_intervals").fetchone()[0] == 0


def test_wall_clock_change_invalidates_live_freshness(controller):
    ctrl, clock = controller
    ctrl.receive(snap(ctrl, clock))
    assert ctrl.is_live_fresh()
    clock.advance(10, 30)
    assert not ctrl.is_live_fresh()


def test_apply_settings_temp_unit_overhead_tariff_reorder_and_retention(controller):
    ctrl, clock = controller
    ctrl.receive(snap(ctrl, clock))
    clock.advance(2)
    ctrl.receive(snap(ctrl, clock))

    # Reordering energy_sensor_ids or changing tariff must NOT break the energy chain.
    old = ctrl.store.load_settings()
    same_sig = Settings(energy_sensor_ids=("PGPU1", "PCPUPKG"), tariff=0.85)
    ctrl.store.save_settings(same_sig)
    gen_before = ctrl.generation
    emitted = []
    ctrl.updated.connect(lambda: emitted.append(1))
    ctrl.apply_settings(old, same_sig)
    assert ctrl.generation == gen_before
    assert len(emitted) == 1
    assert ctrl._power_seg is not None

    # Changing overhead_watts flushes prior 2 s segment, bumps generation, and emits once.
    emitted.clear()
    with_overhead = Settings(
        energy_sensor_ids=("PGPU1", "PCPUPKG"), tariff=0.85, overhead_watts=25.0
    )
    ctrl.store.save_settings(with_overhead)
    ctrl.apply_settings(same_sig, with_overhead)
    assert ctrl.generation == gen_before + 1
    assert len(emitted) == 1
    assert ctrl.store.db.execute("SELECT COUNT(*) FROM power_intervals").fetchone()[0] == 1

    # Changing source_temp_unit bumps generation and clears temp entries from ring buffer.
    clock.advance(2)
    ctrl.receive(snap(ctrl, clock))
    assert ctrl.ring.latest_reading(("temp", "TCPUPKG")) is not None
    gen_before_temp = ctrl.generation
    fahrenheit = Settings(
        energy_sensor_ids=("PGPU1", "PCPUPKG"),
        tariff=0.85,
        overhead_watts=25.0,
        source_temp_unit="F",
        retention_days_1m=14,
    )
    ctrl.store.save_settings(fahrenheit)
    ctrl.apply_settings(with_overhead, fahrenheit)
    assert ctrl.generation == gen_before_temp + 1
    assert ctrl.ring.latest_reading(("temp", "TCPUPKG")) is None
    assert ctrl.ring.latest_reading(("pwr", "PCPUPKG")) is not None


def test_returning_archived_sensor_unarchives_immediately(controller):
    ctrl, clock = controller
    ctrl.receive(snap(ctrl, clock))
    ctrl.store.mark_missing_archived(set(), int(clock.wall.timestamp()) + 10)
    assert all(m.archived for m in ctrl.store.load_sensors().values())

    clock.advance(2)
    ctrl.receive(snap(ctrl, clock))
    assert not any(m.archived for m in ctrl.store.load_sensors().values())


def test_reader_thread_backoff_progression():
    assert ReaderThread._next_delay(2.0, 0) == 2.0
    assert ReaderThread._next_delay(2.0, 1) == 5.0
    assert ReaderThread._next_delay(2.0, 2) == 10.0
    assert ReaderThread._next_delay(2.0, 5) == 10.0
    assert ReaderThread._next_delay(10.0, 1) == 10.0


def test_reader_thread_reconfigure_poll_interval_wakes_promptly(tmp_path, qtbot):
    store = Store(tmp_path / "reconfig.sqlite3")
    store.save_settings(Settings(energy_sensor_ids=("PCPUPKG",), poll_interval_seconds=10))
    count = 0

    class CountingSource:
        def read(self, *, source_temp_unit="C"):
            nonlocal count
            count += 1
            return READINGS

    ctrl = Controller(store, CountingSource())
    try:
        with qtbot.waitSignal(ctrl.updated, timeout=5000):
            ctrl.start()
        assert count >= 1
        assert ctrl.worker is not None
        t0 = time.monotonic()
        ctrl.worker.configure(poll_interval=0.08)
        qtbot.waitUntil(lambda: count >= 3, timeout=3000)
        assert time.monotonic() - t0 < 2.0
    finally:
        ctrl.stop()
        store.close()


def test_persistent_reader_thread_stops_promptly_when_disconnected(tmp_path, qtbot):
    store = Store(tmp_path / "backoff.sqlite3")

    class FailingSource:
        def read(self, *, source_temp_unit="C"):
            raise SourceError("AIDA64 missing")

    ctrl = Controller(store, FailingSource())
    try:
        with qtbot.waitSignal(ctrl.updated, timeout=5000):
            ctrl.start()
        assert not ctrl.connected
        t0 = time.monotonic()
        ctrl.stop()
        # Must wake immediately via Condition rather than sleeping 5–10 s.
        assert time.monotonic() - t0 < 1.5
        assert ctrl.worker is None
    finally:
        ctrl.stop()
        store.close()


def test_settings_change_discards_inflight_read_and_polls_again(tmp_path, qtbot):
    store = Store(tmp_path / "inflight.sqlite3")
    store.save_settings(Settings(energy_sensor_ids=("PCPUPKG",), poll_interval_seconds=10))
    started = threading.Event()
    release = threading.Event()
    calls = []

    class BlockingSource:
        def read(self, *, source_temp_unit="C"):
            calls.append(source_temp_unit)
            if len(calls) == 1:
                started.set()
                assert release.wait(5)
            return READINGS

    ctrl = Controller(store, BlockingSource())
    try:
        ctrl.start()
        assert started.wait(5)
        old = store.load_settings()
        new = Settings(
            energy_sensor_ids=("PCPUPKG",),
            overhead_watts=25.0,
            poll_interval_seconds=1,
            source_temp_unit="F",
        )
        store.save_settings(new)
        ctrl.apply_settings(old, new)
        release.set()
        qtbot.waitUntil(lambda: ctrl.reading is not None, timeout=5000)
        assert ctrl.reading.watts == pytest.approx(70.0)
        assert calls[-1] == "F"
        assert store.db.execute("SELECT COUNT(*) FROM power_samples").fetchone()[0] == 1
        assert store.db.execute("SELECT COUNT(*) FROM power_intervals").fetchone()[0] == 0
    finally:
        release.set()
        ctrl.stop()
        store.close()


def test_delayed_thread_delivery_uses_capture_time_across_midnight(tmp_path, qtbot):
    store = Store(tmp_path / "midnight.sqlite3")
    store.save_settings(Settings(energy_sensor_ids=("PCPUPKG", "PGPU1"), poll_interval_seconds=10))
    clock = Clock()  # 2026-12-26 23:59:00 UTC
    emitted = threading.Event()

    class TrackingSource:
        def read(self, *, source_temp_unit="C"):
            emitted.set()
            return READINGS

    ctrl = Controller(store, TrackingSource(), lambda: clock.wall, lambda: clock.tick)
    try:
        ctrl.receive(snap(ctrl, clock))
        clock.advance(10)
        captured = clock.wall
        ctrl.start()
        assert emitted.wait(5)
        # Advance wall + mono past midnight while queued snapshot waits in GUI queue.
        clock.advance(60)
        qtbot.waitUntil(lambda: ctrl.last_snapshot_at == captured, timeout=5000)
        ctrl.stop()
        before = store.daily(captured.date(), UTC)
        after = store.daily(clock.wall.date(), UTC)
        assert before.recorded_seconds == pytest.approx(10.0)
        assert before.kwh == pytest.approx(100.0 * 10.0 / 3_600_000.0)
        assert after.recorded_seconds == 0.0
    finally:
        ctrl.stop()
        store.close()


def test_stop_ignores_already_queued_result(tmp_path, qtbot):
    store = Store(tmp_path / "stop_queued.sqlite3")
    store.save_settings(Settings(energy_sensor_ids=("PCPUPKG",), poll_interval_seconds=10))
    done = threading.Event()

    class OnceSource:
        def read(self, *, source_temp_unit="C"):
            done.set()
            return READINGS

    ctrl = Controller(store, OnceSource())
    try:
        ctrl.start()
        assert done.wait(5)
        # Stop before spinning the Qt event loop so any queued Snapshot is ignored.
        ctrl.stop()
        qtbot.wait(20)
        assert ctrl.reading is None
        assert ctrl.worker is None
    finally:
        ctrl.stop()
        store.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 message layout")
def test_native_power_messages_voidptr_null_and_duplicate_resume(controller):
    from ctypes import wintypes

    ctrl, _ = controller
    events = PowerEventFilter(ctrl)
    # NULL pointer is safely ignored.
    assert events.nativeEventFilter(b"windows_generic_MSG", 0) == (False, 0)

    msg = wintypes.MSG()
    msg.message = 0x0218
    msg.wParam = 4  # PBT_APMSUSPEND
    ptr = shiboken6.VoidPtr(ctypes.addressof(msg))
    assert events.nativeEventFilter(b"windows_generic_MSG", ptr) == (False, 0)
    assert ctrl.suspended
    assert ctrl.generation == 1

    msg.wParam = 18  # PBT_APMRESUMEAUTOMATIC
    assert events.nativeEventFilter(b"windows_dispatcher_MSG", ptr) == (False, 0)
    assert not ctrl.suspended
    assert ctrl.generation == 2

    # Subsequent PBT_APMRESUMESUSPEND while already awake is suppressed.
    msg.wParam = 7
    assert events.nativeEventFilter(b"windows_generic_MSG", ptr) == (False, 0)
    assert ctrl.generation == 2


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 message layout")
def test_native_display_and_resume_messages_trigger_display_callback(controller):
    from ctypes import wintypes

    from nonius.power_events import WM_DISPLAYCHANGE, WM_DPICHANGED, WM_POWERBROADCAST

    ctrl, _ = controller
    display_hits: list[int] = []
    events = PowerEventFilter(ctrl, on_display_change=lambda: display_hits.append(1))
    msg = wintypes.MSG()
    ptr = shiboken6.VoidPtr(ctypes.addressof(msg))

    # Suspend must not trigger a display resync.
    msg.message = WM_POWERBROADCAST
    msg.wParam = 4  # PBT_APMSUSPEND
    assert events.nativeEventFilter(b"windows_generic_MSG", ptr) == (False, 0)
    assert ctrl.suspended
    assert len(display_hits) == 0

    # Both automatic resume and user-interactive resume notify the UI display hook.
    msg.wParam = 18  # PBT_APMRESUMEAUTOMATIC
    assert events.nativeEventFilter(b"windows_generic_MSG", ptr) == (False, 0)
    assert not ctrl.suspended
    assert len(display_hits) == 1

    msg.wParam = 7  # PBT_APMRESUMESUSPEND after already awake
    assert events.nativeEventFilter(b"windows_generic_MSG", ptr) == (False, 0)
    assert len(display_hits) == 2

    # WM_DISPLAYCHANGE and WM_DPICHANGED notify the UI without altering controller suspend state.
    msg.message = WM_DISPLAYCHANGE
    msg.wParam = 0
    assert events.nativeEventFilter(b"windows_generic_MSG", ptr) == (False, 0)
    assert not ctrl.suspended
    assert len(display_hits) == 3

    msg.message = WM_DPICHANGED
    assert events.nativeEventFilter(b"windows_dispatcher_MSG", ptr) == (False, 0)
    assert len(display_hits) == 4
