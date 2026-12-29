from __future__ import annotations

import math
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass

from nonius.aida64 import SensorReading

MAX_PENDING_BUCKETS = 4096


def percentile_r7(values: list[float], p: float = 0.95) -> float:
    """Compute linear-interpolated percentile (Hyndman-Fan R-7) over non-empty values."""
    if not values:
        raise ValueError("percentile_r7 requires non-empty values.")
    ordered = sorted(values)
    n = len(ordered)
    if n == 1:
        return ordered[0]
    pos = p * (n - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return ordered[lo]
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


@dataclass(frozen=True)
class MinuteAggregate:
    identity: tuple[str, str]
    bucket_ts: int
    min_val: float
    max_val: float
    sum_val: float
    sample_count: int
    p95_val: float


@dataclass(frozen=True)
class SeriesStats:
    min_val: float
    avg_val: float
    p95_val: float | None
    max_val: float
    peak_ts: float
    sample_count: int


class RingBuffer:
    """In-memory high-resolution time-series buffer (15m / 1h) + 1-minute bucket accumulator."""

    def __init__(self, horizon_seconds: int = 3600):
        self._horizon = max(900, int(horizon_seconds))
        self._series: dict[tuple[str, str], deque[tuple[float, float]]] = {}
        self._latest: dict[tuple[str, str], SensorReading] = {}
        self._latest_ts: dict[tuple[str, str], float] = {}
        self._last_snapshot_ts: float | None = None
        # Pending 1-minute raw sample lists keyed by (identity, bucket_ts).
        self._pending: dict[tuple[tuple[str, str], int], list[float]] = {}

    @property
    def horizon_seconds(self) -> int:
        return self._horizon

    def set_horizon(self, horizon_seconds: int, now_ts: float | None = None):
        self._horizon = max(900, int(horizon_seconds))
        if now_ts is not None:
            self._prune_memory(now_ts)

    @property
    def last_snapshot_ts(self) -> float | None:
        return self._last_snapshot_ts

    def latest_readings(self) -> dict[tuple[str, str], SensorReading]:
        return dict(self._latest)

    def latest_reading(self, identity: tuple[str, str]) -> SensorReading | None:
        return self._latest.get(identity)

    def latest_timestamp(self, identity: tuple[str, str]) -> float | None:
        return self._latest_ts.get(identity)

    def record_snapshot(
        self,
        readings: list[SensorReading],
        ts: float,
        *,
        record_identities: set[tuple[str, str]] | None = None,
    ):
        """Record a live snapshot in memory and accumulate enabled sensors for 1m SQLite flush."""
        if self._last_snapshot_ts is not None and ts < self._last_snapshot_ts:
            # Guard against wall-clock rollback across all tracked series, including sleeping ones.
            for buf in self._series.values():
                while buf and buf[-1][0] >= ts:
                    buf.pop()
        self._last_snapshot_ts = ts
        bucket_ts = (int(ts) // 60) * 60
        cutoff = ts - self._horizon
        current_latest: dict[tuple[str, str], SensorReading] = {}
        for reading in readings:
            ident = reading.identity
            current_latest[ident] = reading
            self._latest_ts[ident] = ts
            buf = self._series.get(ident)
            if buf is None:
                buf = deque(maxlen=4096)
                self._series[ident] = buf
            if buf and ts <= buf[-1][0]:
                while buf and buf[-1][0] >= ts:
                    buf.pop()
            buf.append((ts, reading.value))
            while buf and buf[0][0] < cutoff:
                buf.popleft()
            if record_identities is None or ident in record_identities:
                self._pending.setdefault((ident, bucket_ts), []).append(reading.value)
        self._latest = current_latest
        self._prune_memory(ts)
        self._bound_pending()

    def _prune_memory(self, now_ts: float):
        cutoff = now_ts - self._horizon
        for buf in self._series.values():
            while buf and buf[0][0] < cutoff:
                buf.popleft()

    def _bound_pending(self):
        excess = len(self._pending) - MAX_PENDING_BUCKETS
        if excess <= 0:
            return
        oldest = sorted(self._pending.keys(), key=lambda item: (item[1], item[0]))[:excess]
        for key in oldest:
            self._pending.pop(key, None)

    def clear_category(self, category: str):
        """Purge in-memory series, latest values, and pending buckets for one sensor category."""
        for ident in [k for k in self._series if k[0] == category]:
            del self._series[ident]
        for ident in [k for k in self._latest if k[0] == category]:
            del self._latest[ident]
        for ident in [k for k in self._latest_ts if k[0] == category]:
            del self._latest_ts[ident]
        for key in [k for k in self._pending if k[0][0] == category]:
            del self._pending[key]

    def peek_completed_buckets(
        self,
        current_ts: float | None = None,
        *,
        flush_all: bool = False,
    ) -> tuple[list[MinuteAggregate], list[tuple[tuple[str, str], int]]]:
        """Snapshot completed 1-minute buckets without removing them until committed."""
        if not self._pending:
            return [], []
        active_bucket = None if flush_all or current_ts is None else (int(current_ts) // 60) * 60
        ready_keys = sorted(
            (
                key
                for key in self._pending
                if flush_all or active_bucket is None or key[1] < active_bucket
            ),
            key=lambda item: (item[1], item[0]),
        )
        if not ready_keys:
            return [], []
        aggregates: list[MinuteAggregate] = []
        committed_keys: list[tuple[tuple[str, str], int]] = []
        for key in ready_keys:
            values = self._pending.get(key)
            if not values:
                committed_keys.append(key)
                continue
            ident, bucket_ts = key
            aggregates.append(
                MinuteAggregate(
                    identity=ident,
                    bucket_ts=bucket_ts,
                    min_val=min(values),
                    max_val=max(values),
                    sum_val=sum(values),
                    sample_count=len(values),
                    p95_val=percentile_r7(values, 0.95),
                )
            )
            committed_keys.append(key)
        return aggregates, committed_keys

    def commit_buckets(self, keys: list[tuple[tuple[str, str], int]]):
        """Remove previously peeked bucket keys after SQLite persistence succeeds."""
        for key in keys:
            self._pending.pop(key, None)

    def pop_completed_buckets(
        self,
        current_ts: float | None = None,
        *,
        flush_all: bool = False,
    ) -> list[MinuteAggregate]:
        """Drain completed 1-minute buckets (or all buckets on suspend / clean shutdown)."""
        aggregates, keys = self.peek_completed_buckets(current_ts, flush_all=flush_all)
        if keys:
            self.commit_buckets(keys)
        return aggregates

    def pending_count(self) -> int:
        return len(self._pending)

    def query_series(
        self,
        identity: tuple[str, str],
        start_ts: float,
        end_ts: float,
    ) -> list[tuple[float, float]]:
        buf = self._series.get(identity)
        if not buf:
            return []
        return [(ts, val) for ts, val in buf if start_ts <= ts <= end_ts]

    def query_total_power(
        self,
        energy_identities: Iterable[tuple[str, str]],
        overhead_watts: float,
        start_ts: float,
        end_ts: float,
    ) -> list[tuple[float, float]]:
        """Compute aligned in-memory Total Power (Model) points without SQLite reads."""
        identities = list(dict.fromkeys(energy_identities))
        if not identities:
            return []
        overhead = float(overhead_watts)
        if not math.isfinite(overhead):
            overhead = 0.0
        totals: dict[float, float] = {}
        for ident in identities:
            buf = self._series.get(ident)
            if not buf:
                continue
            for ts, val in buf:
                if start_ts <= ts <= end_ts:
                    totals[ts] = totals.get(ts, 0.0) + val
        if not totals:
            return []
        return [(ts, totals[ts] + overhead) for ts in sorted(totals)]

    def summary(
        self,
        identity: tuple[str, str],
        start_ts: float,
        end_ts: float,
    ) -> SeriesStats | None:
        pts = self.query_series(identity, start_ts, end_ts)
        if not pts:
            return None
        vals = [v for _, v in pts]
        peak_ts, peak_val = max(pts, key=lambda item: item[1])
        return SeriesStats(
            min_val=min(vals),
            avg_val=sum(vals) / len(vals),
            p95_val=percentile_r7(vals, 0.95),
            max_val=peak_val,
            peak_ts=peak_ts,
            sample_count=len(vals),
        )
