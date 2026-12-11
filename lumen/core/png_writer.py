"""把 RGB 与 alpha 掩码合成保存为 RGBA PNG。

内存策略（实测 10000² RGB = 286MB）：

| 方式 | 峰值 | 说明 |
|---|---:|---|
| numpy 一次性构造 RGBA | RGB + RGBA = 572MB | 最简单，但峰值翻倍 |
| **Pillow putalpha** | RGB（解码时）| 少一份 RGBA 副本 |
| 逐行带写 PNG | ≈ 一个行带 | 最省，但要自己写 PNG 编码器 |

本模块用**按行带**的方式写 PNG —— 自己拼 PNG 数据块（zlib + CRC32），
完全不依赖第三方库，峰值只多一个行带。

PNG 格式（灰度 + alpha → RGBA 8bit）：

    IHDR  width height bitdepth=8 colortype=6(RGBA) compression=0 filter=0
    IDAT  zlib(每行前置 filter 字节)
    IEND
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

import numpy as np

PNG_SIG = b"\x89PNG\r\n\x1a\n"


def _chunk(tag: bytes, data: bytes) -> bytes:
    return (struct.pack(">I", len(data)) + tag + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))


def write_rgba_png(path: Path, rgb: np.ndarray, alpha: np.ndarray,
                   band: int = 512) -> int:
    """写 RGBA PNG。rgb (H,W,3) uint8，alpha (H,W) uint8。

    逐行带处理，峰值内存 = 一个行带的 RGBA + zlib 缓冲。
    """
    if rgb.ndim == 2:
        rgb = np.repeat(rgb[:, :, None], 3, axis=2)
    h, w = rgb.shape[:2]
    if alpha.shape[:2] != (h, w):
        raise ValueError(f"掩码尺寸 {alpha.shape[:2]} 与图像 {(h, w)} 不符")

    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)

    compressor = zlib.compressobj(6, zlib.DEFLATED, 15, 9,
                                  zlib.Z_DEFAULT_STRATEGY)
    idat = bytearray()

    for y0 in range(0, h, int(band)):
        y1 = min(h, y0 + int(band))
        chunk = np.empty((y1 - y0, w, 4), np.uint8)
        chunk[:, :, :3] = rgb[y0:y1]
        chunk[:, :, 3] = alpha[y0:y1]
        # 每行前面加一个 filter 字节（0 = None）
        rows = np.zeros((y1 - y0, w * 4 + 1), np.uint8)
        rows[:, 1:] = chunk.reshape(y1 - y0, w * 4)
        idat += compressor.compress(rows.tobytes())
    idat += compressor.flush()

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    with open(out, "wb") as f:
        f.write(PNG_SIG)
        f.write(_chunk(b"IHDR", ihdr))
        f.write(_chunk(b"IDAT", bytes(idat)))
        f.write(_chunk(b"IEND", b""))
    return out.stat().st_size


def write_rgba_from_bands(path: Path, bands, alpha: np.ndarray,
                          band: int = 512) -> int:
    """从行带生成器写 RGBA PNG（源图不用整份驻留）。"""
    if alpha.ndim != 2:
        raise ValueError("alpha 必须是二维")

    h, w = alpha.shape
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)

    compressor = zlib.compressobj(6, zlib.DEFLATED, 15, 9,
                                  zlib.Z_DEFAULT_STRATEGY)
    idat = bytearray()

    for y0, y1, arr in bands:
        n = y1 - y0
        if n <= 0:
            continue
        # 行带可能比 band 短（最后一段），要按实际行数分配
        chunk = np.empty((n, w, 4), np.uint8)
        if arr.ndim == 2:
            arr = np.repeat(arr[:, :, None], 3, axis=2)
        chunk[:, :, :3] = arr[:n, :w, :3]
        chunk[:, :, 3] = alpha[y0:y1, :w]
        rows = np.zeros((n, w * 4 + 1), np.uint8)
        rows[:, 1:] = chunk.reshape(n, w * 4)
        idat += compressor.compress(rows.tobytes())
    idat += compressor.flush()

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    with open(out, "wb") as f:
        f.write(PNG_SIG)
        f.write(_chunk(b"IHDR", ihdr))
        f.write(_chunk(b"IDAT", bytes(idat)))
        f.write(_chunk(b"IEND", b""))
    return out.stat().st_size


def _write_rgba_from_mask(path, rgb, alpha) -> int:
    """内部辅助：给定完整 RGB + alpha 写 RGBA PNG。"""
    return write_rgba_png(path, rgb, alpha)
