"""降采样完整性回归测试。

这个文件存在的原因是一个真实事故：`downsample` 用「步长切片 + 裁边」
实现，当 `w // new_w` 取整为 1（即目标宽 > 原宽一半）时，切片没有缩小，
随后的 `out[:new_h, :new_w]` 裁掉的是**右下角** ——
整张图只剩左上部分。

现场表现：目录缩略图正常（缩得狠，步长 ≥2，恰好没踩到），
但主视图按窗口宽度解码（约原图 50%）时，大图只有左上角。

这类 bug 对"看起来像图"的测试毫无反应，必须用**四象限可辨识**的
合成图 + 穷举 target_w 才能抓到。
"""

from __future__ import annotations

import numpy as np
import pytest

from lumen.core.convert import downsample

# 四象限标记值：左上 100 / 右上 200 / 左下 50 / 右下 250
Q = (100, 200, 50, 250)


def _quad(h: int, w: int, dtype=np.uint16) -> np.ndarray:
    a = np.zeros((h, w), dtype=dtype)
    a[: h // 2, : w // 2] = Q[0]
    a[: h // 2, w // 2:] = Q[1]
    a[h // 2 :, : w // 2] = Q[2]
    a[h // 2 :, w // 2:] = Q[3]
    return a


def _quads(arr: np.ndarray) -> tuple[int, int, int, int]:
    oh, ow = arr.shape[:2]
    return (
        int(np.median(arr[: oh // 2, : ow // 2])),
        int(np.median(arr[: oh // 2, ow // 2:])),
        int(np.median(arr[oh // 2 :, : ow // 2])),
        int(np.median(arr[oh // 2 :, ow // 2:])),
    )


# 屏幕上最容易踩到的那段：目标宽 > 原宽一半
@pytest.mark.parametrize("tw", [
    3072, 2800, 2048, 2000, 1835, 1700, 1600, 1553, 1542, 1537,
    1536, 1500, 1400, 1200, 1003, 800, 512, 300, 128, 96, 64, 40,
])
def test_all_quadrants_survive(tw):
    a = _quad(3072, 3072)
    out = downsample(a, tw)
    assert _quads(out) == Q, (
        "target_w=%d 时内容丢失，四象限=%s（期望 %s），输出 %s"
        % (tw, _quads(out), Q, out.shape))


def test_exhaustive_square():
    """穷举一遍，任何比例都不能丢内容。"""
    a = _quad(3072, 3072)
    bad = []
    for tw in range(40, 3073, 37):
        got = _quads(downsample(a, tw))
        if got != Q:
            bad.append((tw, got))
    assert not bad, "以下比例丢内容（前 10）: %s" % bad[:10]


def test_exhaustive_nonsquare():
    """非正方形（高 ≠ 宽），确保 sy/sx 分别取整时也不会裁偏。"""
    a = _quad(2000, 3072)
    bad = []
    for tw in range(60, 3073, 53):
        got = _quads(downsample(a, tw))
        if got != Q:
            bad.append((tw, got))
    assert not bad, "非正方形丢内容（前 10）: %s" % bad[:10]


def test_uint8_gray():
    a = _quad(2000, 3000, dtype=np.uint8)
    for tw in (2800, 2048, 1500, 1000, 300):
        out = downsample(a, tw)
        assert out.dtype == np.uint8
        assert _quads(out) == Q, "uint8 target_w=%d" % tw


def test_rgb_path():
    """8bit 彩色走 PIL 路径，同样不能丢。"""
    a = np.zeros((1200, 1800, 3), np.uint8)
    a[:600, :900] = (100, 0, 0)
    a[:600, 900:] = (200, 0, 0)
    a[600:, :900] = (50, 0, 0)
    a[600:, 900:] = (250, 0, 0)
    for tw in (1700, 1500, 900, 400):
        out = downsample(a, tw)
        assert out.ndim == 3 and out.shape[2] == 3
        oh, ow = out.shape[:2]
        q = (
            int(np.median(out[: oh // 2, : ow // 2, 0])),
            int(np.median(out[: oh // 2, ow // 2:, 0])),
            int(np.median(out[oh // 2:, : ow // 2, 0])),
            int(np.median(out[oh // 2:, ow // 2:, 0])),
        )
        assert q == Q, "RGB target_w=%d got %s" % (tw, q)


def test_dtype_preserved():
    a16 = _quad(1000, 1000, dtype=np.uint16)
    assert downsample(a16, 600).dtype == np.uint16
    a8 = _quad(1000, 1000, dtype=np.uint8)
    assert downsample(a8, 600).dtype == np.uint8


def test_size_not_exceeded():
    a = _quad(3072, 3072)
    for tw in (2000, 1553, 1003, 500, 96):
        out = downsample(a, tw)
        assert out.shape[1] <= tw
        assert abs(out.shape[1] - tw) <= 2


def test_no_downsample_when_close():
    """目标宽已经够大时应当原样返回（零拷贝），不要无谓重采样。"""
    a = _quad(1000, 1000)
    out = downsample(a, 1000)
    assert out is a
    out2 = downsample(a, 1010)
    assert out2 is a
    assert downsample(a, None) is a


def test_no_crop_left_top_only():
    """直击事故本身：输出不能是原图左上角的直接复制。

    判据：如果实现退化成"只取左上"，那么输出的右下象限
    会等于左上象限的值，而不是原图右下象限的值。
    """
    a = _quad(3072, 3072)
    out = downsample(a, 1553)
    oh, ow = out.shape[:2]
    bottom_right = int(np.median(out[oh // 2 :, ow // 2:]))
    assert bottom_right == 250, (
        "右下象限=%d，期望 250；若为 100 说明只复制了左上角" % bottom_right)
