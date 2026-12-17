"""相机 RAW（CR2/CR3/NEF/ARW/DNG/RAF/ORF/RW2/PEF/...）。

分两层：
1. **头解析**（纯 Python TIFF IFD，零依赖）：取机型、尺寸、位深，用于"能识别但暂不能显示"的场景。
2. **像素解码**（rawpy/libraw，可选依赖）：demosaic 后内存约为原始 CFA 的 4 倍，必须限制并发。

CR3 是 ISO-BMFF 容器而非 TIFF，IFD 解析会失败 —— 属预期，降级处理。
"""

from __future__ import annotations

import struct
from pathlib import Path

import numpy as np

from .errors import DecoderUnavailable
from .source import ImageMeta, ImageSource

_TYPE_SIZE = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8}
_TYPE_FMT = {1: "B", 3: "H", 4: "I", 6: "b", 8: "h", 9: "i", 11: "f", 12: "d"}

_TAG_MAKE = 271
_TAG_MODEL = 272
_TAG_WIDTH = 256
_TAG_HEIGHT = 257
_TAG_BITS = 258
_TAG_COMPRESSION = 259
_TAG_SAMPLES = 277
_TAG_CFA_PATTERN = 33422
_TAG_DNG_VERSION = 50706
_TAG_ORIENTATION = 274


