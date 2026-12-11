"""命令行子命令的回归测试。

🔴 真实事故：`--version` 的处理放在 ``QApplication`` 创建**之后**。
打包成 windowed exe（无控制台）时 ``print`` 无处输出，进程直接进入
GUI 事件循环**永远不退出** —— 自动化脚本调 ``Lumen.exe --version``
会挂死（实测 120 秒超时）。

所以规则是：**所有"报告信息然后退出"的子命令都必须在创建
QApplication 之前处理。** 这里用测试锁住它。
"""

from __future__ import annotations

import inspect
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------- 代码结构 ----
def test_version_branch_precedes_qapplication():
    """源码层面：--version 的判断行号必须小于 QApplication 的行号。"""
    src = (ROOT / "lumen" / "app.py").read_text(encoding="utf-8")
    lines = src.splitlines()

    ver_line = None
    qapp_line = None
    for i, line in enumerate(lines, 1):
        if ver_line is None and '"--version" in argv' in line:
            ver_line = i
        if qapp_line is None and "app = QApplication(argv)" in line:
            qapp_line = i

    assert ver_line is not None, "找不到 --version 分支"
    assert qapp_line is not None, "找不到 QApplication 创建"
    assert ver_line < qapp_line, (
        f"--version 在第 {ver_line} 行，QApplication 在第 {qapp_line} 行 —— "
        "顺序反了，windowed 模式下会挂死")


def test_assoc_branch_precedes_qapplication():
    src = (ROOT / "lumen" / "app.py").read_text(encoding="utf-8")
    lines = src.splitlines()
    assoc_line = None
    qapp_line = None
    for i, line in enumerate(lines, 1):
        if assoc_line is None and '"--register-associations" in argv' in line:
            assoc_line = i
        if qapp_line is None and "app = QApplication(argv)" in line:
            qapp_line = i
    assert assoc_line is not None and qapp_line is not None
    assert assoc_line < qapp_line


def test_all_cli_branches_are_before_qapp():
    """所有"退出型"子命令都必须在 QApplication 之前。"""
    src = (ROOT / "lumen" / "app.py").read_text(encoding="utf-8")
    head = src.split("app = QApplication(argv)")[0]
    for flag in ("--version", "--register-associations",
                 "--unregister-associations"):
        assert flag in head, f"{flag} 不在 QApplication 之前处理"


# ---------------------------------------------------------------- 行为 ----
def test_version_exits_quickly_from_source():
    """源码运行 --version 必须快速退出（不能进 GUI 事件循环）。"""
    import time
    t0 = time.perf_counter()
    r = subprocess.run(
        [sys.executable, str(ROOT / "run.py"), "--version"],
        capture_output=True, text=True, timeout=30, cwd=str(ROOT))
    dt = (time.perf_counter() - t0) * 1000
    assert r.returncode == 0, f"退出码 {r.returncode}: {r.stderr[:300]}"
    assert dt < 15000, f"耗时 {dt:.0f}ms，太慢（可能进了事件循环）"
    assert "version=" in r.stdout, r.stdout[:200]


def test_version_writes_file():
    """--version 必须写 version.txt（windowed 模式下 stdout 不可见）。"""
    import os
    r = subprocess.run(
        [sys.executable, str(ROOT / "run.py"), "--version"],
        capture_output=True, text=True, timeout=30, cwd=str(ROOT))
    assert r.returncode == 0
    p = Path(os.environ["APPDATA"]) / "Lumen" / "version.txt"
    assert p.exists(), "version.txt 没写"
    text = p.read_text(encoding="utf-8")
    assert "version=" in text and "platform=" in text


def test_short_version_flag():
    r = subprocess.run(
        [sys.executable, str(ROOT / "run.py"), "-V"],
        capture_output=True, text=True, timeout=30, cwd=str(ROOT))
    assert r.returncode == 0
    assert "version=" in r.stdout


def test_no_gui_for_version():
    """--version 不应创建 QApplication（否则会挂住）。"""
    code = (
        "import sys\n"
        f"sys.path.insert(0, {str(ROOT)!r})\n"
        "from PySide6.QtWidgets import QApplication\n"
        "created = []\n"
        "_orig = QApplication.__init__\n"
        "def spy(self, *a, **k):\n"
        "    created.append(1)\n"
        "    _orig(self, *a, **k)\n"
        "QApplication.__init__ = spy\n"
        "from lumen.app import main\n"
        "rc = main(['lumen', '--version'])\n"
        "print('RC', rc, 'QAppCreated', len(created))\n"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True,
                       text=True, timeout=30, cwd=str(ROOT))
    assert r.returncode == 0, r.stderr[:400]
    assert "RC 0 QAppCreated 0" in r.stdout, (
        f"--version 不该创建 QApplication: {r.stdout}")
