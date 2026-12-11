from __future__ import annotations

"""常见位图：JPEG / PNG / BMP / GIF / WebP / TIFF / ICO / TGA / PSD / HEIC / AVIF / SVG。

内存要点：
- JPEG 先 ``draft()`` 在 DCT 域降采样，27Mpx 图从 104MB 降到 6.5MB（实测）。
- 16bit TIFF/PNG 保持原 dtype，不提前转 float。
- 每次 read 重新 open，避免长期持有文件句柄与解码缓冲。
"""

from pathlib import Path

import numpy as np

from .convert import downsample
from .errors import UnsupportedFormat
from .source import ImageMeta, ImageSource

try:
    from PIL import Image, ImageOps
    Image.MAX_IMAGE_PIXELS = None  # 允许超大图；是否放行由上层内存预算决定
    _PIL_OK = True
except Exception:  # pragma: no cover
    _PIL_OK = False

# 可选解码器注册（装了才生效）
try:  # HEIC/HEIF
    import pillow_heif  # type: ignore
    pillow_heif.register_heif_opener()
except Exception:
    pass
try:  # AVIF
    import pillow_avif  # type: ignore  # noqa: F401
except Exception:
    pass

_16BIT_MODES = {"I;16", "I;16B", "I;16L", "I;16N", "I"}
_FLOAT_MODES = {"F"}


def _init_optional_formats() -> None:
    if not _PIL_OK:
        return


