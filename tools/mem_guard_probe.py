"""内存护栏探针：在**干净子进程**里测量单个场景的私有提交增量，输出一个数字。

为什么是子进程：同进程内先跑过其他测试、Qt 缓存、numpy 分配器，内存基线
不可复现；子进程每次都是干净状态，测出来的数字才能当 CI 阈值。

用法：
    python tools/mem_guard_probe.py <场景>

场景（都输出单行浮点数 = 相对 import 完成后的私有提交增量，单位 MB）：
    dicom_seek     60 帧 DICOM 读单帧（应 ~0.5MB，全量 pixel_array 会 ~31MB）
    jpeg_render    6Mpx JPEG 渲染到 800px（应 ~7MB，全量解码会 ~55MB）
    jpeg_27mpx     27Mpx JPEG 渲染到 1400px（应个位数 MB，全量解码会 ~110MB）
    jpeg_27mpx_gui 经主窗口 open_path 载入 27Mpx JPEG（含 QPixmap/直方图等显示链路）

阈值判断在 tests/test_memory_guard.py，不在这里。
"""
from __future__ import annotations

import gc
import os
import sys
from pathlib import Path

for _v in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS",
           "NUMEXPR_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
    os.environ.setdefault(_v, "1")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _private_mb() -> float:
    import psutil
    gc.collect()
    mi = psutil.Process().memory_info()
    if hasattr(mi, "private"):
        return mi.private / 2**20
    # Linux/macOS 没有 private，退到 rss（护栏只在本机 Windows 跑，这里兜底）
    return mi.rss / 2**20


def _baseline() -> float:
    import numpy  # noqa: F401
    import pydicom  # noqa: F401
    import PIL  # noqa: F401
    from PySide6.QtWidgets import QApplication  # noqa: F401
    return _private_mb()


def _probe_dicom_seek() -> float:
    base = _baseline()
    from lumen.core.registry import open_source
    with open_source(ROOT / "samples" / "dcm" / "ct_series_60.dcm") as src:
        a = src.read(0, None)
        assert a.nbytes == 512 * 512 * 2, f"意外尺寸 {a.shape}"
        return _private_mb() - base


def _probe_jpeg_render() -> float:
    base = _baseline()
    from lumen.core.registry import open_source
    with open_source(ROOT / "samples" / "bitmap" / "photo_3000x2000.jpg") as src:
        out = src.render(0, 800)
        assert out.shape[1] <= 800, f"render 未降采样: {out.shape}"
        return _private_mb() - base


def _probe_jpeg_27mpx() -> float:
    base = _baseline()
    from lumen.core.registry import open_source
    p = ROOT / "samples" / "bitmap" / "photo_6000x4500.jpg"
    with open_source(p) as src:
        assert src.meta.width >= 6000 and src.meta.height >= 4500, src.meta
        out = src.render(0, 1400)
        assert out.shape[1] <= 1400, f"render 未降采样: {out.shape}"
        return _private_mb() - base


def _probe_jpeg_27mpx_gui() -> float:
    """离屏启动主窗口 → 空窗基线 → open_path 载入 27Mpx 图 → 量增量。

    这条覆盖的是真实"载入"链路（解码 + QPixmap + 直方图 + 测量缓存等），
    专抓"某个新面板顺手把整图读进内存"的回归。
    """
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    _baseline()
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    from lumen.ui.main_window import MainWindow
    win = MainWindow()
    win.resize(1280, 820)
    win.show()
    for _ in range(3):
        app.processEvents()

    p = ROOT / "samples" / "bitmap" / "photo_6000x4500.jpg"
    if not p.exists():
        raise AssertionError(f"缺少 27Mpx 样本 {p}（先跑 tools/make_samples.py）")
    base = _private_mb()
    win.open_path(p)
    for _ in range(3):
        app.processEvents()
    assert win._meta is not None and win._meta.width >= 6000, "27Mpx 样本未载入"
    delta = _private_mb() - base
    win._quitting = True
    win.close()
    app.processEvents()
    return delta


def main(argv: list[str]) -> int:
    scenes = {
        "dicom_seek": _probe_dicom_seek,
        "jpeg_render": _probe_jpeg_render,
        "jpeg_27mpx": _probe_jpeg_27mpx,
        "jpeg_27mpx_gui": _probe_jpeg_27mpx_gui,
    }
    if len(argv) < 2 or argv[1] not in scenes:
        print("用法: python tools/mem_guard_probe.py <"
              + "|".join(scenes) + ">", file=sys.stderr)
        return 2
    v = scenes[argv[1]]()
    print(f"{v:.1f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
