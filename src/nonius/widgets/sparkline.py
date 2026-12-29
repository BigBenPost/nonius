from __future__ import annotations

import math
from collections.abc import Sequence

from PySide6.QtCore import QPointF, QSize, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from nonius.widgets.icons import MOSS


class MiniSparkline(QWidget):
    """Lightweight pure-QPainter sparkline with vertical fade fill and end dot."""

    def __init__(
        self,
        *,
        width: int = 58,
        height: int = 24,
        color: str = MOSS,
        stroke_width: float = 1.6,
    ):
        super().__init__()
        self._width = max(8, int(width))
        self._height = max(8, int(height))
        self._color_hex = color
        self._stroke_width = max(0.8, float(stroke_width))
        self._norm: tuple[float, ...] = ()

        self.setFixedSize(self._width, self._height)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAccessibleName("Sensor trend sparkline")

    def sizeHint(self) -> QSize:
        return QSize(self._width, self._height)

    def minimumSizeHint(self) -> QSize:
        return QSize(self._width, self._height)

    @property
    def color(self) -> str:
        return self._color_hex

    def set_color(self, color: str) -> None:
        if color != self._color_hex:
            self._color_hex = color
            self.update()

    def set_values(self, values: Sequence[float], color: str | None = None) -> None:
        """Update sparkline samples, skipping repaint when normalized curve and color match."""
        clean = [float(v) for v in values if math.isfinite(v)]
        new_color = color if color is not None else self._color_hex

        if not clean:
            norm: tuple[float, ...] = ()
        elif len(clean) == 1:
            norm = (0.5,)
        else:
            lo = min(clean)
            hi = max(clean)
            span = hi - lo
            if span <= 1e-9:
                norm = (0.5,) * len(clean)
            else:
                norm = tuple(round((v - lo) / span, 4) for v in clean)

        if norm == self._norm and new_color == self._color_hex:
            return
        self._norm = norm
        self._color_hex = new_color
        self.update()

    def paintEvent(self, event):
        w = float(self.width())
        h = float(self.height())
        if not self._norm or w <= 2.0 or h <= 2.0:
            return

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        pad_x = 3.5
        pad_y = min(4.5, max(2.5, h * 0.16))
        bottom_y = h - 1.5
        plot_w = max(1.0, w - 2.0 * pad_x)
        plot_h = max(1.0, h - 2.0 * pad_y)
        stroke_color = QColor(self._color_hex)

        if len(self._norm) == 1:
            cy = h / 2.0
            base_color = QColor(self._color_hex)
            base_color.setAlpha(46)
            p.save()
            p.setPen(
                QPen(
                    base_color,
                    max(1.0, self._stroke_width * 0.65),
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            p.drawLine(QPointF(pad_x, cy), QPointF(w - pad_x, cy))
            p.restore()

            p.save()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(stroke_color)
            dot_r = max(1.8, self._stroke_width * 1.15)
            p.drawEllipse(QPointF(w / 2.0, cy), dot_r, dot_r)
            p.restore()
            return

        n = len(self._norm)
        pts = [
            QPointF(
                pad_x + (idx / (n - 1)) * plot_w,
                (h - pad_y) - val * plot_h,
            )
            for idx, val in enumerate(self._norm)
        ]

        area_path = QPainterPath(QPointF(pts[0].x(), bottom_y))
        for pt in pts:
            area_path.lineTo(pt)
        area_path.lineTo(pts[-1].x(), bottom_y)
        area_path.closeSubpath()

        grad = QLinearGradient(0.0, pad_y, 0.0, bottom_y)
        top_fill = QColor(self._color_hex)
        top_fill.setAlpha(52)
        bot_fill = QColor(self._color_hex)
        bot_fill.setAlpha(0)
        grad.setColorAt(0.0, top_fill)
        grad.setColorAt(1.0, bot_fill)
        p.save()
        p.fillPath(area_path, grad)
        p.restore()

        line_path = QPainterPath(pts[0])
        for pt in pts[1:]:
            line_path.lineTo(pt)

        pen = QPen(
            stroke_color,
            self._stroke_width,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        p.save()
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.strokePath(line_path, pen)
        p.restore()

        # Subtle terminal sample dot.
        p.save()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(stroke_color)
        p.drawEllipse(pts[-1], 2.2, 2.2)
        p.restore()
