"""Generate multi-resolution assets/nonius.ico using PySide6 QPainter (no external deps)."""

from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from nonius.widgets.icons import MOSS, draw_nonius_mark  # noqa: E402

SIZES = (16, 24, 32, 48, 64, 128, 256)


def render_mark_png(size: int) -> bytes:
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    draw_nonius_mark(
        p,
        QRectF(0.0, 0.0, float(size), float(size)),
        color=MOSS,
        tiled=(size >= 48),
    )
    p.end()
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buf, "PNG")
    return bytes(buf.data())


def build_ico(frames: list[tuple[int, bytes]]) -> bytes:
    header = struct.pack("<HHH", 0, 1, len(frames))
    offset = 6 + 16 * len(frames)
    entries = []
    payload = bytearray()
    for size, png in frames:
        dim = 0 if size >= 256 else size
        entries.append(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset))
        payload.extend(png)
        offset += len(png)
    return header + b"".join(entries) + bytes(payload)


def main():
    _app = QGuiApplication.instance() or QGuiApplication([])
    out = ROOT / "assets" / "nonius.ico"
    out.parent.mkdir(parents=True, exist_ok=True)
    frames = [(size, render_mark_png(size)) for size in SIZES]
    out.write_bytes(build_ico(frames))
    print(f"Wrote {out} ({out.stat().st_size} bytes, {len(frames)} sizes)")


if __name__ == "__main__":
    main()
