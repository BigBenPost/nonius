from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QCheckBox, QDateEdit, QPushButton, QWidget

from nonius.i18n import tr


@dataclass(frozen=True)
class ThemePalette:
    """Complete semantic color token set for Nonius light (Inkhead A6) and dark (Night Fog A5)."""

    name: str
    is_dark: bool

    # Surfaces
    bg: str
    card: str
    card_hi: str
    sunken: str
    alt: str
    line: str
    line_2: str
    hair: str

    # Header (A6 Inkhead dark moss in light mode; deep charcoal in dark mode)
    hd_bg: str
    hd_line: str
    hd_text: str
    hd_text_2: str
    hd_sunken: str
    hd_on: str
    hd_on_text: str
    hd_dim: str

    # Typography
    text: str
    text_2: str
    text_3: str

    # Brand & semantic accents
    accent: str
    accent_hover: str
    accent_ink: str
    accent_ink_muted: str
    accent_soft_rgba: str
    accent_line: str
    warm: str
    sand: str
    steel: str
    olive: str
    ok: str
    moss_2: str
    moss_3: str

    # Notices / onboarding
    warn_bg: str
    warn_border: str
    warn_text: str
    warn_muted: str
    onboard_step_bg: str

    # Charts, bars & sundial
    grid: str
    baseline: str
    axis: str
    tag_ink: str
    tip_bg: str
    tip_fg: str
    tip_header: str
    tip_muted: str
    sun_lo: str
    sun_hi: str
    dial_ring: str
    tick_empty: str
    bar_hover_rgba: tuple[int, int, int, int]
    scroll_handle: str

    @property
    def series_palette(self) -> tuple[str, ...]:
        return (self.accent, self.sand, self.warm, self.steel, self.moss_2, self.olive)


# A6 Inkhead (default light theme): Fog Stone refined surfaces + dark moss ink header.
LIGHT_PALETTE = ThemePalette(
    name="light",
    is_dark=False,
    bg="#E8E6DF",
    card="#F8F7F3",
    card_hi="#FFFFFF",
    sunken="#EDEBE4",
    alt="#F3F2ED",
    line="#E2DFD6",
    line_2="#CDC9BD",
    hair="#ECE9E2",
    hd_bg="#26332B",
    hd_line="#26332B",
    hd_text="#F2F0E9",
    hd_text_2="#AEB9B1",
    hd_sunken="#1D2821",
    hd_on="#3A4B40",
    hd_on_text="#FFFFFF",
    hd_dim="#7F8C83",
    text="#1F2520",
    text_2="#56605A",
    text_3="#868D87",
    accent="#3B5B46",
    accent_hover="#314C3A",
    accent_ink="#F4F6F1",
    accent_ink_muted="rgba(244, 246, 241, 175)",
    accent_soft_rgba="rgba(59, 91, 70, 24)",
    accent_line="rgba(59, 91, 70, 90)",
    warm="#B4573F",
    sand="#BE8E4C",
    steel="#4E6E86",
    olive="#8C876A",
    ok="#4E9A62",
    moss_2="#8DA491",
    moss_3="#CDD5C9",
    warn_bg="#F1E5D2",
    warn_border="#E3D1B3",
    warn_text="#6B4A1E",
    warn_muted="#8F7A5B",
    onboard_step_bg="rgba(255, 255, 255, 165)",
    grid="#E9E6DE",
    baseline="#D6D3C9",
    axis="#9A9F99",
    tag_ink="#FFFFFF",
    tip_bg="#2A2F2B",
    tip_fg="#F2F1EC",
    tip_header="#E7CEA4",
    tip_muted="#B9B7AF",
    sun_lo="#D7BE93",
    sun_hi="#3B5B46",
    dial_ring="#ECE9E2",
    tick_empty="#D6DCD2",
    bar_hover_rgba=(59, 91, 70, 20),
    scroll_handle="#C8C5BC",
)

