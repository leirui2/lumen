"""Lumen 流明 —— 轻量看图器。

设计红线（改动前先读）：
1. UI 永远拿不到整图。所有像素访问走 ``ImageSource.read/render``，按目标宽度降采样。
2. 16bit 全程 16bit，只在合成显示那一步映射到 uint8。
3. 任何全量驻留的缓存都必须有 LRU 上限与拒绝路径。
"""

import os as _os

# numpy 自带的 OpenBLAS 默认按 CPU 线程数预留工作区：实测本机（16 逻辑核）
# 提交内存 +354MB，而看图全程一次 BLAS 都不调用。必须在 import numpy 之前压掉。
for _k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS",
           "NUMEXPR_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
    _os.environ.setdefault(_k, "1")

from ._version import VERSION as __version__          # noqa: E402
from ._version import display_version as _dv          # noqa: E402

APP_NAME = "Lumen"
APP_DISPLAY_NAME = "Lumen 流明"
APP_VERSION = __version__
APP_VERSION_DISPLAY = _dv()
