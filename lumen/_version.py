"""版本号的唯一来源。

打包、CI、关于对话框都从这里读，避免多处硬编码漂移。

注意：CI 会在打包前用 tools/stamp_version.py 重写本文件的
VERSION / BUILD_NUMBER，所以**不要手改这两个值的语义**。
"""

VERSION = "0.1.0"
BUILD_NUMBER = 0   # CI 注入的构建序号；0 表示本地/正式版


def version_string() -> str:
    if BUILD_NUMBER:
        return f"{VERSION}.{BUILD_NUMBER}"
    return VERSION


def display_version() -> str:
    """关于对话框显示用。"""
    return f"v{version_string()}"