# A5 Night Fog (dark twin): low-glare graphite surfaces + soft sage/ember/sand accents.
DARK_PALETTE = ThemePalette(
    name="dark",
    is_dark=True,
    bg="#161917",
    card="#1E221F",
    card_hi="#252A26",
    sunken="#131614",
    alt="#222724",
    line="#2B302C",
    line_2="#3D453F",
    hair="#272C28",
    hd_bg="#121513",
    hd_line="#232825",
    hd_text="#E8E6DF",
    hd_text_2="#A6ADA7",
    hd_sunken="#1C201D",
    hd_on="#2B312D",
    hd_on_text="#E8E6DF",
    hd_dim="#6E7670",
    text="#E8E6DF",
    text_2="#A6ADA7",
    text_3="#6E7670",
    accent="#93B89D",
    accent_hover="#A6C8AF",
    accent_ink="#112016",
    accent_ink_muted="rgba(17, 32, 22, 175)",
    accent_soft_rgba="rgba(147, 184, 157, 32)",
    accent_line="rgba(147, 184, 157, 115)",
    warm="#E38B70",
    sand="#DDB574",
    steel="#8DAFCB",
    olive="#B5B08F",
    ok="#93B89D",
    moss_2="#637E6B",
    moss_3="#37463C",
    warn_bg="#2B251B",
    warn_border="#4B3E2A",
    warn_text="#E5C38A",
    warn_muted="#A79476",
    onboard_step_bg="rgba(255, 255, 255, 16)",
    grid="#232824",
    baseline="#343B36",
    axis="#6E7670",
    tag_ink="#121513",
    tip_bg="#E8E6DF",
    tip_fg="#161917",
    tip_header="#3B5B46",
    tip_muted="#56605A",
    sun_lo="#5E5236",
    sun_hi="#DDB574",
    dial_ring="#272C28",
    tick_empty="#2F3631",
    bar_hover_rgba=(147, 184, 157, 26),
    scroll_handle="#3A423C",
)


def get_palette(theme: str) -> ThemePalette:
    return DARK_PALETTE if theme == "dark" else LIGHT_PALETTE


# Legacy module-level light palette constants (kept for backward compatibility & unit tests).
BG = LIGHT_PALETTE.bg
CARD = LIGHT_PALETTE.card
CARD_ALT = LIGHT_PALETTE.alt
CARD_BORDER = LIGHT_PALETTE.line
INK = LIGHT_PALETTE.text
TEXT_2 = LIGHT_PALETTE.text_2
TEXT_3 = LIGHT_PALETTE.text_3
LINE = LIGHT_PALETTE.hair
BASELINE = LIGHT_PALETTE.baseline
MOSS = LIGHT_PALETTE.accent
MOSS_HOVER = LIGHT_PALETTE.accent_hover
MOSS_2 = LIGHT_PALETTE.moss_2
MOSS_3 = LIGHT_PALETTE.moss_3
SAND = LIGHT_PALETTE.sand
SAND_SOFT = LIGHT_PALETTE.warn_bg
SAND_BORDER = LIGHT_PALETTE.warn_border
RUST = LIGHT_PALETTE.warm
SLATE = LIGHT_PALETTE.steel
OLIVE = LIGHT_PALETTE.olive
TRACK = LIGHT_PALETTE.sunken
SEG_BG = LIGHT_PALETTE.sunken
ON_MOSS = LIGHT_PALETTE.accent_ink

# Dark hero stage constants (preserved for compatibility).
HERO_TOP = "#1E221F"
HERO_BOTTOM = "#161917"
HERO_INK = "#E8E6DF"
HERO_MOSS = "#93B89D"
HERO_SAND = "#DDB574"
HERO_SAND_NUM = "#E7CEA4"
HERO_MUTED_DOT = "#6E7670"
TIP_BG = LIGHT_PALETTE.tip_bg

# Calm mineral series colors harmonized with Fog Stone.
SERIES_PALETTE = LIGHT_PALETTE.series_palette

_DISPLAY_FAMILY: str | None = None
_MONO_FAMILY: str | None = None
_BUNDLED_CJK_FAMILY: str | None = None
_BUNDLED_FONTS_INITIALIZED: bool = False

CJK_FALLBACK_FAMILIES: tuple[str, ...] = (
    "LXGW Neo XiHei",
    "MiSans",
    "HarmonyOS Sans SC",
    "HYQiHei",
    "Noto Sans SC",
    "Microsoft YaHei UI",
    "DengXian",
)


