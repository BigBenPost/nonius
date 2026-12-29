from __future__ import annotations

import bisect
import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from nonius.widgets.icons import (
    LIGHT_PALETTE,
    ThemePalette,
    display_font,
    font,
)

MIN_ZOOM_SPAN = 30.0


@dataclass(frozen=True)
class ChartPoint:
    ts: float
    avg: float
    min_val: float
    max_val: float
    p95_val: float | None = None


@dataclass(frozen=True)
class ChartSeries:
    key: str
    label: str
    color: str
    points: list[ChartPoint]
    gap_threshold: float = 180.0


@dataclass(frozen=True)
class ChartTrack:
    title: str
    unit: str
    series: list[ChartSeries]
    y_min: float | None = None
    y_max: float | None = None


@dataclass
class _CachedSpan:
    points: list[ChartPoint]
    pixel_points: list[QPointF]
    tangents: list[float]
    avg_path: QPainterPath | None
    env_path: QPainterPath | None
    isolated_pos: QPointF | None
    isolated_whisker: tuple[QPointF, QPointF] | None


@dataclass
class _CachedSeries:
    series: ChartSeries
    finite_points: list[ChartPoint]
    disp_spans: list[_CachedSpan]
    last_visible: tuple[QPointF, float] | None = None


@dataclass
class _CachedTrack:
    track: ChartTrack
    y_min: float
    y_max: float
    series: list[_CachedSeries]
    gap_segments: list[tuple[float, float]]
    peak_marker: tuple[QPointF, str] | None


def _is_finite_point(pt: ChartPoint) -> bool:
    return (
        math.isfinite(pt.ts)
        and math.isfinite(pt.avg)
        and math.isfinite(pt.min_val)
        and math.isfinite(pt.max_val)
    )


def _monotone_path_with_tangents(points: list[QPointF]) -> tuple[QPainterPath, list[float]]:
    """Fritsch-Carlson monotone cubic Hermite spline (C1 smooth, zero overshoot)."""
    pts = [pt for pt in points if math.isfinite(pt.x()) and math.isfinite(pt.y())]
    if not pts:
        return QPainterPath(), []
    path = QPainterPath(pts[0])
    n = len(pts)
    if n == 1:
        return path, [0.0]
    if n == 2:
        dx0 = pts[1].x() - pts[0].x()
        s0 = (pts[1].y() - pts[0].y()) / dx0 if dx0 > 0.0 else 0.0
        path.lineTo(pts[1])
        return path, [s0, s0]

    dx = [pts[i + 1].x() - pts[i].x() for i in range(n - 1)]
    slopes = [(pts[i + 1].y() - pts[i].y()) / dx[i] if dx[i] > 0.0 else 0.0 for i in range(n - 1)]

    tangents = [0.0] * n
    tangents[0] = slopes[0]
    tangents[-1] = slopes[-1]
    for i in range(1, n - 1):
        if slopes[i - 1] * slopes[i] <= 0.0 or dx[i - 1] <= 0.0 or dx[i] <= 0.0:
            tangents[i] = 0.0
        else:
            w1 = 2.0 * dx[i] + dx[i - 1]
            w2 = dx[i] + 2.0 * dx[i - 1]
            tangents[i] = (w1 + w2) / (w1 / slopes[i - 1] + w2 / slopes[i])

    for i in range(n - 1):
        d = slopes[i]
        if d == 0.0:
            tangents[i] = 0.0
            tangents[i + 1] = 0.0
            continue
        alpha = tangents[i] / d
        beta = tangents[i + 1] / d
        if alpha < 0.0:
            tangents[i] = 0.0
            alpha = 0.0
        if beta < 0.0:
            tangents[i + 1] = 0.0
            beta = 0.0
        hypot = math.hypot(alpha, beta)
        if hypot > 3.0:
            scale = 3.0 / hypot
            tangents[i] = scale * alpha * d
            tangents[i + 1] = scale * beta * d

    for i in range(n - 1):
        if dx[i] <= 0.0:
            path.lineTo(pts[i + 1])
            continue
        h = dx[i] / 3.0
        p1, p2 = pts[i], pts[i + 1]
        c1 = QPointF(p1.x() + h, p1.y() + tangents[i] * h)
        c2 = QPointF(p2.x() - h, p2.y() - tangents[i + 1] * h)
        path.cubicTo(c1, c2, p2)
    return path, tangents


def _monotone_path(points: list[QPointF]) -> QPainterPath:
    """Fritsch-Carlson monotone cubic Hermite spline (C1 smooth, zero overshoot)."""
    path, _tangents = _monotone_path_with_tangents(points)
    return path


def _eval_spline_y(span: _CachedSpan, px: float) -> float | None:
    """Evaluate exact pixel Y on a cached monotone cubic Hermite span at pixel X."""
    pts = span.pixel_points
    if not pts:
        return None
    if len(pts) == 1:
        return pts[0].y() if abs(px - pts[0].x()) <= 1.0 else None
    if px < pts[0].x() - 1e-4 or px > pts[-1].x() + 1e-4:
        return None
    idx = bisect.bisect_left(pts, px, key=lambda pt: pt.x())
    if idx <= 0:
        return pts[0].y()
    if idx >= len(pts):
        return pts[-1].y()
    p1, p2 = pts[idx - 1], pts[idx]
    dx = p2.x() - p1.x()
    if dx <= 1e-9:
        return p2.y()
    u = min(1.0, max(0.0, (px - p1.x()) / dx))
    if len(pts) == 2:
        return p1.y() + (p2.y() - p1.y()) * u
    h = dx / 3.0
    y0 = p1.y()
    y1 = p1.y() + span.tangents[idx - 1] * h
    y2 = p2.y() - span.tangents[idx] * h
    y3 = p2.y()
    om = 1.0 - u
    return (
        (om * om * om) * y0 + 3.0 * (om * om) * u * y1 + 3.0 * om * (u * u) * y2 + (u * u * u) * y3
    )


