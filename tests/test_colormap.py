"""伪彩与 DICOM VOI LUT 测试（P1-2）。"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

from lumen.core.colormap import (COLORMAP_LABELS, COLORMAPS, apply_colormap,
                                 apply_voi_lut, get_lut, parse_voi_luts)

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# ---------------------------------------------------------------- 内置 LUT ----
def test_builtin_luts_shape_and_endpoints():
    assert set(COLORMAPS) == set(COLORMAP_LABELS)
    for name in COLORMAPS:
        lut = get_lut(name)
        assert lut.shape == (256, 3) and lut.dtype == np.uint8
    gray = get_lut("gray")
    assert np.array_equal(gray[:, 0], np.arange(256))
    assert np.array_equal(gray, gray[:, [0, 0, 0]])

    inv = get_lut("invert")
    assert np.array_equal(inv, 255 - gray)

    hot = get_lut("hot")
    assert tuple(hot[0]) == (0, 0, 0)
    assert tuple(hot[255]) == (255, 255, 255)
    assert hot[85][0] > hot[85][1] or hot[100][1] > 0   # 中间出现红→黄过渡

    rb = get_lut("rainbow")
    # 起点偏蓝、终点偏红，中间有绿色
    assert rb[0][2] >= rb[0][0] and rb[255][0] >= rb[255][2]
    assert rb[128][1] > 200
    assert not np.array_equal(hot, rb)


def test_apply_colormap_behaviour():
    g = np.array([[0, 128], [255, 64]], dtype=np.uint8)
    assert apply_colormap(g, None) is g
    assert apply_colormap(g, "gray") is g
    rgb = apply_colormap(g, "hot")
    assert rgb.shape == (2, 2, 3) and rgb.dtype == np.uint8
    assert tuple(rgb[0, 0]) == (0, 0, 0)
    assert tuple(rgb[1, 0]) == (255, 255, 255)

    # 彩色输入：伪彩无意义，原样返回
    rgb_in = np.zeros((4, 4, 3), np.uint8)
    assert apply_colormap(rgb_in, "hot") is rgb_in
    # 16bit 输入先归一化
    out16 = apply_colormap(np.full((2, 2), 65535, np.uint16), "rainbow")
    assert out16.shape == (2, 2, 3)
    with pytest.raises(ValueError):
        apply_colormap(g, "nope")


# ---------------------------------------------------------------- VOI LUT ----
def _dicom_with_voi(path: Path, out: Path, lut_values=None, bits: int = 8):
    from pydicom.dataset import Dataset
    from pydicom.sequence import Sequence
    from tools.make_samples import make_dicom
    import pydicom

    make_dicom(path, frames=1, rows=32, cols=32)
    ds = pydicom.dcmread(str(path))
    item = Dataset()
    vals = lut_values if lut_values is not None else list(range(256))
    n = len(vals)
    item.LUTDescriptor = [n, 0, bits]
    if bits > 8:
        item.LUTData = np.asarray(vals, dtype=np.uint16).tobytes()
    else:
        # 模拟真实设备的 OW 16bit 编码（pydicom 默认 OW 会按 2 字节存）
        item.LUTData = np.asarray(vals, dtype=np.uint16).tobytes()
    item.LUTExplanation = "INVERT RAMP"
    ds.VOILUTSequence = Sequence([item])
    ds.save_as(str(out), enforce_file_format=True)
    return out


def test_parse_voi_luts_plain_dataset():
    from pydicom.dataset import Dataset
    from pydicom.sequence import Sequence
    ds = Dataset()
    it = Dataset()
    it.LUTDescriptor = [256, 10, 8]
    it.LUTData = np.arange(256, dtype=np.uint16).tobytes()
    it.LUTExplanation = "RAMP"
    ds.VOILUTSequence = Sequence([it])
    luts = parse_voi_luts(ds)
    assert len(luts) == 1
    assert luts[0]["name"] == "RAMP"
    assert luts[0]["first"] == 10
    assert luts[0]["data"].dtype == np.uint8
    assert np.array_equal(luts[0]["data"], np.arange(256, dtype=np.uint8))

    # 16bit 输出表自动压缩到显示 8bit
    ds2 = Dataset()
    it2 = Dataset()
    it2.LUTDescriptor = [4, 0, 16]
    it2.LUTData = np.array([0, 21845, 43690, 65535], dtype=np.uint16).tobytes()
    ds2.VOILUTSequence = Sequence([it2])
    luts2 = parse_voi_luts(ds2)
    assert luts2[0]["name"].startswith("VOI LUT")
    assert list(luts2[0]["data"]) == [0, 85, 170, 255]

    # 坏条目跳过而不是抛异常
    ds3 = Dataset()
    bad = Dataset()
    bad.LUTDescriptor = [4, 0, 8]
    ds3.VOILUTSequence = Sequence([bad])
    assert parse_voi_luts(ds3) == []
    assert parse_voi_luts(Dataset()) == []


def test_apply_voi_lut_clips_and_maps():
    lut = np.array([0, 100, 200, 255], dtype=np.uint8)
    vals = np.array([-10, 0, 1, 2, 99], dtype=np.int16)
    out = apply_voi_lut(vals, first=0, lut=lut)
    assert list(out) == [0, 0, 100, 200, 255]
    # first 偏移
    out2 = apply_voi_lut(np.array([10, 11, 12], np.uint16), first=10, lut=lut)
    assert list(out2) == [0, 100, 200]
    # 浮点值四舍五入
    out3 = apply_voi_lut(np.array([0.6, 1.4], np.float32), first=0, lut=lut)
    assert list(out3) == [100, 100]


def test_dicom_source_renders_voi_lut(tmp_path):
    from lumen.core.registry import open_source
    base = tmp_path / "ct.dcm"
    out = tmp_path / "ct_voi.dcm"
    inv = list(range(255, -1, -1))
    _dicom_with_voi(base, out, lut_values=inv)

    with open_source(out) as src:
        luts = src.voi_luts()
        assert len(luts) == 1
        assert luts[0]["name"] == "INVERT RAMP"
        assert luts[0]["entries"] == 256 and luts[0]["first"] == 0

        raw = src.read(0, None)
        slope, intercept = src.value_transform()
        vals = raw.astype(np.float32) * slope + intercept
        idx = np.clip(np.rint(vals).astype(np.int32), 0, 255)
        expected_gray = np.asarray(inv, dtype=np.uint8)[idx]

        got = src.render(0, None, voi_lut=0)
        assert got.shape == raw.shape and got.dtype == np.uint8
        assert np.array_equal(got, expected_gray)

        # 叠加伪彩：VOI LUT 输出当灰度再套 hot
        got_hot = src.render(0, None, voi_lut=0, colormap="hot")
        assert got_hot.ndim == 3 and got_hot.shape[2] == 3
        assert np.array_equal(got_hot, get_lut("hot")[expected_gray])

        # 越界的 voi_lut 索引退回普通窗显示（不崩）
        default = src.render(0, None)
        assert np.array_equal(src.render(0, None, voi_lut=99), default)


def test_dicom_without_voi_lut_returns_empty(tmp_path):
    from lumen.core.registry import open_source
    from tools.make_samples import make_dicom
    p = tmp_path / "plain.dcm"
    make_dicom(p, frames=1, rows=32, cols=32)
    with open_source(p) as src:
        assert src.voi_luts() == []


def test_raster_render_supports_colormap(tmp_path):
    """灰度位图（16bit TIFF）也能套伪彩；彩色图忽略伪彩。"""
    from PIL import Image
    from lumen.core.registry import open_source
    p16 = tmp_path / "g16.tif"
    arr = (np.linspace(0, 4095, 64 * 64).reshape(64, 64)).astype(np.uint16)
    Image.fromarray(arr).save(p16)
    with open_source(p16) as src:
        gray = src.render(0, None)
        hot = src.render(0, None, colormap="hot")
        assert gray.ndim == 2 and hot.ndim == 3
        assert np.array_equal(hot, get_lut("hot")[gray])

    prgb = tmp_path / "c.png"
    Image.fromarray(np.zeros((8, 8, 3), np.uint8)).save(prgb)
    with open_source(prgb) as src:
        out = src.render(0, None, colormap="hot")
        assert out.ndim == 3 and out.shape[2] == 3
