"""伪彩色表（colormap）与 DICOM VOI LUT（P1-2）。

所有伪彩都是 256 项 × 3 通道的 uint8 查表：
    rgb = lut[gray]        # (H, W, 3)
一次 gather 就完成（3072² 约 10ms 级），不经过浮点中间量。

DICOM 的 VOILUTSequence 是文件自带的查找表（把 rescale 后的像素值
映射到显示值/伪彩），这里负责解析与应用。
"""

from __future__ import annotations

from functools import lru_cache

import numpy as np

# 内置伪彩（顺序即 UI 顺序；gray = 不套表）
COLORMAPS = ("gray", "invert", "hot", "rainbow")
COLORMAP_LABELS = {
    "gray": "灰度",
    "invert": "灰度反相",
    "hot": "热力",
    "rainbow": "彩虹",
}


@lru_cache(maxsize=16)
def get_lut(name: str) -> np.ndarray:
    """返回 (256, 3) uint8 查表。"""
    if name not in COLORMAPS:
        raise ValueError(f"未知伪彩色表: {name}")
    t = np.linspace(0.0, 1.0, 256, dtype=np.float32)

    if name == "gray":
        v = np.arange(256, dtype=np.uint8)
        return np.stack([v, v, v], axis=1)

    if name == "invert":
        v = (255 - np.arange(256)).astype(np.uint8)
        return np.stack([v, v, v], axis=1)

    if name == "hot":
        # 黑 → 红 → 黄 → 白
        r = np.clip(t * 3.0, 0.0, 1.0)
        g = np.clip(t * 3.0 - 1.0, 0.0, 1.0)
        b = np.clip(t * 3.0 - 2.0, 0.0, 1.0)
        return (np.stack([r, g, b], axis=1) * 255.0).round().astype(np.uint8)

    # rainbow（类 jet）：蓝 → 青 → 绿 → 黄 → 红
    r = np.clip(1.5 - np.abs(4.0 * t - 3.0), 0.0, 1.0)
    g = np.clip(1.5 - np.abs(4.0 * t - 2.0), 0.0, 1.0)
    b = np.clip(1.5 - np.abs(4.0 * t - 1.0), 0.0, 1.0)
    return (np.stack([r, g, b], axis=1) * 255.0).round().astype(np.uint8)


def apply_colormap(gray: np.ndarray, name: str | None) -> np.ndarray:
    """把 8bit 灰度数组套上伪彩 → (H, W, 3) uint8。

    - ``None`` / ``"gray"``：原样返回（不复制）。
    - 输入是彩色（3/4 通道）：伪彩无意义，原样返回。
    - 输入不是 uint8：先归一化到 0–255。
    """
    if not name or name == "gray":
        return gray
    lut = get_lut(name)                 # 未知名称在这里抛 ValueError
    a = np.asarray(gray)
    if a.ndim == 3:
        if a.shape[2] == 1:
            a = a[:, :, 0]
        else:
            return gray
    if a.dtype != np.uint8:
        from .convert import auto_normalize
        a = auto_normalize(a)
    return np.ascontiguousarray(lut[a])


# ---------------------------------------------------------------- VOI LUT ----
def parse_voi_luts(ds) -> list[dict]:
    """从 pydicom Dataset 读 ``VOILUTSequence``。

    返回 ``[{"name": str, "first": int, "data": np.ndarray(uint8)}, ...]``；
    任何一项解析失败就跳过它（坏标签不能挡住看图）。
    """
    out: list[dict] = []
    seq = getattr(ds, "VOILUTSequence", None)
    if not seq:
        return out
    for i, item in enumerate(seq):
        try:
            desc = getattr(item, "LUTDescriptor", None)
            raw = getattr(item, "LUTData", None)
            if desc is None or raw is None:
                continue
            vals = [int(x) for x in desc]
            if not vals:
                continue
            n = vals[0] if vals[0] > 0 else 65536
            first = vals[1] if len(vals) > 1 else 0
            bits = vals[2] if len(vals) > 2 else 8

            # LUTData 的 VR 是 OW/US：pydicom 读回来可能是 bytes（8bit 或
            # 16bit 编码）也可能是 MultiValue。按字节长度判断实际位宽，
            # 不能只看 LUTDescriptor 的第三值（有些设备写 8 但按 16bit 存）。
            if isinstance(raw, (bytes, bytearray, memoryview)):
                raw_bytes = bytes(raw)
                if len(raw_bytes) >= n * 2 or bits > 8:
                    arr = np.frombuffer(raw_bytes, dtype=np.uint16)
                else:
                    arr = np.frombuffer(raw_bytes, dtype=np.uint8)
            else:
                arr = np.asarray(raw)
                if arr.dtype not in (np.uint8, np.uint16):
                    arr = arr.astype(np.uint16)
            arr = arr.ravel()[:n]
            if arr.size == 0:
                continue
            if bits > 8 or int(arr.max()) > 255:
                # 16bit 输出的 VOI LUT：线性压到显示 8bit
                arr = np.clip(
                    np.rint(arr.astype(np.float32) * (255.0 / 65535.0)),
                    0, 255).astype(np.uint8)
            else:
                arr = np.ascontiguousarray(arr, dtype=np.uint8)
            name = str(getattr(item, "LUTExplanation", "") or f"VOI LUT #{i + 1}")
            out.append({"name": name, "first": first, "data": arr})
        except Exception:
            continue
    return out


def apply_voi_lut(values: np.ndarray, first: int, lut: np.ndarray) -> np.ndarray:
    """按 VOI LUT 映射：index = round(value) - first，越界钳到表两端。"""
    a = np.asarray(values)
    v = np.rint(a) if a.dtype.kind == "f" else a
    idx = v.astype(np.int32) - int(first)
    np.clip(idx, 0, len(lut) - 1, out=idx)
    return np.ascontiguousarray(lut[idx])
