from __future__ import annotations

import math
import struct
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from PySide6.QtCore import QDate, QEvent, QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter, QWheelEvent

from nonius.storage import DayTotal, day_bounds
from nonius.widgets import (
    CARD,
    MOSS,
    RUST,
    SAND,
    SLATE,
    ChartPoint,
    ChartSeries,
    ChartTrack,
    DailyBars,
    HaloDot,
    MiniSparkline,
    PowerSundial,
    StackedSensorCharts,
    SundialDateEdit,
    bucket_quarter_hours,
    draw_nonius_mark,
    nonius_icon,
)
from nonius.widgets.charts import (
    _bucket_span,
    _format_axis_value,
    _monotone_path,
    _split_spans,
)
from nonius.widgets.icons import ICON_SIZES


def _mouse_event(kind: QEvent.Type, pos: QPointF, button=Qt.MouseButton.NoButton):
    buttons = button if kind != QEvent.Type.MouseButtonRelease else Qt.MouseButton.NoButton
    return QMouseEvent(kind, pos, pos, button, buttons, Qt.KeyboardModifier.NoModifier)


def _wheel_event(pos: QPointF, delta_y: int, modifiers: Qt.KeyboardModifier):
    return QWheelEvent(
        pos,
        pos,
        QPoint(0, 0),
        QPoint(0, delta_y),
        Qt.MouseButton.NoButton,
        modifiers,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )


def test_monotone_path_preserves_bounds_and_edge_cases():
    assert _monotone_path([]).isEmpty()
    single = _monotone_path([QPointF(10.0, 20.0)])
    assert single.elementCount() == 1 and single.currentPosition() == QPointF(10.0, 20.0)
    assert not _monotone_path([QPointF(0.0, 10.0), QPointF(0.0, 40.0)]).isEmpty()
    assert _monotone_path([QPointF(math.nan, 1.0), QPointF(1.0, math.inf)]).isEmpty()

    for values in (
        [(0, 0), (60, 100), (120, 100), (180, 0)],
        [(0, 0), (60, 0), (120, 100)],
        [(0, 100), (1, 0), (90, 100)],
    ):
        path = _monotone_path([QPointF(x, y) for x, y in values])
        previous_x = -1.0
        for index in range(301):
            pt = path.pointAtPercent(index / 300)
            assert -1e-9 <= pt.y() <= 100.0 + 1e-9
            assert pt.x() >= previous_x - 1e-9
            previous_x = pt.x()


def test_bucket_span_preserves_min_max_spikes_and_edge_cases():
    assert _bucket_span([], 10.0) == []
    single = [ChartPoint(100.0, 50.0, 50.0, 50.0)]
    assert _bucket_span(single, 10.0) == single

    # Identical timestamps return safely without division by zero.
    same_ts = [ChartPoint(100.0, 40.0, 40.0, 40.0), ChartPoint(100.0, 60.0, 60.0, 60.0)]
    assert len(_bucket_span(same_ts, 10.0)) == 2

    # Step edge + sharp single-bucket spike must never fabricate fake min/max or halve the peak.
    step_and_spike = [
        ChartPoint(0.0, 50.0, 50.0, 50.0),
        ChartPoint(10.0, 50.0, 50.0, 50.0),
        ChartPoint(20.0, 90.0, 90.0, 90.0),
        ChartPoint(30.0, 50.0, 50.0, 50.0),
        ChartPoint(40.0, 50.0, 50.0, 50.0),
    ]
    for smooth in (False, True):
        out = _bucket_span(step_and_spike, 10.0, smooth=smooth)
        assert out[0].ts == 0.0
        assert out[-1].ts == 40.0
        # Bucket at t=10 must NOT fabricate max_val=60.
        assert out[1].min_val == 50.0 and out[1].max_val == 50.0 and out[1].avg == 50.0
        # Peak bucket at t=20 must retain true peak 90.0.
        assert out[2].max_val == 90.0 and out[2].avg == 90.0

    # Non-finite entries are filtered out cleanly.
    dirty = step_and_spike + [ChartPoint(50.0, math.nan, 0.0, 100.0)]
    assert all(math.isfinite(pt.avg) for pt in _bucket_span(dirty, 10.0))


def test_split_spans_thresholds():
    # 2s live threshold
    pts_2s = [ChartPoint(t, 50.0, 50.0, 50.0) for t in (0.0, 2.0, 4.0, 30.0, 32.0)]
    assert [len(sp) for sp in _split_spans(pts_2s, 20.0)] == [3, 2]
    # 1m rollup threshold
    pts_1m = [ChartPoint(t, 50.0, 50.0, 50.0) for t in (0.0, 60.0, 300.0, 360.0)]
    assert [len(sp) for sp in _split_spans(pts_1m, 180.0)] == [2, 2]
    # 15m archive threshold
    pts_15m = [ChartPoint(t, 50.0, 50.0, 50.0) for t in (0.0, 900.0, 3600.0)]
    assert [len(sp) for sp in _split_spans(pts_15m, 1800.0)] == [2, 1]


