import importlib.util
import sqlite3
import time
from datetime import datetime, timedelta
from email.utils import parseaddr
from importlib.metadata import metadata

import pytest
from PySide6.QtCore import QDate, QEvent, Qt
from PySide6.QtGui import QTextDocument
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QMessageBox,
    QPushButton,
    QSystemTrayIcon,
)

from nonius import __version__
from nonius.aida64 import SensorReading
from nonius.brand import AUTHOR_NAME, CONTACT_EMAIL
from nonius.controller import Controller, Snapshot
from nonius.demo import DemoSource
from nonius.domains import TOTAL_POWER_KEY, TOTAL_POWER_SENSOR_ID
from nonius.exporter import ExportWorker
from nonius.migration import MigrationResult
from nonius.ring_buffer import MinuteAggregate
from nonius.storage import Settings, Store, day_bounds
from nonius.ui import MainWindow
from nonius.ui.theme import format_tariff


@pytest.fixture
def window(qtbot, qapp, tmp_path, monkeypatch):
    qapp.setStyle("Fusion")
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: False)
    store = Store(tmp_path / "demo.sqlite3")
    source = DemoSource(store, sparse=False)
    ctrl = Controller(store, source, source.clock)
    source.seed_ring_buffer(ctrl.ring, minutes=60)
    result = MainWindow(ctrl, demo=True)
    qtbot.addWidget(result, before_close_func=lambda widget: setattr(widget, "quitting", True))
    result.show()
    with qtbot.waitSignal(ctrl.updated, timeout=5000):
        ctrl.start()
    yield result
    result.settings_page.dirty = False
    result.sensors_page.dirty = False
    result.quitting = True
    ctrl.stop()
    result.close()
    store.close()


def test_paradigm_a_chrome_and_retired_history_module(window):
    assert importlib.util.find_spec("nonius.ui.history_page") is None
    assert [btn.text() for btn in window.nav_buttons] == ["Monitor", "Sensors", "Settings"]
    assert window.pages.count() == 3
    assert window.pages.currentIndex() == 0

    mon = window.monitor_page
    assert mon.active_domain == "overview"
    assert mon.range_mode == "1h"
    assert mon.overview_sundial.energy_label.text() != "—"
    assert any(slot > 0 for slot in mon.overview_sundial.slots)
    assert mon._sidebar_mini_dial is not None
    assert any(slot > 0 for slot in mon._sidebar_mini_dial.slots)
    assert {"overview", "cpu", "gpu", "storage", "fans", "memory", "power"} <= set(
        mon._sidebar_cards
    )


def test_master_detail_navigation_presets_pin_and_in_place_updates(window, qtbot):
    window.ctrl.stop()
    mon = window.monitor_page
    cards_before = dict(mon._sidebar_cards)

    # Live 2 s tick on Overview executes 0 SQL and updates sidebar cards in place (no teardown).
    now = window.ctrl.clock() + timedelta(seconds=2)
    elapsed = window.ctrl.elapsed_clock() + 2.0
    window.ctrl.clock = lambda: now
    window.ctrl.elapsed_clock = lambda: elapsed
    queries: list[str] = []
    window.ctrl.store.db.set_trace_callback(queries.append)
    window.ctrl.receive(
        Snapshot(
            [
                SensorReading("temp", "TCPUPKG", "CPU Package", 81.4, "°C", "thermals"),
                SensorReading("temp", "TGPU1DIO", "GPU1 Diode", 67.9, "°C", "thermals"),
                SensorReading("fan", "FCPU", "CPU Fan", 3314.0, "RPM", "fans"),
                SensorReading("pwr", "PCPUPKG", "CPU Package", 56.3, "W", "power"),
                SensorReading("pwr", "PGPU1", "GPU1 Power", 115.1, "W", "power"),
            ],
            "",
            now,
            elapsed,
            window.ctrl.generation,
        )
    )
    window.ctrl.store.db.set_trace_callback(None)
    assert queries == []
    assert all(mon._sidebar_cards[k] is cards_before[k] for k in cards_before)

    # Switch to CPU subsystem via Master Sidebar click.
    qtbot.mouseClick(mon._sidebar_cards["cpu"], Qt.MouseButton.LeftButton)
    assert mon.active_domain == "cpu"
    assert mon.lower_stack.currentIndex() == 1
    assert mon.sensor_table.rowCount() >= 4

    # Presets: All Cores, Select All, Clear, Defaults.
    mon._apply_domain_preset("cpu", "all-cores")
    assert len(mon._domain_plots["cpu"]) >= 4
    mon._apply_domain_preset("cpu", "clear")
    assert len(mon._domain_plots["cpu"]) == 0
    assert not mon.export_csv_btn.isEnabled()
    assert not mon.export_json_btn.isEnabled()
    mon._apply_domain_preset("cpu", "defaults")
    assert len(mon._domain_plots["cpu"]) >= 1
    assert mon.export_csv_btn.isEnabled()

    # Toggling a sensor Plot checkbox updates in-place; instant Pin ★ persists to DB.
    first_meta = mon._table_metas[0]
    orig_pin = first_meta.pinned
    pin_btn = mon.sensor_table.cellWidget(0, 1)
    assert isinstance(pin_btn, QPushButton)
    qtbot.mouseClick(pin_btn, Qt.MouseButton.LeftButton)
    reloaded = window.ctrl.store.load_sensors()[first_meta.identity]
    assert reloaded.pinned is (not orig_pin)

    # In-place live tick on CPU subsystem keeps identical QTableWidgetItem instances & 0 SQL.
    first_live_item = mon.sensor_table.item(0, 4)
    now2 = now + timedelta(seconds=2)
    elapsed2 = elapsed + 2.0
    window.ctrl.clock = lambda: now2
    window.ctrl.elapsed_clock = lambda: elapsed2
    queries.clear()
    window.ctrl.store.db.set_trace_callback(queries.append)
    window.ctrl.receive(
        Snapshot(
            [
                SensorReading("temp", "TCPUPKG", "CPU Package", 82.6, "°C", "thermals"),
                SensorReading("pwr", "PCPUPKG", "CPU Package", 56.5, "W", "power"),
                SensorReading("pwr", "PGPU1", "GPU1 Power", 115.0, "W", "power"),
            ],
            "",
            now2,
            elapsed2,
            window.ctrl.generation,
        )
    )
    window.ctrl.store.db.set_trace_callback(None)
    assert queries == []
    assert mon.sensor_table.item(0, 4) is first_live_item


