"""压缩 DICOM（JPEG2000 / JPEG Baseline 等）解码测试。

对应 P0-1：装 exe 的用户没有 pip，压缩语法必须在程序内就能解开，
且多帧压缩文件必须**按帧解码**（整包 pixel_array 会把整序列一次解出，
60 帧 512² 16bit 就是 +100MB 峰值 +200MB）。
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

from lumen.core.errors import DecoderUnavailable
from lumen.core.registry import open_source

SAMPLES = Path(__file__).resolve().parents[1] / "samples"


def _have_openjpeg() -> bool:
    try:
        import pylibjpeg  # noqa: F401
        import openjpeg  # type: ignore  # noqa: F401
        return True
    except Exception:
        return False


def _make_j2k(path: Path, frames: int = 1, rows: int = 64, cols: int = 64) -> np.ndarray:
    """用 pydicom 的编码器生成 JPEG2000 Lossless 压缩 DICOM。"""
    from pydicom.dataset import FileDataset, FileMetaDataset
    from pydicom.uid import (ExplicitVRLittleEndian, JPEG2000Lossless,
                             generate_uid)

    rng = np.random.default_rng(42)
    shape = (rows, cols) if frames == 1 else (frames, rows, cols)
    vol = (rng.random(shape) * 2048).astype(np.uint16)

    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    meta.MediaStorageSOPInstanceUID = generate_uid()
    # compress() 要求 file_meta 仍是未压缩语法
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    meta.ImplementationClassUID = generate_uid()

    ds = FileDataset(str(path), {}, file_meta=meta, preamble=b"\0" * 128)
    ds.SOPClassUID = meta.MediaStorageSOPClassUID
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    ds.Modality = "CT"
    ds.SpecificCharacterSet = "ISO_IR 192"
    ds.Rows = rows
    ds.Columns = cols
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.BitsAllocated = 16
    ds.BitsStored = 12
    ds.HighBit = 11
    ds.PixelRepresentation = 0
    ds.NumberOfFrames = frames
    ds.PixelData = vol.tobytes()
    ds.compress(JPEG2000Lossless)
    ds.save_as(str(path), enforce_file_format=True)
    return vol


needs_openjpeg = pytest.mark.skipif(
    not _have_openjpeg(), reason="需要 pylibjpeg + pylibjpeg-openjpeg 编码样本")


@needs_openjpeg
def test_j2k_single_frame_lossless(tmp_path):
    p = tmp_path / "j2k_single.dcm"
    vol = _make_j2k(p, frames=1)
    with open_source(p) as src:
        assert src.meta.compressed is True
        assert src.meta.frames == 1
        arr = src.read(0, None)
        assert arr.dtype == np.uint16
        assert np.array_equal(arr, vol), "J2K Lossless 解码必须逐像素无损"
        out = src.render(0, None)
        assert out.dtype == np.uint8 and out.shape == (64, 64)


@needs_openjpeg
def test_j2k_multiframe_reads_each_frame(tmp_path):
    p = tmp_path / "j2k_series.dcm"
    vol = _make_j2k(p, frames=4)
    with open_source(p) as src:
        assert src.meta.frames == 4
        for i in range(4):
            arr = src.read(i, None)
            assert np.array_equal(arr, vol[i]), f"第 {i} 帧内容不对"


@needs_openjpeg
def test_compressed_multiframe_decodes_requested_frame_only(tmp_path, monkeypatch):
    """必须走 ``pixel_array(path, index=i)`` 按帧解码，而不是整包 pixel_array。"""
    p = tmp_path / "j2k_index.dcm"
    vol = _make_j2k(p, frames=3)

    calls: list[tuple] = []
    import pydicom.pixels as px

    real = px.pixel_array

    def spy(source, *args, **kwargs):
        calls.append((str(source), kwargs.get("index")))
        return real(source, *args, **kwargs)

    monkeypatch.setattr(px, "pixel_array", spy)
    with open_source(p) as src:
        arr = src.read(2, None)

    assert np.array_equal(arr, vol[2])
    assert calls and calls[0][1] == 2, f"未按帧参数解码：{calls}"


@needs_openjpeg
def test_compressed_sample_files_if_present():
    """样本脚本生成的压缩样本（缺样本时跳过）。"""
    for name, frames in (("ct_j2k_single_512.dcm", 1), ("ct_j2k_series_8.dcm", 8)):
        p = SAMPLES / "dcm" / name
        if not p.exists():
            pytest.skip(f"缺少压缩样本 {name}")
        with open_source(p) as src:
            assert src.meta.frames == frames
            a = src.read(0, None)
            assert a.dtype == np.uint16
            if frames > 1:
                b = src.read(frames - 1, None)
                assert not np.array_equal(a, b), "多帧压缩样本各帧被读成同一帧"


def test_missing_decoder_message_is_actionable(tmp_path, monkeypatch):
    """解压失败时给的是"缺什么、怎么装"的可读提示，不是堆栈。"""
    p = tmp_path / "fake.dcm"
    # 先用合法 DICOM 头让 DicomSource 构造成功
    if _have_openjpeg():
        _make_j2k(p, frames=1)
    else:
        pytest.skip("无法生成 DICOM 样本")

    import pydicom.pixels as px

    def boom(*a, **k):
        raise RuntimeError("Unable to decompress '1.2.840.10008.1.2.4.90'")

    monkeypatch.setattr(px, "pixel_array", boom)
    # 模拟未装 pylibjpeg
    monkeypatch.setitem(sys.modules, "pylibjpeg", None)

    with open_source(p) as src:
        with pytest.raises(DecoderUnavailable) as ei:
            src.read(0, None)
    msg = str(ei.value)
    assert "pylibjpeg" in msg and "pip install" in msg
    assert "原始错误" in msg
