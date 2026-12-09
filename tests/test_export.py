"""导出引擎测试：位深、格式拒绝、命名、多帧、内存不爆。"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest

from lumen.core.errors import LumenError
from lumen.core.export import (FORMATS, ExportOptions, export_files, unique_path,
                               _plan_output)

SAMPLES = Path(__file__).resolve().parents[1] / "samples"


def _need(rel: str) -> Path:
    p = SAMPLES / rel
    if not p.exists():
        pytest.skip(f"缺少样本 {rel}（先跑 python tools/make_samples.py）")
    return p


def _opts(**kw) -> ExportOptions:
    o = ExportOptions(**kw)
    return o


# ---------------------------------------------------------------- 校验 ----
def test_validate_rejects_16bit_jpeg():
    with pytest.raises(LumenError, match="不支持 16bit"):
        _opts(fmt="jpeg", depth=16).validate()


def test_validate_rejects_16bit_webp_and_bmp():
    for fmt in ("webp", "bmp"):
        with pytest.raises(LumenError):
            _opts(fmt=fmt, depth=16).validate()


def test_validate_accepts_16bit_png_tiff():
    _opts(fmt="png", depth=16).validate()
    _opts(fmt="tiff", depth=16).validate()


def test_validate_rejects_locked_without_window():
    with pytest.raises(LumenError, match="锁定窗"):
        _opts(window_mode="locked").validate()


def test_threads_auto_is_bounded():
    n = ExportOptions().effective_threads()
    assert 1 <= n <= 6


# ---------------------------------------------------------------- 单文件 ----
@pytest.mark.parametrize("fmt,depth", [
    ("png", 8), ("png", 16), ("tiff", 8), ("tiff", 16),
    ("jpeg", 8), ("webp", 8), ("bmp", 8),
])
def test_export_single_bitmap_all_formats(tmp_path, fmt, depth):
    src = _need("bitmap/photo_1500x1000.png")
    rep = export_files([src], tmp_path, _opts(fmt=fmt, depth=depth))
    assert rep.ok_count == 1, rep.failures()
    out = rep.items[0].out
    assert out and out.exists() and out.stat().st_size > 0

    from PIL import Image
    with Image.open(out) as im:
        im.load()
        if depth == 16:
            assert im.mode in ("I;16", "I"), f"{fmt} 16bit 回读 mode={im.mode}"
        else:
            assert im.mode in ("L", "RGB", "RGBA"), f"{fmt} 8bit 回读 mode={im.mode}"


def test_export_16bit_from_16bit_source_is_lossless(tmp_path):
    """16bit TIFF → 16bit PNG 必须保住原始量级，不被压成 8bit。"""
    src = _need("bitmap/gradient16_1200x900.tif")
    rep = export_files([src], tmp_path, _opts(fmt="png", depth=16))
    assert rep.ok_count == 1
    from PIL import Image
    with Image.open(rep.items[0].out) as im:
        arr = np.asarray(im)
    assert arr.dtype == np.uint16
    assert arr.max() > 255, "16bit 数据被压成 8bit 了"


def test_export_dicom_8bit_uses_window(tmp_path):
    """DICOM 8bit 导出应走窗映射，输出要有实际灰阶而不是一片黑。"""
    src = _need("dcm/ct_single_512.dcm")
    rep = export_files([src], tmp_path, _opts(fmt="png", depth=8))
    assert rep.ok_count == 1
    from PIL import Image
    with Image.open(rep.items[0].out) as im:
        arr = np.asarray(im)
    assert arr.dtype == np.uint8
    assert arr.max() - arr.min() > 60, f"灰阶过窄: {arr.min()}–{arr.max()}"


def test_export_dicom_16bit_is_raw_not_windowed(tmp_path):
    """16bit 导出必须是原始 HU 值，不是窗后的 0–255。"""
    src = _need("dcm/ct_single_512.dcm")
    rep = export_files([src], tmp_path, _opts(fmt="tiff", depth=16))
    assert rep.ok_count == 1
    from PIL import Image
    with Image.open(rep.items[0].out) as im:
        arr = np.asarray(im)
    assert arr.dtype == np.uint16
    assert arr.max() > 1000, "16bit 导出被套了窗（值域被压到 0–255）"


def test_export_multiframe_expands(tmp_path):
    src = _need("dcm/ct_series_60.dcm")
    rep = export_files([src], tmp_path, _opts(fmt="png", depth=8, expand_frames=True))
    assert rep.ok_count == 60, f"应展开 60 帧，实际 {rep.ok_count}"
    names = sorted(p.name for p in tmp_path.glob("*.png"))
    assert names[0].endswith("_f001.png") and names[-1].endswith("_f060.png")


def test_export_multiframe_collapsed(tmp_path):
    src = _need("dcm/ct_series_60.dcm")
    rep = export_files([src], tmp_path, _opts(fmt="png", depth=8, expand_frames=False))
    assert rep.ok_count == 1


def test_max_size_downscales(tmp_path):
    src = _need("bitmap/photo_3000x2000.png") if (SAMPLES / "bitmap/photo_3000x2000.png").exists() \
        else _need("bitmap/photo_3000x2000.jpg")
    rep = export_files([src], tmp_path, _opts(fmt="png", depth=8, max_size=1000))
    assert rep.ok_count == 1
    from PIL import Image
    with Image.open(rep.items[0].out) as im:
        assert max(im.size) <= 1000, f"未降采样: {im.size}"


# ---------------------------------------------------------------- 命名 ----
def test_naming_sequence(tmp_path):
    srcs = [_need("bitmap/small_500x333.png")] if (SAMPLES / "bitmap/small_500x333.png").exists() \
        else [_need("bitmap/photo_1500x1000.png")]
    rep = export_files(srcs, tmp_path, _opts(fmt="jpeg", depth=8, naming="sequence", start=7))
    assert rep.ok_count == 1
    assert rep.items[0].out.name == "0007.jpg"


def test_naming_prefix(tmp_path):
    src = _need("bitmap/photo_1500x1000.png")
    rep = export_files([src], tmp_path, _opts(fmt="png", depth=8, naming="prefix",
                                             prefix="pcba", start=1))
    assert rep.items[0].out.name == "pcba_0001.png"


def test_on_exists_rename(tmp_path):
    src = _need("bitmap/photo_1500x1000.png")
    o = _opts(fmt="png", depth=8)
    export_files([src], tmp_path, o)
    rep2 = export_files([src], tmp_path, o)
    assert rep2.ok_count == 1
    assert rep2.items[0].out.name.startswith("photo_1500x1000_1")


def test_on_exists_skip(tmp_path):
    src = _need("bitmap/photo_1500x1000.png")
    o = _opts(fmt="png", depth=8, on_exists="skip")
    export_files([src], tmp_path, o)
    rep = export_files([src], tmp_path, o)
    assert rep.ok_count == 1
    assert "跳过" in rep.items[0].message
    assert rep.items[0].bytes_written == 0


def test_on_exists_overwrite(tmp_path):
    src = _need("bitmap/photo_1500x1000.png")
    o = _opts(fmt="png", depth=8, on_exists="overwrite")
    first = export_files([src], tmp_path, o)
    size1 = first.items[0].out.stat().st_size
    rep = export_files([src], tmp_path, o)
    assert rep.items[0].out == first.items[0].out
    assert rep.items[0].out.stat().st_size == size1


def test_unique_path():
    import tempfile
    d = Path(tempfile.mkdtemp())
    p = d / "a.png"
    p.write_bytes(b"x")
    assert unique_path(p).name == "a_1.png"


def test_plan_output_preserves_subdirs(tmp_path):
    root = tmp_path / "in"
    sub = root / "sub"
    sub.mkdir(parents=True)
    f = sub / "x.dcm"
    out = _plan_output(f, root, tmp_path / "out", _opts(fmt="png"), 0, None)
    assert out.parent == tmp_path / "out" / "sub"


# ---------------------------------------------------------------- 批量 ----
def test_export_batch_all_samples(tmp_path):
    files = sorted(p for p in (SAMPLES / "bitmap").glob("*")
                   if p.suffix.lower() in (".jpg", ".png", ".tif", ".webp", ".bmp", ".gif")
                   and "broken" not in p.name)
    if not files:
        pytest.skip("无样本")
    rep = export_files(files, tmp_path, _opts(fmt="png", depth=8, threads=2))
    assert rep.ok_count == len(files), rep.failures()


def test_export_batch_reports_failures(tmp_path):
    bad = _need("bitmap/broken.jpg")
    rep = export_files([bad], tmp_path, _opts(fmt="png", depth=8))
    assert rep.fail_count == 1
    assert rep.items[0].ok is False
    assert rep.items[0].message


# ---------------------------------------------------------------- 抠图 ----
def _cutout_src(tmp_path):
    """白底 + 深色物体的 PNG。"""
    from PIL import Image
    a = np.zeros((200, 200, 3), np.uint8)
    a[:, :] = (250, 250, 250)
    a[60:140, 60:140] = (30, 40, 60)
    p = tmp_path / "obj.png"
    Image.fromarray(a).save(p)
    return p


def test_export_with_cutout_produces_rgba(tmp_path):
    src = _cutout_src(tmp_path)
    out = tmp_path / "out"
    rep = export_files([src], out, _opts(fmt="png", depth=8, cutout=True))
    assert rep.ok_count == 1, rep.failures()
    from PIL import Image
    with Image.open(rep.items[0].out) as im:
        assert im.mode == "RGBA"
        arr = np.asarray(im)
    transparent = np.count_nonzero(arr[:, :, 3] == 0) / arr[:, :, 3].size
    assert transparent > 0.5, f"透明像素太少: {transparent:.1%}"


def test_export_without_cutout_stays_rgb(tmp_path):
    src = _cutout_src(tmp_path)
    out = tmp_path / "out"
    rep = export_files([src], out, _opts(fmt="png", depth=8))
    from PIL import Image
    with Image.open(rep.items[0].out) as im:
        assert im.mode in ("RGB", "L"), f"未抠图不该有 alpha: {im.mode}"


def test_export_cutout_with_crop(tmp_path):
    src = _cutout_src(tmp_path)
    out = tmp_path / "out"
    rep = export_files([src], out, _opts(fmt="png", depth=8, cutout=True,
                                         cutout_crop=True))
    from PIL import Image
    with Image.open(rep.items[0].out) as im:
        w, h = im.size
    # 物体本身是 80x80（60:140）；羽化 1px 会让边缘半透明，
    # 裁剪时透明边界外扩几个像素，所以略大于 80。
    assert 80 <= w <= 92 and 80 <= h <= 92, f"裁剪后尺寸异常: {w}x{h}"


@pytest.mark.parametrize("fmt,depth", [
    ("jpeg", 8),      # JPEG 无 alpha 通道
    ("bmp", 8),       # BMP 无 alpha 通道
    ("png", 16),      # 16bit 不做抠图（显示语义）
])
def test_export_cutout_rejects_unsupported(fmt, depth):
    with pytest.raises(LumenError):
        _opts(fmt=fmt, depth=depth, cutout=True).validate()


def test_progress_callback(tmp_path):
    srcs = [_need("bitmap/photo_1500x1000.png"), _need("dcm/ct_single_512.dcm")]
    seen = []
    rep = export_files(srcs, tmp_path, _opts(fmt="png", depth=8),
                       progress=lambda d, t, r: seen.append((d, t, r.ok)))
    assert rep.ok_count == 2
    assert seen and seen[-1][0] == seen[-1][1] == 2


def test_cancel_stops_early(tmp_path):
    srcs = [_need("dcm/ct_series_60.dcm")]
    state = {"n": 0}

    def cancelled():
        state["n"] += 1
        return state["n"] > 3

    rep = export_files(srcs, tmp_path,
                       _opts(fmt="png", depth=8, expand_frames=True),
                       is_cancelled=cancelled)
    assert rep.cancelled or rep.ok_count < 60
