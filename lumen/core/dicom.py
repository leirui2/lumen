from __future__ import annotations

"""DICOM：读头 + 按帧取像素 + 窗宽窗位。

内存要点（实测 200 帧×512²×16bit = 100MB）：
- ``pixel_array`` 全量 = +100MB 常驻、峰值 +200MB，19.6ms
- 按帧 seek + frombuffer = +0.5MB，0.5ms —— 差 200 倍，所以多帧必须走 seek。
"""

import os
from pathlib import Path

import numpy as np

from .colormap import apply_colormap, apply_voi_lut, parse_voi_luts
from .convert import (apply_window, auto_normalize, downsample, percentile_window,
                      window_int)
from .errors import DecoderUnavailable, UnsupportedFormat
from .source import ImageMeta, ImageSource

try:
    import pydicom
    from pydicom.uid import UID
    _PD_OK = True
except Exception:  # pragma: no cover
    _PD_OK = False

# 未压缩、且能整帧随机定位的传输语法
_UNCOMPRESSED_LE = {
    "1.2.840.10008.1.2",      # Implicit VR Little Endian
    "1.2.840.10008.1.2.1",    # Explicit VR Little Endian
    "1.2.840.10008.1.2.2",    # Explicit VR Big Endian
}

# 展示给用户看的关键标签（顺序即显示顺序）
_TAG_KEYS = [
    ("PatientName", "患者姓名"),
    ("PatientID", "患者 ID"),
    ("PatientSex", "性别"),
    ("PatientAge", "年龄"),
    ("PatientBirthDate", "出生日期"),
    ("Modality", "模态"),
    ("StudyDate", "检查日期"),
    ("StudyTime", "检查时间"),
    ("StudyDescription", "检查描述"),
    ("SeriesDescription", "序列描述"),
    ("BodyPartExamined", "检查部位"),
    ("ProtocolName", "扫描方案"),
    ("AccessionNumber", "检查号"),
    ("StudyID", "Study ID"),
    ("SeriesNumber", "序列号"),
    ("InstanceNumber", "实例号"),
    ("InstitutionName", "机构"),
    ("Manufacturer", "厂商"),
    ("ManufacturerModelName", "设备型号"),
    ("KVP", "kVp"),
    ("Exposure", "曝光 mAs"),
    ("SliceThickness", "层厚 mm"),
    ("PixelSpacing", "像素间距 mm"),
    ("WindowCenter", "窗位 WC"),
    ("WindowWidth", "窗宽 WW"),
    ("RescaleSlope", "斜率"),
    ("RescaleIntercept", "截距"),
    ("PhotometricInterpretation", "光度解释"),
    ("TransferSyntaxUID", "传输语法"),
    ("BitsAllocated", "位分配"),
    ("BitsStored", "有效位"),
    ("PixelRepresentation", "像素符号"),
    ("NumberOfFrames", "帧数"),
    ("StudyInstanceUID", "Study UID"),
    ("SeriesInstanceUID", "Series UID"),
    ("SOPInstanceUID", "SOP UID"),
]


def _parse_spacing(ds) -> tuple[float, float] | None:
    """解析像素间距（mm/像素）→ (row_mm, col_mm)。

    优先 PixelSpacing；没有时退到 ImagerPixelSpacing /
    NominalScannedPixelSpacing（部分 DR 设备只写这两个）。
    任何一项非正数或不可解析就当作没有标定（返回 None）。
    """
    for name in ("PixelSpacing", "ImagerPixelSpacing", "NominalScannedPixelSpacing"):
        val = getattr(ds, name, None)
        if val is None:
            continue
        try:
            if isinstance(val, str):
                parts = val.replace("\\", " ").split()
            elif isinstance(val, (list, tuple)):
                parts = [str(x) for x in val]
            else:
                parts = [str(x) for x in val]
            if len(parts) < 2:
                continue
            row_mm, col_mm = float(parts[0]), float(parts[1])
            if (row_mm > 0 and col_mm > 0
                    and np.isfinite(row_mm) and np.isfinite(col_mm)):
                return row_mm, col_mm
        except Exception:
            continue
    return None