def _bundled_font_path() -> Path | None:
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "assets" / "fonts" / "LXGWNeoXiHei.ttf")
    candidates.append(Path(__file__).resolve().parents[3] / "assets" / "fonts" / "LXGWNeoXiHei.ttf")
    for path in candidates:
        if path.is_file():
            return path
    return None


def register_bundled_fonts() -> str | None:
    """Register bundled LXGW Neo XiHei once and configure Latin->CJK Qt font substitutions."""
    global _BUNDLED_CJK_FAMILY, _BUNDLED_FONTS_INITIALIZED
    if _BUNDLED_FONTS_INITIALIZED or QApplication.instance() is None:
        return _BUNDLED_CJK_FAMILY
    _BUNDLED_FONTS_INITIALIZED = True
    font_path = _bundled_font_path()
    if font_path is not None:
        font_id = QFontDatabase.addApplicationFont(str(font_path))
        if font_id >= 0:
            families = QFontDatabase.applicationFontFamilies(font_id)
            if families:
                _BUNDLED_CJK_FAMILY = families[0]
    subs = list(
        dict.fromkeys(
            (
                *([_BUNDLED_CJK_FAMILY] if _BUNDLED_CJK_FAMILY else ()),
                *CJK_FALLBACK_FAMILIES,
            )
        )
    )
    for base in (
        "Segoe UI Variable Text",
        "Segoe UI Variable Display",
        "Segoe UI",
        "Inter",
        "DejaVu Sans",
    ):
        QFont.insertSubstitutions(base, subs)
    return _BUNDLED_CJK_FAMILY


def display_family() -> str:
    global _DISPLAY_FAMILY
    register_bundled_fonts()
    if _DISPLAY_FAMILY is None:
        available = set(QFontDatabase.families())
        for candidate in (
            "Segoe UI Variable Display",
            "Segoe UI Variable Text",
            "Segoe UI Variable",
            "Segoe UI",
            "Inter",
            "DejaVu Sans",
        ):
            if candidate in available:
                _DISPLAY_FAMILY = candidate
                break
        else:
            _DISPLAY_FAMILY = ""
    return _DISPLAY_FAMILY


def mono_family() -> str:
    global _MONO_FAMILY
    if _MONO_FAMILY is None:
        available = set(QFontDatabase.families())
        for candidate in ("Cascadia Mono", "Cascadia Code", "Consolas", "DejaVu Sans Mono"):
            if candidate in available:
                _MONO_FAMILY = candidate
                break
        else:
            _MONO_FAMILY = ""
    return _MONO_FAMILY


def font(size: int, family: str = "", weight=QFont.Weight.Normal) -> QFont:
    result = QFont(family) if family else QFont(QApplication.font())
    result.setPixelSize(size)
    result.setWeight(weight)
    return result


def display_font(
    size: int,
    weight=QFont.Weight.Light,
    letter_spacing: float = 0.0,
) -> QFont:
    result = font(size, display_family(), weight)
    if letter_spacing:
        result.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, letter_spacing)
    return result


ICON_SIZES = (16, 24, 32, 48, 64, 128)


