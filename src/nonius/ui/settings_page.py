from __future__ import annotations

import sqlite3
from dataclasses import replace

from PySide6.QtCore import QPointF, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from nonius import __version__
from nonius.brand import CONTACT_EMAIL
from nonius.controller import Controller
from nonius.i18n import LANGUAGE_LABELS, SUPPORTED_LANGUAGES, get_language, tr
from nonius.migration import MigrationResult
from nonius.ui.theme import (
    format_bytes,
    make_button,
    make_card,
    make_label,
)
from nonius.widgets import LIGHT_PALETTE, ThemePalette, ToggleSwitch, display_font

POLL_OPTIONS = (1, 2, 5, 10)
RETENTION_OPTIONS = (14, 30, 90, 365)


class _ChevronComboBox(QComboBox):
    """QComboBox with a crisp anti-aliased vector chevron matching SundialDateEdit."""

    def __init__(self, palette: ThemePalette = LIGHT_PALETTE):
        super().__init__()
        self._palette = palette

    def set_palette(self, palette: ThemePalette):
        if palette != self._palette:
            self._palette = palette
            self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.width() < 24:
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
        p.drawLine(QPointF(cx - 3.8, cy - 1.8), QPointF(cx, cy + 2.2))
        p.drawLine(QPointF(cx, cy + 2.2), QPointF(cx + 3.8, cy - 1.8))


class _StepperSpinBox(QDoubleSpinBox):
    """QDoubleSpinBox with crisp anti-aliased up/down chevrons inside a 32 px pill."""

    def __init__(self, palette: ThemePalette = LIGHT_PALETTE):
        super().__init__()
        self._palette = palette

    def set_palette(self, palette: ThemePalette):
        if palette != self._palette:
            self._palette = palette
            self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.width() < 28:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        # Subtle inner divider separating value from stepper arrows.
        div_x = self.width() - 25.0
        p.setPen(QPen(QColor(self._palette.line), 1.0))
        p.drawLine(QPointF(div_x, 2.0), QPointF(div_x, self.height() - 2.0))
        p.drawLine(
            QPointF(div_x, self.height() / 2.0),
            QPointF(self.width() - 2.0, self.height() / 2.0),
        )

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
        cx = self.width() - 13.0
        cy = self.height() / 2.0
        p.drawLine(QPointF(cx - 3.2, cy - 3.0), QPointF(cx, cy - 6.2))
        p.drawLine(QPointF(cx, cy - 6.2), QPointF(cx + 3.2, cy - 3.0))
        p.drawLine(QPointF(cx - 3.2, cy + 3.0), QPointF(cx, cy + 6.2))
        p.drawLine(QPointF(cx, cy + 6.2), QPointF(cx + 3.2, cy + 3.0))


