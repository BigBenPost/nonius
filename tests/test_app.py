import os
import subprocess
import sys

import pytest
from PySide6.QtCore import QLockFile

from nonius import __version__
from nonius.app import main


def test_version_exits_before_starting_gui(monkeypatch, capsys):
    def unexpected_gui(*args):
        pytest.fail("--version must not start the GUI")

    monkeypatch.setattr("nonius.app.QApplication", unexpected_gui)
    with pytest.raises(SystemExit) as result:
        main(["--version"])
    assert result.value.code == 0
    assert capsys.readouterr().out == f"Nonius {__version__}\n"


@pytest.mark.parametrize(
    "argv",
    [
        ["--screenshot", "out.png"],
        ["--sparse-demo"],
        ["--page", "invalid"],
        ["--page", "history"],
        ["--domain", "invalid"],
    ],
)
def test_invalid_cli_flags_rejected_before_gui(monkeypatch, argv):
    def unexpected_gui(*args):
        pytest.fail("invalid CLI flags must exit before starting the GUI")

    monkeypatch.setattr("nonius.app.QApplication", unexpected_gui)
    with pytest.raises(SystemExit) as result:
        main(argv)
    assert result.value.code == 2


def test_demo_screenshot_cli_succeeds_and_isolates_lock(tmp_path):
    # Hold the real nonius.lock in data_dir; --demo must use demo.lock and still succeed.
    real_lock = QLockFile(str(tmp_path / "nonius.lock"))
    assert real_lock.tryLock(0)
    out = tmp_path / "shot.png"
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    try:
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "nonius",
                "--demo",
                "--data-dir",
                str(tmp_path),
                "--page",
                "monitor",
                "--domain",
                "power",
                "--screenshot",
                str(out),
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, proc.stderr
        assert out.exists() and out.stat().st_size > 0
        assert (tmp_path / "demo.sqlite3").exists()
        assert not (tmp_path / "nonius.sqlite3").exists()
    finally:
        real_lock.unlock()


def test_screenshot_oserror_exits_nonzero_without_hanging(tmp_path):
    # Passing an existing file as the screenshot's parent directory forces OSError on mkdir.
    blocker = tmp_path / "file_blocker"
    blocker.write_text("x", encoding="utf-8")
    bad_path = blocker / "shot.png"
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "nonius",
            "--demo",
            "--screenshot",
            str(bad_path),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode != 0


def test_locked_data_dir_returns_without_opening_store(tmp_path, monkeypatch, qapp):
    lock = QLockFile(str(tmp_path / "nonius.lock"))
    assert lock.tryLock(0)
    shown = []
    monkeypatch.setattr("nonius.app.QApplication", lambda _argv: qapp)
    monkeypatch.setattr(
        "nonius.app.QMessageBox.information", lambda _p, title, text: shown.append((title, text))
    )
    monkeypatch.setattr(
        "nonius.app.Store", lambda *_a, **_kw: pytest.fail("Store must not open when locked")
    )
    try:
        main(["--data-dir", str(tmp_path)])
        assert len(shown) == 1
        assert "already running" in shown[0][0].lower()
    finally:
        lock.unlock()


def test_data_dir_bypasses_legacy_migration(tmp_path, monkeypatch, qapp):
    called = []
    monkeypatch.setattr("nonius.app.QApplication", lambda _argv: qapp)
    monkeypatch.setattr("nonius.app.migrate_from_powerlog", lambda *_a, **_kw: called.append(1))
    monkeypatch.setattr(
        "nonius.app.MainWindow", lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("stop"))
    )
    monkeypatch.setattr("nonius.app.QMessageBox.critical", lambda *_a: None)
    with pytest.raises(SystemExit) as result:
        main(["--data-dir", str(tmp_path)])
    assert result.value.code == 1
    assert called == []
