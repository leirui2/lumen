"""新增能力测试：大图保护、磁盘缓存、ICC、调窗、多文件拖拽语义。

这些都对应真实事故或实测数据：
- 大图保护：10000² 的 16bit 图全量显示 +361MB / 1.25s
- 缩略图缓存：38.2ms/张 vs 元数据 1.6ms/张（15 倍）
- ICC：PySide6 的 convertToColorSpace 是原地修改、返回 None
- 调窗：灵敏度按"拖满视口 = ×2"标定，早期版本拖 60px 就 ×12
"""

from __future__ import annotations

import numpy as np
import pytest

from lumen.config import settings


# ---------------------------------------------------------------- 大图保护 ----
def _fake_meta(width, height, channels=1, bit_depth=16):
    from lumen.core.source import ImageMeta
    from pathlib import Path
    return ImageMeta(path=Path("x.dcm"), width=width, height=height,
                     channels=channels, bit_depth=bit_depth)


def test_full_res_allowed_for_normal_image(app_and_win):
    win = app_and_win
    win._meta = _fake_meta(3072, 3072)
    ok, reason = win._full_res_allowed()
    assert ok, reason


def test_full_res_blocked_by_pixel_count(app_and_win):
    win = app_and_win
    win._meta = _fake_meta(10000, 10000)      # 1 亿像素
    ok, reason = win._full_res_allowed()
    assert not ok
    assert "百万像素" in reason


def test_full_res_blocked_by_side_length(app_and_win):
    win = app_and_win
    win._meta = _fake_meta(20000, 100)        # 单边超限
    ok, reason = win._full_res_allowed()
    assert not ok
    assert "单边" in reason


def test_thresholds_configurable(app_and_win):
    win = app_and_win
    win._meta = _fake_meta(8000, 8000)
    s = settings()
    old = s.max_full_pixels
    try:
        assert not win._full_res_allowed()[0]
        s.max_full_pixels = 100 * 1_000_000
        assert win._full_res_allowed()[0]
    finally:
        s.max_full_pixels = old


# ---------------------------------------------------------------- 磁盘缓存 ----
def test_cache_meta_roundtrip(tmp_path):
    from lumen.core import cache
    from lumen.core.source import ImageMeta

    f = tmp_path / "a.dcm"
    f.write_bytes(b"x" * 100)

    meta = ImageMeta(path=f, format="DICOM", width=512, height=512,
                     bit_depth=16, channels=1, frames=7,
                     extra={"患者姓名 [PatientName]": "TEST"})
    cache.put_meta(f, meta)
    got = cache.get_meta(f)
    assert got is not None
    assert (got.width, got.height, got.frames) == (512, 512, 7)
    assert got.extra["患者姓名 [PatientName]"] == "TEST"


def test_cache_invalidates_on_mtime_change(tmp_path):
    """文件被改写（mtime/size 变）后必须失效，否则显示旧元数据。"""
    import time
    from lumen.core import cache
    from lumen.core.source import ImageMeta

    f = tmp_path / "b.dcm"
    f.write_bytes(b"x" * 100)
    cache.put_meta(f, ImageMeta(path=f, format="DICOM", width=100, height=100))
    assert cache.get_meta(f) is not None

    time.sleep(0.01)
    f.write_bytes(b"y" * 200)          # size 与 mtime 都变
    assert cache.get_meta(f) is None, "文件变了但缓存没失效"


def test_cache_thumb_roundtrip(tmp_path):
    from lumen.core import cache
    f = tmp_path / "c.png"
    f.write_bytes(b"z" * 50)
    px = bytes(range(4 * 4 * 3))
    cache.put_thumb(f, 48, 4, 4, px)
    got = cache.get_thumb(f, 48)
    assert got is not None
    w, h, data = got
    assert (w, h) == (4, 4) and data == px


def test_cache_survives_bad_input(tmp_path):
    """缓存失败绝不能抛异常——它只是优化。"""
    from lumen.core import cache
    missing = tmp_path / "nope.dcm"
    assert cache.get_meta(missing) is None
    assert cache.get_thumb(missing, 48) is None


# ---------------------------------------------------------------- ICC ----
def test_describe_profile_recognises_common():
    from lumen.core.color import describe_profile
    assert describe_profile(None) == "无"
    assert describe_profile(b"...sRGB IEC61966-2.1...") == "sRGB"
    assert describe_profile(b"...Adobe RGB (1998)...") == "Adobe RGB (1998)"
    assert describe_profile(b"...Display P3...") == "Display P3"


def test_convert_returns_same_when_source_is_srgb():
    from lumen.core.color import convert_qimage, srgb_space
    from PySide6.QtGui import QImage

    img = QImage(8, 8, QImage.Format.Format_RGB888)
    img.fill(0x808080)
    out, note = convert_qimage(img, None, srgb_space(), enabled=True)
    assert not out.isNull()
    assert "sRGB" in note


def test_convert_disabled_passthrough():
    from lumen.core.color import convert_qimage
    from PySide6.QtGui import QImage
    img = QImage(4, 4, QImage.Format.Format_RGB888)
    out, note = convert_qimage(img, None, None, enabled=False)
    assert out is img and note == "已关闭"


def test_convert_never_raises_on_garbage_icc():
    """坏 ICC 不能挡住看图。"""
    from lumen.core.color import convert_qimage, srgb_space
    from PySide6.QtGui import QImage
    img = QImage(4, 4, QImage.Format.Format_RGB888)
    out, note = convert_qimage(img, b"not an icc profile at all",
                               srgb_space(), enabled=True)
    assert out is not None and not out.isNull()


