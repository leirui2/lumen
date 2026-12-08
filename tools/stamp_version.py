#!/usr/bin/env python3
"""把构建版本号写进 lumen/_version.py（CI 打包前调用）。

背景（真实事故）：`build.yml` 原本只把版本号用在**产物文件名**上，
从未写进源码。于是 exe 内部 `_version.py` 永远是 0.1.0：
- 关于对话框始终显示 v0.1.0；
- 更新检查拿 "0.1.0" 去比，永远认为 0.1.0.16 是新的 ——
  装完新版还是 0.1.0，于是无限提示更新。

现在的做法：打包前用本脚本把版本落到源码里，随 PYZ 一起编进 exe。

版本号拆解规则（与 lumen/_version.py 的 version_string() 对齐）：
    0.1.0.16  →  VERSION="0.1.0",    BUILD_NUMBER=16
    0.2.0     →  VERSION="0.2.0",    BUILD_NUMBER=0
    1.2.3.4.5 →  VERSION="1.2.3.4",  BUILD_NUMBER=5

用法：
    python tools/stamp_version.py 0.1.0.16
    python tools/stamp_version.py --show          # 只打印当前值
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "lumen" / "_version.py"

TEMPLATE = '''"""版本号的唯一来源。

打包、CI、关于对话框都从这里读，避免多处硬编码漂移。

注意：CI 会在打包前用 tools/stamp_version.py 重写本文件的
VERSION / BUILD_NUMBER，所以**不要手改这两个值的语义**。
"""

VERSION = "{version}"
BUILD_NUMBER = {build}   # CI 注入的构建序号；0 表示本地/正式版


def version_string() -> str:
    if BUILD_NUMBER:
        return f"{{VERSION}}.{{BUILD_NUMBER}}"
    return VERSION


def display_version() -> str:
    """关于对话框显示用。"""
    return f"v{{version_string()}}"
'''


def split_version(text: str) -> tuple[str, int]:
    """把 "0.1.0.16" 拆成 ("0.1.0", 16)；非四段则 build 为 0。"""
    t = (text or "").strip().lstrip("vV")
    m = re.match(r"^(\d+(?:\.\d+)*)$", t)
    if not m:
        raise SystemExit(f"版本号不合法: {text!r}（应形如 0.1.0 或 0.1.0.16）")
    parts = m.group(1).split(".")

    if len(parts) >= 4:
        # 末段当构建号，其余仍是版本主体
        return ".".join(parts[:-1]), int(parts[-1])
    return ".".join(parts), 0


def current() -> tuple[str, int]:
    if not TARGET.exists():
        return "0.1.0", 0
    src = TARGET.read_text(encoding="utf-8")
    mv = re.search(r'^VERSION\s*=\s*["\']([^"\']+)', src, re.M)
    mb = re.search(r"^BUILD_NUMBER\s*=\s*(\d+)", src, re.M)
    return (mv.group(1) if mv else "0.1.0", int(mb.group(1)) if mb else 0)


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print(__doc__)
        return 0

    if argv[1] == "--show":
        v, b = current()
        full = f"{v}.{b}" if b else v
        print(f"VERSION={v}  BUILD_NUMBER={b}  =>  {full}")
        return 0

    raw = argv[1]
    version, build = split_version(raw)
    TARGET.write_text(
        TEMPLATE.format(version=version, build=build), encoding="utf-8")

    full = f"{version}.{build}" if build else version
    print(f"已写入 {TARGET.relative_to(ROOT)}")
    print(f"  VERSION      = {version}")
    print(f"  BUILD_NUMBER = {build}")
    print(f"  对外版本号   = {full}")

    if full != raw.lstrip("vV"):
        print(f"注意：输入 {raw} 与写入结果 {full} 不一致，请检查拆分规则",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
