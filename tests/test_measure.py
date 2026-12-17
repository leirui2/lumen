"""测量工具核心数学测试（P1-1）：长度/角度/矩形 ROI/物理单位换算。"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pytest

from lumen.core.measure import (angle_deg, compute_measurement, distance_mm,
                                distance_px, measure_angle, measure_length,
                                measure_rect, rect_pixel_bounds, roi_stats)

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# ---------------------------------------------------------------- 几何 ----
def test_length_px_and_mm():
    dx, dy, px = distance_px((0.0, 0.0), (3.0, 4.0))
    assert (dx, dy, px) == (3.0, 4.0, 5.0)
    # spacing = (row_mm, col_mm)：y 方向用 row，x 方向用 col
    mm = distance_mm((0.0, 0.0), (3.0, 4.0), (0.5, 0.25))
    assert mm == pytest.approx(math.hypot(3 * 0.25, 4 * 0.5))
    assert distance_mm((0, 0), (3, 4), None) is None
    m = measure_length((10.0, 10.0), (13.0, 14.0), spacing=(0.5, 0.25))
    assert m.kind == "length"
    assert m.px == pytest.approx(5.0)
    assert m.mm == pytest.approx(2.1360009, rel=1e-5)
    assert "5.0 px" in m.label and "2.14 mm" in m.label


def test_angle_degrees():
    assert angle_deg((1, 0), (0, 0), (0, 1)) == pytest.approx(90.0)
    assert angle_deg((1, 0), (0, 0), (-1, 0)) == pytest.approx(180.0)
    assert angle_deg((2, 0), (0, 0), (5, 0)) == pytest.approx(0.0)
    assert angle_deg((0, 0), (0, 0), (1, 1)) == 0.0      # 零长度向量不炸
    assert angle_deg((1, 1), (0, 0), (2, 2)) == pytest.approx(0.0, abs=1e-4)
    m = measure_angle((10, 0), (0, 0), (0, 10))
    assert m.angle_deg == pytest.approx(90.0)
    assert m.label == "90.0°"


def test_rect_pixel_bounds_clipped():
    assert rect_pixel_bounds((5.2, 7.9), (1.1, 2.2)) == (1, 2, 6, 8)
    assert rect_pixel_bounds((-5, -5), (999, 999), shape=(10, 20)) == (0, 0, 20, 10)


# ---------------------------------------------------------------- ROI ----
def _ramp(h=10, w=10):
    return (np.arange(h * w, dtype=np.uint16).reshape(h, w) * 3 + 100)


def test_roi_stats_pixel_and_physical_units():
    arr = _ramp()
    p1, p2 = (2.0, 2.0), (5.0, 5.0)       # x 2..4, y 2..4 → 3×3=9 px
    st = roi_stats(arr, p1, p2)
    region = arr[2:5, 2:5].astype(np.float64)
    assert st.count == 9 and st.width_px == 3 and st.height_px == 3
    assert st.area_px == 9
    assert st.mean == pytest.approx(region.mean())
    assert st.std == pytest.approx(region.std())

    # 加间距 (row=0.5, col=0.25) 与 rescale (slope=2, intercept=-1024)
    st2 = roi_stats(arr, p1, p2, spacing=(0.5, 0.25), slope=2.0, intercept=-1024.0)
    assert st2.width_mm == pytest.approx(3 * 0.25)
    assert st2.height_mm == pytest.approx(3 * 0.5)
    assert st2.area_mm2 == pytest.approx(9 * 0.5 * 0.25)
    assert st2.mean == pytest.approx(region.mean() * 2.0 - 1024.0)
    assert st2.std == pytest.approx(region.std() * 2.0)
    assert st2.min == pytest.approx(region.min() * 2.0 - 1024.0)
    assert st2.max == pytest.approx(region.max() * 2.0 - 1024.0)


def test_roi_stats_source_scale_for_downsampled_array():
    arr = _ramp()
    # 数组坐标 (1,1)-(3,3) 是 2×2；源图是 2 倍分辨率 → 源 4×4=16 px²
    st = roi_stats(arr, (1.0, 1.0), (3.0, 3.0), source_scale=2.0,
                   spacing=(0.5, 0.5))
    assert st.width_px == 4 and st.height_px == 4
    assert st.area_px == 16
    assert st.area_mm2 == pytest.approx(16 * 0.25)
    assert st.count == 4, "统计只基于数组里的 4 个像素，面积才按源像素折算"


def test_roi_stats_rgb_and_empty_region():
    rgb = np.zeros((4, 4, 3), np.uint8)
    rgb[..., 0] = 255
    st = roi_stats(rgb, (0, 0), (4, 4))
    assert st.mean == pytest.approx(76.0, abs=1.0)   # (77*255)>>8 = 76
    assert st.area_px == 16

    st_empty = roi_stats(np.zeros((4, 4), np.uint8), (10, 10), (20, 20))
    assert st_empty.count == 0 and st_empty.area_px == 0
    assert roi_stats(np.zeros((4, 4), np.uint8), (2, 2), (2, 2)).count == 0


# ---------------------------------------------------------------- 组装 ----
def test_measure_rect_labels_and_dispatch():
    arr = _ramp()
    m = measure_rect((2, 2), (5, 5), arr, spacing=(0.5, 0.25))
    assert m.kind == "rect" and m.roi is not None
    assert "面积 9 px²" in m.label
    assert "1.12 mm²" in m.label             # 9 * 0.5 * 0.25 = 1.125
    assert "均值" in m.label and "标准差" in m.label

    geom = measure_rect((2, 2), (5, 5), None)
    assert "面积 9 px²" in geom.label and "均值" not in geom.label

    m2 = compute_measurement("length", [(0, 0), (6, 8)])
    assert m2.kind == "length" and m2.px == pytest.approx(10.0)
    m3 = compute_measurement("angle", [(1, 0), (0, 0), (0, 1)])
    assert m3.angle_deg == pytest.approx(90.0)
    m4 = compute_measurement("rect", [(2, 2), (5, 5)], arr)
    assert m4.roi.count == 9
    with pytest.raises(ValueError):
        compute_measurement("length", [(0, 0)])
    with pytest.raises(ValueError):
        compute_measurement("distance", [(0, 0), (1, 1)])


# ---------------------------------------------------------------- DICOM 标定 ----
def _make_dicom_with_spacing(path: Path):
    from tools.make_samples import make_dicom
    import pydicom
    make_dicom(path, frames=1, rows=32, cols=32)
    ds = pydicom.dcmread(str(path))
    ds.PixelSpacing = [0.5, 0.25]
    ds.RescaleSlope = 2.0
    ds.RescaleIntercept = -1000.0
    ds.save_as(str(path), enforce_file_format=True)


def test_dicom_pixel_spacing_and_value_transform(tmp_path):
    from lumen.core.registry import open_source
    p = tmp_path / "spacing.dcm"
    _make_dicom_with_spacing(p)
    with open_source(p) as src:
        assert src.pixel_spacing() == (0.5, 0.25)
        assert src.value_transform() == (2.0, -1000.0)


def test_raster_spacing_is_none(tmp_path):
    from PIL import Image
    from lumen.core.registry import open_source
    p = tmp_path / "a.png"
    Image.fromarray(np.zeros((8, 8, 3), np.uint8)).save(p)
    with open_source(p) as src:
        assert src.pixel_spacing() is None
        assert src.value_transform() == (1.0, 0.0)
