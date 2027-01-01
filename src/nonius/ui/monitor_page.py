from __future__ import annotations

import html
import re
from dataclasses import replace
from datetime import date, datetime, timedelta

from PySide6.QtCore import QDate, QLocale, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from nonius.aida64 import SensorReading
from nonius.controller import Controller
from nonius.domains import (
    DOMAIN_LABELS,
    DOMAIN_ORDER,
    TOTAL_POWER_KEY,
    TOTAL_POWER_SENSOR_ID,
    classify_hardware_domain,
    default_domain_plot_keys,
    is_cpu_core_sensor,
)
from nonius.i18n import (
    domain_label,
    domain_subtitle,
    get_language,
    tr,
    unit_title,
)
from nonius.ring_buffer import percentile_r7
from nonius.storage import DayTotal, RollupPoint, SensorMeta, Settings, day_bounds
from nonius.ui.theme import (
    TelemetryTableDelegate,
    format_cost,
    format_duration,
    format_metric_html,
    format_sensor_value,
    format_tariff,
    make_button,
    make_card,
    make_label,
    make_segment_group,
    make_table,
)
from nonius.widgets import (
    LIGHT_PALETTE,
    ChartPoint,
    ChartSeries,
    ChartTrack,
    DailyBars,
    MiniSparkline,
    PowerSundial,
    StackedSensorCharts,
    SundialDateEdit,
    ThemePalette,
    display_font,
)

DOMAIN_NAMES: tuple[str, ...] = ("overview", *DOMAIN_ORDER)

_PAIR_TOKEN_RE = re.compile(r"^([+-]?\d[\d,]*(?:\.\d+)?)\s+([^:\s].*)$")


def _domain_spark_color(domain: str, pal: ThemePalette) -> str:
    return {
        "overview": pal.accent,
        "cpu": pal.warm,
        "gpu": pal.sand,
        "storage": pal.olive,
        "fans": pal.steel,
        "memory": pal.olive,
        "network": pal.steel,
        "system": pal.moss_2,
    }.get(domain, pal.accent)


def _unit_colors(unit: str, pal: ThemePalette) -> tuple[str, ...]:
    return {
        "°C": (pal.warm, pal.sand, pal.accent, pal.steel, pal.olive, pal.moss_2),
        "W": (pal.accent, pal.sand, pal.steel, pal.olive, pal.moss_2, pal.warm),
        "V": (pal.steel, pal.olive, pal.accent, pal.sand),
        "RPM": (pal.steel, pal.accent, pal.sand),
        "%": (pal.accent, pal.steel, pal.sand, pal.warm),
        "MHz": (pal.accent, pal.steel, pal.sand),
        "MB": (pal.olive, pal.steel, pal.accent),
    }.get(unit, (pal.accent, pal.sand, pal.steel, pal.olive))


def _color_dot_icon(hex_color: str, size: int = 10, *, alpha: int = 255) -> QIcon:
    pix = QPixmap(size * 2, size * 2)
    pix.setDevicePixelRatio(2)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    c = QColor(hex_color)
    c.setAlpha(alpha)
    p.setBrush(c)
    r = size / 2.0 - 1.5
    p.drawEllipse(QPointF(size / 2.0, size / 2.0), r, r)
    p.end()
    return QIcon(pix)


def _format_compound_html(text: str, unit_color: str, *, unit_px: int = 11) -> str:
    """Format '81.3 °C · 56.3 W' with smaller muted units while leaving '— W' plain."""
    if not text or "—" in text or text.startswith("Waiting"):
        return text
    out_parts: list[str] = []
    for part in text.split(" · "):
        stripped = part.strip()
        m = _PAIR_TOKEN_RE.match(stripped)
        if m:
            num, unit = m.group(1), m.group(2)
            out_parts.append(
                f"{html.escape(num)}"
                f'<span style="font-size:{unit_px}px;font-weight:400;color:{unit_color};">'
                f"&nbsp;{html.escape(unit)}</span>"
            )
        else:
            out_parts.append(html.escape(stripped))
    return f'<span style="color:{unit_color};"> · </span>'.join(out_parts)


class _AdaptiveStackedWidget(QStackedWidget):
    """QStackedWidget whose sizeHint tracks only the currently active page."""

    def sizeHint(self) -> QSize:
        w = self.currentWidget()
        return w.sizeHint() if w is not None else super().sizeHint()

    def minimumSizeHint(self) -> QSize:
        w = self.currentWidget()
        return w.minimumSizeHint() if w is not None else super().minimumSizeHint()

    def setCurrentIndex(self, index: int):
        if index != self.currentIndex():
            super().setCurrentIndex(index)
            self.updateGeometry()


class _ColorDot(QWidget):
    """Crisp 7 px indicator dot paired with metric titles."""

    def __init__(self, color: str, diameter: int = 7):
        super().__init__()
        self._color = QColor(color)
        self._diameter = diameter
        self.setFixedSize(diameter + 2, diameter + 2)

    def set_color(self, color: str):
        c = QColor(color)
        if c != self._color:
            self._color = c
            self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._color)
        r = self._diameter / 2.0
        p.drawEllipse(QPointF(self.width() / 2.0, self.height() / 2.0), r, r)


class _EnvelopeToggle(QPushButton):
    """Pill switch + 'Envelope' label aligned beside the chart controls."""

    def __init__(self, *, checked: bool = True, palette: ThemePalette = LIGHT_PALETTE):
        super().__init__(tr("mon.envelope"))
        self._palette = palette
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(28)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def retranslate(self):
        self.setText(tr("mon.envelope"))
        self.updateGeometry()
        self.update()

    def set_palette(self, palette: ThemePalette):
        if palette != self._palette:
            self._palette = palette
            self.update()

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        return QSize(32 + 8 + fm.horizontalAdvance(self.text()) + 4, 28)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self._palette
        tw, th = 28.0, 16.0
        y = (self.height() - th) / 2.0
        x = 2.0
        on = self.isChecked()
        en = self.isEnabled()

        if not en:
            track = QColor(pal.line)
            thumb = QColor(pal.card)
            txt = QColor(pal.text_3)
        elif on:
            track = QColor(pal.accent)
            thumb = QColor(pal.accent_ink)
            txt = QColor(pal.text_2)
        else:
            track = QColor(pal.line_2)
            thumb = QColor(pal.card_hi)
            txt = QColor(pal.text_3)

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(QRectF(x, y, tw, th), th / 2.0, th / 2.0)

        r = 6.0
        knob_x = x + tw - r - 2.0 if on else x + r + 2.0
        p.setBrush(thumb)
        p.drawEllipse(QPointF(knob_x, y + th / 2.0), r, r)

        p.setPen(txt)
        f = self.font()
        f.setPixelSize(12)
        f.setWeight(QFont.Weight.Medium)
        p.setFont(f)
        p.drawText(
            QRectF(
                x + tw + 7.0, 0.0, max(0.0, self.width() - (x + tw + 7.0)), float(self.height())
            ),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self.text(),
        )


