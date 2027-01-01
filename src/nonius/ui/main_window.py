from __future__ import annotations

import sqlite3
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QScrollArea,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from nonius import __version__
from nonius.controller import Controller
from nonius.exporter import ExportWorker
from nonius.i18n import get_language, normalize_language, set_language, tr
from nonius.migration import MigrationResult, migrate_from_powerlog
from nonius.storage import DayTotal, day_bounds
from nonius.ui.monitor_page import DOMAIN_NAMES, MonitorPage
from nonius.ui.sensors_page import SensorsPage
from nonius.ui.settings_page import SettingsPage
from nonius.ui.theme import (
    build_stylesheet,
    format_bytes,
    format_cost,
    make_button,
    make_label,
    repolish_widget_tree,
)
from nonius.widgets import (
    HaloDot,
    ThemePalette,
    ThemeToggleButton,
    get_palette,
    nonius_icon,
    register_bundled_fonts,
)

PAGE_NAMES = ("monitor", "sensors", "settings")
_DISPLAY_CHANGE_EVENTS = tuple(
    event_type
    for name in ("ScreenChangeInternal", "DevicePixelRatioChange", "ApplicationFontChange")
    if (event_type := getattr(QEvent.Type, name, None)) is not None
)


class MainWindow(QMainWindow):
    """Nonius Master-Detail main window with A6 Inkhead (light) and A5 Night Fog (dark) themes."""

    def __init__(
        self,
        controller: Controller,
        *,
        demo: bool = False,
        migration_result: MigrationResult | None = None,
        allow_legacy_import: bool = False,
    ):
        super().__init__()
        self.ctrl = controller
        self.demo = demo
        self.migration_result = migration_result
        self._migration_notice_dismissed = False
        self.quitting = False
        self.tray_notified = False
        self.export_dialog: QFileDialog | None = None
        self._export_worker: ExportWorker | None = None
        self._pending_export_kwargs: dict | None = None

        # Cached daily total & DB size keyed by store revision -> 0 SQL when hidden & unchanged.
        self._today_cache_key = None
        self._today_cache: DayTotal | None = None
        self._size_cache_rev: int = -1
        self._size_cache_str: str = ""

        # Track display/DPI state so hidden tray windows recover cleanly after resume or switch.
        self._display_metrics_dirty = False
        self._resyncing_display = False
        self._applied_display_metrics: tuple[str, float, float] | None = None
        self._hooked_window_handle = None
        self._hooked_screen = None
        self._app_display_hooks_installed = False

        register_bundled_fonts()
        initial_settings = self.ctrl.store.load_settings()
        self._language: str = set_language(initial_settings.language)
        self._palette: ThemePalette = get_palette(initial_settings.theme)

        self.setWindowTitle(tr("window.title.demo" if demo else "window.title"))
        self.setWindowIcon(nonius_icon(tiled=True))
        self.resize(1260, 840)
        self.setMinimumSize(940, 680)
        self.setStyleSheet(build_stylesheet(self._palette, language=self._language))

        surface = QWidget()
        surface.setObjectName("surface")
        self.setCentralWidget(surface)
        outer = QVBoxLayout(surface)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Workbench top header (52 px; A6 dark moss inkhead in light mode, charcoal in dark mode).
        header = QWidget()
        header.setObjectName("wb-header")
        header.setFixedHeight(52)
        hl = QHBoxLayout(header)
        hl.setContentsMargins(22, 0, 22, 0)
        hl.setSpacing(12)

        brand_wrap = QWidget()
        brand_wrap.setFixedWidth(268)
        brand_row = QHBoxLayout(brand_wrap)
        brand_row.setContentsMargins(0, 0, 0, 0)
        brand_row.setSpacing(9)
        self.logo_label = QLabel()
        brand_row.addWidget(self.logo_label)
        brand_row.addWidget(make_label("Nonius", "brand-title"))
        brand_row.addStretch()
        hl.addWidget(brand_wrap)

        tabs_wrap = QFrame()
        tabs_wrap.setObjectName("wb-tabs-wrap")
        tabs_wrap.setFixedHeight(34)
        tabs_row = QHBoxLayout(tabs_wrap)
        tabs_row.setContentsMargins(3, 3, 3, 3)
        tabs_row.setSpacing(2)
        self.nav_buttons = []
        for idx, key in enumerate(("nav.monitor", "nav.sensors", "nav.settings")):
            btn = make_button(tr(key), lambda checked=False, i=idx: self.show_page(i), "wb-tab")
            btn.setCheckable(True)
            tabs_row.addWidget(btn)
            self.nav_buttons.append(btn)
        hl.addWidget(tabs_wrap)
        hl.addStretch()

        self.theme_btn = ThemeToggleButton(self._palette)
        self.theme_btn.clicked.connect(self.toggle_theme)
        hl.addWidget(self.theme_btn)

        status_pill = QFrame()
        status_pill.setObjectName("status-pill")
        status_pill.setFixedHeight(28)
        sp = QHBoxLayout(status_pill)
        sp.setContentsMargins(10, 0, 12, 0)
        sp.setSpacing(6)
        self.status_dot = HaloDot(self._palette.ok, core_radius=3.0, halo_alpha=36)
        sp.addWidget(self.status_dot)
        self.status_label = make_label(tr("status.connecting"), "hd-status")
        sp.addWidget(self.status_label)
        hl.addWidget(status_pill)

        self.db_size_label = make_label("", "hd-db")
        hl.addWidget(self.db_size_label)
        outer.addWidget(header)

        # Body area (22 px horizontal margin strictly aligned with header left/right edges).
        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(22, 12, 22, 12)
        body_layout.setSpacing(10)

        self.notice = QFrame()
        self.notice.setObjectName("notice")
        nl = QHBoxLayout(self.notice)
        nl.setContentsMargins(14, 7, 14, 7)
        self.notice_label = make_label("", wrap=True)
        nl.addWidget(self.notice_label, 1)
        self.notice_settings_btn = make_button(
            tr("notice.settings"), lambda: self.show_page(2), "link"
        )
        nl.addWidget(self.notice_settings_btn)
        self.notice_dismiss_btn = make_button(
            tr("notice.dismiss"), self._dismiss_notice, "notice-dismiss"
        )
        self.notice_dismiss_btn.hide()
        nl.addWidget(self.notice_dismiss_btn)
        self.notice.hide()
        body_layout.addWidget(self.notice)

        self.pages = QStackedWidget()
        self.monitor_page = MonitorPage(self.ctrl, palette=self._palette)
        self.sensors_page = SensorsPage(self.ctrl, self.refresh, palette=self._palette)
        self.settings_page = SettingsPage(
            self.ctrl,
            self.refresh,
            allow_legacy_import=allow_legacy_import,
            demo=demo,
            migration_result=migration_result,
            palette=self._palette,
        )

        self.monitor_page.export_requested.connect(self.start_export_dialog)
        self.monitor_page.open_sensors_power.connect(self._open_sensors_power)
        self.monitor_page.sensor_pin_changed.connect(self._on_sensor_pin_changed)
        self.settings_page.import_legacy_requested.connect(self._run_manual_legacy_import)
        self.settings_page.theme_toggled.connect(self._on_settings_theme_toggled)
        self.settings_page.language_changed.connect(self._on_settings_language_changed)

        # Monitor owns its Master-Detail scroll areas; Sensors & Settings scroll vertically.
        self.pages.addWidget(self.monitor_page)
        for page in (self.sensors_page, self.settings_page):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setWidget(page)
            self.pages.addWidget(scroll)
        body_layout.addWidget(self.pages, 1)
        outer.addWidget(body, 1)

        # Footer bar (32 px, left/right aligned with header & body).
        footer = QWidget()
        footer.setObjectName("footer-bar")
        footer.setFixedHeight(32)
        fl = QHBoxLayout(footer)
        fl.setContentsMargins(22, 0, 22, 0)
        fl.setSpacing(6)
        self.footer_dot = HaloDot(self._palette.ok, core_radius=2.5, halo_alpha=24)
        fl.addWidget(self.footer_dot)
        self.footer_workspace_label = make_label(tr("footer.workspace"), "tertiary")
        fl.addWidget(self.footer_workspace_label)
        fl.addStretch()
        self.footer_updated_label = make_label("", "tertiary")
        fl.addWidget(self.footer_updated_label)
        outer.addWidget(footer)

        self._update_header_logo()
        self.setup_tray()
        self.ctrl.updated.connect(self.refresh)
        self.clock_timer = QTimer(self)
        self.clock_timer.setInterval(15000)
        self.clock_timer.timeout.connect(self.refresh)
        self.clock_timer.start()
        self._display_sync_timer = QTimer(self)
        self._display_sync_timer.setSingleShot(True)
        self._display_sync_timer.setInterval(120)
        self._display_sync_timer.timeout.connect(self._on_display_sync_timeout)
        self._install_app_display_hooks()
        self._applied_display_metrics = self._current_display_metrics()
        self.show_page(0)

    @property
    def theme_name(self) -> str:
        return self._palette.name

    @property
    def language_code(self) -> str:
        return self._language

    def _on_settings_language_changed(self, language: str):
        self.set_language(language, persist=True)

    def set_language(self, language: str, *, persist: bool = True):
        normalized = normalize_language(language)
        if persist:
            try:
                old = self.ctrl.store.load_settings()
                if old.language != normalized:
                    self.ctrl.store.save_settings(replace(old, language=normalized))
            except (sqlite3.Error, ValueError):
                pass
        self.apply_language(normalized)

    def apply_language(self, language: str):
        self._language = set_language(language)
        self.setStyleSheet(build_stylesheet(self._palette, language=self._language))
        self.setWindowTitle(tr("window.title.demo" if self.demo else "window.title"))
        for btn, key in zip(
            self.nav_buttons, ("nav.monitor", "nav.sensors", "nav.settings"), strict=True
        ):
            btn.setText(tr(key))
        self.theme_btn.retranslate()
        self.notice_settings_btn.setText(tr("notice.settings"))
        self.notice_dismiss_btn.setText(tr("notice.dismiss"))
        self.footer_workspace_label.setText(tr("footer.workspace"))
        self._size_cache_rev = -1
        self._retranslate_tray()
        self.monitor_page.retranslate()
        self.sensors_page.retranslate()
        self.settings_page.retranslate()
        self.refresh()

    def _update_header_logo(self):
        # Both A6 Inkhead and A5 Night Fog have dark headers; render bright sage + sand ring.
        self.logo_label.setPixmap(
            nonius_icon(
                22,
                color="#93B89D",
                sand_color=self._palette.sand,
                tick_color=self._palette.hd_text_2,
            ).pixmap(22, 22)
        )

    def toggle_theme(self):
        next_theme = "light" if self._palette.is_dark else "dark"
        self.set_theme(next_theme, persist=True)

    def _on_settings_theme_toggled(self, dark: bool):
        self.set_theme("dark" if dark else "light", persist=True)

    def set_theme(self, theme: str, *, persist: bool = True):
        normalized = "dark" if str(theme).strip().lower() == "dark" else "light"
        if persist:
            try:
                old = self.ctrl.store.load_settings()
                if old.theme != normalized:
                    self.ctrl.store.save_settings(replace(old, theme=normalized))
            except (sqlite3.Error, ValueError):
                pass
        self.apply_theme(get_palette(normalized))

    def apply_theme(self, palette: ThemePalette):
        self._palette = palette
        self.setStyleSheet(build_stylesheet(palette, language=self._language))
        self._update_header_logo()
        self.theme_btn.set_palette(palette)
        self.footer_dot.set_color(palette.ok)
        self.monitor_page.set_palette(palette)
        self.sensors_page.set_palette(palette)
        self.settings_page.set_palette(palette)
        self.refresh()

    def setup_tray(self):
        self.tray = None
        self._tray_actions: list = []
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        menu = QMenu(self)
        act_open = menu.addAction(tr("tray.open"), self.reveal)
        act_refresh = menu.addAction(tr("tray.refresh"), self.ctrl.poll)
        act_flush = menu.addAction(tr("tray.flush"), self.ctrl.flush_pending)
        menu.addSeparator()
        act_quit = menu.addAction(tr("tray.quit"), self.quit_app)
        self._tray_actions = [
            (act_open, "tray.open"),
            (act_refresh, "tray.refresh"),
            (act_flush, "tray.flush"),
            (act_quit, "tray.quit"),
        ]
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda reason: (
                self.reveal()
                if reason
                in (
                    QSystemTrayIcon.ActivationReason.Trigger,
                    QSystemTrayIcon.ActivationReason.DoubleClick,
                )
                else None
            )
        )
        self.tray.setToolTip(tr("tray.tooltip.default"))
        self.tray.show()

    def _retranslate_tray(self):
        for act, key in self._tray_actions:
            act.setText(tr(key))

    def _dismiss_notice(self):
        self._migration_notice_dismissed = True
        if not self.ctrl.error:
            self.notice.hide()

    def _current_display_metrics(self) -> tuple[str, float, float] | None:
        app = QApplication.instance()
        wh = self.windowHandle()
        screen = None
        if wh is not None:
            screen = wh.screen()
        if screen is None:
            screen = self.screen()
        if screen is None and app is not None:
            screen = app.primaryScreen()
        if screen is None:
            return None
        return (
            screen.name(),
            round(float(self.devicePixelRatioF()), 4),
            round(float(screen.logicalDotsPerInch()), 2),
        )

    def _install_app_display_hooks(self):
        app = QApplication.instance()
        if app is None or self._app_display_hooks_installed:
            return
        app.screenAdded.connect(self._on_screen_topology_changed)
        app.screenRemoved.connect(self._on_screen_topology_changed)
        app.primaryScreenChanged.connect(self._on_screen_topology_changed)
        self._app_display_hooks_installed = True

    def _bind_screen_hooks(self, screen):
        if screen is self._hooked_screen:
            return
        if self._hooked_screen is not None:
            for sig_name in ("logicalDotsPerInchChanged", "physicalDotsPerInchChanged"):
                try:
                    getattr(self._hooked_screen, sig_name).disconnect(
                        self._on_screen_topology_changed
                    )
                except (RuntimeError, TypeError):
                    pass
        self._hooked_screen = screen
        if screen is not None:
            for sig_name in ("logicalDotsPerInchChanged", "physicalDotsPerInchChanged"):
                try:
                    getattr(screen, sig_name).connect(self._on_screen_topology_changed)
                except (RuntimeError, TypeError):
                    pass

    def _ensure_window_screen_hooks(self):
        wh = self.windowHandle()
        if wh is not None and wh is not self._hooked_window_handle:
            if self._hooked_window_handle is not None:
                try:
                    self._hooked_window_handle.screenChanged.disconnect(
                        self._on_window_screen_changed
                    )
                except (RuntimeError, TypeError):
                    pass
            self._hooked_window_handle = wh
            wh.screenChanged.connect(self._on_window_screen_changed)
        screen = wh.screen() if wh is not None else self.screen()
        if screen is None and QApplication.instance() is not None:
            screen = QApplication.instance().primaryScreen()
        self._bind_screen_hooks(screen)

    def _disconnect_display_hooks(self):
        if self._app_display_hooks_installed:
            app = QApplication.instance()
            if app is not None:
                for sig_name in ("screenAdded", "screenRemoved", "primaryScreenChanged"):
                    try:
                        getattr(app, sig_name).disconnect(self._on_screen_topology_changed)
                    except (RuntimeError, TypeError):
                        pass
            self._app_display_hooks_installed = False
        if self._hooked_window_handle is not None:
            try:
                self._hooked_window_handle.screenChanged.disconnect(self._on_window_screen_changed)
            except (RuntimeError, TypeError):
                pass
            self._hooked_window_handle = None
        self._bind_screen_hooks(None)

    def _on_screen_topology_changed(self, *_args):
        if self.quitting:
            return
        self._ensure_window_screen_hooks()
        self.notify_display_metrics_changed()

    def _on_window_screen_changed(self, screen=None):
        if self.quitting:
            return
        self._bind_screen_hooks(screen)
        self.notify_display_metrics_changed()

    def notify_display_metrics_changed(self):
        """Mark display/DPI state dirty; resync immediately when visible or lazily on reveal."""
        if self.quitting or self._resyncing_display:
            return
        self._display_metrics_dirty = True
        if self.isVisible() and not self.isMinimized():
            self._display_sync_timer.start()
        else:
            self._display_sync_timer.stop()

    def _needs_display_resync(self) -> bool:
        if self._display_metrics_dirty:
            return True
        if self._applied_display_metrics is None:
            return False
        return self._current_display_metrics() != self._applied_display_metrics

    def _on_display_sync_timeout(self):
        if self.quitting or self._resyncing_display:
            return
        if not self.isVisible() or self.isMinimized():
            return
        if self._needs_display_resync():
            self.resync_display_metrics()

    def _sync_window_screen_and_bounds(self):
        app = QApplication.instance()
        if app is None:
            return
        screens = list(app.screens())
        if not screens:
            return
        frame = self.frameGeometry()
        target = app.screenAt(frame.center()) or app.primaryScreen() or screens[0]
        wh = self.windowHandle()
        if wh is not None:
            cur_screen = wh.screen()
            if cur_screen is None or cur_screen not in screens or cur_screen != target:
                wh.setScreen(target)
        if self.isVisible() and not self.isMinimized() and not self.isMaximized():
            if not any(s.availableGeometry().intersects(frame) for s in screens):
                avail = target.availableGeometry()
                if avail.isValid():
                    new_w = min(self.width(), max(self.minimumWidth(), avail.width()))
                    new_h = min(self.height(), max(self.minimumHeight(), avail.height()))
                    self.resize(new_w, new_h)
                    x = avail.left() + max(0, (avail.width() - new_w) // 2)
                    y = avail.top() + max(0, (avail.height() - new_h) // 2)
                    self.move(x, y)

    def resync_display_metrics(self):
        """Force-repolish QSS, fonts, rich-text labels, and icons after DPI/resume changes."""
        if self.quitting or self._resyncing_display:
            return
        self._resyncing_display = True
        self._display_metrics_dirty = False
        self._display_sync_timer.stop()
        try:
            self._sync_window_screen_and_bounds()
            self._ensure_window_screen_hooks()
            was_updates = self.updatesEnabled()
            self.setUpdatesEnabled(False)
            try:
                register_bundled_fonts()
                repolish_widget_tree(
                    self,
                    build_stylesheet(self._palette, language=self._language),
                )
                self._update_header_logo()
                self.theme_btn.set_palette(self._palette)
                self.monitor_page.set_palette(self._palette)
                self.sensors_page.set_palette(self._palette)
                self.settings_page.set_palette(self._palette)
                if self.layout() is not None:
                    self.layout().activate()
            finally:
                self.setUpdatesEnabled(was_updates)
            self._applied_display_metrics = self._current_display_metrics()
            if self.isVisible() and not self.isMinimized():
                self.refresh()
                self.update()
        finally:
            self._resyncing_display = False

    def stop_background_work(self):
        """Cancel and join any active export worker or modal dialog before teardown."""
        self._display_sync_timer.stop()
        self._disconnect_display_hooks()
        if self.export_dialog is not None:
            dialog = self.export_dialog
            self.export_dialog = None
            dialog.reject()
            dialog.deleteLater()
        worker = self._export_worker
        if worker is not None:
            self._export_worker = None
            worker.blockSignals(True)
            if worker.isRunning():
                worker.requestInterruption()
                worker.wait(5000)
            worker.deleteLater()

    def reveal(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()
        if self._needs_display_resync():
            self.resync_display_metrics()
            self._display_sync_timer.start()

    def quit_app(self):
        dirty_pages: list[tuple[int, str]] = []
        if self.sensors_page.dirty:
            dirty_pages.append((1, tr("nav.sensors")))
        if self.settings_page.dirty:
            dirty_pages.append((2, tr("nav.settings")))
        if dirty_pages:
            self.show_page(dirty_pages[0][0])
            self.reveal()
            names = tr("dialog.and").join(name for _, name in dirty_pages)
            answer = QMessageBox.question(
                self,
                tr("dialog.unsaved.title"),
                tr("dialog.unsaved.body", names=names),
                QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if answer != QMessageBox.StandardButton.Discard:
                return
        self.quitting = True
        self.stop_background_work()
        QApplication.quit()

    def closeEvent(self, event):
        if self.quitting:
            self.stop_background_work()
            event.accept()
            return
        if self.tray and self.ctrl.store.load_settings().close_to_tray and not self.quitting:
            self.hide()
            event.ignore()
            if not self.tray_notified:
                self.tray.showMessage(
                    tr("tray.minimized.title"),
                    tr("tray.minimized.body"),
                )
                self.tray_notified = True
        else:
            event.ignore()
            self.quit_app()

    def event(self, event):
        result = super().event(event)
        if event.type() in _DISPLAY_CHANGE_EVENTS:
            self.notify_display_metrics_changed()
        return result

    def changeEvent(self, event):
        super().changeEvent(event)
        if (
            event.type() == QEvent.Type.WindowStateChange
            and self.isVisible()
            and not self.isMinimized()
        ):
            if self._needs_display_resync():
                self.resync_display_metrics()
            else:
                self.refresh()

    def show_page(self, index: int):
        index = max(0, min(len(self.nav_buttons) - 1, index))
        self.pages.setCurrentIndex(index)
        for i, btn in enumerate(self.nav_buttons):
            btn.setChecked(i == index)
        self.refresh()

    def select_page(self, page: str):
        key = page.strip().lower()
        if key in PAGE_NAMES:
            self.show_page(PAGE_NAMES.index(key))

    def show_page_by_name(self, name: str):
        self.select_page(name)

    def select_domain(self, domain: str):
        key = domain.strip().lower()
        if key not in DOMAIN_NAMES:
            key = "overview"
        self.monitor_page.select_domain(key)
        self.show_page(0)

    def showEvent(self, event):
        super().showEvent(event)
        self._ensure_window_screen_hooks()
        if self._needs_display_resync():
            self.resync_display_metrics()
            # Re-check once after showNormal settles in case Windows delivers a late DPI change.
            self._display_sync_timer.start()
        else:
            self._applied_display_metrics = self._current_display_metrics()
            self.refresh()

    def _open_sensors_power(self):
        self.sensors_page.filter_by_category("power")
        self.show_page(1)

    def _on_sensor_pin_changed(self):
        if not self.sensors_page.dirty:
            self.sensors_page.reload()
        self.refresh()

    def _run_manual_legacy_import(self):
        old_settings = self.ctrl.store.load_settings()
        res = migrate_from_powerlog(self.ctrl.store, allow_merge=True)
        self.migration_result = res
        self._migration_notice_dismissed = False
        if res.status == "completed":
            new_settings = self.ctrl.store.load_settings()
            self.ctrl.apply_settings(old_settings, new_settings)
            self.settings_page.reload()
            self.sensors_page.reload()
            QMessageBox.information(self, tr("dialog.legacy.imported"), res.message)
        elif res.status in ("locked", "failed", "target_not_empty"):
            QMessageBox.warning(self, tr("dialog.legacy.title"), res.message)
        else:
            QMessageBox.information(self, tr("dialog.legacy.title"), res.message)
        self.refresh()

    def _cached_today_total(self, today, zone=None) -> DayTotal:
        key = (today, day_bounds(today, zone), self.ctrl.store.revision)
        if key != self._today_cache_key or self._today_cache is None:
            self._today_cache = self.ctrl.store.daily(today, zone)
            self._today_cache_key = key
        return self._today_cache

    def _update_tray_tooltip(
        self,
        status_text: str,
        today_total: DayTotal,
        tariff: float,
        live_fresh: bool,
    ):
        if not self.tray:
            return
        lines = [f"Nonius · {status_text}"]
        cost_str = format_cost(today_total.kwh * tariff)
        if live_fresh and self.ctrl.live_power_watts is not None:
            lines.append(
                tr(
                    "tray.tooltip.power_today",
                    watts=self.ctrl.live_power_watts,
                    kwh=today_total.kwh,
                    cost=cost_str,
                )
            )
        else:
            lines.append(tr("tray.tooltip.today", kwh=today_total.kwh, cost=cost_str))
        if live_fresh:
            latest = self.ctrl.ring.latest_readings()
            catalog = self.ctrl.store.load_sensors()
            therm_candidates = []
            for ident, r in latest.items():
                if r.ui_group != "thermals":
                    continue
                meta = catalog.get(ident)
                pinned = meta.pinned if meta else False
                order_key = meta.sensor_key if meta else 999999
                name = meta.display_name if meta else r.label
                therm_candidates.append((0 if pinned else 1, order_key, f"{name} {r.value:.0f}°C"))
            therm_candidates.sort(key=lambda item: (item[0], item[1]))
            therms = [item[2] for item in therm_candidates[:2]]
            if therms:
                lines.append(" · ".join(therms))
        tip = "\n".join(lines)
        if len(tip) > 127:
            tip = tip[:126].rstrip() + "…"
        self.tray.setToolTip(tip)

    def refresh(self):
        try:
            self._refresh()
        except (sqlite3.Error, ValueError) as exc:
            self.notice.setVisible(True)
            self.notice_dismiss_btn.hide()
            self.notice_label.setText(tr("notice.db_read_error", err=exc))
            self.status_dot.set_color(self._palette.sand)
            self.status_label.setText(tr("status.db_error"))

    def _refresh(self):
        now = self.ctrl.clock()
        today = now.date()
        zone = now.tzinfo
        settings = self.ctrl.store.load_settings()
        if get_language() != self._language:
            set_language(self._language)
        live_fresh = self.ctrl.is_live_fresh(now)
        pal = self._palette

        if self.demo:
            status = tr("status.demo", sec=settings.poll_interval_seconds)
            dot_color = pal.ok if live_fresh else pal.sand
        elif self.ctrl.connected and live_fresh:
            status = tr("status.aida64", sec=settings.poll_interval_seconds)
            dot_color = pal.ok
        elif self.ctrl.connected:
            status = tr("status.aida64_waiting")
            dot_color = pal.sand
        else:
            status = tr("status.disconnected")
            dot_color = pal.hd_dim

        visible = self.isVisible() and not self.isMinimized()
        today_total: DayTotal | None = None
        if self.tray is not None:
            today_total = self._cached_today_total(today, zone)
            self._update_tray_tooltip(status, today_total, settings.tariff, live_fresh)

        if not visible:
            return

        if today_total is None:
            today_total = self._cached_today_total(today, zone)

        self.status_dot.set_color(dot_color)
        self.status_label.setText(status)
        self.status_label.setToolTip(self.ctrl.error or self.ctrl.energy_error)

        rev = self.ctrl.store.revision
        if rev != self._size_cache_rev:
            self._size_cache_str = tr("db.size", size=format_bytes(self.ctrl.store.db_size_bytes()))
            self._size_cache_rev = rev
        self.db_size_label.setText(self._size_cache_str)

        notice_text = self.ctrl.error
        notice_dismissible = False
        if (
            not notice_text
            and self.migration_result
            and self.migration_result.status == "locked"
            and not self._migration_notice_dismissed
        ):
            notice_text = self.migration_result.message
            notice_dismissible = True
        self.notice.setVisible(bool(notice_text))
        self.notice_dismiss_btn.setVisible(notice_dismissible)
        self.notice_label.setText(notice_text)

        if self.ctrl.last_snapshot_at is not None:
            self.footer_updated_label.setText(
                tr(
                    "footer.updated",
                    time=f"{self.ctrl.last_snapshot_at:%H:%M:%S}",
                    version=__version__,
                )
            )
        else:
            self.footer_updated_label.setText(tr("footer.waiting", version=__version__))

        idx = self.pages.currentIndex()
        if idx == 0:
            self.monitor_page.refresh_view(now, settings, today_total)
        elif idx == 1:
            self.sensors_page.refresh_sensors()
        else:
            self.settings_page.refresh_info(migration_result=self.migration_result)

    def start_export_dialog(self, kwargs: dict):
        if self._export_worker is not None and self._export_worker.isRunning():
            QMessageBox.information(
                self,
                tr("dialog.export.in_progress.title"),
                tr("dialog.export.in_progress.body"),
            )
            return
        if self.export_dialog is not None:
            self.export_dialog.raise_()
            self.export_dialog.activateWindow()
            return
        self._pending_export_kwargs = kwargs
        fmt = kwargs.get("fmt", "csv")
        res = kwargs.get("resolution", "1m")
        ext = "json" if fmt == "json" else "csv"
        name_filter = (
            tr("dialog.export.filter_json") if ext == "json" else tr("dialog.export.filter_csv")
        )
        prefix = "Nonius-energy" if res == "daily" else "Nonius-telemetry"

        dialog = QFileDialog(self, tr("dialog.export.title"))
        # Native Windows save dialogs block QTimers and live polling.
        dialog.setOption(QFileDialog.Option.DontUseNativeDialog, True)
        dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
        dialog.setNameFilter(name_filter)
        dialog.setDefaultSuffix(ext)
        dialog.selectFile(str(Path.home() / f"{prefix}-{self.ctrl.clock():%Y%m%d}.{ext}"))
        dialog.fileSelected.connect(self._launch_export_worker)
        dialog.finished.connect(self._close_export_dialog)
        self.export_dialog = dialog
        dialog.open()

    def _close_export_dialog(self, _result):
        if self.export_dialog is not None:
            self.export_dialog.deleteLater()
            self.export_dialog = None

    def _launch_export_worker(self, path_str: str):
        if not self._pending_export_kwargs:
            return
        kwargs = dict(self._pending_export_kwargs)
        self._pending_export_kwargs = None
        worker = ExportWorker(self.ctrl.store.path, Path(path_str), kwargs, self)
        worker.completed.connect(self._on_export_completed)
        worker.failed.connect(self._on_export_failed)
        worker.finished.connect(worker.deleteLater)
        self._export_worker = worker
        worker.start()

    def _on_export_completed(self, out_path: str, row_count: int):
        if self._export_worker is None or self.quitting:
            return
        self._export_worker = None
        QMessageBox.information(
            self,
            tr("dialog.export.complete.title"),
            tr("dialog.export.complete.body", count=row_count, path=out_path),
        )

    def _on_export_failed(self, error_msg: str):
        if self._export_worker is None or self.quitting:
            return
        self._export_worker = None
        QMessageBox.warning(self, tr("dialog.export.failed.title"), error_msg)
