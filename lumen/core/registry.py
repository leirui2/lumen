from __future__ import annotations

"""扩展名 + 内容嗅探 → 具体解码器。所有格式知识的唯一入口。"""

from pathlib import Path

from .source import ImageSource

RASTER_EXT = {
    ".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".bmp", ".dib", ".gif", ".webp",
    ".tif", ".tiff", ".ico", ".tga", ".ppm", ".pgm", ".pbm", ".pnm", ".psd",
    ".heic", ".heif", ".avif", ".jxl", ".svg",
}

DICOM_EXT = {".dcm", ".dicom", ".ima", ".dc3"}

CAMERA_RAW_EXT = {
    ".cr2", ".cr3", ".crw", ".nef", ".nrw", ".arw", ".srf", ".sr2", ".raf",
    ".orf", ".rw2", ".pef", ".dng", ".srw", ".3fr", ".fff", ".iiq", ".x3f",
    ".erf", ".mef", ".mos", ".kdc", ".dcr", ".mrw", ".raw2",
}

BARE_RAW_EXT = {".raw", ".bin16", ".gray16"}

# 文件对话框/文件夹扫描用
ALL_EXT = RASTER_EXT | DICOM_EXT | CAMERA_RAW_EXT | BARE_RAW_EXT


def sniff_dicom(path: Path) -> bool:
    """DICOM Part 10: 偏移 128 处是 'DICM'；无前导的裸 DICOM 用回退判定。"""
    try:
        with open(path, "rb") as f:
            head = f.read(132)
    except OSError:
        return False
    if len(head) >= 132 and head[128:132] == b"DICM":
        return True
    # 无 preamble 的 DICOM：前 4 字节常是组号 0x0002/0x0008（小端）
    return len(head) >= 8 and head[0] in (0x02, 0x08) and head[1] == 0x00 and head[2:4] in (b"\x00\x00", b"\x01\x00", b"\x02\x00")


# DNGVersion 标签号（TIFF IFD0 里出现即视为 DNG 容器）
_TAG_DNG_VERSION = 50706


def sniff_tiff_kind(path: Path) -> str | None:
    """嗅探 TIFF 魔数（给 .raw 兜底）：返回 "dng" / "tiff" / None。

    `.raw` 是通用后缀，部分设备直接导出 TIFF / DNG 容器但沿用 .raw 名字。
    这类文件有文件头（II*\\0 / MM\\0*），不需要用户填宽高：
    - DNG（IFD0 带 DNGVersion）→ 交给相机 RAW 解码器（rawpy）；
    - 普通 TIFF → 交给位图解码器（Pillow）。
    """
    try:
        with open(path, "rb") as f:
            head = f.read(8)
    except OSError:
        return None
    if len(head) < 8:
        return None
    if head[:2] == b"II" and head[2:4] in (b"*\x00", b"+\x00"):
        bigtiff = head[2:4] == b"+\x00"
    elif head[:2] == b"MM" and head[2:4] in (b"\x00*", b"\x00+"):
        bigtiff = head[2:4] == b"\x00+"
    else:
        return None
    if bigtiff:
        return "tiff"
    try:
        from .raw import _read_ifd0
        tags = _read_ifd0(path)
        if _TAG_DNG_VERSION in tags:
            return "dng"
    except Exception:
        pass
    return "tiff"


def is_supported(path: str | Path) -> bool:
    p = Path(path)
    ext = p.suffix.lower()
    if ext in ALL_EXT:
        return True
    # 未知扩展名才嗅探：每个文件开一次文件句柄读 132 字节，
    # 几百个文件的目录会累积成几百毫秒。
    return sniff_dicom(p)


def open_source(path: str | Path, *, force: str | None = None,
                use_cache: bool = True,
                raw_override: dict | None = None) -> ImageSource:
    """按扩展名 + 嗅探派发。``force`` 可强制 "dicom"/"raster"/"raw"/"bareraw"。

    ``raw_override``：裸 RAW（bareraw）显式参数——来自「RAW 参数」对话框，
    仅本次打开生效；传了它就不再看 sidecar / 自动推断。

    ``use_cache``：命中磁盘元数据缓存时跳过解析，把 22ms/张 降到 ~1ms。
    只对**元数据**生效——像素永远实时读，缓存旧像素会显示错内容。
    裸 RAW 除外：它的元数据取决于 sidecar / override，而缓存键只有 RAW
    自身的 mtime+size，sidecar 变了感知不到，所以始终绕过缓存。
    """
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(str(p))

    ext = p.suffix.lower()
    kind = force

    if kind is None:
        if ext in DICOM_EXT or (ext not in ALL_EXT and sniff_dicom(p)):
            kind = "dicom"
        elif ext in CAMERA_RAW_EXT:
            kind = "raw"
        elif ext in BARE_RAW_EXT:
            tkind = sniff_tiff_kind(p)
            if tkind == "dng":
                kind = "raw"        # TIFF/DNG 容器：rawpy 解码
            elif tkind == "tiff":
                kind = "raster"     # 普通 TIFF 容器：Pillow 解码
            else:
                kind = "bareraw"
        else:
            kind = "raster"

    # ---- 元数据缓存 ----
    # 裸 RAW 与 .raw/.bin16/.gray16 后缀一律绕过缓存：它们的解析结果取决于
    # sidecar / override / 文件头嗅探，而缓存键只有文件自身的 mtime+size。
    use_cache = bool(use_cache) and kind != "bareraw" and ext not in BARE_RAW_EXT
    cached = None
    if use_cache:
        try:
            from . import cache
            cached = cache.get_meta(p)
        except Exception:
            cached = None

    src = _make_source(p, kind, raw_override=raw_override)

    if cached is not None:
        # 用缓存替换构造函数里解析出的 meta
        src.meta = cached
        return src

    if use_cache:
        try:
            from . import cache
            cache.put_meta(p, src.meta)
        except Exception:
            pass
    return src


def _make_source(p: Path, kind: str,
                 raw_override: dict | None = None) -> ImageSource:
    if kind == "dicom":
        from .dicom import DicomSource
        return DicomSource(p)
    if kind == "raw":
        from .raw import CameraRawSource
        return CameraRawSource(p)
    if kind == "bareraw":
        from .bareraw import BareRawSource
        return BareRawSource(p, override=raw_override)

    from .raster import RasterSource
    return RasterSource(p)
