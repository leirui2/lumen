"""内存探针：分阶段打印 WS / 私有字节，给出真实占用阶梯。

每一步都在同一进程内推进，用于定位「内存花在哪」。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def snap(tag: str, prev: list) -> None:
    import psutil
    mi = psutil.Process().memory_info()
    ws = mi.rss / 2**20
    pv = mi.private / 2**20 if hasattr(mi, "private") else 0.0
    d = ws - prev[0] if prev else 0.0
    print(f"{tag:26} WS {ws:7.1f} MB (+{d:6.1f})   私有 {pv:6.1f} MB")
    prev[:] = [ws]


def main() -> int:
    prev: list = []
    snap("python 启动", prev)
    import numpy  # noqa: F401
    import PIL  # noqa: F401
    snap("+numpy +Pillow", prev)
    import pydicom  # noqa: F401
    snap("+pydicom", prev)
    from PySide6.QtWidgets import QApplication
    snap("+PySide6 import", prev)
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    snap("QApplication", prev)
    from lumen.ui.theme import DARK_QSS
    app.setStyleSheet(DARK_QSS)
    snap("+QSS", prev)
    from lumen.ui.main_window import MainWindow
    win = MainWindow()
    win.resize(1280, 820)
    win.show()
    app.processEvents()
    snap("主窗口空窗", prev)

    p = ROOT / "samples" / "bitmap" / "photo_3000x2000.jpg"
    if p.exists():
        win.open_path(p)
        app.processEvents()
        snap(f"载入 {p.name}", prev)

    p2 = ROOT / "samples" / "dcm" / "ct_series_60.dcm"
    if p2.exists():
        win.open_path(p2)
        app.processEvents()
        snap(f"载入 {p2.name}", prev)

    for _ in range(5):
        app.processEvents()
    snap("稳定后", prev)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
