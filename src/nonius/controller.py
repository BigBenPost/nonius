from __future__ import annotations

import logging
import math
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime

from PySide6.QtCore import QObject, QThread, Signal

from nonius.aida64 import SensorReading, SourceError
from nonius.ring_buffer import RingBuffer
from nonius.storage import (
    MAX_GAP_SECONDS,
    SAMPLE_SECONDS,
    PowerReading,
    PowerRecorder,
    Settings,
    Store,
)

CLOCK_TOLERANCE_SECONDS = 2.0
DISCONNECTED_BACKOFF_INITIAL = 5.0
DISCONNECTED_BACKOFF_MAX = 10.0
PRUNE_INTERVAL_SECONDS = 6 * 3600
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Snapshot:
    readings: list[SensorReading]
    error: str
    at: datetime
    elapsed: float
    generation: int


@dataclass
class _PowerSegment:
    """In-memory 2s trapezoidal energy accumulator flushed on minute rollover or chain break."""

    signature: str
    start_ts: float
    start_elapsed: float
    last_ts: float
    last_elapsed: float
    last_watts: float
    last_components: dict[str, float]
    energy_ws: float = 0.0
    elapsed_s: float = 0.0
    component_ws: dict[str, float] = field(default_factory=dict)


class ReaderThread(QThread):
    """Single persistent background polling thread with disconnected backoff."""

    result = Signal(object)

    def __init__(self, source, clock, elapsed_clock, parent=None):
        super().__init__(parent)
        self.source = source
        self.clock = clock
        self.elapsed_clock = elapsed_clock
        self._cond = threading.Condition()
        self._stop = False
        self._paused = False
        self._poll_now = False
        self._poll_interval = 2.0
        self._temp_unit = "C"
        self._generation = 0

    def configure(
        self,
        *,
        poll_interval: float | None = None,
        temp_unit: str | None = None,
        generation: int | None = None,
        paused: bool | None = None,
    ):
        with self._cond:
            if poll_interval is not None:
                self._poll_interval = max(0.05, float(poll_interval))
            if temp_unit is not None:
                self._temp_unit = temp_unit
            if generation is not None:
                self._generation = generation
            if paused is not None:
                self._paused = paused
            self._cond.notify_all()

    def trigger_now(self):
        with self._cond:
            self._poll_now = True
            self._cond.notify_all()

    def request_stop(self):
        with self._cond:
            self._stop = True
            self._cond.notify_all()

    @staticmethod
    def _next_delay(interval: float, consecutive_errors: int) -> float:
        if consecutive_errors <= 0:
            return interval
        if consecutive_errors == 1:
            return max(interval, DISCONNECTED_BACKOFF_INITIAL)
        return max(interval, DISCONNECTED_BACKOFF_MAX)

    def run(self):
        consecutive_errors = 0
        first_cycle = True
        last_cycle_mono = time.monotonic()

        while True:
            with self._cond:
                while True:
                    if self._stop:
                        return
                    if self._paused:
                        self._cond.wait(timeout=0.5)
                        continue
                    if first_cycle or self._poll_now:
                        self._poll_now = False
                        break
                    delay = self._next_delay(self._poll_interval, consecutive_errors)
                    remaining = (last_cycle_mono + delay) - time.monotonic()
                    if remaining <= 0.0:
                        break
                    self._cond.wait(timeout=remaining)
                temp_unit = self._temp_unit
                generation = self._generation
                first_cycle = False

            try:
                readings = self._read_source(temp_unit)
                error = ""
                consecutive_errors = 0
            except SourceError as exc:
                readings, error = [], str(exc)
                consecutive_errors += 1
            except Exception as exc:
                logger.exception("Unexpected AIDA64 read failure")
                readings, error = [], str(exc) or "Failed to read AIDA64 shared memory."
                consecutive_errors = max(consecutive_errors + 1, 2)

            last_cycle_mono = time.monotonic()

            with self._cond:
                if self._stop:
                    return
            # Stamp inside the reader thread before queuing into the GUI thread.
            self.result.emit(
                Snapshot(readings, error, self.clock(), self.elapsed_clock(), generation)
            )

    def _read_source(self, temp_unit: str) -> list[SensorReading]:
        try:
            return self.source.read(source_temp_unit=temp_unit)
        except TypeError:
            return self.source.read()


