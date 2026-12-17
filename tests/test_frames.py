"""多帧播放状态与有界预读窗口测试（P0-2）。"""

from __future__ import annotations

import numpy as np
import pytest

from lumen.core.frames import (DEFAULT_RADIUS, FrameWindow, PlaybackState,
                               prefetch_order)


# ---------------------------------------------------------------- 状态机 ----
def test_playback_state_fps_clamped_and_interval():
    st = PlaybackState(total=10, fps=0)
    assert st.fps == 1.0
    assert st.interval_ms() == 1000
    st.set_fps(999)
    assert st.fps == 60.0
    assert st.interval_ms() == 17
    st.set_fps(10)
    assert st.interval_ms() == 100
    st.set_fps(float("nan"))
    assert st.fps == 10.0
    st.set_fps("abc")          # type: ignore[arg-type]
    assert st.fps == 10.0


def test_playback_single_frame_cannot_play():
    st = PlaybackState(total=1)
    assert not st.can_play
    assert st.start() is False
    assert st.playing is False
    assert st.toggle() is False


def test_playback_advances_and_loops():
    st = PlaybackState(total=4, fps=10, index=2)
    assert st.start() is True and st.playing
    assert st.advance() == 3
    assert st.advance() == 0          # cine loop 回到开头
    assert st.advance() == 1
    st.set_index(99)
    assert st.index == 3
    st.set_index(-5)
    assert st.index == 0
    assert st.toggle() is False and not st.playing
    st.reset()
    assert (st.index, st.playing) == (0, False)


# ---------------------------------------------------------------- 有界窗口 ----
def _arr(val: int = 0, size: tuple[int, int] = (64, 64)) -> np.ndarray:
    return np.full(size, val, np.uint8)


def test_frame_window_radius_bounded():
    """±32 帧：总帧数 200 也不会攒超过 65 帧。"""
    w = FrameWindow(radius=DEFAULT_RADIUS)
    w.set_center(100)
    for i in range(200):
        w.put(i, _arr(i % 256))
    assert len(w) <= 2 * DEFAULT_RADIUS + 1
    assert len(w) == 65
    assert min(w.indices()) == 68 and max(w.indices()) == 132
    assert w.get(100) is not None

    # 中心移到 150：旧窗口外的帧必须立刻逐出
    w.set_center(150)
    assert all(abs(i - 150) <= DEFAULT_RADIUS for i in w.indices())
    assert 68 not in w
    w.put(150, _arr())
    assert 150 in w


def test_frame_window_rejects_out_of_window_put():
    w = FrameWindow(radius=2)
    w.set_center(10)
    assert w.put(10, _arr()) is True
    assert w.put(12, _arr()) is True
    assert w.put(13, _arr()) is False     # 距中心 3 > radius 2，迟到结果丢弃
    assert 13 not in w
    assert len(w) == 2


def test_frame_window_budget_evicts_farthest():
    a = _arr(size=(64, 64))              # 4096 B
    nbytes = a.nbytes
    w = FrameWindow(radius=32, max_bytes=nbytes * 5)
    w.set_center(20)
    for i in range(10, 31):
        w.put(i, a)
    assert w.nbytes <= nbytes * 5
    assert len(w) <= 5
    assert 20 in w, "中心帧不能被逐出"


def test_frame_window_memory_constant_over_long_sequence():
    """模拟 500 帧序列连续播放：缓存字节数始终有界。"""
    frames = 500
    one = _arr(size=(128, 128))          # 16KB/帧
    w = FrameWindow(radius=32, max_bytes=one.nbytes * 70)
    peak = 0
    for center in range(frames):
        w.set_center(center % frames)
        for delta in range(-32, 33):
            w.put((center + delta) % frames, one)
        peak = max(peak, w.nbytes)
        assert len(w) <= 65
    assert peak <= one.nbytes * 70


# ---------------------------------------------------------------- 预读顺序 ----
def test_prefetch_order_forward_first_with_wrap():
    order = prefetch_order(55, total=60, ahead=10, behind=3)
    assert order[:5] == [56, 57, 58, 59, 0]
    assert 55 not in order
    assert len(order) == len(set(order))
    assert order[-3:] == [54, 53, 52]
    assert len(order) == 13


def test_prefetch_order_small_total_and_single():
    assert prefetch_order(0, total=1) == []
    order = prefetch_order(0, total=3, ahead=32, behind=8)
    assert sorted(order) == [1, 2]
