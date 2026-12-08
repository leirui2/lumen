from __future__ import annotations

"""像素 → 显示字节的转换层。

规则：
- 只有这里知道"什么算好看"：位深归一化、窗宽窗位、反相、缩放。
- 输出的数组必须 uint8、C 连续、shape 为 (H, W) 或 (H, W, 3|4)。
"""

import numpy as np


def auto_normalize(
    arr: np.ndarray,
    lo: float | None = None,
    hi: float | None = None,
) -> np.ndarray:
    """任意 dtype → uint8。uint8 原样返回（零拷贝）。"""
    a = np.asarray(arr)
    if a.dtype == np.uint8:
        return a
    if a.dtype == np.bool_:
        return (a.astype(np.uint8) * 255)

    if a.dtype.kind == "f":
        finite = np.isfinite(a)
        if not finite.any():
            return np.zeros(a.shape, np.uint8)
        vmin = float(a[finite].min()) if lo is None else float(lo)
        vmax = float(a[finite].max()) if hi is None else float(hi)
        a = np.nan_to_num(a, nan=vmin, posinf=vmax, neginf=vmin)
    else:
        vmin = float(a.min()) if lo is None else float(lo)
        vmax = float(a.max()) if hi is None else float(hi)

    if vmax <= vmin:
        vmax = vmin + 1.0
    out = (a.astype(np.float32, copy=False) - vmin) * (255.0 / (vmax - vmin))
    return np.clip(out, 0, 255).astype(np.uint8)