class _SingleRowChipBar(QWidget):
    """Single-row responsive chip strip that folds overflow chips cleanly into '+ N more'."""

    def __init__(self, *, spacing: int = 6):
        super().__init__()
        self._spacing = spacing
        self._chips: list[QWidget] = []
        self._more_btn: QToolButton | None = None
        self._more_always_visible: bool = False
        self.setFixedHeight(28)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def clear_items(self):
        for w in self._chips:
            w.hide()
            w.setParent(None)
            w.deleteLater()
        self._chips.clear()
        if self._more_btn is not None:
            self._more_btn.hide()
            self._more_btn.setParent(None)
            self._more_btn.deleteLater()
            self._more_btn = None
        self._more_always_visible = False

    def set_items(
        self,
        chips: list[QWidget],
        *,
        more_btn: QToolButton | None = None,
        more_always_visible: bool = False,
    ):
        self.clear_items()
        self._chips = chips
        self._more_btn = more_btn
        self._more_always_visible = more_always_visible
        for w in self._chips:
            w.setParent(self)
            w.show()
        if self._more_btn is not None:
            self._more_btn.setParent(self)
            self._more_btn.setVisible(more_always_visible)
        self._relayout()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout()

    def _relayout(self):
        avail = max(0, self.width())
        h = self.height()
        if not self._chips and self._more_btn is None:
            return

        sp = self._spacing
        widths = [max(24, w.sizeHint().width()) for w in self._chips]
        total_chips = sum(widths) + sp * max(0, len(widths) - 1)

        if self._more_btn is not None:
            more_w = max(84, self._more_btn.sizeHint().width() + 6)
        else:
            more_w = 0

        reserve_more = (
            more_w + sp
            if (self._more_btn is not None and (self._more_always_visible or total_chips > avail))
            else 0
        )

        budget = max(0, avail - reserve_more)
        shown = 0
        used = 0
        for idx, cw in enumerate(widths):
            need = cw if idx == 0 else cw + sp
            if used + need <= budget or (idx == 0 and self._more_btn is None):
                used += need
                shown += 1
            else:
                break

        x = 0
        for idx, (w, cw) in enumerate(zip(self._chips, widths, strict=True)):
            if idx < shown:
                wh = min(h, max(24, w.sizeHint().height()))
                w.setGeometry(x, (h - wh) // 2, cw, wh)
                w.show()
                x += cw + sp
            else:
                w.hide()

        hidden = len(self._chips) - shown
        if self._more_btn is not None:
            if hidden > 0 or self._more_always_visible:
                self._more_btn.setText(
                    tr("mon.more_count", n=hidden) if hidden > 0 else tr("mon.more_chip")
                )
                mw = max(72, self._more_btn.sizeHint().width())
                mh = min(h, max(24, self._more_btn.sizeHint().height()))
                self._more_btn.setGeometry(x, (h - mh) // 2, min(mw, max(40, avail - x)), mh)
                self._more_btn.show()
            else:
                self._more_btn.hide()


class _NavCard(QPushButton):
    """Clickable Master Sidebar card with solid-accent checked state ('实底')."""

    def __init__(
        self,
        title: str,
        *,
        right_widget: QWidget,
        palette: ThemePalette = LIGHT_PALETTE,
        spark_color: str | None = None,
    ):
        super().__init__()
        self._palette = palette
        self._spark_color = spark_color or palette.accent
        self._right_widget = right_widget
        self._raw_primary: str = "—"

        self.setObjectName("nav-card")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(68)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        row = QHBoxLayout(self)
        row.setContentsMargins(14, 8, 12, 8)
        row.setSpacing(8)

        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(1)
        left.addStretch()

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        self.title_lbl = make_label(title)
        self.title_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        head.addWidget(self.title_lbl)

        self.count_lbl = make_label("")
        self.count_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        head.addWidget(self.count_lbl)
        head.addStretch()
        left.addLayout(head)

        self.primary_lbl = make_label("—")
        self.primary_lbl.setFont(display_font(14, QFont.Weight.Normal))
        self.primary_lbl.setMinimumWidth(0)
        self.primary_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.primary_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        left.addWidget(self.primary_lbl)

        self.sub_lbl = make_label("")
        self.sub_lbl.setMinimumWidth(0)
        self.sub_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.sub_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        left.addWidget(self.sub_lbl)
        left.addStretch()

        row.addLayout(left, 1)
        right_widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row.addWidget(right_widget, 0, Qt.AlignmentFlag.AlignVCenter)

        self.toggled.connect(self._apply_visual_state)
        self._apply_visual_state()

    def set_palette(self, palette: ThemePalette, spark_color: str | None = None):
        self._palette = palette
        if spark_color is not None:
            self._spark_color = spark_color
        self._apply_visual_state()

    def set_primary_text(self, text: str):
        self._raw_primary = text
        unit_col = self._palette.accent_ink_muted if self.isChecked() else self._palette.text_3
        self.primary_lbl.setText(_format_compound_html(text, unit_col, unit_px=11))

    def _apply_visual_state(self, *_args):
        pal = self._palette
        checked = self.isChecked()
        fg = pal.accent_ink if checked else pal.text
        muted = pal.accent_ink_muted if checked else pal.text_3

        is_zh = get_language() == "zh_CN"
        title_sz = 12 if is_zh else 13
        title_wt = 500 if is_zh else 600
        count_wt = 400 if is_zh else 500

        self.title_lbl.setStyleSheet(
            f"font-size: {title_sz}px; font-weight: {title_wt}; color: {fg};"
        )
        self.count_lbl.setStyleSheet(f"font-size: 11px; font-weight: {count_wt}; color: {muted};")
        self.primary_lbl.setStyleSheet(
            'font-family: "Segoe UI Variable Display", "Segoe UI", "LXGW Neo XiHei", sans-serif; '
            f"font-size: 14px; font-weight: 400; color: {fg};"
        )
        self.sub_lbl.setStyleSheet(f"font-size: 11px; font-weight: 400; color: {muted};")
        self.primary_lbl.setText(_format_compound_html(self._raw_primary, muted, unit_px=11))

        if isinstance(self._right_widget, MiniSparkline):
            self._right_widget.set_color(pal.accent_ink if checked else self._spark_color)
        elif isinstance(self._right_widget, PowerSundial):
            self._right_widget.set_palette(pal, on_accent=checked, force=True)

    def sizeHint(self) -> QSize:
        if self.layout() is not None:
            sh = self.layout().sizeHint()
            return QSize(sh.width(), max(68, sh.height()))
        return super().sizeHint()

    def minimumSizeHint(self) -> QSize:
        return QSize(0, 68)


class _SidebarOnboardCard(QFrame):
    """Compact collapsible sidebar tip when optional AIDA64 subsystems are not exported."""

    dismissed = Signal()

    def __init__(self, palette: ThemePalette = LIGHT_PALETTE):
        super().__init__()
        self.setObjectName("onboard-strip")
        self._palette = palette
        self._expanded = False
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(4)
        self.toggle_btn = make_button(tr("onboard.sidebar.open"), self._toggle, "link")
        top.addWidget(self.toggle_btn, 1)
        self.dismiss_btn = make_button("×", self.dismissed.emit, "link")
        self.dismiss_btn.setToolTip(tr("onboard.sidebar.dismiss_tip"))
        top.addWidget(self.dismiss_btn)
        root.addLayout(top)

        self.steps_wrap = QWidget()
        sl = QVBoxLayout(self.steps_wrap)
        sl.setContentsMargins(0, 2, 0, 0)
        sl.setSpacing(4)
        self._step_labels: list[QLabel] = []
        for key in ("onboard.step1", "onboard.step2", "onboard.step3"):
            lbl = make_label(tr(key), wrap=True)
            lbl.setMinimumWidth(0)
            lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            sl.addWidget(lbl)
            self._step_labels.append(lbl)
        self.steps_wrap.hide()
        root.addWidget(self.steps_wrap)
        self.set_palette(palette)

    def set_palette(self, palette: ThemePalette):
        self._palette = palette
        self.toggle_btn.setStyleSheet(
            f"color: {palette.warn_text}; font-size: 11px; font-weight: 600; text-align: left;"
        )
        self.dismiss_btn.setStyleSheet(
            f"color: {palette.warn_muted}; font-size: 13px; font-weight: 600;"
        )
        for lbl in self._step_labels:
            lbl.setStyleSheet(
                f"color: {palette.warn_text}; font-size: 11px; "
                f"background: {palette.onboard_step_bg}; border-radius: 6px; padding: 4px 6px;"
            )

    def retranslate(self):
        self.toggle_btn.setText(
            tr("onboard.sidebar.close") if self._expanded else tr("onboard.sidebar.open")
        )
        self.dismiss_btn.setToolTip(tr("onboard.sidebar.dismiss_tip"))
        for lbl, key in zip(
            self._step_labels, ("onboard.step1", "onboard.step2", "onboard.step3"), strict=True
        ):
            lbl.setText(tr(key))

    def _toggle(self):
        self._expanded = not self._expanded
        self.steps_wrap.setVisible(self._expanded)
        self.toggle_btn.setText(
            tr("onboard.sidebar.close") if self._expanded else tr("onboard.sidebar.open")
        )


class MonitorPage(QWidget):
    """Refined Master-Detail Monitor: aligned dual-column grid, solid-fill sidebar, live charts."""

    export_requested = Signal(dict)
    open_sensors_power = Signal()
    sensor_pin_changed = Signal()

    def __init__(self, controller: Controller, *, palette: ThemePalette = LIGHT_PALETTE):
        super().__init__()
        self.ctrl = controller
        self._palette: ThemePalette = palette
        self.active_domain: str = "overview"
        self.range_mode: str = "1h"  # 15m | 1h | today | 7d | 30d | custom
        self.custom_day: date = controller.clock().date()
        self.bar_period: int = 7

        self._overview_keys: set[int] = set()
        self._overview_initialized = False
        self._domain_plots: dict[str, set[int]] = {}
        self._resolved_tier: str = "live"

        # Structural cache keys (prevent 2 s widget teardown and guarantee 0 SQL on live ticks).
        self._sidebar_key = None
        self._sidebar_cards: dict[str, _NavCard] = {}
        self._sidebar_sparks: dict[str, MiniSparkline] = {}
        self._sidebar_mini_dial: PowerSundial | None = None
        self._sidebar_onboard: _SidebarOnboardCard | None = None

        self._dial_key = None
        self._mini_dial_key = None
        self._ov_dial_key = None
        self._pwr_dial_key = None
        self._headline_key = None
        self._headline_slots: list[tuple[int, QLabel, _ColorDot]] = []
        self._chip_key = None
        self._chart_key = None
        self._last_range_sig = None
        self._cached_rollup_stats: dict[int, tuple[float, float, float | None, float]] = {}
        self._cached_is_15m: bool = False
        self._table_key = None
        self._table_metas: list[SensorMeta] = []
        self._ledger_key = None
        self._today_points_cache: list[tuple[float, float]] = []

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(18)

        # ---- Left Master Sidebar (268 px; aligned 46 px header + evenly stretched nav cards) ----
        left_col = QWidget()
        left_col.setFixedWidth(268)
        ll = QVBoxLayout(left_col)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(10)

        side_head = QWidget()
        side_head.setFixedHeight(46)
        sh = QHBoxLayout(side_head)
        sh.setContentsMargins(4, 0, 0, 4)
        sh.setSpacing(8)
        self.sidebar_eyebrow = make_label(tr("mon.subsystems"), "eyebrow")
        ef = self.sidebar_eyebrow.font()
        ef.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.0)
        self.sidebar_eyebrow.setFont(ef)
        sh.addWidget(self.sidebar_eyebrow, 0, Qt.AlignmentFlag.AlignBottom)
        self.sidebar_count_lbl = make_label("0", "count-pill")
        sh.addWidget(self.sidebar_count_lbl, 0, Qt.AlignmentFlag.AlignBottom)
        sh.addStretch()
        ll.addWidget(side_head)

        self.sidebar_scroll = QScrollArea()
        self.sidebar_scroll.setWidgetResizable(True)
        self.sidebar_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.sidebar_host = QWidget()
        self.sidebar_layout = QVBoxLayout(self.sidebar_host)
        self.sidebar_layout.setContentsMargins(0, 0, 0, 0)
        self.sidebar_layout.setSpacing(8)
        self.sidebar_scroll.setWidget(self.sidebar_host)
        ll.addWidget(self.sidebar_scroll, 1)
        root.addWidget(left_col)

        # ---- Right Detail Column (aligned 46 px page header + scrollable detail canvas) ----
        right_col = QWidget()
        rl = QVBoxLayout(right_col)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(10)

        # Aligned 46 px page header outside Card 1 so left/right card tops match to the pixel.
        phead = QWidget()
        phead.setFixedHeight(46)
        ph = QHBoxLayout(phead)
        ph.setContentsMargins(0, 0, 0, 2)
        ph.setSpacing(10)

        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(2)
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(10)
        self.domain_title = make_label(tr("mon.overview"), "page-title")
        title_row.addWidget(self.domain_title)
        self.res_badge = make_label(tr("mon.res.live", sec=2), "badge")
        title_row.addWidget(self.res_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addStretch()
        title_col.addLayout(title_row)

        self.domain_subtitle = make_label(domain_subtitle("overview"), "tertiary")
        self.domain_subtitle.setMinimumWidth(0)
        self.domain_subtitle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        title_col.addWidget(self.domain_subtitle)
        ph.addLayout(title_col, 1)

        export_group = QFrame()
        export_group.setObjectName("btngroup")
        eg = QHBoxLayout(export_group)
        eg.setContentsMargins(0, 0, 0, 0)
        eg.setSpacing(0)
        self.export_csv_btn = make_button(
            tr("mon.export_csv"), lambda: self._emit_export("csv"), "btn-left"
        )
        self.export_csv_btn.setFixedHeight(32)
        eg.addWidget(self.export_csv_btn)
        self.export_json_btn = make_button(
            tr("mon.export_json"), lambda: self._emit_export("json"), "btn-right"
        )
        self.export_json_btn.setFixedHeight(32)
        eg.addWidget(self.export_json_btn)
        ph.addWidget(export_group, 0, Qt.AlignmentFlag.AlignBottom)
        rl.addWidget(phead)

        self.detail_scroll = QScrollArea()
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        detail_host = QWidget()
        dl = QVBoxLayout(detail_host)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(12)

        # 1. Unified Timeline Toolbar + Equal-Column Headline Metrics Card.
        header_card, hl = make_card(margins=(18, 13, 18, 14), spacing=12)
        bar_row = QHBoxLayout()
        bar_row.setSpacing(10)
        self.range_seg, self.range_buttons = make_segment_group(
            [
                (tr("mon.range.15m"), lambda: self.set_range_mode("15m")),
                (tr("mon.range.1h"), lambda: self.set_range_mode("1h")),
                (tr("mon.range.today"), lambda: self.set_range_mode("today")),
                (tr("mon.range.7d"), lambda: self.set_range_mode("7d")),
                (tr("mon.range.30d"), lambda: self.set_range_mode("30d")),
                (tr("mon.range.custom"), lambda: self.set_range_mode("custom")),
            ],
            checked_index=1,
        )
        bar_row.addWidget(self.range_seg)

        stepper_group = QFrame()
        stepper_group.setObjectName("stepper-group")
        stepper_group.setFixedHeight(32)
        sg = QHBoxLayout(stepper_group)
        sg.setContentsMargins(0, 0, 0, 0)
        sg.setSpacing(0)

        self.prev_day_btn = make_button("◀", lambda: self.step_day(-1), "stepper-left")
        self.prev_day_btn.setToolTip(tr("mon.prev_day"))
        self.prev_day_btn.setFixedHeight(30)
        sg.addWidget(self.prev_day_btn)

        self.date_edit = SundialDateEdit()
        self.date_edit.setObjectName("stepper-date")
        self.date_edit.set_palette(self._palette)
        self.date_edit.setCalendarPopup(True)
        self._apply_date_locale()
        self.date_edit.setMinimumDate(QDate(2000, 1, 1))
        self.date_edit.setDate(QDate(self.custom_day))
        self.date_edit.setMaximumDate(QDate(self.custom_day))
        self.date_edit.setFixedWidth(104)
        self.date_edit.setFixedHeight(30)
        self.date_edit.dateChanged.connect(self._on_date_changed)
        sg.addWidget(self.date_edit)

        self.next_day_btn = make_button("▶", lambda: self.step_day(1), "stepper-right")
        self.next_day_btn.setToolTip(tr("mon.next_day"))
        self.next_day_btn.setFixedHeight(30)
        sg.addWidget(self.next_day_btn)
        bar_row.addWidget(stepper_group)

        bar_row.addStretch()
        self.reset_zoom_btn = make_button(tr("mon.reset_zoom"), self._reset_zoom)
        self.reset_zoom_btn.setFixedHeight(32)
        self.reset_zoom_btn.hide()
        bar_row.addWidget(self.reset_zoom_btn)
        hl.addLayout(bar_row)

        hdiv = QFrame()
        hdiv.setObjectName("divider")
        hl.addWidget(hdiv)

        self.headline_layout = QHBoxLayout()
        self.headline_layout.setContentsMargins(0, 0, 0, 0)
        self.headline_layout.setSpacing(0)
        hl.addLayout(self.headline_layout)
        dl.addWidget(header_card)

        # 2. Power & Energy Formula Bar (visible only in domain == "power").
        self.formula_frame = QFrame()
        self.formula_frame.setObjectName("formula-bar")
        fl = QHBoxLayout(self.formula_frame)
        fl.setContentsMargins(16, 10, 16, 10)
        fl.setSpacing(10)
        self.formula_label = make_label("", wrap=True)
        self.formula_label.setMinimumWidth(0)
        self.formula_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        fl.addWidget(self.formula_label, 1)
        self.edit_rails_btn = make_button(
            tr("mon.edit_rails"), self.open_sensors_power.emit, "link"
        )
        fl.addWidget(self.edit_rails_btn)
        self.formula_frame.hide()
        dl.addWidget(self.formula_frame)

        # 3. Main Synchronized Multi-Unit Chart Card (single-row chips + Envelope switch right).
        chart_card, cl = make_card(margins=(18, 12, 18, 10), spacing=8)
        chip_top = QHBoxLayout()
        chip_top.setContentsMargins(0, 0, 0, 0)
        chip_top.setSpacing(12)
        self.chip_bar = _SingleRowChipBar(spacing=6)
        chip_top.addWidget(self.chip_bar, 1)

        self.envelope_btn = _EnvelopeToggle(checked=True, palette=self._palette)
        self.envelope_btn.clicked.connect(self._toggle_envelope)
        chip_top.addWidget(self.envelope_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        cl.addLayout(chip_top)

        self.charts = StackedSensorCharts(track_height=110, show_envelope=True)
        self.charts.set_palette(self._palette)
        self.charts.zoom_changed.connect(self.reset_zoom_btn.setVisible)
        cl.addWidget(self.charts, 1)

        self.chart_note = make_label(tr("mon.chart_note"), "tertiary", wrap=True)
        self.chart_note.setMinimumWidth(0)
        self.chart_note.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        cl.addWidget(self.chart_note)
        dl.addWidget(chart_card, 1)

        # 4. Domain-Specific Lower Area (Overview Trio / Subsystem Table / Power Ledger).
        self.lower_stack = _AdaptiveStackedWidget()
        self.lower_stack.addWidget(self._build_overview_lower())
        self.lower_stack.addWidget(self._build_subsystem_lower())
        self.lower_stack.addWidget(self._build_power_lower())
        dl.addWidget(self.lower_stack)

        self.detail_scroll.setWidget(detail_host)
        rl.addWidget(self.detail_scroll, 1)
        root.addWidget(right_col, 1)

    def _apply_date_locale(self):
        if get_language() == "zh_CN":
            loc = QLocale(QLocale.Language.Chinese, QLocale.Country.China)
            fmt = "MM月dd日"
        else:
            loc = QLocale(QLocale.Language.English, QLocale.Country.UnitedStates)
            fmt = "MMM dd"
        self.date_edit.setLocale(loc)
        if self.date_edit.calendarWidget() is not None:
            self.date_edit.calendarWidget().setLocale(loc)
        self.date_edit.setDisplayFormat(fmt)

    def _apply_sub_table_headers(self):
        self.sensor_table.setHorizontalHeaderLabels(
            [
                tr("mon.sub.col.plot"),
                tr("mon.sub.col.pin"),
                tr("mon.sub.col.sensor"),
                tr("mon.sub.col.cat_id"),
                tr("mon.sub.col.live"),
                tr("mon.sub.col.min"),
                tr("mon.sub.col.avg"),
                tr("mon.sub.col.p95"),
                tr("mon.sub.col.max"),
            ]
        )
        for col_idx in (4, 5, 6, 7, 8):
            hitem = self.sensor_table.horizontalHeaderItem(col_idx)
            if hitem is not None:
                hitem.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        for col_idx in (0, 1):
            hitem = self.sensor_table.horizontalHeaderItem(col_idx)
            if hitem is not None:
                hitem.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        pin_hdr = self.sensor_table.horizontalHeaderItem(1)
        if pin_hdr is not None:
            pin_hdr.setToolTip(tr("mon.sub.pin_tip"))

    def _apply_ledger_headers(self):
        self.ledger_table.setHorizontalHeaderLabels(
            [
                tr("mon.power.col.date"),
                tr("mon.power.col.energy"),
                tr("mon.power.col.cost"),
                tr("mon.power.col.recorded"),
                tr("mon.power.col.peak_power"),
                tr("mon.power.col.peak_temp"),
            ]
        )
        for col_idx in (1, 4, 5):
            hitem = self.ledger_table.horizontalHeaderItem(col_idx)
            if hitem is not None:
                hitem.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    def retranslate(self):
        self.sidebar_eyebrow.setText(tr("mon.subsystems"))
        self.export_csv_btn.setText(tr("mon.export_csv"))
        self.export_json_btn.setText(tr("mon.export_json"))
        for btn, key in zip(
            self.range_buttons,
            (
                "mon.range.15m",
                "mon.range.1h",
                "mon.range.today",
                "mon.range.7d",
                "mon.range.30d",
                "mon.range.custom",
            ),
            strict=True,
        ):
            btn.setText(tr(key))
        self.prev_day_btn.setToolTip(tr("mon.prev_day"))
        self.next_day_btn.setToolTip(tr("mon.next_day"))
        self._apply_date_locale()
        self.reset_zoom_btn.setText(tr("mon.reset_zoom"))
        self.edit_rails_btn.setText(tr("mon.edit_rails"))
        self.envelope_btn.retranslate()
        self.chart_note.setText(tr("mon.chart_note"))
        self.ov_c1_title.setText(tr("mon.card.compute"))
        self.ov_c1_link.setText(tr("mon.card.cpu_link"))
        self.ov_c2_title.setText(tr("mon.card.power_rails"))
        self.ov_c2_link.setText(tr("mon.card.breakdown_link"))
        self.ov_c3_title.setText(tr("mon.card.today_energy"))
        self.ov_c3_link.setText(tr("mon.card.ledger_link"))
        self.ov_dial_readout.setText(tr("mon.dial.hover_hint"))
        self.sub_table_hint.setText(tr("mon.sub.table_hint"))
        self._apply_sub_table_headers()
        self.pwr_sundial_title.setText(tr("mon.power.sundial_title"))
        self.pwr_stat_recorded_lbl.setText(tr("mon.power.recorded"))
        self.pwr_stat_avg_lbl.setText(tr("mon.power.avg_power"))
        self.pwr_stat_peak_lbl.setText(tr("mon.power.peak_power"))
        self.pwr_stat_cost_lbl.setText(tr("mon.power.est_cost"))
        self.pwr_dial_readout.setText(tr("mon.dial.hover_hint"))
        self.pwr_bars_title.setText(tr("mon.power.daily_bars"))
        for btn, key in zip(self.period_buttons, ("mon.range.7d", "mon.range.30d"), strict=True):
            btn.setText(tr(key))
        self.exp30_btn.setText(tr("mon.power.export_30d"))
        self.pwr_bars_hint.setText(tr("mon.power.bars_hint"))
        self.pwr_ledger_title.setText(tr("mon.power.ledger_title"))
        self._apply_ledger_headers()
        if self._sidebar_onboard is not None:
            self._sidebar_onboard.retranslate()
        self._sidebar_key = None
        self._headline_key = None
        self._chip_key = None
        self._chart_key = None
        self._table_key = None
        self._ov_dial_key = None
        self._pwr_dial_key = None
        self._mini_dial_key = None
        self._ledger_key = None
        self.daily_bars.update()

    def set_palette(self, palette: ThemePalette):
        self._palette = palette
        self.date_edit.set_palette(palette)
        self.envelope_btn.set_palette(palette)
        self.charts.set_palette(palette)
        self.overview_sundial.set_palette(palette, force=True)
        self.power_sundial.set_palette(palette, force=True)
        self.daily_bars.set_palette(palette)
        self._sub_table_delegate.set_palette(palette)
        self._ledger_delegate.set_palette(palette)
        self.sensor_table.viewport().update()
        self.ledger_table.viewport().update()
        for dom, card in self._sidebar_cards.items():
            card.set_palette(palette, _domain_spark_color(dom, palette))
        if self._sidebar_onboard is not None:
            self._sidebar_onboard.set_palette(palette)
        # Force dynamic color-bearing elements to re-render with the new palette.
        self._headline_key = None
        self._chip_key = None
        self._chart_key = None
        self._table_key = None
        self._ov_dial_key = None
        self._pwr_dial_key = None
        self._mini_dial_key = None

    def _build_overview_lower(self) -> QWidget:
        wrap = QWidget()
        wrap.setFixedHeight(184)
        row = QHBoxLayout(wrap)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)

        # Card 1: Compute & Storage
        c1, l1 = make_card(margins=(15, 13, 15, 12), spacing=0)
        h1 = QHBoxLayout()
        h1.setContentsMargins(0, 0, 0, 8)
        self.ov_c1_title = make_label(tr("mon.card.compute"), "section")
        h1.addWidget(self.ov_c1_title)
        h1.addStretch()
        self.ov_c1_link = make_button(
            tr("mon.card.cpu_link"), lambda: self.select_domain("cpu"), "link"
        )
        h1.addWidget(self.ov_c1_link)
        l1.addLayout(h1)
        self.ov_compute_rows: list[tuple[QLabel, QLabel]] = []
        for idx in range(4):
            if idx > 0:
                d = QFrame()
                d.setObjectName("divider")
                l1.addWidget(d)
            rwrap = QWidget()
            rwrap.setFixedHeight(30)
            r = QHBoxLayout(rwrap)
            r.setContentsMargins(0, 0, 0, 0)
            k_lbl = make_label("", "muted")
            k_lbl.setMinimumWidth(0)
            k_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            v_lbl = make_label("—", "kv-val")
            r.addWidget(k_lbl, 1)
            r.addWidget(v_lbl)
            l1.addWidget(rwrap)
            self.ov_compute_rows.append((k_lbl, v_lbl))
        l1.addStretch()
        row.addWidget(c1, 1)

        # Card 2: Active Power Rails
        c2, l2 = make_card(margins=(15, 13, 15, 12), spacing=0)
        h2 = QHBoxLayout()
        h2.setContentsMargins(0, 0, 0, 8)
        self.ov_c2_title = make_label(tr("mon.card.power_rails"), "section")
        h2.addWidget(self.ov_c2_title)
        h2.addStretch()
        self.ov_c2_link = make_button(
            tr("mon.card.breakdown_link"), lambda: self.select_domain("power"), "link"
        )
        h2.addWidget(self.ov_c2_link)
        l2.addLayout(h2)
        self.ov_power_rows: list[tuple[QLabel, QLabel]] = []
        self._ov_power_dividers: list[QFrame] = []
        for idx in range(4):
            if idx > 0:
                d = QFrame()
                d.setObjectName("divider")
                l2.addWidget(d)
                self._ov_power_dividers.append(d)
            rwrap = QWidget()
            rwrap.setFixedHeight(30)
            r = QHBoxLayout(rwrap)
            r.setContentsMargins(0, 0, 0, 0)
            k_lbl = make_label("", "muted")
            k_lbl.setMinimumWidth(0)
            k_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            v_lbl = make_label("—", "kv-val")
            r.addWidget(k_lbl, 1)
            r.addWidget(v_lbl)
            l2.addWidget(rwrap)
            self.ov_power_rows.append((k_lbl, v_lbl))
        l2.addStretch()
        row.addWidget(c2, 1)

        # Card 3: Today's Energy (refined card with 84 px PowerSundial & Semilight cost)
        c3, l3 = make_card(margins=(15, 13, 15, 11), spacing=6)
        h3 = QHBoxLayout()
        self.ov_c3_title = make_label(tr("mon.card.today_energy"), "section")
        h3.addWidget(self.ov_c3_title)
        h3.addStretch()
        self.ov_c3_link = make_button(
            tr("mon.card.ledger_link"), lambda: self.select_domain("power"), "link"
        )
        h3.addWidget(self.ov_c3_link)
        l3.addLayout(h3)

        body3 = QHBoxLayout()
        body3.setSpacing(12)
        self.overview_sundial = PowerSundial(dark=self._palette.is_dark, size=84, interactive=True)
        self.overview_sundial.set_palette(self._palette)
        self.overview_sundial.spoke_hovered.connect(self._on_ov_spoke_hover)
        body3.addWidget(self.overview_sundial, 0, Qt.AlignmentFlag.AlignVCenter)

        meta3 = QVBoxLayout()
        meta3.setSpacing(3)
        self.ov_cost_label = make_label("¥ —", "cost-num")
        self.ov_cost_label.setFont(display_font(26, QFont.Weight(350)))
        meta3.addWidget(self.ov_cost_label)
        self.ov_tariff_label = make_label("", "tertiary")
        meta3.addWidget(self.ov_tariff_label)
        self.ov_recorded_label = make_label(tr("mon.no_recorded_intervals"), "muted", wrap=True)
        self.ov_recorded_label.setMinimumWidth(0)
        self.ov_recorded_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        meta3.addWidget(self.ov_recorded_label)
        body3.addLayout(meta3, 1)
        l3.addLayout(body3)

        self.ov_dial_readout = make_label(tr("mon.dial.hover_hint"), "tertiary")
        self.ov_dial_readout.setMinimumWidth(0)
        self.ov_dial_readout.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        l3.addWidget(self.ov_dial_readout)
        l3.addStretch()
        row.addWidget(c3, 1)

        for card_w in (c1, c2, c3):
            card_w.setMinimumWidth(0)
            card_w.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        return wrap

    def _build_subsystem_lower(self) -> QWidget:
        card, cl = make_card(margins=(18, 14, 18, 12), spacing=8)
        hd = QHBoxLayout()
        self.sub_table_title = make_label(tr("mon.sub.all_sensors"), "section")
        hd.addWidget(self.sub_table_title)
        hd.addStretch()
        self.sub_table_hint = make_label(tr("mon.sub.table_hint"), "tertiary")
        hd.addWidget(self.sub_table_hint)
        cl.addLayout(hd)

        self.sensor_table = make_table(
            [
                tr("mon.sub.col.plot"),
                tr("mon.sub.col.pin"),
                tr("mon.sub.col.sensor"),
                tr("mon.sub.col.cat_id"),
                tr("mon.sub.col.live"),
                tr("mon.sub.col.min"),
                tr("mon.sub.col.avg"),
                tr("mon.sub.col.p95"),
                tr("mon.sub.col.max"),
            ]
        )
        self.sensor_table.setMouseTracking(True)
        self._sub_table_delegate = TelemetryTableDelegate(
            self.sensor_table,
            palette=self._palette,
            check_cols=(0,),
            cat_id_col=3,
            value_cols=(4, 5, 6, 7, 8),
        )
        self.sensor_table.setItemDelegate(self._sub_table_delegate)
        hdr = self.sensor_table.horizontalHeader()
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for col_idx, width in (
            (0, 52),
            (1, 52),
            (3, 152),
            (4, 78),
            (5, 70),
            (6, 70),
            (7, 74),
            (8, 70),
        ):
            hdr.setSectionResizeMode(col_idx, QHeaderView.ResizeMode.Fixed)
            self.sensor_table.setColumnWidth(col_idx, width)
        self._apply_sub_table_headers()
        self.sensor_table.setMinimumHeight(230)
        self.sensor_table.itemChanged.connect(self._on_sensor_table_item_changed)
        cl.addWidget(self.sensor_table)
        return card

    def _build_power_lower(self) -> QWidget:
        wrap = QWidget()
        vl = QVBoxLayout(wrap)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(12)

        top = QHBoxLayout()
        top.setSpacing(12)

        # Left card: 92 px PowerSundial + Today's stats
        c_dial, dl = make_card(margins=(15, 13, 15, 12), spacing=8)
        dh = QHBoxLayout()
        self.pwr_sundial_title = make_label(tr("mon.power.sundial_title"), "section")
        dh.addWidget(self.pwr_sundial_title)
        dh.addStretch()
        self.power_date_lbl = make_label("", "tertiary")
        dh.addWidget(self.power_date_lbl)
        dl.addLayout(dh)

        drow = QHBoxLayout()
        drow.setSpacing(12)
        self.power_sundial = PowerSundial(dark=self._palette.is_dark, size=92, interactive=True)
        self.power_sundial.set_palette(self._palette)
        self.power_sundial.spoke_hovered.connect(self._on_pwr_spoke_hover)
        drow.addWidget(self.power_sundial, 0, Qt.AlignmentFlag.AlignVCenter)

        stats_col = QVBoxLayout()
        stats_col.setSpacing(0)
        self.pwr_stat_recorded_lbl, self.pwr_stat_recorded = self._kv_row(
            stats_col, tr("mon.power.recorded"), first=True
        )
        self.pwr_stat_avg_lbl, self.pwr_stat_avg = self._kv_row(
            stats_col, tr("mon.power.avg_power")
        )
        self.pwr_stat_peak_lbl, self.pwr_stat_peak = self._kv_row(
            stats_col, tr("mon.power.peak_power")
        )
        self.pwr_stat_cost_lbl, self.pwr_stat_cost = self._kv_row(
            stats_col, tr("mon.power.est_cost")
        )
        drow.addLayout(stats_col, 1)
        dl.addLayout(drow)

        self.pwr_dial_readout = make_label(tr("mon.dial.hover_hint"), "tertiary")
        dl.addWidget(self.pwr_dial_readout)
        self.energy_notice = make_label("", "warn-text", wrap=True)
        self.energy_notice.hide()
        dl.addWidget(self.energy_notice)
        top.addWidget(c_dial, 9)

        # Right card: Daily Energy Bars (7d / 30d) + Export 30d CSV
        c_bars, bl = make_card(margins=(15, 13, 15, 12), spacing=8)
        bh = QHBoxLayout()
        bh.setSpacing(8)
        self.pwr_bars_title = make_label(tr("mon.power.daily_bars"), "section")
        bh.addWidget(self.pwr_bars_title)
        bh.addStretch()
        pseg, self.period_buttons = make_segment_group(
            [
                (tr("mon.range.7d"), lambda: self.set_bar_period(7)),
                (tr("mon.range.30d"), lambda: self.set_bar_period(30)),
            ],
            checked_index=0,
        )
        bh.addWidget(pseg)
        self.exp30_btn = make_button(tr("mon.power.export_30d"), lambda: self._emit_export("daily"))
        self.exp30_btn.setFixedHeight(32)
        bh.addWidget(self.exp30_btn)
        bl.addLayout(bh)

        self.daily_bars = DailyBars(max_height=112)
        self.daily_bars.set_palette(self._palette)
        self.daily_bars.day_clicked.connect(self.open_day)
        bl.addWidget(self.daily_bars)
        self.pwr_bars_hint = make_label(tr("mon.power.bars_hint"), "tertiary")
        bl.addWidget(self.pwr_bars_hint)
        for card_w in (c_dial, c_bars):
            card_w.setMinimumWidth(0)
            card_w.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        top.addWidget(c_bars, 11)
        vl.addLayout(top)

        # Bottom card: Clickable 30-Day Energy Ledger
        c_led, ll = make_card(margins=(18, 14, 18, 12), spacing=8)
        lh = QHBoxLayout()
        self.pwr_ledger_title = make_label(tr("mon.power.ledger_title"), "section")
        lh.addWidget(self.pwr_ledger_title)
        lh.addStretch()
        self.ledger_tariff_lbl = make_label("", "tertiary")
        lh.addWidget(self.ledger_tariff_lbl)
        ll.addLayout(lh)

        self.ledger_table = make_table(
            [
                tr("mon.power.col.date"),
                tr("mon.power.col.energy"),
                tr("mon.power.col.cost"),
                tr("mon.power.col.recorded"),
                tr("mon.power.col.peak_power"),
                tr("mon.power.col.peak_temp"),
            ]
        )
        self.ledger_table.setMouseTracking(True)
        self._ledger_delegate = TelemetryTableDelegate(
            self.ledger_table,
            palette=self._palette,
            value_cols=(1, 4, 5),
        )
        self.ledger_table.setItemDelegate(self._ledger_delegate)
        self._apply_ledger_headers()
        self.ledger_table.setMinimumHeight(210)
        self.ledger_table.setMaximumHeight(280)
        self.ledger_table.itemClicked.connect(self._on_ledger_row_clicked)
        ll.addWidget(self.ledger_table)
        vl.addWidget(c_led)
        return wrap

    @staticmethod
    def _kv_row(
        parent_layout: QVBoxLayout, label: str, *, first: bool = False
    ) -> tuple[QLabel, QLabel]:
        if not first:
            d = QFrame()
            d.setObjectName("divider")
            parent_layout.addWidget(d)
        wrap = QWidget()
        wrap.setFixedHeight(28)
        row = QHBoxLayout(wrap)
        row.setContentsMargins(0, 0, 0, 0)
        k_lbl = make_label(label, "muted")
        row.addWidget(k_lbl)
        row.addStretch()
        val = make_label("—", "kv-val")
        row.addWidget(val)
        parent_layout.addWidget(wrap)
        return k_lbl, val

    # ---- Public Navigation & Controls ----

    def select_domain(self, domain: str):
        key = domain.strip().lower()
        if key not in DOMAIN_NAMES:
            key = "overview"
        self.active_domain = key
        for d_key, btn in self._sidebar_cards.items():
            btn.setChecked(d_key == key)
        self._headline_key = None
        self._chip_key = None
        self._chart_key = None
        self._last_range_sig = None
        self._table_key = None
        now = self.ctrl.clock()
        self.refresh_view(
            now,
            self.ctrl.store.load_settings(),
            self.ctrl.store.daily(now.date(), now.tzinfo),
        )

    def set_range_mode(self, mode: str):
        self.range_mode = mode
        for btn, val in zip(
            self.range_buttons, ("15m", "1h", "today", "7d", "30d", "custom"), strict=True
        ):
            btn.setChecked(val == mode)
        now = self.ctrl.clock()
        if mode == "today":
            self.custom_day = now.date()
            self.date_edit.blockSignals(True)
            self.date_edit.setDate(QDate(self.custom_day))
            self.date_edit.blockSignals(False)
        self._chart_key = None
        self._last_range_sig = None
        self.refresh_view(
            now,
            self.ctrl.store.load_settings(),
            self.ctrl.store.daily(now.date(), now.tzinfo),
        )

    def step_day(self, delta_days: int):
        today = self.ctrl.clock().date()
        target = self.custom_day + timedelta(days=delta_days)
        min_d = date(2000, 1, 1)
        target = max(min_d, min(today, target))
        self.open_day(target)

    def open_day(self, target_day: date):
        today = self.ctrl.clock().date()
        target_day = max(date(2000, 1, 1), min(today, target_day))
        self.custom_day = target_day
        self.date_edit.blockSignals(True)
        self.date_edit.setDate(QDate(target_day))
        self.date_edit.blockSignals(False)
        self.range_mode = (
            "today" if target_day == today and self.range_mode == "today" else "custom"
        )
        for btn, val in zip(
            self.range_buttons, ("15m", "1h", "today", "7d", "30d", "custom"), strict=True
        ):
            btn.setChecked(val == self.range_mode)
        self._chart_key = None
        self._last_range_sig = None
        now = self.ctrl.clock()
        self.refresh_view(
            now,
            self.ctrl.store.load_settings(),
            self.ctrl.store.daily(now.date(), now.tzinfo),
        )

    def set_bar_period(self, days: int):
        self.bar_period = days
        for btn, val in zip(self.period_buttons, (7, 30), strict=True):
            btn.setChecked(val == days)
        self._ledger_key = None
        now = self.ctrl.clock()
        self.refresh_view(
            now,
            self.ctrl.store.load_settings(),
            self.ctrl.store.daily(now.date(), now.tzinfo),
        )

    def _on_date_changed(self, value: QDate):
        self.custom_day = value.toPython()
        self.range_mode = "custom"
        for btn, val in zip(
            self.range_buttons, ("15m", "1h", "today", "7d", "30d", "custom"), strict=True
        ):
            btn.setChecked(val == "custom")
        self._chart_key = None
        self._last_range_sig = None
        now = self.ctrl.clock()
        self.refresh_view(
            now,
            self.ctrl.store.load_settings(),
            self.ctrl.store.daily(now.date(), now.tzinfo),
        )

    def _on_ledger_row_clicked(self, item: QTableWidgetItem):
        date_item = self.ledger_table.item(item.row(), 0)
        if date_item:
            self.open_day(date.fromisoformat(date_item.text()))

    def _on_ov_spoke_hover(self, text: str):
        self.ov_dial_readout.setText(text or tr("mon.dial.hover_hint"))

    def _on_pwr_spoke_hover(self, text: str):
        self.pwr_dial_readout.setText(text or tr("mon.dial.hover_hint"))

    def _toggle_envelope(self):
        enabled = not self.charts.show_envelope
        self.charts.set_show_envelope(enabled)
        self.envelope_btn.blockSignals(True)
        self.envelope_btn.setChecked(enabled)
        self.envelope_btn.blockSignals(False)

    def _reset_zoom(self):
        self.charts.reset_zoom()

    def _dismiss_onboarding(self):
        old = self.ctrl.store.load_settings()
        if not old.onboarding_dismissed:
            self.ctrl.store.save_settings(replace(old, onboarding_dismissed=True))
        if self._sidebar_onboard is not None:
            self._sidebar_onboard.hide()

    # ---- Time Window & Export ----

    def _time_window(self, now: datetime) -> tuple[float, float, str]:
        now_ts = now.timestamp()
        zone = now.tzinfo
        if self.range_mode == "15m":
            return now_ts - 900.0, now_ts, "live"
        if self.range_mode == "1h":
            return now_ts - 3600.0, now_ts, "live"
        if self.range_mode == "today":
            lower, upper = day_bounds(now.date(), zone)
            return lower, min(upper, max(lower + 3600.0, now_ts)), "1m"
        if self.range_mode == "7d":
            lower, _ = day_bounds(now.date() - timedelta(days=6), zone)
            return lower, now_ts, "1m"
        if self.range_mode == "30d":
            lower, _ = day_bounds(now.date() - timedelta(days=29), zone)
            return lower, now_ts, "15m"
        lower, upper = day_bounds(self.custom_day, zone)
        return lower, upper, "1m"

    def _active_plotted_keys(
        self,
        catalog: dict[tuple[str, str], SensorMeta],
        settings: Settings,
    ) -> list[int]:
        if self.active_domain == "overview":
            return sorted(self._overview_keys)
        return sorted(self._ensure_domain_plot_set(self.active_domain, catalog, settings))

    def _emit_export(self, kind: str):
        now = self.ctrl.clock()
        zone = now.tzinfo
        settings = self.ctrl.store.load_settings()
        if kind == "daily":
            self.export_requested.emit(
                {
                    "fmt": "csv",
                    "resolution": "daily",
                    "sensor_keys": [],
                    "start_ts": 0.0,
                    "end_ts": 0.0,
                    "tariff": settings.tariff,
                    "end_day": now.date(),
                    "zone": zone,
                }
            )
            return

        catalog = self.ctrl.store.load_sensors()
        keys = self._active_plotted_keys(catalog, settings)
        if not keys:
            return
        include_total = TOTAL_POWER_KEY in keys
        real_keys = [k for k in keys if k != TOTAL_POWER_KEY]
        start_ts, end_ts, res = self._time_window(now)
        ring_series = None
        live_total_power = None
        resolution_label = None
        if res == "live":
            by_key = {m.sensor_key: m for m in catalog.values()}
            ring_series = []
            for key in real_keys:
                meta = by_key.get(key)
                if not meta:
                    continue
                ring_series.append(
                    {
                        "category": meta.category,
                        "sensor_id": meta.sensor_id,
                        "name": meta.display_name,
                        "unit": meta.unit,
                        "points": self.ctrl.ring.query_series(meta.identity, start_ts, end_ts),
                    }
                )
            if include_total:
                energy_idents = [("pwr", sid) for sid in settings.energy_sensor_ids]
                live_total_power = self.ctrl.ring.query_total_power(
                    energy_idents, settings.overhead_watts, start_ts, end_ts
                )
            resolution_label = f"live_{settings.poll_interval_seconds}s"
            export_res = "live"
        else:
            export_res = (
                self.ctrl.store.resolve_rollup_tier(
                    real_keys, start_ts, end_ts, preferred=res, end_inclusive=False
                )
                if real_keys
                else res
            )

        payload: dict = {
            "fmt": kind,
            "resolution": export_res,
            "sensor_keys": keys,
            "start_ts": start_ts,
            "end_ts": end_ts,
            "tariff": settings.tariff,
            "end_day": now.date(),
            "zone": zone,
            "ring_series": ring_series,
            "end_inclusive": False,
            "include_total_power": include_total,
            "live_total_power": live_total_power,
        }
        if resolution_label is not None:
            payload["resolution_label"] = resolution_label
        self.export_requested.emit(payload)

    # ---- Domain & Selection Helpers ----

    @staticmethod
    def _group_by_domain(
        catalog: dict[tuple[str, str], SensorMeta],
    ) -> dict[str, list[SensorMeta]]:
        grouped: dict[str, list[SensorMeta]] = {}
        for meta in catalog.values():
            if meta.archived:
                continue
            dom = classify_hardware_domain(meta.category, meta.sensor_id, meta.ui_group, meta.label)
            grouped.setdefault(dom, []).append(meta)
        for items in grouped.values():
            items.sort(key=lambda m: (0 if m.pinned else 1, m.sensor_key))
        return grouped

    def _ensure_overview_defaults(
        self,
        catalog: dict[tuple[str, str], SensorMeta],
        settings: Settings,
    ):
        if self._overview_initialized or not catalog:
            return
        self._overview_initialized = True
        self._overview_keys = {TOTAL_POWER_KEY} if settings.energy_sensor_ids else set()
        active = [m for m in catalog.values() if not m.archived]
        by_upper = {m.sensor_id.upper(): m.sensor_key for m in active}
        for sid in ("TCPUPKG", "TGPU1DIO", "TGPU1"):
            k = by_upper.get(sid)
            if k is not None:
                self._overview_keys.add(k)
        if len(self._overview_keys) < 2:
            for m in sorted(active, key=lambda x: (0 if x.pinned else 1, x.sensor_key))[:3]:
                self._overview_keys.add(m.sensor_key)

    def _ensure_domain_plot_set(
        self,
        domain: str,
        catalog: dict[tuple[str, str], SensorMeta],
        settings: Settings,
    ) -> set[int]:
        if domain not in self._domain_plots:
            defaults = default_domain_plot_keys(
                domain, list(catalog.values()), settings.energy_sensor_ids
            )
            self._domain_plots[domain] = set(defaults)
        return self._domain_plots[domain]

    def _series_color_map(
        self,
        catalog: dict[tuple[str, str], SensorMeta],
        plotted_keys: list[int],
    ) -> dict[int, str]:
        """Compute deterministic series colors matching StackedSensorCharts tracks."""
        pal = self._palette
        by_key = {m.sensor_key: m for m in catalog.values()}
        colors: dict[int, str] = {}
        unit_counts: dict[str, int] = {}
        if TOTAL_POWER_KEY in plotted_keys:
            colors[TOTAL_POWER_KEY] = pal.accent
            unit_counts["W"] = 1
        for k in plotted_keys:
            m = by_key.get(k)
            if m is None:
                continue
            idx = unit_counts.get(m.unit, 0)
            unit_counts[m.unit] = idx + 1
            colors[k] = _unit_colors(m.unit, pal)[idx % len(_unit_colors(m.unit, pal))]
        return colors

    # ---- Main Refresh Loop (0 SQL on 2 s Live Ticks) ----

    def refresh_view(self, now: datetime, settings: Settings, today_total: DayTotal):
        today = now.date()
        zone = now.tzinfo
        self.date_edit.setMaximumDate(QDate(today))
        self.next_day_btn.setEnabled(self.custom_day < today)
        self.prev_day_btn.setEnabled(self.custom_day > date(2000, 1, 1))

        live_fresh = self.ctrl.is_live_fresh(now)
        latest = self.ctrl.ring.latest_readings() if live_fresh else {}
        catalog = self.ctrl.store.load_sensors()
        grouped = self._group_by_domain(catalog)

        self._ensure_overview_defaults(catalog, settings)
        active_hw_domains = [d for d in DOMAIN_ORDER if d != "power" and grouped.get(d)]
        valid_domains = {"overview", "power", *active_hw_domains}
        if self.active_domain not in valid_domains:
            self.active_domain = "overview"

        # Refresh today's power points only when DB revision / day / tariff changes.
        dial_key = (today, day_bounds(today, zone), self.ctrl.store.revision, settings.tariff)
        if dial_key != self._dial_key:
            self._today_points_cache = self.ctrl.store.power_points(today, zone)
            self._dial_key = dial_key

        # 1. Master Sidebar (zero teardown on 2 s ticks).
        self._refresh_sidebar(
            now,
            settings,
            today_total,
            grouped,
            active_hw_domains,
            latest,
            live_fresh,
            dial_key=dial_key,
        )

        # 2. Detail Header & Formula Bar.
        if self.active_domain == "overview":
            self.domain_title.setText(tr("mon.overview"))
            self.domain_subtitle.setText(domain_subtitle("overview"))
        elif self.active_domain == "power":
            self.domain_title.setText(domain_label("power", DOMAIN_LABELS["power"]))
            self.domain_subtitle.setText(domain_subtitle("power"))
        else:
            cnt = len(grouped.get(self.active_domain, ()))
            label = domain_label(
                self.active_domain,
                DOMAIN_LABELS.get(self.active_domain, self.active_domain.title()),
            )
            self.domain_title.setText(
                tr("mon.domain_title", label=label, count=cnt, plural="s" if cnt != 1 else "")
            )
            self.domain_subtitle.setText(domain_subtitle(self.active_domain))

        self.formula_frame.setVisible(self.active_domain == "power")
        if self.active_domain == "power":
            self._update_formula_bar(catalog, latest, settings, live_fresh)

        plotted_keys = self._active_plotted_keys(catalog, settings)
        series_colors = self._series_color_map(catalog, plotted_keys)

        # 3. Dynamic Headline Strip (equal-width grid with series-matched indicator dots).
        self._refresh_headlines(
            catalog, grouped, latest, settings, today_total, live_fresh, series_colors
        )

        # 4. Chart Controls (Single-row adaptive chips / Presets) + Synchronized Curves.
        self._refresh_chart_controls(catalog, grouped, settings, series_colors)
        has_plotted = bool(plotted_keys)
        self.export_csv_btn.setEnabled(has_plotted)
        self.export_json_btn.setEnabled(has_plotted)
        self._refresh_charts(now, settings, catalog, plotted_keys)

        # 5. Domain-Specific Lower Area.
        if self.active_domain == "overview":
            self.lower_stack.setCurrentIndex(0)
            self._refresh_overview_lower(
                now, settings, today_total, catalog, grouped, latest, live_fresh, dial_key
            )
        elif self.active_domain == "power":
            self.lower_stack.setCurrentIndex(2)
            self._refresh_power_lower(now, settings, today_total, dial_key)
        else:
            self.lower_stack.setCurrentIndex(1)
            self._refresh_subsystem_table(
                now, settings, grouped.get(self.active_domain, []), latest, live_fresh
            )

    # ---- Master Sidebar Implementation ----

    def _refresh_sidebar(
        self,
        now: datetime,
        settings: Settings,
        today_total: DayTotal,
        grouped: dict[str, list[SensorMeta]],
        active_hw_domains: list[str],
        latest: dict[tuple[str, str], SensorReading],
        live_fresh: bool,
        *,
        dial_key,
    ):
        pal = self._palette
        missing_optional = not grouped.get("fans") or not grouped.get("memory")
        show_onboard = missing_optional and not settings.onboarding_dismissed
        sidebar_key = (tuple(active_hw_domains), show_onboard, get_language())

        if sidebar_key != self._sidebar_key:
            self._sidebar_key = sidebar_key
            self._sidebar_cards.clear()
            self._sidebar_sparks.clear()
            self._sidebar_mini_dial = None
            self._sidebar_onboard = None
            while self.sidebar_layout.count():
                item = self.sidebar_layout.takeAt(0)
                if item.widget():
                    item.widget().hide()
                    item.widget().deleteLater()

            # Overview card
            ov_col = _domain_spark_color("overview", pal)
            ov_spark = MiniSparkline(width=68, height=32, color=ov_col)
            ov_card = _NavCard(
                tr("mon.overview"), right_widget=ov_spark, palette=pal, spark_color=ov_col
            )
            ov_card.clicked.connect(lambda: self.select_domain("overview"))
            self.sidebar_layout.addWidget(ov_card, 1)
            self._sidebar_cards["overview"] = ov_card
            self._sidebar_sparks["overview"] = ov_spark

            # Hardware subsystem cards
            for dom in active_hw_domains:
                scol = _domain_spark_color(dom, pal)
                spark = MiniSparkline(width=68, height=32, color=scol)
                card = _NavCard(
                    domain_label(dom, DOMAIN_LABELS.get(dom, dom.title())),
                    right_widget=spark,
                    palette=pal,
                    spark_color=scol,
                )
                card.clicked.connect(lambda checked=False, d=dom: self.select_domain(d))
                self.sidebar_layout.addWidget(card, 1)
                self._sidebar_cards[dom] = card
                self._sidebar_sparks[dom] = spark

            # Peer Power & Energy card with 44 px ornamental mini PowerSundial
            mini_dial = PowerSundial(dark=pal.is_dark, size=44, mini=True, interactive=False)
            mini_dial.set_palette(pal)
            pwr_card = _NavCard(
                domain_label("power", DOMAIN_LABELS["power"]),
                right_widget=mini_dial,
                palette=pal,
                spark_color=pal.sand,
            )
            pwr_card.clicked.connect(lambda: self.select_domain("power"))
            self.sidebar_layout.addWidget(pwr_card, 1)
            self._sidebar_cards["power"] = pwr_card
            self._sidebar_mini_dial = mini_dial

            if show_onboard:
                onboard = _SidebarOnboardCard(palette=pal)
                onboard.dismissed.connect(self._dismiss_onboarding)
                self.sidebar_layout.addWidget(onboard, 0)
                onboard.show()
                self._sidebar_onboard = onboard

            self.sidebar_count_lbl.setText(str(len(self._sidebar_cards)))
            self._mini_dial_key = None

        for d_key, btn in self._sidebar_cards.items():
            btn.setChecked(d_key == self.active_domain)

        now_ts = now.timestamp()
        spark_start = now_ts - 3600.0
        energy_idents = [("pwr", sid) for sid in settings.energy_sensor_ids]
        tot_w = self.ctrl.live_power_watts if live_fresh else None

        # Update Overview card in place
        total_sensors = sum(len(v) for v in grouped.values())
        ov_card = self._sidebar_cards["overview"]
        ov_card.count_lbl.setText(f"{total_sensors}")
        cpu_t = self._first_live(grouped.get("cpu", []), latest, "temp")
        gpu_t = self._first_live(grouped.get("gpu", []), latest, "temp")
        ov_parts = []
        if tot_w is not None:
            ov_parts.append(f"{tot_w:.1f} W")
        if cpu_t is not None:
            ov_parts.append(f"{cpu_t[1].value:.0f} °C")
        if gpu_t is not None:
            ov_parts.append(f"{gpu_t[1].value:.0f} °C")
        ov_card.set_primary_text(" · ".join(ov_parts) if ov_parts else tr("mon.waiting_data"))
        ov_card.sub_lbl.setText(tr("mon.ov_sub"))
        tot_pts = self.ctrl.ring.query_total_power(
            energy_idents, settings.overhead_watts, spark_start, now_ts
        )
        self._sidebar_sparks["overview"].set_values([v for _, v in tot_pts][-24:])

        # Update Hardware Subsystem cards in place
        for dom in active_hw_domains:
            metas = grouped.get(dom, [])
            card = self._sidebar_cards[dom]
            card.count_lbl.setText(f"{len(metas)}")
            primary_meta = self._primary_spark_sensor(dom, metas)
            prim_txt, sub_txt = self._domain_sidebar_lines(dom, metas, latest)
            card.set_primary_text(prim_txt)
            card.sub_lbl.setText(sub_txt)
            if primary_meta is not None:
                pts = self.ctrl.ring.query_series(primary_meta.identity, spark_start, now_ts)
                self._sidebar_sparks[dom].set_values([v for _, v in pts][-24:])
            else:
                self._sidebar_sparks[dom].set_values(())

        # Update Peer Power & Energy card in place
        pwr_card = self._sidebar_cards["power"]
        rail_cnt = len(settings.energy_sensor_ids)
        pwr_card.count_lbl.setText(
            tr("mon.rails_one") if rail_cnt == 1 else tr("mon.rails_many", n=rail_cnt)
        )
        cost_str = (
            format_cost(today_total.kwh * settings.tariff) if self._today_points_cache else "¥ —"
        )
        w_str = f"{tot_w:.1f} W" if tot_w is not None else "— W"
        pwr_card.set_primary_text(f"{w_str} · {cost_str}")
        kwh_str = f"{today_total.kwh:.2f} kWh" if self._today_points_cache else "—"
        batt_lvl = self._first_live_by_ids(grouped.get("power", []), latest, ("SBATTLVL",))
        pwr_sub = (
            f"{kwh_str} · {tr('mon.batt_short', pct=round(batt_lvl[1].value))}"
            if batt_lvl is not None
            else f"{kwh_str} · {tr('mon.ledger_30d')}"
        )
        pwr_card.sub_lbl.setText(pwr_sub)
        if dial_key != self._mini_dial_key and self._sidebar_mini_dial is not None:
            self._mini_dial_key = dial_key
            self._sidebar_mini_dial.energy_label.setText(
                f"{today_total.kwh:.1f}" if self._today_points_cache else "—"
            )
            self._sidebar_mini_dial.set_data(
                now.date(), self._today_points_cache, now, zone=now.tzinfo
            )

    @staticmethod
    def _first_live(
        metas: list[SensorMeta],
        latest: dict[tuple[str, str], SensorReading],
        category: str | None = None,
    ) -> tuple[SensorMeta, SensorReading] | None:
        for m in metas:
            if category is not None and m.category != category:
                continue
            r = latest.get(m.identity)
            if r is not None:
                return m, r
        return None

    @staticmethod
    def _first_live_by_ids(
        metas: list[SensorMeta],
        latest: dict[tuple[str, str], SensorReading],
        preferred_ids: tuple[str, ...],
    ) -> tuple[SensorMeta, SensorReading] | None:
        by_upper = {m.sensor_id.upper(): m for m in metas}
        for sid in preferred_ids:
            m = by_upper.get(sid.upper())
            if m is None:
                continue
            r = latest.get(m.identity)
            if r is not None:
                return m, r
        return None

    @staticmethod
    def _first_meta_by_ids(
        metas: list[SensorMeta],
        preferred_ids: tuple[str, ...],
    ) -> SensorMeta | None:
        by_upper = {m.sensor_id.upper(): m for m in metas}
        for sid in preferred_ids:
            m = by_upper.get(sid.upper())
            if m is not None:
                return m
        return None

    @staticmethod
    def _primary_spark_sensor(domain: str, metas: list[SensorMeta]) -> SensorMeta | None:
        if not metas:
            return None
        preferred_ids = {
            "cpu": ("TCPUPKG", "PCPUPKG"),
            "gpu": ("TGPU1DIO", "TGPU1", "PGPU1"),
            "storage": ("THDD1", "TSSD1"),
            "fans": ("FCPU", "FGPU1"),
            "memory": ("SUSEDMEM", "SMEMUTI"),
        }.get(domain, ())
        by_upper = {m.sensor_id.upper(): m for m in metas}
        for sid in preferred_ids:
            if sid in by_upper:
                return by_upper[sid]
        return metas[0]

    def _domain_sidebar_lines(
        self,
        domain: str,
        metas: list[SensorMeta],
        latest: dict[tuple[str, str], SensorReading],
    ) -> tuple[str, str]:
        if domain == "cpu":
            t = self._first_live(metas, latest, "temp")
            p = self._first_live(metas, latest, "pwr")
            u = self._first_live_by_ids(metas, latest, ("SCPUUTI",))
            c = self._first_live_by_ids(metas, latest, ("SCPUCLK",))
            v = self._first_live(metas, latest, "volt")
            parts = [format_sensor_value(x[1].value, x[0].unit) for x in (t, p) if x is not None]
            sub_parts = [
                format_sensor_value(x[1].value, x[0].unit) for x in (u, c) if x is not None
            ]
            if sub_parts:
                sub = " · ".join(sub_parts)
            else:
                sub = (
                    format_sensor_value(v[1].value, v[0].unit)
                    if v is not None
                    else tr("mon.cpu_sensors")
                )
            return (" · ".join(parts) if parts else "—"), sub
        if domain == "gpu":
            t = self._first_live(metas, latest, "temp")
            p = self._first_live(metas, latest, "pwr")
            u = self._first_live_by_ids(metas, latest, ("SGPU1UTI", "SGPU2UTI"))
            c = self._first_live_by_ids(metas, latest, ("SGPU1CLK", "SGPU2CLK"))
            v = self._first_live(metas, latest, "volt")
            parts = [format_sensor_value(x[1].value, x[0].unit) for x in (t, p) if x is not None]
            sub_parts = [
                format_sensor_value(x[1].value, x[0].unit) for x in (u, c) if x is not None
            ]
            if len(sub_parts) == 1 and v is not None:
                sub_parts.append(format_sensor_value(v[1].value, v[0].unit))
            if sub_parts:
                sub = " · ".join(sub_parts)
            else:
                sub = (
                    format_sensor_value(v[1].value, v[0].unit)
                    if v is not None
                    else tr("mon.gpu_sensors")
                )
            return (" · ".join(parts) if parts else "—"), sub
        if domain == "memory":
            u = self._first_live_by_ids(metas, latest, ("SMEMUTI",))
            used = self._first_live_by_ids(metas, latest, ("SUSEDMEM",))
            vram = self._first_live_by_ids(
                metas, latest, ("SGPU1USEDDEMEM", "SGPU1USEDDYMEM", "SMEMCLK")
            )
            p_parts = [
                format_sensor_value(x[1].value, x[0].unit) for x in (u, used) if x is not None
            ]
            if p_parts:
                sub = (
                    f"{vram[0].display_name}: {format_sensor_value(vram[1].value, vram[0].unit)}"
                    if vram is not None
                    else tr("mon.system_ram")
                )
                return " · ".join(p_parts), sub
        live_pairs = [(m, latest[m.identity]) for m in metas if m.identity in latest]
        if not live_pairs:
            return "—", tr("mon.tracked", n=len(metas))
        p_parts = [format_sensor_value(r.value, m.unit) for m, r in live_pairs[:2]]
        sub = live_pairs[0][0].display_name
        return " · ".join(p_parts), sub

    # ---- Formula Bar & Dynamic Headline Strip ----

    def _update_formula_bar(
        self,
        catalog: dict[tuple[str, str], SensorMeta],
        latest: dict[tuple[str, str], SensorReading],
        settings: Settings,
        live_fresh: bool,
    ):
        parts: list[str] = []
        for sid in settings.energy_sensor_ids:
            meta = catalog.get(("pwr", sid))
            name = meta.display_name if meta else sid
            r = latest.get(("pwr", sid)) if live_fresh else None
            parts.append(f"{name} ({r.value:.1f} W)" if r is not None else name)
        if parts:
            expr = " + ".join(parts)
            if settings.overhead_watts > 0.0:
                expr += f" + {tr('mon.formula.overhead')} ({settings.overhead_watts:.1f} W)"
            tot = self.ctrl.live_power_watts if live_fresh else None
            suffix = f" = <b>{tot:.1f} W</b>" if tot is not None else ""
            self.formula_label.setText(tr("mon.formula.label", expr=expr, suffix=suffix))
        else:
            self.formula_label.setText(tr("mon.formula.empty"))

    def _refresh_headlines(
        self,
        catalog: dict[tuple[str, str], SensorMeta],
        grouped: dict[str, list[SensorMeta]],
        latest: dict[tuple[str, str], SensorReading],
        settings: Settings,
        today_total: DayTotal,
        live_fresh: bool,
        series_colors: dict[int, str],
    ):
        pal = self._palette
        # Build descriptor list: [(slot_key, title_str, value_str, is_warm, dot_color)]
        items: list[tuple[int, str, str, bool, str]] = []
        tot_w = self.ctrl.live_power_watts if live_fresh else None
        if self.active_domain == "overview":
            items.append(
                (
                    TOTAL_POWER_KEY,
                    tr("mon.total_power"),
                    f"{tot_w:.1f} W" if tot_w is not None else "— W",
                    False,
                    series_colors.get(TOTAL_POWER_KEY, pal.accent),
                )
            )
            for dom, fallback_col in (
                ("cpu", pal.warm),
                ("gpu", pal.sand),
            ):
                hit = self._first_live(grouped.get(dom, []), latest, "temp")
                if hit is not None:
                    m, r = hit
                    items.append(
                        (
                            m.sensor_key,
                            m.display_name,
                            format_sensor_value(r.value, m.unit),
                            r.value >= 80.0,
                            series_colors.get(m.sensor_key, fallback_col),
                        )
                    )
                elif grouped.get(dom):
                    m = grouped[dom][0]
                    items.append(
                        (
                            m.sensor_key,
                            m.display_name,
                            "—",
                            False,
                            series_colors.get(m.sensor_key, fallback_col),
                        )
                    )
            mem_metas = grouped.get("memory", [])
            ram_hit = self._first_live_by_ids(mem_metas, latest, ("SMEMUTI", "SUSEDMEM"))
            ram_meta = (
                ram_hit[0]
                if ram_hit is not None
                else self._first_meta_by_ids(mem_metas, ("SMEMUTI", "SUSEDMEM"))
            )
            if ram_meta is not None:
                ram_val = (
                    format_sensor_value(ram_hit[1].value, ram_hit[0].unit)
                    if ram_hit is not None
                    else "—"
                )
                items.append(
                    (
                        ram_meta.sensor_key,
                        ram_meta.display_name,
                        ram_val,
                        ram_hit is not None and ram_meta.unit == "%" and ram_hit[1].value >= 90.0,
                        series_colors.get(ram_meta.sensor_key, pal.olive),
                    )
                )
            else:
                st_hit = self._first_live(grouped.get("storage", []), latest, "temp")
                if st_hit is not None:
                    m, r = st_hit
                    items.append(
                        (
                            m.sensor_key,
                            m.display_name,
                            format_sensor_value(r.value, m.unit),
                            r.value >= 80.0,
                            series_colors.get(m.sensor_key, pal.text_3),
                        )
                    )
                elif grouped.get("storage"):
                    m = grouped["storage"][0]
                    items.append(
                        (
                            m.sensor_key,
                            m.display_name,
                            "—",
                            False,
                            series_colors.get(m.sensor_key, pal.text_3),
                        )
                    )
            batt_hit = self._first_live_by_ids(grouped.get("power", []), latest, ("SBATTLVL",))
            batt_meta = (
                batt_hit[0]
                if batt_hit is not None
                else self._first_meta_by_ids(grouped.get("power", []), ("SBATTLVL",))
            )
            if batt_meta is not None:
                items.append(
                    (
                        batt_meta.sensor_key,
                        batt_meta.display_name,
                        format_sensor_value(batt_hit[1].value, batt_hit[0].unit)
                        if batt_hit is not None
                        else "—",
                        False,
                        series_colors.get(batt_meta.sensor_key, pal.steel),
                    )
                )
            items.append(
                (
                    -2,
                    tr("mon.today_energy"),
                    f"{today_total.kwh:.2f} kWh" if self._today_points_cache else "—",
                    False,
                    pal.olive,
                )
            )
        elif self.active_domain == "power":
            items.append(
                (
                    TOTAL_POWER_KEY,
                    tr("mon.total_power"),
                    f"{tot_w:.1f} W" if tot_w is not None else "— W",
                    False,
                    series_colors.get(TOTAL_POWER_KEY, pal.accent),
                )
            )
            items.append(
                (
                    -2,
                    tr("mon.today_energy"),
                    f"{today_total.kwh:.2f} kWh" if self._today_points_cache else "—",
                    False,
                    pal.sand,
                )
            )
            items.append(
                (
                    -3,
                    tr("mon.today_cost"),
                    format_cost(today_total.kwh * settings.tariff)
                    if self._today_points_cache
                    else "¥ —",
                    False,
                    pal.olive,
                )
            )
            batt_lvl = self._first_live_by_ids(grouped.get("power", []), latest, ("SBATTLVL",))
            if batt_lvl is not None:
                m, r = batt_lvl
                items.append(
                    (
                        m.sensor_key,
                        m.display_name,
                        format_sensor_value(r.value, m.unit),
                        False,
                        series_colors.get(m.sensor_key, pal.accent),
                    )
                )
            vbatt = self._first_live(grouped.get("power", []), latest, "volt")
            if vbatt is not None:
                m, r = vbatt
                items.append(
                    (
                        m.sensor_key,
                        m.display_name,
                        format_sensor_value(r.value, m.unit),
                        False,
                        series_colors.get(m.sensor_key, pal.steel),
                    )
                )
        else:
            metas = grouped.get(self.active_domain, [])
            picked: list[SensorMeta] = []
            for cat in ("temp", "pwr", "volt", "fan", "duty", "sys"):
                match = next((m for m in metas if m.category == cat and m not in picked), None)
                if match is not None:
                    picked.append(match)
                if len(picked) >= 4:
                    break
            for m in metas:
                if len(picked) >= 4:
                    break
                if m not in picked:
                    picked.append(m)
            for m in picked[:4]:
                r = latest.get(m.identity)
                val_str = format_sensor_value(r.value, m.unit) if r is not None else "—"
                is_warm = r is not None and m.ui_group == "thermals" and r.value >= 80.0
                dcol = series_colors.get(m.sensor_key, _unit_colors(m.unit, pal)[0])
                items.append((m.sensor_key, m.display_name, val_str, is_warm, dcol))

        h_key = (
            self.active_domain,
            self._palette.name,
            tuple((slot_id, title) for slot_id, title, _, _, _ in items),
        )
        if h_key != self._headline_key:
            self._headline_key = h_key
            self._headline_slots = []
            while self.headline_layout.count():
                it = self.headline_layout.takeAt(0)
                if it.widget():
                    it.widget().hide()
                    it.widget().deleteLater()
            for idx, (slot_id, title, _, _, dcol) in enumerate(items):
                if idx > 0:
                    vline = QFrame()
                    vline.setObjectName("v-hair")
                    self.headline_layout.addWidget(vline)
                box = QWidget()
                box.setMinimumWidth(0)
                bl = QVBoxLayout(box)
                bl.setContentsMargins(0 if idx == 0 else 12, 0, 8, 0)
                bl.setSpacing(4)

                krow = QHBoxLayout()
                krow.setContentsMargins(0, 0, 0, 0)
                krow.setSpacing(6)
                dot = _ColorDot(dcol, diameter=7)
                krow.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)
                klbl = make_label(title, "tertiary")
                klbl.setMinimumWidth(0)
                klbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                krow.addWidget(klbl, 1)
                bl.addLayout(krow)

                val_lbl = make_label("—", "headline-num")
                val_lbl.setFont(display_font(26, QFont.Weight(350)))
                val_lbl.setMinimumWidth(0)
                val_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                bl.addWidget(val_lbl)
                self.headline_layout.addWidget(box, 1)
                self._headline_slots.append((slot_id, val_lbl, dot))

        warm_unit_c = QColor(pal.warm)
        warm_unit_hex = f"rgba({warm_unit_c.red()},{warm_unit_c.green()},{warm_unit_c.blue()},165)"
        for (_, val_lbl, dot), (_, _, val_str, is_warm, dcol) in zip(
            self._headline_slots, items, strict=False
        ):
            dot.set_color(dcol)
            role = "headline-warm" if is_warm else "headline-num"
            if val_lbl.objectName() != role:
                val_lbl.setObjectName(role)
                style = val_lbl.style()
                if style is not None:
                    style.unpolish(val_lbl)
                    style.polish(val_lbl)
            val_lbl.setText(
                format_metric_html(
                    val_str,
                    pal.text_3,
                    unit_px=16,
                    warm_color=warm_unit_hex if is_warm else None,
                )
            )

    # ---- Chart Controls (Single-row adaptive chips + "+ N more" menu / Subsystem Presets) ----

    def _overview_chip_roster(
        self,
        catalog: dict[tuple[str, str], SensorMeta],
        grouped: dict[str, list[SensorMeta]],
    ) -> list[tuple[int, str]]:
        roster: list[tuple[int, str]] = [(TOTAL_POWER_KEY, tr("mon.total_power"))]
        seen: set[int] = {TOTAL_POWER_KEY}
        by_key = {m.sensor_key: m for m in catalog.values() if not m.archived}
        for key in sorted(self._overview_keys):
            if key not in seen and key in by_key:
                roster.append((key, by_key[key].display_name))
                seen.add(key)
        by_upper = {m.sensor_id.upper(): m for m in by_key.values()}
        for sid in ("SCPUUTI", "SCPUCLK", "SGPU1UTI", "SGPU1CLK", "SMEMUTI", "SBATTLVL"):
            m = by_upper.get(sid)
            if m is not None and m.sensor_key not in seen and len(roster) < 9:
                roster.append((m.sensor_key, m.display_name))
                seen.add(m.sensor_key)
        for dom in DOMAIN_ORDER:
            if dom == "power":
                continue
            for m in grouped.get(dom, [])[:1]:
                if m.sensor_key not in seen and len(roster) < 9:
                    roster.append((m.sensor_key, m.display_name))
                    seen.add(m.sensor_key)
        for m in sorted(by_key.values(), key=lambda x: (0 if x.pinned else 1, x.sensor_key)):
            if m.pinned and m.sensor_key not in seen and len(roster) < 10:
                roster.append((m.sensor_key, m.display_name))
                seen.add(m.sensor_key)
        name_counts: dict[str, int] = {}
        for _, label in roster:
            name_counts[label] = name_counts.get(label, 0) + 1
        out: list[tuple[int, str]] = []
        for key, label in roster:
            if name_counts.get(label, 0) > 1 and key in by_key:
                unit = by_key[key].unit or by_key[key].category
                out.append((key, f"{label} ({unit})"))
            else:
                out.append((key, label))
        return out

    def _chip_dot_color(
        self,
        key: int,
        by_key: dict[int, SensorMeta],
        series_colors: dict[int, str],
    ) -> str:
        pal = self._palette
        if key in series_colors:
            return series_colors[key]
        if key == TOTAL_POWER_KEY:
            return pal.accent
        m = by_key.get(key)
        if m is None:
            return pal.text_3
        dom = classify_hardware_domain(m.category, m.sensor_id, m.ui_group, m.label)
        return _domain_spark_color(dom, pal)

    def _refresh_chart_controls(
        self,
        catalog: dict[tuple[str, str], SensorMeta],
        grouped: dict[str, list[SensorMeta]],
        settings: Settings,
        series_colors: dict[int, str],
    ):
        by_key = {m.sensor_key: m for m in catalog.values() if not m.archived}
        if self.active_domain == "overview":
            roster = self._overview_chip_roster(catalog, grouped)
            menu_sig = tuple(
                (m.sensor_key, m.display_name, m.pinned) for m in catalog.values() if not m.archived
            )
            chip_key = (
                "overview",
                self._palette.name,
                get_language(),
                tuple(roster),
                tuple(sorted(self._overview_keys)),
                menu_sig,
            )
            if chip_key == self._chip_key:
                return
            self._chip_key = chip_key

            chips: list[QWidget] = []
            for key, label in roster:
                checked = key in self._overview_keys
                btn = make_button(
                    label,
                    lambda checked_val=False, k=key: self._toggle_overview_key(k),
                    "sensor-chip",
                )
                btn.setCheckable(True)
                btn.setChecked(checked)
                col = self._chip_dot_color(key, by_key, series_colors)
                btn.setIcon(_color_dot_icon(col, size=9, alpha=255 if checked else 95))
                btn.setIconSize(QSize(9, 9))
                chips.append(btn)

            more_btn = QToolButton()
            more_btn.setObjectName("more-chip")
            more_btn.setText(tr("mon.more_chip"))
            more_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            more_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
            menu = QMenu(more_btn)

            tot_act = QAction(tr("mon.total_power"), menu)
            tot_act.setCheckable(True)
            tot_act.setChecked(TOTAL_POWER_KEY in self._overview_keys)
            tot_act.toggled.connect(
                lambda checked: self._set_overview_key(TOTAL_POWER_KEY, checked)
            )
            menu.addAction(tot_act)
            menu.addSeparator()

            for dom in DOMAIN_ORDER:
                dom_metas = grouped.get(dom, [])
                if not dom_metas:
                    continue
                sub_menu = menu.addMenu(domain_label(dom, DOMAIN_LABELS.get(dom, dom.title())))
                for m in dom_metas:
                    act = QAction(f"{m.display_name} ({m.unit or m.category})", sub_menu)
                    act.setCheckable(True)
                    act.setChecked(m.sensor_key in self._overview_keys)
                    act.toggled.connect(
                        lambda checked, k=m.sensor_key: self._set_overview_key(k, checked)
                    )
                    sub_menu.addAction(act)

            more_btn.setMenu(menu)
            self.more_sensors_btn = more_btn
            self.chip_bar.set_items(chips, more_btn=more_btn, more_always_visible=True)
            return

        if self.active_domain == "power":
            plot_set = self._ensure_domain_plot_set("power", catalog, settings)
            pwr_metas = [m for m in catalog.values() if not m.archived and m.category == "pwr"]
            pwr_metas.sort(
                key=lambda m: (
                    0 if m.sensor_id in settings.energy_sensor_ids else 1,
                    m.sensor_key,
                )
            )
            batt_priority = {"SBATTLVL": 0, "VBATT": 1, "SBATTWEARLVL": 2, "SBATTWEAR": 2}
            aux_power = sorted(
                (m for m in grouped.get("power", []) if m.category != "pwr"),
                key=lambda m: (batt_priority.get(m.sensor_id.upper(), 9), m.sensor_key),
            )
            roster = [(TOTAL_POWER_KEY, tr("mon.total_power"))] + [
                (m.sensor_key, m.display_name) for m in (pwr_metas[:6] + aux_power)
            ]
            chip_key = (
                "power",
                self._palette.name,
                get_language(),
                tuple(roster),
                tuple(sorted(plot_set)),
            )
            if chip_key == self._chip_key:
                return
            self._chip_key = chip_key

            chips = []
            for key, label in roster:
                checked = key in plot_set
                btn = make_button(
                    label,
                    lambda checked_val=False, k=key: self._toggle_domain_key("power", k),
                    "sensor-chip",
                )
                btn.setCheckable(True)
                btn.setChecked(checked)
                col = self._chip_dot_color(key, by_key, series_colors)
                btn.setIcon(_color_dot_icon(col, size=9, alpha=255 if checked else 95))
                btn.setIconSize(QSize(9, 9))
                chips.append(btn)

            more_btn = QToolButton()
            more_btn.setObjectName("more-chip")
            more_btn.setText(tr("mon.more_chip"))
            more_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            more_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
            menu = QMenu(more_btn)
            for key, label in roster:
                act = QAction(label, menu)
                act.setCheckable(True)
                act.setChecked(key in plot_set)
                act.toggled.connect(
                    lambda checked_val, k=key: self._set_domain_key("power", k, checked_val)
                )
                menu.addAction(act)
            more_btn.setMenu(menu)
            self.chip_bar.set_items(chips, more_btn=more_btn, more_always_visible=False)
            return

        dom = self.active_domain
        dom_metas = grouped.get(dom, [])
        has_cores = dom == "cpu" and any(is_cpu_core_sensor(m.sensor_id) for m in dom_metas)
        chip_key = ("subsystem", self._palette.name, get_language(), dom, has_cores)
        if chip_key == self._chip_key:
            return
        self._chip_key = chip_key
        preset_widgets: list[QWidget] = [
            make_label(tr("mon.presets.label"), "tertiary"),
            make_button(
                tr("mon.presets.defaults"), lambda: self._apply_domain_preset(dom, "defaults")
            ),
        ]
        if has_cores:
            preset_widgets.append(
                make_button(
                    tr("mon.presets.all_cores"),
                    lambda: self._apply_domain_preset(dom, "all-cores"),
                )
            )
        preset_widgets.append(
            make_button(tr("mon.presets.all"), lambda: self._apply_domain_preset(dom, "all"))
        )
        preset_widgets.append(
            make_button(tr("mon.presets.clear"), lambda: self._apply_domain_preset(dom, "clear"))
        )
        for w in preset_widgets[1:]:
            w.setFixedHeight(26)
        self.chip_bar.set_items(preset_widgets)

    def _toggle_overview_key(self, key: int):
        if key in self._overview_keys:
            self._overview_keys.discard(key)
        else:
            self._overview_keys.add(key)
        self._chip_key = None
        self._chart_key = None
        self._last_range_sig = None
        now = self.ctrl.clock()
        self.refresh_view(
            now, self.ctrl.store.load_settings(), self.ctrl.store.daily(now.date(), now.tzinfo)
        )

    def _set_overview_key(self, key: int, checked: bool):
        if checked:
            self._overview_keys.add(key)
        else:
            self._overview_keys.discard(key)
        self._chip_key = None
        self._chart_key = None
        self._last_range_sig = None
        now = self.ctrl.clock()
        self.refresh_view(
            now, self.ctrl.store.load_settings(), self.ctrl.store.daily(now.date(), now.tzinfo)
        )

    def _toggle_domain_key(self, domain: str, key: int):
        plot_set = self._domain_plots.setdefault(domain, set())
        if key in plot_set:
            plot_set.discard(key)
        else:
            plot_set.add(key)
        self._chip_key = None
        self._chart_key = None
        self._last_range_sig = None
        self._table_key = None
        now = self.ctrl.clock()
        self.refresh_view(
            now, self.ctrl.store.load_settings(), self.ctrl.store.daily(now.date(), now.tzinfo)
        )

    def _set_domain_key(self, domain: str, key: int, checked: bool):
        plot_set = self._domain_plots.setdefault(domain, set())
        if checked:
            plot_set.add(key)
        else:
            plot_set.discard(key)
        self._chip_key = None
        self._chart_key = None
        self._last_range_sig = None
        self._table_key = None
        now = self.ctrl.clock()
        self.refresh_view(
            now, self.ctrl.store.load_settings(), self.ctrl.store.daily(now.date(), now.tzinfo)
        )

    def _apply_domain_preset(self, domain: str, kind: str):
        catalog = self.ctrl.store.load_sensors()
        settings = self.ctrl.store.load_settings()
        grouped = self._group_by_domain(catalog)
        dom_metas = grouped.get(domain, [])
        if kind == "defaults":
            keys = default_domain_plot_keys(
                domain, list(catalog.values()), settings.energy_sensor_ids
            )
            self._domain_plots[domain] = set(keys)
        elif kind == "all-cores":
            core_keys = {
                m.sensor_key
                for m in dom_metas
                if is_cpu_core_sensor(m.sensor_id) or m.sensor_id.upper() == "TCPUPKG"
            }
            self._domain_plots[domain] = core_keys
        elif kind == "all":
            self._domain_plots[domain] = {m.sensor_key for m in dom_metas}
        else:
            self._domain_plots[domain] = set()
        self._chart_key = None
        self._last_range_sig = None
        self._table_key = None
        now = self.ctrl.clock()
        self.refresh_view(now, settings, self.ctrl.store.daily(now.date(), now.tzinfo))

    # ---- Synchronized Multi-Unit Chart Builder ----

    def _refresh_charts(
        self,
        now: datetime,
        settings: Settings,
        catalog: dict[tuple[str, str], SensorMeta],
        plotted_keys: list[int],
    ):
        start_ts, end_ts, res_kind = self._time_window(now)
        by_key = {m.sensor_key: m for m in catalog.values()}
        include_total = TOTAL_POWER_KEY in plotted_keys
        selected_metas = [by_key[k] for k in plotted_keys if k in by_key]

        if not include_total and not selected_metas:
            self.res_badge.setText(tr("mon.res.none"))
            self.envelope_btn.setEnabled(False)
            self.charts.set_tracks(
                [],
                start_ts,
                end_ts,
                empty_message=tr("mon.chart.empty_select"),
            )
            return

        if res_kind == "live":
            self._resolved_tier = "live"
            self._cached_is_15m = False
            self.envelope_btn.setEnabled(False)
            self.envelope_btn.setToolTip(tr("mon.envelope.tip_live"))
            self.res_badge.setText(tr("mon.res.live", sec=settings.poll_interval_seconds))
            live_gap = max(20.0, settings.poll_interval_seconds * 3.0)
            tracks = self._build_live_tracks(
                selected_metas, include_total, settings, start_ts, end_ts, live_gap
            )
            self.charts.set_track_height(
                172 if len(tracks) <= 1 else 110 if len(tracks) <= 2 else 96
            )
            self.charts.set_tracks(
                tracks,
                start_ts,
                end_ts,
                preserve_zoom=True,
                empty_message=tr("mon.chart.empty_live", sec=settings.poll_interval_seconds),
            )
            return

        self.envelope_btn.setEnabled(True)
        self.envelope_btn.setToolTip(tr("mon.envelope.tip_rollup"))
        target_day = self.custom_day if self.range_mode == "custom" else now.date()
        is_completed_past = self.range_mode == "custom" and self.custom_day < now.date()
        range_sig = (
            self.active_domain,
            self.range_mode,
            target_day,
            include_total,
            tuple((m.sensor_key, m.display_name) for m in selected_metas),
        )
        chart_key = (
            range_sig,
            self._palette.name,
            get_language(),
            None if is_completed_past else self.ctrl.store.revision,
        )
        if chart_key == self._chart_key:
            return
        preserve_zoom = range_sig == self._last_range_sig
        self._chart_key = chart_key
        self._last_range_sig = range_sig

        query_keys = [m.sensor_key for m in selected_metas]
        if self.active_domain not in ("overview", "power"):
            grouped = self._group_by_domain(catalog)
            for m in grouped.get(self.active_domain, []):
                if m.sensor_key not in query_keys:
                    query_keys.append(m.sensor_key)

        tier = "15m" if res_kind == "15m" else "1m"
        rollups: dict[int, list[RollupPoint]] = {}
        if query_keys:
            tier, rollups = self.ctrl.store.query_rollups(
                query_keys, start_ts, end_ts, prefer_15m=(res_kind == "15m")
            )
        total_pts: list[RollupPoint] = []
        if include_total:
            t_tier, total_pts = self.ctrl.store.query_total_power(start_ts, end_ts, preferred=tier)
            if not query_keys:
                tier = t_tier

        self._resolved_tier = tier
        self._cached_is_15m = tier == "15m"
        self.res_badge.setText(tr("mon.res.15m") if tier == "15m" else tr("mon.res.1m"))
        self._cached_rollup_stats = {}
        for k, rpts in rollups.items():
            if not rpts:
                continue
            total_n = sum(r.sample_count for r in rpts)
            w_avg = sum(r.avg_val * r.sample_count for r in rpts) / max(1, total_n)
            mn = min(r.min_val for r in rpts)
            mx = max(r.max_val for r in rpts)
            p95 = None if tier == "15m" else percentile_r7([r.avg_val for r in rpts], 0.95)
            self._cached_rollup_stats[k] = (mn, w_avg, p95, mx)

        gap_thr = 1800.0 if tier == "15m" else 180.0
        tracks = self._build_rollup_tracks(
            selected_metas, rollups, include_total, total_pts, gap_thr
        )
        self.charts.set_track_height(172 if len(tracks) <= 1 else 110 if len(tracks) <= 2 else 96)
        self.charts.set_tracks(
            tracks,
            start_ts,
            end_ts,
            preserve_zoom=preserve_zoom,
            empty_message=tr("mon.chart.empty_history"),
        )

    def _build_live_tracks(
        self,
        metas: list[SensorMeta],
        include_total: bool,
        settings: Settings,
        start_ts: float,
        end_ts: float,
        gap_thr: float,
    ) -> list[ChartTrack]:
        pal = self._palette
        unit_groups: dict[str, list[SensorMeta]] = {}
        if include_total:
            unit_groups.setdefault("W", [])
        for m in metas:
            unit_groups.setdefault(m.unit, []).append(m)

        tracks: list[ChartTrack] = []
        for unit, group_metas in unit_groups.items():
            palette = _unit_colors(unit, pal)
            series_list: list[ChartSeries] = []
            offset = 0
            if unit == "W" and include_total:
                energy_idents = [("pwr", sid) for sid in settings.energy_sensor_ids]
                raw_tot = self.ctrl.ring.query_total_power(
                    energy_idents, settings.overhead_watts, start_ts, end_ts
                )
                if raw_tot:
                    pts = [ChartPoint(ts, v, v, v) for ts, v in raw_tot]
                    series_list.append(
                        ChartSeries(
                            TOTAL_POWER_SENSOR_ID, tr("mon.total_power"), pal.accent, pts, gap_thr
                        )
                    )
                    offset = 1
            for i, m in enumerate(group_metas):
                raw = self.ctrl.ring.query_series(m.identity, start_ts, end_ts)
                if not raw:
                    continue
                pts = [ChartPoint(ts, v, v, v) for ts, v in raw]
                col = palette[(i + offset) % len(palette)]
                series_list.append(
                    ChartSeries(str(m.sensor_key), m.display_name, col, pts, gap_thr)
                )
            if series_list:
                tracks.append(ChartTrack(unit_title(unit), unit, series_list))
        return tracks

    def _build_rollup_tracks(
        self,
        metas: list[SensorMeta],
        rollups: dict[int, list[RollupPoint]],
        include_total: bool,
        total_pts: list[RollupPoint],
        gap_thr: float,
    ) -> list[ChartTrack]:
        pal = self._palette
        unit_groups: dict[str, list[SensorMeta]] = {}
        if include_total:
            unit_groups.setdefault("W", [])
        for m in metas:
            unit_groups.setdefault(m.unit, []).append(m)

        tracks: list[ChartTrack] = []
        for unit, group_metas in unit_groups.items():
            palette = _unit_colors(unit, pal)
            series_list: list[ChartSeries] = []
            offset = 0
            if unit == "W" and include_total and total_pts:
                cpts = [
                    ChartPoint(r.bucket_ts, r.avg_val, r.min_val, r.max_val, r.p95_val)
                    for r in total_pts
                ]
                series_list.append(
                    ChartSeries(
                        TOTAL_POWER_SENSOR_ID, tr("mon.total_power"), pal.accent, cpts, gap_thr
                    )
                )
                offset = 1
            for i, m in enumerate(group_metas):
                rpts = rollups.get(m.sensor_key, [])
                if not rpts:
                    continue
                cpts = [
                    ChartPoint(r.bucket_ts, r.avg_val, r.min_val, r.max_val, r.p95_val)
                    for r in rpts
                ]
                col = palette[(i + offset) % len(palette)]
                series_list.append(
                    ChartSeries(str(m.sensor_key), m.display_name, col, cpts, gap_thr)
                )
            if series_list:
                tracks.append(ChartTrack(unit_title(unit), unit, series_list))
        return tracks

    # ---- Lower Views ----

    def _refresh_overview_lower(
        self,
        now: datetime,
        settings: Settings,
        today_total: DayTotal,
        catalog: dict[tuple[str, str], SensorMeta],
        grouped: dict[str, list[SensorMeta]],
        latest: dict[tuple[str, str], SensorReading],
        live_fresh: bool,
        dial_key,
    ):
        pal = self._palette
        # Card 1: Compute & Storage
        compute_entries: list[tuple[str, str]] = []
        cpu_metas = grouped.get("cpu", [])
        cpu_t = self._first_live(cpu_metas, latest, "temp")
        cpu_p = self._first_live(cpu_metas, latest, "pwr")
        cpu_u = self._first_live_by_ids(cpu_metas, latest, ("SCPUUTI",))
        cpu_c = self._first_live_by_ids(cpu_metas, latest, ("SCPUCLK",))
        cpu_parts = [
            format_sensor_value(x[1].value, x[0].unit)
            for x in (
                (cpu_t, cpu_u, cpu_c)
                if (cpu_u is not None or cpu_c is not None)
                else (cpu_t, cpu_p)
            )
            if x is not None
        ]
        if cpu_parts:
            cpu_lbl = cpu_t[0].display_name if cpu_t is not None else "CPU"
            compute_entries.append((cpu_lbl, " · ".join(cpu_parts)))
        elif cpu_metas:
            compute_entries.append((cpu_metas[0].display_name, "—"))
        else:
            compute_entries.append(("CPU", tr("mon.not_exported")))

        gpu_metas = grouped.get("gpu", [])
        gpu_t = self._first_live(gpu_metas, latest, "temp")
        gpu_p = self._first_live(gpu_metas, latest, "pwr")
        gpu_u = self._first_live_by_ids(gpu_metas, latest, ("SGPU1UTI", "SGPU2UTI"))
        gpu_c = self._first_live_by_ids(gpu_metas, latest, ("SGPU1CLK", "SGPU2CLK"))
        gpu_seq = (
            (gpu_t, gpu_u, gpu_c)
            if (gpu_u is not None and gpu_c is not None)
            else (gpu_t, gpu_u, gpu_p)
            if gpu_u is not None
            else (gpu_t, gpu_c, gpu_p)
            if gpu_c is not None
            else (gpu_t, gpu_p)
        )
        gpu_parts = [format_sensor_value(x[1].value, x[0].unit) for x in gpu_seq if x is not None]
        if gpu_parts:
            gpu_lbl = gpu_t[0].display_name if gpu_t is not None else "GPU"
            compute_entries.append((gpu_lbl, " · ".join(gpu_parts)))
        elif gpu_metas:
            compute_entries.append((gpu_metas[0].display_name, "—"))
        else:
            compute_entries.append(("GPU", tr("mon.not_exported")))

        mem_metas = grouped.get("memory", [])
        mem_u = self._first_live_by_ids(mem_metas, latest, ("SMEMUTI",))
        mem_used = self._first_live_by_ids(mem_metas, latest, ("SUSEDMEM",))
        mem_parts = [
            format_sensor_value(x[1].value, x[0].unit) for x in (mem_u, mem_used) if x is not None
        ]
        if mem_parts:
            compute_entries.append((tr("mon.memory_row"), " · ".join(mem_parts)))

        st_metas = grouped.get("storage", [])
        st_t = self._first_live(st_metas, latest, "temp")
        if st_t is not None:
            compute_entries.append(
                (st_t[0].display_name, format_sensor_value(st_t[1].value, st_t[0].unit))
            )
        elif st_metas:
            compute_entries.append((st_metas[0].display_name, "—"))
        else:
            compute_entries.append((domain_label("storage", "Storage"), tr("mon.not_exported")))

        if len(compute_entries) < 4:
            extra = self._first_live(grouped.get("fans", []) + mem_metas, latest)
            if extra is not None:
                compute_entries.append(
                    (extra[0].display_name, format_sensor_value(extra[1].value, extra[0].unit))
                )
            else:
                vcpu = self._first_live(cpu_metas, latest, "volt")
                compute_entries.append(
                    (
                        vcpu[0].display_name if vcpu else tr("mon.voltages_row"),
                        format_sensor_value(vcpu[1].value, vcpu[0].unit) if vcpu else "—",
                    )
                )
        for (k_lbl, v_lbl), (k_txt, v_txt) in zip(
            self.ov_compute_rows, compute_entries[:4], strict=False
        ):
            k_lbl.setText(k_txt)
            v_lbl.setText(_format_compound_html(v_txt, pal.text_3, unit_px=11))

        # Card 2: Active Power Rails
        pwr_entries: list[tuple[str, str]] = []
        for sid in settings.energy_sensor_ids[:3]:
            meta = catalog.get(("pwr", sid))
            name = meta.display_name if meta else sid
            r = latest.get(("pwr", sid)) if live_fresh else None
            pwr_entries.append((name, f"{r.value:.1f} W" if r is not None else "—"))
        if settings.overhead_watts > 0.0:
            pwr_entries.append((tr("mon.system_overhead"), f"{settings.overhead_watts:.1f} W"))
        else:
            tot_w = self.ctrl.live_power_watts if live_fresh else None
            pwr_entries.append(
                (tr("mon.total_power"), f"{tot_w:.1f} W" if tot_w is not None else "—")
            )
        while len(pwr_entries) < 4:
            pwr_entries.append(("", ""))
        for idx, ((k_lbl, v_lbl), (k_txt, v_txt)) in enumerate(
            zip(self.ov_power_rows, pwr_entries[:4], strict=False)
        ):
            k_lbl.setText(k_txt)
            v_lbl.setText(_format_compound_html(v_txt, pal.text_3, unit_px=11))
            if idx > 0 and idx - 1 < len(self._ov_power_dividers):
                self._ov_power_dividers[idx - 1].setVisible(bool(k_txt))

        # Card 3: Today's Energy + 92 px PowerSundial
        ov_key = (
            dial_key,
            pal.name,
            get_language(),
            self.ctrl.energy_error if self.ctrl.connected else "",
        )
        if ov_key != self._ov_dial_key:
            self._ov_dial_key = ov_key
            has_pts = bool(self._today_points_cache)
            self.overview_sundial.energy_label.setText(f"{today_total.kwh:.2f}" if has_pts else "—")
            self.overview_sundial.set_data(
                now.date(), self._today_points_cache, now, zone=now.tzinfo
            )
            self.ov_cost_label.setText(
                format_cost(today_total.kwh * settings.tariff) if has_pts else "¥ —"
            )
            self.ov_tariff_label.setText(format_tariff(settings.tariff))
            if today_total.recorded_seconds > 0:
                avg_w = today_total.kwh * 3_600_000.0 / today_total.recorded_seconds
                self.ov_recorded_label.setText(
                    tr(
                        "mon.rec_avg",
                        dur=format_duration(today_total.recorded_seconds),
                        watts=avg_w,
                    )
                )
            elif self.ctrl.energy_error and self.ctrl.connected:
                self.ov_recorded_label.setText(self.ctrl.energy_error)
            else:
                self.ov_recorded_label.setText(tr("mon.no_recorded_today"))

    def _refresh_subsystem_table(
        self,
        now: datetime,
        settings: Settings,
        metas: list[SensorMeta],
        latest: dict[tuple[str, str], SensorReading],
        live_fresh: bool,
    ):
        pal = self._palette
        dom = self.active_domain
        self.sub_table_title.setText(
            tr(
                "mon.sub.all_domain_sensors",
                label=domain_label(dom, DOMAIN_LABELS.get(dom, dom.title())),
            )
        )
        plot_set = self._domain_plots.setdefault(dom, set())

        color_by_key: dict[int, str] = {}
        unit_counts: dict[str, int] = {}
        for m in metas:
            if m.sensor_key in plot_set:
                idx = unit_counts.get(m.unit, 0)
                unit_counts[m.unit] = idx + 1
                unit_pal = _unit_colors(m.unit, pal)
                color_by_key[m.sensor_key] = unit_pal[idx % len(unit_pal)]

        struct_key = (
            dom,
            pal.name,
            get_language(),
            tuple(
                (
                    m.sensor_key,
                    m.display_name,
                    m.pinned,
                    m.sensor_key in plot_set,
                    m.sensor_id in settings.energy_sensor_ids,
                )
                for m in metas
            ),
        )
        if struct_key != self._table_key:
            self._table_key = struct_key
            self._table_metas = list(metas)
            self.sensor_table.blockSignals(True)
            self.sensor_table.setRowCount(len(metas))
            for i, m in enumerate(metas):
                checked = m.sensor_key in plot_set
                plot_item = QTableWidgetItem()
                plot_item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
                plot_item.setCheckState(
                    Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
                )
                plot_item.setIcon(_color_dot_icon(color_by_key.get(m.sensor_key, pal.line_2)))
                self.sensor_table.setItem(i, 0, plot_item)

                pin_btn = QPushButton("★" if m.pinned else "☆")
                pin_btn.setObjectName("pin-btn")
                pin_btn.setCheckable(True)
                pin_btn.setChecked(m.pinned)
                pin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                pin_btn.setToolTip(tr("mon.sub.pin_tip"))
                pin_btn.clicked.connect(
                    lambda checked_val=False, meta=m: self._toggle_pin_instant(meta)
                )
                self.sensor_table.setCellWidget(i, 1, pin_btn)

                name_txt = m.display_name
                if m.category == "pwr" and m.sensor_id in settings.energy_sensor_ids:
                    name_txt = f"{name_txt}  {tr('mon.sub.energy_tag')}"
                name_item = QTableWidgetItem(name_txt)
                name_item.setToolTip(f"{m.display_name} ({m.category}:{m.sensor_id})")
                self.sensor_table.setItem(i, 2, name_item)

                self.sensor_table.setItem(i, 3, QTableWidgetItem(f"{m.category} · {m.sensor_id}"))

                for col_idx in (4, 5, 6, 7, 8):
                    cell = QTableWidgetItem("—")
                    cell.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                    self.sensor_table.setItem(i, col_idx, cell)
            self.sensor_table.blockSignals(False)

        # In-place live & stats column updates (zero row rebuild on 2 s ticks).
        start_ts, end_ts, res_kind = self._time_window(now)
        self.sensor_table.blockSignals(True)
        for i, m in enumerate(self._table_metas):
            r = latest.get(m.identity) if live_fresh else None
            live_txt = format_sensor_value(r.value, m.unit) if r is not None else "—"
            self.sensor_table.item(i, 4).setText(live_txt)

            if res_kind == "live":
                st = self.ctrl.ring.summary(m.identity, start_ts, end_ts)
                if st is not None:
                    mn_s = format_sensor_value(st.min_val, m.unit)
                    avg_s = format_sensor_value(st.avg_val, m.unit)
                    p95_s = (
                        format_sensor_value(st.p95_val, m.unit) if st.p95_val is not None else "—"
                    )
                    mx_s = format_sensor_value(st.max_val, m.unit)
                else:
                    mn_s = avg_s = p95_s = mx_s = "—"
            else:
                cached = self._cached_rollup_stats.get(m.sensor_key)
                if cached is not None:
                    mn, avg, p95, mx = cached
                    mn_s = format_sensor_value(mn, m.unit)
                    avg_s = format_sensor_value(avg, m.unit)
                    p95_s = (
                        "— (15m)"
                        if (self._cached_is_15m or p95 is None)
                        else format_sensor_value(p95, m.unit)
                    )
                    mx_s = format_sensor_value(mx, m.unit)
                else:
                    mn_s = avg_s = p95_s = mx_s = "—"

            for col_idx, txt in ((5, mn_s), (6, avg_s), (7, p95_s), (8, mx_s)):
                item = self.sensor_table.item(i, col_idx)
                if item.text() != txt:
                    item.setText(txt)
        self.sensor_table.blockSignals(False)

    def _on_sensor_table_item_changed(self, item: QTableWidgetItem):
        if item.column() != 0:
            return
        row = item.row()
        if not (0 <= row < len(self._table_metas)):
            return
        meta = self._table_metas[row]
        plot_set = self._domain_plots.setdefault(self.active_domain, set())
        if item.checkState() == Qt.CheckState.Checked:
            plot_set.add(meta.sensor_key)
        else:
            plot_set.discard(meta.sensor_key)
        self._table_key = None
        self._chart_key = None
        self._last_range_sig = None
        now = self.ctrl.clock()
        self.refresh_view(
            now, self.ctrl.store.load_settings(), self.ctrl.store.daily(now.date(), now.tzinfo)
        )

    def _toggle_pin_instant(self, meta: SensorMeta):
        new_pin = not meta.pinned
        self.ctrl.store.update_sensor_preferences(
            [(meta.sensor_key, meta.enabled, new_pin, meta.alias)]
        )
        self._table_key = None
        self._chip_key = None
        self.sensor_pin_changed.emit()

    def _refresh_power_lower(
        self,
        now: datetime,
        settings: Settings,
        today_total: DayTotal,
        dial_key,
    ):
        pal = self._palette
        today = now.date()
        zone = now.tzinfo
        self.power_date_lbl.setText(
            f"{now.month}月{now.day}日" if get_language() == "zh_CN" else now.strftime("%b %d · %a")
        )
        self.ledger_tariff_lbl.setText(
            tr("mon.power.tariff_prefix", tariff=format_tariff(settings.tariff))
        )
        if self.ctrl.energy_error and self.ctrl.connected:
            self.energy_notice.setText(self.ctrl.energy_error)
            self.energy_notice.show()
        else:
            self.energy_notice.hide()

        pwr_key = (dial_key, pal.name)
        if pwr_key != self._pwr_dial_key:
            self._pwr_dial_key = pwr_key
            has_pts = bool(self._today_points_cache)
            self.power_sundial.energy_label.setText(f"{today_total.kwh:.2f}" if has_pts else "—")
            self.power_sundial.set_data(today, self._today_points_cache, now, zone=zone)
            self.pwr_stat_recorded.setText(
                format_duration(today_total.recorded_seconds)
                if today_total.recorded_seconds > 0
                else "—"
            )
            if today_total.recorded_seconds > 0:
                avg_w = today_total.kwh * 3_600_000.0 / today_total.recorded_seconds
                self.pwr_stat_avg.setText(
                    format_metric_html(f"{avg_w:.1f} W", pal.text_3, unit_px=11)
                )
            else:
                self.pwr_stat_avg.setText("—")
            if self._today_points_cache:
                peak_ts, peak_w = max(self._today_points_cache, key=lambda x: x[1])
                peak_dt = (
                    datetime.fromtimestamp(peak_ts, zone)
                    if zone
                    else datetime.fromtimestamp(peak_ts)
                )
                self.pwr_stat_peak.setText(
                    _format_compound_html(f"{peak_w:.1f} W · {peak_dt:%H:%M}", pal.text_3)
                )
                self.pwr_stat_cost.setText(format_cost(today_total.kwh * settings.tariff))
            else:
                self.pwr_stat_peak.setText("—")
                self.pwr_stat_cost.setText("¥ —")

        ledger_key = (
            today,
            day_bounds(today, zone),
            self.ctrl.store.revision,
            settings.tariff,
            self.bar_period,
        )
        if ledger_key == self._ledger_key:
            return
        self._ledger_key = ledger_key

        days30_asc = self.ctrl.store.days(today, 30, zone)
        self.daily_bars.set_data(days30_asc[-self.bar_period :], today, tariff=settings.tariff)
        peaks = self.ctrl.store.day_peak_temps([d.day for d in days30_asc], zone=zone)
        days30 = list(reversed(days30_asc))
        self.ledger_table.setRowCount(len(days30))
        for i, d in enumerate(days30):
            active = d.recorded_seconds > 0
            peak_c = peaks.get(d.day)
            row_vals = [
                d.day.isoformat(),
                f"{d.kwh:.3f}" if active else "—",
                format_cost(d.kwh * settings.tariff) if active else "—",
                format_duration(d.recorded_seconds) if active else "—",
                f"{d.peak_watts:.1f} W" if active else "—",
                f"{peak_c:.0f} °C" if peak_c is not None else "—",
            ]
            for j, text in enumerate(row_vals):
                self.ledger_table.setItem(i, j, QTableWidgetItem(text))
