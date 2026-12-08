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

from ._version import display_version as _dv          # noqa: E402
from ._version import version_string as _vs           # noqa: E402

# __version__ 必须是**完整**版本号（含 CI 注入的构建序号），
# 不能只取 VERSION —— 更新检查拿它去和 release 的 tag 比较，
# 如果这里丢掉 BUILD_NUMBER，装完新版仍是 0.1.0，
# 会一直提示"有新版本"，陷入死循环。
__version__ = _vs()

APP_NAME = "Lumen"
APP_DISPLAY_NAME = "Lumen 流明"
APP_VERSION = __version__
APP_VERSION_DISPLAY = _dv()
