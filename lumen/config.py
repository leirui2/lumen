from __future__ import annotations

import os
from pathlib import Path
from typing import Any


APP_DIR_NAME = "Lumen"


def config_dir() -> Path:
    """%APPDATA%\\Lumen"""
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    p = Path(base) / APP_DIR_NAME
    p.mkdir(parents=True, exist_ok=True)
    return p


def cache_dir() -> Path:
    """%LOCALAPPDATA%\\Lumen\\cache"""
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    p = Path(base) / APP_DIR_NAME / "cache"
    p.mkdir(parents=True, exist_ok=True)
    return p


def add_recent_folder(path: str, limit: int = 12) -> list[str]:
    """把文件夹记入近期列表（置顶、去重、只留仍存在的目录），并写盘。"""
    s = settings()
    raw = s.get("recent_folders", [])
    items = [str(x) for x in raw] if isinstance(raw, list) else []
    if not path:
        return items
    try:
        target = str(Path(path).resolve())
    except Exception:
        target = str(path)
    out = [target]
    for x in items:
        try:
            if str(Path(x).resolve()) == target:
                continue
        except Exception:
            pass
        if Path(x).is_dir():
            out.append(x)
    out = out[:limit]
    s.set("recent_folders", out)
    s.save()
    return out


def clear_recent_folders() -> None:
    s = settings()
    s.set("recent_folders", [])
    s.save()


def recent_folders() -> list[str]:
    """返回仍然存在的近期目录（最近打开的在前）。"""
    s = settings()
    raw = s.get("recent_folders", [])
    if not isinstance(raw, list):
        return []
    return [str(x) for x in raw if isinstance(x, str) and Path(x).is_dir()]


def log_path() -> Path:
    return config_dir() / "lumen.log"


class Settings:
    """极简设置容器。目前只有内存预算与更新相关项，尚未持久化到磁盘。"""

    def __init__(self) -> None:
        self.display_max_width: int = 2560   # 单次显示解码的目标宽度上限
        self.thumb_size: int = 48            # 列表缩略图边长(px)
        self.fit_on_open: bool = True
        self.checkerboard: bool = True
        self.show_hidden: bool = False
        self.check_update_on_start: bool = True   # 启动时静默检查更新
        self.skipped_version: str = ""            # 用户选择"跳过"的版本
        # 关闭窗口 = 直接退出程序。默认不要托盘：Lumen 要当"系统看图程序"
        # 用，用户按 X 就该关掉，而不是缩到通知区让人找不到进程。
        self.close_to_tray: bool = False
        # 托盘图标默认不显示（同上）。开启后关闭按钮才收进托盘。
        self.show_tray_icon: bool = False
        self.tray_hint_shown: bool = False        # 托盘提示只弹一次

        # ---- 大图保护 ----
        # 1:1 全分辨率显示的上限（像素总宽/高）。超过就拒绝全量解码，
        # 改用"按需分块"提示，避免一次吃掉几百 MB 内存。
        # 实测 10000×10000 的 16bit 图全量显示要 +361MB、1.25 秒。
        self.max_full_pixels: int = 60_000_000   # 6000 万像素（约 240MB 级）
        # 单边上限：部分显卡的纹理/驱动在超过 16384 时会直接失败
        self.max_side_pixels: int = 16384

        # ---- 近期打开的文件夹 ----
        # 「打开文件夹」与工具栏下拉共用。存绝对路径字符串，新的在前。
        self.recent_folders: list[str] = []

        # ---- 色彩管理 ----
        self.icc_enabled: bool = True
        self.icc_monitor_profile: str = ""        # 空=自动取系统显示器配置

        # ---- 伪彩（P1-2）----
        # gray / invert / hot / rainbow；只影响灰度图显示，不写入文件
        self.colormap: str = "gray"

        # ---- 多帧播放（P0-2）----
        # 播放帧率（1–60 fps），播放条上的数字框与它双向同步
        self.playback_fps: float = 10.0

        # ---- RAW 解码选项（P1-3）----
        # demosaic 算法：AHD（默认）/ DCB / VNG / PPG / LINEAR；非法值回退 AHD
        self.raw_demosaic: str = "AHD"
        # 强制半尺寸解码（half_size）：像素数 1/4，省约 4 倍内存/时间，画质减半
        self.raw_half_size: bool = False

        # ---- 更新加速 ----
        # GitHub Release 下载走哪些镜像前缀（逗号分隔）。
        # 空字符串 = 不用镜像，只直连；留空则用内置默认列表。
        self.update_mirrors: str = ""
        self.update_use_mirror: bool = True

        self._extra: dict[str, Any] = {}

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, self._extra.get(key, default))

    def set(self, key: str, value: Any) -> None:
        if hasattr(self, key):
            setattr(self, key, value)
        else:
            self._extra[key] = value

    # ---- 持久化（JSON，够用且零依赖）----
    def _path(self) -> Path:
        return config_dir() / "settings.json"

    def load(self) -> None:
        import json
        p = self._path()
        if not p.exists():
            return
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(data, dict):
            return
        for k, v in data.items():
            if hasattr(self, k) and not k.startswith("_"):
                try:
                    setattr(self, k, v)
                except Exception:
                    pass
            else:
                self._extra[k] = v

    def save(self) -> None:
        import json
        data = {k: v for k, v in vars(self).items() if not k.startswith("_")}
        data.update(self._extra)
        try:
            self._path().write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass


_settings: Settings | None = None


def settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
        _settings.load()
    return _settings
