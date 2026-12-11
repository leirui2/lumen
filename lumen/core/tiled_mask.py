"""超大图的分块掩码存储。

为什么需要：抠图要在**全分辨率**上操作（否则放大后修的边是糊的）。
实测全量驻留的代价：

    3000x3000  RGB 25MB + alpha 8MB + RGBA 34MB  → 私有提交 +43MB
    6000x6000  RGB 102MB + alpha 34MB + RGBA 137MB → 私有提交 +172MB
    10000x10000                                            → 约 +480MB

再加上撤销栈（每步一个区域副本）和 Qt 纹理，10000² 的工业 DR 会逼近 1GB，
机器直接进交换区。

方案：**掩码分块存储 + RGB 按需读取**。

- 掩码（alpha）仍然全分辨率，但要分块存（每块独立 numpy 数组），
  避免构造时的中间拷贝；
- **RGB 不全量驻留** —— 需要哪块就从原图读哪块（PNG/JPEG 用 Pillow
  的 crop 即可，不必整图解码）。
- 预览仍然是降采样的小图。

这里只实现"掩码分块"这一层，RGB 的按需读取交给上层
（ImageSource 已有 read(target_w) 的能力）。
"""

from __future__ import annotations

import numpy as np

TILE = 1024        # 每块 1024×1024


