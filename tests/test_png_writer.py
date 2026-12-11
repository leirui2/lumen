"""PNG 写入器测试：自写的 RGBA PNG 必须与 Pillow 输出逐像素一致。

为什么要自己写：10000² 的 RGB 是 286MB，用 numpy 构造 RGBA 会再多一份
（572MB）。按行带自己拼 PNG 块，峰值只多一个行带（512×10000×4 = 20MB）。
"""

from __future__ import annotations

import zlib

import numpy as np
import pytest
from PIL import Image

from lumen.core.png_writer import (PNG_SIG, _chunk, write_rgba_from_bands,
                                   write_rgba_png)


def _roundtrip(path):
    with Image.open(path) as im:
        im.load()
        return im.mode, np.asarray(im)


def test_writes_valid_rgba(tmp_path):
    rng = np.random.default_rng(1)
    rgb = rng.integers(0, 256, (37, 53, 3), dtype=np.uint8)
    alpha = rng.integers(0, 256, (37, 53), dtype=np.uint8)
    p = tmp_path / "a.png"
    write_rgba_png(p, rgb, alpha)
    mode, back = _roundtrip(p)
    assert mode == "RGBA"
    assert back.shape == (37, 53, 4)
    assert np.array_equal(back[:, :, :3], rgb)
    assert np.array_equal(back[:, :, 3], alpha)


def test_matches_pillow_output(tmp_path):
    rng = np.random.default_rng(2)
    rgb = rng.integers(0, 256, (64, 48, 3), dtype=np.uint8)
    alpha = rng.integers(0, 256, (64, 48), dtype=np.uint8)
    p1 = tmp_path / "mine.png"
    p2 = tmp_path / "pillow.png"
    write_rgba_png(p1, rgb, alpha)
    Image.fromarray(np.dstack([rgb, alpha]), "RGBA").save(p2, "PNG")
    _, a = _roundtrip(p1)
    _, b = _roundtrip(p2)
    assert np.array_equal(a, b), "与 Pillow 输出不一致"


def test_signature_and_chunks(tmp_path):
    rgb = np.zeros((4, 4, 3), np.uint8)
    alpha = np.full((4, 4), 255, np.uint8)
    p = tmp_path / "s.png"
    write_rgba_png(p, rgb, alpha)
    data = p.read_bytes()
    assert data.startswith(PNG_SIG)
    assert b"IHDR" in data and b"IDAT" in data and b"IEND" in data
    assert data.rstrip(b"\x00").endswith(b"IEND\xae\x42\x60\x82")


def test_band_generator(tmp_path):
    n = 300
    rgb = np.full((n, n, 3), 120, np.uint8)
    alpha = np.full((n, n), 200, np.uint8)

    def bands():
        for y0 in range(0, n, 64):
            y1 = min(n, y0 + 64)
            yield y0, y1, rgb[y0:y1]

    p = tmp_path / "band.png"
    write_rgba_from_bands(p, bands(), alpha)
    mode, back = _roundtrip(p)
    assert mode == "RGBA"
    assert np.array_equal(back[:, :, :3], rgb)
    assert np.array_equal(back[:, :, 3], alpha)


def test_band_last_chunk_shorter(tmp_path):
    """最后一行带可能比 band 短 —— 这里曾报 broadcast 错误。"""
    n = 300
    rgb = np.full((n, n, 3), 90, np.uint8)
    alpha = np.full((n, n), 255, np.uint8)

    def bands():
        band = 128          # 300 / 128 = 2 整带 + 44 行
        for y0 in range(0, n, band):
            y1 = min(n, y0 + band)
            yield y0, y1, rgb[y0:y1]

    p = tmp_path / "short.png"
    write_rgba_from_bands(p, bands(), alpha)
    _, back = _roundtrip(p)
    assert back.shape == (n, n, 4)


@pytest.mark.parametrize("h,w", [(1, 1), (1, 50), (50, 1), (17, 13)])
def test_edge_sizes(tmp_path, h, w):
    rgb = np.zeros((h, w, 3), np.uint8)
    alpha = np.full((h, w), 128, np.uint8)
    p = tmp_path / f"e_{h}x{w}.png"
    write_rgba_png(p, rgb, alpha)
    mode, back = _roundtrip(p)
    assert mode == "RGBA"
    assert back.shape == (h, w, 4)


def test_grayscale_input_expanded(tmp_path):
    """传二维灰度也要能写（内部展开成三通道）。"""
    g = np.full((20, 20), 77, np.uint8)
    alpha = np.full((20, 20), 255, np.uint8)
    p = tmp_path / "gray.png"
    write_rgba_png(p, g, alpha)
    _, back = _roundtrip(p)
    assert back.shape == (20, 20, 4)
    assert np.all(back[:, :, 0] == 77)


def test_shape_mismatch_raises(tmp_path):
    rgb = np.zeros((10, 10, 3), np.uint8)
    alpha = np.zeros((5, 5), np.uint8)
    with pytest.raises(ValueError, match="不符"):
        write_rgba_png(tmp_path / "bad.png", rgb, alpha)


def test_chunk_crc():
    """CRC32 必须正确，否则图片打不开。"""
    data = b"hello"
    c = _chunk(b"tEXt", data)
    assert c[:4] == (5).to_bytes(4, "big")
    assert c[4:8] == b"tEXt"
    assert c[8:13] == data
    assert int.from_bytes(c[13:17], "big") == (zlib.crc32(b"tEXt" + data) & 0xFFFFFFFF)