def test_overview_more_menu_and_total_power_export(window, qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)
    mon = window.monitor_page
    mon.select_domain("overview")
    assert TOTAL_POWER_KEY in mon._overview_keys
    assert hasattr(mon, "more_sensors_btn")
    assert mon.more_sensors_btn.menu() is not None

    # Add an extra cross-hardware sensor (e.g., NVMe storage temp) to Overview plot.
    catalog = window.ctrl.store.load_sensors()
    hdd_key = catalog[("temp", "THDD1")].sensor_key
    mon._set_overview_key(hdd_key, True)
    assert hdd_key in mon._overview_keys
    assert len(mon.charts.tracks) >= 2

    # Export CSV from Overview live window -> includes TOTAL_PWR synthesized series.
    out = tmp_path / "overview-live.csv"
    mon._emit_export("csv")
    dialog = window.export_dialog
    assert dialog is not None
    assert dialog.testOption(QFileDialog.Option.DontUseNativeDialog)
    dialog.selectFile(str(out))
    dialog.accept()
    qtbot.waitUntil(lambda: out.exists() and out.stat().st_size > 0, timeout=5000)
    text = out.read_text(encoding="utf-8-sig")
    assert TOTAL_POWER_SENSOR_ID in text
    assert "THDD1" in text


def test_power_energy_domain_formula_sundial_ledger_and_edit_rails(window, qtbot):
    mon = window.monitor_page
    qtbot.mouseClick(mon._sidebar_cards["power"], Qt.MouseButton.LeftButton)
    assert mon.active_domain == "power"
    assert mon.lower_stack.currentIndex() == 2
    assert mon.formula_frame.isVisible()
    assert "Energy Formula:" in mon.formula_label.text()
    assert mon.power_sundial.energy_label.text() != "—"
    assert any(slot > 0 for slot in mon.power_sundial.slots)
    assert mon.ledger_table.rowCount() == 30

    # Switch 7d / 30d DailyBars toggle.
    qtbot.mouseClick(mon.period_buttons[1], Qt.MouseButton.LeftButton)
    assert mon.bar_period == 30
    qtbot.mouseClick(mon.period_buttons[0], Qt.MouseButton.LeftButton)
    assert mon.bar_period == 7

    # Clicking a 30-day ledger row jumps timeline directly to Custom for that day.
    target_date_text = mon.ledger_table.item(1, 0).text()
    mon._on_ledger_row_clicked(mon.ledger_table.item(1, 0))
    assert mon.range_mode == "custom"
    assert mon.custom_day.isoformat() == target_date_text

    # Clicking "Edit energy rails ->" jumps to Sensors tab pre-filtered to Power.
    qtbot.mouseClick(mon.edit_rails_btn, Qt.MouseButton.LeftButton)
    assert window.pages.currentIndex() == 1
    assert window.sensors_page.filter_group == "power"
    assert all(m.ui_group == "power" for m in window.sensors_page._row_metas)