def test_monitor_profile_skips_printer():
    """Windows color 目录里混着打印机配置，不能拿来当显示目标。"""
    from lumen.core.color import _is_usable_profile
    from pathlib import Path
    p = Path("CN_IJPrinter_Profile2015.icc")
    assert not _is_usable_profile(p)
    assert not _is_usable_profile(Path("RSWOP.icm"))


# ---------------------------------------------------------------- 调窗 ----
def test_window_drag_sensitivity(app_and_win):
    """拖 60px 不该把窗宽从 400 撑到 5000（早期 bug 是 ×12）。

    直接测数学：_on_win_drag 对非 DicomSource 会早退，所以用真实
    DICOM 样本走一遍完整路径；没有样本就跳过。
    """
    from pathlib import Path
    win = app_and_win
    sample = Path(__file__).resolve().parents[1] / "samples" / "dcm" / "ct_single_512.dcm"
    if not sample.exists():
        pytest.skip("缺少 DICOM 样本")

    win.open_path(str(sample))
    qapp = __import__("PySide6.QtWidgets", fromlist=["QApplication"]).QApplication
    for _ in range(3):
        qapp.processEvents()

    base = win._source.default_window()
    assert base, "样本没有可用窗"
    win._on_win_drag_start()
    before_w = win._win_state[1]

    # 视口宽 772px，拖 60px ≈ 0.0777 的归一化增量
    win._on_win_drag(60 / 772, 0.0)
    c, w = win._win_current
    # 累积 dx=0.0777 -> 系数 (1+0.155)=1.155，窗宽应约为 1.15 倍
    assert w < before_w * 2, f"灵敏度异常：WW 从 {before_w} 跳到 {w}"
    assert w > before_w, "右拖应当增大窗宽"


def test_window_drag_direction_vertical(app_and_win):
    """向上拖应降低窗位（变亮），符合放射科习惯。"""
    from pathlib import Path
    win = app_and_win
    sample = Path(__file__).resolve().parents[1] / "samples" / "dcm" / "ct_single_512.dcm"
    if not sample.exists():
        pytest.skip("缺少 DICOM 样本")

    win.open_path(str(sample))
    qapp = __import__("PySide6.QtWidgets", fromlist=["QApplication"]).QApplication
    for _ in range(3):
        qapp.processEvents()

    win._on_win_drag_start()
    base_c = win._win_state[0]
    win._on_win_drag(0.0, -0.2)          # 向上
    c, _ = win._win_current
    assert c < base_c, f"向上拖应降低窗位，实际 {base_c} -> {c}"


def test_window_reset_restores_default(app_and_win):
    win = app_and_win
    win._win_current = (1.0, 1.0)
    win._source = None
    win._reset_window()                  # 无 source 时不应抛
    assert win._win_current is None


# ---------------------------------------------------------------- 拖拽语义 ----
def test_drop_multiple_same_dir(app_and_win, tmp_path):
    """同目录多文件 → 打开第一个（并进列表）。"""
    from PySide6.QtCore import QMimeData, QUrl, QPointF
    from PySide6.QtGui import QDropEvent
    from PySide6.QtCore import Qt

    win = app_and_win
    files = []
    for i in range(3):
        p = tmp_path / f"{i}.png"
        p.write_bytes(b"x")
        files.append(p)

    md = QMimeData()
    md.setUrls([QUrl.fromLocalFile(str(f)) for f in files])
    ev = QDropEvent(QPointF(10, 10), Qt.DropAction.CopyAction, md,
                    Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    win.dropEvent(ev)
    assert ev.isAccepted()


def test_drop_empty_ignored(app_and_win):
    from PySide6.QtCore import QMimeData, QPointF, Qt
    from PySide6.QtGui import QDropEvent

    win = app_and_win
    md = QMimeData()
    ev = QDropEvent(QPointF(10, 10), Qt.DropAction.CopyAction, md,
                    Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    win.dropEvent(ev)          # 不应抛


# ---- recent folders / multi-window ----



def test_recent_folders_roundtrip(tmp_path, qapp):
    from lumen import config
    before = list(config.settings().get("recent_folders", []))
    d1 = tmp_path / "r1"; d1.mkdir()
    d2 = tmp_path / "r2"; d2.mkdir()
    try:
        config.clear_recent_folders()
        config.add_recent_folder(str(d1))
        config.add_recent_folder(str(d2))
        config.add_recent_folder(str(d1))          # 置顶去重
        got = config.recent_folders()
        assert got[0] == str(d1.resolve())
        assert str(d2.resolve()) in got
        assert len(got) == 2
        config.clear_recent_folders()
        assert config.recent_folders() == []
    finally:
        config.settings().set("recent_folders", before)
        config.settings().save()


def test_open_in_new_window_keeps_primary_session(app_and_win, tmp_path):
    w = app_and_win
    d1 = tmp_path / "d1"; d1.mkdir(); (d1 / "a.png").write_bytes(b"x")
    d2 = tmp_path / "d2"; d2.mkdir(); (d2 / "b.png").write_bytes(b"x")
    w.open_path(d1)
    w2 = w.open_in_new_window(d2)
    try:
        assert w.file_panel.folder() == d1
        assert w2.file_panel.folder() == d2
    finally:
        w2._quitting = True
        w2.close()