@pytest.mark.parametrize("show_envelope", [False, True])
def test_stacked_charts_isolated_point_does_not_leak_brush_onto_following_span(qapp, show_envelope):
    day = date(2026, 12, 27)
    lower, _ = day_bounds(day)
    chart = StackedSensorCharts(track_height=200, show_envelope=show_envelope)
    chart.resize(800, 260)

    pts = [ChartPoint(lower + m * 60, 50.0, 48.0, 52.0) for m in range(0, 121, 10)]
    # Isolated single-point span (with min/max spread for whisker when show_envelope=True).
    pts.append(ChartPoint(lower + 180 * 60, 30.0, 22.0, 42.0))
    # Subsequent multi-point arch: starts/ends at 30, peaks at 90.
    arch = (
        [(m, 30.0) for m in range(240, 301, 10)]
        + [(m, 90.0) for m in range(360, 481, 10)]
        + [(m, 30.0) for m in range(540, 601, 10)]
    )
    pts.extend(ChartPoint(lower + m * 60, v, v, v) for m, v in arch)

    track = ChartTrack(
        "Power",
        "W",
        [ChartSeries("pwr", "Total", MOSS, pts, gap_threshold=900.0)],
        y_min=0.0,
        y_max=110.0,
    )
    chart.set_tracks([track], lower, lower + 660 * 60)

    image = QImage(chart.size(), QImage.Format.Format_ARGB32)
    image.fill(QColor(CARD))
    chart.render(image)

    (_, plot_rect) = chart._layout_rects()[0][0]
    x_mid = round(plot_rect.left() + (420 * 60) / (660 * 60) * plot_rect.width())
    y_interior = round(plot_rect.bottom() - (65.0 / 110.0) * plot_rect.height())
    interior = image.pixelColor(x_mid, y_interior)
    # Interior under the arch must stay light card background (no solid MOSS fill leak).
    assert interior.red() > 210 and interior.green() > 210 and interior.blue() > 205


def test_stacked_charts_track_y_bounds_negative_small_and_nonfinite():
    # Negative temperature (°C) must not clamp to 0.
    neg_t = ChartTrack(
        "Chiller",
        "°C",
        [ChartSeries("t", "Subzero", SLATE, [ChartPoint(100.0, -12.0, -15.0, -5.0)])],
    )
    lo, hi = StackedSensorCharts._track_y_bounds(neg_t, 0.0, 200.0)
    assert lo <= -15.0 and hi > -5.0

    # Negative current (A) must not clamp to 0.
    neg_a = ChartTrack(
        "Current",
        "A",
        [ChartSeries("a", "Battery", SLATE, [ChartPoint(100.0, -20.0, -30.0, -10.0)])],
    )
    lo, hi = StackedSensorCharts._track_y_bounds(neg_a, 0.0, 200.0)
    assert lo <= -30.0 and hi == 0.0

    # Negative voltage rail (-12 V).
    neg_v = ChartTrack(
        "Voltage",
        "V",
        [ChartSeries("v", "-12V", SLATE, [ChartPoint(100.0, -12.0, -12.05, -11.95)])],
    )
    lo, hi = StackedSensorCharts._track_y_bounds(neg_v, 0.0, 200.0)
    assert lo < -12.05 and hi > -11.95

    # Small wattage (< 1 W) must not be squashed onto a 0..20 scale.
    small_w = ChartTrack(
        "Power",
        "W",
        [ChartSeries("w", "DIMM", MOSS, [ChartPoint(100.0, 0.6, 0.4, 0.8)])],
    )
    lo, hi = StackedSensorCharts._track_y_bounds(small_w, 0.0, 200.0)
    assert lo == 0.0 and 0.8 < hi <= 2.0

    # Explicit overrides honored across % and reversed °C bounds guarded.
    pct_override = ChartTrack("%", "%", [], y_min=20.0, y_max=80.0)
    assert StackedSensorCharts._track_y_bounds(pct_override, 0.0, 100.0) == (20.0, 80.0)
    pct_with_data = ChartTrack(
        "%",
        "%",
        [ChartSeries("u", "CPU", MOSS, [ChartPoint(10.0, 50.0, 50.0, 50.0)])],
        y_min=20.0,
        y_max=80.0,
    )
    assert StackedSensorCharts._track_y_bounds(pct_with_data, 0.0, 100.0) == (20.0, 80.0)
    bad_temp = ChartTrack(
        "T",
        "°C",
        [ChartSeries("t", "CPU", RUST, [ChartPoint(10.0, 50.0, 50.0, 50.0)])],
        y_min=80.0,
        y_max=60.0,
    )
    lo, hi = StackedSensorCharts._track_y_bounds(bad_temp, 0.0, 100.0)
    assert hi > lo

    # Non-finite points do not crash.
    bad_pts = ChartTrack(
        "Bad",
        "°C",
        [
            ChartSeries(
                "b",
                "Corrupt",
                RUST,
                [
                    ChartPoint(10.0, math.nan, math.nan, math.nan),
                    ChartPoint(20.0, math.inf, -math.inf, math.inf),
                ],
            )
        ],
    )
    lo, hi = StackedSensorCharts._track_y_bounds(bad_pts, 0.0, 100.0)
    assert math.isfinite(lo) and math.isfinite(hi) and hi > lo


