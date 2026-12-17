"""UI 联动测试：多帧播放/预读（P0-2）、测量工具（P1-1）、伪彩菜单（P1-2）。"""

from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "samples"


def _need(rel: str) -> Path:
    p = SAMPLES / rel
    if not p.exists():
        pytest.skip(f"缺少样本 {rel}（先跑 tools/make_samples.py）")
    return p


def _pump(qapp, n: int = 3) -> None:
    for _ in range(n):
        qapp.processEvents()


def _wait_until(qapp, cond, timeout: float = 6.0) -> bool:
    end = time.perf_counter() + timeout
    while time.perf_counter() < end:
        qapp.processEvents()
        if cond():
            return True
        time.sleep(0.005)
    return bool(cond())


def _send_mouse(view, etype, pos, button, buttons) -> None:
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication
    local = QPointF(pos)
    ev = QMouseEvent(etype, local, local, button, buttons,
                     Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(view.viewport(), ev)


def _drag(view, p1, p2, qapp) -> None:
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtCore import QPointF
    L = Qt.MouseButton.LeftButton
    N = Qt.MouseButton.NoButton
    _send_mouse(view, QEvent.Type.MouseButtonPress, QPointF(p1), L, L)
    qapp.processEvents()
    _send_mouse(view, QEvent.Type.MouseMove, QPointF(p2), N, L)
    qapp.processEvents()
    _send_mouse(view, QEvent.Type.MouseButtonRelease, QPointF(p2), L, N)
    qapp.processEvents()


def _click(view, p, qapp) -> None:
    from PySide6.QtCore import QEvent, QPointF, Qt
    L = Qt.MouseButton.LeftButton
    N = Qt.MouseButton.NoButton
    _send_mouse(view, QEvent.Type.MouseButtonPress, QPointF(p), L, L)
    qapp.processEvents()
    _send_mouse(view, QEvent.Type.MouseButtonRelease, QPointF(p), L, N)
    qapp.processEvents()


# ---------------------------------------------------------------- 播放/预读 ----
def test_playback_controls_and_fps(app_and_win, qapp):
    win = app_and_win
    win.open_path(_need("dcm/ct_series_60.dcm"))
    _pump(qapp, 4)
    assert win._meta is not None and win._meta.frames == 60
    st = win._play_state
    assert st is not None and st.total == 60 and st.index == 0
    assert win.act_play.isEnabled()
    assert not win._btn_play.isHidden()
    assert not win._sp_fps.isHidden()
    assert win.view.has_image()

    # 预读在后台把后面的帧填进有界缓存
    assert _wait_until(qapp, lambda: len(win._frame_cache) >= 2), "预读未产出缓存"
    for i in win._frame_cache.indices():
        assert abs(i) <= 32, f"窗口外的帧被缓存: {i}"

    # 空格/动作触发播放（走 QAction.triggered(bool) 签名）
    win.act_play.trigger()
    _pump(qapp, 2)
    assert st.playing and win._play_timer.isActive()
    assert "暂停" in win._btn_play.text()
    assert win._play_timer.interval() == st.interval_ms()

    # 播放一拍前进一步（优先命中缓存）
    win._on_play_tick()
    _pump(qapp, 2)
    assert win._frame == 1
    assert st.index == 1

    # 调速：定时器间隔联动 + 持久化设置
    from lumen.config import settings
    old_fps = settings().playback_fps
    try:
        win._sp_fps.setValue(20)
        _pump(qapp, 1)
        assert st.fps == 20.0
        assert win._play_timer.interval() == 50
        assert settings().playback_fps == 20.0
    finally:
        settings().playback_fps = old_fps
        settings().save()

    # 暂停（走状态栏按钮 clicked(bool) 签名）
    win._btn_play.click()
    _pump(qapp, 2)
    assert not st.playing and not win._play_timer.isActive()
    assert "播放" in win._btn_play.text()

    # 暂停后手动翻帧
    win._step_frame(1)
    _pump(qapp, 2)
    assert win._frame == 2

    # 缓存有界
    assert len(win._frame_cache) <= 65


def test_playback_hidden_for_single_frame(app_and_win, qapp):
    win = app_and_win
    win.open_path(_need("dcm/ct_single_512.dcm"))
    _pump(qapp, 3)
    assert win._play_state is None
    assert win._btn_play.isHidden()
    assert win._sp_fps.isHidden()
    assert not win.act_play.isEnabled()


def test_prefetch_cache_bounded_while_navigating(app_and_win, qapp):
    win = app_and_win
    win.open_path(_need("dcm/ct_series_60.dcm"))
    _pump(qapp, 3)
    peak = 0
    for target in (0, 10, 20, 30, 40, 50, 59, 25):
        win._goto_frame(target)
        _pump(qapp, 2)
        _wait_until(qapp, lambda t=target: t in win._frame_cache, timeout=1.0)
        peak = max(peak, len(win._frame_cache))
        assert len(win._frame_cache) <= 65
        assert all(abs(i - target) <= 32 for i in win._frame_cache.indices())
    assert peak <= 65


def test_window_drag_invalidates_and_rebuilds_prefetch(app_and_win, qapp):
    win = app_and_win
    win.open_path(_need("dcm/ct_series_60.dcm"))
    _pump(qapp, 3)
    assert _wait_until(qapp, lambda: len(win._frame_cache) >= 1)
    win._on_win_drag_start()
    assert len(win._frame_cache) == 0, "开始调窗时预读缓存必须立即失效"
    win._on_win_drag(0.15, 0.0)
    _pump(qapp, 2)
    assert len(win._frame_cache) == 0, "拖拽过程中不应预读"
    win._on_win_drag_end()
    _pump(qapp, 2)
    assert _wait_until(qapp, lambda: len(win._frame_cache) >= 1), "拖完应重建预读"


# ---------------------------------------------------------------- 测量 ----
def test_measure_tools_create_shapes_with_labels(app_and_win, qapp):
    win = app_and_win
    win.show()
    win.open_path(_need("dcm/ct_single_512.dcm"))
    _pump(qapp, 4)
    win.resize(1100, 760)
    _pump(qapp, 3)
    view = win.view
    assert view.has_image()

    # 源坐标 ↔ 视口坐标往返
    vp = view.source_to_viewport((100.0, 100.0))
    assert vp is not None
    back = view.viewport_to_source(vp)
    assert back is not None
    assert back[0] == pytest.approx(100.0, abs=1.5)
    assert back[1] == pytest.approx(100.0, abs=1.5)

    # ---- 长度 ----
    win.act_measure_len.trigger()
    _pump(qapp, 1)
    assert view.measure_tool() == "length"
    p1 = view.source_to_viewport((100.0, 100.0))
    p2 = view.source_to_viewport((200.0, 100.0))
    _drag(view, p1, p2, qapp)
    _pump(qapp, 2)
    ms = view.measures()
    assert len(ms) == 1
    m_len = ms[0]
    assert m_len["kind"] == "length"
    assert "px" in m_len["label"] and "mm" in m_len["label"]
    # 样本 PixelSpacing=0.5mm/px：100px → 约 50mm
    assert "50.00 mm" in m_len["label"]

    # ---- 矩形 ROI（DICOM：均值/标准差/面积 + mm²）----
    win.act_measure_rect.trigger()
    _pump(qapp, 1)
    assert view.measure_tool() == "rect"
    r1 = view.source_to_viewport((100.0, 100.0))
    r2 = view.source_to_viewport((160.0, 140.0))
    _drag(view, r1, r2, qapp)
    _pump(qapp, 3)
    ms = view.measures()
    assert len(ms) == 2
    m_rect = ms[1]
    assert m_rect["kind"] == "rect"
    for token in ("px²", "mm²", "均值", "标准差"):
        assert token in m_rect["label"], m_rect["label"]
    lm = win._last_measure
    assert lm is not None and lm.kind == "rect" and lm.roi is not None
    assert 55 * 35 <= lm.roi.count <= 65 * 45
    assert lm.roi.area_mm2 is not None
    assert lm.roi.width_mm == pytest.approx(lm.roi.width_px * 0.5, rel=1e-6)
    # DICOM 统计是 rescale 后的物理值：样本 RescaleIntercept=-1024，均值不应是原始 1000 级
    assert lm.roi.mean < 1000

    # ---- 角度：3 次点击，第 2 个是顶点 ----
    win.act_measure_angle.trigger()
    _pump(qapp, 1)
    a0 = view.source_to_viewport((100.0, 120.0))
    av = view.source_to_viewport((100.0, 200.0))
    a1 = view.source_to_viewport((180.0, 200.0))
    _click(view, a0, qapp)
    _click(view, av, qapp)
    _click(view, a1, qapp)
    _pump(qapp, 2)
    ms = view.measures()
    assert len(ms) == 3
    m_ang = ms[2]
    assert m_ang["kind"] == "angle" and "°" in m_ang["label"]
    assert win._last_measure is not None
    assert win._last_measure.angle_deg == pytest.approx(90.0, abs=2.0)

    # ---- Esc：先取消草稿/退出测量模式，绝不关窗口 ----
    from PySide6.QtCore import QEvent, QPointF
    view.set_measure_tool("length")
    _drag(view, view.source_to_viewport((50.0, 50.0)),
          view.source_to_viewport((120.0, 50.0)), qapp)
    _pump(qapp, 2)
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape,
                   Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(win, ev)
    _pump(qapp, 2)
    assert view.measure_tool() is None, "Esc 应退出测量模式"
    assert win.isVisible(), "测量模式下按 Esc 不能关闭窗口"
    assert win.act_measure_len.isChecked() is False

    # ---- 清除测量 ----
    win.act_measure_clear.trigger()
    _pump(qapp, 1)
    assert view.measures() == []
    assert win._last_measure is None
    win.close()


def test_measure_without_image_is_safe(app_and_win, qapp):
    win = app_and_win
    win._meta = None
    win.act_measure_rect.trigger()
    _pump(qapp, 1)
    assert win.view.measure_tool() is None
    assert win.act_measure_rect.isChecked() is False


# ---------------------------------------------------------------- 伪彩菜单 ----
def test_colormap_menu_updates_render_and_persists(app_and_win, qapp):
    from lumen.config import settings
    win = app_and_win
    old_cm = settings().colormap
    settings().colormap = "gray"
    settings().save()
    try:
        win._colormap = "gray"
        win._rebuild_colormap_menu()
        win.open_path(_need("dcm/ct_single_512.dcm"))
        _pump(qapp, 3)
        assert win.view.has_image()
        # 菜单包含内置四项
        assert set(win._cmap_actions) == {"gray", "invert", "hot", "rainbow"}
        assert win._cmap_actions["gray"].isChecked()

        win._set_colormap("hot")
        _pump(qapp, 3)
        assert win._colormap == "hot" and win._voi_lut is None
        assert win._cmap_actions["hot"].isChecked()
        assert win._display_arr.ndim == 3 and win._display_arr.shape[2] == 3
        assert settings().colormap == "hot"

        # 恢复默认
        win._reset_display_style()
        _pump(qapp, 3)
        assert win._colormap == "gray" and win._display_arr.ndim == 2
        assert settings().colormap == "gray"
    finally:
        settings().colormap = old_cm
        try:
            settings().save()
        except Exception:
            pass


def test_dicom_voi_lut_menu_entry(app_and_win, qapp, tmp_path):
    """带 VOILUTSequence 的文件：伪彩菜单多出 VOI LUT 项，选中后按表渲染。"""
    from pydicom.dataset import Dataset
    from pydicom.sequence import Sequence
    from lumen.config import settings
    from lumen.core.colormap import get_lut
    import pydicom
    import sys as _sys
    if str(ROOT) not in _sys.path:
        _sys.path.insert(0, str(ROOT))
    from tools.make_samples import make_dicom

    base = tmp_path / "base.dcm"
    p = tmp_path / "voi.dcm"
    make_dicom(base, frames=1, rows=32, cols=32)
    ds = pydicom.dcmread(str(base))
    item = Dataset()
    item.LUTDescriptor = [256, 0, 8]
    item.LUTData = np.asarray(range(255, -1, -1), dtype=np.uint16).tobytes()
    item.LUTExplanation = "INVERT RAMP"
    ds.VOILUTSequence = Sequence([item])
    ds.save_as(str(p), enforce_file_format=True)

    old_cm = settings().colormap
    settings().colormap = "gray"
    try:
        win = app_and_win
        win._colormap = "gray"
        win.open_path(p)
        _pump(qapp, 3)
        assert win._source is not None and len(win._source.voi_luts()) == 1
        menu_texts = [a.text() for a in win._cmap_menu.actions()]
        assert any("VOI LUT" in t and "INVERT RAMP" in t for t in menu_texts), menu_texts

        win._set_voi_lut(0)
        _pump(qapp, 2)
        assert win._voi_lut == 0
        assert win._colormap == "gray"
        assert win._display_arr is not None and win._display_arr.ndim == 2

        # 叠加伪彩
        win._set_colormap("rainbow")
        _pump(qapp, 2)
        assert win._voi_lut is None and win._colormap == "rainbow"
        expected = get_lut("rainbow")
        assert win._display_arr.ndim == 3 and win._display_arr.shape[2] == 3
        # 只校验形状/类型（具体像素依赖窗/VOI 计算，已在 core 测试锁住）
        assert win._display_arr.dtype == np.uint8
        assert expected.shape == (256, 3)
    finally:
        settings().colormap = old_cm
        settings().save()
