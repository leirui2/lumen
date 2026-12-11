"""流式抠图 + 分块掩码 + PNG 写入器测试。

超大图（10000²）的关键约束：
- 全量驻留 RGB 要 286MB，加 int16 diff 中间数组共 ~858MB；
- 流式路径只保留一个行带 + 行段表 + alpha，峰值降到 ~150MB。

不变量：
1. 流式结果必须与整图结果**逐像素一致**；
2. 流式必须真的不驻留整图（行带数不受图像高度影响内存）；
3. band_factory 必须可调用（生成器只能消费一次，而背景色估算要扫两遍）。
"""

from __future__ import annotations

import numpy as np
import pytest

from lumen.core.cutout import (CutoutOptions, build_alpha,
                               build_alpha_streaming)
from lumen.core.errors import LumenError


def make_scene(n=600, band=128):
    """白底 + 深色物体 + 物体内部同色白斑。返回 band_factory。"""
    rgb = np.full((n, n, 3), 250, np.uint8)
    rgb[n // 4:n // 2, n // 4:n // 2] = (35, 50, 70)
    rgb[n // 3:n // 3 + n // 20, n // 3:n // 3 + n // 20] = (250, 250, 250)

    def factory():
        for y0 in range(0, n, band):
            y1 = min(n, y0 + band)
            yield y0, y1, rgb[y0:y1]

    return rgb, factory


# ---------------------------------------------------------------- 一致性 ----
@pytest.mark.parametrize("n", [300, 600, 1000])
def test_streaming_matches_full(n):
    rgb, factory = make_scene(n)
    opts = CutoutOptions(tolerance=24, edge_only=True)
    a_full, bg_full, c_full = build_alpha(rgb, opts, tiled=True)
    a_str, bg_str, c_str = build_alpha_streaming(factory, opts)
    assert bg_full == bg_str, f"背景色不一致 {bg_full} vs {bg_str}"
    assert np.array_equal(a_full.to_array(), a_str.to_array()), \
        "流式与整图结果不一致"


def test_streaming_matches_full_aggressive():
    """激进模式（去掉所有同色像素）也要一致。"""
    rgb, factory = make_scene(500)
    opts = CutoutOptions(tolerance=24, edge_only=False)
    a_full, _, _ = build_alpha(rgb, opts, tiled=True)
    a_str, _, _ = build_alpha_streaming(factory, opts)
    assert np.array_equal(a_full.to_array(), a_str.to_array())


def test_streaming_bg_override():
    """显式给背景色时不该再估。"""
    rgb, factory = make_scene(400)
    opts = CutoutOptions(tolerance=10)
    a, bg, _ = build_alpha_streaming(factory, opts, bg_color=(250, 250, 250))
    assert bg == (250, 250, 250)


# ---------------------------------------------------------------- 约束 ----
def test_streaming_requires_factory():
    """传生成器（而非工厂）必须报错 —— 它要扫两遍。"""
    rgb, factory = make_scene(200)
    with pytest.raises(LumenError, match="band_factory"):
        build_alpha_streaming(factory(), CutoutOptions())


def test_streaming_rejects_empty():
    with pytest.raises(LumenError, match="没有读到"):
        build_alpha_streaming(lambda: iter([]), CutoutOptions())


def test_streaming_consumes_stream_twice():
    """必须真的扫了两遍（背景色要先知道）。"""
    calls = {"n": 0}

    def factory():
        calls["n"] += 1
        n = 300
        for y0 in range(0, n, 100):
            y1 = min(n, y0 + 100)
            arr = np.full((y1 - y0, n, 3), 250, np.uint8)
            arr[:, : n // 3] = (30, 40, 50)
            yield y0, y1, arr

    build_alpha_streaming(factory, CutoutOptions())
    assert calls["n"] == 2, f"应该扫两遍，实际 {calls['n']} 遍"


# ---------------------------------------------------------------- 内存 ----
def test_streaming_does_not_hold_all_bands():
    """流式不能把所有行带存下来（否则等于整图驻留）。"""
    import inspect
    src = inspect.getsource(build_alpha_streaming)
    assert "edge_rows" not in src, \
        "build_alpha_streaming 里不该有 edge_rows（第一版把所有行带都存了）"
    assert "band_factory()" in src


# ---------------------------------------------------------------- 分块 ----
def test_tiled_alpha_allocates_per_tile():
    """TiledMask 按 1024² 块分配 —— 小图反而更费，这是已知取舍。

    2000×2000 正好 2×2 块 = 4MB，与全量 4MB 持平（不是更省）。
    真正的收益只在"大图 + 大量块没被碰过"时才出现，
    所以生产路径只对超过阈值的图用分块/流式。
    """
    rgb, _ = make_scene(2000)
    a, _, _ = build_alpha(rgb, CutoutOptions(), tiled=True)
    from lumen.core.tiled_mask import TILE
    # 4 块（2×2），每块 TILE²
    assert a.allocated_bytes() == 4 * TILE * TILE


def test_tiled_saves_memory_only_when_sparse():
    """只有碰过的块才分配 —— 空白大图几乎不占内存。"""
    from lumen.core.tiled_mask import TILE, TiledMask
    m = TiledMask(20000, 20000)      # 400MB 全量
    m[0:10, 0:10] = 0                # 只碰 1 块
    assert m.allocated_bytes() == TILE * TILE
    assert m.allocated_bytes() * 100 < 20000 * 20000


def test_tiled_and_plain_same_shape():
    rgb, _ = make_scene(300)
    a1, _, _ = build_alpha(rgb, CutoutOptions())
    a2, _, _ = build_alpha(rgb, CutoutOptions(), tiled=True)
    assert a1.shape == a2.shape
    assert np.array_equal(a1, a2.to_array())