def test_stacked_charts_axis_formatting_and_time_ticks(qapp):
    assert _format_axis_value(0.0, "W", 200.0) == "0"
    assert _format_axis_value(0.0, "RPM", 5000.0) == "0"
    assert _format_axis_value(0.0, "W", 1.0) == "0.0"
    assert _format_axis_value(1.25, "V", 0.5) == "1.25"

    chart = StackedSensorCharts()
    day = date(2026, 12, 27)
    lower, upper = day_bounds(day)

    # Short < 3 min zoom produces HH:MM:SS ticks.
    short_ticks = chart._time_ticks(lower + 3600.0, lower + 3690.0, 600.0)
    assert len(short_ticks) >= 3
    assert all(len(lbl) == 8 and lbl.count(":") == 2 for _, lbl in short_ticks)

    # Full single day ends at 24:00.
    day_ticks = chart._time_ticks(lower, upper, 800.0)
    assert any(lbl == "24:00" for _, lbl in day_ticks)

    # Multi-day window produces date ticks.
    multi_ticks = chart._time_ticks(lower, lower + 7 * 86400.0, 800.0)
    assert len(multi_ticks) >= 4
    assert all("Dec" in lbl or "Jan" in lbl for _, lbl in multi_ticks)


def test_stacked_charts_zoom_bracketing_and_gap_zoom(qapp):
    day = date(2026, 12, 27)
    lower, _ = day_bounds(day)
    chart = StackedSensorCharts(track_height=160, show_envelope=False)
    chart.resize(700, 220)

    # 15m archive buckets with a 2-hour unrecorded gap from 01:00 to 03:00.
    pts = [
        ChartPoint(lower + m * 60.0, 60.0, 60.0, 60.0) for m in (0, 15, 30, 45, 60, 180, 195, 210)
    ]
    track = ChartTrack(
        "Temp",
        "°C",
        [ChartSeries("t", "CPU", RUST, pts, gap_threshold=1800.0)],
        y_min=0.0,
        y_max=100.0,
    )
    chart.set_tracks([track], lower, lower + 240 * 60.0)

    # 1. Zoom strictly between two connected 15m buckets (00:02 to 00:12): curve stays visible.
    chart.view_start = lower + 2 * 60.0
    chart.view_end = lower + 12 * 60.0
    chart._render_cache_key = None
    image = QImage(chart.size(), QImage.Format.Format_ARGB32)
    image.fill(QColor(CARD))
    chart.render(image)
    cached = chart._render_cache[0]
    assert len(cached.series[0].disp_spans) == 1
    assert cached.series[0].disp_spans[0].avg_path is not None

    # 2. Zoom strictly inside the unrecorded gap (01:30 to 02:30): renders gap baseline.
    chart.view_start = lower + 90 * 60.0
    chart.view_end = lower + 150 * 60.0
    chart._render_cache_key = None
    image.fill(QColor(CARD))
    chart.render(image)
    cached = chart._render_cache[0]
    assert len(cached.gap_segments) == 1
    assert cached.series[0].disp_spans == []


def test_stacked_charts_multi_series_gaps_peak_and_cache(qapp):
    day = date(2026, 12, 27)
    lower, _ = day_bounds(day)
    chart = StackedSensorCharts(track_height=140, show_envelope=True)
    chart.resize(700, 200)

    # series[0] is completely empty; series[1] has a real interior gap and a peak.
    s_empty = ChartSeries("s0", "Sleeping GPU", SAND, [], gap_threshold=180.0)
    s_active = ChartSeries(
        "s1",
        "CPU",
        MOSS,
        [
            ChartPoint(lower + m * 60.0, 40.0 + m * 0.2, 38.0 + m * 0.2, 42.0 + m * 0.2)
            for m in range(0, 30)
        ]
        + [
            ChartPoint(lower + m * 60.0, 80.0 if m == 70 else 50.0, 48.0, 85.0 if m == 70 else 52.0)
            for m in range(60, 90)
        ],
        gap_threshold=180.0,
    )
    chart.set_tracks([ChartTrack("Power", "W", [s_empty, s_active])], lower, lower + 90 * 60.0)
    assert not chart.grab().toImage().isNull()

    cached = chart._render_cache[0]
    # Gap baseline and peak marker still render even when series[0] is empty.
    assert len(cached.gap_segments) == 1
    assert cached.peak_marker is not None
    assert cached.peak_marker[1] == MOSS

    # Render cache object is reused across hover mouseMoveEvents (O(1) hover repaint).
    cache_before = chart._render_cache
    (_, pr) = chart._layout_rects()[0][0]
    chart.mouseMoveEvent(
        _mouse_event(QEvent.Type.MouseMove, QPointF(pr.center().x(), pr.center().y()))
    )
    assert not chart.grab().toImage().isNull()
    assert chart._render_cache is cache_before

    # When another series covers the gap continuously, lane-level gap baseline disappears.
    s_full = ChartSeries(
        "s0",
        "Always-On",
        SAND,
        [ChartPoint(lower + m * 60.0, 30.0, 30.0, 30.0) for m in range(0, 90)],
        gap_threshold=180.0,
    )
    chart.set_tracks([ChartTrack("Power", "W", [s_full, s_active])], lower, lower + 90 * 60.0)
    assert not chart.grab().toImage().isNull()
    assert chart._render_cache[0].gap_segments == []


