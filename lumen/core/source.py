from __future__ import annotations

"""ImageSource 抽象：UI 与解码器之间唯一的契约。

任何解码器只要实现 ``read()``，就自动获得 ``render()``（归一化）与 ``thumbnail()``。
DICOM 这类有专属显示语义的格式覆盖 ``render()``。
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .convert import auto_normalize, downsample


@dataclass
class ImageMeta:
    path: Path
    format: str = "unknown"      # 显示用格式名，如 "JPEG" / "DICOM" / "CR3(RAW)"
    width: int = 0
    height: int = 0
    frames: int = 1
    bit_depth: int = 8           # 每通道位数
    channels: int = 3
    dtype: str = "uint8"
    size_bytes: int = 0
    compressed: bool | None = None
    extra: dict = field(default_factory=dict)

    @property
    def pixels(self) -> int:
        return max(0, self.width * self.height)

    @property
    def megapixels(self) -> float:
        return self.pixels / 1_000_000.0

    def describe(self) -> str:
        bits = f"{self.bit_depth}bit"
        ch = {1: "Gray", 2: "GA", 3: "RGB", 4: "RGBA"}.get(self.channels, f"{self.channels}ch")
        s = f"{self.width}×{self.height} {bits} {ch}"
        if self.frames > 1:
            s += f" ×{self.frames}帧"
        return s


class ImageSource(ABC):
    """一个可随机访问的图源。构造时只读元数据，不碰像素。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.meta: ImageMeta = ImageMeta(path=self.path)

    # ---- 生命周期 -------------------------------------------------------
    def close(self) -> None:  # 默认无状态
        pass

    def __enter__(self) -> "ImageSource":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ---- 必须实现 -------------------------------------------------------
    @abstractmethod
    def read(self, index: int = 0, target_w: int | None = None) -> np.ndarray:
        """读第 index 帧的原始位深数组，shape (H,W) 或 (H,W,C)。

        ``target_w`` 给定时允许解码器走降采样快路径（JPEG draft、TIFF 缩略 IFD）。
        """

    # ---- 默认实现 -------------------------------------------------------
    def render(self, index: int = 0, target_w: int | None = None, **opts) -> np.ndarray:
        """原始数组 → 可显示的 uint8（H,W）或（H,W,3）。

        ``colormap``（伪彩名）只对灰度结果生效；彩色图忽略。
        """
        arr = self.read(index, target_w)
        out = auto_normalize(arr)
        colormap = opts.get("colormap")
        if colormap and colormap != "gray" and out.ndim == 2:
            from .colormap import apply_colormap
            out = apply_colormap(out, colormap)
        return out

    def thumbnail(self, size: int = 48) -> np.ndarray | None:
        """给文件列表用的极小图。失败返回 None，绝不抛。"""
        try:
            target_w = min(int(size), max(1, self.meta.width or size))
            arr = self.render(0, target_w)
            return arr
        except Exception:
            return None

    def switch_frame(self, index: int) -> None:
        """多帧序列切换时的钩子（M1 无状态，直读）。"""

    def icc_profile(self) -> bytes | None:
        """嵌入的 ICC 配置原始字节；没有返回 None。

        默认实现返回 None —— 只有位图（JPEG/TIFF/PNG/WebP）通常带 ICC，
        DICOM 与 RAW 属于"原始数据"，不做色彩管理转换。
        """
        return None

    def pixel_spacing(self) -> tuple[float, float] | None:
        """每像素物理尺寸 (row_mm, col_mm)；没有空间标定返回 None。"""
        return None

    def value_transform(self) -> tuple[float, float]:
        """原始像素 → 物理值（如 CT 的 HU）的线性变换 (slope, intercept)。"""
        return 1.0, 0.0


class StaticSource(ImageSource):
    """把内存里已解好的数组包成 ImageSource（测试、剪贴板、生成图用）。"""

    def __init__(self, arr: np.ndarray, name: str = "<memory>", fmt: str = "MEM") -> None:
        super().__init__(name)
        self._arr = arr
        h, w = arr.shape[:2]
        c = arr.shape[2] if arr.ndim == 3 else 1
        self.meta = ImageMeta(
            path=Path(name),
            format=fmt,
            width=w,
            height=h,
            bit_depth=arr.dtype.itemsize * 8,
            channels=c,
            dtype=str(arr.dtype),
            size_bytes=arr.nbytes,
        )

    def read(self, index: int = 0, target_w: int | None = None) -> np.ndarray:
        return downsample(self._arr, target_w)
