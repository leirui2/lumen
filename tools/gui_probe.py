"""GUI 探针：离屏启动主窗口 → 逐个加载样本 → 截图 + 记录内存/耗时。

用法：
    python tools/gui_probe.py samples/dcm/ct_series_60.dcm ...
    python tools/gui_probe.py --all           # 遍历 samples 下全部文件
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / "build" / "shots"


def ws_mb() -> float:
    try:
        import psutil
        return psutil.Process().memory_info().rss / 2**20
    except Exception:
        return -1.0


def main(argv: list[str]) -> int:
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from lumen.ui.main_window import MainWindow
    from lumen.ui.theme import DARK_QSS

    OUT.mkdir(parents=True, exist_ok=True)

    targets: list[Path] = []
    if "--all" in argv:
        # 跳过 sidecar（*.json）与占位文件（.gitkeep 等隐藏文件）——它们不是图像
        targets = sorted(p for p in (ROOT / "samples").rglob("*")
                         if p.is_file() and not p.name.endswith(".json")
                         and not p.name.startswith("."))
    else:
        targets = [Path(a).resolve() for a in argv[1:] if not a.startswith("-")]
    if not targets:
        targets = [ROOT / "samples" / "bitmap" / "photo_3000x2000.jpg"]

    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(DARK_QSS)
    win = MainWindow()
    win.resize(1280, 820)
    win.show()
    app.processEvents()

    base = ws_mb()
    print(f"基线 WS = {base:.1f} MB")
    print(f"{'文件':38} {'格式':10} {'尺寸':12} {'解码ms':>7} {'WS+MB':>7}  结果")
    ok = 0
    for p in targets:
        before = ws_mb()
        t0 = time.perf_counter()
        win.open_path(p)
        app.processEvents()
        dt = (time.perf_counter() - t0) * 1000
        after = ws_mb()
        meta = win._meta
        state = "OK" if meta is not None else "ERR"
        if meta is not None:
            ok += 1
            desc = f"{meta.width}x{meta.height}"
            fmt = meta.format
        else:
            desc = "-"
            fmt = "-"
        print(f"{p.name[:38]:38} {fmt:10} {desc:12} {dt:7.0f} {after - before:7.1f}  {state}")
        shot = OUT / f"{p.stem}.png"
        win.grab().save(str(shot))

    # 全屏截图（验证 chrome 隐藏）
    win.toggle_fullscreen()
    app.processEvents()
    win.grab().save(str(OUT / "_fullscreen.png"))
    win.toggle_fullscreen()
    app.processEvents()

    print(f"截图 → {OUT}")
    errs = [p.name for p in targets if p.name.startswith("broken")]
    print(f"成功 {ok}/{len(targets)}（其中 {len(errs)} 个是故意损坏的样本，失败属预期）")
    QTimer.singleShot(0, app.quit)
    app.exec()
    return 0 if ok == len(targets) - len(errs) else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