def test_stacked_charts_nearest_point_gap_and_zoom_bounds():
    # Gap of 300 s with gap_threshold=180 s (between 1x and 2x threshold).
    pts = [
        ChartPoint(0.0, 40.0, 40.0, 40.0),
        ChartPoint(60.0, 45.0, 45.0, 45.0),
        ChartPoint(360.0, 70.0, 70.0, 70.0),
        ChartPoint(420.0, 75.0, 75.0, 75.0),
    ]
    series = ChartSeries("s", "CPU", MOSS, pts, gap_threshold=180.0)

    # Center of gap (t=210) is 150s from both ends (<= 180s!) — must still be reported as a gap.
    assert StackedSensorCharts._nearest_point(series, 210.0, 0.0, 420.0) is None
    # Inside span (t=30) snaps cleanly.
    hit = StackedSensorCharts._nearest_point(series, 30.0, 0.0, 420.0)
    assert hit is not None and hit.ts in (0.0, 60.0)
    # Off-screen point outside zoomed [lower, upper] must not be returned.
    assert StackedSensorCharts._nearest_point(series, 100.0, 100.0, 300.0) is None


def test_stacked_charts_interactions_drag_wheel_and_preserve_zoom(qapp):
    day = date(2026, 12, 27)
    lower, _ = day_bounds(day)
    chart = StackedSensorCharts(track_height=120, show_envelope=True)
    chart.resize(800, 260)

    pts = [ChartPoint(lower + s * 10.0, 50.0 + (s % 20), 48.0, 72.0) for s in range(360)]
    chart.set_tracks(
        [ChartTrack("Temp", "°C", [ChartSeries("t", "CPU", RUST, pts, 30.0)])],
        lower,
        lower + 3600.0,
    )
    zoom_events: list[bool] = []
    chart.zoom_changed.connect(zoom_events.append)

    (_, pr) = chart._layout_rects()[0][0]
    y_mid = pr.center().y()

    # Plain wheel (without Ctrl) must be ignored so parent QScrollArea can scroll.
    plain_wheel = _wheel_event(QPointF(pr.center().x(), y_mid), 120, Qt.KeyboardModifier.NoModifier)
    chart.wheelEvent(plain_wheel)
    assert not plain_wheel.isAccepted()
    assert not chart.is_zoomed

    # Drag starting in Y-axis gutter must be ignored.
    chart.mousePressEvent(
        _mouse_event(QEvent.Type.MouseButtonPress, QPointF(10.0, y_mid), Qt.MouseButton.LeftButton)
    )
    assert chart._drag_start_x is None

    # Drag < 12 px must not zoom.
    x0 = pr.left() + 100.0
    chart.mousePressEvent(
        _mouse_event(QEvent.Type.MouseButtonPress, QPointF(x0, y_mid), Qt.MouseButton.LeftButton)
    )
    chart.mouseMoveEvent(_mouse_event(QEvent.Type.MouseMove, QPointF(x0 + 8.0, y_mid)))
    chart.mouseReleaseEvent(
        _mouse_event(
            QEvent.Type.MouseButtonRelease, QPointF(x0 + 8.0, y_mid), Qt.MouseButton.LeftButton
        )
    )
    assert not chart.is_zoomed

    # Valid drag-zoom to 180 s, then down to ~36 s.
    x_a = pr.left() + pr.width() * 0.40
    x_b = pr.left() + pr.width() * 0.45  # 180 s
    chart.mousePressEvent(
        _mouse_event(QEvent.Type.MouseButtonPress, QPointF(x_a, y_mid), Qt.MouseButton.LeftButton)
    )
    chart.mouseMoveEvent(_mouse_event(QEvent.Type.MouseMove, QPointF(x_b, y_mid)))
    chart.mouseReleaseEvent(
        _mouse_event(QEvent.Type.MouseButtonRelease, QPointF(x_b, y_mid), Qt.MouseButton.LeftButton)
    )
    assert chart.is_zoomed
    assert zoom_events == [True]

    # Drag again down to ~36 s (0.2 * 180 = 36 s), releasing outside widget to verify hover cleanup.
    x_c = pr.left() + pr.width() * 0.20
    x_d = pr.left() + pr.width() * 0.40
    chart.mousePressEvent(
        _mouse_event(QEvent.Type.MouseButtonPress, QPointF(x_c, y_mid), Qt.MouseButton.LeftButton)
    )
    chart.mouseMoveEvent(_mouse_event(QEvent.Type.MouseMove, QPointF(x_d, y_mid)))
    chart.mouseReleaseEvent(
        _mouse_event(QEvent.Type.MouseButtonRelease, QPointF(x_d, -20.0), Qt.MouseButton.LeftButton)
    )
    span_before_wheel = chart.view_end - chart.view_start
    assert 30.0 <= span_before_wheel <= 40.0
    assert chart.hover_ts is None and chart.hover_pos is None

    # Ctrl+wheel UP (zoom IN) from 36 s must narrow toward 30 s, NEVER jump OUT to 60 s!
    ctrl_wheel = _wheel_event(
        QPointF(pr.center().x(), y_mid), 120, Qt.KeyboardModifier.ControlModifier
    )
    chart.wheelEvent(ctrl_wheel)
    assert ctrl_wheel.isAccepted()
    assert (chart.view_end - chart.view_start) <= span_before_wheel
    assert (chart.view_end - chart.view_start) >= 30.0 - 1e-6

    # Double-click resets zoom and emits False.
    chart.mouseDoubleClickEvent(
        _mouse_event(
            QEvent.Type.MouseButtonDblClick,
            QPointF(pr.center().x(), y_mid),
            Qt.MouseButton.LeftButton,
        )
    )
    assert not chart.is_zoomed
    assert zoom_events[-1] is False

    # set_tracks(..., preserve_zoom=True) emitting zoom_changed(False) when clamping un-zooms.
    chart.view_start = lower + 2700.0
    chart.view_end = lower + 3600.0
    chart.hover_ts = lower + 2800.0
    chart.hover_pos = QPointF(pr.center().x(), y_mid)
    assert chart.is_zoomed
    chart.set_tracks(
        chart.tracks,
        lower + 2700.0,
        lower + 3600.0,
        preserve_zoom=True,
    )
    assert not chart.is_zoomed
    assert zoom_events[-1] is False