def _bucket_span(
    raw_span: list[ChartPoint],
    bucket_seconds: float,
    *,
    smooth: bool = True,
) -> list[ChartPoint]:
    """Screen-width time bucketing with exact min/max preservation."""
    span = [pt for pt in raw_span if _is_finite_point(pt)]
    if len(span) <= 2 or bucket_seconds <= 0.0:
        return span
    t0, t_last = span[0].ts, span[-1].ts
    if t_last - t0 <= bucket_seconds:
        return span

    buckets: list[ChartPoint] = []
    cur_idx = int(t0 // bucket_seconds)
    sum_t = 0.0
    sum_avg = 0.0
    mn = math.inf
    mx = -math.inf
    count = 0
    for pt in span:
        idx = int(pt.ts // bucket_seconds)
        if count and idx != cur_idx:
            buckets.append(ChartPoint(sum_t / count, sum_avg / count, mn, mx))
            sum_t = sum_avg = 0.0
            mn, mx = math.inf, -math.inf
            count = 0
        cur_idx = idx
        sum_t += pt.ts
        sum_avg += pt.avg
        mn = min(mn, pt.min_val)
        mx = max(mx, pt.max_val)
        count += 1
    if count:
        buckets.append(ChartPoint(sum_t / count, sum_avg / count, mn, mx))

    # Anchor exact span boundaries.
    buckets[0] = ChartPoint(t0, buckets[0].avg, buckets[0].min_val, buckets[0].max_val)
    buckets[-1] = ChartPoint(t_last, buckets[-1].avg, buckets[-1].min_val, buckets[-1].max_val)
    if not smooth or len(buckets) <= 2:
        return buckets

    # Keep raw bucket min/max untouched and clamp smoothed avg within each bucket's measured range.
    smoothed: list[ChartPoint] = [buckets[0]]
    for i in range(1, len(buckets) - 1):
        b = buckets[i]
        raw_smooth = 0.25 * buckets[i - 1].avg + 0.5 * b.avg + 0.25 * buckets[i + 1].avg
        clamped_avg = min(b.max_val, max(b.min_val, raw_smooth))
        smoothed.append(ChartPoint(b.ts, clamped_avg, b.min_val, b.max_val))
    smoothed.append(buckets[-1])
    return smoothed


def _split_spans(points: list[ChartPoint], gap_threshold: float) -> list[list[ChartPoint]]:
    spans: list[list[ChartPoint]] = []
    for pt in points:
        if not spans or (pt.ts - spans[-1][-1].ts) > gap_threshold:
            spans.append([pt])
        else:
            spans[-1].append(pt)
    return spans


def _visible_with_brackets(
    pts: list[ChartPoint],
    lower: float,
    upper: float,
    gap_threshold: float,
) -> list[ChartPoint]:
    """Slice points in [lower, upper] plus connected neighbors for smooth edge clipping."""
    if not pts:
        return []
    i0 = bisect.bisect_left(pts, lower, key=lambda pt: pt.ts)
    i1 = bisect.bisect_right(pts, upper, key=lambda pt: pt.ts)
    if i0 < i1:
        lo_i = i0 - 1 if (i0 > 0 and (pts[i0].ts - pts[i0 - 1].ts) <= gap_threshold) else i0
        hi_i = i1 + 1 if (i1 < len(pts) and (pts[i1].ts - pts[i1 - 1].ts) <= gap_threshold) else i1
        return pts[lo_i:hi_i]
    if 0 < i0 < len(pts) and (pts[i0].ts - pts[i0 - 1].ts) <= gap_threshold:
        return [pts[i0 - 1], pts[i0]]
    return []


def _format_axis_value(val: float, unit: str, y_span: float | None = None) -> str:
    if unit == "V":
        return f"{val:.2f}"
    if y_span is not None and y_span >= 10.0 and abs(val - round(val)) < 1e-6:
        return f"{round(val):.0f}"
    if abs(val) >= 10.0:
        return f"{val:.0f}"
    if abs(val) < 1e-6:
        return "0" if (y_span is None or y_span >= 10.0) else "0.0"
    return f"{val:.1f}"


def _format_tip_value(val: float, unit: str) -> str:
    if unit == "V":
        return f"{val:.3f} V"
    if unit in ("RPM", "MHz", "MB", "FPS"):
        return f"{val:,.0f} {unit}".strip()
    if unit == "%":
        return f"{val:.0f} %"
    return f"{val:.1f} {unit}".strip()


def _format_end_tag(val: float, unit: str) -> str:
    if unit == "V":
        return f"{val:.2f}"
    if unit in ("RPM", "MHz", "MB", "FPS"):
        return f"{val:,.0f}" if abs(val) < 10000 else f"{val / 1000.0:.1f}k"
    if unit == "%":
        return f"{val:.0f}%"
    return f"{val:.1f}" if abs(val) < 1000 else f"{val:.0f}"


class StackedSensorCharts(QWidget):
    """Pure-QPainter unit-grouped stacked synchronized charts with zoom and crosshair."""

    zoom_changed = Signal(bool)

    def __init__(self, *, track_height: int = 128, show_envelope: bool = True):
        super().__init__()
        self._palette: ThemePalette = LIGHT_PALETTE
        self._track_height = track_height
        self._show_envelope = show_envelope
        self.tracks: list[ChartTrack] = []
        self._finite_cache: list[list[list[ChartPoint]]] = []
        self._has_full_data: bool = False
        self._tracks_rev: int = 0
        self._render_cache_key: tuple | None = None
        self._render_cache: list[_CachedTrack] = []

        self.full_start: float = 0.0
        self.full_end: float = 3600.0
        self.view_start: float = 0.0
        self.view_end: float = 3600.0
        self.empty_message = "Waiting for sensor data…"

        self.hover_ts: float | None = None
        self.hover_pos: QPointF | None = None
        self._drag_start_x: float | None = None
        self._drag_cur_x: float | None = None

        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumHeight(track_height + 28)
        self.setAccessibleName("Synchronized multi-sensor history charts")

    def sizeHint(self) -> QSize:
        count = max(1, len(self.tracks))
        return QSize(560, count * self._track_height + 28)

    def minimumSizeHint(self) -> QSize:
        count = max(1, len(self.tracks))
        return QSize(240, count * max(64, self._track_height) + 28)

    @property
    def is_zoomed(self) -> bool:
        full_span = max(1.0, self.full_end - self.full_start)
        view_span = self.view_end - self.view_start
        return view_span < full_span * 0.995

    @property
    def show_envelope(self) -> bool:
        return self._show_envelope

    def set_palette(self, palette: ThemePalette):
        if palette != self._palette:
            self._palette = palette
            self.update()

    def set_show_envelope(self, enabled: bool):
        if self._show_envelope != enabled:
            self._show_envelope = enabled
            self._render_cache_key = None
            self.update()

    def set_track_height(self, height: int):
        new_h = max(84, height)
        if new_h != self._track_height:
            self._track_height = new_h
            self._render_cache_key = None
            self._update_min_height()
            self.update()

    def reset_zoom(self):
        self.view_start = self.full_start
        self.view_end = self.full_end
        self._drag_start_x = self._drag_cur_x = None
        self._render_cache_key = None
        self.zoom_changed.emit(False)
        self.update()

    def set_tracks(
        self,
        tracks: list[ChartTrack],
        start_ts: float,
        end_ts: float,
        *,
        preserve_zoom: bool = False,
        empty_message: str = "Waiting for sensor data…",
    ):
        was_zoomed = self.is_zoomed
        old_start, old_end = self.view_start, self.view_end
        self.tracks = tracks
        self.empty_message = empty_message
        self.full_start = float(start_ts) if math.isfinite(start_ts) else 0.0
        end_f = float(end_ts) if math.isfinite(end_ts) else self.full_start + 60.0
        self.full_end = max(self.full_start + 60.0, end_f)

        self._finite_cache = []
        has_data = False
        for tr in tracks:
            tr_pts: list[list[ChartPoint]] = []
            for s in tr.series:
                fpts = [pt for pt in s.points if _is_finite_point(pt)]
                tr_pts.append(fpts)
                if not has_data and _visible_with_brackets(
                    fpts, self.full_start, self.full_end, s.gap_threshold
                ):
                    has_data = True
            self._finite_cache.append(tr_pts)
        self._has_full_data = has_data
        self._tracks_rev += 1
        self._render_cache_key = None

        if preserve_zoom and was_zoomed:
            self.view_start = max(self.full_start, min(old_start, self.full_end - MIN_ZOOM_SPAN))
            self.view_end = min(self.full_end, max(old_end, self.view_start + MIN_ZOOM_SPAN))
            if self.is_zoomed != was_zoomed:
                self.zoom_changed.emit(self.is_zoomed)
        else:
            self.view_start = self.full_start
            self.view_end = self.full_end
            if was_zoomed:
                self.zoom_changed.emit(False)

        if self.hover_ts is not None and not (self.view_start <= self.hover_ts <= self.view_end):
            self.hover_ts = None
            self.hover_pos = None

        self._update_min_height()
        self.update()

    def _update_min_height(self):
        count = max(1, len(self.tracks))
        self.setMinimumHeight(count * self._track_height + 28)
        self.updateGeometry()

    def _layout_rects(self) -> tuple[list[tuple[QRectF, QRectF]], QRectF]:
        """Return ([(header_rect, plot_rect), ...], shared_axis_rect)."""
        n = max(1, len(self.tracks))
        left_pad = 42.0
        right_pad = 58.0 if self.width() >= 360 else 14.0
        axis_h = 24.0
        header_h = 22.0
        top_pad = 4.0
        avail_h = max(1.0, self.height() - top_pad - axis_h)
        per_h = avail_h / n
        hdr_h = min(header_h, max(10.0, per_h * 0.42))
        rects: list[tuple[QRectF, QRectF]] = []
        plot_w = max(1.0, self.width() - left_pad - right_pad)
        for i in range(n):
            y0 = top_pad + i * per_h
            hdr = QRectF(left_pad, y0, plot_w, hdr_h)
            plot_top = y0 + hdr_h + 2.0
            plot_h = max(1.0, (y0 + per_h) - plot_top - 6.0)
            plot = QRectF(left_pad, plot_top, plot_w, plot_h)
            rects.append((hdr, plot))
        axis_rect = QRectF(left_pad, max(0.0, self.height() - axis_h), plot_w, axis_h)
        return rects, axis_rect

    def _time_ticks(self, lower: float, upper: float, width: float) -> list[tuple[float, str]]:
        span = max(1.0, upper - lower)
        max_ticks = max(4, min(8, int(width // 95)))
        tz = datetime.fromtimestamp(lower).astimezone().tzinfo

        if span <= 180.0:
            candidates = (10, 15, 30, 60)
            step = candidates[-1]
            for cand in candidates:
                if span / cand <= max_ticks:
                    step = cand
                    break
            base = (
                datetime.fromtimestamp(lower, tz=tz)
                .replace(hour=0, minute=0, second=0, microsecond=0)
                .timestamp()
            )
            first = base + math.ceil((lower - base) / step) * step
            ticks: list[tuple[float, str]] = []
            ts = first
            while ts <= upper + 0.5:
                ticks.append((ts, datetime.fromtimestamp(ts, tz=tz).strftime("%H:%M:%S")))
                ts += step
            return ticks

        if span <= 7200.0:
            # 15m / 1h / short zoomed view: local-aligned minute steps (half-hour TZ safe).
            candidates = (60, 120, 300, 600, 900, 1200, 1800)
            step = candidates[-1]
            for cand in candidates:
                if span / cand <= max_ticks:
                    step = cand
                    break
            base = (
                datetime.fromtimestamp(lower, tz=tz)
                .replace(hour=0, minute=0, second=0, microsecond=0)
                .timestamp()
            )
            first = base + math.ceil((lower - base) / step) * step
            ticks = []
            ts = first
            while ts <= upper + 0.5:
                ticks.append((ts, datetime.fromtimestamp(ts, tz=tz).strftime("%H:%M")))
                ts += step
            return ticks

        if span <= 172800.0:
            # 1-2 day window: align to whole local hours with DST deduplication.
            span_hours = span / 3600.0
            step_h = 6
            for cand in (1, 2, 3, 4, 6, 8, 12):
                if span_hours / cand <= max_ticks:
                    step_h = cand
                    break
            start_local = datetime.fromtimestamp(lower, tz=tz).replace(
                minute=0, second=0, microsecond=0
            )
            cursor_naive = start_local.replace(tzinfo=None)
            if cursor_naive.replace(tzinfo=tz).timestamp() < lower - 0.5:
                cursor_naive += timedelta(hours=1)
            rem = cursor_naive.hour % step_h
            if rem:
                cursor_naive += timedelta(hours=step_h - rem)
            ticks = []
            seen_ts: set[int] = set()
            multi_day = (
                datetime.fromtimestamp(max(lower, upper - 1.0), tz=tz).date()
                != datetime.fromtimestamp(lower, tz=tz).date()
            )
            while True:
                cand_ts = cursor_naive.replace(tzinfo=tz).timestamp()
                if cand_ts > upper + 1.0:
                    break
                ts_key = round(cand_ts)
                if cand_ts >= lower - 1.0 and ts_key not in seen_ts:
                    seen_ts.add(ts_key)
                    real_dt = datetime.fromtimestamp(cand_ts, tz=tz)
                    if real_dt.hour == 0 and abs(cand_ts - upper) < 1.0 and not multi_day:
                        lbl = "24:00"
                    elif real_dt.hour == 0 and multi_day:
                        lbl = real_dt.strftime("%b %d")
                    else:
                        lbl = real_dt.strftime("%H:%M")
                    ticks.append((cand_ts, lbl))
                cursor_naive += timedelta(hours=step_h)
            return ticks

        # Multi-day window: clean local date ticks.
        span_days = span / 86400.0
        step_d = max(1, math.ceil(span_days / max_ticks))
        start_local = datetime.fromtimestamp(lower, tz=tz).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        cursor_naive = start_local.replace(tzinfo=None)
        if cursor_naive.replace(tzinfo=tz).timestamp() < lower - 0.5:
            cursor_naive += timedelta(days=1)
        ticks = []
        seen_ts = set()
        while True:
            cand_ts = cursor_naive.replace(tzinfo=tz).timestamp()
            if cand_ts > upper + 1.0:
                break
            ts_key = round(cand_ts)
            if cand_ts >= lower - 1.0 and ts_key not in seen_ts:
                seen_ts.add(ts_key)
                ticks.append((cand_ts, datetime.fromtimestamp(cand_ts, tz=tz).strftime("%b %d")))
            cursor_naive += timedelta(days=step_d)
        return ticks

    @staticmethod
    def _track_y_bounds(
        track: ChartTrack,
        lower: float,
        upper: float,
        *,
        finite_series: list[list[ChartPoint]] | None = None,
    ) -> tuple[float, float]:
        series_lists = (
            finite_series
            if finite_series is not None
            else [[pt for pt in s.points if _is_finite_point(pt)] for s in track.series]
        )
        vals: list[float] = []
        for pts in series_lists:
            i0 = bisect.bisect_left(pts, lower, key=lambda pt: pt.ts)
            i1 = bisect.bisect_right(pts, upper, key=lambda pt: pt.ts)
            for pt in pts[i0:i1]:
                vals.append(pt.min_val)
                vals.append(pt.max_val)
        if not vals:
            for pts in series_lists:
                for pt in pts:
                    vals.append(pt.min_val)
                    vals.append(pt.max_val)
        if not vals:
            lo = track.y_min if (track.y_min is not None and math.isfinite(track.y_min)) else 0.0
            hi = track.y_max if (track.y_max is not None and math.isfinite(track.y_max)) else 100.0
            return lo, max(lo + 1.0, hi)

        raw_min, raw_max = min(vals), max(vals)
        if track.unit == "°C":
            if track.y_min is not None and math.isfinite(track.y_min):
                lo = track.y_min
            else:
                floored = math.floor((raw_min - 8.0) / 10.0) * 10.0
                lo = floored if raw_min < 0.0 else max(0.0, floored)
            if track.y_max is not None and math.isfinite(track.y_max):
                hi = track.y_max
            else:
                hi = max(lo + 20.0, math.ceil((raw_max + 8.0) / 10.0) * 10.0)
            return lo, max(lo + 1.0, hi)

        if track.unit == "%":
            lo = track.y_min if (track.y_min is not None and math.isfinite(track.y_min)) else 0.0
            hi = track.y_max if (track.y_max is not None and math.isfinite(track.y_max)) else 100.0
            return lo, max(lo + 1.0, hi)

        if track.unit == "V":
            pad = max(0.08, (raw_max - raw_min) * 0.25)
            lo = (
                track.y_min
                if (track.y_min is not None and math.isfinite(track.y_min))
                else math.floor((raw_min - pad) * 10.0) / 10.0
            )
            hi = (
                track.y_max
                if (track.y_max is not None and math.isfinite(track.y_max))
                else math.ceil((raw_max + pad) * 10.0) / 10.0
            )
            return lo, max(lo + 0.2, hi)

        # Generic units (W, RPM, MHz, MB, A, L/h, KB/s, MB/s, FPS, "").
        mag = max(abs(raw_min), abs(raw_max), 0.1)
        step = 10.0 ** math.floor(math.log10(mag))
        if track.y_min is not None and math.isfinite(track.y_min):
            lo = track.y_min
        elif raw_min < 0.0:
            lo = math.floor(raw_min * 1.15 / step) * step
        else:
            lo = 0.0

        if track.y_max is not None and math.isfinite(track.y_max):
            hi = track.y_max
        elif raw_max <= 0.0 and raw_min < 0.0:
            hi = 0.0
        else:
            peak = max(raw_max, lo + 0.1)
            hi_step = 10.0 ** math.floor(math.log10(max(peak, 0.1)))
            hi = max(hi_step * 2.0, math.ceil(peak * 1.15 / hi_step) * hi_step)

        min_span = 0.2 if mag < 1.0 else 1.0
        return lo, max(lo + min_span, hi)

    def _ensure_render_cache(
        self,
        rects: list[tuple[QRectF, QRectF]],
    ) -> list[_CachedTrack]:
        key = (
            self._tracks_rev,
            self.view_start,
            self.view_end,
            self.width(),
            self.height(),
            self._show_envelope,
            self._track_height,
        )
        if key == self._render_cache_key:
            return self._render_cache

        lower, upper = self.view_start, self.view_end
        time_span = max(1.0, upper - lower)
        cached_tracks: list[_CachedTrack] = []

        for t_idx, (track, (_hdr_rect, plot_rect)) in enumerate(
            zip(self.tracks, rects, strict=False)
        ):
            finite_lists = (
                self._finite_cache[t_idx]
                if t_idx < len(self._finite_cache)
                else [[pt for pt in s.points if _is_finite_point(pt)] for s in track.series]
            )
            y_min, y_max = self._track_y_bounds(track, lower, upper, finite_series=finite_lists)
            y_span = max(1e-6, y_max - y_min)

            def pos_of(ts: float, val: float, pr=plot_rect, ylo=y_min, ysp=y_span) -> QPointF:
                clamped = min(ylo + ysp, max(ylo, val))
                return QPointF(
                    pr.left() + (ts - lower) / time_span * pr.width(),
                    pr.bottom() - (clamped - ylo) / ysp * pr.height(),
                )

            bucket_sec = max(0.0, time_span * 4.5 / max(plot_rect.width(), 1.0))
            cached_series: list[_CachedSeries] = []
            coverage_intervals: list[tuple[float, float]] = []
            active_thresholds: list[float] = []
            best_peak: tuple[tuple[float, float], QPointF, str] | None = None

            for series, fpts in zip(track.series, finite_lists, strict=False):
                if fpts:
                    active_thresholds.append(series.gap_threshold)
                vis_pts = _visible_with_brackets(fpts, lower, upper, series.gap_threshold)
                raw_spans = _split_spans(vis_pts, series.gap_threshold) if vis_pts else []

                # Track union of recorded coverage (including bracketing sentinels across gaps).
                i0 = bisect.bisect_left(fpts, lower, key=lambda pt: pt.ts)
                i1 = bisect.bisect_right(fpts, upper, key=lambda pt: pt.ts)
                if i0 > 0:
                    prev_ts = fpts[i0 - 1].ts
                    coverage_intervals.append((prev_ts, prev_ts))
                for sp in raw_spans:
                    coverage_intervals.append((sp[0].ts, sp[-1].ts))
                if i1 < len(fpts):
                    next_ts = fpts[i1].ts
                    coverage_intervals.append((next_ts, next_ts))

                has_rollup_spread = any(
                    pt.max_val > pt.min_val + 1e-6 for sp in raw_spans for pt in sp
                )
                use_smooth = not self._show_envelope and not has_rollup_spread

                cached_spans: list[_CachedSpan] = []
                for sp in raw_spans:
                    disp_sp = _bucket_span(sp, bucket_sec, smooth=use_smooth)
                    if not disp_sp:
                        continue
                    pixel_pts = [pos_of(pt.ts, pt.avg) for pt in disp_sp]
                    if len(disp_sp) > 1:
                        avg_path, tangents = _monotone_path_with_tangents(pixel_pts)
                        env_path: QPainterPath | None = None
                        if self._show_envelope and any(
                            pt.max_val > pt.min_val + 1e-6 for pt in disp_sp
                        ):
                            top_pts = [pos_of(pt.ts, pt.max_val) for pt in disp_sp]
                            bot_pts = [pos_of(pt.ts, pt.min_val) for pt in reversed(disp_sp)]
                            env_path = QPainterPath(top_pts[0])
                            for tp in top_pts[1:]:
                                env_path.lineTo(tp)
                            for bp in bot_pts:
                                env_path.lineTo(bp)
                            env_path.closeSubpath()
                        cached_spans.append(
                            _CachedSpan(
                                points=disp_sp,
                                pixel_points=pixel_pts,
                                tangents=tangents,
                                avg_path=avg_path,
                                env_path=env_path,
                                isolated_pos=None,
                                isolated_whisker=None,
                            )
                        )
                    else:
                        pt0 = disp_sp[0]
                        whisker: tuple[QPointF, QPointF] | None = None
                        if self._show_envelope and pt0.max_val > pt0.min_val + 1e-6:
                            whisker = (pos_of(pt0.ts, pt0.max_val), pos_of(pt0.ts, pt0.min_val))
                        cached_spans.append(
                            _CachedSpan(
                                points=disp_sp,
                                pixel_points=pixel_pts,
                                tangents=[0.0],
                                avg_path=None,
                                env_path=None,
                                isolated_pos=pixel_pts[0],
                                isolated_whisker=whisker,
                            )
                        )

                    for pt, qpt in zip(disp_sp, pixel_pts, strict=True):
                        if lower <= pt.ts <= upper:
                            score = (pt.avg, pt.max_val)
                            if best_peak is None or score > best_peak[0]:
                                best_peak = (score, qpt, series.color)

                last_vis: tuple[QPointF, float] | None = None
                for sp in cached_spans:
                    for pt, qpt in zip(sp.points, sp.pixel_points, strict=True):
                        if lower <= pt.ts <= upper:
                            last_vis = (qpt, pt.avg)

                cached_series.append(
                    _CachedSeries(
                        series=series,
                        finite_points=fpts,
                        disp_spans=cached_spans,
                        last_visible=last_vis,
                    )
                )

            # Compute lane-level interior unrecorded gaps across all active series.
            gap_segments: list[tuple[float, float]] = []
            if coverage_intervals:
                coverage_intervals.sort(key=lambda iv: iv[0])
                merge_tol = min(active_thresholds) if active_thresholds else 0.0
                merged: list[list[float]] = [[coverage_intervals[0][0], coverage_intervals[0][1]]]
                for a, b in coverage_intervals[1:]:
                    if a <= merged[-1][1] + merge_tol:
                        merged[-1][1] = max(merged[-1][1], b)
                    else:
                        merged.append([a, b])
                for prev_iv, next_iv in zip(merged, merged[1:], strict=False):
                    g0 = max(lower, prev_iv[1])
                    g1 = min(upper, next_iv[0])
                    if g1 <= g0:
                        continue
                    x0 = pos_of(g0, y_min).x() + (4.0 if prev_iv[1] >= lower else 0.0)
                    x1 = pos_of(g1, y_min).x() - (4.0 if next_iv[0] <= upper else 0.0)
                    if x1 > x0 + 3.0:
                        gap_segments.append((x0, x1))

            peak_marker = (best_peak[1], best_peak[2]) if best_peak is not None else None
            cached_tracks.append(
                _CachedTrack(
                    track=track,
                    y_min=y_min,
                    y_max=y_max,
                    series=cached_series,
                    gap_segments=gap_segments,
                    peak_marker=peak_marker,
                )
            )

        self._render_cache_key = key
        self._render_cache = cached_tracks
        return cached_tracks

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self._palette
        rects, axis_rect = self._layout_rects()
        lower, upper = self.view_start, self.view_end
        time_span = max(1.0, upper - lower)

        if not self.tracks or not self._has_full_data:
            p.setPen(QColor(pal.text_3))
            p.setFont(font(13))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.empty_message)
            return

        cached_tracks = self._ensure_render_cache(rects)

        # Shared X-axis ticks at bottom (clamped so edge labels never clip).
        p.setFont(font(10))
        p.setPen(QColor(pal.axis))
        fm_axis = p.fontMetrics()
        last_plot_bottom = rects[-1][1].bottom() if rects else axis_rect.top()
        for ts, lbl in self._time_ticks(lower, upper, axis_rect.width()):
            x = axis_rect.left() + (ts - lower) / time_span * axis_rect.width()
            p.save()
            p.setPen(QPen(QColor(pal.line_2), 1.0))
            p.drawLine(QPointF(x, last_plot_bottom), QPointF(x, last_plot_bottom + 3.5))
            p.restore()
            lbl_w = max(44.0, float(fm_axis.horizontalAdvance(lbl) + 6))
            lx = max(0.0, min(float(self.width()) - lbl_w, x - lbl_w / 2.0))
            if x + lbl_w / 2.0 > self.width():
                align = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            elif x - lbl_w / 2.0 < 0.0:
                align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            else:
                align = Qt.AlignmentFlag.AlignCenter
            p.drawText(QRectF(lx, axis_rect.top() + 3.0, lbl_w, 18.0), align, lbl)

        tooltip_rows: list[tuple[int, str, str, str]] = []
        in_gap_everywhere = self.hover_ts is not None
        hovered_lane_idx = 0
        show_end_tags = self.width() >= 360

        for idx, (ctr, (hdr_rect, plot_rect)) in enumerate(zip(cached_tracks, rects, strict=False)):
            track = ctr.track
            y_min, y_max = ctr.y_min, ctr.y_max
            y_span = max(1e-6, y_max - y_min)

            if self.hover_pos is not None:
                if hdr_rect.top() <= self.hover_pos.y() <= plot_rect.bottom() + 8.0:
                    hovered_lane_idx = idx

            # Lane header + overflow-safe right-aligned legends.
            p.setFont(font(12, weight=QFont.Weight.DemiBold))
            p.setPen(QColor(pal.text))
            title_text = f"{track.title} ({track.unit})" if track.unit else track.title
            title_w = float(p.fontMetrics().horizontalAdvance(title_text))
            p.drawText(
                hdr_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, title_text
            )

            p.setFont(font(11))
            fm_leg = p.fontMetrics()
            avail_leg_w = max(0.0, hdr_rect.width() - title_w - 14.0)
            items_w = [(s, float(fm_leg.horizontalAdvance(s.label)) + 25.0) for s in track.series]
            shown_legends: list[tuple[ChartSeries, float]] = []
            hidden_count = 0
            if sum(w for _, w in items_w) <= avail_leg_w:
                shown_legends = items_w
            else:
                budget = max(0.0, avail_leg_w - 30.0)
                used_w = 0.0
                for s_item, w_item in items_w:
                    if used_w + w_item <= budget:
                        shown_legends.append((s_item, w_item))
                        used_w += w_item
                    else:
                        break
                hidden_count = len(items_w) - len(shown_legends)

            rx = hdr_rect.right()
            if hidden_count > 0 and avail_leg_w >= 26.0:
                more_lbl = f"+{hidden_count}"
                mw = float(fm_leg.horizontalAdvance(more_lbl)) + 4.0
                rx -= mw
                p.setPen(QColor(pal.text_3))
                p.drawText(
                    QRectF(rx, hdr_rect.top(), mw, hdr_rect.height()),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    more_lbl,
                )
                rx -= 8.0

            for s_item, _w_item in reversed(shown_legends):
                tw = float(fm_leg.horizontalAdvance(s_item.label))
                rx -= tw
                p.setPen(QColor(pal.text_2))
                p.drawText(
                    QRectF(rx, hdr_rect.top(), tw + 2.0, hdr_rect.height()),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    s_item.label,
                )
                rx -= 13.0
                p.save()
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(s_item.color))
                p.drawEllipse(QPointF(rx + 4.0, hdr_rect.center().y()), 3.5, 3.5)
                p.restore()
                rx -= 12.0

            # Clean horizontal gridlines: solid baseline + subtle dashed upper ticks.
            p.setFont(display_font(10, QFont.Weight.Normal))
            grid_pen = QPen(QColor(pal.grid), 1.0)
            grid_pen.setDashPattern([2.0, 4.0])
            base_pen = QPen(QColor(pal.baseline), 1.0)
            for g in range(3):
                frac = g / 2.0
                val = y_min + frac * y_span
                y = plot_rect.bottom() - frac * plot_rect.height()
                p.setPen(base_pen if g == 0 else grid_pen)
                p.drawLine(QPointF(plot_rect.left(), y), QPointF(plot_rect.right(), y))
                p.setPen(QColor(pal.axis))
                p.drawText(
                    QRectF(0.0, y - 8.0, plot_rect.left() - 8.0, 16.0),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    _format_axis_value(val, track.unit, y_span),
                )

            def pos_of(ts: float, val: float, pr=plot_rect, ylo=y_min, ysp=y_span) -> QPointF:
                clamped = min(ylo + ysp, max(ylo, val))
                return QPointF(
                    pr.left() + (ts - lower) / time_span * pr.width(),
                    pr.bottom() - (clamped - ylo) / ysp * pr.height(),
                )

            p.save()
            p.setClipRect(plot_rect.adjusted(-4.0, -4.0, 5.0, 4.0))

            # Lane-level dotted baseline across unrecorded gaps.
            if ctr.gap_segments:
                p.save()
                gap_pen = QPen(
                    QColor(pal.moss_2), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap
                )
                gap_pen.setDashPattern([1.0, 3.5])
                p.setPen(gap_pen)
                for x0, x1 in ctr.gap_segments:
                    p.drawLine(
                        QPointF(x0, plot_rect.bottom() - 0.5),
                        QPointF(x1, plot_rect.bottom() - 0.5),
                    )
                p.restore()

            end_tags: list[list] = []
            for cseries in ctr.series:
                series = cseries.series
                line_color = QColor(series.color)
                line_pen = QPen(
                    line_color,
                    2.0,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
                env_color = QColor(series.color)
                env_color.setAlpha(30)

                for sp in cseries.disp_spans:
                    if sp.avg_path is not None:
                        if sp.env_path is not None:
                            p.save()
                            p.fillPath(sp.env_path, env_color)
                            p.restore()
                        p.save()
                        p.setBrush(Qt.BrushStyle.NoBrush)
                        p.strokePath(sp.avg_path, line_pen)
                        p.restore()
                    elif sp.isolated_pos is not None:
                        if sp.isolated_whisker is not None:
                            w_top, w_bot = sp.isolated_whisker
                            whisk_color = QColor(series.color)
                            whisk_color.setAlpha(128)
                            p.save()
                            p.setPen(
                                QPen(
                                    whisk_color, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap
                                )
                            )
                            p.drawLine(w_top, w_bot)
                            p.drawLine(
                                QPointF(w_top.x() - 2.5, w_top.y()),
                                QPointF(w_top.x() + 2.5, w_top.y()),
                            )
                            p.drawLine(
                                QPointF(w_bot.x() - 2.5, w_bot.y()),
                                QPointF(w_bot.x() + 2.5, w_bot.y()),
                            )
                            p.restore()
                        p.save()
                        p.setPen(Qt.PenStyle.NoPen)
                        p.setBrush(line_color)
                        p.drawEllipse(sp.isolated_pos, 3.0, 3.0)
                        p.restore()

                if cseries.last_visible is not None:
                    end_pos, end_val = cseries.last_visible
                    p.save()
                    p.setPen(QPen(QColor(pal.card), 1.8))
                    p.setBrush(line_color)
                    p.drawEllipse(end_pos, 3.3, 3.3)
                    p.restore()
                    if show_end_tags:
                        end_tags.append([end_pos.y(), series.color, end_val])

            # Drag-to-zoom highlight band.
            if self._drag_start_x is not None and self._drag_cur_x is not None:
                rx0 = max(plot_rect.left(), min(self._drag_start_x, self._drag_cur_x))
                rx1 = min(plot_rect.right(), max(self._drag_start_x, self._drag_cur_x))
                if rx1 > rx0 + 2.0:
                    band = QRectF(rx0, plot_rect.top(), rx1 - rx0, plot_rect.height())
                    p.save()
                    band_fill = QColor(pal.accent)
                    band_fill.setAlpha(34)
                    p.fillRect(band, band_fill)
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(QPen(QColor(pal.accent), 1.0))
                    p.drawRect(band)
                    p.restore()

            # Synced hover crosshair & curve-attached marker dots.
            if self.hover_ts is not None and lower <= self.hover_ts <= upper:
                hx = plot_rect.left() + (self.hover_ts - lower) / time_span * plot_rect.width()
                p.save()
                cross_pen = QPen(QColor(pal.text_3), 1.0)
                cross_pen.setDashPattern([2.5, 3.5])
                p.setPen(cross_pen)
                p.drawLine(QPointF(hx, plot_rect.top()), QPointF(hx, plot_rect.bottom()))
                p.restore()

                for cseries in ctr.series:
                    series = cseries.series
                    nearest = self._nearest_point_in_list(
                        cseries.finite_points,
                        series.gap_threshold,
                        self.hover_ts,
                        lower,
                        upper,
                    )
                    if nearest is None:
                        continue
                    in_gap_everywhere = False
                    raw_pos = pos_of(nearest.ts, nearest.avg)
                    curve_y = self._eval_series_y(cseries.disp_spans, raw_pos.x())
                    pt_pos = QPointF(raw_pos.x(), curve_y if curve_y is not None else raw_pos.y())
                    p.save()
                    p.setPen(QPen(QColor(series.color), 2.0))
                    p.setBrush(QColor(pal.card))
                    p.drawEllipse(pt_pos, 3.8, 3.8)
                    p.restore()
                    val_str = _format_tip_value(nearest.avg, track.unit)
                    if self._show_envelope and nearest.max_val > nearest.min_val + 1e-4:
                        lo_s = _format_axis_value(nearest.min_val, track.unit)
                        hi_s = _format_axis_value(nearest.max_val, track.unit)
                        val_str = f"{val_str}  [{lo_s}–{hi_s}]"
                    tooltip_rows.append((idx, series.color, series.label, val_str))
            p.restore()

            # Right-gutter series end-value pill tags (up to 4 per lane, collision-avoided).
            if show_end_tags and end_tags:
                end_tags.sort(key=lambda item: item[0])
                tag_h = 18.0
                min_gap = tag_h + 2.0
                shown_tags = end_tags[:4]
                for k in range(1, len(shown_tags)):
                    if shown_tags[k][0] - shown_tags[k - 1][0] < min_gap:
                        shown_tags[k][0] = shown_tags[k - 1][0] + min_gap
                # Clamp cleanly inside lane vertical bounds.
                max_y = plot_rect.bottom() - tag_h / 2.0
                if shown_tags[-1][0] > max_y:
                    shift = shown_tags[-1][0] - max_y
                    for item in shown_tags:
                        item[0] -= shift
                min_y = plot_rect.top() + tag_h / 2.0
                if shown_tags[0][0] < min_y:
                    shown_tags[0][0] = min_y
                    for k in range(1, len(shown_tags)):
                        if shown_tags[k][0] - shown_tags[k - 1][0] < min_gap:
                            shown_tags[k][0] = shown_tags[k - 1][0] + min_gap

                p.save()
                p.setFont(display_font(10, QFont.Weight.Medium))
                tag_x = plot_rect.right() + 8.0
                tag_w = max(42.0, min(48.0, float(self.width()) - tag_x - 2.0))
                for ty, tcol, tval in shown_tags:
                    if ty + tag_h / 2.0 > plot_rect.bottom() + 4.0:
                        continue
                    trect = QRectF(tag_x, ty - tag_h / 2.0, tag_w, tag_h)
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QColor(tcol))
                    p.drawRoundedRect(trect, 5.0, 5.0)
                    p.setPen(QColor(pal.tag_ink))
                    txt = _format_end_tag(tval, track.unit)
                    p.drawText(trect, Qt.AlignmentFlag.AlignCenter, txt)
                p.restore()

            # Subtle divider between stacked lanes.
            if idx < len(self.tracks) - 1:
                p.setPen(QPen(QColor(pal.hair), 1.0))
                div_y = plot_rect.bottom() + 4.0
                p.drawLine(QPointF(plot_rect.left(), div_y), QPointF(plot_rect.right(), div_y))

        # Unified floating themed tooltip (only when hover_ts is inside current view).
        if (
            self.hover_ts is not None
            and self.hover_pos is not None
            and lower <= self.hover_ts <= upper
        ):
            self._paint_tooltip(p, rects[0][1], tooltip_rows, hovered_lane_idx, in_gap_everywhere)

    @staticmethod
    def _eval_series_y(disp_spans: list[_CachedSpan], px: float) -> float | None:
        for sp in disp_spans:
            y = _eval_spline_y(sp, px)
            if y is not None:
                return y
        return None

    @staticmethod
    def _nearest_point_in_list(
        pts: list[ChartPoint],
        gap_threshold: float,
        target_ts: float,
        lower: float,
        upper: float,
    ) -> ChartPoint | None:
        if not pts:
            return None
        idx = bisect.bisect_left(pts, target_ts, key=lambda pt: pt.ts)
        view_span = max(1.0, upper - lower)

        # Strictly inside an interior unrecorded gap?
        if 0 < idx < len(pts):
            left_pt = pts[idx - 1]
            right_pt = pts[idx]
            if (right_pt.ts - left_pt.ts) > gap_threshold:
                edge_tol = min(gap_threshold * 0.15, max(5.0, view_span * 0.015))
                in_view = [pt for pt in (left_pt, right_pt) if lower <= pt.ts <= upper]
                if not in_view:
                    return None
                best = min(in_view, key=lambda pt: abs(pt.ts - target_ts))
                return best if abs(best.ts - target_ts) <= edge_tol else None

        candidates = [
            pts[i] for i in (idx - 1, idx) if 0 <= i < len(pts) and lower <= pts[i].ts <= upper
        ]
        if not candidates:
            return None
        best = min(candidates, key=lambda pt: abs(pt.ts - target_ts))
        if target_ts < pts[0].ts or target_ts > pts[-1].ts:
            edge_tol = min(gap_threshold * 0.5, max(5.0, view_span * 0.02))
            return best if abs(best.ts - target_ts) <= edge_tol else None
        if abs(best.ts - target_ts) > gap_threshold:
            return None
        return best

    @staticmethod
    def _nearest_point(
        series: ChartSeries,
        target_ts: float,
        lower: float | None = None,
        upper: float | None = None,
    ) -> ChartPoint | None:
        pts = [pt for pt in series.points if _is_finite_point(pt)]
        if not pts:
            return None
        lo = pts[0].ts if lower is None else lower
        hi = pts[-1].ts if upper is None else upper
        return StackedSensorCharts._nearest_point_in_list(
            pts, series.gap_threshold, target_ts, lo, hi
        )

    def _paint_tooltip(
        self,
        p: QPainter,
        ref_plot: QRectF,
        rows: list[tuple[int, str, str, str]],
        hovered_lane_idx: int,
        in_gap: bool,
    ):
        assert self.hover_ts is not None and self.hover_pos is not None
        span = self.view_end - self.view_start
        fmt_str = "%H:%M:%S" if span <= 3600 else "%b %d %H:%M" if span > 86400 else "%H:%M"
        header = datetime.fromtimestamp(self.hover_ts).strftime(fmt_str)

        p.save()
        hdr_font = font(11, weight=QFont.Weight.DemiBold)
        row_font = font(11)
        p.setFont(hdr_font)
        hdr_w = p.fontMetrics().horizontalAdvance(header) + 24
        p.setFont(row_font)
        fm = p.fontMetrics()

        line_h = 18.0
        max_rows_by_h = max(1, int((self.height() - 44.0) // line_h))
        max_rows = min(6, max_rows_by_h)

        if in_gap or not rows:
            lines: list[tuple[str, str, str]] = [("", "Unrecorded gap / offline", "")]
        else:
            ordered = [r for r in rows if r[0] == hovered_lane_idx] + [
                r for r in rows if r[0] != hovered_lane_idx
            ]
            flat = [(col, lbl, val) for _lane, col, lbl, val in ordered]
            if len(flat) > max_rows:
                if max_rows >= 2:
                    more = len(flat) - (max_rows - 1)
                    lines = flat[: max_rows - 1] + [("", f"+{more} more", "")]
                else:
                    lines = flat[:1]
            else:
                lines = flat

        max_w = hdr_w
        for col, lbl, val in lines:
            prefix = 18 if col else 4
            row_w = (
                prefix + fm.horizontalAdvance(lbl) + (16 + fm.horizontalAdvance(val) if val else 0)
            )
            max_w = max(max_w, row_w)
        avail_w = max(80.0, float(self.width()) - 8.0)
        box_w = min(310.0, avail_w, max(min(168.0, avail_w), float(max_w + 22)))
        box_h = 30.0 + len(lines) * line_h + 6.0

        bx = self.hover_pos.x() + 16.0
        if bx + box_w > ref_plot.right():
            bx = self.hover_pos.x() - box_w - 16.0
        bx = max(4.0, min(float(self.width()) - box_w - 4.0, bx))
        by = max(4.0, min(float(self.height()) - box_h - 4.0, self.hover_pos.y() - 18.0))
        rect = QRectF(bx, by, box_w, box_h)

        pal = self._palette
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(pal.tip_bg))
        p.drawRoundedRect(rect, 10.0, 10.0)

        p.setFont(hdr_font)
        p.setPen(QColor(pal.tip_header))
        p.drawText(
            QRectF(bx + 11.0, by + 6.0, max(1.0, box_w - 22.0), 18.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            header,
        )

        p.setFont(row_font)
        y = by + 28.0
        for color, lbl, val in lines:
            text_x = bx + (24.0 if color else 11.0)
            if color:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(color))
                p.drawEllipse(QPointF(bx + 15.0, y + line_h / 2.0), 3.3, 3.3)
            val_w = float(fm.horizontalAdvance(val)) if val else 0.0
            lbl_avail = max(16.0, (bx + box_w - 11.0) - text_x - (val_w + 10.0 if val else 0.0))
            elided_lbl = fm.elidedText(lbl, Qt.TextElideMode.ElideRight, int(lbl_avail))
            p.setPen(QColor(pal.tip_fg if color else pal.tip_muted))
            p.drawText(
                QRectF(text_x, y, lbl_avail, line_h),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                elided_lbl,
            )
            if val:
                p.setPen(QColor(pal.tip_fg))
                p.drawText(
                    QRectF(bx + 11.0, y, max(1.0, box_w - 22.0), line_h),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    val,
                )
            y += line_h
        p.restore()

    def _x_to_ts(self, x: float) -> float | None:
        rects, _ = self._layout_rects()
        if not rects:
            return None
        pr = rects[0][1]
        if pr.width() <= 0:
            return None
        frac = min(1.0, max(0.0, (x - pr.left()) / pr.width()))
        return self.view_start + frac * (self.view_end - self.view_start)

    def mouseMoveEvent(self, event):
        pos = event.position()
        ts = self._x_to_ts(pos.x())
        if ts is None:
            return
        self.hover_ts = ts
        self.hover_pos = pos
        if self._drag_start_x is not None:
            self._drag_cur_x = pos.x()
        self.update()

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if not self.tracks or not self._has_full_data:
            return
        rects, _ = self._layout_rects()
        if not rects:
            return
        pr = rects[0][1]
        x = event.position().x()
        if x < pr.left() or x > pr.right():
            return
        self._drag_start_x = x
        self._drag_cur_x = x
        self.update()

    def mouseReleaseEvent(self, event):
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._drag_start_x is not None
            and self._drag_cur_x is not None
        ):
            was_zoomed = self.is_zoomed
            if abs(self._drag_cur_x - self._drag_start_x) > 12.0:
                t0 = self._x_to_ts(min(self._drag_start_x, self._drag_cur_x))
                t1 = self._x_to_ts(max(self._drag_start_x, self._drag_cur_x))
                if t0 is not None and t1 is not None and (t1 - t0) >= MIN_ZOOM_SPAN:
                    self.view_start = max(self.full_start, t0)
                    self.view_end = min(self.full_end, t1)
                    self._render_cache_key = None
                    if self.is_zoomed != was_zoomed:
                        self.zoom_changed.emit(self.is_zoomed)
            self._drag_start_x = self._drag_cur_x = None
            if not self.rect().contains(event.position().toPoint()):
                self.hover_ts = None
                self.hover_pos = None
            self.update()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.is_zoomed:
            self.reset_zoom()

    def wheelEvent(self, event):
        if not (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            event.ignore()
            return
        if not self.tracks or not self._has_full_data:
            event.ignore()
            return
        delta = event.angleDelta().y()
        if delta == 0:
            event.ignore()
            return
        anchor = self._x_to_ts(event.position().x())
        if anchor is None:
            event.ignore()
            return
        was_zoomed = self.is_zoomed
        factor = 0.78 if delta > 0 else 1.28
        span = self.view_end - self.view_start
        full_span = self.full_end - self.full_start
        min_span = min(MIN_ZOOM_SPAN, full_span)
        new_span = max(min_span, min(full_span, span * factor))
        ratio = (anchor - self.view_start) / max(1.0, span)
        new_start = anchor - ratio * new_span
        new_end = new_start + new_span
        if new_start < self.full_start:
            new_start = self.full_start
            new_end = min(self.full_end, new_start + new_span)
        if new_end > self.full_end:
            new_end = self.full_end
            new_start = max(self.full_start, new_end - new_span)
        self.view_start = new_start
        self.view_end = new_end
        self._render_cache_key = None
        if self.is_zoomed != was_zoomed:
            self.zoom_changed.emit(self.is_zoomed)
        self.update()
        event.accept()

    def leaveEvent(self, event):
        if self._drag_start_x is None:
            self.hover_ts = None
            self.hover_pos = None
            self.update()
