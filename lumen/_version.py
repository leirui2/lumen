"""版本号的唯一来源。

打包、CI、关于对话框都从这里读，避免多处硬编码漂移。
"""

VERSION = "0.1.0"
BUILD_NUMBER = 0   # CI 会用 -D 覆盖成 run number，本地构建保持 0


def version_string() -> str:
    if BUILD_NUMBER:
        return f"{VERSION}.{BUILD_NUMBER}"
    return VERSION


def display_version() -> str:
    """关于对话框显示用。"""
    return f"v{version_string()}"
