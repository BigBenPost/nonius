from __future__ import annotations

import sqlite3
from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QMessageBox,
    QSizePolicy,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from nonius.aida64 import PRIMARY_ONBOARDING_GROUPS, UI_GROUP_LABELS, UI_GROUP_ORDER
from nonius.controller import Controller
from nonius.domains import DOMAIN_LABELS, classify_hardware_domain
from nonius.i18n import domain_label, get_language, tr, ui_group_label
from nonius.storage import SensorMeta
from nonius.ui.theme import (
    OnboardingBanner,
    TelemetryTableDelegate,
    format_metric_html,
    format_sensor_value,
    make_button,
    make_card,
    make_label,
    make_segment_group,
    make_table,
)
from nonius.widgets import LIGHT_PALETTE, ThemePalette

_CPU_SUBRAIL_IDS = frozenset({"PCPUIAC", "PCPUGTC", "PCPUUNC"})


class SensorsPage(QWidget):
    """Per-sensor recording, Overview pinning, energy accounting, and alias manager."""

    def __init__(
        self,
        controller: Controller,
        on_save,
        *,
        palette: ThemePalette = LIGHT_PALETTE,
    ):
        super().__init__()
        self.ctrl = controller
        self.on_save = on_save
        self._palette = palette
        self.dirty = False
        self.filter_group = "all"
        self.search_text = ""
        self._row_metas: list[SensorMeta] = []
        self._draft_prefs: dict[int, tuple[bool, bool, str]] = {}
        self._draft_energy_ids: set[str] = set()
        self._table_key = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        # Unified 46 px page header (aligned with Monitor and Settings pages).
        phead = QWidget()
        phead.setFixedHeight(46)
        ph = QHBoxLayout(phead)
        ph.setContentsMargins(0, 0, 0, 2)
        ph.setSpacing(10)
        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(2)
        self.page_title_lbl = make_label(tr("sen.title"), "page-title")
        title_col.addWidget(self.page_title_lbl)
        self.subtitle_label = make_label("", "tertiary")
        title_col.addWidget(self.subtitle_label)
        ph.addLayout(title_col, 1)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(tr("sen.search_placeholder"))
        self.search_edit.setFixedWidth(260)
        self.search_edit.setFixedHeight(32)
        self.search_edit.textChanged.connect(self._on_search_changed)
        ph.addWidget(self.search_edit, 0, Qt.AlignmentFlag.AlignBottom)

        self.refresh_btn = make_button(tr("sen.refresh"), self.ctrl.poll)
        self.refresh_btn.setFixedHeight(32)
        ph.addWidget(self.refresh_btn, 0, Qt.AlignmentFlag.AlignBottom)
        root.addWidget(phead)

        self.onboarding = OnboardingBanner(palette=self._palette)
        self.onboarding.dismissed.connect(self._dismiss_onboarding)
        root.addWidget(self.onboarding)

        # Live Energy Formula preview bar with prominent right-aligned total & warning.
        self.formula_frame = QFrame()
        self.formula_frame.setObjectName("formula-bar")
        fl = QVBoxLayout(self.formula_frame)
        fl.setContentsMargins(18, 11, 18, 11)
        fl.setSpacing(4)
        frow = QHBoxLayout()
        frow.setSpacing(12)
        self.formula_label = make_label("", wrap=True)
        self.formula_label.setMinimumWidth(0)
        self.formula_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        frow.addWidget(self.formula_label, 1)
        self.formula_total_label = make_label("", "formula-eq")
        frow.addWidget(self.formula_total_label)
        fl.addLayout(frow)

        self.double_count_label = make_label("", "warn-text", wrap=True)
        self.double_count_label.setMinimumWidth(0)
        self.double_count_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.double_count_label.hide()
        fl.addWidget(self.double_count_label)
        root.addWidget(self.formula_frame)

        card_w, cl = make_card(margins=(18, 14, 18, 14), spacing=10)
        filter_row = QHBoxLayout()
        filter_row.setSpacing(10)
        self.filter_host = QHBoxLayout()
        self.filter_host.setSpacing(4)
        filter_row.addLayout(self.filter_host)
        filter_row.addStretch()
        self.shown_count_label = make_label("", "tertiary")
        filter_row.addWidget(self.shown_count_label)
        cl.addLayout(filter_row)

        self.table = make_table(
            [
                "Record",
                "Pin ★",
                "Energy",
                "Display Name / Alias",
                "Subsystem",
                "Category · ID",
                "Status",
                "Live",
            ]
        )
        self.table.setMouseTracking(True)
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self._table_delegate = TelemetryTableDelegate(
            self.table,
            palette=self._palette,
            check_cols=(0, 1, 2),
            status_col=6,
            cat_id_col=5,
            value_cols=(7,),
            divider_before_col=3,
        )
        self.table.setItemDelegate(self._table_delegate)

        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(7, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 62)
        self.table.setColumnWidth(1, 56)
        self.table.setColumnWidth(2, 64)
        self.table.setColumnWidth(4, 120)
        self.table.setColumnWidth(5, 190)
        self.table.setColumnWidth(6, 92)
        self.table.setColumnWidth(7, 102)
        header_tips = (
            "Record 1-minute and 15-minute rollups to SQLite",
            "Show on Overview quick chips and tray tooltip",
            "Include power sensor in daily energy (kWh) integration",
            "Double-click to set a custom display alias (clear to restore default)",
        )
        for col_idx, tip in enumerate(header_tips):
            hitem = self.table.horizontalHeaderItem(col_idx)
            if hitem is not None:
                hitem.setToolTip(tip)
        for col_idx in (0, 1, 2):
            hitem = self.table.horizontalHeaderItem(col_idx)
            if hitem is not None:
                hitem.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        live_hdr = self.table.horizontalHeaderItem(7)
        if live_hdr is not None:
            live_hdr.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.table.setMinimumHeight(300)
        self.table.itemChanged.connect(self._on_item_changed)
        cl.addWidget(self.table, 1)

        self.empty_label = make_label("", "muted", wrap=True)
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setMinimumHeight(180)
        self.empty_label.setMinimumWidth(0)
        self.empty_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.empty_label.hide()
        cl.addWidget(self.empty_label, 1)

        div = QFrame()
        div.setObjectName("divider")
        cl.addWidget(div)

        footer = QHBoxLayout()
        footer.setSpacing(10)
        self.feedback = make_label(tr("sen.feedback.default"), "tertiary", wrap=True)
        footer.addWidget(self.feedback, 1)
        self.revert_btn = make_button(tr("sen.revert"), self.reload)
        self.revert_btn.setFixedHeight(32)
        footer.addWidget(self.revert_btn)
        self.save_button = make_button(tr("sen.save"), self.save, "primary")
        self.save_button.setFixedHeight(32)
        footer.addWidget(self.save_button)
        cl.addLayout(footer)
        root.addWidget(card_w, 1)

        self._filter_buttons: list = []
        self._filter_groups: list[str] = []
        self._filter_total_count: int = -1
        self._filter_lang: str = ""
        self._apply_table_headers()
        self.reload()

    def _apply_table_headers(self):
        headers = [
            tr("sen.col.record"),
            tr("sen.col.pin"),
            tr("sen.col.energy"),
            tr("sen.col.name"),
            tr("sen.col.subsystem"),
            tr("sen.col.cat_id"),
            tr("sen.col.status"),
            tr("sen.col.live"),
        ]
        self.table.setHorizontalHeaderLabels(headers)
        header_tips = (
            tr("sen.tip.record"),
            tr("sen.tip.pin"),
            tr("sen.tip.energy"),
            tr("sen.tip.name"),
        )
        for col_idx, tip in enumerate(header_tips):
            hitem = self.table.horizontalHeaderItem(col_idx)
            if hitem is not None:
                hitem.setToolTip(tip)
        for col_idx in (0, 1, 2):
            hitem = self.table.horizontalHeaderItem(col_idx)
            if hitem is not None:
                hitem.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        live_hdr = self.table.horizontalHeaderItem(7)
        if live_hdr is not None:
            live_hdr.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    def retranslate(self):
        self.page_title_lbl.setText(tr("sen.title"))
        self.search_edit.setPlaceholderText(tr("sen.search_placeholder"))
        self.refresh_btn.setText(tr("sen.refresh"))
        self.revert_btn.setText(tr("sen.revert"))
        self.save_button.setText(tr("sen.save"))
        self.onboarding.retranslate()
        self._apply_table_headers()
        self._filter_lang = ""
        self._table_key = None
        if self.dirty:
            self.feedback.setText(tr("sen.feedback.unsaved"))
        else:
            self.feedback.setText(tr("sen.feedback.default"))
        self.refresh_sensors(force=True)

    def set_palette(self, palette: ThemePalette):
        self._palette = palette
        self.onboarding.set_palette(palette)
        self._table_delegate.set_palette(palette)
        self.table.viewport().update()
        self.refresh_sensors(force=True)

    def _dismiss_onboarding(self):
        old = self.ctrl.store.load_settings()
        if not old.onboarding_dismissed:
            self.ctrl.store.save_settings(replace(old, onboarding_dismissed=True))
        self.onboarding.hide()

    def _on_search_changed(self, text: str):
        self.search_text = text.strip().lower()
        self._table_key = None
        self.refresh_sensors(force=True)

    def filter_by_category(self, category: str):
        """Public filter helper for cross-tab deep links such as 'Edit energy rails ->'."""
        aliases = {
            "pwr": "power",
            "temp": "thermals",
            "volt": "voltages",
            "fan": "fans",
            "duty": "fans",
        }
        target = aliases.get(category.strip().lower(), category.strip().lower())
        if target not in self._filter_groups:
            self._rebuild_filters(self.ctrl.store.load_sensors())
        self._set_filter(target if target in self._filter_groups else "all")

    def _set_filter(self, group: str):
        self.filter_group = group
        for btn, val in zip(self._filter_buttons, self._filter_groups, strict=False):
            btn.setChecked(val == group)
        self._table_key = None
        self.refresh_sensors(force=True)

    @staticmethod
    def _has_cpu_double_count(energy_ids: set[str]) -> bool:
        upper = {sid.upper() for sid in energy_ids}
        if "PCPUPKG" not in upper:
            return False
        return any(sid in _CPU_SUBRAIL_IDS or sid.startswith("PCPUCORE") for sid in upper)

    def _update_formula_preview(
        self,
        catalog: dict[tuple[str, str], SensorMeta],
        latest: dict,
        overhead_watts: float,
        live_fresh: bool,
    ):
        parts: list[str] = []
        total_w = float(overhead_watts)
        has_live = False
        for sid in sorted(self._draft_energy_ids):
            meta = catalog.get(("pwr", sid))
            if meta is not None:
                _, _, draft_alias = self._draft_prefs.get(
                    meta.sensor_key, (meta.enabled, meta.pinned, meta.alias)
                )
                name = draft_alias.strip() or meta.display_name
            else:
                name = sid
            reading = latest.get(("pwr", sid)) if live_fresh else None
            if reading is not None:
                parts.append(f"{name} ({reading.value:.1f} W)")
                total_w += reading.value
                has_live = True
            else:
                parts.append(name)

        if parts:
            expr = " + ".join(parts)
            if overhead_watts > 0.0:
                expr += f" + {tr('mon.formula.overhead')} ({overhead_watts:.1f} W)"
            self.formula_label.setText(tr("sen.formula.label", expr=expr))
            if has_live:
                val_html = format_metric_html(f"{total_w:.1f} W", self._palette.text_3, unit_px=12)
                self.formula_total_label.setText(f"= {val_html}")
                self.formula_total_label.show()
            else:
                self.formula_total_label.hide()
        else:
            self.formula_label.setText(tr("sen.formula.empty"))
            self.formula_total_label.hide()

        double_counted = self._has_cpu_double_count(self._draft_energy_ids)
        role = "formula-warn" if double_counted else "formula-bar"
        if self.formula_frame.objectName() != role:
            self.formula_frame.setObjectName(role)
            style = self.formula_frame.style()
            if style is not None:
                style.unpolish(self.formula_frame)
                style.polish(self.formula_frame)
        if double_counted:
            self.double_count_label.setText(tr("sen.double_count"))
            self.double_count_label.show()
        else:
            self.double_count_label.hide()

    def _rebuild_filters(self, catalog: dict[tuple[str, str], SensorMeta]):
        groups = ["all"]
        present = {m.ui_group for m in catalog.values() if not m.archived}
        for g in UI_GROUP_ORDER:
            if g in present:
                groups.append(g)
        if any(m.archived for m in catalog.values()):
            groups.append("archived")
        lang = get_language()
        if groups == self._filter_groups and lang == self._filter_lang:
            if len(catalog) != self._filter_total_count and self._filter_buttons:
                self._filter_total_count = len(catalog)
                self._filter_buttons[0].setText(tr("sen.filter.all", n=len(catalog)))
            return
        self._filter_groups = groups
        self._filter_total_count = len(catalog)
        self._filter_lang = lang
        if self.filter_group not in groups:
            self.filter_group = "all"
        while self.filter_host.count():
            item = self.filter_host.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        short_labels = {
            "thermals": "Thermals",
            "power": "Power",
            "voltages": "Voltages",
            "fans": "Fans",
            "clocks": "Clocks",
            "memory": "Memory",
            "system": "System",
        }
        items = [
            (
                tr("sen.filter.all", n=len(catalog))
                if g == "all"
                else tr("sen.filter.archived")
                if g == "archived"
                else ui_group_label(
                    g, short_labels.get(g, UI_GROUP_LABELS.get(g, g.title())), short=True
                ),
                lambda checked=False, grp=g: self._set_filter(grp),
            )
            for g in groups
        ]
        seg, buttons = make_segment_group(items, checked_index=groups.index(self.filter_group))
        self._filter_buttons = buttons
        self.filter_host.addWidget(seg)

    def reload(self):
        settings = self.ctrl.store.load_settings()
        catalog = self.ctrl.store.load_sensors()
        self._draft_energy_ids = set(settings.energy_sensor_ids)
        self._draft_prefs = {m.sensor_key: (m.enabled, m.pinned, m.alias) for m in catalog.values()}
        self.dirty = False
        self._table_key = None
        self.feedback.setText(tr("sen.feedback.default"))
        self.refresh_sensors(force=True)

    def _on_item_changed(self, item: QTableWidgetItem):
        row = item.row()
        if not (0 <= row < len(self._row_metas)):
            return
        meta = self._row_metas[row]
        en, pin, alias = self._draft_prefs.get(
            meta.sensor_key, (meta.enabled, meta.pinned, meta.alias)
        )
        col = item.column()
        if col == 0:
            en = item.checkState() == Qt.CheckState.Checked
        elif col == 1:
            pin = item.checkState() == Qt.CheckState.Checked
        elif col == 2 and meta.category == "pwr":
            if item.checkState() == Qt.CheckState.Checked:
                self._draft_energy_ids.add(meta.sensor_id)
            else:
                self._draft_energy_ids.discard(meta.sensor_id)
        elif col == 3:
            typed = item.text().strip()
            alias = "" if (not typed or typed == meta.label) else typed
            if not typed:
                self.table.blockSignals(True)
                item.setText(meta.label)
                self.table.blockSignals(False)
        else:
            return
        self._draft_prefs[meta.sensor_key] = (en, pin, alias)
        self.dirty = True
        self.feedback.setText(tr("sen.feedback.unsaved"))
        live_fresh = self.ctrl.is_live_fresh()
        self._update_formula_preview(
            self.ctrl.store.load_sensors(),
            self.ctrl.ring.latest_readings() if live_fresh else {},
            self.ctrl.store.load_settings().overhead_watts,
            live_fresh,
        )

    def refresh_sensors(self, *, force: bool = False):
        if not force and self.table.state() == QAbstractItemView.State.EditingState:
            return
        settings = self.ctrl.store.load_settings()
        catalog = self.ctrl.store.load_sensors()
        live_fresh = self.ctrl.is_live_fresh()
        latest = self.ctrl.ring.latest_readings() if live_fresh else {}

        self.subtitle_label.setText(
            tr("sen.subtitle", count=len(catalog), plural="s" if len(catalog) != 1 else "")
        )

        populated = {r.ui_group for r in latest.values()} | {
            m.ui_group for m in catalog.values() if not m.archived
        }
        missing = [g for g in PRIMARY_ONBOARDING_GROUPS if g not in populated]
        self.onboarding.set_missing_groups(missing, hidden_by_user=settings.onboarding_dismissed)
        self._rebuild_filters(catalog)

        if not self.dirty:
            self._draft_energy_ids = set(settings.energy_sensor_ids)
            for m in catalog.values():
                self._draft_prefs[m.sensor_key] = (m.enabled, m.pinned, m.alias)
        else:
            for m in catalog.values():
                self._draft_prefs.setdefault(m.sensor_key, (m.enabled, m.pinned, m.alias))

        self._update_formula_preview(catalog, latest, settings.overhead_watts, live_fresh)

        filtered = []
        for meta in catalog.values():
            if self.filter_group == "archived":
                if not meta.archived:
                    continue
            elif self.filter_group != "all":
                if meta.archived or meta.ui_group != self.filter_group:
                    continue
            if self.search_text:
                _, _, draft_alias = self._draft_prefs.get(
                    meta.sensor_key, (meta.enabled, meta.pinned, meta.alias)
                )
                dom_label = DOMAIN_LABELS.get(
                    classify_hardware_domain(
                        meta.category, meta.sensor_id, meta.ui_group, meta.label
                    ),
                    "",
                )
                haystack = (
                    f"{draft_alias} {meta.display_name} {meta.label} "
                    f"{meta.sensor_id} {meta.category} {dom_label}"
                ).lower()
                if self.search_text not in haystack:
                    continue
            filtered.append(meta)

        filtered.sort(
            key=lambda m: (
                1 if m.archived else 0,
                UI_GROUP_ORDER.index(m.ui_group) if m.ui_group in UI_GROUP_ORDER else 99,
                0 if m.pinned else 1,
                m.sensor_key,
            )
        )
        self.shown_count_label.setText(tr("sen.shown", shown=len(filtered), total=len(catalog)))

        if not filtered:
            self._table_key = ()
            self._row_metas = []
            self.table.blockSignals(True)
            self.table.setRowCount(0)
            self.table.blockSignals(False)
            self.table.hide()
            self.empty_label.setText(tr("sen.empty.filter") if catalog else tr("sen.empty.none"))
            self.empty_label.show()
            return

        self.empty_label.hide()
        self.table.show()

        struct_key = (tuple(m.sensor_key for m in filtered), get_language())
        if not force and struct_key == self._table_key:
            self.table.blockSignals(True)
            for i, meta in enumerate(filtered):
                reading = latest.get(meta.identity)
                status = (
                    tr("sen.status.archived")
                    if meta.archived
                    else tr("sen.status.live")
                    if (reading is not None and live_fresh)
                    else tr("sen.status.sleeping")
                )
                live_text = (
                    format_sensor_value(reading.value, meta.unit)
                    if (reading is not None and live_fresh)
                    else "—"
                )
                self.table.item(i, 6).setText(status)
                self.table.item(i, 7).setText(live_text)
            self.table.blockSignals(False)
            return

        self._table_key = struct_key
        self._row_metas = filtered
        self.table.blockSignals(True)
        self.table.setRowCount(len(filtered))
        for i, meta in enumerate(filtered):
            en, pin, alias = self._draft_prefs.get(
                meta.sensor_key, (meta.enabled, meta.pinned, meta.alias)
            )
            rec_item = QTableWidgetItem()
            rec_item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            rec_item.setCheckState(Qt.CheckState.Checked if en else Qt.CheckState.Unchecked)
            self.table.setItem(i, 0, rec_item)

            pin_item = QTableWidgetItem()
            pin_item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            pin_item.setCheckState(Qt.CheckState.Checked if pin else Qt.CheckState.Unchecked)
            self.table.setItem(i, 1, pin_item)

            if meta.category == "pwr":
                eng_item = QTableWidgetItem()
                eng_item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
                eng_item.setCheckState(
                    Qt.CheckState.Checked
                    if meta.sensor_id in self._draft_energy_ids
                    else Qt.CheckState.Unchecked
                )
            else:
                eng_item = QTableWidgetItem("—")
                eng_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.table.setItem(i, 2, eng_item)

            name_item = QTableWidgetItem(alias or meta.label)
            name_item.setFlags(
                Qt.ItemFlag.ItemIsEditable
                | Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
            )
            self.table.setItem(i, 3, name_item)

            dom = classify_hardware_domain(meta.category, meta.sensor_id, meta.ui_group, meta.label)
            dom_item = QTableWidgetItem(domain_label(dom, DOMAIN_LABELS.get(dom, dom.title())))
            dom_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            self.table.setItem(i, 4, dom_item)

            id_item = QTableWidgetItem(f"{meta.category} · {meta.sensor_id}")
            id_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            self.table.setItem(i, 5, id_item)

            reading = latest.get(meta.identity)
            status = (
                tr("sen.status.archived")
                if meta.archived
                else tr("sen.status.live")
                if (reading is not None and live_fresh)
                else tr("sen.status.sleeping")
            )
            st_item = QTableWidgetItem(status)
            st_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            self.table.setItem(i, 6, st_item)

            live_text = (
                format_sensor_value(reading.value, meta.unit)
                if (reading is not None and live_fresh)
                else "—"
            )
            live_item = QTableWidgetItem(live_text)
            live_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            live_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            self.table.setItem(i, 7, live_item)
        self.table.blockSignals(False)

    def save(self):
        try:
            old = self.ctrl.store.load_settings()
            updates = [(key, en, pin, alias) for key, (en, pin, alias) in self._draft_prefs.items()]
            if updates:
                self.ctrl.store.update_sensor_preferences(updates)
            new_settings = replace(
                old,
                energy_sensor_ids=tuple(sorted(self._draft_energy_ids)),
            )
            self.ctrl.store.save_settings(new_settings)
            self.dirty = False
            self._table_key = None
            self.feedback.setText(tr("sen.feedback.saved"))
            self.ctrl.apply_settings(old, new_settings)
            self.refresh_sensors(force=True)
            self.on_save()
        except (ValueError, sqlite3.Error) as exc:
            QMessageBox.warning(self, tr("sen.save_error"), str(exc))
