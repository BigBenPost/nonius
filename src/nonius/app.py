from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QLockFile, QStandardPaths, QTimer
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import QApplication, QMessageBox

from nonius import __version__
from nonius.aida64 import SharedMemorySource
from nonius.brand import APP_DISPLAY_NAME, APP_NAME, APP_USER_MODEL_ID
from nonius.controller import Controller
from nonius.demo import DemoSource
from nonius.migration import MigrationResult, migrate_from_powerlog
from nonius.power_events import PowerEventFilter
from nonius.storage import Store
from nonius.ui import MainWindow
from nonius.ui.main_window import DOMAIN_NAMES, PAGE_NAMES
from nonius.widgets import register_bundled_fonts


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Nonius — Quiet Windows AIDA64 hardware companion and local power diary"
    )
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run with isolated synthetic multi-sensor data without touching real records",
    )
    parser.add_argument(
        "--sparse-demo",
        action="store_true",
        help="In demo mode, simulate a sparse AIDA64 export (Thermals, Power, Voltages only)",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        help="Custom data directory (disables automatic legacy Powerlog migration)",
    )
    parser.add_argument(
        "--screenshot",
        type=Path,
        help="Save a screenshot of the window and exit (requires --demo)",
    )
    parser.add_argument(
        "--page",
        choices=PAGE_NAMES,
        default="monitor",
        help="Initial page to display (monitor, sensors, settings)",
    )
    parser.add_argument(
        "--domain",
        choices=DOMAIN_NAMES,
        default="overview",
        help=(
            "Initial Monitor subsystem domain "
            "(overview, cpu, gpu, storage, fans, memory, network, power, system)"
        ),
    )
    parser.add_argument(
        "--theme",
        choices=("light", "dark"),
        default=None,
        help="Override UI theme for this session (light = Inkhead A6, dark = Night Fog A5)",
    )
    parser.add_argument(
        "--lang",
        choices=("en", "zh_CN"),
        default=None,
        help="Override UI language for this session (en = English, zh_CN = Simplified Chinese)",
    )
    args = parser.parse_args(argv)
    if args.screenshot and not args.demo:
        parser.error("--screenshot requires --demo so live recording is never interrupted.")
    if args.sparse_demo and not args.demo:
        parser.error("--sparse-demo requires --demo.")

    if os.name == "nt":
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            fonts_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
            if fonts_dir.is_dir():
                os.environ.setdefault("QT_QPA_FONTDIR", str(fonts_dir))

    app = QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setApplicationDisplayName(APP_DISPLAY_NAME)
    app.setStyle("Fusion")
    register_bundled_fonts()
    available_fonts = set(QFontDatabase.families())
    for family in ("Segoe UI Variable Text", "Segoe UI", "Inter", "DejaVu Sans"):
        if family in available_fonts:
            app.setFont(QFont(family, 10))
            break
    app.setQuitOnLastWindowClosed(False)

    temporary = (
        tempfile.TemporaryDirectory(prefix="nonius-demo-")
        if args.demo and not args.data_dir
        else None
    )
    directory = (
        Path(temporary.name)
        if temporary
        else args.data_dir
        or Path(
            QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)
        )
    )
    store = controller = lock = power_events = window = None
    exit_code = 0
    try:
        directory.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(directory / ("demo.lock" if args.demo else "nonius.lock")))
        if not lock.tryLock(0):
            QMessageBox.information(
                None,
                "Nonius is already running",
                "Another Nonius instance is already using this data directory. "
                "Open it from the taskbar or system tray.",
            )
            return
        store = Store(directory / ("demo.sqlite3" if args.demo else "nonius.sqlite3"))

        allow_legacy = not args.demo and args.data_dir is None
        migration_result: MigrationResult | None = None
        if allow_legacy:
            migration_result = migrate_from_powerlog(store)

        source = DemoSource(store, sparse=args.sparse_demo) if args.demo else SharedMemorySource()
        controller = Controller(store, source, source.clock if args.demo else None)
        if args.demo:
            source.seed_ring_buffer(controller.ring, minutes=60)
        else:
            power_events = PowerEventFilter(controller)
            app.installNativeEventFilter(power_events)

        window = MainWindow(
            controller,
            demo=args.demo,
            migration_result=migration_result,
            allow_legacy_import=allow_legacy,
        )
        if power_events is not None:
            power_events.on_display_change = window.notify_display_metrics_changed

        def on_session_shutdown(_manager):
            window.quitting = True
            getattr(window, "stop_background_work", lambda: None)()
            controller.stop()

        def on_about_to_quit():
            getattr(window, "stop_background_work", lambda: None)()
            controller.stop()

        app.commitDataRequest.connect(on_session_shutdown)
        app.aboutToQuit.connect(on_about_to_quit)
        if args.theme is not None:
            window.set_theme(args.theme, persist=False)
        if args.lang is not None:
            window.set_language(args.lang, persist=False)
        window.select_domain(args.domain)
        window.select_page(args.page)
        window.show()

        if args.screenshot:
            requested = False

            def capture():
                nonlocal exit_code
                try:
                    window.select_domain(args.domain)
                    window.select_page(args.page)
                    QApplication.processEvents()
                    args.screenshot.parent.mkdir(parents=True, exist_ok=True)
                    if not window.grab().save(str(args.screenshot)):
                        exit_code = 1
                except OSError:
                    exit_code = 1
                finally:
                    window.quitting = True
                    app.quit()

            def schedule_capture():
                nonlocal requested
                if not requested:
                    requested = True
                    QTimer.singleShot(180, capture)

            controller.updated.connect(schedule_capture)

        controller.start()
        result = app.exec()
        exit_code = max(exit_code, result)
    except (OSError, ValueError, sqlite3.Error) as exc:
        QMessageBox.critical(None, "Nonius failed to start", f"Unable to open local data.\n{exc}")
        exit_code = 1
    finally:
        if power_events:
            power_events.on_display_change = None
            app.removeNativeEventFilter(power_events)
        if window is not None:
            getattr(window, "stop_background_work", lambda: None)()
        if controller:
            controller.stop()
        if store:
            store.close()
        if lock:
            lock.unlock()
        if temporary:
            temporary.cleanup()
    if exit_code:
        raise SystemExit(exit_code)
