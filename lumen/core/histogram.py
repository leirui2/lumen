"""直方图计数（P1-4）：纯 numpy，无 Qt，便于单测。

输入是**屏幕上显示的 uint8 数组**（已套窗宽窗位/伪彩前的灰度）：调窗时
显示值分布会实时变化，直方图跟着刷新就能看出曝光是否合理。

大图抽样到 ≤100 万像素再 bincount：
- 3072² 全量 bincount 约 9M 像素，约 8ms；抽样后 ~1ms，拖窗时 60fps 不卡；
- 同一张图连续拖动时取样步长固定（按尺寸算），分布形状稳定不跳。
"""

from __future__ import annotations

import numpy as np

MAX_SAMPLES = 1_000_000


def histogram_counts(arr, max_samples: int = MAX_SAMPLES) -> np.ndarray:
    """返回长度 256 的 int64 计数数组（bin 0..255 对应灰度 0..255）。

    支持：
    - 2D 灰度 uint8（其他 dtype 先归一化到 uint8）；
    - 3D RGB/RGBA（用整数亮度 (77R+150G+29B)>>8，与感知亮度近似）；
    - 超过 ``max_samples`` 个像素时等步长抽样（结果总数 = 抽样数）。
    """
    a = np.asarray(arr)
    if a.size == 0:
        return np.zeros(256, dtype=np.int64)

    if a.ndim == 3:
        if a.shape[2] == 1:
            a = a[:, :, 0]
        else:
            total = a.shape[0] * a.shape[1]
            step = max(1, total // max(1, int(max_samples)))
            flat = a.reshape(total, a.shape[2])
            sub = flat[::step]
            r = sub[:, 0].astype(np.uint16)
            g = sub[:, 1].astype(np.uint16)
            b = sub[:, 2].astype(np.uint16)
            luma = ((r * 77 + g * 150 + b * 29) >> 8).astype(np.uint8)
            return np.bincount(luma, minlength=256)[:256].astype(np.int64)

    if a.ndim != 2:
        raise ValueError(f"不支持的数组形状: {a.shape}")

    if a.dtype != np.uint8:
        from .convert import auto_normalize
        a = auto_normalize(a)

    total = a.size
    step = max(1, total // max(1, int(max_samples)))
    sample = a.ravel()[::step]
    return np.bincount(sample, minlength=256)[:256].astype(np.int64)