class Controller(QObject):
    updated = Signal()

    def __init__(self, store: Store, source, clock=None, elapsed_clock=None):
        super().__init__()
        self.store = store
        self.source = source
        self.clock = clock or (lambda: datetime.now().astimezone())
        self.elapsed_clock = elapsed_clock or time.monotonic

        settings = store.load_settings()
        self.ring = RingBuffer(horizon_seconds=settings.ring_window_minutes * 60)
        self.power_recorder = PowerRecorder(store)

        self.readings: list[SensorReading] = []
        self.reading: PowerReading | None = None
        self.reading_elapsed: float | None = None
        self.live_power_watts: float | None = None
        self.live_power_components: dict[str, float] = {}
        self.last_snapshot_at: datetime | None = None
        self.last_snapshot_elapsed: float | None = None

        self.connected = False
        self.error = "Connecting to AIDA64…"
        self.energy_error = ""
        self.generation = 0
        self.suspended = False
        self.stopping = False
        self._power_seg: _PowerSegment | None = None
        self._last_prune_elapsed: float | None = None
        self._worker: ReaderThread | None = None

    @property
    def worker(self) -> ReaderThread | None:
        return self._worker

    def start(self):
        if self.stopping:
            return
        settings = self.store.load_settings()
        self._maybe_prune(self.clock().timestamp(), settings)
        if self.source is None:
            return
        if self._worker is None:
            self._worker = ReaderThread(self.source, self.clock, self.elapsed_clock, self)
            self._worker.configure(
                poll_interval=settings.poll_interval_seconds,
                temp_unit=settings.source_temp_unit,
                generation=self.generation,
                paused=self.suspended,
            )
            self._worker.result.connect(self.receive)
            self._worker.start()

    def poll(self):
        if self.stopping or self.suspended:
            return
        if self._worker is not None:
            self._worker.trigger_now()

    def apply_settings(self, old_settings: Settings, new_settings: Settings):
        now_ts = self.clock().timestamp()
        self.ring.set_horizon(new_settings.ring_window_minutes * 60, now_ts)
        if old_settings.source_temp_unit != new_settings.source_temp_unit:
            self.generation += 1
            self.ring.clear_category("temp")
        if old_settings.signature != new_settings.signature:
            self._flush_power_segment_safe()
            self.reset_energy_chain(emit=False)
        if new_settings.retention_days_1m < old_settings.retention_days_1m:
            self._prune_now(now_ts, new_settings)
        if self._worker is not None:
            self._worker.configure(
                poll_interval=new_settings.poll_interval_seconds,
                temp_unit=new_settings.source_temp_unit,
                generation=self.generation,
            )
            self._worker.trigger_now()
        self.updated.emit()

    def break_energy_chain(self):
        self.power_recorder.break_chain()
        self.reading = None
        self.reading_elapsed = None
        self._power_seg = None

    def reset_energy_chain(
        self,
        message: str = "Waiting for next valid power sample; gaps are excluded from energy.",
        *,
        emit: bool = True,
    ):
        self.generation += 1
        self.break_energy_chain()
        self.live_power_watts = None
        self.live_power_components = {}
        self.energy_error = message
        if self._worker is not None:
            self._worker.configure(generation=self.generation)
        if emit:
            self.updated.emit()

    def _last_valid_ts(self) -> int:
        if self.last_snapshot_at is not None:
            return int(self.last_snapshot_at.timestamp())
        return int(self.clock().timestamp())

    def _flush_rollups_safe(
        self,
        *,
        flush_all: bool,
        stamp_ts: int | None = None,
    ) -> bool:
        aggregates, ready_keys = self.ring.peek_completed_buckets(flush_all=flush_all)
        if not ready_keys:
            return True
        if not aggregates:
            self.ring.commit_buckets(ready_keys)
            return True
        try:
            self.store.flush_rollups(
                aggregates,
                readings=None,
                now_ts=stamp_ts if stamp_ts is not None else self._last_valid_ts(),
            )
            self.ring.commit_buckets(ready_keys)
            return True
        except sqlite3.Error:
            logger.exception("Failed to flush pending 1-minute buckets")
            return False

    def flush_pending(self):
        """Force-flush accumulated in-memory 1-minute buckets and active energy segment."""
        self._flush_rollups_safe(flush_all=True, stamp_ts=self._last_valid_ts())
        self._flush_power_segment_safe()

    def _flush_power_segment(self) -> bool:
        """Persist any accumulated in-memory 2s energy segment as an exact power interval."""
        seg = self._power_seg
        if seg is None or seg.elapsed_s <= 0.0:
            return False
        span = seg.last_ts - seg.start_ts
        if span <= 0.0:
            return False
        w_equiv = seg.energy_ws / span
        if not math.isfinite(w_equiv) or w_equiv < 0.0:
            self.break_energy_chain()
            return False
        avg_components = {
            k: max(0.0, v / span) for k, v in seg.component_ws.items() if math.isfinite(v)
        }
        prev_anchor = PowerReading(seg.start_ts, w_equiv, avg_components, seg.signature)
        curr_reading = PowerReading(seg.last_ts, w_equiv, avg_components, seg.signature)
        self.store.append_power(curr_reading, prev_anchor)
        self.power_recorder.previous = curr_reading
        self.reading = curr_reading
        self.reading_elapsed = seg.last_elapsed
        # Advance segment origin to the flushed endpoint while keeping the last instantaneous
        # reading for seamless trapezoidal continuity across the next minute.
        seg.start_ts = seg.last_ts
        seg.start_elapsed = seg.last_elapsed
        seg.energy_ws = 0.0
        seg.elapsed_s = 0.0
        seg.component_ws = {k: 0.0 for k in seg.last_components}
        return True

    def _flush_power_segment_safe(self) -> bool:
        try:
            return self._flush_power_segment()
        except (SourceError, ValueError, sqlite3.Error):
            logger.exception("Failed to flush active power segment")
            return False

    def suspend(self):
        if self.suspended:
            return
        self.suspended = True
        self.flush_pending()
        self.generation += 1
        self.break_energy_chain()
        self.live_power_watts = None
        self.live_power_components = {}
        self.error = "System suspended; logging will resume after wake."
        if self._worker is not None:
            self._worker.configure(paused=True, generation=self.generation)
        self.updated.emit()

    def resume(self):
        if self.stopping or not self.suspended:
            return
        self.suspended = False
        self.generation += 1
        self.break_energy_chain()
        self.live_power_watts = None
        self.live_power_components = {}
        self.error = "System resumed; waiting for next AIDA64 snapshot."
        if self._worker is not None:
            self._worker.configure(paused=False, generation=self.generation)
            self._worker.trigger_now()
        self.updated.emit()

    def is_live_fresh(self, now: datetime | None = None) -> bool:
        if self.last_snapshot_at is None or self.last_snapshot_elapsed is None:
            return False
        age = (now or self.clock()).timestamp() - self.last_snapshot_at.timestamp()
        elapsed = self.elapsed_clock() - self.last_snapshot_elapsed
        return (
            0.0 <= age <= MAX_GAP_SECONDS
            and 0.0 <= elapsed <= MAX_GAP_SECONDS
            and abs(age - elapsed) <= CLOCK_TOLERANCE_SECONDS
        )

    def _prune_now(self, now_ts: float, settings: Settings):
        try:
            self.store.prune_old_rollups(int(now_ts), settings.retention_days_1m)
            stale_before = int(now_ts) - max(1, settings.retention_days_1m) * 86400
            active = {r.identity for r in self.readings}
            self.store.mark_missing_archived(active, stale_before)
            self._last_prune_elapsed = self.elapsed_clock()
        except sqlite3.Error:
            logger.exception("Failed to prune expired 1-minute rollups")

    def _maybe_prune(self, now_ts: float, settings: Settings):
        now_mono = self.elapsed_clock()
        if (
            self._last_prune_elapsed is not None
            and (now_mono - self._last_prune_elapsed) < PRUNE_INTERVAL_SECONDS
        ):
            return
        self._prune_now(now_ts, settings)

    def _compute_live_power(self, readings: list[SensorReading], settings: Settings) -> bool:
        if not settings.energy_sensor_ids:
            self._flush_power_segment_safe()
            self.live_power_watts = None
            self.live_power_components = {}
            self.energy_error = "Select power sensors in Sensors to track daily energy (kWh)."
            self.break_energy_chain()
            return False
        available = {r.sensor_id: r for r in readings if r.category == "pwr"}
        missing = set(settings.energy_sensor_ids) - available.keys()
        if missing:
            self._flush_power_segment_safe()
            self.live_power_watts = None
            self.live_power_components = {}
            self.energy_error = (
                "Energy paused — selected power sensor(s) unavailable: "
                + ", ".join(sorted(missing))
            )
            self.break_energy_chain()
            return False
        components = {sid: available[sid].value for sid in settings.energy_sensor_ids}
        if settings.overhead_watts:
            components["__overhead__"] = settings.overhead_watts
        if any(not math.isfinite(w) or w < 0.0 for w in components.values()):
            self._flush_power_segment_safe()
            self.live_power_watts = None
            self.live_power_components = {}
            self.energy_error = "Invalid power sensor reading; interval not accumulated."
            self.break_energy_chain()
            return False
        total = sum(components.values())
        if not math.isfinite(total):
            self._flush_power_segment_safe()
            self.live_power_watts = None
            self.live_power_components = {}
            self.energy_error = "Invalid combined power total; interval not accumulated."
            self.break_energy_chain()
            return False
        self.live_power_components = components
        self.live_power_watts = total
        self.energy_error = ""
        return True

    def _start_power_segment(self, snapshot: Snapshot, settings: Settings):
        self.power_recorder.break_chain()
        anchor = self.power_recorder.record(snapshot.readings, snapshot.at)
        self.reading = anchor
        self.reading_elapsed = snapshot.elapsed
        self._power_seg = _PowerSegment(
            signature=settings.signature,
            start_ts=anchor.timestamp,
            start_elapsed=snapshot.elapsed,
            last_ts=anchor.timestamp,
            last_elapsed=snapshot.elapsed,
            last_watts=anchor.watts,
            last_components=dict(anchor.components),
            component_ws={k: 0.0 for k in anchor.components},
        )
        self.energy_error = ""

    def _accumulate_power(self, snapshot: Snapshot, settings: Settings):
        assert self.live_power_watts is not None
        snap_wall = snapshot.at.timestamp()
        watts = self.live_power_watts
        components = self.live_power_components
        seg = self._power_seg

        try:
            if seg is None:
                self._start_power_segment(snapshot, settings)
                return

            max_tick_gap = min(
                float(MAX_GAP_SECONDS),
                max(15.0, float(settings.poll_interval_seconds) * 3.0),
            )
            wall_dt = snap_wall - seg.last_ts
            mono_dt = snapshot.elapsed - seg.last_elapsed
            broken = (
                settings.signature != seg.signature
                or wall_dt <= 0.0
                or mono_dt <= 0.0
                or abs(wall_dt - mono_dt) > CLOCK_TOLERANCE_SECONDS
                or wall_dt > max_tick_gap
                or mono_dt > max_tick_gap
            )
            if broken:
                if seg.elapsed_s > 0.0:
                    self._flush_power_segment()
                self.break_energy_chain()
                self._start_power_segment(snapshot, settings)
                return

            if seg.elapsed_s > 0.0 and (snap_wall - seg.start_ts) > MAX_GAP_SECONDS:
                self._flush_power_segment()

            seg.energy_ws += 0.5 * (seg.last_watts + watts) * wall_dt
            seg.elapsed_s += wall_dt
            all_keys = seg.component_ws.keys() | seg.last_components.keys() | components.keys()
            for key in all_keys:
                seg.component_ws[key] = (
                    seg.component_ws.get(key, 0.0)
                    + 0.5 * (seg.last_components.get(key, 0.0) + components.get(key, 0.0)) * wall_dt
                )
            seg.last_ts = snap_wall
            seg.last_elapsed = snapshot.elapsed
            seg.last_watts = watts
            seg.last_components = dict(components)

            crossed_minute = (int(snap_wall) // 60) > (int(seg.start_ts) // 60)
            if crossed_minute or (seg.last_ts - seg.start_ts) >= SAMPLE_SECONDS:
                self._flush_power_segment()
            self.energy_error = ""
        except SourceError as exc:
            self.break_energy_chain()
            self.energy_error = str(exc)

    def receive(self, snapshot: Snapshot):
        if self.stopping or self.suspended or snapshot.generation != self.generation:
            return

        if snapshot.error:
            self.connected = False
            self.error = snapshot.error
            self.live_power_watts = None
            self.live_power_components = {}
            self._flush_rollups_safe(flush_all=True, stamp_ts=self._last_valid_ts())
            self._flush_power_segment_safe()
            self.break_energy_chain()
            self.updated.emit()
            return

        now_wall = self.clock().timestamp()
        now_mono = self.elapsed_clock()
        snap_wall = snapshot.at.timestamp()
        age = now_wall - snap_wall
        elapsed = now_mono - snapshot.elapsed

        if (
            not (0.0 <= age <= MAX_GAP_SECONDS)
            or not (0.0 <= elapsed <= MAX_GAP_SECONDS)
            or abs(age - elapsed) > CLOCK_TOLERANCE_SECONDS
        ):
            self.connected = True
            self.error = "Sample expired or system clock changed; waiting for next snapshot."
            self.live_power_watts = None
            self.live_power_components = {}
            self._flush_power_segment_safe()
            self.break_energy_chain()
            self.updated.emit()
            return

        self.connected = True
        self.error = ""
        self.readings = snapshot.readings
        self.last_snapshot_at = snapshot.at
        self.last_snapshot_elapsed = snapshot.elapsed

        try:
            settings = self.store.load_settings()
            catalog = self.store.load_sensors()

            # Register new/returning sensors and heal upgraded unit/group metadata immediately.
            needs_upsert = [
                r
                for r in snapshot.readings
                if r.identity not in catalog
                or catalog[r.identity].archived
                or catalog[r.identity].unit != r.unit
                or catalog[r.identity].ui_group != r.ui_group
            ]
            if needs_upsert:
                catalog = self.store.upsert_sensors(snapshot.readings, int(snap_wall))

            enabled_identities = {ident for ident, meta in catalog.items() if meta.enabled}
            self.ring.record_snapshot(
                snapshot.readings,
                snap_wall,
                record_identities=enabled_identities,
            )

            # Flush completed 1-minute buckets to SQLite (1m + 15m rollups) once per minute.
            completed, ready_keys = self.ring.peek_completed_buckets(snap_wall, flush_all=False)
            if ready_keys:
                if completed:
                    self.store.flush_rollups(
                        completed,
                        readings=snapshot.readings,
                        now_ts=int(snap_wall),
                    )
                self.ring.commit_buckets(ready_keys)
                if completed:
                    self._maybe_prune(snap_wall, settings)

            # Decoupled energy accounting: integrate 2s power ticks and flush per minute.
            if self._compute_live_power(snapshot.readings, settings):
                self._accumulate_power(snapshot, settings)
        except (ValueError, sqlite3.Error) as exc:
            self.error = f"Database write error: {exc}"
            self.live_power_watts = None
            self.live_power_components = {}
            self.break_energy_chain()

        self.updated.emit()

    def stop(self):
        self.stopping = True
        if self._worker is not None:
            self._worker.request_stop()
            self._worker.wait(5000)
            self._worker = None
        self.flush_pending()
        self.break_energy_chain()
