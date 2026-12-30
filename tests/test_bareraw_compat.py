"""裸 RAW 兼容性：自动推断 / 对话框参数 / 稳健窗 / sidecar / 缓存绕过。

对应厂家现场问题：`3.raw` 这类无头 16bit 小端 RAW 没有文件头，
Lumen 原先只认同名 sidecar，缺了就直接「缺依赖」，没有 ImageJ 那种
「填宽高就能打开」的路。这里锁住四件事：
1. 已知规格（前缀 / 字节数）能自动打开，且不猜未知规格；
2. 推断不到时抛 RawGeometryRequired 并给出预填候选，由对话框校验；
3. 显示用稳健窗（剔除 0 遮罩 / 20000 占位码），不能再发白；
4. 写 sidecar 后下次自动识别，且裸 RAW 不走会误命中的 meta 缓存。
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from lumen.core.bareraw import (BareRawSource, RawGeometryRequired,
                                infer_geometry, propose_geometry,
                                robust_display, validate_geometry,
                                write_sidecar)
from lumen.core.convert import auto_normalize
from lumen.core.errors import DecoderUnavailable
from lumen.core.registry import open_source


def _write_raw(path: Path, w: int, h: int, value: int = 0) -> Path:
    np.full((h, w), int(value), dtype="<u2").tofile(path)
    return path


def _write_iraw(path: Path, w: int, h: int, value: int = 10000,
                header_bytes: int = 128, bits: int = 16,
                channels: int = 1, byte_order: int = 0,
                version: int = 1) -> Path:
    """按 IRAW 布局写一个带文件头的 RAW（与 bareraw.sniff_iraw 对齐）。"""
    import struct

    head = bytearray(header_bytes)
    head[0:4] = b"IRAW"
    struct.pack_into("<7I", head, 4, version, header_bytes, w, h,
                     bits, channels, byte_order)
    arr = np.full((h, w) if channels == 1 else (h, w, channels),
                  int(value), dtype="<u2")
    with open(path, "wb") as f:
        f.write(head)
        arr.tofile(f)
    return path


# ---------------------------------------------------------------- 自动推断 ----
def test_infer_by_prefix_and_by_size(tmp_path):
    # 前缀 PE，字节数吻合 → 按前缀
    p1 = _write_raw(tmp_path / "PE644021-9.raw", 1000, 1500)
    cfg, note = infer_geometry(p1)
    assert (cfg["width"], cfg["height"], cfg["bit_depth"]) == (1000, 1500, 16)
    assert "前缀 PE" in note

    # 无前缀（如 3.raw）→ 按字节数命中 1300×1800
    p2 = _write_raw(tmp_path / "3.raw", 1300, 1800)
    cfg, note = infer_geometry(p2)
    assert (cfg["width"], cfg["height"]) == (1300, 1800)
    assert "文件大小" in note

    # 前缀 PE 但字节数对不上（1200×1650）：前缀不可信，按字节数兜底
    p3 = _write_raw(tmp_path / "PE_bad.raw", 1200, 1650)
    cfg, note = infer_geometry(p3)
    assert (cfg["width"], cfg["height"]) == (1200, 1650)
    assert "文件大小" in note

    # 未知大小：绝不猜
    p4 = _write_raw(tmp_path / "odd.raw", 20, 20)
    assert infer_geometry(p4) == (None, "")


def test_auto_open_without_sidecar_and_mark_source(tmp_path):
    p = _write_raw(tmp_path / "3.raw", 1300, 1800, value=10000)
    with open_source(p) as src:
        assert isinstance(src, BareRawSource)
        assert (src.meta.width, src.meta.height) == (1300, 1800)
        assert "推断" in src.meta.extra["尺寸来源"]
        arr = src.read(0)
        assert arr.shape == (1800, 1300) and arr.dtype == np.uint16
        assert int(arr[0, 0]) == 10000


def test_unknown_size_raises_geometry_required(tmp_path):
    # 有前缀候选可预填
    p1 = _write_raw(tmp_path / "PF_truncated.raw", 20, 20)
    with pytest.raises(RawGeometryRequired) as ei:
        BareRawSource(p1)
    assert isinstance(ei.value, DecoderUnavailable)
    assert ei.value.suggested["width"] == 1300
    assert ei.value.suggested["height"] == 1800

    # 无任何候选
    p2 = _write_raw(tmp_path / "mystery.raw", 20, 20)
    with pytest.raises(RawGeometryRequired) as ei2:
        open_source(p2)
    assert ei2.value.suggested is None


def test_propose_geometry_priority(tmp_path):
    # 1) 描述文件优先：函数里写「之前的配置」优先于推断
    p = _write_raw(tmp_path / "3.raw", 1300, 1800)
    write_sidecar(p, {"width": 1200, "height": 1950, "bit_depth": 16,
                      "channels": 1, "byte_order": "little", "header_bytes": 0})
    cfg, note = propose_geometry(p)
    assert (cfg["width"], cfg["height"]) == (1200, 1950)
    assert "描述文件" in note and "3.raw.json" in note

    # 2) 无描述文件 → 自动推断
    p2 = _write_raw(tmp_path / "auto.raw", 1000, 1500)
    cfg, note = propose_geometry(p2)
    assert (cfg["width"], cfg["height"]) == (1000, 1500)
    assert "自动推断" in note and "文件大小" in note

    # 3) 推断不到 → 传入候选（来自 RawGeometryRequired.suggested）
    p3 = _write_raw(tmp_path / "odd.raw", 20, 10)
    cfg, note = propose_geometry(p3, {"width": 20, "height": 10})
    assert (cfg["width"], cfg["height"]) == (20, 10) and "候选" in note

    # 4) 什么都没有 → 默认 1000×1500 并明确提示需手动填写
    cfg, note = propose_geometry(p3)
    assert (cfg["width"], cfg["height"]) == (1000, 1500)
    assert "未识别" in note


# ---------------------------------------------------------------- 文件头 ----
def test_sniff_iraw_header(tmp_path):
    from lumen.core.bareraw import sniff_iraw

    p = _write_iraw(tmp_path / "hdr.raw", 40, 30, value=10000)
    cfg, note = sniff_iraw(p)
    assert cfg is not None
    assert (cfg["width"], cfg["height"], cfg["bit_depth"], cfg["channels"]) == (40, 30, 16, 1)
    assert (cfg["byte_order"], cfg["header_bytes"]) == ("little", 128)
    assert "IRAW" in note

    # 字节数不吻合（截断）→ 不认
    bad = tmp_path / "trunc.raw"
    bad.write_bytes(p.read_bytes()[:-2])
    assert sniff_iraw(bad) == (None, "")
    # 版本不对 → 不认
    p2 = _write_iraw(tmp_path / "v2.raw", 40, 30, version=2)
    assert sniff_iraw(p2) == (None, "")
    # 头部不足 32 字节
    p3 = tmp_path / "short.raw"
    p3.write_bytes(b"IRAW\x01\x00")
    assert sniff_iraw(p3) == (None, "")


def test_open_headered_raw_without_dialog_or_sidecar(tmp_path):
    p = _write_iraw(tmp_path / "hdr.raw", 40, 30, value=10000)
    with open_source(p) as src:
        assert isinstance(src, BareRawSource)
        assert (src.meta.width, src.meta.height) == (40, 30)
        assert "文件头 IRAW" in src.meta.extra["尺寸来源"]
        assert "描述文件" not in src.meta.extra
        arr = src.read(0)
        assert arr.shape == (30, 40) and int(arr[0, 0]) == 10000
        assert src.config()["header_bytes"] == 128

    cfg, note = propose_geometry(p)
    assert (cfg["width"], cfg["height"]) == (40, 30)
    assert "文件头 IRAW" in note


def test_sidecar_overrides_header_and_override_overrides_all(tmp_path):
    p = _write_iraw(tmp_path / "hdr.raw", 40, 30, value=10000)
    # sidecar 写另一组同样字节数的合法拆法 60×20（都是 1200 像素）
    write_sidecar(p, {"width": 60, "height": 20, "bit_depth": 16, "channels": 1,
                      "byte_order": "little", "header_bytes": 128})
    with open_source(p) as src:
        assert (src.meta.width, src.meta.height) == (60, 20)
        assert "sidecar" in src.meta.extra["尺寸来源"]
    # override（本次显式指定）优先级最高
    with open_source(p, raw_override={"width": 40, "height": 30}) as src2:
        assert (src2.meta.width, src2.meta.height) == (40, 30)
        assert src2.meta.extra["尺寸来源"] == "打开时手动指定"


def test_tiff_and_dng_sniff_for_raw_suffix(tmp_path):
    import struct

    from PIL import Image

    from lumen.core.registry import sniff_tiff_kind

    # 普通 16bit TIFF 容器，但后缀叫 .raw → 走 RasterSource（Pillow）
    p = tmp_path / "tiff_as.raw"
    arr = np.arange(12 * 16, dtype=np.uint16).reshape(12, 16) + 30000
    Image.fromarray(arr).save(p, format="TIFF")
    assert sniff_tiff_kind(p) == "tiff"
    with open_source(p) as src:
        assert type(src).__name__ == "RasterSource"
        assert (src.meta.width, src.meta.height) == (16, 12)
        assert int(src.read(0)[0, 0]) == 30000

    # 只带 DNGVersion 标签的 TIFF 头 → 识别为 dng（交给 rawpy 解码器）
    d = tmp_path / "fake_dng.raw"
    buf = bytearray(b"II*\x00" + struct.pack("<I", 8))
    buf += struct.pack("<H", 1)
    buf += struct.pack("<HHI", 50706, 1, 4) + bytes([1, 4, 0, 0])
    buf += struct.pack("<I", 0)
    d.write_bytes(bytes(buf))
    assert sniff_tiff_kind(d) == "dng"

    # 非 TIFF 的无头文件仍走裸 RAW
    raw = _write_raw(tmp_path / "x.raw", 20, 10)
    assert sniff_tiff_kind(raw) is None


# ---------------------------------------------------------------- 参数校验 ----
def test_validate_geometry():
    cfg = {"width": 1300, "height": 1800, "bit_depth": 16, "channels": 1,
           "byte_order": "little", "header_bytes": 0}
    ok, msg = validate_geometry(cfg, 1300 * 1800 * 2)
    assert ok and "吻合" in msg

    ok, msg = validate_geometry(cfg, 1300 * 1800 * 2 - 10)
    assert not ok and "数据不足" in msg

    ok, msg = validate_geometry(cfg, 1300 * 1800 * 2 + 512)
    assert not ok and "不吻合" in msg and "多出" in msg

    # 头部偏移计入
    ok, _ = validate_geometry({**cfg, "header_bytes": 128}, 1300 * 1800 * 2 + 128)
    assert ok

    # 位深 8 → 每像素 1 字节；32 → 4 字节
    ok8, _ = validate_geometry({**cfg, "bit_depth": 8}, 1300 * 1800)
    ok32, _ = validate_geometry({**cfg, "bit_depth": 32}, 1300 * 1800 * 4)
    assert ok8 and ok32

    # 非法值
    assert not validate_geometry({**cfg, "width": 0}, 0)[0]
    assert not validate_geometry({**cfg, "channels": 2}, 1300 * 1800 * 4)[0]
    assert not validate_geometry({**cfg, "header_bytes": -1}, 1300 * 1800 * 2)[0]


def test_override_applies_and_bypasses_meta_cache(tmp_path):
    # 3,960,000 B 默认命中 1200×1650；override 成另一个恰好放得下的规格
    p = _write_raw(tmp_path / "x.raw", 1200, 1650)
    with open_source(p) as a:
        assert (a.meta.width, a.meta.height) == (1200, 1650)
        assert "推断" in a.meta.extra["尺寸来源"]

    # 同一文件显式 override：不能被上一次的 meta 缓存/推断覆盖
    with open_source(p, raw_override={"width": 1000, "height": 1980}) as b:
        assert (b.meta.width, b.meta.height) == (1000, 1980)
        assert b.meta.extra["尺寸来源"] == "打开时手动指定"
        arr = b.read(0)
        assert arr.shape == (1980, 1000)

    # 不带 override 再开：回到推断值（缓存未被污染）
    with open_source(p) as c:
        assert (c.meta.width, c.meta.height) == (1200, 1650)


# ---------------------------------------------------------------- 稳健窗显示 ----
def test_robust_display_fixes_washed_out_mask():
    rng = np.random.default_rng(7)
    arr = (10500 + rng.integers(-150, 151, size=(200, 300))).astype(np.uint16)
    arr[:8, :] = 0            # 四角遮罩
    arr[-8:, :] = 0
    arr[50, 50] = 20000       # 占位码

    out = robust_display(arr)
    assert out.dtype == np.uint8 and out.shape == arr.shape
    assert int(out[arr == 0].max()) == 0
    assert int(out[50, 50]) == 0            # 占位码压黑
    valid = out > 0
    span = np.percentile(out[valid], [1, 99])
    assert span[1] - span[0] > 180, f"稳健窗跨度太小: {span}"

    # 对照：旧的 auto_normalize 被 0 黑边拉低，有效区只剩个位数灰阶
    old = auto_normalize(arr)
    old_span = np.percentile(old[valid], [1, 99])
    assert old_span[1] - old_span[0] < 30


def test_robust_display_edge_cases():
    assert robust_display(np.zeros((20, 20), np.uint16)).shape == (20, 20)
    rgb8 = np.zeros((4, 4, 3), np.uint8)
    assert robust_display(rgb8) is rgb8


def test_bare_raw_render_uses_robust_window(tmp_path):
    rng = np.random.default_rng(3)
    arr = (10200 + rng.integers(-200, 201, size=(200, 300))).astype(np.uint16)
    arr[:6, :] = 0
    p = tmp_path / "s.raw"
    arr.tofile(p)
    src = BareRawSource(p, override={"width": 300, "height": 200})
    out = src.render(0)
    assert out.shape == (200, 300) and out.dtype == np.uint8
    assert int(out[arr == 0].max()) == 0
    valid = out > 0
    span = np.percentile(out[valid], [1, 99])
    assert span[1] - span[0] > 150


# ---------------------------------------------------------------- sidecar ----
def test_write_sidecar_then_auto_open(tmp_path):
    p = _write_raw(tmp_path / "foo.raw", 20, 10, value=1234)
    cfg = {"width": 20, "height": 10, "bit_depth": 16, "channels": 1,
           "byte_order": "little", "header_bytes": 0}
    sc = write_sidecar(p, cfg)
    assert sc.name == "foo.raw.json" and sc.is_file()
    data = json.loads(sc.read_text(encoding="utf-8"))
    assert data["width"] == 20 and data["height"] == 10
    assert data["bit_depth"] == 16 and data["channels"] == 1

    with open_source(p) as src:
        assert (src.meta.width, src.meta.height) == (20, 10)
        assert "描述文件" in src.meta.extra
        assert src.meta.extra["描述文件"].endswith("foo.raw.json")
        assert int(src.read(0)[0, 0]) == 1234


def test_bare_raw_skips_meta_cache(tmp_path):
    from lumen.core import cache

    p = _write_raw(tmp_path / "c.raw", 1000, 1500)
    with open_source(p) as src:
        assert (src.meta.width, src.meta.height) == (1000, 1500)
    # 裸 RAW 元数据依赖 sidecar/override，缓存键不含 sidecar → 必须不落缓存
    assert cache.get_meta(p) is None


# ---------------------------------------------------------------- 对话框 ----
def test_raw_geometry_dialog_prefill_preview_and_save(qapp, tmp_path):
    from PySide6.QtWidgets import QDialogButtonBox

    from lumen.ui.raw_dialog import RawGeometryDialog

    p = _write_raw(tmp_path / "3.raw", 1300, 1800)
    # 无描述文件 → 自动推断预填；打开前只是展示，不落盘
    dlg = RawGeometryDialog(p)
    try:
        v = dlg.values()
        assert (v["width"], v["height"], v["bit_depth"], v["channels"]) == (1300, 1800, 16, 1)
        assert "自动推断" in dlg.lbl_source.text()
        assert "文件大小" in dlg.lbl_source.text()
        assert dlg.validation()[0] is True
        assert dlg.saved_path is None and not p.with_suffix(".raw.json").exists()
        ok_btn = dlg._buttons.button(QDialogButtonBox.StandardButton.Ok)
        assert ok_btn.text() == "确认打开" and ok_btn.isEnabled()
        assert dlg.btn_save.isEnabled()

        # 数据不足 → 「确认打开」与「保存」都禁用
        dlg.sp_width.setValue(1500)
        ok, msg = dlg.validation()
        assert not ok and "数据不足" in msg
        assert not ok_btn.isEnabled() and not dlg.btn_save.isEnabled()
        assert dlg.lbl_status.text().startswith("✗")

        dlg.sp_width.setValue(1000)              # 尾部多出 → 同样不吻合
        ok, msg = dlg.validation()
        assert not ok and "不吻合" in msg
        assert not ok_btn.isEnabled() and not dlg.btn_save.isEnabled()

        # 改回正确值 → 点「保存参数到 .raw.json」物理写盘
        dlg.sp_width.setValue(1300)
        assert ok_btn.isEnabled() and dlg.btn_save.isEnabled()
        dlg.btn_save.click()
        sc = p.with_suffix(".raw.json")
        assert sc.is_file() and dlg.saved_path == sc
        data = json.loads(sc.read_text(encoding="utf-8"))
        assert (data["width"], data["height"], data["bit_depth"], data["channels"]) == (1300, 1800, 16, 1)
        assert "已保存" in dlg.lbl_save.text()
        assert "描述文件" in dlg.lbl_source.text()

        # 保存后再改参数 → 提示尚未保存；再点保存可覆盖
        dlg.sp_width.setValue(1500)
        dlg.sp_width.setValue(1300)
        assert "尚未保存" in dlg.lbl_save.text()
        dlg.btn_save.click()
    finally:
        dlg.deleteLater()

    # 再次打开：从之前保存的配置文件读出（改成另一组精确吻合的 1200×1950）
    write_sidecar(p, {"width": 1200, "height": 1950, "bit_depth": 16,
                      "channels": 1, "byte_order": "little", "header_bytes": 0})
    dlg2 = RawGeometryDialog(p)
    try:
        assert (dlg2.values()["width"], dlg2.values()["height"]) == (1200, 1950)
        assert "描述文件" in dlg2.lbl_source.text() and "3.raw.json" in dlg2.lbl_source.text()
        assert dlg2.validation()[0] is True
    finally:
        dlg2.deleteLater()


def test_raw_geometry_dialog_initial_mode(qapp, tmp_path):
    from lumen.ui.raw_dialog import RawGeometryDialog

    p = _write_iraw(tmp_path / "hdr.raw", 40, 30)
    dlg = RawGeometryDialog(
        p, None, None,
        initial={"width": 30, "height": 40, "bit_depth": 16, "channels": 1,
                 "byte_order": "little", "header_bytes": 128})
    try:
        assert "当前打开参数" in dlg.lbl_source.text()
        v = dlg.values()
        assert (v["width"], v["height"], v["header_bytes"]) == (30, 40, 128)
        assert dlg.validation()[0] is True
    finally:
        dlg.deleteLater()


# ---------------------------------------------------------------- 主窗口 ----
def test_main_window_inferable_raw_opens_without_dialog(app_and_win, tmp_path):
    win = app_and_win
    p = _write_raw(tmp_path / "auto.raw", 1000, 1500, value=10000)

    def fail(path, suggested=None, initial=None):
        raise AssertionError("已知规格应直接打开，不应弹 RAW 参数框")

    win._ask_raw_geometry = fail
    win._load_file(p)
    assert win._source is not None
    assert (win._meta.width, win._meta.height) == (1000, 1500)
    assert win._display_arr is not None and win._display_arr.ndim == 2
    assert win._raw_override is None


def test_main_window_sidecar_raw_opens_without_dialog(app_and_win, tmp_path):
    win = app_and_win
    p = _write_raw(tmp_path / "saved.raw", 20, 10, value=10000)
    write_sidecar(p, {"width": 20, "height": 10, "bit_depth": 16, "channels": 1,
                      "byte_order": "little", "header_bytes": 0})

    def fail(path, suggested=None, initial=None):
        raise AssertionError("有 .raw.json 应直接打开，不应弹 RAW 参数框")

    win._ask_raw_geometry = fail
    win._load_file(p)
    assert win._source is not None
    assert (win._meta.width, win._meta.height) == (20, 10)
    assert "描述文件" in win._meta.extra


def test_main_window_headered_raw_opens_without_dialog(app_and_win, tmp_path):
    win = app_and_win
    p = _write_iraw(tmp_path / "hdr.raw", 40, 30, value=10000)

    def fail(path, suggested=None, initial=None):
        raise AssertionError("有 IRAW 文件头应直接打开，不应弹 RAW 参数框")

    win._ask_raw_geometry = fail
    win._load_file(p)
    assert win._source is not None
    assert (win._meta.width, win._meta.height) == (40, 30)
    assert "文件头 IRAW" in win._meta.extra["尺寸来源"]
    assert win._raw_override is None


def test_main_window_raw_params_menu_reloads_with_initial(app_and_win, tmp_path):
    win = app_and_win
    assert hasattr(win, "act_raw_params") and "RAW 参数" in win.act_raw_params.text()
    p = _write_raw(tmp_path / "mystery.raw", 20, 10, value=10000)
    calls = []

    def fake_ask(path, suggested=None, initial=None):
        calls.append(initial)
        if initial is None:
            return {"width": 20, "height": 10, "bit_depth": 16, "channels": 1,
                    "byte_order": "little", "header_bytes": 0}
        # 第二次（菜单「RAW 参数…」）：改成另一组合法参数 10×20（同样 400 字节）
        return {"width": 10, "height": 20, "bit_depth": 16, "channels": 1,
                "byte_order": "little", "header_bytes": 0}

    win._ask_raw_geometry = fake_ask
    win._load_file(p)
    assert (win._meta.width, win._meta.height) == (20, 10)

    win._open_raw_params()                       # 菜单「RAW 参数…」
    assert len(calls) == 2 and calls[1] is not None
    assert (calls[1]["width"], calls[1]["height"]) == (20, 10)   # 用当前参数预填
    assert (win._meta.width, win._meta.height) == (10, 20)       # 重载生效
    assert win._raw_override["width"] == 10


def test_main_window_asks_and_opens_with_override(app_and_win, tmp_path):
    win = app_and_win
    p = _write_raw(tmp_path / "mystery.raw", 20, 10, value=10000)
    cfg = {"width": 20, "height": 10, "bit_depth": 16, "channels": 1,
           "byte_order": "little", "header_bytes": 0}
    called = []

    def fake_ask(path, suggested=None):
        called.append(suggested)
        return cfg

    win._ask_raw_geometry = fake_ask
    win._load_file(p)
    assert called == [None]                    # 未知规格：无预填候选
    assert win._source is not None
    assert (win._meta.width, win._meta.height) == (20, 10)
    assert win._display_arr is not None and win._display_arr.shape == (10, 20)
    assert win._raw_override == cfg            # 供导出沿用的那组参数


def test_main_window_cancel_shows_explanation(app_and_win, tmp_path):
    win = app_and_win
    p = _write_raw(tmp_path / "mystery2.raw", 20, 10)
    win._ask_raw_geometry = lambda path, suggested=None: None
    win._load_file(p)
    assert win._source is None
    assert win._meta is None
    assert "RAW 参数未确认" in win._lbl_info.text()


def test_main_window_non_raw_does_not_ask(app_and_win, tmp_path):
    from PIL import Image

    win = app_and_win
    p = tmp_path / "plain.png"
    Image.new("RGB", (8, 6), (10, 20, 30)).save(p)

    def fail(path, suggested=None):
        raise AssertionError("普通位图不应弹 RAW 参数框")

    win._ask_raw_geometry = fail
    win._load_file(p)
    assert win._source is not None
    assert (win._meta.width, win._meta.height) == (8, 6)
    assert win._raw_override is None


def test_main_window_export_passes_current_raw_override(app_and_win, tmp_path, monkeypatch):
    win = app_and_win
    p = _write_raw(tmp_path / "mystery.raw", 20, 10, value=10000)
    cfg = {"width": 20, "height": 10, "bit_depth": 16, "channels": 1,
           "byte_order": "little", "header_bytes": 0}
    win._ask_raw_geometry = lambda path, suggested=None: dict(cfg)
    win._load_file(p)
    assert win._meta.path == p

    captured = {}

    class FakeDialog:
        def __init__(self, files, parent=None, default_dir=None, raw_overrides=None):
            captured["files"] = [Path(f) for f in files]
            captured["raw_overrides"] = raw_overrides

        def exec(self):
            return 0

    import lumen.ui.export_dialog as ed
    monkeypatch.setattr(ed, "ExportDialog", FakeDialog)
    win._export(scope="current")
    assert captured["files"] == [p]
    assert captured["raw_overrides"] == {str(p): cfg}


# ---------------------------------------------------------------- 导出 ----
def test_export_8bit_png_uses_display_robust_window(tmp_path):
    from PIL import Image

    from lumen.core.export import ExportOptions, export_files

    rng = np.random.default_rng(11)
    arr = (10500 + rng.integers(-300, 301, size=(300, 400))).astype(np.uint16)
    arr[:10, :] = 0
    arr[-10:, :] = 0
    p = tmp_path / "raw_case.raw"
    arr.tofile(p)
    write_sidecar(p, {"width": 400, "height": 300, "bit_depth": 16,
                      "channels": 1, "byte_order": "little", "header_bytes": 0})

    rep = export_files([p], tmp_path / "out", ExportOptions(fmt="png", depth=8))
    assert rep.ok_count == 1 and rep.fail_count == 0, rep.items
    img = np.asarray(Image.open(rep.items[0].out))
    assert img.dtype == np.uint8 and img.shape == (300, 400)
    assert int(img[arr == 0].max()) == 0
    valid = img > 0
    span = np.percentile(img[valid], [1, 99])
    assert span[1] - span[0] > 150, f"导出被拉白，与屏显不一致: {span}"
    # 对照旧逻辑：read + auto_normalize 被 0 黑边拉低，跨度过小
    old = auto_normalize(arr)
    old_span = np.percentile(old[valid], [1, 99])
    assert old_span[1] - old_span[0] < 40


def test_export_uses_raw_override_without_sidecar(tmp_path):
    from PIL import Image

    from lumen.core.export import ExportOptions, export_files

    rng = np.random.default_rng(5)
    arr = (10000 + rng.integers(-200, 201, size=(30, 40))).astype(np.uint16)
    p = tmp_path / "mystery.raw"
    arr.tofile(p)                       # 2400 B，未知规格且无 sidecar
    cfg = {"width": 40, "height": 30, "bit_depth": 16, "channels": 1,
           "byte_order": "little", "header_bytes": 0}
    out_dir = tmp_path / "out"

    # 不传 override：无头 RAW 推断不到 → 记为失败，不猜
    rep0 = export_files([p], out_dir, ExportOptions(fmt="png", depth=8))
    assert rep0.ok_count == 0 and rep0.fail_count == 1

    # 传 override（等价于对话框确认后未保存 json 直接导出）→ 成功且不发白
    rep = export_files([p], out_dir, ExportOptions(fmt="png", depth=8),
                       raw_overrides={str(p): cfg})
    assert rep.ok_count == 1 and rep.fail_count == 0, rep.items
    img = np.asarray(Image.open(rep.items[0].out))
    span = np.percentile(img, [1, 99])
    assert span[1] - span[0] > 150