def test_continuous_timeline_ranges_15m_archive_day_stepper_zoom_and_archived_export(
    window, qtbot, tmp_path, monkeypatch
):
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)
    mon = window.monitor_page
    mon.select_domain("cpu")
    assert mon.date_edit.minimumDate() == QDate(2000, 1, 1)

    mon.set_range_mode("15m")
    assert not mon.envelope_btn.isEnabled()
    assert "live RAM" in mon.res_badge.text()

    mon.set_range_mode("30d")
    assert mon.envelope_btn.isEnabled()
    assert "15m archive" in mon.res_badge.text()
    assert mon.sensor_table.rowCount() >= 1
    assert any(
        mon.sensor_table.item(r, 7).text() == "— (15m)" for r in range(mon.sensor_table.rowCount())
    )

    # Today mode reports 1m-P95 and preserves zoom across 60s store revision bump.
    mon.set_range_mode("today")
    assert "1m-P95" in mon.res_badge.text()
    span = mon.charts.full_end - mon.charts.full_start
    mon.charts.view_start = mon.charts.full_start + span * 0.25
    mon.charts.view_end = mon.charts.full_start + span * 0.75
    assert mon.charts.is_zoomed
    now_ts = int(window.ctrl.clock().timestamp())
    window.ctrl.store.flush_rollups(
        [
            MinuteAggregate(
                ("temp", "TCPUPKG"), ((now_ts - 180) // 60) * 60, 50.0, 60.0, 1650.0, 30, 59.0
            )
        ],
        now_ts=now_ts,
    )
    window.refresh()
    assert mon.charts.is_zoomed

    # Day stepper ◀ / ▶ steps custom_day and clamps to today.
    today = window.ctrl.clock().date()
    mon.open_day(today)
    mon.step_day(-1)
    assert mon.custom_day == today - timedelta(days=1)
    assert mon.range_mode == "custom"
    mon.step_day(1)
    assert mon.custom_day == today

    # Archived custom day (rollup_15m only, 45 days ago) exports non-zero CSV rows.
    cpu_key = window.ctrl.store.load_sensors()[("temp", "TCPUPKG")].sensor_key
    archived_day = today - timedelta(days=45)
    low, _ = day_bounds(archived_day, window.ctrl.clock().tzinfo)
    b15 = (int(low) // 900 + 4) * 900
    with window.ctrl.store.db:
        window.ctrl.store.db.execute(
            "INSERT OR REPLACE INTO rollup_15m VALUES (?, ?, 42.0, 68.0, 24000.0, 450)",
            (cpu_key, b15),
        )
    mon.open_day(archived_day)
    out = tmp_path / "archived-custom.csv"
    mon._emit_export("csv")
    dialog = window.export_dialog
    assert dialog is not None
    dialog.selectFile(str(out))
    dialog.accept()
    qtbot.waitUntil(lambda: out.exists() and out.stat().st_size > 0, timeout=5000)
    lines = out.read_text(encoding="utf-8-sig").splitlines()
    assert len(lines) >= 2
    assert "P95_Archived" in lines[0]


def test_sparse_sidebar_hides_empty_domains_and_onboarding_dismiss_persists(
    qtbot, tmp_path, monkeypatch
):
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: False)
    store = Store(tmp_path / "sparse.sqlite3")
    source = DemoSource(store, sparse=True)
    ctrl = Controller(store, source, source.clock)
    source.seed_ring_buffer(ctrl.ring, minutes=15)
    win = MainWindow(ctrl, demo=True)
    qtbot.addWidget(win)
    try:
        win.show()
        ctrl.receive(
            Snapshot(source.read(), "", ctrl.clock(), ctrl.elapsed_clock(), ctrl.generation)
        )
        mon = win.monitor_page
        assert "fans" not in mon._sidebar_cards
        assert "memory" not in mon._sidebar_cards
        assert {"overview", "cpu", "gpu", "storage", "power"} <= set(mon._sidebar_cards)
        assert mon._sidebar_onboard is not None
        assert mon._sidebar_onboard.isVisible()
        assert not mon._sidebar_onboard.steps_wrap.isVisible()

        qtbot.mouseClick(mon._sidebar_onboard.toggle_btn, Qt.MouseButton.LeftButton)
        assert mon._sidebar_onboard.steps_wrap.isVisible()

        qtbot.mouseClick(mon._sidebar_onboard.dismiss_btn, Qt.MouseButton.LeftButton)
        assert not mon._sidebar_onboard.isVisible()
        assert store.load_settings().onboarding_dismissed is True

        win.show_page(1)
        assert not win.sensors_page.onboarding.isVisible()
    finally:
        win.quitting = True
        ctrl.stop()
        win.close()
        store.close()


def test_read_failure_and_stale_live_reading(window):
    mon = window.monitor_page
    total = mon.overview_sundial.energy_label.text()
    window.ctrl.receive(
        Snapshot(
            [],
            "AIDA64 shared memory not found.",
            window.ctrl.clock(),
            window.ctrl.elapsed_clock(),
            window.ctrl.generation,
        )
    )
    assert mon.overview_sundial.energy_label.text() == total
    assert window.notice.isVisible()
    assert "AIDA64" in window.notice_label.text()
    assert "— W" in mon._sidebar_cards["power"].primary_lbl.text()

    # Stale reading (>90s old) also drops live watts.
    then = window.ctrl.clock()
    window.ctrl.clock = lambda: then + timedelta(seconds=95)
    window.refresh()
    assert "— W" in mon._sidebar_cards["power"].primary_lbl.text()


def test_decoupled_unselected_power_still_shows_live_thermals(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: False)
    store = Store(tmp_path / "unconfigured.sqlite3")
    ctrl = Controller(store, None)
    win = MainWindow(ctrl)
    qtbot.addWidget(win)
    try:
        win.show()
        ctrl.receive(
            Snapshot(
                [
                    SensorReading("temp", "TCPUPKG", "CPU Package", 64.0, "°C", "thermals"),
                    SensorReading("pwr", "PCPUPKG", "CPU Package", 40.0, "W", "power"),
                ],
                "",
                ctrl.clock(),
                ctrl.elapsed_clock(),
                ctrl.generation,
            )
        )
        assert win.monitor_page.overview_sundial.energy_label.text() == "—"
        assert "Sensors" in win.monitor_page.ov_recorded_label.text()
        win.select_domain("power")
        assert win.monitor_page.energy_notice.isVisible()
        assert "Sensors" in win.monitor_page.energy_notice.text()
    finally:
        win.quitting = True
        ctrl.stop()
        win.close()
        store.close()


@pytest.mark.parametrize("width,height", [(1024, 740), (1280, 860), (1600, 1000)])
def test_all_pages_render_at_supported_sizes(window, qtbot, width, height):
    window.resize(width, height)
    # Monitor domains (Overview, CPU, Power & Energy)
    window.show_page(0)
    for domain in ("overview", "cpu", "power"):
        window.select_domain(domain)
        qtbot.wait(10)
        image = window.grab().toImage()
        assert not image.isNull()
        assert window.monitor_page.sidebar_scroll.horizontalScrollBar().maximum() == 0
        assert window.monitor_page.detail_scroll.horizontalScrollBar().maximum() == 0
    # Sensors & Settings pages
    for index in (1, 2):
        window.show_page(index)
        qtbot.wait(10)
        image = window.grab().toImage()
        assert not image.isNull()
        scroll = window.pages.currentWidget()
        assert scroll.horizontalScrollBar().maximum() == 0


def test_hidden_refresh_executes_zero_sql_statements(window):
    store = window.ctrl.store
    window.refresh()
    window.hide()
    queries = []
    store.db.set_trace_callback(queries.append)
    for _ in range(3):
        window.refresh()
    store.db.set_trace_callback(None)
    assert queries == []


def test_export_dialog_uses_non_native_dialog_and_runs_background_worker(
    window, qtbot, tmp_path, monkeypatch
):
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)
    out = tmp_path / "daily-export.csv"
    window.start_export_dialog(
        {
            "fmt": "csv",
            "resolution": "daily",
            "sensor_keys": [],
            "start_ts": 0.0,
            "end_ts": 0.0,
            "tariff": 0.6,
            "end_day": window.ctrl.clock().date(),
        }
    )
    dialog = window.export_dialog
    assert dialog is not None
    assert dialog.testOption(QFileDialog.Option.DontUseNativeDialog)
    dialog.selectFile(str(out))
    dialog.accept()
    qtbot.waitUntil(lambda: out.exists() and out.stat().st_size > 0, timeout=5000)
    assert out.read_bytes().startswith(b"\xef\xbb\xbf")