def _read_ifd0(path: Path) -> dict[int, object]:
    """解析 TIFF IFD0。失败返回空 dict（CR3、X3F 等非 TIFF 容器）。"""
    try:
        with open(path, "rb") as f:
            head = f.read(8)
            if len(head) < 8:
                return {}
            if head[:2] == b"II":
                bo = "<"
            elif head[:2] == b"MM":
                bo = ">"
            else:
                return {}
            magic = struct.unpack(bo + "H", head[2:4])[0]
            if magic == 43:      # BigTIFF
                return {"_bigtiff": True}
            if magic != 42:
                return {}
            off = struct.unpack(bo + "I", head[4:8])[0]
            f.seek(off)
            raw_count = f.read(2)
            if len(raw_count) < 2:
                return {}
            count = struct.unpack(bo + "H", raw_count)[0]
            if count > 4096:
                return {}
            out: dict[int, object] = {}
            for _ in range(count):
                ent = f.read(12)
                if len(ent) < 12:
                    break
                tag, typ, cnt = struct.unpack(bo + "HHI", ent[:8])
                size = _TYPE_SIZE.get(typ, 1) * cnt
                if size <= 4:
                    payload = ent[8:8 + size]
                else:
                    voff = struct.unpack(bo + "I", ent[8:12])[0]
                    cur = f.tell()
                    f.seek(voff)
                    payload = f.read(size)
                    f.seek(cur)
                if typ in (2, 7):  # ASCII / UNDEFINED
                    val: object = payload.rstrip(b"\x00").decode("latin-1", "replace")
                elif typ in _TYPE_FMT:
                    n = max(1, size // _TYPE_SIZE[typ])
                    vals = struct.unpack(bo + _TYPE_FMT[typ] * n, payload[:_TYPE_SIZE[typ] * n])
                    val = vals[0] if len(vals) == 1 else list(vals)
                else:
                    val = payload
                out[tag] = val
            return out
    except Exception:
        return {}


_RAW_NAMES = {
    ".cr2": "Canon CR2", ".cr3": "Canon CR3", ".crw": "Canon CRW",
    ".nef": "Nikon NEF", ".nrw": "Nikon NRW", ".arw": "Sony ARW",
    ".srf": "Sony SRF", ".sr2": "Sony SR2", ".raf": "Fuji RAF",
    ".orf": "Olympus ORF", ".rw2": "Panasonic RW2", ".pef": "Pentax PEF",
    ".dng": "Adobe DNG", ".srw": "Samsung SRW", ".3fr": "Hasselblad 3FR",
    ".fff": "Hasselblad FFF", ".iiq": "Phase One IIQ", ".x3f": "Sigma X3F",
    ".erf": "Epson ERF", ".mef": "Mamiya MEF", ".mos": "Leaf MOS",
    ".kdc": "Kodak KDC", ".dcr": "Kodak DCR", ".mrw": "Minolta MRW",
}

# demosaic 算法选项（P1-3）。UI 用 *_LABELS 显示，配置文件里存 key。
RAW_DEMOSAIC_CHOICES = ("AHD", "DCB", "VNG", "PPG", "LINEAR")
RAW_DEMOSAIC_LABELS = {
    "AHD": "AHD（默认，细节与速度均衡）",
    "DCB": "DCB（边缘细节更多，稍慢）",
    "VNG": "VNG（高频伪色较少）",
    "PPG": "PPG（速度较快）",
    "LINEAR": "LINEAR（最快，画质最低）",
}


def normalize_demosaic(name: str | None) -> str:
    """把设置里的算法名规整成合法 key；非法/空回退 AHD。"""
    s = str(name or "").strip().upper()
    return s if s in RAW_DEMOSAIC_CHOICES else "AHD"


class CameraRawSource(ImageSource):
    def __init__(self, path: str | Path) -> None:
        super().__init__(path)
        ext = self.path.suffix.lower()
        tags = _read_ifd0(self.path)

        make = str(tags.get(_TAG_MAKE, "") or "").strip()
        model = str(tags.get(_TAG_MODEL, "") or "").strip()
        width = int(tags.get(_TAG_WIDTH, 0) or 0)
        height = int(tags.get(_TAG_HEIGHT, 0) or 0)
        bits = tags.get(_TAG_BITS, 0)
        bits_v = int(bits[0]) if isinstance(bits, list) and bits else int(bits or 0)

        extra = {
            "格式": _RAW_NAMES.get(ext, ext.upper() or "RAW"),
            "厂商": make or "(头解析失败)",
            "机型": model or "(头解析失败)",
            "容器": "TIFF (IFD0)" if tags else "未知/非 TIFF",
        }
        if tags.get(_TAG_DNG_VERSION):
            extra["DNG 版本"] = str(tags[_TAG_DNG_VERSION])
        if tags.get(_TAG_CFA_PATTERN):
            extra["CFA 排列"] = str(tags[_TAG_CFA_PATTERN])
        if tags.get(_TAG_ORIENTATION):
            extra["方向"] = str(tags[_TAG_ORIENTATION])

        self.meta = ImageMeta(
            path=self.path,
            format=_RAW_NAMES.get(ext, "RAW"),
            width=width,
            height=height,
            frames=1,
            bit_depth=bits_v or 14,
            channels=1,
            dtype="uint16",
            size_bytes=self.path.stat().st_size,
            compressed=None,
            extra=extra,
        )
        self._rawpy_ok = self._probe_rawpy()

    @staticmethod
    def _probe_rawpy() -> bool:
        try:
            import rawpy  # noqa: F401
            return True
        except Exception:
            return False

    @property
    def can_render(self) -> bool:
        return self._rawpy_ok

    def read(self, index: int = 0, target_w: int | None = None) -> np.ndarray:
        if not self._rawpy_ok:
            raise DecoderUnavailable(
                "识别为相机 RAW，但未安装解码器。\n"
                "需要 libraw 绑定：pip install rawpy\n"
                "（装完后无需重启程序，重新打开该文件即可）"
            )
        import rawpy

        # P1-3：demosaic 算法与半尺寸开关从设置读；非法算法名回退 AHD。
        try:
            from ..config import settings
            s = settings()
            algo_name = normalize_demosaic(s.get("raw_demosaic", "AHD"))
            force_half = bool(s.get("raw_half_size", False))
        except Exception:
            algo_name, force_half = "AHD", False
        algo_enum = getattr(rawpy, "DemosaicAlgorithm", None)
        algo = getattr(algo_enum, algo_name, None) if algo_enum else None

        with rawpy.imread(str(self.path)) as raw:
            half = force_half
            if target_w and self.meta.width and target_w * 2 <= self.meta.width:
                half = True  # 半尺寸直接把 demosaic 输出减半，省 4 倍内存
            kwargs = dict(use_camera_wb=True, half_size=half,
                          no_auto_bright=False, output_bps=8)
            if algo is not None:
                kwargs["demosaic_algorithm"] = algo
            rgb = raw.postprocess(**kwargs)
        if target_w:
            from .convert import downsample
            rgb = downsample(rgb, target_w)
        return rgb

    def thumbnail(self, size: int = 48) -> np.ndarray | None:
        if not self._rawpy_ok:
            return None
        try:
            import rawpy
            with rawpy.imread(str(self.path)) as raw:
                try:
                    thumb = raw.extract_thumb()
                except Exception:
                    return None
                from PIL import Image
                import io
                if thumb.format.name == "JPEG":
                    im = Image.open(io.BytesIO(thumb.data))
                else:
                    im = Image.frombytes("RGB", (thumb.data.shape[1], thumb.data.shape[0]), thumb.data.tobytes())
                im.thumbnail((size * 2, size * 2))
                return np.asarray(im.convert("RGB"))
        except Exception:
            return None
