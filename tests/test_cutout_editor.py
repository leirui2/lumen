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


# ------------------------------------------------ 预览采样必须覆盖整张图 ----
#
# 事故：用户拿 1280×1706 的 JPEG 打开抠图，画面是"原图左上角被放大"，
# 腿被切掉、身上有奇怪透明斑，看起来像"扣乱了"。
# 根因：RGB 预览用 arange(ph)（= 取前 ph 行 = 左上角裁剪），
# 而 alpha 预览用 arange(ph)/scale（= 全图缩放）。两者形状都是 (ph,pw)
# 所以不报错，但内容完全错位。
#
# 旧测试全用正方形小图（600²/3000²），scale=1 或行列同比例，
# 恰好踩不到 —— 所以必须用**非正方形 + 需要降采样**的图。


def test_preview_covers_whole_image_not_top_left(qapp):
    """非方形大图的预览必须覆盖整张图，不能只取左上角。"""
    from lumen.ui.cutout_dialog import CutoutDialog

    h, w = 1706, 1280                      # 用户那张图的尺寸
    rgb = np.full((h, w, 3), 250, np.uint8)
    rgb[100:200, 100:200] = (255, 0, 0)     # 左上角一块红
    rgb[h - 200:h - 100, w - 200:w - 100] = (0, 0, 255)   # 右下角一块蓝

    d = CutoutDialog(rgb, None, "tall.png")
    try:
        d.show()
        qapp.processEvents()
        prev = d.view._rgb_prev
        # 1) 尺寸正确（降采样到 PREVIEW_MAX 以内）
        assert prev.shape[0] <= 1400 and prev.shape[1] <= 1400
        # 2) 整张图都被覆盖：右下角那块蓝必须出现在预览的右下角附近，
        #    如果只是左上角裁剪，预览里根本不会有蓝色
        blue = (prev[:, :, 2].astype(int) - prev[:, :, 0].astype(int)) > 100
        assert blue.any(), "预览里找不到右下角的蓝色块 —— 说明只取了左上角"
        ys, xs = np.nonzero(blue)
        assert ys.mean() > prev.shape[0] * 0.6, "蓝色块不在下半部分"
        assert xs.mean() > prev.shape[1] * 0.6, "蓝色块不在右半部分"
    finally:
        d.reject()


def test_preview_rgb_and_alpha_use_same_sampling(qapp):
    """RGB 与 alpha 的预览必须来自同一套采样索引。

    两者错位时形状一致、不报错，只是画面"串了" —— 必须逐点比对。
    """
    from lumen.ui.cutout_dialog import CutoutDialog

    h, w = 1706, 1280
    # 每行一个独特颜色（用 R 通道编码行号，B 通道编高位，避免 uint8 溢出）
    rgb = np.zeros((h, w, 3), np.uint8)
    rgb[:, :, 0] = (np.arange(h) % 256).astype(np.uint8)[:, None]
    rgb[:, :, 2] = ((np.arange(h) // 256) % 256).astype(np.uint8)[:, None]
    d = CutoutDialog(rgb, None, "tall.png")
    try:
        d.show()
        qapp.processEvents()
        s = d.view._prev_scale
        prev = d.view._rgb_prev
        # 预览第 i 行应当对应源图第 int(i/scale) 行
        for i in (0, prev.shape[0] // 2, prev.shape[0] - 1):
            sy = min(int(i / s), h - 1)
            assert prev[i, 0, 0] == sy % 256, (
                f"预览第 {i} 行取了源图第 {prev[i, 0, 0]} 行，应为第 {sy} 行")
            assert prev[i, 0, 2] == (sy // 256) % 256
    finally:
        d.reject()


# ------------------------------------------------------------ 一键还原 ----
def test_reset_alpha_restores_original(dlg):
    """「还原原图」要把整张掩码刷回 255。"""
    dlg._set_tool("erase")
    dlg.view.set_brush_px(80)
    _paint(dlg, 300, 300)
    assert (dlg.view.alpha_full() == 0).any(), "前提：先有透明像素"

    dlg._reset_alpha()
    assert (dlg.view.alpha_full() == 255).all(), "还原后应当完全不透明"


def test_reset_alpha_is_undoable(dlg):
    """还原本身也要能撤销 —— 否则按错了就回不去。"""
    before = int((dlg.view.alpha_full() == 0).sum())
    dlg._reset_alpha()
    assert int((dlg.view.alpha_full() == 0).sum()) == 0
    dlg._undo_step()
    assert int((dlg.view.alpha_full() == 0).sum()) == before, "撤销没恢复"


def test_notify_does_not_crash(dlg):
    """``_notify`` 曾被调用但没定义 —— 改一次容差就 AttributeError。"""
    dlg._reset_alpha()                 # 制造一次手工修改
    dlg.sp_tol.setValue(30)            # 触发 _on_auto_changed → _notify
    assert "手工修边被清除" in dlg.lbl_info.text(), "提示没显示出来"
