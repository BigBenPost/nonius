from __future__ import annotations

import math
from datetime import date, datetime, tzinfo

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QLabel, QSizePolicy, QToolTip, QVBoxLayout, QWidget

from nonius.i18n import tr
from nonius.storage import day_bounds
from nonius.widgets.icons import (
    DARK_PALETTE,
    LIGHT_PALETTE,
    ThemePalette,
    font,
)

TICK_EMPTY = LIGHT_PALETTE.tick_empty
DIAL_RING = LIGHT_PALETTE.dial_ring


def _bucket_quarter_hours_with_counts(
    day: date,
    points: list[tuple[float, float]],
    *,
    zone: tzinfo | None = None,
) -> tuple[list[float], list[int]]:
    """Average power samples into 96 local wall-clock 15-minute slots (DST-safe)."""
    lower, upper = day_bounds(day, zone)
    sums = [0.0] * 96
    counts = [0] * 96
    for ts, watts in points:
        if not (math.isfinite(ts) and math.isfinite(watts)):
            continue
        if ts < lower or ts >= upper:
            continue
        dt = datetime.fromtimestamp(ts, tz=zone)
        slot = min(95, max(0, dt.hour * 4 + dt.minute // 15))
        sums[slot] += watts
        counts[slot] += 1
    averages = [sums[i] / counts[i] if counts[i] else 0.0 for i in range(96)]
    return averages, counts


def bucket_quarter_hours(
    day: date,
    points: list[tuple[float, float]],
    *,
    zone: tzinfo | None = None,
) -> list[float]:
    """Average power samples into 96 local wall-clock fifteen-minute slots."""
    averages, _counts = _bucket_quarter_hours_with_counts(day, points, zone=zone)
    return averages


class PowerSundial(QWidget):
    """Interactive 24-hour radial power sundial with centered daily kWh readout."""

    spoke_hovered = Signal(str)

    R0 = 122.0
    RMAX = 182.0

    def __init__(
        self,
        *,
        dark: bool = True,
        size: int = 186,
        mini: bool = False,
        interactive: bool = True,
    ):
        super().__init__()
        self.dark = dark
        self._palette: ThemePalette = DARK_PALETTE if dark else LIGHT_PALETTE
        self._on_accent: bool = False
        self.mini = mini
        self.interactive = interactive
        self._base_size = size
        self.setFixedSize(size, size)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(interactive)
        self.setAccessibleName("24-hour radial power sundial")
        self.day = date.today()
        self.slots: list[float] = [0.0] * 96
        self.slot_counts: list[int] = [0] * 96
        self.now_hour: float | None = None
        self.hover_slot: int | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0 if (mini or size < 120) else 2)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.energy_label = QLabel("—")
        self.energy_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.energy_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        self.unit_label = QLabel("kWh" if size < 120 else "kWh today")
        self.unit_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.unit_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        layout.addWidget(self.energy_label)
        layout.addWidget(self.unit_label)
        if self.mini:
            self.unit_label.hide()
        self._apply_fonts()

    def set_palette(self, palette: ThemePalette, *, on_accent: bool = False, force: bool = False):
        if not force and palette == self._palette and on_accent == self._on_accent:
            return
        self._palette = palette
        self.dark = palette.is_dark
        self._on_accent = on_accent
        self._apply_fonts()
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(self._base_size, self._base_size)

    def _scale(self) -> float:
        return min(self.width(), self.height()) / 404.0

    def _apply_fonts(self):
        side = min(self.width(), self.height())
        if self._on_accent:
            ink = self._palette.accent_ink
            sub = self._palette.accent_ink_muted
        else:
            ink = self._palette.text
            sub = self._palette.text_3

        if self.mini:
            val_px = max(9, min(13, round(side * 0.22)))
            self.energy_label.setStyleSheet(
                'font-family: "Segoe UI Variable Display", "Segoe UI", sans-serif; '
                f"font-size: {val_px}px; font-weight: 500; color: {ink}; border: none; "
                "background: transparent;"
            )
            self.unit_label.setStyleSheet(
                f"font-size: 8px; color: {sub}; border: none; background: transparent;"
            )
            return

        if side < 120:
            val_px = max(13, min(20, round(side * 0.19)))
            unit_px = max(8, min(10, round(side * 0.10)))
            weight = 350
        else:
            s = max(0.38, self._scale())
            val_px = max(24, min(42, round(68 * s)))
            unit_px = max(10, min(12, round(22 * s)))
            weight = 300
        self.energy_label.setStyleSheet(
            'font-family: "Segoe UI Variable Display", "Segoe UI Light", "Segoe UI", sans-serif; '
            f"font-size: {val_px}px; font-weight: {weight}; color: {ink}; border: none; "
            "background: transparent;"
        )
        self.unit_label.setStyleSheet(
            f"font-size: {unit_px}px; font-weight: 500; color: {sub}; border: none; "
            "background: transparent;"
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_fonts()

    def set_data(
        self,
        day: date,
        points: list[tuple[float, float]],
        now: datetime | None = None,
        *,
        zone: tzinfo | None = None,
    ):
        self.day = day
        self.slots, self.slot_counts = _bucket_quarter_hours_with_counts(day, points, zone=zone)
        if now is not None:
            lower, upper = day_bounds(day, zone)
            now_ts = now.timestamp()
            if lower <= now_ts < upper:
                if zone is not None:
                    local_now = now.astimezone(zone)
                elif now.tzinfo is not None:
                    local_now = now.astimezone()
                else:
                    local_now = now
                self.now_hour = local_now.hour + local_now.minute / 60.0 + local_now.second / 3600.0
            else:
                self.now_hour = None
        else:
            self.now_hour = None
        had_hover = self.hover_slot is not None
        self.hover_slot = None
        if had_hover and self.interactive:
            self.spoke_hovered.emit("")
        self.update()

    def _spoke_color(self, ratio: float, current_hour: bool, active: bool) -> QColor:
        if self._on_accent:
            ink = QColor(self._palette.accent_ink)
            if not active:
                ink.setAlpha(68)
                return ink
            ink.setAlpha(round(170 + min(1.0, max(0.0, ratio)) * 85))
            return ink

        if not active:
            return QColor(self._palette.tick_empty)
        if current_hour:
            return QColor(self._palette.sand)
        t = min(1.0, max(0.0, ratio))
        lo = QColor(self._palette.sun_lo)
        hi = QColor(self._palette.sun_hi)
        if not self._palette.is_dark and t >= 0.88:
            u = (t - 0.88) / 0.12
            warm = QColor(self._palette.warm)
            return QColor(
                round(hi.red() + u * (warm.red() - hi.red())),
                round(hi.green() + u * (warm.green() - hi.green())),
                round(hi.blue() + u * (warm.blue() - hi.blue())),
            )
        u = t if self._palette.is_dark else (t / 0.88)
        return QColor(
            round(lo.red() + u * (hi.red() - lo.red())),
            round(lo.green() + u * (hi.green() - lo.green())),
            round(lo.blue() + u * (hi.blue() - lo.blue())),
        )

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        side = min(self.width(), self.height())
        cx, cy = self.width() / 2.0, self.height() / 2.0
        s = self._scale()
        r0 = self.R0 * s

        if self._on_accent:
            ring_color = QColor(self._palette.accent_ink)
            ring_color.setAlpha(64)
            inner_fill = Qt.BrushStyle.NoBrush
        else:
            ring_color = QColor(self._palette.dial_ring)
            inner_fill = QColor(self._palette.card_hi) if not self.mini else Qt.BrushStyle.NoBrush

        p.setPen(QPen(ring_color, max(1.0, 1.0 * s)))
        p.setBrush(inner_fill)
        p.drawEllipse(QPointF(cx, cy), (self.R0 - 12.0) * s, (self.R0 - 12.0) * s)

        cur_hour = int(self.now_hour) if self.now_hour is not None else -1
        hover_hour = (
            self.hover_slot // 4 if (self.interactive and self.hover_slot is not None) else None
        )

        if self.mini:
            paired: list[tuple[float, int]] = []
            for pair_idx in range(48):
                i0, i1 = pair_idx * 2, pair_idx * 2 + 1
                c0, c1 = self.slot_counts[i0], self.slot_counts[i1]
                cnt = c0 + c1
                watts = (self.slots[i0] * c0 + self.slots[i1] * c1) / cnt if cnt > 0 else 0.0
                paired.append((watts, cnt))
            peak = max((w for w, cnt in paired if cnt > 0 and w > 0.0), default=0.0)
            spoke_w = max(1.15, 9.0 * s)
            for pair_idx, (watts, cnt) in enumerate(paired):
                h = pair_idx // 2
                half = pair_idx % 2
                angle = ((pair_idx + 0.5) / 48.0) * 2.0 * math.pi - math.pi / 2.0
                active = cnt > 0 and watts >= 0.0
                ratio = (watts / peak) if (active and peak > 0.0) else 0.0
                length = (10.0 + ratio * (self.RMAX - self.R0 - 10.0)) * s if active else 4.8 * s
                is_cur = (
                    active
                    and h == cur_hour
                    and (self.now_hour is None or h + half * 0.5 <= self.now_hour)
                )
                color = self._spoke_color(ratio, is_cur, active)
                pen = QPen(color, spoke_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
                p.setPen(pen)
                cos_a, sin_a = math.cos(angle), math.sin(angle)
                p.drawLine(
                    QPointF(cx + cos_a * r0, cy + sin_a * r0),
                    QPointF(cx + cos_a * (r0 + length), cy + sin_a * (r0 + length)),
                )
        else:
            peak = max(
                (
                    w
                    for w, cnt in zip(self.slots, self.slot_counts, strict=True)
                    if cnt > 0 and w > 0.0
                ),
                default=0.0,
            )
            spoke_w = max(2.1, 4.4 * s) if side >= 120 else max(1.15, 4.8 * s)
            for idx, (watts, cnt) in enumerate(zip(self.slots, self.slot_counts, strict=True)):
                h = idx // 4
                sub = idx % 4
                angle = ((idx + 0.5) / 96.0) * 2.0 * math.pi - math.pi / 2.0
                active = cnt > 0 and watts >= 0.0
                ratio = (watts / peak) if (active and peak > 0.0) else 0.0
                length = (10.0 + ratio * (self.RMAX - self.R0 - 10.0)) * s if active else 4.8 * s
                is_cur = (
                    active
                    and h == cur_hour
                    and (self.now_hour is None or h + sub / 4.0 <= self.now_hour)
                )
                color = self._spoke_color(ratio, is_cur, active)
                if hover_hour is not None and h != hover_hour:
                    color.setAlpha(round(color.alpha() * 0.36))
                pen = QPen(color, spoke_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
                p.setPen(pen)
                cos_a, sin_a = math.cos(angle), math.sin(angle)
                p.drawLine(
                    QPointF(cx + cos_a * r0, cy + sin_a * r0),
                    QPointF(cx + cos_a * (r0 + length), cy + sin_a * (r0 + length)),
                )

        # Cardinal markers inside the ring: numerals on large dials, subtle dots on compact dials.
        if not self.mini and side >= 120:
            p.setPen(QColor(self._palette.text_3))
            p.setFont(font(max(8, min(10, round(19 * s)))))
            label_r = (self.R0 - 25.0) * s
            for hour, text in ((0, "0"), (6, "6"), (12, "12"), (18, "18")):
                angle = (hour / 24.0) * 2.0 * math.pi - math.pi / 2.0
                lx = cx + math.cos(angle) * label_r
                ly = cy + math.sin(angle) * label_r
                p.drawText(QRectF(lx - 12, ly - 8, 24, 16), Qt.AlignmentFlag.AlignCenter, text)
        elif not self.mini and side >= 72:
            p.save()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(self._palette.text_3))
            dot_r_ring = (self.R0 - 22.0) * s
            for hour in (0, 6, 12, 18):
                angle = (hour / 24.0) * 2.0 * math.pi - math.pi / 2.0
                p.drawEllipse(
                    QPointF(cx + math.cos(angle) * dot_r_ring, cy + math.sin(angle) * dot_r_ring),
                    1.1,
                    1.1,
                )
            p.restore()

        if self.now_hour is not None:
            na = (self.now_hour / 24.0) * 2.0 * math.pi - math.pi / 2.0
            cos_n, sin_n = math.cos(na), math.sin(na)
            if self._on_accent:
                dot_color = QColor(self._palette.accent_ink)
                ring_bg = QColor(self._palette.accent)
            else:
                dot_color = QColor(self._palette.warm)
                ring_bg = QColor(self._palette.card)
            dot_r = max(1.8, min(3.5, 7.4 * s))
            border_w = 1.0 if side < 100 else 1.5
            max_center_r = max(0.0, min(cx, cy) - dot_r - border_w / 2.0 - 0.8)
            now_r = min((self.RMAX + 6.5) * s, max_center_r)
            p.save()
            p.setPen(QPen(ring_bg, border_w))
            p.setBrush(dot_color)
            p.drawEllipse(QPointF(cx + cos_n * now_r, cy + sin_n * now_r), dot_r, dot_r)
            p.restore()

    def _slot_at(self, pos: QPointF) -> int | None:
        if not self.interactive:
            return None
        s = self._scale()
        dx = pos.x() - self.width() / 2.0
        dy = pos.y() - self.height() / 2.0
        dist = math.hypot(dx, dy)
        if dist < (self.R0 - 16.0) * s or dist > (self.RMAX + 18.0) * s:
            return None
        angle = (math.atan2(dy, dx) + math.pi / 2.0) % (2.0 * math.pi)
        return min(95, max(0, int(angle / (2.0 * math.pi) * 96)))

    def mouseMoveEvent(self, event):
        if not self.interactive:
            return
        slot = self._slot_at(event.position())
        changed = slot != self.hover_slot
        if changed:
            self.hover_slot = slot
            self.update()
        if slot is None:
            if changed:
                QToolTip.hideText()
                self.spoke_hovered.emit("")
            return
        h, m = divmod(slot * 15, 60)
        end_m = m + 15
        end_h = h + (1 if end_m == 60 else 0)
        end_m %= 60
        watts = self.slots[slot]
        has_samples = self.slot_counts[slot] > 0
        detail = tr("mon.dial.avg", watts=watts) if has_samples else tr("mon.dial.no_samples")
        text = f"{h:02}:{m:02}–{end_h:02}:{end_m:02} · {detail}"
        if changed:
            self.spoke_hovered.emit(text)
        QToolTip.showText(event.globalPosition().toPoint(), text, self)

    def leaveEvent(self, event):
        if not self.interactive:
            return
        if self.hover_slot is not None:
            self.hover_slot = None
            self.update()
            self.spoke_hovered.emit("")
        QToolTip.hideText()
