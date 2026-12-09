"""解码层冒烟测试：不启动 GUI，直接验证 registry / 各 source。"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from lumen.core.convert import auto_normalize, downsample, percentile_window
from lumen.core.errors import DecoderUnavailable
from lumen.core.registry import ALL_EXT, is_supported, open_source

SAMPLES = Path(__file__).resolve().parents[1] / "samples"


def _need(rel: str) -> Path:
    p = SAMPLES / rel
    if not p.exists():
        pytest.skip(f"缺少样本 {rel}（先跑 python tools/make_samples.py）")
    return p


@pytest.mark.parametrize("rel,minw,minh", [
    ("bitmap/photo_3000x2000.jpg", 3000, 2000),
    ("bitmap/photo_1500x1000.png", 1500, 1000),
    ("bitmap/alpha_800x600.png", 800, 600),
    ("bitmap/gradient16_1200x900.tif", 1200, 900),
    ("bitmap/small_500x333.webp", 500, 333),
    ("bitmap/small_500x333.bmp", 500, 333),
    ("bitmap/anim_375x250.gif", 375, 250),
])
def test_raster_meta(rel, minw, minh):
    p = _need(rel)
    with open_source(p) as src:
        m = src.meta
        assert (m.width, m.height) == (minw, minh), f"{rel} 尺寸不符: {m.width}x{m.height}"
        assert m.frames >= 1
        arr = src.render(0, 800)
        assert arr.ndim in (2, 3)
        assert arr.dtype == np.uint8
        assert arr.shape[1] <= 800


def test_raster_16bit_stays_16bit():
    p = _need("bitmap/gradient16_1200x900.tif")
    with open_source(p) as src:
        assert src.meta.bit_depth == 16
        arr = src.read(0, None)
        assert arr.dtype == np.uint16
        assert arr.max() > 255, "16bit 数据被过早压成 8bit"


def test_png_alpha_kept():
    p = _need("bitmap/alpha_800x600.png")
    with open_source(p) as src:
        arr = src.read(0, None)
        assert arr.ndim == 3 and arr.shape[2] == 4
        assert arr[..., 3].min() < 32, "alpha 通道丢失"


def _tag(extra: dict, name: str):
    """extra 的键是「中文名 [DicomTag]」形式，按 tag 名模糊查。"""
    for k, v in extra.items():
        if name in k:
            return v
    return None


def test_dicom_single():
    p = _need("dcm/ct_single_512.dcm")
    with open_source(p) as src:
        m = src.meta
        assert (m.width, m.height) == (512, 512)
        assert m.frames == 1
        assert _tag(m.extra, "Modality") == "CT"
        assert _tag(m.extra, "PatientName") == "ZHANG^SAN"
        raw = src.read(0, None)
        assert raw.dtype == np.uint16
        gray = src.render(0, None)          # 默认 WW/WC
        assert gray.dtype == np.uint8
        assert 0 <= gray.min() and gray.max() <= 255


def test_dicom_multiframe_and_seek():
    p = _need("dcm/ct_series_60.dcm")
    with open_source(p) as src:
        assert src.meta.frames == 60
        a = src.read(0, None)
        b = src.read(37, None)
        assert a.shape == b.shape
        assert not np.array_equal(a, b), "帧索引未生效（读出同一帧）"


def test_dicom_window():
    p = _need("dcm/ct_single_512.dcm")
    with open_source(p) as src:
        wide = src.render(0, None, center=40, width=2000)
        narrow = src.render(0, None, center=40, width=80)
        assert wide.std() != narrow.std(), "WW/WC 未生效"


def test_bare_raw_with_sidecar():
    p = _need("raw/cfaraw_1024x768_12bit.raw")
    with open_source(p) as src:
        assert (src.meta.width, src.meta.height) == (1024, 768)
        assert src.meta.bit_depth == 12
        arr = src.read(0, None)
        assert arr.dtype == np.uint16
        gray = src.render(0, None)
        assert gray.dtype == np.uint8


def test_missing_sidecar_raises():
    p = _need("raw/cfaraw_1024x768_12bit.raw")
    bare = p.with_name("no_sidecar.raw")
    bare.write_bytes(p.read_bytes())
    try:
        with pytest.raises(DecoderUnavailable):
            open_source(bare).close()
    finally:
        bare.unlink(missing_ok=True)


def test_svg_and_unknown():
    tmp = SAMPLES / "_tmp.svg"
    tmp.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="200" height="100">'
                   '<rect width="200" height="100" fill="#3d8bfd"/></svg>', encoding="utf-8")
    try:
        with open_source(tmp) as src:
            assert (src.meta.width, src.meta.height) == (200, 100)
            arr = src.render(0, None)
            assert arr.shape[:2] == (100, 200)
    finally:
        tmp.unlink(missing_ok=True)


def test_registry():
    assert ".dcm" in ALL_EXT and ".nef" in ALL_EXT and ".png" in ALL_EXT
    assert is_supported("a.JPG") and is_supported("b.dcm")
    assert not is_supported("c.txt")


def test_helpers():
    a = (np.arange(100, dtype=np.uint16).reshape(10, 10) * 40)
    u8 = auto_normalize(a)
    assert u8.dtype == np.uint8 and u8.max() == 255
    lo, hi = percentile_window(a)
    assert lo < hi
    big = np.zeros((1000, 4000, 3), np.uint8)
    small = downsample(big, 500)
    assert small.shape[1] <= 500 and small.shape[2] == 3


def test_downsample_16bit_keeps_dtype():
    a = np.arange(3072 * 3072, dtype=np.uint16).reshape(3072, 3072)
    s = downsample(a, 1000)
    assert s.dtype == np.uint16
    assert s.shape[1] <= 1000 and s.shape[0] <= 1000


def test_window_lut_matches_float_path():
    """查表窗口必须与 float 路径数值一致（差不超过 1 级）。"""
    from lumen.core.convert import apply_window, window_int
    a = (np.arange(65536, dtype=np.uint16).reshape(256, 256))
    for c, w in ((30000, 60000), (8000, 7000), (100, 50)):
        lut = window_int(a, c, w)
        ref = apply_window(a, c, w)
        assert lut.dtype == np.uint8
        assert int(np.abs(lut.astype(int) - ref.astype(int)).max()) <= 1


def test_window_lut_invert():
    from lumen.core.convert import window_int
    a = np.full((8, 8), 1000, np.uint16)
    assert window_int(a, 1000, 100)[0, 0] == 255 - window_int(a, 1000, 100, invert=True)[0, 0]


def test_window_int_signed_matches_float_path():
    """int16 查表窗口必须与 float 路径一致（含负值区间）。"""
    from lumen.core.convert import apply_window, window_int
    a = (np.arange(65536, dtype=np.int32) - 32768).astype(np.int16).reshape(256, 256)
    for c, w in ((0, 400), (40, 400), (1500, 3000), (-500, 1000)):
        lut = window_int(a, c, w)
        ref = apply_window(a, c, w)
        assert lut.dtype == np.uint8
        assert int(np.abs(lut.astype(int) - ref.astype(int)).max()) <= 1
    # 负值像素不能因为查表偏移而出界
    neg = np.array([[-32768, -1000, 0, 3000]], dtype=np.int16)
    out = window_int(neg, 0, 400)
    assert out[0, 0] == 0 and out[0, 3] == 255


def test_bad_tag_window_is_rejected():
    """工业 DR 常见错误窗：WC/WW 远大于数据跨度，必须回退到自动窗。

    数据只到 12000，而标签写 WC=33497/WW=60043（利用率 12%），
    套用后整图只剩十几级灰阶。
    """
    tmp_dir = SAMPLES / "_tmp_dcm"
    tmp_dir.mkdir(exist_ok=True)
    p = tmp_dir / "bad_window.dcm"
    try:
        _write_dicom_with_window(p, wc=33497, ww=60043)
        from lumen.core.registry import open_source as _open
        with _open(p) as src:
            assert src._try_tag_window(src.read(0, 512)) is False
            c, w = src.default_window()
            assert w < 20000, f"应回退到自动窗，实际 width={w}"
            out = src.render(0, 400)
            assert out.max() > 200, "自动窗后应当亮起来"
    finally:
        p.unlink(missing_ok=True)
        try:
            tmp_dir.rmdir()
        except OSError:
            pass


def _write_dicom_signed(path, frames: int = 1):
    """写一个 PixelRepresentation=1 的有符号 DICOM（值域含负值）。"""
    import pydicom
    from pydicom.dataset import FileDataset, FileMetaDataset
    from pydicom.uid import ExplicitVRLittleEndian, generate_uid

    rows = cols = 256
    vol = (np.arange(frames * rows * cols, dtype=np.int32) - 32768).astype(np.int16).reshape(frames, rows, cols)

    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset(str(path), {}, file_meta=meta, preamble=b"\0" * 128)
    ds.SOPClassUID = meta.MediaStorageSOPClassUID
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    ds.Modality = "CT"
    ds.Rows, ds.Columns = rows, cols
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.BitsAllocated = 16
    ds.BitsStored = 16
    ds.HighBit = 15
    ds.PixelRepresentation = 1
    ds.RescaleSlope = 1.0
    ds.RescaleIntercept = -1024.0
    ds.NumberOfFrames = frames
    ds.PixelData = vol.tobytes()
    ds.save_as(str(path), enforce_file_format=True)


def test_dicom_signed_pixels_read_correct():
    """PixelRepresentation=1 必须按有符号读，不能整体 +32768 偏置。

    若误按无符号读：负值区间被映射到 32768..65535，配合 RescaleIntercept
    后 HU 值整体错位，窗统计全错。
    """
    tmp_dir = SAMPLES / "_tmp_dcm_signed"
    tmp_dir.mkdir(exist_ok=True)
    p = tmp_dir / "signed.dcm"
    try:
        _write_dicom_signed(p)
        from lumen.core.registry import open_source as _open
        with _open(p) as src:
            raw = src.read(0, None)
            assert raw.dtype == np.int16, f"应读成 int16，实际 {raw.dtype}"
            # 源第一个像素是 -32768，必须原样回来，而非 32768
            assert int(raw[0, 0]) == -32768, f"有符号值被偏置: {raw[0, 0]}"
            out = src.render(0, 400)
            assert out.dtype == np.uint8 and out.max() > 200, "有符号 CT 应正常出图"
    finally:
        p.unlink(missing_ok=True)
        try:
            tmp_dir.rmdir()
        except OSError:
            pass


def test_dicom_frame_cache_never_holds_full_frame():
    """缓存只保留降采样结果，全帧（target_w=None）读完即弃。

    一张 256² int16 全帧 128KB，多次 read(None) 不能驻留；read(target_w)
    应当命中缓存而非重复解码。
    """
    tmp_dir = SAMPLES / "_tmp_dcm_cache"
    tmp_dir.mkdir(exist_ok=True)
    p = tmp_dir / "signed.dcm"
    try:
        _write_dicom_signed(p, frames=1)
        from lumen.core.registry import open_source as _open
        with _open(p) as src:
            _ = src.read(0, None)
            assert src._cache is None, "全帧读后不应进缓存"
            small = src.read(0, 128)
            assert src._cache is not None and src._cache[0] == (0, 128), "降采样结果应缓存"
            cached = src.read(0, 128)
            assert cached is src._cache[1], "同 target_w 应命中同一缓存对象"
            # 换一个 target_w 不命中旧缓存
            other = src.read(0, 64)
            assert other is not small
            assert src._cache[0] == (0, 64)
    finally:
        p.unlink(missing_ok=True)
        try:
            tmp_dir.rmdir()
        except OSError:
            pass


def _write_dicom_with_window(path, wc, ww):
    import pydicom
    from pydicom.dataset import FileDataset, FileMetaDataset
    from pydicom.uid import ExplicitVRLittleEndian, generate_uid

    rows = cols = 256
    yy, xx = np.mgrid[0:rows, 0:cols].astype(np.float32)
    vol = np.clip(4000 + 3000 * (xx / cols) + 2000 * np.sin(yy / 30.0), 0, 12000).astype(np.uint16)

    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.1"
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset(str(path), {}, file_meta=meta, preamble=b"\0" * 128)
    ds.SOPClassUID = meta.MediaStorageSOPClassUID
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    ds.Modality = "DR"
    ds.Rows, ds.Columns = rows, cols
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.BitsAllocated = 16
    ds.BitsStored = 16
    ds.HighBit = 15
    ds.PixelRepresentation = 0
    ds.WindowCenter = wc
    ds.WindowWidth = ww
    ds.PixelData = vol.tobytes()
    ds.save_as(str(path), enforce_file_format=True)


def test_broken_files_raise():
    p = _need("bitmap/broken.jpg")
    with pytest.raises(Exception):
        open_source(p).close()