def test_stacked_charts_tiny_height_legend_overflow_and_tooltip(qapp):
    day = date(2026, 12, 27)
    lower, _ = day_bounds(day)
    chart = StackedSensorCharts(track_height=100, show_envelope=True)
    # 8 series in 2 lanes (tests >6 tooltip truncation + legend overflow).
    series_a = [
        ChartSeries(
            f"t{i}",
            f"Very Long Temperature Sensor Name {i}",
            RUST,
            [ChartPoint(lower + m * 60.0, 55.0 + i, 50.0 + i, 62.0 + i) for m in range(20)],
        )
        for i in range(5)
    ]
    series_b = [
        ChartSeries(
            f"p{i}",
            f"Power Rail {i}",
            MOSS,
            [
                ChartPoint(lower + m * 60.0, 80.0 + i * 10, 75.0 + i * 10, 95.0 + i * 10)
                for m in range(20)
            ],
        )
        for i in range(3)
    ]
    chart.set_tracks(
        [ChartTrack("Thermals", "°C", series_a), ChartTrack("Power", "W", series_b)],
        lower,
        lower + 20 * 60.0,
    )
    assert chart.sizeHint().height() == 2 * 100 + 28
    assert chart.minimumSizeHint().height() == 2 * 100 + 28

    # Tiny height must produce non-overlapping rects and render safely with tooltip active.
    chart.resize(260, 90)
    rects, axis_rect = chart._layout_rects()
    assert rects[0][1].bottom() <= rects[1][0].top()
    assert rects[1][1].bottom() <= axis_rect.top()
    chart.mouseMoveEvent(_mouse_event(QEvent.Type.MouseMove, QPointF(240.0, 70.0)))
    assert not chart.grab().toImage().isNull()


def test_sundial_buckets_and_renders(qapp):
    day = date(2026, 12, 27)
    lower, _ = day_bounds(day)
    points = [
        (lower + 8 * 3600 + 60, 100.0),
        (lower + 8 * 3600 + 120, 140.0),
        (lower + 14 * 3600 + 1800, 220.0),
    ]
    slots = bucket_quarter_hours(day, points)
    assert len(slots) == 96
    assert slots[32] == 120.0
    assert slots[58] == 220.0
    assert slots[0] == 0.0

    for dark in (True, False):
        dial = PowerSundial(dark=dark, size=180)
        dial.set_data(day, points, datetime(2026, 12, 27, 14, 40).astimezone())
        assert dial.now_hour is not None
        assert 14.5 < dial.now_hour < 14.8
        assert not dial.grab().toImage().isNull()


def test_sundial_dst_23h_and_25h_alignment(qapp):
    ny = ZoneInfo("America/New_York")

    # 2026-03-08: 23-hour spring-forward day (02:00 -> 03:00 skipped).
    spring_day = date(2026, 3, 8)
    spring_pts = [
        (datetime(2026, 3, 8, 1, 30, tzinfo=ny).timestamp(), 80.0),
        (datetime(2026, 3, 8, 3, 0, tzinfo=ny).timestamp(), 90.0),
        (datetime(2026, 3, 8, 12, 0, tzinfo=ny).timestamp(), 150.0),
        (datetime(2026, 3, 8, 23, 45, tzinfo=ny).timestamp(), 110.0),
    ]
    s_slots = bucket_quarter_hours(spring_day, spring_pts, zone=ny)
    assert s_slots[6] == 80.0  # 01:30
    assert all(s_slots[i] == 0.0 for i in range(8, 12))  # skipped 02:xx hour
    assert s_slots[12] == 90.0  # 03:00
    assert s_slots[48] == 150.0  # 12:00 aligns with cardinal 12
    assert s_slots[95] == 110.0  # 23:45 aligns with last slot

    dial = PowerSundial(dark=True, size=168)
    dial.set_data(spring_day, spring_pts, datetime(2026, 3, 8, 12, 0, tzinfo=ny), zone=ny)
    assert dial.now_hour == pytest.approx(12.0)

    # 2026-11-01: 25-hour fall-back day (01:00..02:00 occurs twice).
    fall_day = date(2026, 11, 1)
    fall_pts = [
        (datetime(2026, 11, 1, 1, 15, fold=0, tzinfo=ny).timestamp(), 100.0),
        (datetime(2026, 11, 1, 1, 15, fold=1, tzinfo=ny).timestamp(), 200.0),
        (datetime(2026, 11, 1, 12, 0, tzinfo=ny).timestamp(), 160.0),
        (datetime(2026, 11, 1, 23, 0, tzinfo=ny).timestamp(), 70.0),
        (datetime(2026, 11, 1, 23, 45, tzinfo=ny).timestamp(), 95.0),
    ]
    f_slots = bucket_quarter_hours(fall_day, fall_pts, zone=ny)
    assert f_slots[5] == pytest.approx(150.0)  # both 01:15 folds averaged cleanly
    assert f_slots[48] == 160.0  # 12:00 aligns with cardinal 12
    assert f_slots[92] == 70.0  # 23:00 NOT crushed into slot 95
    assert f_slots[95] == 95.0

    dial.set_data(fall_day, fall_pts, datetime(2026, 11, 1, 12, 0, tzinfo=ny), zone=ny)
    assert dial.now_hour == pytest.approx(12.0)


