from __future__ import annotations

import html
import re

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from nonius.aida64 import UI_GROUP_LABELS
from nonius.i18n import get_language, tr, ui_group_label
from nonius.widgets.icons import (
    LIGHT_PALETTE,
    ThemePalette,
    display_font,
    font,
    mono_family,
)

_NUM_UNIT_RE = re.compile(r"^([+-]?\d[\d,]*(?:\.\d+)?)\s*(.+)$")


def build_stylesheet(p: ThemePalette, *, language: str | None = None) -> str:
    """Build complete QSS stylesheet for A6 Inkhead (light) or A5 Night Fog (dark)."""
    lang = language if language is not None else get_language()
    is_zh = lang == "zh_CN"

    ctl_bg = p.alt if p.is_dark else p.card_hi
    seg_active_bg = p.line_2 if p.is_dark else p.card_hi
    input_bg = p.sunken if p.is_dark else p.card_hi
    chip_active_bg = p.alt if p.is_dark else p.card_hi
    menu_hover = p.alt if p.is_dark else p.sunken

    cjk_stack = (
        '"LXGW Neo XiHei", "MiSans", "HarmonyOS Sans SC", "HYQiHei", '
        '"Noto Sans SC", "Microsoft YaHei UI", "DengXian"'
    )
    ui_fonts = (
        f'"Segoe UI Variable Text", "Segoe UI", {cjk_stack}, "Inter", "DejaVu Sans", sans-serif'
    )
    display_fonts = f'"Segoe UI Variable Display", "Segoe UI", {cjk_stack}, sans-serif'

    # In Simplified Chinese, step weights down one notch (600->500, 500->400) and apply ~95%
    # UI text scale while preserving full-size Segoe UI Variable telemetry numerals.
    w_head = 500 if is_zh else 600
    w_med = 400 if is_zh else 500
    sz_base = 12 if is_zh else 13
    sz_title = 20 if is_zh else 21
    sz_sec = 14 if is_zh else 15
    sz_sub = 11 if is_zh else 12
    sz_tiny = 11

    return f"""
QWidget {{
  color: {p.text};
  font-family: {ui_fonts};
  font-size: {sz_base}px;
}}
QMainWindow, QWidget#surface {{ background: {p.bg}; }}
QWidget#wb-header {{
  background: {p.hd_bg};
  border-bottom: 1px solid {p.hd_line};
}}
QWidget#footer-bar {{
  background: {p.bg};
  border-top: 1px solid {p.hair};
}}
QLabel {{ background: transparent; border: none; }}
QLabel#brand-title {{
  font-family: "Segoe UI Variable Display", "Segoe UI", sans-serif;
  font-size: 17px;
  font-weight: 600;
  color: {p.hd_text};
}}
QLabel#hd-status {{ color: {p.hd_text_2}; font-size: {sz_sub}px; font-weight: {w_med}; }}
QLabel#hd-db {{ color: {p.hd_dim}; font-size: {sz_sub}px; }}
QLabel#page-title {{
  font-family: {display_fonts};
  font-size: {sz_title}px;
  font-weight: {w_head};
  color: {p.text};
}}
QLabel#eyebrow {{
  font-size: {sz_tiny}px;
  font-weight: {w_head};
  color: {p.text_3};
}}
QLabel#count-pill {{
  background: {p.sunken};
  color: {p.text_3};
  font-size: {sz_tiny}px;
  font-weight: {w_med};
  padding: 1px 7px;
  border-radius: 7px;
}}
QLabel#section {{
  font-family: {display_fonts};
  font-size: {sz_sec}px;
  font-weight: {w_head};
  color: {p.text};
}}
QLabel#muted {{ color: {p.text_2}; font-size: {sz_sub}px; }}
QLabel#tertiary {{ color: {p.text_3}; font-size: {sz_tiny}px; }}
QLabel#badge {{
  background: {p.accent_soft_rgba};
  color: {p.accent};
  font-size: {sz_tiny}px;
  font-weight: {w_med};
  padding: 2px 9px;
  border-radius: 8px;
}}
QLabel#headline-num {{
  font-family: "Segoe UI Variable Display", "Segoe UI Light", "Segoe UI", sans-serif;
  font-size: 26px;
  font-weight: 300;
  color: {p.text};
}}
QLabel#headline-warm {{
  font-family: "Segoe UI Variable Display", "Segoe UI Light", "Segoe UI", sans-serif;
  font-size: 26px;
  font-weight: 300;
  color: {p.warm};
}}
QLabel#cost-num {{
  font-family: "Segoe UI Variable Display", "Segoe UI Light", "Segoe UI", sans-serif;
  font-size: 26px;
  font-weight: 300;
  color: {p.text};
}}
QLabel#kv-val {{
  font-family: {display_fonts};
  font-size: 13px;
  font-weight: 500;
  color: {p.text};
}}
QLabel#field-label {{ color: {p.text_3}; font-size: {sz_tiny}px; }}
QLabel#setting-name {{ color: {p.text}; font-size: {sz_base}px; font-weight: {w_med}; }}
QLabel#setting-desc {{ color: {p.text_3}; font-size: {sz_tiny}px; }}
QLabel#formula-eq {{
  font-family: "Segoe UI Variable Display", "Segoe UI", sans-serif;
  font-size: 16px;
  font-weight: 500;
  color: {p.text};
}}
QLabel#warn-text {{ color: {p.warn_text}; font-size: {sz_sub}px; font-weight: {w_head}; }}

QFrame#card {{
  background: {p.card};
  border: 1px solid {p.line};
  border-radius: 14px;
}}
QFrame#formula-bar {{
  background: {p.card};
  border: 1px solid {p.line};
  border-radius: 14px;
}}
QFrame#formula-warn {{
  background: {p.warn_bg};
  border: 1px solid {p.warn_border};
  border-radius: 14px;
}}
QFrame#divider {{
  background: {p.hair};
  border: none;
  max-height: 1px;
  min-height: 1px;
}}
QFrame#v-hair {{
  background: {p.hair};
  border: none;
  max-width: 1px;
  min-width: 1px;
}}
QFrame#notice {{
  background: {p.warn_bg};
  border: 1px solid {p.warn_border};
  border-radius: 11px;
}}
QFrame#onboard-strip {{
  background: {p.warn_bg};
  border: 1px solid {p.warn_border};
  border-radius: 12px;
}}
QFrame#onboard-step {{
  background: {p.onboard_step_bg};
  border-radius: 8px;
}}
QFrame#wb-tabs-wrap {{
  background: {p.hd_sunken};
  border: none;
  border-radius: 10px;
}}
QFrame#segment-group {{
  background: {p.sunken};
  border: none;
  border-radius: 9px;
}}
QFrame#status-pill {{
  background: {p.hd_sunken};
  border: none;
  border-radius: 14px;
}}
QFrame#stepper-group {{
  background: {ctl_bg};
  border: 1px solid {p.line};
  border-radius: 9px;
}}
QFrame#btngroup {{
  background: transparent;
  border: none;
}}

QPushButton {{
  background: {ctl_bg};
  border: 1px solid {p.line};
  border-radius: 9px;
  padding: 5px 13px;
  min-height: 20px;
  color: {p.text};
  font-size: {sz_sub}px;
  font-weight: {w_med};
}}
QPushButton:hover {{ background: {p.alt}; border-color: {p.line_2}; }}
QPushButton:pressed {{ background: {p.sunken}; }}
QPushButton:disabled {{ color: {p.text_3}; }}
QPushButton#btn-left {{
  border-top-right-radius: 0px;
  border-bottom-right-radius: 0px;
}}
QPushButton#btn-right {{
  border-top-left-radius: 0px;
  border-bottom-left-radius: 0px;
  border-left: none;
}}
QPushButton#primary {{
  background: {p.accent};
  color: {p.accent_ink};
  border-color: {p.accent};
  font-weight: {w_head};
}}
QPushButton#primary:hover {{ background: {p.accent_hover}; border-color: {p.accent_hover}; }}
QPushButton#link {{
  color: {p.accent};
  background: transparent;
  border: none;
  padding: 2px 4px;
  font-size: {sz_sub}px;
  font-weight: {w_head};
}}
QPushButton#link:hover {{ color: {p.accent_hover}; text-decoration: underline; }}
QPushButton#notice-dismiss {{
  color: {p.warn_text};
  background: transparent;
  border: none;
  padding: 2px 6px;
  font-size: {sz_sub}px;
  font-weight: {w_med};
}}
QPushButton#notice-dismiss:hover {{ text-decoration: underline; }}
QPushButton#wb-tab {{
  text-align: center;
  background: transparent;
  border: none;
  border-radius: 8px;
  padding: 4px 16px;
  min-height: 18px;
  min-width: 56px;
  font-size: {sz_sub}px;
  font-weight: {w_med};
  color: {p.hd_text_2};
}}
QPushButton#wb-tab:hover {{ color: {p.hd_text}; }}
QPushButton#wb-tab:checked {{
  background: {p.hd_on};
  color: {p.hd_on_text};
  font-weight: {w_med};
}}
QPushButton#theme-toggle {{
  background: {p.hd_sunken};
  border: none;
  border-radius: 14px;
  padding: 0 12px 0 10px;
  min-height: 28px;
  font-size: {sz_sub}px;
  font-weight: {w_med};
  color: {p.hd_text_2};
}}
QPushButton#theme-toggle:hover {{
  background: {p.hd_on};
  color: {p.hd_text};
}}
QPushButton#segment {{
  background: transparent;
  border: none;
  border-radius: 7px;
  padding: 4px 12px;
  min-height: 18px;
  font-size: {sz_sub}px;
  font-weight: {w_med};
  color: {p.text_2};
}}
QPushButton#segment:hover {{ color: {p.text}; }}
QPushButton#segment:checked {{
  background: {seg_active_bg};
  color: {p.text};
  font-weight: {w_med};
}}
QPushButton#nav-card {{
  background: {p.card};
  border: 1px solid transparent;
  border-radius: 12px;
  padding: 0;
  text-align: left;
}}
QPushButton#nav-card:hover {{
  border-color: {p.line};
}}
QPushButton#nav-card:checked {{
  background: {p.accent};
  border: 1px solid {p.accent};
}}
QPushButton#sensor-chip {{
  background: transparent;
  border: 1px solid transparent;
  border-radius: 13px;
  padding: 3px 11px;
  min-height: 20px;
  font-size: 12px;
  font-weight: 500;
  color: {p.text_2};
}}
QPushButton#sensor-chip:hover {{
  background: {p.alt};
  color: {p.text};
}}
QPushButton#sensor-chip:checked {{
  background: {chip_active_bg};
  border: 1px solid {p.line};
  color: {p.text};
  font-weight: 500;
}}
QToolButton#more-chip {{
  background: transparent;
  border: 1px dashed {p.line_2};
  border-radius: 13px;
  padding: 3px 10px;
  min-height: 20px;
  font-size: 12px;
  font-weight: 500;
  color: {p.accent};
}}
QToolButton#more-chip:hover {{
  background: {p.alt};
  border-color: {p.accent};
}}
QToolButton#more-chip::menu-indicator {{
  image: none;
  width: 0;
}}
QPushButton#stepper-left, QPushButton#stepper-right {{
  background: transparent;
  border: none;
  border-radius: 0px;
  padding: 0 9px;
  min-height: 28px;
  font-size: 10px;
  color: {p.text_2};
}}
QPushButton#stepper-left {{
  border-right: 1px solid {p.line};
  border-top-left-radius: 8px;
  border-bottom-left-radius: 8px;
}}
QPushButton#stepper-right {{
  border-left: 1px solid {p.line};
  border-top-right-radius: 8px;
  border-bottom-right-radius: 8px;
}}
QPushButton#stepper-left:hover, QPushButton#stepper-right:hover {{
  background: {p.alt};
  color: {p.text};
}}
QPushButton#stepper-left:disabled, QPushButton#stepper-right:disabled {{ color: {p.line_2}; }}
QPushButton#pin-btn {{
  background: transparent;
  border: none;
  padding: 0;
  min-height: 18px;
  font-size: 14px;
  color: {p.line_2};
}}
QPushButton#pin-btn:hover {{ color: {p.sand}; }}
QPushButton#pin-btn:checked {{ color: {p.sand}; }}

QTableWidget {{
  background: {p.card};
  alternate-background-color: {p.card};
  border: none;
  gridline-color: {p.hair};
  selection-background-color: {p.alt};
  selection-color: {p.text};
  outline: none;
}}
QTableWidget::item {{ padding: 6px 10px; border: none; }}
QTableWidget::item:hover {{ background: {p.alt}; }}
QHeaderView::section {{
  background: {p.card};
  color: {p.text_3};
  font-size: 11px;
  font-weight: 500;
  border: none;
  border-bottom: 1px solid {p.line};
  padding: 7px 10px;
}}

QLineEdit, QComboBox, QDoubleSpinBox {{
  background: {input_bg};
  border: 1px solid {p.line};
  border-radius: 9px;
  padding: 4px 10px;
  min-height: 22px;
  color: {p.text};
}}
QLineEdit:focus, QComboBox:focus, QDoubleSpinBox:focus {{
  border: 1.5px solid {p.accent};
}}
QDateEdit#stepper-date {{
  background: transparent;
  border: none;
  border-radius: 0px;
  padding: 3px 24px 3px 10px;
  min-height: 24px;
  font-size: 12px;
  font-weight: 500;
  color: {p.text};
}}
QComboBox::drop-down {{
  subcontrol-origin: padding;
  subcontrol-position: center right;
  width: 24px;
  border: none;
  background: transparent;
}}
QComboBox QAbstractItemView {{
  background: {p.card};
  color: {p.text};
  border: 1px solid {p.line};
  border-radius: 9px;
  padding: 4px;
  selection-background-color: {menu_hover};
  selection-color: {p.text};
  outline: none;
}}
QDoubleSpinBox#field-spin {{
  font-family: "Segoe UI Variable Display", "Segoe UI", sans-serif;
  font-size: 14px;
  font-weight: 400;
  background: {input_bg};
  border: 1px solid {p.line};
  border-radius: 9px;
  padding: 3px 26px 3px 10px;
  min-height: 24px;
}}
QDoubleSpinBox#field-spin:hover {{ border-color: {p.line_2}; }}
QDoubleSpinBox#field-spin:focus {{ border: 1.5px solid {p.accent}; }}
QDoubleSpinBox#field-spin::up-button, QDoubleSpinBox#field-spin::down-button {{
  subcontrol-origin: border;
  width: 24px;
  border: none;
  background: transparent;
}}
QDoubleSpinBox#field-spin::up-button:hover, QDoubleSpinBox#field-spin::down-button:hover {{
  background: {p.alt};
}}
QDateEdit::drop-down {{
  subcontrol-origin: padding;
  subcontrol-position: center right;
  width: 22px;
  border: none;
  background: transparent;
}}

QCheckBox {{ spacing: 8px; padding: 4px 0; color: {p.text}; }}
QCheckBox::indicator {{ width: 15px; height: 15px; }}

QScrollArea {{ border: none; background: transparent; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 6px; margin: 4px 0; }}
QScrollBar::handle:vertical {{
  background: {p.scroll_handle};
  border-radius: 3px;
  min-height: 24px;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}

QToolTip {{
  color: {p.tip_fg};
  background: {p.tip_bg};
  border: none;
  border-radius: 8px;
  padding: 6px 10px;
}}
QMenu {{
  background: {p.card};
  color: {p.text};
  border: 1px solid {p.line};
  padding: 5px;
  border-radius: 10px;
}}
QMenu::item {{ padding: 6px 20px; border-radius: 7px; color: {p.text}; }}
QMenu::item:selected {{ background: {menu_hover}; }}
QMenu::separator {{ height: 1px; background: {p.hair}; margin: 4px 8px; }}
"""