def draw_nonius_mark(
    p: QPainter,
    rect: QRectF,
    *,
    color: str = MOSS,
    sand_color: str = SAND,
    tick_color: str = MOSS_2,
    tiled: bool = False,
):
    """Draw the concentric vernier ring mark (75% moss, 25% sand + inner vernier ticks)."""
    side = min(rect.width(), rect.height())
    if side <= 0.0:
        return
    p.save()
    ox = rect.left() + (rect.width() - side) / 2.0
    oy = rect.top() + (rect.height() - side) / 2.0
    p.translate(ox, oy)
    scale = side / 24.0
    p.scale(scale, scale)

    if tiled:
        pad = 24.0 * 0.04
        tile = QRectF(pad, pad, 24.0 - 2.0 * pad, 24.0 - 2.0 * pad)
        radius = 24.0 * 0.24
        p.setBrush(QColor(CARD))
        p.setPen(QPen(QColor(CARD_BORDER), max(1.0 / scale, 24.0 * 0.025)))
        p.drawRoundedRect(tile, radius, radius)
        margin = 24.0 * 0.20
    else:
        margin = 24.0 * 0.145

    ring_d = 24.0 - 2.0 * margin
    ring = QRectF(margin, margin, ring_d, ring_d)
    stroke = max(2.2 / scale, ring_d * 0.275)
    p.setBrush(Qt.BrushStyle.NoBrush)
    # Leave a subtle vernier hair gap between the moss arc and sand arc.
    p.setPen(QPen(QColor(color), stroke, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
    p.drawArc(ring, 86 * 16, -262 * 16)
    p.setPen(QPen(QColor(sand_color), stroke, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
    p.drawArc(ring, 176 * 16, -82 * 16)

    if side >= 20.0:
        r_inner = ring_d * 0.245
        r_outer = ring_d * 0.308
        tick_w = max(0.75, 24.0 * 0.025) if side < 32.0 else max(1.0 / scale, 24.0 * 0.024)
        tick_pen = QPen(QColor(tick_color), tick_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setPen(tick_pen)
        for i in range(12):
            angle = i * (2.0 * math.pi / 12.0) - math.pi / 2.0
            p.drawLine(
                QPointF(12.0 + math.cos(angle) * r_inner, 12.0 + math.sin(angle) * r_inner),
                QPointF(12.0 + math.cos(angle) * r_outer, 12.0 + math.sin(angle) * r_outer),
            )
    p.restore()


def _render_icon_pixmap(
    size: int,
    color: str,
    *,
    sand_color: str = SAND,
    tick_color: str = MOSS_2,
    tiled: bool,
) -> QPixmap:
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    inset = 0.0 if tiled else 1.0
    draw_nonius_mark(
        p,
        QRectF(inset, inset, max(1.0, size - 2.0 * inset), max(1.0, size - 2.0 * inset)),
        color=color,
        sand_color=sand_color,
        tick_color=tick_color,
        tiled=tiled,
    )
    p.end()
    return pixmap


def nonius_icon(
    size: int | None = None,
    color: str = MOSS,
    *,
    sand_color: str = SAND,
    tick_color: str = MOSS_2,
    tiled: bool = False,
) -> QIcon:
    """Build a crisp HiDPI QIcon (multi-size when size is None)."""
    icon = QIcon()
    sizes = ICON_SIZES if size is None else (max(1, int(size)),)
    for s in sizes:
        icon.addPixmap(
            _render_icon_pixmap(s, color, sand_color=sand_color, tick_color=tick_color, tiled=tiled)
        )
    return icon


class HaloDot(QWidget):
    """Crisp circular status indicator with a soft translucent halo ring."""

    def __init__(self, color: str = MOSS, core_radius: float = 3.2, halo_alpha: int = 38):
        super().__init__()
        self._color = QColor(color)
        self._core_radius = max(1.0, float(core_radius))
        self._halo_alpha = max(0, min(255, int(halo_alpha)))
        side = max(14, math.ceil((self._core_radius + 3.0) * 2.0 + 2.0))
        self.setFixedSize(side, side)

    def set_color(self, color: str):
        new_color = QColor(color)
        if new_color != self._color:
            self._color = new_color
            self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        max_r = max(1.0, min(self.width(), self.height()) / 2.0 - 0.5)
        halo_r = min(self._core_radius + 3.0, max_r)
        core_r = min(self._core_radius, halo_r)
        center = QPointF(self.width() / 2.0, self.height() / 2.0)
        halo = QColor(self._color)
        halo.setAlpha(self._halo_alpha)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(halo)
        p.drawEllipse(center, halo_r, halo_r)
        p.setBrush(self._color)
        p.drawEllipse(center, core_r, core_r)


class SundialDateEdit(QDateEdit):
    """QDateEdit with a vector chevron inside a rounded pill."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._palette: ThemePalette = LIGHT_PALETTE

    def set_palette(self, palette: ThemePalette):
        if palette != self._palette:
            self._palette = palette
            self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.calendarPopup() or self.width() < 24:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = self._palette.text_2 if self.isEnabled() else self._palette.text_3
        p.setPen(
            QPen(
                QColor(color),
                1.5,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        cx = self.width() - 14.0
        cy = self.height() / 2.0
        p.drawLine(QPointF(cx - 3.6, cy - 1.8), QPointF(cx, cy + 2.0))
        p.drawLine(QPointF(cx, cy + 2.0), QPointF(cx + 3.6, cy - 1.8))


class ThemeToggleButton(QPushButton):
    """Header dark/light theme switch with crisp painted moon/sun vector icon."""

    def __init__(self, palette: ThemePalette = LIGHT_PALETTE):
        super().__init__()
        self.setObjectName("theme-toggle")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(28)
        self._palette = palette
        self._apply_text()

    def set_palette(self, palette: ThemePalette):
        self._palette = palette
        self.blockSignals(True)
        self.setChecked(palette.is_dark)
        self.blockSignals(False)
        self._apply_text()
        self.update()

    def retranslate(self):
        self._apply_text()
        self.update()

    def _apply_text(self):
        if self._palette.is_dark:
            self.setText(tr("theme.light"))
            self.setToolTip(tr("theme.tip.to_light"))
        else:
            self.setText(tr("theme.dark"))
            self.setToolTip(tr("theme.tip.to_dark"))

    def sizeHint(self) -> QSize:
        return QSize(74, 28)

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx = 16.0
        cy = self.height() / 2.0
        if self._palette.is_dark:
            # Crisp sun icon for switching back to light mode.
            col = QColor(self._palette.sand)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            p.drawEllipse(QPointF(cx, cy), 3.2, 3.2)
            p.setPen(QPen(col, 1.25, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            for i in range(8):
                ang = i * math.pi / 4.0
                p.drawLine(
                    QPointF(cx + math.cos(ang) * 4.8, cy + math.sin(ang) * 4.8),
                    QPointF(cx + math.cos(ang) * 6.4, cy + math.sin(ang) * 6.4),
                )
        else:
            # Crisp crescent moon icon on the dark Inkhead header.
            col = QColor(self._palette.sand)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            p.drawEllipse(QPointF(cx, cy), 5.4, 5.4)
            p.setBrush(QColor(self._palette.hd_sunken))
            p.drawEllipse(QPointF(cx + 2.6, cy - 1.8), 4.6, 4.6)


class ToggleSwitch(QCheckBox):
    """Sleek pill toggle switch subclassing QCheckBox for native Qt state/test compatibility."""

    def __init__(self, text: str = "", palette: ThemePalette = LIGHT_PALETTE):
        super().__init__(text)
        self._palette = palette
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_palette(self, palette: ThemePalette):
        if palette != self._palette:
            self._palette = palette
            self.update()

    def sizeHint(self) -> QSize:
        base = super().sizeHint()
        if not self.text():
            return QSize(38, 22)
        return QSize(max(44, base.width() + 26), max(24, base.height()))

    def hitButton(self, pos) -> bool:
        return self.rect().contains(pos)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        tw, th = 36.0, 20.0
        y = (self.height() - th) / 2.0
        x = 0.0

        checked = self.isChecked()
        enabled = self.isEnabled()
        if not enabled:
            track = QColor(self._palette.line)
            thumb = QColor(self._palette.card)
        elif checked:
            track = QColor(self._palette.accent)
            thumb = QColor(self._palette.accent_ink)
        else:
            track = QColor(self._palette.line_2)
            thumb = QColor(self._palette.card_hi)

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(QRectF(x, y, tw, th), th / 2.0, th / 2.0)

        r = 7.0
        knob_x = x + tw - r - 3.0 if checked else x + r + 3.0
        p.setBrush(thumb)
        p.drawEllipse(QPointF(knob_x, y + th / 2.0), r, r)

        if self.text():
            p.setPen(QColor(self._palette.text if enabled else self._palette.text_3))
            p.setFont(self.font())
            p.drawText(
                QRectF(tw + 10.0, 0.0, max(0.0, self.width() - tw - 10.0), float(self.height())),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                self.text(),
            )
