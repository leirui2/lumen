"""相机 RAW 解码选项测试（P1-3）：demosaic 算法与 half_size 开关。"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import numpy as np
import pytest

from lumen.config import settings
from lumen.core.raw import (RAW_DEMOSAIC_CHOICES, CameraRawSource,
                            normalize_demosaic)


def test_normalize_demosaic():
    for name in RAW_DEMOSAIC_CHOICES:
        assert normalize_demosaic(name.lower()) == name
        assert normalize_demosaic(f" {name} ") == name
    assert normalize_demosaic("dcb") == "DCB"
    assert normalize_demosaic(None) == "AHD"
    assert normalize_demosaic("") == "AHD"
    assert normalize_demosaic("BOGUS") == "AHD"


class _FakeRaw:
    def __init__(self, calls):
        self._calls = calls

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def postprocess(self, **kwargs):
        self._calls.append(kwargs)
        return np.zeros((4, 4, 3), np.uint8)


def _install_fake_rawpy(monkeypatch, calls):
    mod = types.ModuleType("rawpy")

    class DemosaicAlgorithm:
        AHD = "ALG:AHD"
        DCB = "ALG:DCB"
        VNG = "ALG:VNG"
        PPG = "ALG:PPG"
        LINEAR = "ALG:LINEAR"

    mod.DemosaicAlgorithm = DemosaicAlgorithm

    def imread(path):
        return _FakeRaw(calls)

    mod.imread = imread
    monkeypatch.setitem(sys.modules, "rawpy", mod)
    return DemosaicAlgorithm


def _make_raw_path(tmp_path: Path) -> Path:
    p = tmp_path / "shot.nef"
    # 最小 TIFF 头（II*\0 + IFD 偏移）；内容解析不出宽度也不影响选项测试
    p.write_bytes(b"II*\x00\x08\x00\x00\x00\x00\x00\x00\x00\x00\x00")
    return p


def test_raw_read_passes_demosaic_and_half_size(tmp_path, monkeypatch):
    calls: list[dict] = []
    algo = _install_fake_rawpy(monkeypatch, calls)
    s = settings()
    monkeypatch.setattr(s, "raw_demosaic", "DCB")
    monkeypatch.setattr(s, "raw_half_size", False)

    src = CameraRawSource(_make_raw_path(tmp_path))
    src.meta.width = 3000
    src.read(0, None)
    kw = calls[-1]
    assert kw["demosaic_algorithm"] == algo.DCB
    assert kw["half_size"] is False
    assert kw["output_bps"] == 8 and kw["use_camera_wb"] is True

    # VNG
    monkeypatch.setattr(s, "raw_demosaic", "VNG")
    src.read(0, None)
    assert calls[-1]["demosaic_algorithm"] == algo.VNG

    # 非法算法名回退 AHD，不抛异常
    monkeypatch.setattr(s, "raw_demosaic", "nonsense")
    src.read(0, None)
    assert calls[-1]["demosaic_algorithm"] == algo.AHD


def test_raw_half_size_switch_and_auto(tmp_path, monkeypatch):
    calls: list[dict] = []
    _install_fake_rawpy(monkeypatch, calls)
    s = settings()
    src = CameraRawSource(_make_raw_path(tmp_path))
    src.meta.width = 3000

    # 强制半尺寸：即使请求全分辨率也走 half_size
    monkeypatch.setattr(s, "raw_demosaic", "AHD")
    monkeypatch.setattr(s, "raw_half_size", True)
    src.read(0, None)
    assert calls[-1]["half_size"] is True

    # 关掉强制：全分辨率请求不半尺寸；小目标宽度仍自动半尺寸（省 4 倍内存）
    monkeypatch.setattr(s, "raw_half_size", False)
    src.read(0, 2000)          # 2000*2 = 4000 > 3000 → 不自动
    assert calls[-1]["half_size"] is False
    src.read(0, 1200)          # 1200*2 = 2400 <= 3000 → 自动半尺寸
    assert calls[-1]["half_size"] is True


def test_raw_options_dialog(qapp):
    from lumen.ui.settings_dialog import RawOptionsDialog
    dlg = RawOptionsDialog("DCB", True)
    try:
        assert dlg.values() == ("DCB", True)
        assert "半尺寸" in dlg.summary() and "DCB" in dlg.summary()
        # 非法/空值回退 AHD
        dlg2 = RawOptionsDialog("garbage", False)
        assert dlg2.values() == ("AHD", False)
        assert dlg2.summary() == "AHD · 全尺寸"
        # 切换控件后取值联动
        idx = dlg.cb_algo.findData("VNG")
        assert idx >= 0
        dlg.cb_algo.setCurrentIndex(idx)
        dlg.chk_half.setChecked(False)
        assert dlg.values() == ("VNG", False)
    finally:
        dlg.deleteLater()