def _decoder_ready() -> bool:
    try:
        import pylibjpeg  # noqa: F401
        return True
    except Exception:
        return False


def _first(value) -> float | None:
    """WindowCenter 可能是 MultiValue / '40\\400'。"""
    if value is None:
        return None
    try:
        if isinstance(value, (list, tuple)):
            return float(value[0])
        if hasattr(value, "__len__") and not isinstance(value, (str, bytes)):
            return float(value[0])
        s = str(value)
        return float(s.split("\\")[0])
    except Exception:
        return None


class DicomSource(ImageSource):
    def __init__(self, path: str | Path) -> None:
        super().__init__(path)
        if not _PD_OK:
            raise DecoderUnavailable("pydicom 未安装，无法读取 DICOM")
        try:
            ds = pydicom.dcmread(str(self.path), stop_before_pixels=True, force=False)
        except Exception as exc:
            raise UnsupportedFormat(f"DICOM 头解析失败: {exc}") from exc

        rows = int(getattr(ds, "Rows", 0) or 0)
        cols = int(getattr(ds, "Columns", 0) or 0)
        frames = int(getattr(ds, "NumberOfFrames", 1) or 1)
        bits = int(getattr(ds, "BitsAllocated", 16) or 16)
        spp = int(getattr(ds, "SamplesPerPixel", 1) or 1)
        pixel_rep = int(getattr(ds, "PixelRepresentation", 0) or 0)
        photometric = str(getattr(ds, "PhotometricInterpretation", "MONOCHROME2") or "MONOCHROME2")
        ts = str(getattr(ds.file_meta, "TransferSyntaxUID", "") or "")
        slope = float(getattr(ds, "RescaleSlope", 1.0) or 1.0)
        intercept = float(getattr(ds, "RescaleIntercept", 0.0) or 0.0)

        self.rows, self.cols = rows, cols
        self._frames = frames
        self._bits = bits
        self._spp = spp
        self._signed = pixel_rep == 1
        self._photometric = photometric.upper()
        self._ts = ts
        self._slope = slope
        self._intercept = intercept
        self._uncompressed = ts in _UNCOMPRESSED_LE
        self._little = ts != "1.2.840.10008.1.2.2"
        self._wc_tag = _first(getattr(ds, "WindowCenter", None))
        self._ww_tag = _first(getattr(ds, "WindowWidth", None))
        self._auto_window: tuple[float, float] | None = None
        self._tag_window_ok: bool | None = None
        self._raw_span: float | None = None
        # 空间标定（测量工具换算 mm 用）与文件自带的 VOI LUT（P1-1 / P1-2）
        self._pixel_spacing = _parse_spacing(ds)
        self._voi_luts = parse_voi_luts(ds)
        # 单帧缓存，键是 (index, target_w)。只缓存**降采样后的小结果**
        # （调窗拖拽会反复要同一个 target_w），全分辨率帧绝不缓存——
        # 一张 3072² 16bit 全帧是 18MB，缓存它等于白吃内存。
        self._cache: tuple[tuple[int, int | None], np.ndarray] | None = None

        extra = {}
        for name, label in _TAG_KEYS:
            if hasattr(ds, name):
                try:
                    val = str(getattr(ds, name))
                except Exception:
                    continue
                if val and val not in ("None", ""):
                    extra[f"{label} [{name}]"] = val
        extra["文件"] = str(self.path)
        if self._uncompressed:
            extra["传输语法类型"] = "未压缩"
        elif _decoder_ready():
            extra["传输语法类型"] = "已压缩（内置解码器可用）"
        else:
            extra["传输语法类型"] = "已压缩(需要解码器)"

        self.meta = ImageMeta(
            path=self.path,
            format="DICOM",
            width=cols,
            height=rows,
            frames=frames,
            bit_depth=bits,
            channels=3 if spp == 3 else 1,
            dtype="uint16" if bits > 8 else "uint8",
            size_bytes=self.path.stat().st_size,
            compressed=not self._uncompressed,
            extra=extra,
        )

    @property
    def photometric(self) -> str:
        return self._photometric

    # ---- 测量/选项目标 ---------------------------------------------------
    def pixel_spacing(self) -> tuple[float, float] | None:
        """(row_mm, col_mm)；无空间标定返回 None。"""
        return self._pixel_spacing

    def value_transform(self) -> tuple[float, float]:
        """原始像素 → 物理值（HU）的 (slope, intercept)。"""
        return self._slope, self._intercept

    def voi_luts(self) -> list[dict]:
        """文件自带的 VOI LUT 列表（只给 UI 显示用，data 不暴露）。"""
        return [{"name": d["name"], "first": d["first"],
                 "entries": int(len(d["data"]))} for d in self._voi_luts]

    # ---- 像素 ----------------------------------------------------------
    def read(self, index: int = 0, target_w: int | None = None) -> np.ndarray:
        index = max(0, min(index, self._frames - 1))
        key = (index, target_w)
        if self._cache and self._cache[0] == key:
            return self._cache[1]
        arr = self._read_frame(index)
        if target_w and arr.shape[1] > target_w * 1.02:
            arr = downsample(arr, target_w)
        # 只缓存降采样结果；全帧（target_w=None）用完就丢，由 read 调用方
        # 决定是否长期持有。这样反复调窗不会反复全帧解码，也不会驻留 18MB 全帧。
        if target_w:
            self._cache = (key, arr)
        else:
            self._cache = None
        return arr

    def _read_frame(self, index: int) -> np.ndarray:
        # 快路径：未压缩 + 单通道，按帧偏移直接 seek。
        # 单帧也要走 —— 20 张 3072² 的目录，每张全量 dcmread 要 19ms，
        # seek 只要 8ms，缩略图批量生成时差距被放大。
        if self._uncompressed and self._spp == 1:
            arr = self._seek_frame(index)
            if arr is not None:
                return arr
        # 慢路径：整文件解码（压缩语法 / RGB / 定位失败）
        try:
            return self._decode_one_frame(index)
        except Exception as exc:
            raise DecoderUnavailable(self._decode_error_message(exc)) from exc

    def _decode_one_frame(self, index: int) -> np.ndarray:
        """解码单个帧（含 J2K / JPEG / JPEG-LS / RLE 等压缩语法）。

        压缩多帧必须**按帧解码**：``ds.pixel_array`` 会把整个序列的所有帧
        一次解出来（60 帧 512² 16bit 就是 +100MB 峰值 +200MB），而
        ``pydicom.pixels.pixel_array(path, index=i)`` 只解请求的那一帧，
        内存与帧数无关 —— 这是多帧播放能稳定工作的前提。
        """
        try:
            from pydicom.pixels import pixel_array
        except Exception:                                    # pydicom < 2.3
            pixel_array = None
        if pixel_array is not None:
            try:
                return pixel_array(str(self.path), index=index)
            except TypeError:
                # 旧版 pydicom 的 pixel_array 没有 index 参数：退回整包解码
                pass
        ds = pydicom.dcmread(str(self.path))
        arr = ds.pixel_array
        if arr.ndim == 3 and self._frames > 1:
            arr = arr[index]
        elif arr.ndim == 4:
            arr = arr[index]
        return arr

    def _decode_error_message(self, exc: Exception) -> str:
        ts = self._ts or "未知传输语法"
        if not self._uncompressed:
            try:
                import pylibjpeg  # noqa: F401
                have = True
            except Exception:
                have = False
            if not have:
                return (
                    f"DICOM 像素解码失败（压缩传输语法 {ts}）。\n"
                    "当前缺少压缩帧解码器，需要：\n"
                    "pip install pylibjpeg pylibjpeg-libjpeg pylibjpeg-openjpeg\n"
                    "（打包版已内置；源码运行装完无需重启，重新打开即可）\n"
                    f"原始错误: {exc}"
                )
            return (
                f"DICOM 压缩帧解码失败（传输语法 {ts}）。\n"
                "已检测到 pylibjpeg，但该压缩语法可能缺对应插件：\n"
                "pip install pylibjpeg-libjpeg pylibjpeg-openjpeg\n"
                f"原始错误: {exc}"
            )
        return f"DICOM 像素解码失败（{ts}）。\n原始错误: {exc}"

    def _seek_frame(self, index: int) -> np.ndarray | None:
        bps = 1 if self._bits <= 8 else 2
        frame_bytes = self.rows * self.cols * bps * self._spp
        total = frame_bytes * self._frames
        try:
            fs = os.path.getsize(self.path)
        except OSError:
            return None
        off = fs - total
        if off < 132:  # 头部都不够，说明判断错了（尾部还有元素）
            return None
        code = ("<" if self._little else ">")
        if bps == 1:
            dtype = np.dtype(code + "u1")
        else:
            # PixelRepresentation=1 是 signed：CT 等值域从负值开始（配合
            # RescaleIntercept），按无符号读会整体 +32768 偏置，窗统计失真。
            dtype = np.dtype(code + ("i2" if self._signed else "u2"))
        try:
            with open(self.path, "rb") as f:
                f.seek(off + index * frame_bytes)
                buf = f.read(frame_bytes)
        except OSError:
            return None
        if len(buf) != frame_bytes:
            return None
        arr = np.frombuffer(buf, dtype=dtype).reshape(self.rows, self.cols)
        return arr.astype(dtype.newbyteorder("="), copy=False)

    # ---- 显示 ----------------------------------------------------------
    def render(self, index: int = 0, target_w: int | None = None,
               center: float | None = None, width: float | None = None,
               invert: bool | None = None, colormap: str | None = None,
               voi_lut: int | None = None) -> np.ndarray:
        if self._photometric.startswith("MONOCHROME"):
            # 先按 target_w 拿到（可能已缓存的）降采样数组，再做窗运算：
            # 3072² 降到 1835 宽只剩 36% 像素，窗口计算量同步下降，视觉上
            # 无差别（窗是逐像素线性映射）。调窗拖拽时 read() 命中缓存，
            # 不再反复全帧解码 + 降采样，只重算 LUT gather。
            work = self.read(index, target_w)
            do_invert = (self._photometric == "MONOCHROME1") if invert is None else invert

            # VOI LUT：文件自带的查找表（按 DICOM 语义先 rescale 再查表）
            if voi_lut is not None and 0 <= int(voi_lut) < len(self._voi_luts):
                info = self._voi_luts[int(voi_lut)]
                vals = self._rescaled(work)
                out = apply_voi_lut(vals, info["first"], info["data"])
                if do_invert:
                    out = 255 - out
                return self._finish_display(out, target_w, colormap)

            c, w = self._resolve_window(center, width, work)
            if self._slope != 1.0 or self._intercept != 0.0:
                # 有 rescale 时必须先换算，走 float 路径
                data = work.astype(np.float32, copy=False) * self._slope + self._intercept
                out = apply_window(data, c, w, invert=do_invert)
            else:
                out = window_int(work, c, w, invert=do_invert)
            return self._finish_display(out, target_w, colormap)

        # 彩色（非 MONOCHROME，如 RGB 内镜）：保持先归一化再降采样的语义
        arr = self.read(index, None)
        out = auto_normalize(arr)
        if target_w:
            out = downsample(out, target_w)
        return out

    @staticmethod
    def _finish_display(out: np.ndarray, target_w: int | None,
                        colormap: str | None) -> np.ndarray:
        if target_w and out.shape[1] > target_w:
            out = downsample(out, target_w)
        if colormap and colormap != "gray":
            out = apply_colormap(out, colormap)
        return out

    def _resolve_window(self, center, width, sample) -> tuple[float, float]:
        if center is not None and width is not None:
            return center, width
        if self._try_tag_window(sample):
            return self._wc_tag, self._ww_tag   # type: ignore[return-value]
        if self._auto_window is None:
            self._auto_window = percentile_window(self._rescaled(sample), 1.0, 99.0)
        return self._auto_window

    def _rescaled(self, sample: np.ndarray) -> np.ndarray:
        """把原始像素换算到 HU / 物理值空间。

        窗宽窗位标签永远定义在换算后的空间里（CT 的 WC=40 是 HU，
        而存储值是 1064）。任何统计、比较都必须先换算，否则量纲错位。
        """
        a = np.asarray(sample)
        if self._slope == 1.0 and self._intercept == 0.0:
            return a
        return a.astype(np.float32) * self._slope + self._intercept

    def _try_tag_window(self, sample: np.ndarray) -> bool:
        """判断文件自带的 WindowCenter/Width 是否可用。

        工业 DR 图常见问题是厂商把窗写错：实测某 3072² 背光板图
        WC=33497 WW=60043，而 99% 像素落在 4251–11442，套用后整图压成
        十几级灰阶，肉眼看就是一片黑。医学影像的窗通常合理，所以不一律
        丢弃，而是校验：窗区间必须与数据实际分布有足够重叠，且落进窗的
        像素不能太少。
        """
        if self._wc_tag is None or self._ww_tag is None:
            return False
        if self._ww_tag <= 0:
            return False
        if self._tag_window_ok is not None:
            return self._tag_window_ok

        lo = self._wc_tag - self._ww_tag / 2.0
        hi = self._wc_tag + self._ww_tag / 2.0
        sample = self._rescaled(sample)
        if sample.size > 500_000:
            step = max(1, sample.size // 500_000)
            sample = sample.ravel()[::step]

        p1, p50, p99 = np.percentile(sample, [1, 50, 99])
        inside = float(np.count_nonzero((sample >= lo) & (sample <= hi))) / max(1, sample.size)

        # 判据只有一条：动态范围利用率。
        #
        # 工业 DR 的典型故障不是"窗没盖住数据"，而是"窗比数据宽太多"：
        # 实测 WC=33497 WW=60043，而 p1..p99 只有 4251..11442（跨度 7191），
        # 利用率 12% —— 数据全在窗内，映射后却只剩十几级灰阶，一片黑。
        #
        # 反过来，"窗比数据窄"是正常且刻意的（医用脑窗 WC40/WW400 只框
        # 脑组织，外圈骨骼本就会饱和），此时利用率 >1 也完全合法。
        # 所以不能要求落窗比例高，只看利用率是否被浪费。
        data_span = max(1e-6, float(p99 - p1))
        util = data_span / float(self._ww_tag)
        ok = bool(util >= 0.50)
        if not ok and self._auto_window is None:
            self._auto_window = (float(p1 + p99) / 2.0, data_span)
        self._tag_window_ok = ok
        return ok

    def raw_range(self) -> float:
        """像素值的量级跨度，用于把拖拽增量换算成"物理"窗宽变化。

        取第一帧的 p1..p99 跨度（不是 max-min：极值通常是坏点或饱和区，
        会把灵敏度带偏）。带缓存，调窗时每次拖动都要问它。
        """
        if getattr(self, "_raw_span", None) is not None:
            return self._raw_span
        try:
            sample = self.read(0, 512)
            lo, hi = percentile_window(self._rescaled(sample), 1.0, 99.0)
            span = max(1.0, float(hi - lo))
        except Exception:
            span = 4096.0
        self._raw_span = span
        return span

    def default_window(self) -> tuple[float, float] | None:
        """返回当前使用的 (center, width)；未算过时按需计算。"""
        try:
            sample = self.read(0, 512)
        except Exception:
            return None
        if self._try_tag_window(sample):
            return self._wc_tag, self._ww_tag
        if self._auto_window is None:
            self._auto_window = percentile_window(self._rescaled(sample), 1.0, 99.0)
        return self._auto_window
