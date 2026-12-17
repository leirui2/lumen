# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置。

两种产物，用环境变量 LUMEN_BUILD_MODE 切换：

  portable  单文件可执行（onefile）—— 免安装，双击即用
             Windows: Lumen.exe    Linux: Lumen    macOS: Lumen.app
  onedir    目录形态 —— 给安装器用（Inno Setup / dmg / deb）
             Windows: Lumen/ 目录  macOS: Lumen.app

关键决策：
- **排除**不用的 Qt 模块：PySide6 全家桶 300MB+，只看图用不到 Multimedia /
  WebEngine / 3D 等，排除后体积砍一半以上。
- **保留** QtSvg（SVG 渲染要用）和 QtNetwork（Qt 内部依赖）。
- 收集 Pillow 的 codec 与 pydicom 的 data 文件，否则运行时报"不支持的格式"。
- **不启用 UPX**：对 Qt DLL 基本无效，还会被多数杀软误报。
"""

import os
import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve()
MODE = os.environ.get("LUMEN_BUILD_MODE", "onedir").strip().lower()

# 版本号优先级：环境变量 > lumen/_version.py > 兜底
VERSION = os.environ.get("LUMEN_VERSION") or ""
if not VERSION:
    try:
        _src = (ROOT / "lumen" / "_version.py").read_text(encoding="utf-8")
        _m = re.search(r"""VERSION\s*=\s*['"]([^'"]+)""", _src)
        VERSION = _m.group(1) if _m else "0.1.0"
    except Exception:
        VERSION = "0.1.0"

IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform == "win32"
IS_LINUX = sys.platform.startswith("linux")

# macOS 交叉架构：在 arm64 runner 上产出 x86_64 包。
# 空字符串表示"与运行环境一致"。
TARGET_ARCH = os.environ.get("LUMEN_TARGET_ARCH", "").strip() or None

# ---------------------------------------------------------------- 数据文件
datas = [(str(ROOT / "lumen" / "resources"), "lumen/resources")]
datas += collect_data_files("pydicom")     # 字典、调色板
datas += collect_data_files("PIL")         # 图像编解码插件清单

hiddenimports = ["pydicom.uid", "pydicom.pixels"]
# Pillow 解码器是动态导入的，必须显式收集
hiddenimports += [m for m in collect_submodules("PIL") if "tkinter" not in m.lower()]
hiddenimports += collect_submodules("pydicom")

# 解码器（核心依赖，必须全部入包）：
# - pylibjpeg 系列是运行时按插件动态加载的：pylibjpeg 本身、libjpeg
#   （JPEG Baseline/Lossless/JPEG-LS）与 openjpeg（JPEG2000）都带编译好的
#   .pyd/.so，必须连二进制与子模块一起收进来，否则装完 exe 的用户打开 J2K CT
#   仍然报"缺解码器"。
# - rawpy（相机 RAW 像素解码）与 pillow_heif（HEIC/HEIF）同样是主依赖，
#   缺失直接让打包失败，避免悄悄产出"不支持 RAW/HEIC"的残缺安装包。
def _collect_decoder(pkg):
    try:
        import importlib.util
        if importlib.util.find_spec(pkg) is None:
            return [], [], []
        d, b, h = collect_all(pkg)
        # 测试子模块不进包（还可能把 pytest 等测试依赖拖进来）
        h = [m for m in h if ".tests" not in m and not m.endswith(".tests")]
        if pkg == "rawpy":
            # rawpy.enhance 顶部 import cv2 → PyInstaller 会把整个 OpenCV
            # 打包进来（实测 +134MB）。Lumen 只用 imread/postprocess/extract_thumb。
            h = [m for m in h if m != "rawpy.enhance"]
        return list(d), list(b), list(h)
    except Exception as exc:                 # 可选依赖缺失不能挡住打包
        print(f"[lumen.spec] 跳过可选解码器 {pkg}: {exc}")
        return [], [], []