def test_database_read_failure_is_visible_and_recoverable(window, monkeypatch):
    original = window.ctrl.store.daily

    def fail(*args, **kwargs):
        raise sqlite3.DatabaseError("simulated disk error")

    window._today_cache_key = None
    monkeypatch.setattr(window.ctrl.store, "daily", fail)
    window.refresh()
    assert "simulated disk error" in window.notice_label.text()
    monkeypatch.setattr(window.ctrl.store, "daily", original)
    window.refresh()
    assert "simulated disk error" not in window.notice_label.text()


class _FakeTray:
    def __init__(self):
        self.tooltip = ""
        self.messages: list[tuple[str, str]] = []

    def setToolTip(self, text: str):
        self.tooltip = text

    def showMessage(self, title: str, message: str):
        self.messages.append((title, message))


def test_minimized_window_skips_refresh_and_hidden_post_flush_uses_zero_sql(window):
    store = window.ctrl.store
    window.refresh()
    before_footer = window.footer_updated_label.text()

    window.showMinimized()
    window.ctrl.last_snapshot_at = window.ctrl.clock() + timedelta(seconds=30)
    queries: list[str] = []
    store.db.set_trace_callback(queries.append)
    window.refresh()
    store.db.set_trace_callback(None)
    assert queries == []
    assert window.footer_updated_label.text() == before_footer

    window.hide()
    now_ts = int(window.ctrl.clock().timestamp())
    bucket_ts = ((now_ts - 120) // 60) * 60
    store.flush_rollups(
        [MinuteAggregate(("temp", "TCPUPKG"), bucket_ts, 60.0, 75.0, 2000.0, 30, 73.0)],
        now_ts=now_ts,
    )
    queries.clear()
    store.db.set_trace_callback(queries.append)
    window.refresh()
    store.db.set_trace_callback(None)
    assert queries == []

    window.showNormal()
    QApplication.sendEvent(window, QEvent(QEvent.Type.WindowStateChange))
    assert window.footer_updated_label.text() != before_footer


def test_sleeping_sensor_clears_monitor_sensors_and_tray(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: False)
    store = Store(tmp_path / "sleep.sqlite3")
    store.save_settings(Settings(energy_sensor_ids=("PGPU1",)))
    wall = datetime(2026, 12, 27, 18, 42, 0).astimezone()
    mono = 100.0
    ctrl = Controller(store, None, lambda: wall, lambda: mono)
    win = MainWindow(ctrl)
    fake_tray = _FakeTray()
    win.tray = fake_tray
    qtbot.addWidget(win)
    try:
        win.show()
        ctrl.receive(
            Snapshot(
                [
                    SensorReading("temp", "TCPUPKG", "CPU Package", 72.0, "°C", "thermals"),
                    SensorReading("temp", "TGPU1DIO", "GPU1 Diode", 65.0, "°C", "thermals"),
                    SensorReading("pwr", "PGPU1", "GPU1 Power", 95.0, "W", "power"),
                ],
                "",
                wall,
                mono,
                ctrl.generation,
            )
        )
        assert "CPU Package 72°C" in fake_tray.tooltip
        assert "GPU1 Diode 65°C" in fake_tray.tooltip
        assert len(fake_tray.tooltip) <= 127

        # Custom alias shows in tray tooltip and clamps to <= 127 chars.
        catalog = store.load_sensors()
        cpu_key = catalog[("temp", "TCPUPKG")].sensor_key
        store.update_sensor_preferences([(cpu_key, True, True, "Ryzen Package " + "X" * 120)])
        win.refresh()
        assert "Ryzen Package" in fake_tray.tooltip
        assert len(fake_tray.tooltip) <= 127

        # Snapshot 2: GPU sleeps (omitted), CPU remains live.
        wall = wall + timedelta(seconds=2)
        mono += 2.0
        ctrl.receive(
            Snapshot(
                [SensorReading("temp", "TCPUPKG", "CPU Package", 74.0, "°C", "thermals")],
                "",
                wall,
                mono,
                ctrl.generation,
            )
        )
        assert "GPU1 Diode" not in fake_tray.tooltip

        # Monitor GPU subsystem clears vanished GPU sensors to "—".
        win.select_domain("gpu")
        gpu_live = {
            meta.sensor_id: win.monitor_page.sensor_table.item(i, 4).text()
            for i, meta in enumerate(win.monitor_page._table_metas)
        }
        assert gpu_live["TGPU1DIO"] == "—"
        assert gpu_live["PGPU1"] == "—"

        # SensorsPage marks vanished GPU sensors as Sleeping with "—" (cols 6 & 7).
        win.show_page(1)
        sp = win.sensors_page
        statuses = {
            meta.sensor_id: (sp.table.item(i, 6).text(), sp.table.item(i, 7).text())
            for i, meta in enumerate(sp._row_metas)
        }
        assert statuses["TCPUPKG"] == ("Live", "74 °C")
        assert statuses["TGPU1DIO"] == ("Sleeping", "—")
        assert statuses["PGPU1"] == ("Sleeping", "—")

        # Stale clock drops live power and temps from tray tooltip.
        wall = wall + timedelta(seconds=100)
        mono += 100.0
        win.refresh()
        assert "Ryzen Package" not in fake_tray.tooltip
        assert "Power:" not in fake_tray.tooltip
    finally:
        win.quitting = True
        ctrl.stop()
        win.close()
        store.close()


def test_sensors_page_formula_bar_double_count_warning_subsystem_and_filters(window, qtbot):
    window.show_page(1)
    page = window.sensors_page
    initial_count = page.table.rowCount()
    assert initial_count >= 10
    assert page._filter_buttons[0].text() == f"All ({initial_count})"
    assert page.table.columnCount() == 8
    assert page.formula_frame.isVisible()
    assert "Energy Formula:" in page.formula_label.text()
    assert not page.double_count_label.isVisible()

    # Check Subsystem column populated for first row.
    assert page.table.item(0, 4).text() != ""

    # Discovering a new sensor updates "All (N)" button text; checking PCPUPKG + PCPUIAC warns.
    window.ctrl.store.upsert_sensors(
        [SensorReading("temp", "TVRM_NEW", "VRM New", 50.0, "°C", "thermals")],
        int(window.ctrl.clock().timestamp()),
    )
    page.refresh_sensors()
    assert page._filter_buttons[0].text() == f"All ({initial_count + 1})"
    page.filter_by_category("power")
    assert all(m.ui_group == "power" for m in page._row_metas)
    for i, m in enumerate(page._row_metas):
        if m.sensor_id in ("PCPUPKG", "PCPUIAC"):
            page.table.item(i, 2).setCheckState(Qt.CheckState.Checked)
    assert page.double_count_label.isVisible()
    assert "Double-counting" in page.double_count_label.text()
    page.reload()
    assert not page.double_count_label.isVisible()

    # Search filtering & empty state.
    page.filter_by_category("all")
    page.search_edit.setText("GPU1")
    assert 0 < page.table.rowCount() < initial_count + 1
    page.search_edit.setText("__no_sensor_matches_this__")
    assert not page.table.isVisible()
    assert page.empty_label.isVisible()
    page.search_edit.setText("")
    assert page.table.isVisible()

    # Edit alias, verify unsaved draft survives live refresh, save, then clear back to "".
    orig_label = page._row_metas[0].label
    page.table.item(0, 3).setText("My CPU Temp")
    assert page.dirty
    window.refresh()
    assert page.table.item(0, 3).text() == "My CPU Temp"
    qtbot.mouseClick(page.save_button, Qt.MouseButton.LeftButton)
    assert not page.dirty
    assert page.table.item(0, 3).text() == "My CPU Temp"
    page.table.item(0, 3).setText("")
    assert page.table.item(0, 3).text() == orig_label
    qtbot.mouseClick(page.save_button, Qt.MouseButton.LeftButton)
    assert window.ctrl.store.load_sensors()[page._row_metas[0].identity].alias == ""


def test_settings_author_matches_package_metadata(window):
    assert (AUTHOR_NAME, CONTACT_EMAIL) == ("zhang.xijue", "zhang.xijue@u.nus.edu")
    assert parseaddr(metadata("nonius")["Author-email"]) == (AUTHOR_NAME, CONTACT_EMAIL)
    assert metadata("nonius")["Version"] == __version__
    author = window.settings_page.author_label
    document = QTextDocument()
    document.setHtml(author.text())
    assert document.toPlainText() == (
        f"Nonius v{__version__} · Have a problem? Contact {CONTACT_EMAIL}"
    )
    assert f'href="mailto:{CONTACT_EMAIL}"' in author.text()
    assert author.openExternalLinks()


def test_settings_page_streamlined_controls_revert_legacy_import_and_quit_prompt(
    qtbot, tmp_path, monkeypatch
):
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: False)
    store = Store(tmp_path / "settings.sqlite3")
    ctrl = Controller(store, None)

    # 1) Clean install (status="not_found") must NOT show Import Legacy Data button.
    not_found = MigrationResult("not_found", "No legacy Powerlog database found.")
    win_clean = MainWindow(ctrl, demo=False, migration_result=not_found, allow_legacy_import=True)
    qtbot.addWidget(win_clean)
    try:
        win_clean.show()
        win_clean.show_page(2)
        assert not win_clean.settings_page.import_legacy_btn.isVisible()
    finally:
        win_clean.quitting = True
        win_clean.close()

    # 2) Locked legacy import: notice bar is dismissible, button visible & survives Revert.
    locked = MigrationResult("locked", "Powerlog is currently running.")
    win = MainWindow(ctrl, demo=False, migration_result=locked, allow_legacy_import=True)
    qtbot.addWidget(win)
    try:
        win.show()
        ctrl.error = ""
        win.refresh()
        assert win.notice.isVisible()
        assert win.notice_dismiss_btn.isVisible()
        qtbot.mouseClick(win.notice_dismiss_btn, Qt.MouseButton.LeftButton)
        assert not win.notice.isVisible()

        win.show_page(2)
        sp = win.settings_page
        assert sp.import_legacy_btn.isVisible()

        # Verify removed controls stay absent: NO In-Memory High-Res Window & NO Auto-Start.
        assert not hasattr(sp, "ring_combo")
        checkbox_texts = [cb.text().lower() for cb in sp.findChildren(QCheckBox)]
        assert not any("start" in t and "windows" in t for t in checkbox_texts)

        # Revert restores draft values without hiding the legacy import button.
        sp.tariff.setValue(0.91)
        sp.reload()
        assert sp.tariff.value() == pytest.approx(0.6)
        assert sp.import_legacy_btn.isVisible()

        # Failed/locked manual import preserves unsaved Settings draft.
        sp.tariff.setValue(0.91)
        monkeypatch.setattr(QMessageBox, "warning", lambda *args: None)
        monkeypatch.setattr(QMessageBox, "information", lambda *args: None)
        monkeypatch.setattr(
            "nonius.ui.main_window.migrate_from_powerlog",
            lambda _store, allow_merge=False: MigrationResult("locked", "Powerlog still running."),
        )
        win._run_manual_legacy_import()
        assert sp.dirty
        assert sp.tariff.value() == pytest.approx(0.91)

        # Successful manual import applies settings, reloads Settings/Sensors, and hides button.
        def fake_complete(target_store, allow_merge=False):
            assert allow_merge is True
            target_store.save_settings(Settings(tariff=0.77, overhead_watts=12.5))
            target_store.set_meta(
                "legacy_migration",
                {"status": "completed", "imported_samples": 10, "imported_intervals": 9},
            )
            return MigrationResult("completed", "Imported 10 samples.", 10, 9)

        monkeypatch.setattr("nonius.ui.main_window.migrate_from_powerlog", fake_complete)
        win._run_manual_legacy_import()
        assert not sp.dirty
        assert sp.tariff.value() == pytest.approx(0.77)
        assert not sp.import_legacy_btn.isVisible()

        # Save all settings controls & verify ring_window_minutes stays 60.
        sp.poll_combo.setCurrentIndex(sp.poll_combo.findData(5))
        sp.retention_combo.setCurrentIndex(sp.retention_combo.findData(14))
        sp.temp_unit_combo.setCurrentIndex(sp.temp_unit_combo.findData("F"))
        sp.tariff.setValue(0.5683)
        sp.overhead.setValue(25.0)
        sp.tray_check.setChecked(False)
        qtbot.mouseClick(sp.save_button, Qt.MouseButton.LeftButton)
        saved = store.load_settings()
        assert saved.poll_interval_seconds == 5
        assert saved.ring_window_minutes == 60
        assert saved.retention_days_1m == 14
        assert saved.source_temp_unit == "F"
        assert saved.close_to_tray is False
        assert saved.tariff == pytest.approx(0.5683)
        assert saved.overhead_watts == pytest.approx(25.0)
        assert format_tariff(0.5683) == "0.5683 RMB / kWh"
        assert format_tariff(0.6) == "0.60 RMB / kWh"

        # quit_app switches to dirty Settings tab (index 2), names it, honors Cancel.
        win.show_page(0)
        sp.overhead.setValue(33.0)
        assert sp.dirty
        prompts: list[str] = []

        def cancel_prompt(_parent, _title, text, *_args):
            prompts.append(text)
            return QMessageBox.StandardButton.Cancel

        monkeypatch.setattr(QMessageBox, "question", cancel_prompt)
        win.quit_app()
        assert win.pages.currentIndex() == 2
        assert prompts and "Settings" in prompts[-1]
        assert not win.quitting

        # Verify stop_background_work cleanly interrupts and joins a running ExportWorker.
        def slow_export(*_args, cancel_check=None, **_kwargs):
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if cancel_check and cancel_check():
                    raise RuntimeError("cancelled")
                time.sleep(0.02)
            return 0

        monkeypatch.setattr("nonius.exporter.export_telemetry_file", slow_export)
        worker = ExportWorker(store.path, tmp_path / "cancel.csv", {}, win)
        win._export_worker = worker
        worker.start()
        qtbot.waitUntil(worker.isRunning, timeout=2000)
        win.stop_background_work()
        assert not worker.isRunning()
        assert win._export_worker is None
    finally:
        win.quitting = True
        ctrl.stop()
        win.close()
        store.close()