class SettingsPage(QWidget):
    """Refined two-column settings form: sampling, energy model, appearance, and local data."""

    import_legacy_requested = Signal()
    theme_toggled = Signal(bool)
    language_changed = Signal(str)

    def __init__(
        self,
        controller: Controller,
        on_save,
        *,
        allow_legacy_import: bool = False,
        demo: bool = False,
        migration_result: MigrationResult | None = None,
        palette: ThemePalette = LIGHT_PALETTE,
    ):
        super().__init__()
        self.ctrl = controller
        self.on_save = on_save
        self.allow_legacy_import = allow_legacy_import
        self.demo = demo
        self._migration_result = migration_result
        self._palette = palette
        self._info_key = None
        self.dirty = False

        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        shell = QWidget()
        shell.setMaximumWidth(1080)
        shell.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        root = QVBoxLayout(shell)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)

        # Unified 46 px page header with Revert & Save aligned top-right.
        phead = QWidget()
        phead.setFixedHeight(46)
        ph = QHBoxLayout(phead)
        ph.setContentsMargins(0, 0, 0, 2)
        ph.setSpacing(10)
        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(2)
        self.page_title_lbl = make_label(tr("set.title"), "page-title")
        title_col.addWidget(self.page_title_lbl)
        self.page_subtitle_lbl = make_label(tr("set.subtitle"), "tertiary")
        title_col.addWidget(self.page_subtitle_lbl)
        ph.addLayout(title_col, 1)

        self.feedback = make_label("", "tertiary")
        ph.addWidget(self.feedback, 0, Qt.AlignmentFlag.AlignBottom)
        self.revert_btn = make_button(tr("set.revert"), self.reload)
        self.revert_btn.setFixedHeight(32)
        ph.addWidget(self.revert_btn, 0, Qt.AlignmentFlag.AlignBottom)
        self.save_button = make_button(tr("set.save"), self.save, "primary")
        self.save_button.setFixedHeight(32)
        ph.addWidget(self.save_button, 0, Qt.AlignmentFlag.AlignBottom)
        root.addWidget(phead)

        # Unified refined Settings card with 3 two-column sections.
        card, cl = make_card(margins=(0, 0, 0, 0), spacing=0)

        # --- Section 1: Sampling & Retention ---
        self.poll_combo = _ChevronComboBox(self._palette)
        for sec in POLL_OPTIONS:
            self.poll_combo.addItem("", sec)
        self.poll_combo.currentIndexChanged.connect(self.mark_dirty)

        self.retention_combo = _ChevronComboBox(self._palette)
        for days in RETENTION_OPTIONS:
            self.retention_combo.addItem("", days)
        self.retention_combo.currentIndexChanged.connect(self.mark_dirty)

        self.temp_unit_combo = _ChevronComboBox(self._palette)
        self.temp_unit_combo.addItem("", "C")
        self.temp_unit_combo.addItem("", "F")
        self.temp_unit_combo.currentIndexChanged.connect(self.mark_dirty)

        self.language_combo = _ChevronComboBox(self._palette)
        for code in SUPPORTED_LANGUAGES:
            self.language_combo.addItem(LANGUAGE_LABELS[code], code)
        self.language_combo.currentIndexChanged.connect(self._on_language_combo_changed)

        for combo in (
            self.poll_combo,
            self.retention_combo,
            self.temp_unit_combo,
            self.language_combo,
        ):
            combo.setFixedWidth(260)
            combo.setFixedHeight(32)
            combo.setSizeAdjustPolicy(
                QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
            combo.setMinimumContentsLength(12)

        self._sec_labels: dict[str, QLabel] = {}
        self._row_labels: dict[str, tuple[QLabel, QLabel | None]] = {}

        cl.addWidget(
            self._build_section(
                "sec1",
                tr("set.sec1.title"),
                tr("set.sec1.desc"),
                [
                    ("poll", tr("set.poll.title"), tr("set.poll.desc"), self.poll_combo),
                    ("ret", tr("set.ret.title"), tr("set.ret.desc"), self.retention_combo),
                    ("temp", tr("set.temp.title"), tr("set.temp.desc"), self.temp_unit_combo),
                ],
                badge_text=tr("set.sec1.badge"),
            )
        )
        cl.addWidget(self._hair_divider())

        # --- Section 2: Electricity Cost & Energy Model ---
        self.tariff = _StepperSpinBox(self._palette)
        self.tariff.setObjectName("field-spin")
        self.tariff.setFont(display_font(14, QFont.Weight.Normal))
        self.tariff.setFixedWidth(260)
        self.tariff.setFixedHeight(32)
        self.tariff.setRange(0.0, 100.0)
        self.tariff.setDecimals(4)
        self.tariff.setSingleStep(0.01)
        self.tariff.setSuffix(" RMB / kWh")
        self.tariff.valueChanged.connect(self.mark_dirty)

        self.overhead = _StepperSpinBox(self._palette)
        self.overhead.setObjectName("field-spin")
        self.overhead.setFont(display_font(14, QFont.Weight.Normal))
        self.overhead.setFixedWidth(260)
        self.overhead.setFixedHeight(32)
        self.overhead.setRange(0.0, 10000.0)
        self.overhead.setDecimals(1)
        self.overhead.setSuffix(" W")
        self.overhead.valueChanged.connect(self.mark_dirty)

        self.energy_model_note = make_label("", "tertiary", wrap=True)
        cl.addWidget(
            self._build_section(
                "sec2",
                tr("set.sec2.title"),
                self.energy_model_note,
                [
                    ("tariff", tr("set.tariff.title"), tr("set.tariff.desc"), self.tariff),
                    ("overhead", tr("set.overhead.title"), tr("set.overhead.desc"), self.overhead),
                ],
            )
        )
        cl.addWidget(self._hair_divider())

        # --- Section 3: Appearance, Background & Local Data ---
        self.dark_theme_check = ToggleSwitch("", self._palette)
        self.dark_theme_check.setChecked(self._palette.is_dark)
        self.dark_theme_check.setToolTip(tr("set.dark.tip"))
        self.dark_theme_check.toggled.connect(self.theme_toggled.emit)

        self.tray_check = ToggleSwitch("", self._palette)
        self.tray_check.stateChanged.connect(self.mark_dirty)

        self.path_label = make_label("", "setting-desc", wrap=True)
        self.path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.path_label.setMinimumWidth(0)
        self.path_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        self.open_folder_btn = make_button(tr("set.db.open"), self.open_folder)
        self.open_folder_btn.setFixedHeight(32)

        self.migration_label = make_label("", "tertiary", wrap=True)
        self.migration_label.setMinimumWidth(0)
        self.migration_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        self.import_legacy_btn = make_button(
            tr("set.import_legacy"), self.import_legacy_requested.emit
        )
        self.import_legacy_btn.setFixedHeight(30)
        self.import_legacy_btn.hide()

        cl.addWidget(
            self._build_section(
                "sec3",
                tr("set.sec3.title"),
                self.migration_label,
                [
                    ("lang", tr("set.lang.title"), tr("set.lang.desc"), self.language_combo),
                    ("dark", tr("set.dark.title"), tr("set.dark.desc"), self.dark_theme_check),
                    ("tray", tr("set.tray.title"), tr("set.tray.desc"), self.tray_check),
                    ("db", tr("set.db.title"), self.path_label, self.open_folder_btn),
                ],
                extra_left_widget=self.import_legacy_btn,
            )
        )
        root.addWidget(card)

        # Clean about footer line below card.
        self.author_label = make_label("", "muted", wrap=True)
        self.author_label.setMinimumWidth(0)
        self.author_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.author_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.author_label.setOpenExternalLinks(True)
        self._update_combo_texts()
        self._update_author_html()
        root.addWidget(self.author_label)
        root.addStretch()

        outer.addStretch()
        outer.addWidget(shell, 1)
        outer.addStretch()
        self.reload()

    @staticmethod
    def _hair_divider() -> QFrame:
        d = QFrame()
        d.setObjectName("divider")
        return d

    def _build_section(
        self,
        key: str,
        title: str,
        description: str | QWidget,
        rows: list[tuple[str, str, str | QWidget, QWidget]],
        *,
        badge_text: str = "",
        extra_left_widget: QWidget | None = None,
    ) -> QWidget:
        sec = QWidget()
        hl = QHBoxLayout(sec)
        hl.setContentsMargins(22, 18, 22, 18)
        hl.setSpacing(24)

        left = QWidget()
        left.setFixedWidth(250)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 2, 0, 0)
        ll.setSpacing(6)
        sec_title_lbl = make_label(title, "section")
        self._sec_labels[f"{key}.title"] = sec_title_lbl
        ll.addWidget(sec_title_lbl)
        if isinstance(description, str):
            desc_lbl = make_label(description, "tertiary", wrap=True)
            desc_lbl.setMinimumWidth(0)
            desc_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            self._sec_labels[f"{key}.desc"] = desc_lbl
            ll.addWidget(desc_lbl)
        else:
            description.setMinimumWidth(0)
            description.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            ll.addWidget(description)
        if badge_text:
            badge_row = QHBoxLayout()
            badge_row.setContentsMargins(0, 4, 0, 0)
            badge_lbl = make_label(badge_text, "badge")
            self._sec_labels[f"{key}.badge"] = badge_lbl
            badge_row.addWidget(badge_lbl)
            badge_row.addStretch()
            ll.addLayout(badge_row)
        if extra_left_widget is not None:
            btn_row = QHBoxLayout()
            btn_row.setContentsMargins(0, 6, 0, 0)
            btn_row.addWidget(extra_left_widget)
            btn_row.addStretch()
            ll.addLayout(btn_row)
        ll.addStretch()
        hl.addWidget(left)

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        for idx, (row_key, row_title, row_desc, control) in enumerate(rows):
            if idx > 0:
                right.addWidget(self._hair_divider())
            rwidget = QWidget()
            rwidget.setMinimumHeight(54)
            rl = QHBoxLayout(rwidget)
            rl.setContentsMargins(0, 8, 0, 8)
            rl.setSpacing(16)
            lcol = QVBoxLayout()
            lcol.setContentsMargins(0, 0, 0, 0)
            lcol.setSpacing(2)
            name_lbl = make_label(row_title, "setting-name")
            lcol.addWidget(name_lbl)
            if isinstance(row_desc, str):
                rdesc_lbl = make_label(row_desc, "setting-desc", wrap=True)
                lcol.addWidget(rdesc_lbl)
                self._row_labels[row_key] = (name_lbl, rdesc_lbl)
            else:
                lcol.addWidget(row_desc)
                self._row_labels[row_key] = (name_lbl, None)
            rl.addLayout(lcol, 1)
            rl.addWidget(control, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            right.addWidget(rwidget)
        hl.addLayout(right, 1)
        return sec

    def _on_language_combo_changed(self, _index: int):
        code = str(self.language_combo.currentData() or "en")
        self.language_changed.emit(code)

    def _update_combo_texts(self):
        for idx, sec in enumerate(POLL_OPTIONS):
            suffix = tr("set.opt.default") if sec == 2 else ""
            self.poll_combo.setItemText(
                idx, tr("set.poll.opt", sec=sec, plural="s" if sec != 1 else "", suffix=suffix)
            )
        for idx, days in enumerate(RETENTION_OPTIONS):
            suffix = tr("set.opt.default") if days == 30 else ""
            self.retention_combo.setItemText(idx, tr("set.ret.opt", days=days, suffix=suffix))
        self.temp_unit_combo.setItemText(0, tr("set.temp.c"))
        self.temp_unit_combo.setItemText(1, tr("set.temp.f"))

    def _update_author_html(self):
        self.author_label.setText(
            tr(
                "set.about",
                version=__version__,
                email=CONTACT_EMAIL,
                accent=self._palette.accent,
            )
        )

    def retranslate(self):
        self.page_title_lbl.setText(tr("set.title"))
        self.page_subtitle_lbl.setText(tr("set.subtitle"))
        self.revert_btn.setText(tr("set.revert"))
        self.save_button.setText(tr("set.save"))
        self.open_folder_btn.setText(tr("set.db.open"))
        self.import_legacy_btn.setText(tr("set.import_legacy"))
        self.dark_theme_check.setToolTip(tr("set.dark.tip"))
        for skey, tkey in (
            ("sec1.title", "set.sec1.title"),
            ("sec1.desc", "set.sec1.desc"),
            ("sec1.badge", "set.sec1.badge"),
            ("sec2.title", "set.sec2.title"),
            ("sec3.title", "set.sec3.title"),
        ):
            if skey in self._sec_labels:
                self._sec_labels[skey].setText(tr(tkey))
        for rkey, tkey, dkey in (
            ("poll", "set.poll.title", "set.poll.desc"),
            ("ret", "set.ret.title", "set.ret.desc"),
            ("temp", "set.temp.title", "set.temp.desc"),
            ("tariff", "set.tariff.title", "set.tariff.desc"),
            ("overhead", "set.overhead.title", "set.overhead.desc"),
            ("lang", "set.lang.title", "set.lang.desc"),
            ("dark", "set.dark.title", "set.dark.desc"),
            ("tray", "set.tray.title", "set.tray.desc"),
            ("db", "set.db.title", ""),
        ):
            if rkey in self._row_labels:
                name_lbl, desc_lbl = self._row_labels[rkey]
                name_lbl.setText(tr(tkey))
                if desc_lbl is not None and dkey:
                    desc_lbl.setText(tr(dkey))
        self.poll_combo.blockSignals(True)
        self.retention_combo.blockSignals(True)
        self.temp_unit_combo.blockSignals(True)
        self.language_combo.blockSignals(True)
        self._update_combo_texts()
        self._select_combo_data(self.language_combo, get_language())
        self.poll_combo.blockSignals(False)
        self.retention_combo.blockSignals(False)
        self.temp_unit_combo.blockSignals(False)
        self.language_combo.blockSignals(False)
        if self.dirty:
            self.feedback.setText(tr("set.unsaved"))
        elif self.feedback.text():
            self.feedback.setText(tr("set.saved"))
        self._update_author_html()
        self.refresh_info(force=True)

    def set_palette(self, palette: ThemePalette):
        self._palette = palette
        for w in (
            self.poll_combo,
            self.retention_combo,
            self.temp_unit_combo,
            self.language_combo,
            self.tariff,
            self.overhead,
            self.tray_check,
            self.dark_theme_check,
        ):
            w.set_palette(palette)
        self.dark_theme_check.blockSignals(True)
        self.dark_theme_check.setChecked(palette.is_dark)
        self.dark_theme_check.blockSignals(False)
        self._update_author_html()

    def mark_dirty(self, *_args):
        self.dirty = True
        self.feedback.setText(tr("set.unsaved"))

    def reload(self):
        settings = self.ctrl.store.load_settings()
        widgets = (
            self.poll_combo,
            self.retention_combo,
            self.temp_unit_combo,
            self.language_combo,
            self.tariff,
            self.overhead,
            self.tray_check,
            self.dark_theme_check,
        )
        for w in widgets:
            w.blockSignals(True)
        self._select_combo_data(self.poll_combo, settings.poll_interval_seconds)
        self._select_combo_data(self.retention_combo, settings.retention_days_1m)
        self._select_combo_data(self.temp_unit_combo, settings.source_temp_unit)
        self._select_combo_data(self.language_combo, settings.language)
        self.tariff.setValue(settings.tariff)
        self.overhead.setValue(settings.overhead_watts)
        self.tray_check.setChecked(settings.close_to_tray)
        self.dark_theme_check.setChecked(self._palette.is_dark)
        for w in widgets:
            w.blockSignals(False)
        self.dirty = False
        self.feedback.setText("")
        self.refresh_info(force=True)

    @staticmethod
    def _select_combo_data(combo: QComboBox, value):
        idx = combo.findData(value)
        if idx >= 0:
            combo.setCurrentIndex(idx)

    def refresh_info(
        self,
        *,
        migration_result: MigrationResult | None = None,
        migration_status: str = "",
        force: bool = False,
    ):
        if migration_result is not None:
            self._migration_result = migration_result
        elif migration_status:
            self._migration_result = MigrationResult("failed", migration_status)

        mig = self._migration_result
        mig_key = (mig.status, mig.message) if mig is not None else None
        info_key = (
            self.ctrl.store.revision,
            mig_key,
            self.demo,
            self.allow_legacy_import,
            get_language(),
        )
        if not force and info_key == self._info_key:
            return
        self._info_key = info_key

        settings = self.ctrl.store.load_settings()
        rail_count = len(settings.energy_sensor_ids)
        rail_txt = (
            tr("set.sec2.rails_some", n=rail_count, plural="s" if rail_count != 1 else "")
            if rail_count
            else tr("set.sec2.rails_none")
        )
        self.energy_model_note.setText(
            tr("set.sec2.note", rails=rail_txt, overhead=settings.overhead_watts)
        )

        size_str = format_bytes(self.ctrl.store.db_size_bytes())
        if self.demo:
            self.path_label.setText(tr("set.db.demo_path", size=size_str))
        else:
            self.path_label.setText(f"{self.ctrl.store.path} · {size_str}")

        meta = self.ctrl.store.get_meta("legacy_migration")
        if meta and meta.get("status") == "completed":
            samples = int(meta.get("imported_samples", 0))
            intervals = int(meta.get("imported_intervals", 0))
            self.migration_label.setText(
                tr("set.mig.completed", samples=samples, intervals=intervals)
            )
            self.import_legacy_btn.hide()
        elif mig is not None and mig.status in ("locked", "failed"):
            self.migration_label.setText(tr("set.mig.msg", message=mig.message))
            self.import_legacy_btn.setVisible(self.allow_legacy_import)
        elif mig is not None and mig.status in (
            "already_migrated",
            "target_not_empty",
            "not_found",
        ):
            self.migration_label.setText(tr("set.mig.msg", message=mig.message))
            self.import_legacy_btn.hide()
        else:
            self.migration_label.setText(tr("set.mig.default"))
            self.import_legacy_btn.hide()

    def save(self):
        try:
            self.tariff.interpretText()
            self.overhead.interpretText()
            old = self.ctrl.store.load_settings()
            new = replace(
                old,
                tariff=self.tariff.value(),
                overhead_watts=self.overhead.value(),
                close_to_tray=self.tray_check.isChecked(),
                poll_interval_seconds=int(self.poll_combo.currentData()),
                ring_window_minutes=60,
                retention_days_1m=int(self.retention_combo.currentData()),
                source_temp_unit=str(self.temp_unit_combo.currentData()),
            )
            self.ctrl.store.save_settings(new)
            self.dirty = False
            self.feedback.setText(tr("set.saved"))
            self.ctrl.apply_settings(old, new)
            self.on_save()
        except (ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self, tr("set.save_error"), str(exc))

    def open_folder(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.ctrl.store.path.parent)))