class TiledMask:
    """分块存储的全分辨率掩码。

    对外仍像一张图：
        m.shape   -> (h, w)
        m[r0:r1, c0:c1]  -> 读一块
        m[r0:r1, c0:c1] = v -> 写一块
    """

    def __init__(self, height: int, width: int, fill: int = 255) -> None:
        self.h = int(height)
        self.w = int(width)
        self.fill = int(fill)
        self._tiles: dict[tuple[int, int], np.ndarray] = {}

    # ---- 形状 ----------------------------------------------------------
    @property
    def shape(self) -> tuple[int, int]:
        return self.h, self.w

    @property
    def nbytes(self) -> int:
        return self.h * self.w

    def __len__(self) -> int:
        return self.h * self.w

    # ---- 块索引 --------------------------------------------------------
    def _tile_range(self, r0: int, r1: int, c0: int, c1: int):
        for ty in range(r0 // TILE, (r1 - 1) // TILE + 1):
            for tx in range(c0 // TILE, (c1 - 1) // TILE + 1):
                yield ty, tx

    def _get_tile(self, ty: int, tx: int) -> np.ndarray:
        key = (ty, tx)
        t = self._tiles.get(key)
        if t is None:
            t = np.full((TILE, TILE), self.fill, np.uint8)
            self._tiles[key] = t
        return t

    def _ensure_tile(self, ty: int, tx: int) -> np.ndarray:
        key = (ty, tx)
        t = self._tiles.get(key)
        if t is None:
            t = np.full((TILE, TILE), self.fill, np.uint8)
            self._tiles[key] = t
        return t

    # ---- 读写 ----------------------------------------------------------
    def _read_rect(self, r0: int, r1: int, c0: int, c1: int) -> np.ndarray:
        out = np.full((r1 - r0, c1 - c0), self.fill, np.uint8)
        for ty, tx in self._tile_range(r0, r1, c0, c1):
            t = self._get_tile(ty, tx)
            sr0 = max(r0, ty * TILE) - ty * TILE
            sr1 = min(r1, (ty + 1) * TILE) - ty * TILE
            sc0 = max(c0, tx * TILE) - tx * TILE
            sc1 = min(c1, (tx + 1) * TILE) - tx * TILE
            if sr1 <= sr0 or sc1 <= sc0:
                continue
            dr0 = ty * TILE + sr0 - r0
            dr1 = ty * TILE + sr1 - r0
            dc0 = tx * TILE + sc0 - c0
            dc1 = tx * TILE + sc1 - c0
            out[dr0:dr1, dc0:dc1] = t[sr0:sr1, sc0:sc1]
        return out

    def _write_rect(self, r0: int, r1: int, c0: int, c1: int,
                    value: np.ndarray) -> None:
        for ty, tx in self._tile_range(r0, r1, c0, c1):
            t = self._ensure_tile(ty, tx)
            sr0 = max(r0, ty * TILE) - ty * TILE
            sr1 = min(r1, (ty + 1) * TILE) - ty * TILE
            sc0 = max(c0, tx * TILE) - tx * TILE
            sc1 = min(c1, (tx + 1) * TILE) - tx * TILE
            if sr1 <= sr0 or sc1 <= sc0:
                continue
            dr0 = ty * TILE + sr0 - r0
            dr1 = ty * TILE + sr1 - r0
            dc0 = tx * TILE + sc0 - c0
            dc1 = tx * TILE + sc1 - c0
            t[sr0:sr1, sc0:sc1] = value[dr0:dr1, dc0:dc1]

    def __getitem__(self, key):
        if isinstance(key, tuple) and len(key) == 2:
            r0, r1 = self._norm(key[0], self.h)
            c0, c1 = self._norm(key[1], self.w)
            return self._read_rect(r0, r1, c0, c1)
        raise TypeError("只支持 m[r0:r1, c0:c1]")

    def __setitem__(self, key, value) -> None:
        if isinstance(key, tuple) and len(key) == 2:
            r0, r1 = self._norm(key[0], self.h)
            c0, c1 = self._norm(key[1], self.w)
            v = np.asarray(value)
            if v.shape != (r1 - r0, c1 - c0):
                v = np.broadcast_to(v, (r1 - r0, c1 - c0)).astype(np.uint8)
            self._write_rect(r0, r1, c0, c1, v.astype(np.uint8, copy=False))
            return
        raise TypeError("只支持 m[r0:r1, c0:c1] = v")

    @staticmethod
    def _norm(sl: slice, limit: int) -> tuple[int, int]:
        start = 0 if sl.start is None else int(sl.start)
        stop = limit if sl.stop is None else int(sl.stop)
        if start < 0:
            start = max(0, limit + start)
        if stop < 0:
            stop = max(0, limit + stop)
        return max(0, min(start, limit)), max(0, min(stop, limit))

    # ---- 统计 / 导出 ----------------------------------------------------
    def count_zero(self, region: tuple[int, int, int, int] | None = None) -> int:
        """统计透明像素数。region=(r0,r1,c0,c1) 可限定范围。"""
        if region is None:
            r0, r1, c0, c1 = 0, self.h, 0, self.w
        else:
            r0, r1, c0, c1 = region
        total = 0
        for ty, tx in self._tile_range(r0, r1, c0, c1):
            t = self._get_tile(ty, tx)
            sr0 = max(r0, ty * TILE) - ty * TILE
            sr1 = min(r1, (ty + 1) * TILE) - ty * TILE
            sc0 = max(c0, tx * TILE) - tx * TILE
            sc1 = min(c1, (tx + 1) * TILE) - tx * TILE
            if sr1 <= sr0 or sc1 <= sc0:
                continue
            total += int(np.count_nonzero(t[sr0:sr1, sc0:sc1] == 0))
        return total

    def to_array(self) -> np.ndarray:
        """导出成完整数组（保存时用）。"""
        out = np.empty((self.h, self.w), np.uint8)
        for ty in range((self.h + TILE - 1) // TILE):
            for tx in range((self.w + TILE - 1) // TILE):
                t = self._get_tile(ty, tx)
                r0, r1 = ty * TILE, min((ty + 1) * TILE, self.h)
                c0, c1 = tx * TILE, min((tx + 1) * TILE, self.w)
                out[r0:r1, c0:c1] = t[: r1 - r0, : c1 - c0]
        return out

    def fill_rect(self, r0: int, r1: int, c0: int, c1: int, value: int) -> None:
        """整块填充（比逐像素改快得多）。"""
        v = np.uint8(value)
        for ty, tx in self._tile_range(r0, r1, c0, c1):
            t = self._ensure_tile(ty, tx)
            sr0 = max(r0, ty * TILE) - ty * TILE
            sr1 = min(r1, (ty + 1) * TILE) - ty * TILE
            sc0 = max(c0, tx * TILE) - tx * TILE
            sc1 = min(c1, (tx + 1) * TILE) - tx * TILE
            if sr1 <= sr0 or sc1 <= sc0:
                continue
            t[sr0:sr1, sc0:sc1] = v

    def copy_rect(self, r0: int, r1: int, c0: int, c1: int) -> np.ndarray:
        """取一块的副本（撤销栈用）。"""
        return self._read_rect(r0, r1, c0, c1).copy()

    def restore_rect(self, r0: int, r1: int, c0: int, c1: int,
                     data: np.ndarray) -> None:
        """恢复一块（撤销用）。"""
        self._write_rect(r0, r1, c0, c1, np.asarray(data, dtype=np.uint8))

    def allocated_bytes(self) -> int:
        """已实际分配的内存（未被写过的块不占内存）。"""
        return len(self._tiles) * TILE * TILE
