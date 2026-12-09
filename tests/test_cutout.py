"""自动抠图测试。

核心要锁住三件事：
1. 纯色背景被正确去掉；
2. **物体内部的同色区域不被挖空**（连通域限制的意义）；
3. 边界情况（纯色图、噪声、容差大小）行为可预期。
"""

from __future__ import annotations

import numpy as np
import pytest

from lumen.core.cutout import (CutoutOptions, build_alpha, crop_to_content,
                               estimate_background, remove_background)
from lumen.core.errors import LumenError


def _scene(bg=(255, 255, 255), obj=(20, 30, 40), size=200) -> np.ndarray:
    """白底 + 居中一个深色方块。"""
    a = np.zeros((size, size, 3), np.uint8)
    a[:, :] = bg
    a[size // 3: size // 3 + size // 4, size // 3: size // 3 + size // 4] = obj
    return a


def _quads(arr):
    h, w = arr.shape[:2]
    return (
        int(arr[: h // 2, : w // 2].mean()),
        int(arr[: h // 2, w // 2:].mean()),
        int(arr[h // 2:, : w // 2].mean()),
        int(arr[h // 2:, w // 2:].mean()),
    )


# ---------------------------------------------------------------- 基础 ----
def test_estimate_background_from_border():
    a = _scene(bg=(200, 210, 220))
    assert estimate_background(a) == (200, 210, 220)


def test_estimate_background_ignores_object_in_corner():
    """物体压到某个边角时，边框中位数仍应是背景色。"""
    a = np.zeros((200, 200, 3), np.uint8)
    a[:, :] = (30, 40, 50)
    a[0:40, 0:40] = (255, 255, 255)      # 白色方块占左上角
    bg = estimate_background(a)
    assert bg == (30, 40, 50), f"背景估计被物体带偏: {bg}"


def test_remove_background_makes_border_transparent():
    a = _scene()
    res = remove_background(a, CutoutOptions(tolerance=20))
    assert res.rgba.shape == (200, 200, 4)
    assert res.rgba.dtype == np.uint8
    assert res.rgba[0, 0, 3] == 0, "角落应是透明的"
    assert res.rgba[100, 100, 3] == 255, "物体中心应不透明"
    assert res.bg_color == (255, 255, 255)
    assert res.removed_ratio > 0.7
    assert res.components >= 1


def test_object_pixels_unchanged():
    """抠图只改 alpha，RGB 一字节都不能动。"""
    a = _scene()
    res = remove_background(a, CutoutOptions(tolerance=20))
    assert np.array_equal(res.rgba[:, :, :3], a)


def test_hole_inside_object_is_kept():
    """🔴 关键回归：物体内部的同色区域不能被挖空。

    白底上一个白色方块（与背景同色），里面再挖一个小洞（也是白）。
    若不限制连通域，白色方块会被整个当成背景删掉。
    """
    a = np.zeros((300, 300, 3), np.uint8)
    a[:, :] = (255, 255, 255)
    a[100:200, 100:200] = (255, 255, 255)    # 与背景同色的物体
    a[130:170, 130:170] = (255, 255, 255)    # 物体内部的洞
    # 物体四周描一圈深色边，让它成为独立连通域
    a[100:200, 99] = (10, 10, 10)
    a[100:200, 200] = (10, 10, 10)
    a[99, 100:200] = (10, 10, 10)
    a[200, 100:200] = (10, 10, 10)

    res = remove_background(a, CutoutOptions(tolerance=10, edge_only=True))
    assert res.rgba[150, 150, 3] == 255, "物体内部的同色区域被误删了"
    assert res.rgba[0, 0, 3] == 0, "外部背景应被删"


def test_edge_only_off_removes_interior_too():
    """edge_only=False 时连物体内部的同色区域也去掉。"""
    a = np.zeros((100, 100, 3), np.uint8)
    a[:, :] = (255, 255, 255)
    a[40:60, 40:60] = (255, 255, 255)
    res = remove_background(a, CutoutOptions(tolerance=10, edge_only=False))
    assert res.rgba[50, 50, 3] == 0, "edge_only=False 应去掉内部区域"


def test_tolerance_controls_strictness():
    """容差越大，去掉的越多。"""
    a = _scene(bg=(250, 250, 250), obj=(235, 235, 235))   # 物体与背景很接近
    strict = remove_background(a, CutoutOptions(tolerance=5))
    loose = remove_background(a, CutoutOptions(tolerance=40))
    assert loose.removed_ratio >= strict.removed_ratio


def test_grayscale_input():
    a = np.full((100, 100), 200, np.uint8)
    a[40:60, 40:60] = 10
    res = remove_background(a, CutoutOptions(tolerance=10))
    assert res.rgba.shape == (100, 100, 4)
    assert res.rgba[50, 50, 3] == 255
    assert res.rgba[0, 0, 3] == 0


def test_rgba_input_keeps_source_alpha():
    """已经是 RGBA 的图，抠图结果仍然要有 alpha（4 通道）。"""
    a = np.zeros((100, 100, 4), np.uint8)
    a[:, :, :3] = 255
    a[:, :, 3] = 255
    a[40:60, 40:60, :3] = 0
    res = remove_background(a, CutoutOptions(tolerance=10))
    assert res.rgba.shape == (100, 100, 4)


def test_uniform_image_becomes_fully_transparent():
    """整张都是同一个颜色 → 全透明（背景就是全部）。"""
    a = np.full((100, 100, 3), 128, np.uint8)
    res = remove_background(a, CutoutOptions(tolerance=10))
    assert res.removed_ratio > 0.99
    assert res.rgba[:, :, 3].max() == 0


def test_no_background_match_keeps_everything():
    """图里没有接近背景色的像素 → 一像素都不该动。"""
    rng = np.random.default_rng(3)
    a = rng.integers(0, 256, (200, 200, 3), dtype=np.uint8)
    res = remove_background(a, CutoutOptions(tolerance=0))
    assert res.removed_ratio < 0.01


# ---------------------------------------------------------------- 羽化 ----
def test_feather_softens_edge():
    a = _scene()
    hard = remove_background(a, CutoutOptions(tolerance=20, feather=0))
    soft = remove_background(a, CutoutOptions(tolerance=20, feather=3))
    # 硬边：alpha 只有 0 和 255
    assert set(np.unique(hard.rgba[:, :, 3]).tolist()) <= {0, 255}
    # 羽化后出现中间值
    assert len(np.unique(soft.rgba[:, :, 3])) > 2


def test_feather_zero_is_hard_edge():
    a = _scene()
    res = remove_background(a, CutoutOptions(tolerance=20, feather=0))
    assert set(np.unique(res.rgba[:, :, 3]).tolist()) <= {0, 255}


# ---------------------------------------------------------------- 裁剪 ----
def test_crop_to_content():
    a = np.zeros((200, 200, 4), np.uint8)
    a[50:150, 60:140, 3] = 255
    out = crop_to_content(a)
    assert out.shape == (100, 80, 4), out.shape


def test_crop_with_margin():
    a = np.zeros((200, 200, 4), np.uint8)
    a[50:150, 60:140, 3] = 255
    out = crop_to_content(a, margin=5)
    assert out.shape == (110, 90, 4), out.shape


def test_crop_all_transparent_returns_original():
    a = np.zeros((50, 50, 4), np.uint8)
    assert crop_to_content(a).shape == (50, 50, 4)


# ---------------------------------------------------------------- 校验 ----
def test_options_validate():
    with pytest.raises(LumenError):
        CutoutOptions(tolerance=-1).validate()
    with pytest.raises(LumenError):
        CutoutOptions(tolerance=999).validate()
    with pytest.raises(LumenError):
        CutoutOptions(feather=-5).validate()
    with pytest.raises(LumenError):
        CutoutOptions(feather=999).validate()


def test_build_alpha_returns_255_for_object():
    a = _scene()
    alpha, bg, n = build_alpha(a, CutoutOptions(tolerance=20))
    assert alpha.dtype == np.uint8
    assert alpha.shape == (200, 200)
    assert alpha[100, 100] == 255
    assert alpha[0, 0] == 0


def test_custom_bg_color_used():
    a = _scene()
    alpha, bg, _ = build_alpha(a, CutoutOptions(tolerance=20), bg_color=(255, 255, 255))
    assert bg == (255, 255, 255)
    assert alpha[0, 0] == 0


def test_large_image_is_fast():
    """大图不能靠 Python 逐像素循环（连接域是按"段"扫的）。"""
    import time
    a = np.full((2000, 2000, 3), 255, np.uint8)
    a[500:1500, 500:1500] = 30
    t0 = time.perf_counter()
    res = remove_background(a, CutoutOptions(tolerance=20))
    dt = time.perf_counter() - t0
    assert res.rgba[1000, 1000, 3] == 255
    assert res.rgba[0, 0, 3] == 0
    assert dt < 3.0, f"2000² 抠图耗时 {dt:.2f}s，太慢"


def test_many_components_labelled():
    """多个分散的色块 → 多个连通域。"""
    a = np.full((300, 300, 3), 255, np.uint8)
    for i in range(5):
        a[20 + i * 50: 40 + i * 50, 20:40] = (0, 0, 0)
    res = remove_background(a, CutoutOptions(tolerance=10))
    assert res.components >= 1
    assert res.rgba[30, 30, 3] == 255     # 物体保留
    assert res.rgba[250, 250, 3] == 0     # 背景去掉
