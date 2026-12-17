"""直方图计数与面板测试（P1-4）。"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from lumen.core.histogram import histogram_counts

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "samples"


def _need(rel: str) -> Path:
    p = SAMPLES / rel
    if not p.exists():
        pytest.skip(f"缺少样本 {rel}")
    return p


# ---------------------------------------------------------------- 计数 ----
def test_histogram_counts_gray():
    a = np.zeros((20, 20), np.uint8)
    a[:10, :10] = 128              # 100 px
    a[10:, :] = 255                # 200 px
    hist = histogram_counts(a)
    assert hist.shape == (256,) and hist.dtype == np.int64
    assert hist[0] == 100          # 左上 10×10 被 128 覆盖，其余 100 个 0
    assert hist[128] == 100
    assert hist[255] == 200
    assert int(hist.sum()) == 400


def test_histogram_counts_rgb_luma():
    rgb = np.zeros((10, 10, 3), np.uint8)
    rgb[..., 0] = 255              # 纯红 → luma = (77*255)>>8 = 76
    hist = histogram_counts(rgb)
    assert hist[76] == 100
    rgba = np.dstack([rgb, np.full((10, 10), 128, np.uint8)])
    hist2 = histogram_counts(rgba)
    assert hist2[76] == 100        # alpha 不参与


def test_histogram_counts_non_uint8_and_large_sampling():
    a = np.zeros((2000, 2000), np.uint16)      # 4M 像素 > 100 万抽样上限
    a[:, 1000:] = 65535
    hist = histogram_counts(a, max_samples=100_000)
    total = int(hist.sum())
    assert 0 < total <= 100_000
    assert hist[0] > 0 and hist[255] > 0
    # 灰阶一半一半
    assert abs(hist[0] - hist[255]) <= max(2, total * 0.01)

    assert int(histogram_counts(np.zeros((0, 0), np.uint8)).sum()) == 0


# ---------------------------------------------------------------- 控件 ----
def test_histogram_widget_set_and_clear(qapp):
    from lumen.ui.histogram import HistogramWidget
    w = HistogramWidget()
    w.resize(220, 100)
    assert w.is_empty()
    arr = np.zeros((40, 40), np.uint8)
    arr[:10] = 200
    w.set_array(arr)
    assert not w.is_empty()
    assert int(w.hist().sum()) == 1600
    assert w.hist()[200] == 400
    # 能真正画出来（不抛异常、得到非空位图）
    pm = w.grab()
    assert not pm.isNull()
    w.set_array(None)
    assert w.is_empty()
    w.deleteLater()


def test_info_panel_histogram_collapsible(qapp):
    from lumen.ui.info_panel import InfoPanel
    panel = InfoPanel()
    arr = np.arange(256, dtype=np.uint8).reshape(16, 16)
    panel.set_histogram(arr)
    assert not panel.histogram().is_empty()
    assert not panel.is_histogram_collapsed()
    assert panel.histogram().isHidden() is False

    panel.toggle_histogram()
    assert panel.is_histogram_collapsed()
    assert panel.histogram().isHidden() is True
    assert "▸" in panel._hist_toggle.text()

    panel.toggle_histogram()
    assert not panel.is_histogram_collapsed()
    assert panel.histogram().isHidden() is False
    assert "▾" in panel._hist_toggle.text()

    # 清空元数据时直方图同步清空
    panel.set_meta(None)
    assert panel.histogram().is_empty()
    panel.deleteLater()


# ---------------------------------------------------------------- 主窗口联动 ----
def test_main_window_loads_histogram_and_updates_on_windowing(app_and_win):
    win = app_and_win
    p = _need("dcm/ct_single_512.dcm")
    win.open_path(p)
    qapp = __import__("PySide6.QtWidgets", fromlist=["QApplication"]).QApplication
    for _ in range(3):
        qapp.processEvents()
    assert win._meta is not None
    hist0 = win.info_panel.histogram().hist().copy()
    assert int(hist0.sum()) > 0

    # 调窗（窄窗）→ 显示灰度分布变化 → 直方图实时刷新
    base = win._source.default_window()
    assert base
    win._reload_window(base[0], max(1.0, base[1] * 0.25))
    qapp.processEvents()
    hist1 = win.info_panel.histogram().hist().copy()
    assert int(hist1.sum()) > 0
    assert not np.array_equal(hist0, hist1), "调窗后直方图未刷新"

    # 换文件后仍正常
    win.open_path(_need("bitmap/small_500x333.bmp"))
    qapp.processEvents()
    assert int(win.info_panel.histogram().hist().sum()) > 0
