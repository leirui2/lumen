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
