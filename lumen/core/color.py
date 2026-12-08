"""ICC 色彩管理。

为什么需要：同一张照片在不同设备上颜色不一样，因为
**文件里的 RGB 数值本身没有绝对含义** —— 它要配合 ICC 配置文件
才知道"这个 255,0,0 到底是哪种红"。不做色彩管理时，sRGB 的图
在广色域显示器上会明显过饱和（红色发荧光、肤色发橙）。

实现策略（按可靠性排序）：

1. **图像自带 ICC**（JPEG/TIFF/PNG/WebP 常见）→ 用 QColorSpace.fromIccProfile
   解析，再由 QImage.convertToColorSpace() 转到目标空间。
2. **图像没写 ICC** → 按格式约定当 sRGB 处理（JPEG/PNG 的实际标准）。
3. **目标空间** → 显示器 ICC（Windows 可从 ``%WINDIR%\\System32\\spool\\drivers\\color``
   或系统 API 取）。取不到就退回 sRGB。

纯 Python + Qt，不依赖 lcms。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# 常见 ICC 魔数：任意偏移出现都视为可疑
_ICC_MAGIC = b"acsp"

# 常见色域描述（给信息面板显示用）
KNOWN_SIGNATURES = {
    "sRGB": "sRGB",
    "Adobe RGB": "Adobe RGB (1998)",
    "Display P3": "Display P3",
    "ProPhoto": "ProPhoto RGB",
    "rec.2020": "Rec.2020",
}


def extract_icc_bytes(arr_source) -> bytes | None:
    """从 Pillow 开的图里取 ICC 字节。传 ImageSource 或原始 bytes 都行。"""
    if isinstance(arr_source, (bytes, bytearray)):
        data = bytes(arr_source)
    else:
        data = bytes(arr_source)
    if not data:
        return None
    if _ICC_MAGIC not in data:
        return None
    return data


def describe_profile(icc: bytes | None) -> str:
    """粗略识别 ICC 描述名（用于信息面板）。

    ICC 的 profileDescriptionTag 在 tag table 里（要解析表结构），
    这里做的是**启发式匹配**：往原始字节里找常见的描述串。
    比精确解析便宜得多，且对 sRGB/AdobeRGB/P3 这些常见配置够用。
    """
    if not icc:
        return "无"
    low = bytes(icc).lower()
    # 顺序重要：先匹配更具体的，避免 "sRGB" 抢先命中 "sRGB IEC61966-2.1"
    for needle, label in (
        (b"display p3", "Display P3"),
        (b"adobe rgb", "Adobe RGB (1998)"),
        (b"prophoto", "ProPhoto RGB"),
        (b"rec.2020", "Rec.2020"),
        (b"aces", "ACES"),
        (b"srgb", "sRGB"),
    ):
        if needle in low:
            return label
    if len(icc) < 1024:
        # 很小的配置多为内置的"well-known"空间
        return "内置配置"
    return "已嵌入（未知型号）"


def image_color_space(icc: bytes | None):
    """ICC 字节 → QColorSpace；解析失败返回 None（调用方退回 sRGB）。"""
    if not icc:
        return None
    try:
        from PySide6.QtGui import QColorSpace
        cs = QColorSpace.fromIccProfile(icc)
        return cs if cs.isValid() else None
    except Exception:
        return None


def srgb_space():
    try:
        from PySide6.QtGui import QColorSpace
        return QColorSpace(QColorSpace.NamedColorSpace.SRgb)
    except Exception:
        return None


def _is_srgb(cs) -> bool:
    """判断 QColorSpace 是不是 sRGB。

    QColorSpace 没有 colorSpace() 方法（那是 QImage 的），
    只能看 description() 或反查 NamedColorSpace。
    """
    if cs is None or not cs.isValid():
        return False
    try:
        if cs.description().lower().startswith("srgb"):
            return True
    except Exception:
        pass
    try:
        from PySide6.QtGui import QColorSpace
        return cs == QColorSpace(QColorSpace.NamedColorSpace.SRgb)
    except Exception:
        return False


def find_monitor_profile() -> Path | None:
    """找一个可用的显示器 ICC 配置。

    优先级：设置里指定的 → 系统标准目录下的常见文件名 → 无。
    不调用 Windows API（要在打包环境里检索 EnumDisplayDevices 太脆），
    改按文件名匹配，覆盖绝大多数机器。
    """
    try:
        from ..config import settings
        custom = settings().get("icc_monitor_profile", "")
        if custom:
            p = Path(custom)
            if p.is_file():
                return p
    except Exception:
        pass

    candidates_dir = []
    if sys.platform == "win32":
        windir = os.environ.get("WINDIR") or r"C:\Windows"
        candidates_dir.append(Path(windir) / "System32" / "spool" / "drivers" / "color")
    elif sys.platform == "darwin":
        candidates_dir += [Path("/Library/ColorSync/Profiles"),
                           Path("/System/Library/ColorSync/Profiles")]
    else:
        candidates_dir += [Path("/usr/share/color/icc"),
                           Path.home() / ".local/share/color/icc",
                           Path("/usr/share/color/icc/colord")]

    for d in candidates_dir:
        if not d.is_dir():
            continue
        try:
            files = sorted(
                (p for p in d.iterdir()
                 if p.suffix.lower() in (".icc", ".icm")
                 and p.is_file() and _is_usable_profile(p)),
                key=lambda p: p.stat().st_size, reverse=True)
        except OSError:
            continue
        if files:
            return files[0]
    return None


def monitor_color_space():
    """目标（显示器）色彩空间。取不到就 sRGB —— 这也正是大多数人的实际情况。"""
    p = find_monitor_profile()
    if p is not None:
        try:
            raw = p.read_bytes()
            cs = image_color_space(raw)
            if cs is not None:
                return cs, p.stem
        except Exception:
            pass
    return srgb_space(), "sRGB"


# Windows 的 color 目录里常有一批"别名"ICC（如 RSWOP.icm、sRGB Color
# Space Profile.icm），它们不是完整配置文件，Qt 解析会打
# "qt.gui.icc: Invalid ICC illuminant" 并返回无效空间。
# 这里预先剔掉，避免每次启动都刷警告。
_BOGUS_PROFILE_STEMS = {
    "rswop", "srgb color space profile", "srgb_color_space_profile",
    "wscrgb", "default", "calibrateddisplay",
}


def _is_usable_profile(p: Path) -> bool:
    """是否是**显示器**配置。

    Windows 的 color 目录里混着打印机、扫描仪的 ICC。把打印机配置
    当成显示目标会让整幅图颜色发灰发绿 —— 实测误选了
    "Canon IJ Color Printer Profile 2015"。
    这里按文件名排除设备类配置，只留显示器/通用空间。
    """
    stem = p.stem.lower()
    if stem in _BOGUS_PROFILE_STEMS:
        return False
    # 打印机/扫描仪/传真等设备配置一律不要
    for bad in ("printer", "print", "scanner", "scanner", "fax", "ink",
                "canon ij", "epson", "hp ", "brother", "lexmark"):
        if bad in stem:
            return False
    try:
        if p.stat().st_size < 128:      # ICC 头都不够
            return False
        head = p.read_bytes()[:512]
        # ICC 头里 device class 在偏移 12（'mntr'/'prtr'/'scnr'）
        if len(head) >= 16:
            device_class = head[12:16]
            if device_class == b"prtr" or device_class == b"scnr":
                return False
        return b"acsp" in head          # 必须含 ICC 魔数
    except OSError:
        return False


def convert_qimage(qimg, source_icc: bytes | None,
                   target_space=None, enabled: bool = True):
    """把 QImage 从源色彩空间转到目标空间。

    返回 (image, info_text)。失败时原样返回并说明原因 ——
    色彩管理出错绝不能挡住看图。

    **注意 PySide6 的 convertToColorSpace() 是原地修改、返回 None**
    （C++ 签名返回 QImage，但绑定里改成了 void 语义）。直接拿返回值
    用会 AttributeError: 'NoneType'。所以要拷一份再转。
    """
    if not enabled:
        return qimg, "已关闭"
    try:
        if qimg is None or qimg.isNull():
            return qimg, "无图像"

        src = image_color_space(source_icc)
        if src is None:
            # 没 ICC：JPEG/PNG/WebP/TIFF 的实际约定就是 sRGB
            src = srgb_space()
            src_note = "sRGB（推定）"
        else:
            src_note = describe_profile(source_icc)

        target = target_space if target_space is not None else srgb_space()
        if target is None or not target.isValid():
            return qimg, f"源 {src_note}"

        # 源与目标一致就没必要转换（省一次逐像素运算）。
        # 注意：QColorSpace 没有 colorSpace() 方法（那是 QImage 的），
        # 判断"是否同一个空间"只能比 NamedColorSpace 枚举值或描述串。
        if source_icc is None and _is_srgb(target):
            return qimg, f"{src_note}"

        # 拷一份：convertToColorSpace 会改调用它的对象
        work = qimg.copy()
        work.setColorSpace(src)
        work.convertToColorSpace(target)      # 原地修改，无返回值
        if work.isNull():
            return qimg, f"源 {src_note}（转换失败）"
        try:
            tname = target.description() or "显示器"
        except Exception:
            tname = "显示器"
        return work, f"{src_note} → {tname}"
    except Exception as exc:                       # noqa: BLE001
        return qimg, f"色彩管理失败：{type(exc).__name__}"


def icc_from_meta_extra(extra: dict) -> bytes | None:
    """某些解码器会把 ICC 塞在 meta.extra 里（目前只用长度占位）。"""
    return None