def test_sundial_hit_testing_hover_signal_and_zero_watts(qapp):
    day = date(2026, 12, 27)
    lower, _ = day_bounds(day)
    dial = PowerSundial(dark=True, size=168)
    # Slot 0 has recorded 0.0 W; slot 24 (06:00) has 120.0 W; slot 48 (12:00) has no samples.
    dial.set_data(
        day,
        [(lower + 60.0, 0.0), (lower + 6 * 3600.0 + 60.0, 120.0)],
        datetime(2026, 12, 27, 6, 0).astimezone(),
    )
    cx, cy = dial.width() / 2.0, dial.height() / 2.0
    r_mid = ((dial.R0 + dial.RMAX) / 2.0) * dial._scale()

    # Cardinal hit-testing: top=0h (0), right=6h (24), bottom=12h (48), left=18h (72).
    assert dial._slot_at(QPointF(cx + 1.0, cy - r_mid)) == 0
    assert dial._slot_at(QPointF(cx + r_mid, cy + 1.0)) == 24
    assert dial._slot_at(QPointF(cx - 1.0, cy + r_mid)) in (47, 48)
    assert dial._slot_at(QPointF(cx - r_mid, cy - 1.0)) in (71, 72)
    assert dial._slot_at(QPointF(cx, cy)) is None  # inside inner ring

    messages: list[str] = []
    dial.spoke_hovered.connect(messages.append)

    # Hover slot 0 (recorded 0.0 W -> "Avg 0.0 W", NOT "No samples").
    p_top = QPointF(cx + 1.0, cy - r_mid)
    dial.mouseMoveEvent(_mouse_event(QEvent.Type.MouseMove, p_top))
    dial.mouseMoveEvent(_mouse_event(QEvent.Type.MouseMove, p_top))  # deduplicated
    assert len(messages) == 1
    assert "Avg 0.0 W" in messages[0]

    # Hover slot 48 (unrecorded -> "No samples").
    dial.mouseMoveEvent(_mouse_event(QEvent.Type.MouseMove, QPointF(cx + 1.0, cy + r_mid)))
    assert "No samples" in messages[-1]

    # set_data clears hover_slot and emits "" to avoid stale readout.
    dial.set_data(day, [(lower + 60.0, 0.0)], datetime(2026, 12, 27, 0, 0).astimezone())
    assert dial.hover_slot is None
    assert messages[-1] == ""

    # Hover then leave emits "".
    dial.mouseMoveEvent(_mouse_event(QEvent.Type.MouseMove, p_top))
    dial.leaveEvent(QEvent(QEvent.Type.Leave))
    assert dial.hover_slot is None
    assert messages[-1] == ""

    # Cardinal now-dot renders cleanly inside 168x168 without touching the 1px outer border.
    from PySide6.QtWidgets import QWidget

    for hour in (0, 6, 12, 18):
        dial.set_data(day, [(lower + 60.0, 100.0)], datetime(2026, 12, 27, hour, 0).astimezone())
        img = QImage(dial.size(), QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        dial.render(img, renderFlags=QWidget.RenderFlag(0))
        assert all(img.pixelColor(x, 0).alpha() == 0 for x in range(dial.width()))
        assert all(img.pixelColor(x, dial.height() - 1).alpha() == 0 for x in range(dial.width()))
        assert all(img.pixelColor(0, y).alpha() == 0 for y in range(dial.height()))
        assert all(img.pixelColor(dial.width() - 1, y).alpha() == 0 for y in range(dial.height()))


def test_daily_bars_7d_30d_empty_and_interactions(qapp):
    today = date(2026, 12, 27)
    bars = DailyBars(max_height=118)
    bars.resize(640, 118)

    # Empty data renders safely and ignores clicks.
    assert bars.index_at(50.0) is None
    assert not bars.grab().toImage().isNull()

    # 7-day data including unrecorded zero days.
    days_7 = [
        DayTotal(
            today - timedelta(days=6 - i),
            0.0 if i == 2 else 0.5 + i * 0.3,
            0.0 if i == 2 else 3600.0,
            100.0,
        )
        for i in range(7)
    ]
    bars.set_data(days_7, today, tariff=0.6)
    assert not bars.grab().toImage().isNull()

    clicked: list[date] = []
    bars.day_clicked.connect(clicked.append)

    # Hover updates hover_index; leave resets it.
    bars.mouseMoveEvent(_mouse_event(QEvent.Type.MouseMove, QPointF(100.0, 60.0)))
    assert bars.hover_index is not None
    assert not bars.grab().toImage().isNull()
    bars.leaveEvent(QEvent(QEvent.Type.Leave))
    assert bars.hover_index is None

    # Left click emits exact day; right click does not.
    idx_first = bars.index_at(10.0)
    idx_last = bars.index_at(630.0)
    assert idx_first == 0 and idx_last == 6
    bars.mousePressEvent(
        _mouse_event(QEvent.Type.MouseButtonPress, QPointF(630.0, 60.0), Qt.MouseButton.RightButton)
    )
    assert clicked == []
    bars.mousePressEvent(
        _mouse_event(QEvent.Type.MouseButtonPress, QPointF(630.0, 60.0), Qt.MouseButton.LeftButton)
    )
    assert clicked == [today]

    # 30-day compact view at wide, narrow (minWidth=180), and tiny width <= 8.
    days_30 = [
        DayTotal(today - timedelta(days=29 - i), 1.2 + (i % 5) * 0.4, 7200.0, 180.0)
        for i in range(30)
    ]
    bars.set_data(days_30, today, tariff=0.6)
    for w in (710, 180, 6):
        bars.resize(w, 118)
        assert not bars.grab().toImage().isNull()


def test_icons_halodot_and_date_edit(qapp, monkeypatch):
    from PySide6.QtGui import QFontDatabase

    from nonius.widgets import icons as icons_mod

    # display_family() prefers Segoe UI Variable ahead of legacy Segoe UI.
    monkeypatch.setattr(icons_mod, "_DISPLAY_FAMILY", None)
    monkeypatch.setattr(
        QFontDatabase, "families", staticmethod(lambda: ["Segoe UI", "Segoe UI Variable Display"])
    )
    assert icons_mod.display_family() == "Segoe UI Variable Display"
    monkeypatch.setattr(icons_mod, "_DISPLAY_FAMILY", None)

    # Multi-size nonius_icon() populates all ICON_SIZES; single-size stays supported.
    multi = nonius_icon()
    assert not multi.isNull()
    for sz in ICON_SIZES:
        assert not multi.pixmap(sz, sz).isNull()

    single = nonius_icon(24, MOSS)
    assert not single.pixmap(24, 24).isNull()
    tiled = nonius_icon(48, MOSS, tiled=True)
    assert not tiled.pixmap(48, 48).isNull()

    # draw_nonius_mark handles non-square, tiled, and zero-area rects safely.
    img = QImage(80, 48, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    draw_nonius_mark(p, QRectF(0.0, 0.0, 80.0, 48.0), tiled=True)
    draw_nonius_mark(p, QRectF(0.0, 0.0, 0.0, 0.0))
    p.end()
    assert img.pixelColor(40, 24).alpha() > 0

    # HaloDot scales fixed size for large core_radius so halo never clips.
    dot = HaloDot(MOSS, core_radius=6.0)
    assert dot.width() >= 20 and dot.height() >= 20
    dot.set_color(SAND)
    assert not dot.grab().toImage().isNull()

    # SundialDateEdit renders cleanly with calendarPopup True/False and disabled.
    de = SundialDateEdit()
    de.setDate(QDate(2026, 12, 27))
    de.resize(130, 32)
    for popup, enabled in ((True, True), (True, False), (False, True)):
        de.setCalendarPopup(popup)
        de.setEnabled(enabled)
        assert not de.grab().toImage().isNull()


def test_nonius_ico_structure_and_generator_parity(qapp):
    root = Path(__file__).resolve().parent.parent
    ico_path = root / "assets" / "nonius.ico"
    data = ico_path.read_bytes()
    reserved, img_type, count = struct.unpack_from("<HHH", data, 0)
    assert (reserved, img_type, count) == (0, 1, 7)

    expected_dims = (16, 24, 32, 48, 64, 128, 0)  # 0 encodes 256 in ICO spec
    cursor = 6 + 16 * count
    for i, exp_dim in enumerate(expected_dims):
        w, h, _colors, _res, planes, bpp, size, offset = struct.unpack_from(
            "<BBBBHHII", data, 6 + 16 * i
        )
        assert (w, h, planes, bpp) == (exp_dim, exp_dim, 1, 32)
        assert offset == cursor
        assert data[offset : offset + 8] == b"\x89PNG\r\n\x1a\n"
        cursor += size
    assert cursor == len(data)


def test_mini_sparkline_states_filtering_and_skip_update(qapp, monkeypatch):
    from PySide6.QtWidgets import QWidget

    spark = MiniSparkline()
    assert spark.width() == 58 and spark.height() == 24
    assert spark.sizeHint().width() == 58 and spark.sizeHint().height() == 24
    assert spark.color == MOSS

    updates = 0
    orig_update = spark.update

    def counted_update():
        nonlocal updates
        updates += 1
        orig_update()

    monkeypatch.setattr(spark, "update", counted_update)

    def count_non_transparent() -> int:
        img = QImage(spark.size(), QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        spark.render(img, renderFlags=QWidget.RenderFlag(0))
        return sum(
            1
            for x in range(img.width())
            for y in range(img.height())
            if img.pixelColor(x, y).alpha() > 0
        )

    # Empty series renders cleanly blank and does not trigger update on redundant empty set.
    spark.set_values([])
    assert updates == 0
    assert count_non_transparent() == 0

    # All non-finite values filter down to empty cleanly.
    spark.set_values([math.nan, math.inf, -math.inf])
    assert updates == 0
    assert count_non_transparent() == 0

    # Single point draws centered dot + baseline.
    spark.set_values([42.0])
    assert updates == 1
    assert count_non_transparent() > 0

    # Flat series renders centered horizontal line + subtle fill.
    spark.set_values([50.0, 50.0, 50.0, 50.0])
    assert updates == 2
    assert count_non_transparent() > 0

    # Normal series with embedded NaN/Inf filters cleanly and skips repaint when unchanged.
    spark.set_values([20.0, math.nan, 40.0, 80.0, math.inf, 60.0])
    assert updates == 3
    assert count_non_transparent() > 0
    assert not spark.grab().toImage().isNull()

    # Calling again with identical normalized shape + color skips update().
    spark.set_values([20.0, 40.0, 80.0, 60.0])
    assert updates == 3
    spark.set_values([120.0, 140.0, 180.0, 160.0])
    assert updates == 3

    # Changing color triggers repaint even with same values.
    spark.set_values([20.0, 40.0, 80.0, 60.0], color=RUST)
    assert updates == 4
    assert spark.color == RUST
    assert not spark.grab().toImage().isNull()


def test_sundial_ornamental_mini_and_noninteractive_modes(qapp):
    from PySide6.QtWidgets import QWidget

    day = date(2026, 12, 27)
    lower, _ = day_bounds(day)
    points = [(lower + h * 3600 + 60, 60.0 + (h % 6) * 28.0) for h in range(8, 19) if h != 11]
    now = datetime(2026, 12, 27, 18, 30).astimezone()

    # 1. 44px mini sidebar sundial (mini=True, dark=False, interactive=False).
    mini_dial = PowerSundial(dark=False, size=44, mini=True, interactive=False)
    assert mini_dial.width() == 44 and mini_dial.height() == 44
    assert mini_dial.unit_label.isHidden()
    mini_dial.energy_label.setText("1.4")
    mini_dial.set_data(day, points, now)
    assert not mini_dial.grab().toImage().isNull()

    # Non-interactive dial ignores hover/leave and never emits spoke_hovered.
    mini_events: list[str] = []
    mini_dial.spoke_hovered.connect(mini_events.append)
    cx, cy = mini_dial.width() / 2.0, mini_dial.height() / 2.0
    r_mid = ((mini_dial.R0 + mini_dial.RMAX) / 2.0) * mini_dial._scale()
    assert mini_dial._slot_at(QPointF(cx + 1.0, cy - r_mid)) is None
    mini_dial.mouseMoveEvent(_mouse_event(QEvent.Type.MouseMove, QPointF(cx + 1.0, cy - r_mid)))
    mini_dial.leaveEvent(QEvent(QEvent.Type.Leave))
    assert mini_dial.hover_slot is None
    assert mini_events == []

    # 2. 76px (Overview card) and 92px (Power & Energy detail) light ornamental dials.
    for size in (76, 92):
        dial = PowerSundial(dark=False, size=size, interactive=True)
        assert dial.width() == size and dial.height() == size
        assert not dial.unit_label.isHidden()
        assert dial.unit_label.text() == "kWh"
        dial.energy_label.setText("1.42")
        dial.set_data(day, points, now)
        assert not dial.grab().toImage().isNull()

        # Verify 96-spoke hover readout works at compact light sizes.
        hovered: list[str] = []
        dial.spoke_hovered.connect(hovered.append)
        dcx, dcy = dial.width() / 2.0, dial.height() / 2.0
        dr = ((dial.R0 + dial.RMAX) / 2.0) * dial._scale()
        # 14:00 spoke is near bottom-left (~slot 56); 06:00 is right (slot 24).
        dial.mouseMoveEvent(_mouse_event(QEvent.Type.MouseMove, QPointF(dcx + dr, dcy + 1.0)))
        assert dial.hover_slot == 24
        assert len(hovered) == 1 and "06:00–06:15" in hovered[0]

        # Verify outer now-dot never clips the 1px outer border at cardinal hours.
        for hour in (0, 6, 12, 18):
            dial.set_data(day, points, datetime(2026, 12, 27, hour, 0).astimezone())
            img = QImage(dial.size(), QImage.Format.Format_ARGB32)
            img.fill(Qt.GlobalColor.transparent)
            dial.render(img, renderFlags=QWidget.RenderFlag(0))
            assert all(img.pixelColor(x, 0).alpha() == 0 for x in range(dial.width()))
            assert all(
                img.pixelColor(x, dial.height() - 1).alpha() == 0 for x in range(dial.width())
            )
            assert all(img.pixelColor(0, y).alpha() == 0 for y in range(dial.height()))
            assert all(
                img.pixelColor(dial.width() - 1, y).alpha() == 0 for y in range(dial.height())
            )