def percentile_window(arr: np.ndarray, low: float = 1.0, high: float = 99.0) -> tuple[float, float]:
    """按百分位取稳健窗；比 min/max 抗噪点、抗死像素。"""
    a = np.asarray(arr)
    if a.size == 0:
        return 0.0, 1.0
    if a.dtype.kind == "f":
        a = a[np.isfinite(a)]
        if a.size == 0:
            return 0.0, 1.0
    sample = a
    if a.size > 2_000_000:  # 大图抽样，避免再解一份
        step = max(1, a.size // 2_000_000)
        sample = a.ravel()[::step]
    lo, hi = np.percentile(sample, [low, high])
    lo, hi = float(lo), float(hi)
    if hi <= lo:
        hi = lo + 1.0
    return lo, hi


def apply_window(
    arr: np.ndarray,
    center: float,
    width: float,
    invert: bool = False,
) -> np.ndarray:
    """DICOM 的 VOI 线性窗：输出 uint8。width<=0 时退化为自动归一化。"""
    if width <= 0:
        out = auto_normalize(arr, center - 1, center + 1)
    else:
        lo = center - width / 2.0
        hi = center + width / 2.0
        out = auto_normalize(arr, lo, hi)
    if invert:
        out = 255 - out
    return out


# ---- 整数位深的查表窗 ----------------------------------------------------
# 一张 3072² 的 16bit 图做 float32 窗口：astype 37.7MB + 浮点减法乘法 + clip，
# 实测 ~60ms。查表则是 65536 项建表 + 一次 gather，同一个窗口只建一次表。
_LUT_CACHE: dict[tuple, np.ndarray] = {}
_LUT_MAX = 64          # 缓存条目上限，超过就整体清空（窗口拖拽时会刷新很多次）


def _window_lut(lo: float, hi: float, invert: bool, dtype: np.dtype) -> np.ndarray:
    key = (round(lo, 4), round(hi, 4), invert, dtype.str)
    lut = _LUT_CACHE.get(key)
    if lut is not None:
        return lut
    if hi <= lo:
        hi = lo + 1.0
    maxv = 65535 if dtype.itemsize == 2 else 255
    table = np.arange(maxv + 1, dtype=np.float32)
    table = (table - lo) * (255.0 / (hi - lo))
    lut = np.clip(table, 0, 255).astype(np.uint8)
    if invert:
        lut = 255 - lut
    if len(_LUT_CACHE) >= _LUT_MAX:
        _LUT_CACHE.clear()
    _LUT_CACHE[key] = lut
    return lut


def window_int(arr: np.ndarray, center: float, width: float, invert: bool = False) -> np.ndarray:
    """整数数组（uint8/uint16/int16）走查表窗口，避免 float32 中转。

    与 ``apply_window`` 数值等价，但对 16bit 大图快一个量级。
    """
    a = np.asarray(arr)
    if a.dtype.kind not in "ui" or a.dtype.itemsize > 2:
        return apply_window(a, center, width, invert)
    if width <= 0:
        return apply_window(a, center, width, invert)
    lo = center - width / 2.0
    hi = center + width / 2.0
    if a.dtype == np.uint16:
        lut = _window_lut(lo, hi, invert, a.dtype)
        return lut[a]
    # uint8 / int16：走 float 路径更省事，量也小
    return apply_window(a, center, width, invert)


def clear_lut_cache() -> None:
    _LUT_CACHE.clear()


def downsample(arr: np.ndarray, target_w: int | None) -> np.ndarray:
    """按目标宽度降采样。

    16bit 走切片步长（``arr[::sy, ::sx]``）—— 花式索引（linspace 生成的
    坐标数组）要逐元素 gather，3072² 实测慢 3 倍以上，而看图缩略阶段
    步长抽样的观感与 LANCZOS 几无差别。8bit 彩色仍走 PIL LANCZOS。
    """
    if not target_w or arr.shape[1] <= target_w * 1.02:
        return arr

    h, w = arr.shape[:2]
    scale = target_w / float(w)
    new_w = max(1, int(round(w * scale)))
    new_h = max(1, int(round(h * scale)))

    if arr.dtype == np.uint16 or arr.ndim == 2:
        # 整数步长：需要至少 1 的步长，抽样后可能略多于 target_w，再裁一次
        sy = max(1, h // new_h)
        sx = max(1, w // new_w)
        out = arr[::sy, ::sx]
        if out.shape[1] > new_w or out.shape[0] > new_h:
            out = out[:new_h, :new_w]
        return np.ascontiguousarray(out)

    from PIL import Image

    if arr.shape[2] == 3:
        im = Image.fromarray(arr, "RGB")
    elif arr.shape[2] == 4:
        im = Image.fromarray(arr, "RGBA")
    else:
        return arr
    im = im.resize((new_w, new_h), Image.LANCZOS)
    return np.asarray(im)


def to_qimage(arr: np.ndarray):
    """numpy → QImage，返回 (image, keepalive)。

    QImage 不拷贝像素；调用方必须持有 keepalive，否则内存被回收后花屏/崩溃。
    """
    from PySide6.QtGui import QImage

    a = np.ascontiguousarray(arr)
    if a.ndim == 2:
        h, w = a.shape
        fmt = QImage.Format.Format_Grayscale8
    elif a.ndim == 3:
        h, w, c = a.shape
        if c == 1:
            a = np.ascontiguousarray(a[:, :, 0])
            fmt = QImage.Format.Format_Grayscale8
        elif c == 3:
            fmt = QImage.Format.Format_RGB888
        elif c == 4:
            fmt = QImage.Format.Format_RGBA8888
        else:
            raise ValueError(f"不支持的通道数: {c}")
    else:
        raise ValueError(f"不支持的形状: {a.shape}")

    img = QImage(a.data, w, h, a.strides[0], fmt)
    return img, a


def has_transparency(arr: np.ndarray) -> bool:
    """源数组里是否真的有透明像素。

    Windows 上 QPixmap.fromImage() 常把 3 通道图转成 ARGB32，于是
    QPixmap.hasAlphaChannel() 恒为 True（alpha 全 255 也算“有 alpha 通道”），
    直接拿它决定画不画棋盘格，会让所有照片都铺上格子。所以从源数组抽样判断。
    """
    a = np.asarray(arr)
    if a.ndim != 3 or a.shape[2] != 4:
        return False
    step = max(1, min(a.shape[0] // 64, a.shape[1] // 64, 64))
    return int(a[::step, ::step, 3].min()) < 255