def test_demo_settings_sanitizes_database_path_chevrons_and_close_to_tray(window, monkeypatch):
    window.show_page(2)
    sp = window.settings_page
    assert "Demo session (temporary database)" in sp.path_label.text()

    # All 3 Settings combo boxes and 2 stepper spinboxes paint visible right-side vector chevrons.
    for widget in (
        sp.poll_combo,
        sp.retention_combo,
        sp.temp_unit_combo,
        sp.tariff,
        sp.overhead,
    ):
        img = widget.grab().toImage()
        bg = img.pixelColor(img.width() // 2, 2)
        dark_pixels = sum(
            1
            for x in range(max(0, img.width() - 22), max(0, img.width() - 6))
            for y in range(4, max(4, img.height() - 4))
            if img.pixelColor(x, y).lightness() < bg.lightness() - 30
        )
        assert dark_pixels >= 8

    fake_tray = _FakeTray()
    window.tray = fake_tray
    window.ctrl.store.save_settings(Settings(close_to_tray=True))
    window.close()
    assert not window.isVisible()
    assert not window.quitting
    assert len(fake_tray.messages) == 1

    window.show()
    window.ctrl.store.save_settings(Settings(close_to_tray=False))
    monkeypatch.setattr(QApplication, "quit", lambda: None)
    window.close()
    assert window.quitting


def test_theme_toggle_switches_between_inkhead_light_and_night_fog_dark(window, qtbot):
    # Default theme is A6 Inkhead (light).
    assert window.theme_name == "light"
    assert window.ctrl.store.load_settings().theme == "light"
    assert not window.settings_page.dark_theme_check.isChecked()

    # Clicking header theme toggle switches to A5 Night Fog (dark) and persists immediately.
    qtbot.mouseClick(window.theme_btn, Qt.MouseButton.LeftButton)
    assert window.theme_name == "dark"
    assert window.ctrl.store.load_settings().theme == "dark"
    assert window.settings_page.dark_theme_check.isChecked()
    assert not window.settings_page.dirty
    assert not window.grab().toImage().isNull()

    # Switching back via Settings toggle returns to A6 Inkhead (light).
    window.show_page(2)
    window.settings_page.dark_theme_check.setChecked(False)
    assert window.theme_name == "light"
    assert window.ctrl.store.load_settings().theme == "light"
    assert not window.settings_page.dirty


def test_overview_and_power_surface_clocks_ram_and_battery_sensors(window):
    window.ctrl.stop()
    window.ctrl.stopping = False
    mon = window.monitor_page
    now = window.ctrl.clock() + timedelta(seconds=2)
    elapsed = window.ctrl.elapsed_clock() + 2.0
    window.ctrl.clock = lambda: now
    window.ctrl.elapsed_clock = lambda: elapsed
    window.ctrl.receive(
        Snapshot(
            [
                SensorReading("temp", "TCPUPKG", "CPU Package", 72.0, "°C", "thermals"),
                SensorReading("pwr", "PCPUPKG", "CPU Package", 22.3, "W", "power"),
                SensorReading("sys", "SCPUUTI", "CPU Utilization", 14.0, "%", "clocks"),
                SensorReading("sys", "SCPUCLK", "CPU Clock", 4091.0, "MHz", "clocks"),
                SensorReading("temp", "TGPU1DIO", "GPU1 Diode", 68.0, "°C", "thermals"),
                SensorReading("pwr", "PGPU1", "GPU1", 24.1, "W", "power"),
                SensorReading("sys", "SGPU1UTI", "GPU1 Utilization", 35.0, "%", "clocks"),
                SensorReading("sys", "SMEMUTI", "Memory Utilization", 49.0, "%", "memory"),
                SensorReading("sys", "SUSEDMEM", "Used Memory", 8004.0, "MB", "memory"),
                SensorReading("volt", "VBATT", "Battery", 12.096, "V", "voltages"),
                SensorReading("sys", "SBATTLVL", "Battery Level", 100.0, "%", "system"),
                SensorReading("sys", "SBATTWEARLVL", "Battery Wear Level", 40.0, "%", "system"),
            ],
            "",
            now,
            elapsed,
            window.ctrl.generation,
        )
    )

    # Sidebar surfaces CPU util/clock, Memory %, and Power battery level.
    assert "14 %" in mon._sidebar_cards["cpu"].sub_lbl.text()
    assert "4,091 MHz" in mon._sidebar_cards["cpu"].sub_lbl.text()
    assert "49" in mon._sidebar_cards["memory"].primary_lbl.text()
    assert "7.8" in mon._sidebar_cards["memory"].primary_lbl.text()
    assert "Batt 100%" in mon._sidebar_cards["power"].sub_lbl.text()

    # Overview headlines show RAM & Battery; Compute card shows CPU util/clock and RAM.
    assert len(mon._headline_slots) == 6
    compute_texts = [(k.text(), v.text()) for k, v in mon.ov_compute_rows]
    assert any("4,091" in v and "14" in v for _, v in compute_texts)
    assert any(k == "Memory" and "49" in v and "7.8" in v for k, v in compute_texts)

    # Power & Energy page shows Battery Level in headlines and exposes all battery sensors in chips.
    mon.select_domain("power")
    assert len(mon._headline_slots) == 5
    power_chip_labels = [
        btn.text()
        for btn in mon.chip_bar.findChildren(QPushButton)
        if btn.objectName() == "sensor-chip"
    ]
    assert "Battery Level" in power_chip_labels
    assert "Battery Wear Level" in power_chip_labels
    assert "Battery" in power_chip_labels


def test_language_selector_switches_between_english_and_simplified_chinese(window):
    assert window.language_code == "en"
    assert [btn.text() for btn in window.nav_buttons] == ["Monitor", "Sensors", "Settings"]

    window.show_page(2)
    sp = window.settings_page
    zh_idx = sp.language_combo.findData("zh_CN")
    assert zh_idx >= 0
    sp.language_combo.setCurrentIndex(zh_idx)

    assert window.language_code == "zh_CN"
    assert window.ctrl.store.load_settings().language == "zh_CN"
    assert not sp.dirty
    assert [btn.text() for btn in window.nav_buttons] == ["监控", "传感器", "设置"]
    assert sp.page_title_lbl.text() == "设置"
    assert window.sensors_page.page_title_lbl.text() == "传感器"
    assert window.monitor_page.ov_c1_title.text() == "计算与存储"
    assert "LXGW Neo XiHei" in window.styleSheet()
    assert "font-size: 20px;" in window.styleSheet()

    # Switch back to English and ensure all labels restore cleanly.
    en_idx = sp.language_combo.findData("en")
    assert en_idx >= 0
    sp.language_combo.setCurrentIndex(en_idx)
    assert window.language_code == "en"
    assert window.ctrl.store.load_settings().language == "en"
    assert not sp.dirty
    assert [btn.text() for btn in window.nav_buttons] == ["Monitor", "Sensors", "Settings"]
    assert sp.page_title_lbl.text() == "Settings"
    assert window.monitor_page.ov_c1_title.text() == "Compute & Storage"
    assert "font-size: 21px;" in window.styleSheet()


def test_repolish_widget_tree_forces_style_change_for_identical_qss(qapp):
    from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

    from nonius.ui.theme import repolish_widget_tree

    style_events: list[QEvent.Type] = []

    class ObservedWidget(QWidget):
        def changeEvent(self, event):
            if event.type() == QEvent.Type.StyleChange:
                style_events.append(event.type())
            super().changeEvent(event)

    root = ObservedWidget()
    lay = QVBoxLayout(root)
    rich = QLabel('<b>171.4</b><span style="font-size:16px"> W</span>')
    rich.setStyleSheet("color: #1F2520; font-size: 12px;")
    lay.addWidget(rich)

    qss = "QWidget { font-size: 12px; }"
    root.setStyleSheet(qss)
    style_events.clear()

    # Plain setStyleSheet with identical QSS is a Qt no-op; repolish_widget_tree must force it.
    root.setStyleSheet(qss)
    assert style_events == []

    repolish_widget_tree(root, qss)
    assert len(style_events) >= 1
    assert root.styleSheet() == qss
    assert rich.styleSheet() == "color: #1F2520; font-size: 12px;"
    assert "171.4" in rich.text()


def test_hidden_window_defers_display_resync_until_reveal_with_zero_sql(window, qtbot, monkeypatch):
    window.ctrl.stop()
    resync_calls: list[int] = []
    orig_resync = window.resync_display_metrics

    def spy_resync():
        resync_calls.append(1)
        orig_resync()

    monkeypatch.setattr(window, "resync_display_metrics", spy_resync)

    # Hide to tray and simulate a Windows wake / DPI / display topology change while hidden.
    window.hide()
    QApplication.processEvents()
    queries: list[str] = []
    window.ctrl.store.db.set_trace_callback(queries.append)
    try:
        window.notify_display_metrics_changed()
        QApplication.processEvents()
        assert window._display_metrics_dirty is True
        assert resync_calls == []
        assert queries == []
    finally:
        window.ctrl.store.db.set_trace_callback(None)

    # Revealing the hidden window immediately triggers the deferred DPI/style resync.
    window.reveal()
    QApplication.processEvents()
    assert len(resync_calls) == 1
    assert window._display_metrics_dirty is False
    assert window.monitor_page.overview_sundial.energy_label.styleSheet() != ""


def test_visible_window_debounces_display_events_and_recovers_on_metric_drift(
    window, qtbot, monkeypatch
):
    window.ctrl.stop()
    resync_calls: list[int] = []
    orig_resync = window.resync_display_metrics

    def spy_resync():
        resync_calls.append(1)
        orig_resync()

    monkeypatch.setattr(window, "resync_display_metrics", spy_resync)

    # Burst of display/DPI notifications while visible collapses into a single debounced resync.
    window._display_sync_timer.setInterval(20)
    for _ in range(4):
        QApplication.sendEvent(window, QEvent(QEvent.Type.ScreenChangeInternal))
    qtbot.waitUntil(lambda: len(resync_calls) == 1, timeout=2000)
    assert window._display_metrics_dirty is False

    # Even without an explicit event while hidden, metric drift detected on reveal triggers resync.
    window.hide()
    QApplication.processEvents()
    window._applied_display_metrics = ("stale-display", 1.0, 96.0)
    window.reveal()
    QApplication.processEvents()
    assert len(resync_calls) == 2
    assert window._applied_display_metrics == window._current_display_metrics()