STYLE = build_stylesheet(LIGHT_PALETTE)


def repolish_widget_tree(root: QWidget, stylesheet: str):
    """Force Qt 6 to rebuild QSS, QFontEngine, and rich-text caches after a DPI/screen change."""
    # QWidget.setStyleSheet ignores identical strings, so clear first to force repolish.
    root.setStyleSheet("")
    root.setStyleSheet(stylesheet)
    for child in root.findChildren(QWidget):
        local_qss = child.styleSheet()
        if local_qss:
            child.setStyleSheet("")
            child.setStyleSheet(local_qss)
        if child.testAttribute(Qt.WidgetAttribute.WA_SetFont):
            child.setFont(QFont(child.font()))
        if (
            isinstance(child, QLabel)
            and child.textFormat() != Qt.TextFormat.PlainText
            and "<" in child.text()
        ):
            rich_text = child.text()
            child.setText("")
            child.setText(rich_text)
        child.updateGeometry()
    root.updateGeometry()


def format_sensor_value(value: float, unit: str) -> str:
    if unit == "V":
        return f"{value:.3f} V"
    if unit == "MB" and value >= 1024.0:
        return f"{value / 1024.0:.1f} GB"
    if unit in ("RPM", "MHz", "FPS", "MB", "Hz", "Mbps"):
        return f"{round(value):,} {unit}".strip()
    if unit == "%":
        return f"{round(value)} %"
    if unit == "°C":
        return f"{value:.0f} °C" if abs(value - round(value)) < 0.05 else f"{value:.1f} °C"
    if unit:
        return f"{value:.1f} {unit}"
    return f"{value:.1f}"


