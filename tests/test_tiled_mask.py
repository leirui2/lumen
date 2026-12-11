"""TiledMask 测试：分块掩码必须和普通 numpy 数组行为一致。

这是抠图支持超大图（10000²）的基础：全量驻留要 ~480MB，
分块后只存"被碰过的块"。

关键不变量：
1. 读写区域的结果与普通 uint8 数组**完全一致**；
2. 未写过的区域保持初值；
3. 内存按"实际碰过的块"增长，不是按整图；
4. 跨块边界的写入正确。
"""

from __future__ import annotations

import numpy as np
import pytest

from lumen.core.tiled_mask import TILE, TiledMask


def test_shape_and_len():
    m = TiledMask(2000, 3000)
    assert m.shape == (2000, 3000)
    assert len(m) == 6_000_000
    assert m.nbytes == 6_000_000


def test_initial_fill():
    m = TiledMask(100, 100, fill=255)
    a = m[0:100, 0:100]
    assert a.shape == (100, 100)
    assert np.all(a == 255)


def test_write_read_roundtrip():
    m = TiledMask(500, 500)
    m[10:20, 30:40] = 0
    a = m[0:500, 0:500]
    assert np.all(a[10:20, 30:40] == 0)
    assert np.all(a[:10, :] == 255)
    assert np.all(a[20:, :] == 255)


def test_crosses_tile_boundary():
    """写入跨越块边界（1024 的倍数）要正确。"""
    m = TiledMask(3000, 3000)
    m[1020:1030, 1020:1030] = 0
    a = m[1000:1040, 1000:1040]
    assert np.all(a[20:30, 20:30] == 0), "跨块边界写入有误"
    assert np.all(a[:20, :] == 255)
    assert np.all(a[30:, :] == 255)


def test_matches_numpy_reference():
    """和普通 numpy 数组逐像素一致（随机区域读写）。"""
    rng = np.random.default_rng(42)
    ref = np.full((1500, 1700), 255, np.uint8)
    m = TiledMask(1500, 1700)

    for _ in range(60):
        r0 = int(rng.integers(0, 1450))
        r1 = min(1500, r0 + int(rng.integers(1, 60)))
        c0 = int(rng.integers(0, 1650))
        c1 = min(1700, c0 + int(rng.integers(1, 60)))
        v = int(rng.integers(0, 256))
        ref[r0:r1, c0:c1] = v
        m[r0:r1, c0:c1] = v

    assert np.array_equal(m[0:1500, 0:1700], ref)


def test_lazy_allocation():
    """没碰过的块不占内存。"""
    m = TiledMask(4096, 4096)
    assert m.allocated_bytes() == 0
    m[0:10, 0:10] = 0
    assert m.allocated_bytes() == TILE * TILE, "只应分配 1 块"
    m[2000:2010, 2000:2010] = 0
    assert m.allocated_bytes() == 2 * TILE * TILE, "应分配 2 块"


def test_count_zero():
    m = TiledMask(2000, 2000)
    m[0:100, 0:100] = 0
    assert m.count_zero() == 10_000
    assert m.count_zero((0, 100, 0, 100)) == 10_000
    assert m.count_zero((100, 200, 0, 200)) == 0


def test_to_array():
    m = TiledMask(2500, 2500)
    m[100:200, 100:200] = 0
    m[2400:2500, 2400:2500] = 0
    a = m.to_array()
    assert a.shape == (2500, 2500)
    assert np.all(a[100:200, 100:200] == 0)
    assert np.all(a[2400:2500, 2400:2500] == 0)
    assert np.all(a[200:2400, :] == 255)


def test_fill_rect_and_copy_restore():
    m = TiledMask(3000, 3000)
    m.fill_rect(1000, 1100, 1000, 1100, 0)
    assert np.all(m[1000:1100, 1000:1100] == 0)
    snap = m.copy_rect(1000, 1100, 1000, 1100)
    assert np.all(snap == 0)
    m.fill_rect(1000, 1100, 1000, 1100, 255)
    assert np.all(m[1000:1100, 1000:1100] == 255)
    m.restore_rect(1000, 1100, 1000, 1100, snap)
    assert np.all(m[1000:1100, 1000:1100] == 0)


def test_negative_slice_handling():
    m = TiledMask(100, 100)
    a = m[-20:, -20:]
    assert a.shape == (20, 20)
    m[-10:, -10:] = 0
    assert np.all(m[90:100, 90:100] == 0)


def test_memory_scales_with_touched_tiles_only():
    """10000² 的图：全量驻留要 100MB，分块只占碰过的块。"""
    m = TiledMask(10000, 10000)
    m[0:100, 0:100] = 0
    assert m.allocated_bytes() == TILE * TILE, \
        f"分块后应只占 1 块，实际 {m.allocated_bytes() // 2**20}MB"
    assert m.allocated_bytes() * 40 < 100 * 2**20, \
        "分块内存应远小于全量驻留"


def test_slicing_write_type_check():
    m = TiledMask(100, 100)
    with pytest.raises(TypeError):
        m[0] = 5