binaries = []
_REQUIRED_DECODERS = ("pylibjpeg", "libjpeg", "openjpeg", "rawpy", "pillow_heif")
import importlib.util as _ilu
_missing = [p for p in _REQUIRED_DECODERS if _ilu.find_spec(p) is None]
if _missing:
    raise SystemExit(
        "[lumen.spec] 缺少必需的解码器依赖: " + ", ".join(_missing)
        + "\n请先执行: python -m pip install -e .")
for _pkg in _REQUIRED_DECODERS:
    _d, _b, _h = _collect_decoder(_pkg)
    datas += _d
    binaries += _b
    hiddenimports += _h

# ---------------------------------------------------------------- 裁剪
excludes = [
    "tkinter", "unittest", "pydoc", "doctest", "test",
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick", "PySide6.QtWebChannel", "PySide6.QtWebSockets",
    "PySide6.Qt3DCore", "PySide6.Qt3DRender", "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic", "PySide6.Qt3DAnimation", "PySide6.Qt3DExtras",
    "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets",
    "PySide6.QtQuick", "PySide6.QtQuickControls2", "PySide6.QtQuickWidgets",
    "PySide6.QtQml", "PySide6.QtCharts", "PySide6.QtDataVisualization",
    "PySide6.QtBluetooth", "PySide6.QtNfc", "PySide6.QtPositioning",
    "PySide6.QtSerialPort", "PySide6.QtSerialBus", "PySide6.QtSensors",
    "PySide6.QtSql", "PySide6.QtTest", "PySide6.QtDesigner",
    "PySide6.QtHelp", "PySide6.QtUiTools", "PySide6.QtRemoteObjects",
    "PySide6.QtScxml", "PySide6.QtStateMachine", "PySide6.QtTextToSpeech",
    "PySide6.QtPdf", "PySide6.QtPdfWidgets",
    "matplotlib", "scipy", "pandas", "IPython", "jupyter", "pytest",
    # 本机 site-packages 里可能装着别的项目的大包：绝不能被可选依赖顺手拖进来
    "cv2", "torch", "torchvision", "onnxruntime", "tensorrt", "ultralytics",
]

# ---------------------------------------------------------------- 分析
a = Analysis(
    ["run.py"],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

icon_candidates = []
if IS_WIN:
    icon_candidates = [ROOT / "lumen/resources/lumen.ico"]
elif IS_MAC:
    icon_candidates = [ROOT / "lumen/resources/lumen.icns"]
else:
    icon_candidates = [ROOT / "lumen/resources/lumen.png"]
icon_file = next((p for p in icon_candidates if p.exists()), None)
if icon_file is None:
    fallback = ROOT / "lumen/resources/lumen.png"
    icon_file = fallback if fallback.exists() else None

exe_kwargs = dict(
    name="Lumen",
    debug=False,
    bootloader_ignore_signals=False,
    strip=not IS_WIN,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=TARGET_ARCH,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(icon_file) if icon_file else None,
)

if MODE == "portable":
    # 单文件：binaries/datas 全部塞进 exe
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        [],
        exclude_binaries=False,
        **exe_kwargs,
    )
    app = None
    coll = None
else:
    # 目录形态：exe 与资源分离，便于安装器打包
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        **exe_kwargs,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=not IS_WIN,
        upx=False,
        name="Lumen",
    )
    app = None
    if IS_MAC:
        app = BUNDLE(
            coll,
            name="Lumen.app",
            icon=str(icon_file) if icon_file else None,
            bundle_identifier="com.leirui2.lumen",
            version=VERSION,
            info_plist={
                "CFBundleName": "Lumen",
                "CFBundleDisplayName": "Lumen",
                "CFBundleShortVersionString": VERSION,
                "CFBundleVersion": VERSION,
                "NSHighResolutionCapable": True,
                "LSMinimumSystemVersion": "11.0",
                "NSHumanReadableCopyright": "MIT License",
                "CFBundleDocumentTypes": [
                    {
                        "CFBundleTypeName": "Image",
                        "CFBundleTypeRole": "Viewer",
                        "LSHandlerRank": "Alternate",
                        "LSItemContentTypes": [
                            "public.image", "public.jpeg", "public.png",
                            "public.tiff", "com.compuserve.gif",
                            "org.webmproject.webp",
                        ],
                    },
                ],
            },
        )