def format_metric_html(
    value_text: str,
    unit_color: str,
    *,
    unit_px: int = 16,
    warm_color: str | None = None,
) -> str:
    """Split '81.3 °C' into primary numeral + muted scaled unit span; leave '—' untouched."""
    if not value_text or value_text.startswith("—") or value_text.startswith("¥"):
        return value_text
    m = _NUM_UNIT_RE.match(value_text.strip())
    if not m:
        return html.escape(value_text)
    num, unit = m.group(1), m.group(2)
    u_col = warm_color if warm_color else unit_color
    return (
        f"{html.escape(num)}"
        f'<span style="font-size:{unit_px}px;font-weight:400;color:{u_col};">'
        f"&nbsp;{html.escape(unit)}</span>"
    )


def format_duration(seconds: float) -> str:
    minutes = int(max(0.0, seconds) // 60)
    return f"{minutes // 60}h {minutes % 60:02}m"


def format_bytes(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    if size >= 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size} B"


def format_cost(cost: float) -> str:
    return f"¥ {cost:.2f}"


def format_tariff(tariff: float) -> str:
    raw = f"{tariff:.4f}".rstrip("0")
    whole, _, frac = raw.partition(".")
    if len(frac) < 2:
        frac = frac.ljust(2, "0")
    return f"{whole}.{frac} RMB / kWh"


def make_label(text: str = "", role: str = "", *, wrap: bool = False) -> QLabel:
    w = QLabel(text)
    if role:
        w.setObjectName(role)
    w.setWordWrap(wrap)
    return w


def make_button(text: str, callback, role: str = "") -> QPushButton:
    w = QPushButton(text)
    if role:
        w.setObjectName(role)
    w.setCursor(Qt.CursorShape.PointingHandCursor)
    w.clicked.connect(callback)
    return w


def make_card(
    *,
    role: str = "card",
    margins: tuple[int, int, int, int] = (18, 15, 18, 15),
    spacing: int = 10,
) -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame()
    frame.setObjectName(role)
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return frame, layout


def make_segment_group(
    items: list[tuple[str, object]],
    *,
    checked_index: int = 0,
) -> tuple[QFrame, list[QPushButton]]:
    frame = QFrame()
    frame.setObjectName("segment-group")
    frame.setFixedHeight(32)
    layout = QHBoxLayout(frame)
    layout.setContentsMargins(3, 3, 3, 3)
    layout.setSpacing(2)
    buttons: list[QPushButton] = []
    for i, (text, cb) in enumerate(items):
        btn = make_button(text, cb, "segment")
        btn.setCheckable(True)
        btn.setChecked(i == checked_index)
        layout.addWidget(btn)
        buttons.append(btn)
    return frame, buttons


def make_table(headers: list[str]) -> QTableWidget:
    w = QTableWidget(0, len(headers))
    w.setHorizontalHeaderLabels(headers)
    w.verticalHeader().hide()
    w.verticalHeader().setDefaultSectionSize(38)
    w.setShowGrid(False)
    w.setAlternatingRowColors(False)
    w.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    w.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    w.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    w.horizontalHeader().setMinimumSectionSize(36)
    w.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    w.horizontalHeader().setDefaultAlignment(
        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
    )
    w.setMinimumWidth(0)
    w.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
    return w


class TelemetryTableDelegate(QStyledItemDelegate):
    """Paints crisp vector checkboxes, status dots, pill category IDs, and scaled units."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        palette: ThemePalette = LIGHT_PALETTE,
        check_cols: tuple[int, ...] = (),
        status_col: int | None = None,
        cat_id_col: int | None = None,
        value_cols: tuple[int, ...] = (),
        divider_before_col: int | None = None,
    ):
        super().__init__(parent)
        self._palette = palette
        self._check_cols = set(check_cols)
        self._status_col = status_col
        self._cat_id_col = cat_id_col
        self._value_cols = set(value_cols)
        self._divider_before_col = divider_before_col

    def set_palette(self, palette: ThemePalette):
        self._palette = palette

    def editorEvent(self, event, model, option, index):
        if (
            index.column() in self._check_cols
            and index.flags() & Qt.ItemFlag.ItemIsUserCheckable
            and index.data(Qt.ItemDataRole.CheckStateRole) is not None
        ):
            from PySide6.QtCore import QEvent

            if (
                event.type() == QEvent.Type.MouseButtonRelease
                and event.button() == Qt.MouseButton.LeftButton
            ):
                cur = Qt.CheckState(index.data(Qt.ItemDataRole.CheckStateRole))
                nxt = (
                    Qt.CheckState.Unchecked
                    if cur == Qt.CheckState.Checked
                    else Qt.CheckState.Checked
                )
                return model.setData(index, nxt, Qt.ItemDataRole.CheckStateRole)
            if event.type() == QEvent.Type.MouseButtonPress:
                return True
        return super().editorEvent(event, model, option, index)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index):
        pal = self._palette
        rect = option.rect
        col = index.column()
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        # Row background (selection / base card).
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        bg = QColor(pal.alt if selected else pal.card)
        painter.fillRect(rect, bg)

        # Subtle bottom hair border on every row.
        painter.setPen(QPen(QColor(pal.hair), 1.0))
        painter.drawLine(rect.left(), rect.bottom(), rect.right(), rect.bottom())

        if self._divider_before_col is not None and col == self._divider_before_col:
            painter.drawLine(rect.left(), rect.top(), rect.left(), rect.bottom())

        # 1. Checkable cells: custom rounded moss checkbox (plus optional swatch dot icon).
        check_data = index.data(Qt.ItemDataRole.CheckStateRole)
        if col in self._check_cols and check_data is not None:
            checked = Qt.CheckState(check_data) == Qt.CheckState.Checked
            icon = index.data(Qt.ItemDataRole.DecorationRole)
            has_icon = icon is not None and not icon.isNull()
            box_sz = 15.0
            cy = rect.top() + rect.height() / 2.0
            bx = rect.left() + 10.0 if has_icon else rect.left() + (rect.width() - box_sz) / 2.0
            box = QRectF(bx, cy - box_sz / 2.0, box_sz, box_sz)
            if checked:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(pal.accent))
                painter.drawRoundedRect(box, 4.0, 4.0)
                pen = QPen(
                    QColor(pal.accent_ink),
                    1.7,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
                painter.setPen(pen)
                painter.drawLine(
                    QPointF(bx + 3.6, cy + 0.2),
                    QPointF(bx + 6.4, cy + 3.0),
                )
                painter.drawLine(
                    QPointF(bx + 6.4, cy + 3.0),
                    QPointF(bx + 11.4, cy - 2.6),
                )
            else:
                painter.setPen(QPen(QColor(pal.line_2), 1.4))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(box.adjusted(0.7, 0.7, -0.7, -0.7), 3.6, 3.6)

            if has_icon:
                pix = icon.pixmap(10, 10)
                painter.drawPixmap(int(bx + box_sz + 6), int(cy - 5), pix)
            painter.restore()
            return

        if col in self._check_cols and text == "—":
            painter.setPen(QColor(pal.line_2))
            painter.setFont(option.font)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "—")
            painter.restore()
            return

        # 2. Status column: crisp 6px semantic dot + calm label.
        if self._status_col is not None and col == self._status_col:
            dot_col = (
                pal.ok
                if text in ("Live", tr("sen.status.live"))
                else pal.sand
                if text in ("Sleeping", tr("sen.status.sleeping"))
                else pal.text_3
            )
            cy = rect.top() + rect.height() / 2.0
            dx = rect.left() + 14.0
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(dot_col))
            painter.drawEllipse(QPointF(dx, cy), 3.0, 3.0)
            is_archived = text in ("Archived", tr("sen.status.archived"))
            painter.setPen(QColor(pal.text_3 if is_archived else pal.text_2))
            painter.setFont(font(12, weight=QFont.Weight.Normal))
            painter.drawText(
                QRectF(
                    dx + 8.0, float(rect.top()), max(0.0, rect.width() - 24.0), float(rect.height())
                ),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                text,
            )
            painter.restore()
            return

        # 3. Category · ID column: subtle pill tag + monospace ID.
        if self._cat_id_col is not None and col == self._cat_id_col and " · " in text:
            cat, sid = text.split(" · ", 1)
            mono = mono_family()
            cat_f = font(11, mono, QFont.Weight.Normal)
            id_f = font(11, mono, QFont.Weight.Normal)
            painter.setFont(cat_f)
            cat_w = float(painter.fontMetrics().horizontalAdvance(cat)) + 12.0
            cy = rect.top() + rect.height() / 2.0
            pill = QRectF(rect.left() + 10.0, cy - 9.0, cat_w, 18.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(pal.sunken))
            painter.drawRoundedRect(pill, 5.0, 5.0)
            painter.setPen(QColor(pal.text_2))
            painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, cat)

            id_x = pill.right() + 8.0
            painter.setFont(id_f)
            painter.setPen(QColor(pal.text_3))
            avail = max(12.0, rect.right() - id_x - 8.0)
            elided = painter.fontMetrics().elidedText(sid, Qt.TextElideMode.ElideRight, int(avail))
            painter.drawText(
                QRectF(id_x, float(rect.top()), avail, float(rect.height())),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                elided,
            )
            painter.restore()
            return

        # 4. Right-aligned numeric value columns: display numeral + smaller muted unit.
        if col in self._value_cols:
            right_edge = float(rect.right() - 12)
            m = _NUM_UNIT_RE.match(text.strip())
            if m:
                num, unit = m.group(1), m.group(2)
                num_f = display_font(13, QFont.Weight.Normal)
                unit_f = font(11, weight=QFont.Weight.Normal)
                painter.setFont(unit_f)
                unit_w = float(painter.fontMetrics().horizontalAdvance(unit))
                painter.setPen(QColor(pal.text_3))
                painter.drawText(
                    QRectF(
                        right_edge - unit_w, float(rect.top()) + 1.0, unit_w, float(rect.height())
                    ),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    unit,
                )
                painter.setFont(num_f)
                painter.setPen(QColor(pal.text))
                painter.drawText(
                    QRectF(
                        float(rect.left() + 6),
                        float(rect.top()),
                        max(0.0, right_edge - unit_w - 3.0 - (rect.left() + 6)),
                        float(rect.height()),
                    ),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    num,
                )
            else:
                painter.setFont(font(12))
                painter.setPen(QColor(pal.text_3))
                painter.drawText(
                    QRectF(
                        float(rect.left() + 6),
                        float(rect.top()),
                        max(0.0, right_edge - (rect.left() + 6)),
                        float(rect.height()),
                    ),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    text,
                )
            painter.restore()
            return

        # 5. Default text cells (name, subsystem, etc.).
        painter.setFont(option.font)
        is_sub = col == 4 and self._status_col is not None
        painter.setPen(QColor(pal.text_2 if is_sub else pal.text))
        text_rect = rect.adjusted(10, 0, -10, 0)
        elided = painter.fontMetrics().elidedText(
            text, Qt.TextElideMode.ElideRight, max(8, text_rect.width())
        )
        painter.drawText(
            text_rect,
            int(
                index.data(Qt.ItemDataRole.TextAlignmentRole)
                or (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            ),
            elided,
        )
        painter.restore()


class OnboardingBanner(QFrame):
    """Dismissible warm-sand strip summarizing unexported AIDA64 sensor categories."""

    dismissed = Signal()

    def __init__(self, palette: ThemePalette = LIGHT_PALETTE):
        super().__init__()
        self.setObjectName("onboard-strip")
        self._palette = palette
        self._expanded = False
        self._last_state: tuple[tuple[str, ...], bool] | None = None
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 9, 14, 9)
        root.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(10)
        self.summary_label = make_label("", wrap=True)
        self.summary_label.setMinimumWidth(0)
        self.summary_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        top.addWidget(self.summary_label, 1)

        self.toggle_btn = make_button(tr("onboard.banner.show"), self._toggle_steps, "link")
        top.addWidget(self.toggle_btn)

        self.dismiss_btn = make_button(tr("onboard.banner.dismiss"), self.dismissed.emit, "link")
        top.addWidget(self.dismiss_btn)
        root.addLayout(top)

        self.steps_wrap = QWidget()
        steps_row = QHBoxLayout(self.steps_wrap)
        steps_row.setContentsMargins(0, 4, 0, 0)
        steps_row.setSpacing(8)
        self._step_labels: list[QLabel] = []
        for key in ("onboard.step1", "onboard.step2", "onboard.step3"):
            box = QFrame()
            box.setObjectName("onboard-step")
            bl = QVBoxLayout(box)
            bl.setContentsMargins(9, 7, 9, 7)
            lbl = make_label(tr(key), wrap=True)
            lbl.setMinimumWidth(0)
            lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            bl.addWidget(lbl)
            self._step_labels.append(lbl)
            steps_row.addWidget(box, 1)
        self.steps_wrap.hide()
        root.addWidget(self.steps_wrap)
        self.set_palette(palette)

    def set_palette(self, palette: ThemePalette):
        self._palette = palette
        self.summary_label.setStyleSheet(f"color: {palette.warn_text}; font-size: 12px;")
        self.toggle_btn.setStyleSheet(
            f"color: {palette.warn_text}; font-size: 12px; font-weight: 600;"
        )
        self.dismiss_btn.setStyleSheet(
            f"color: {palette.warn_muted}; font-size: 12px; font-weight: 400;"
        )
        for lbl in self._step_labels:
            lbl.setStyleSheet(f"color: {palette.warn_text}; font-size: 12px;")

    def retranslate(self):
        self.toggle_btn.setText(
            tr("onboard.banner.hide") if self._expanded else tr("onboard.banner.show")
        )
        self.dismiss_btn.setText(tr("onboard.banner.dismiss"))
        for lbl, key in zip(
            self._step_labels, ("onboard.step1", "onboard.step2", "onboard.step3"), strict=True
        ):
            lbl.setText(tr(key))
        self._last_state = None

    def _toggle_steps(self):
        self._expanded = not self._expanded
        self.steps_wrap.setVisible(self._expanded)
        self.toggle_btn.setText(
            tr("onboard.banner.hide") if self._expanded else tr("onboard.banner.show")
        )

    def set_missing_groups(self, missing_groups: list[str], *, hidden_by_user: bool):
        state = (tuple(missing_groups), bool(hidden_by_user), get_language())
        if state == self._last_state:
            return
        self._last_state = state
        if hidden_by_user or not missing_groups:
            self.hide()
            return
        names = ", ".join(
            ui_group_label(g, UI_GROUP_LABELS.get(g, g.title())) for g in missing_groups
        )
        noun = (
            tr("onboard.banner.cat_one")
            if len(missing_groups) == 1
            else tr("onboard.banner.cat_many")
        )
        self.summary_label.setText(
            tr(
                "onboard.banner.summary",
                count=len(missing_groups),
                noun=noun,
                names=names,
                muted=self._palette.warn_muted,
            )
        )
        self.show()