class RasterSource(ImageSource):
    def __init__(self, path: str | Path) -> None:
        super().__init__(path)
        self._svg = self.path.suffix.lower() == ".svg"
        if self._svg:
            self._init_svg()
            return
        if not _PIL_OK:
            raise UnsupportedFormat("Pillow 未安装，无法解码位图")
        self._init_pil()

    # ---- 元数据 --------------------------------------------------------
    def _init_pil(self) -> None:
        with Image.open(self.path) as im:
            n_frames = int(getattr(im, "n_frames", 1) or 1)
            mode = im.mode
            bands = len(im.getbands())
            if mode in _16BIT_MODES:
                bit, ch = 16, 1
            elif mode in _FLOAT_MODES:
                bit, ch = 32, 1
            elif mode == "P":
                bit, ch = 8, 3
            elif bands == 2:
                bit, ch = 8, 3
            elif bands == 4:
                bit, ch = 8, 4
            elif bands == 1:
                bit, ch = 8, 1
            else:
                bit, ch = 8, 3
            self.meta = ImageMeta(
                path=self.path,
                format=(im.format or self.path.suffix.lstrip(".")).upper(),
                width=im.width,
                height=im.height,
                frames=n_frames,
                bit_depth=bit,
                channels=ch,
                dtype="uint16" if bit == 16 else ("float32" if bit == 32 and mode in _FLOAT_MODES else "uint8"),
                size_bytes=self.path.stat().st_size,
                compressed=(im.info.get("compression") not in (None, 0, 1)),
                extra={"mode": mode, "n_frames": n_frames},
            )
            info = getattr(im, "info", {}) or {}
            for key in ("dpi", "icc_profile", "exif"):
                if key in info:
                    val = info[key]
                    if key == "icc_profile":
                        # 保留原始字节供色彩管理使用；extra 里只放描述，
                        # 避免把几 KB 二进制塞进元数据面板。
                        if val:
                            self._icc = bytes(val)
                            from .color import describe_profile
                            self.meta.extra["色彩配置"] = describe_profile(self._icc)
                            self.meta.extra["ICC 大小"] = f"{len(val)} B"
                        else:
                            self._icc = None
                    elif key == "dpi":
                        self.meta.extra["dpi"] = val
                    else:
                        self.meta.extra["has_exif"] = True

    def icc_profile(self) -> bytes | None:
        """返回嵌入的 ICC 原始字节（没有则为 None）。"""
        return getattr(self, "_icc", None)

    def _init_svg(self) -> None:
        # SVG 只有矢量尺寸，交给 Qt 渲染时再定像素尺寸
        try:
            from PySide6.QtSvg import QSvgRenderer
            from PySide6.QtCore import QByteArray
            r = QSvgRenderer(QByteArray(self.path.read_bytes()))
            if not r.isValid():
                raise UnsupportedFormat("SVG 解析失败")
            ds = r.defaultSize()
            w = max(1, ds.width())
            h = max(1, ds.height())
        except UnsupportedFormat:
            raise
        except Exception as exc:
            raise UnsupportedFormat(f"SVG 渲染器不可用: {exc}") from exc
        self.meta = ImageMeta(
            path=self.path, format="SVG", width=w, height=h, frames=1,
            bit_depth=8, channels=4, dtype="uint8",
            size_bytes=self.path.stat().st_size, extra={"vector": True},
        )

    # ---- 大图按行读取 --------------------------------------------------
    def read_bands(self, band: int = 512):
        """逐行带读像素（生成器），用于超大图的流式处理。

        为什么要这个：``read()`` 会把整张图解进内存，10000² 的 RGB 就是
        286MB，再算掩码还要再来一份 int16 中间数组（572MB）→ 直接爆。

        这里用 Pillow 的 ``crop`` 按行带取，**源图不整份驻留**：
        10000² 的峰值只多一个行带（512×10000×3 = 15MB）。

        产出 (y0, y1, rgb_uint8) 三元组，rgb 是 (行数, W, 3)。
        """
        import numpy as np

        try:
            im = Image.open(self.path)
        except Exception as exc:
            raise UnsupportedFormat(f"无法打开 {self.path}: {exc}") from exc
        try:
            w, h = im.size
            # 统一成 RGB（去掉调色板/灰度等）
            if im.mode != "RGB":
                im = im.convert("RGB")
            for y0 in range(0, h, int(band)):
                y1 = min(h, y0 + int(band))
                crop = im.crop((0, y0, w, y1))
                arr = np.asarray(crop, dtype=np.uint8)
                if arr.ndim == 2:
                    arr = np.repeat(arr[:, :, None], 3, axis=2)
                yield y0, y1, arr
        finally:
            try:
                im.close()
            except Exception:
                pass

    # ---- 像素 ----------------------------------------------------------
    def read(self, index: int = 0, target_w: int | None = None) -> np.ndarray:
        if self._svg:
            return self._read_svg(target_w)
        return self._read_pil(index, target_w)

    def _read_svg(self, target_w: int | None) -> np.ndarray:
        from PySide6.QtCore import QByteArray, QSize, Qt
        from PySide6.QtGui import QImage, QPainter
        from PySide6.QtSvg import QSvgRenderer

        scale = 1.0
        if target_w and self.meta.width > 0:
            scale = min(4.0, max(0.05, target_w / self.meta.width))
        w = max(1, int(self.meta.width * scale))
        h = max(1, int(self.meta.height * scale))
        r = QSvgRenderer(QByteArray(self.path.read_bytes()))
        img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        r.render(p)
        p.end()
        img = img.convertToFormat(QImage.Format.Format_RGBA8888)
        ptr = img.bits()
        arr = np.frombuffer(bytes(ptr), dtype=np.uint8).reshape(h, img.bytesPerLine() // 4, 4)
        return np.ascontiguousarray(arr[:, :w, :])

    def _read_pil(self, index: int, target_w: int | None) -> np.ndarray:
        im = Image.open(self.path)
        converted: Image.Image | None = None
        try:
            if index > 0 and int(getattr(im, "n_frames", 1) or 1) > index:
                im.seek(index)

            # 1) JPEG DCT 域降采样：内存核弹按钮
            if target_w and (im.format or "").upper() in ("JPEG", "MPO") and im.width > target_w * 1.1:
                ratio = target_w / float(im.width)
                im.draft("RGB", (max(1, int(im.width * ratio)), max(1, int(im.height * ratio))))

            # 2) 方向校正（手机竖拍/DSLR 旋转）
            im = ImageOps.exif_transpose(im) or im

            # 3) 通道规整：QImage 只吃 1/3/4
            if im.mode in ("P", "PA", "LA", "L", "I", "I;16", "I;16B", "I;16L", "F"):
                if im.mode not in ("L",):
                    if im.mode in _16BIT_MODES or im.mode in _FLOAT_MODES:
                        pass  # 保位深，交给 convert
                    else:
                        converted = im.convert("RGBA" if "A" in im.mode else "RGB")
                        im = converted
            elif im.mode not in ("RGB", "RGBA"):
                converted = im.convert("RGB")
                im = converted

            arr = np.asarray(im)
        finally:
            if converted is not None:
                converted.close()
            im.close()

        if arr.ndim == 3 and arr.shape[2] == 2:
            arr = np.repeat(arr[:, :, :1], 3, axis=2)
        if target_w:
            arr = downsample(arr, target_w)
        return arr
