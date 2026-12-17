"""多帧序列播放与预读的有界窗口（P0-2）。

三条约束都在这一个模块里可测：
1. 播放状态纯逻辑：``PlaybackState``（帧号/循环/fps/播放开关）。
2. **内存不随帧数增长**：``FrameWindow`` 只保留当前帧 ±32 帧，且总字节
   数有上限；窗口之外的迟到结果直接丢弃，不会因为序列有几百帧就
   把整序列攒在内存里。
3. 预读顺序：``prefetch_order`` 先向前看（播放方向），再看身后少量。
"""

from __future__ import annotations

from collections import OrderedDict

import numpy as np

DEFAULT_RADIUS = 32                    # ±32 帧窗口
DEFAULT_MAX_BYTES = 192 * 2**20        # 缓存像素总上限 192MB（防高分辨率序列撑爆）
MAX_FPS = 60.0
MIN_FPS = 1.0


class PlaybackState:
    """多帧播放状态机（不碰 Qt）。到末帧后循环回第 0 帧（cine loop）。"""

    def __init__(self, total: int = 1, fps: float = 10.0, index: int = 0) -> None:
        self.total = max(1, int(total))
        self._fps = 10.0
        self.set_fps(fps)
        self.index = max(0, min(int(index), self.total - 1))
        self.playing = False

    @property
    def fps(self) -> float:
        return self._fps

    def set_fps(self, fps: float) -> float:
        """限制在 1–60 fps，避免 0/负数或高到定时器空转。"""
        try:
            v = float(fps)
        except (TypeError, ValueError):
            v = 10.0
        if not np.isfinite(v):
            v = 10.0
        self._fps = max(MIN_FPS, min(MAX_FPS, v))
        return self._fps

    def interval_ms(self) -> int:
        return max(1, int(round(1000.0 / self._fps)))

    @property
    def can_play(self) -> bool:
        return self.total > 1

    def start(self) -> bool:
        if not self.can_play:
            self.playing = False
            return False
        self.playing = True
        return True

    def pause(self) -> None:
        self.playing = False

    def toggle(self) -> bool:
        if self.playing:
            self.pause()
        else:
            self.start()
        return self.playing

    def set_index(self, index: int) -> int:
        self.index = max(0, min(int(index), self.total - 1))
        return self.index

    def advance(self) -> int:
        """前进一帧（循环）。只在播放时由定时器调用。"""
        if self.total > 1:
            self.index = (self.index + 1) % self.total
        return self.index

    def reset(self) -> None:
        self.playing = False
        self.index = 0


class FrameWindow:
    """当前帧 ±radius 的有界帧缓存，带字节上限与最远优先逐出。"""

    def __init__(self, radius: int = DEFAULT_RADIUS,
                 max_bytes: int = DEFAULT_MAX_BYTES) -> None:
        self.radius = max(0, int(radius))
        self.max_bytes = max(1, int(max_bytes))
        self._data: OrderedDict[int, np.ndarray] = OrderedDict()
        self._bytes = 0
        self._center: int | None = None

    # ---- 查询 -----------------------------------------------------------
    def __len__(self) -> int:
        return len(self._data)

    @property
    def nbytes(self) -> int:
        return self._bytes

    @property
    def center(self) -> int | None:
        return self._center

    def __contains__(self, index) -> bool:
        return int(index) in self._data

    def get(self, index: int) -> np.ndarray | None:
        i = int(index)
        arr = self._data.get(i)
        if arr is not None:
            self._data.move_to_end(i)
        return arr

    def indices(self) -> list[int]:
        return sorted(self._data)

    # ---- 写入 -----------------------------------------------------------
    def set_center(self, index: int) -> None:
        """切换当前帧：先扔掉窗口外的旧帧，再按预算收口。"""
        self._center = int(index)
        self._evict_out_of_window()
        self._evict_budget(protect={self._center})

    def put(self, index: int, arr: np.ndarray) -> bool:
        """放入一帧。超出 ±radius 的迟到结果直接丢弃（返回 False）。"""
        i = int(index)
        if self._center is not None and abs(i - self._center) > self.radius:
            return False
        old = self._data.pop(i, None)
        if old is not None:
            self._bytes -= int(old.nbytes)
        self._data[i] = arr
        self._bytes += int(arr.nbytes)
        protect = {i}
        if self._center is not None:
            protect.add(self._center)
        self._evict_budget(protect=protect)
        return i in self._data

    def clear(self) -> None:
        self._data.clear()
        self._bytes = 0
        self._center = None

    # ---- 逐出 -----------------------------------------------------------
    def _remove(self, index: int) -> None:
        arr = self._data.pop(index, None)
        if arr is not None:
            self._bytes -= int(arr.nbytes)

    def _evict_out_of_window(self) -> None:
        if self._center is None:
            return
        for i in [k for k in self._data
                  if abs(k - self._center) > self.radius]:
            self._remove(i)

    def _evict_budget(self, protect: set[int]) -> None:
        while self._bytes > self.max_bytes and len(self._data) > 1:
            cand = [k for k in self._data if k not in protect]
            if not cand:
                cand = list(self._data)
            center = self._center if self._center is not None else 0
            # 最远的先扔；距离相同扔更旧的（索引小）
            victim = max(cand, key=lambda k: (abs(k - center), -k))
            self._remove(victim)


def prefetch_order(current: int, total: int, ahead: int = DEFAULT_RADIUS,
                   behind: int = 8) -> list[int]:
    """预读优先级：先向前 ``ahead`` 帧（循环），再向后 ``behind`` 帧。"""
    total = int(total)
    if total <= 1:
        return []
    cur = int(current) % total
    out: list[int] = []
    seen = {cur}
    for step in range(1, max(0, int(ahead)) + 1):
        i = (cur + step) % total
        if i not in seen:
            seen.add(i)
            out.append(i)
        if len(seen) >= total:
            break
    for step in range(1, max(0, int(behind)) + 1):
        i = (cur - step) % total
        if i not in seen:
            seen.add(i)
            out.append(i)
        if len(seen) >= total:
            break
    return out
