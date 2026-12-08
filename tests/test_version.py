"""版本号一致性回归测试。

事故背景：`build.yml` 原先把版本号只用在**产物文件名**上，从未写进源码。
于是 exe 内部 `_version.py` 永远是 0.1.0：
- 关于对话框一直显示 v0.1.0；
- 更新检查拿 "0.1.0" 去比，永远认为 0.1.0.16 更新 ——
  装完新版还是 0.1.0，陷入**无限提示更新**。

而且 `lumen/__init__.py` 当时 `__version__ = VERSION`，把 CI 注入的
BUILD_NUMBER 丢掉了 —— 即使注入了版本也白搭。这两点都必须锁住。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STAMP = ROOT / "tools" / "stamp_version.py"
VERSION_FILE = ROOT / "lumen" / "_version.py"


def _run(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(STAMP)] + args, cwd=ROOT,
                          capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


# ---------------------------------------------------------------- 拆分规则 ----
@pytest.mark.parametrize("raw,version,build", [
    ("0.1.0.16", "0.1.0", 16),
    ("0.1.0.1", "0.1.0", 1),
    ("0.2.0", "0.2.0", 0),
    ("v0.1.0.16", "0.1.0", 16),
    ("1.2.3.4", "1.2.3", 4),
    ("1.2.3.4.5", "1.2.3.4", 5),
])
def test_split_version(raw, version, build):
    sys.path.insert(0, str(ROOT / "tools"))
    from stamp_version import split_version
    assert split_version(raw) == (version, build)


@pytest.mark.parametrize("bad", ["", "abc", "v", "0.1.x", "1..2"])
def test_split_version_rejects_bad(bad):
    sys.path.insert(0, str(ROOT / "tools"))
    from stamp_version import split_version
    with pytest.raises(SystemExit):
        split_version(bad)


# ---------------------------------------------------------------- 注入效果 ----
def test_stamp_writes_and_roundtrips(tmp_path):
    """注入后，运行时 __version__ 必须是完整版本号（含构建序号）。"""
    backup = VERSION_FILE.read_text(encoding="utf-8")
    try:
        r = _run(["9.9.9.42"])
        assert r.returncode == 0, r.stderr
        assert "9.9.9" in r.stdout and "42" in r.stdout

        # 新进程里读，避免 import 缓存
        code = (
            "import sys; sys.path.insert(0, %r);"
            "import lumen;"
            "print(lumen.__version__);"
            "print(lumen.APP_VERSION_DISPLAY)" % str(ROOT)
        )
        out = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                             capture_output=True, text=True,
                             encoding="utf-8").stdout.strip().splitlines()
        assert out[0] == "9.9.9.42", f"__version__ 丢了构建号: {out[0]!r}"
        assert out[1] == "v9.9.9.42"
    finally:
        VERSION_FILE.write_text(backup, encoding="utf-8")


def test_show_mode_does_not_modify():
    before = VERSION_FILE.read_text(encoding="utf-8")
    r = _run(["--show"])
    assert r.returncode == 0
    assert "VERSION=" in r.stdout
    assert VERSION_FILE.read_text(encoding="utf-8") == before


# ---------------------------------------------------------------- 关键断言 ----
def test_version_includes_build_number():
    """__version__ 必须来自 version_string()，不能只取 VERSION。

    这是无限更新提示的直接原因：__version__ 丢了 BUILD_NUMBER。
    """
    import lumen
    from lumen import _version

    assert lumen.__version__ == _version.version_string(), (
        "__version__ 与 version_string() 不一致 —— "
        "构建号会在更新检查里丢失")
    assert lumen.APP_VERSION == lumen.__version__


def test_updater_uses_full_version(app_path_free=True):
    """更新检查必须能识别"自己就是最新版"。"""
    from lumen import __version__
    from lumen.core import updater

    # 拿自己比，任何实现都不该认为"有更新"
    assert not updater.is_newer(__version__, __version__)
    # 更高版本要被识别
    assert updater.is_newer("999.0.0", __version__)


def test_no_infinite_update_loop():
    """注入 N 之后，拿 N 与 release tag 比必须判定为"已是最新"。"""
    backup = VERSION_FILE.read_text(encoding="utf-8")
    try:
        _run(["0.1.0.16"])
        code = (
            "import sys; sys.path.insert(0, %r);"
            "import lumen;"
            "from lumen.core import updater;"
            "print(updater.is_newer('0.1.0.16', lumen.__version__))" % str(ROOT)
        )
        out = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                             capture_output=True, text=True,
                             encoding="utf-8").stdout.strip()
        assert out == "False", (
            f"装完 0.1.0.16 后仍认为有新版本 -> 会无限提示（输出 {out!r}）")
    finally:
        VERSION_FILE.write_text(backup, encoding="utf-8")
