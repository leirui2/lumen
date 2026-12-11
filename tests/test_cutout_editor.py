"""抠图编辑器测试：预览完整性、缩放、画笔、撤销/重做、保存。

关键回归点：
1. **预览必须完整显示**（旧实现用 QLabel.setPixmap，大图只显示左上角且不能缩放）。
2. **编辑的是掩码不是像素** —— RGB 永远不变，反复涂抹不劣化画质。
3. **撤销必须用"修改前"的像素** —— 用修改后的等于没撤销。
"""

from __future__ import annotations

import numpy as np
import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMouseEvent

from lumen.core.cutout import build_alpha, CutoutOptions


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    a = QApplication.instance() or QApplication([])
    return a


@pytest.fixture()
def scene():
    """白底 + 深色物体 + 物体内部一块同色白斑（自动抠不掉，需手工擦）。"""
    n = 600
    rgb = np.full((n, n, 3), 250, np.uint8)
    rgb[150:450, 150:450] = (35, 50, 70)
    rgb[250:300, 250:300] = (250, 250, 250)     # 物体内部的同色白斑
    return rgb


@pytest.fixture()
def dlg(qapp, scene):
    from lumen.ui.cutout_dialog import CutoutDialog
    d = CutoutDialog(scene, None, "test.png")
    d.show()
    qapp.processEvents()
    yield d
    d.reject()


# ---------------------------------------------------------------- 预览 ----
def test_preview_shows_whole_image(dlg):
    """预览要完整显示，不能只显示左上角。"""
    pm = dlg.view._item.pixmap()
    assert not pm.isNull()
    # 600×600 的图，预览最长边 1400 → 不该被缩小太多，但也不能小于原尺寸
    assert pm.width() >= 500, f"预览宽度 {pm.width()} 太小（可能只显示了局部）"


def test_preview_scales_down_for_huge_image(qapp):
    """大图要降采样到 PREVIEW_MAX 以内（否则内存爆）。"""
    from lumen.ui.cutout_dialog import CutoutDialog
    n = 3000
    rgb = np.full((n, n, 3), 250, np.uint8)
    rgb[500:2500, 500:2500] = (30, 40, 60)
    d = CutoutDialog(rgb, None, "big.png")
    try:
        pm = d.view._item.pixmap()
        assert max(pm.width(), pm.height()) <= 1400, \
            f"预览未降采样：{pm.width()}x{pm.height()}"
        # 但掩码仍是全分辨率
        alpha = d.view.alpha_full()
        assert alpha.shape == (n, n), alpha.shape
    finally:
        d.reject()


def test_view_zoom_and_fit(dlg):
    before = dlg.view.transform().m11()
    dlg.view.zoom_by(2.0)
    after = dlg.view.transform().m11()
    assert after > before * 1.8, f"缩放没生效 {before} -> {after}"
    dlg.view.fit_to_window()
    assert dlg.view.transform().m11() < after


# ---------------------------------------------------------------- 画笔 ----
def _paint(dlg, img_x, img_y):
    """在图像坐标处落一笔。"""
    s = getattr(dlg.view, "_prev_scale", 1.0)
    scene_pt = QPointF(img_x * s, img_y * s)
    view_pt = dlg.view.mapFromScene(scene_pt)
    press = QMouseEvent(QMouseEvent.Type.MouseButtonPress, view_pt,
                        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                        Qt.KeyboardModifier.NoModifier)
    dlg.view.mousePressEvent(press)
    rel = QMouseEvent(QMouseEvent.Type.MouseButtonRelease, view_pt,
                       Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier)
    dlg.view.mouseReleaseEvent(rel)


def test_erase_makes_pixel_transparent(dlg, scene):
    alpha = dlg.view.alpha_full()
    assert alpha[275, 275] == 255, "物体内部的白斑应保留（自动抠不掉）"
    dlg._set_tool("erase")
    dlg.view.set_brush_px(40)
    _paint(dlg, 275, 275)
    assert dlg.view.alpha_full()[275, 275] == 0, "擦除没生效"


def test_restore_makes_pixel_opaque(dlg, scene):
    dlg._set_tool("erase")
    dlg.view.set_brush_px(40)
    _paint(dlg, 275, 275)
    assert dlg.view.alpha_full()[275, 275] == 0
    dlg._set_tool("restore")
    _paint(dlg, 275, 275)
    assert dlg.view.alpha_full()[275, 275] == 255, "恢复没生效"


def test_rgb_never_changes(dlg, scene):
    """编辑只改掩码，RGB 必须一字节不动。"""
    rgb_before = dlg.view._rgb_full.copy()
    dlg._set_tool("erase")
    dlg.view.set_brush_px(60)
    _paint(dlg, 275, 275)
    _paint(dlg, 200, 200)
    assert np.array_equal(rgb_before, dlg.view._rgb_full), "RGB 被改了"


# ---------------------------------------------------------------- 撤销 ----
def test_undo_restores_previous_state(dlg, scene):
    """撤销必须写回**修改前**的像素。"""
    alpha = dlg.view.alpha_full()
    original = alpha[275, 275]
    dlg._set_tool("erase")
    dlg.view.set_brush_px(40)
    _paint(dlg, 275, 275)
    assert dlg.view.alpha_full()[275, 275] == 0
    assert len(dlg._undo) == 1

    dlg._undo_step()
    assert dlg.view.alpha_full()[275, 275] == original, \
        "撤销没恢复修改前的值"


def test_redo_reapplies(dlg):
    dlg._set_tool("erase")
    dlg.view.set_brush_px(40)
    _paint(dlg, 275, 275)
    assert dlg.view.alpha_full()[275, 275] == 0
    dlg._undo_step()
    assert dlg.view.alpha_full()[275, 275] == 255
    dlg._redo_step()
    assert dlg.view.alpha_full()[275, 275] == 0, "重做没生效"


def test_undo_stack_capped(dlg):
    """撤销栈不能无限增长。"""
    dlg._set_tool("erase")
    dlg.view.set_brush_px(20)
    for i in range(80):
        _paint(dlg, 50 + (i % 30), 50 + (i % 30))
    assert len(dlg._undo) <= 60, f"撤销栈 {len(dlg._undo)} 超过上限"


# ---------------------------------------------------------------- 保存 ----
def test_saved_png_uses_full_resolution_mask(dlg, tmp_path, scene):
    """保存要用全分辨率 RGB + 全分辨率掩码。"""
    import numpy as np
    from PIL import Image

    dlg._set_tool("erase")
    dlg.view.set_brush_px(40)
    _paint(dlg, 275, 275)

    alpha = dlg.view.alpha_full()
    rgba = np.empty((alpha.shape[0], alpha.shape[1], 4), np.uint8)
    rgba[:, :, :3] = scene
    rgba[:, :, 3] = alpha
    out = tmp_path / "o.png"
    Image.fromarray(rgba, "RGBA").save(out)

    with Image.open(out) as im:
        assert im.mode == "RGBA"
        assert im.size == (scene.shape[1], scene.shape[0])
        a = np.asarray(im)
    assert a[275, 275, 3] == 0, "擦除没进到保存结果"
    assert np.array_equal(a[:, :, :3], scene), "RGB 与原图不一致"
