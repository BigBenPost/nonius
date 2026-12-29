from __future__ import annotations

import math
from datetime import date

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath
from PySide6.QtWidgets import QToolTip, QWidget

from nonius.i18n import tr
from nonius.storage import DayTotal
from nonius.widgets.icons import (
    LIGHT_PALETTE,
    ThemePalette,
    display_font,
    font,
)


class DailyBars(QWidget):
    """Slim rounded 7-day / 30-day daily energy consumption bars."""

    day_clicked = Signal(object)

    def __init__(self, *, max_height: int = 120):
        super().__init__()
        self._palette: ThemePalette = LIGHT_PALETTE
        self.setMinimumSize(180, 96)
        self.setMaximumHeight(max_height)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("Daily energy bar chart, click a bar to inspect that day")
        self.days: list[DayTotal] = []
        self.today = date.today()
        self.tariff = 0.6
        self.hover_index: int | None = None

    def set_palette(self, palette: ThemePalette):
        if palette != self._palette:
            self._palette = palette
            self.update()

    def set_data(self, days: list[DayTotal], today: date, *, tariff: float = 0.6):
        self.days = days
        self.today = today
        self.tariff = tariff
        self.hover_index = None
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.days:
            return
        pal = self._palette
        count = len(self.days)
        compact = count > 7
        top_pad = 8 if compact else 22
        bottom_pad = 22
        bar_area_h = max(12.0, self.height() - top_pad - bottom_pad)
        area_w = max(1.0, self.width() - 8.0)
        area = QRectF(4.0, top_pad, area_w, bar_area_h)
        maximum = max(
            (day.kwh for day in self.days if math.isfinite(day.kwh) and day.kwh > 0.0),
            default=0.01,
        )
        maximum = max(maximum, 0.01)
        slot = area.width() / count
        width = min(8.0, slot * 0.56) if compact else min(15.0, slot * 0.42)
        top_r = min(4.0, width / 2.0) if compact else min(7.5, width / 2.0)
        bot_r = min(2.0, width / 3.0) if compact else min(3.0, width / 2.0)

        min_label_gap = 34.0
        compact_step = max(5, math.ceil(min_label_gap / max(slot, 1.0))) if compact else 1

        for i, day in enumerate(self.days):
            is_today = day.day == self.today
            is_hovered = self.hover_index == i
            x = area.left() + (i + 0.5) * slot

            if is_hovered:
                p.save()
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(*pal.bar_hover_rgba))
                slot_rect = QRectF(
                    area.left() + i * slot + 1.0,
                    area.top() - 2.0,
                    max(2.0, slot - 2.0),
                    area.height() + 4.0,
                )
                p.drawRoundedRect(slot_rect, 6.0, 6.0)
                p.restore()

            p.save()
            p.setPen(Qt.PenStyle.NoPen)
            kwh = day.kwh if (math.isfinite(day.kwh) and day.kwh > 0.0) else 0.0
            if day.recorded_seconds > 0:
                fill_h = max(top_r + bot_r, min(area.height(), kwh / maximum * area.height()))
                rect = QRectF(x - width / 2.0, area.bottom() - fill_h, width, fill_h)
                path = QPainterPath()
                path.moveTo(rect.left(), rect.top() + top_r)
                path.quadTo(rect.left(), rect.top(), rect.left() + top_r, rect.top())
                path.lineTo(rect.right() - top_r, rect.top())
                path.quadTo(rect.right(), rect.top(), rect.right(), rect.top() + top_r)
                path.lineTo(rect.right(), rect.bottom() - bot_r)
                path.quadTo(rect.right(), rect.bottom(), rect.right() - bot_r, rect.bottom())
                path.lineTo(rect.left() + bot_r, rect.bottom())
                path.quadTo(rect.left(), rect.bottom(), rect.left(), rect.bottom() - bot_r)
                path.closeSubpath()
                if is_today:
                    bar_color = pal.accent_hover if is_hovered else pal.accent
                else:
                    bar_color = pal.moss_2 if is_hovered else pal.moss_3
                p.setBrush(QColor(bar_color))
                p.drawPath(path)
            else:
                empty_rect = QRectF(x - width / 2.0, area.bottom() - 2.0, width, 2.0)
                p.setBrush(QColor(pal.baseline if is_hovered else pal.hair))
                p.drawRoundedRect(empty_rect, 1.0, 1.0)
            p.restore()

            if not compact:
                p.setFont(
                    display_font(
                        12,
                        QFont.Weight.DemiBold if (is_today or is_hovered) else QFont.Weight.Normal,
                    )
                )
                p.setPen(QColor(pal.text if (is_today or is_hovered) else pal.text_2))
                value = f"{kwh:.2f}" if day.recorded_seconds > 0 else "—"
                val_w = max(40.0, float(p.fontMetrics().horizontalAdvance(value) + 4))
                vx = max(0.0, min(float(self.width()) - val_w, x - val_w / 2.0))
                p.drawText(
                    QRectF(vx, area.top() - 20.0, val_w, 16.0),
                    Qt.AlignmentFlag.AlignCenter,
                    value,
                )

            show_label = not compact or (
                i == count - 1
                or (
                    i % compact_step == 0
                    and (count - 1 - i) >= 2
                    and (count - 1 - i) * slot >= min_label_gap
                )
            )
            if show_label:
                p.setFont(
                    font(
                        10,
                        weight=QFont.Weight.DemiBold
                        if (is_today or is_hovered)
                        else QFont.Weight.Normal,
                    )
                )
                p.setPen(QColor(pal.text if (is_today or is_hovered) else pal.text_3))
                text = tr("mon.bars.today") if is_today else str(day.day.day)
                text_w = float(p.fontMetrics().horizontalAdvance(text))
                box_w = max(text_w + 4.0, 28.0)
                lx = max(0.0, min(float(self.width()) - box_w, x - box_w / 2.0))
                if i == count - 1 and x + box_w / 2.0 > self.width():
                    align = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                elif i == 0 and x - box_w / 2.0 < 0.0:
                    align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
                else:
                    align = Qt.AlignmentFlag.AlignCenter
                p.drawText(
                    QRectF(lx, area.bottom() + 4.0, box_w, 16.0),
                    align,
                    text,
                )

    def index_at(self, x: float) -> int | None:
        if not self.days:
            return None
        width = max(1.0, self.width() - 8.0)
        return max(0, min(len(self.days) - 1, int((x - 4.0) / width * len(self.days))))

    def mouseMoveEvent(self, event):
        index = self.index_at(event.position().x())
        if index != self.hover_index:
            self.hover_index = index
            self.update()
        if index is None:
            QToolTip.hideText()
            return
        day = self.days[index]
        if day.recorded_seconds > 0:
            hours = day.recorded_seconds / 3600.0
            detail = f"{day.kwh:.3f} kWh · ¥ {day.kwh * self.tariff:.2f} · Recorded {hours:.1f} h"
        else:
            detail = "No recorded energy intervals"
        QToolTip.showText(event.globalPosition().toPoint(), f"{day.day:%Y-%m-%d}\n{detail}", self)

    def leaveEvent(self, event):
        if self.hover_index is not None:
            self.hover_index = None
            self.update()
        QToolTip.hideText()

    def mousePressEvent(self, event):
        index = self.index_at(event.position().x())
        if index is not None and event.button() == Qt.MouseButton.LeftButton:
            self.day_clicked.emit(self.days[index].day)
