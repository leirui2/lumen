"""文件关联（设为默认看图程序）测试。

这个模块踩过两个很严重的坑，必须锁死：

1. **写 UserChoice → 系统连续弹窗 70 多次**，用户只能重启电脑。
   UserChoice 是 Windows 独占管理的键，程序写入必然被拒绝。
   → 有硬护栏：任何触碰 UserChoice 的调用直接抛异常。
2. **用 reg.exe 传带反斜杠的 key → 静默建出错误的键**
   （``\\shell\\opencommand`` 少了 ``\\c``），表现为
   ``ftype Lumen.Image`` 报 "not found"。
   → 改用 winreg API + 子路径拼进 key。
"""

from __future__ import annotations

import sys

import pytest

from lumen.core import assoc

pytestmark = pytest.mark.skipif(sys.platform != "win32",
                                reason="文件关联是 Windows 专属")


# ---------------------------------------------------------------- 护栏 ----
def test_userchoice_write_is_blocked():
    """任何写 UserChoice 的调用都必须被拒——这是弹窗雪崩的根因。"""
    with pytest.raises(RuntimeError, match="UserChoice"):
        assoc._reg("add",
                   r"HKCU\Software\Microsoft\Windows\CurrentVersion"
                   r"\Explorer\FileExts\.jpg\UserChoice",
                   "/v", "Hash", "/t", "REG_SZ", "/d", "x", "/f")


def test_userchoice_guard_blocks_all_spellings():
    for spelling in ("userchoice", "UserChoice", "USERCHOICE"):
        with pytest.raises(RuntimeError):
            assoc._reg("add", f"HKCU\\X\\{spelling}", "/ve", "/d", "1", "/f")


def test_no_userchoice_in_source():
    """源码里不允许再出现 UserChoice 写入（注释里的说明不算）。"""
    src = (assoc.__file__ and open(assoc.__file__, encoding="utf-8").read())
    for line in src.splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or not stripped:
            continue
        # 只看真正在调用 _reg 的地方
        if "_reg(" in stripped and "userchoice" in stripped.lower():
            pytest.fail(f"发现 UserChoice 写入: {stripped}")


# ---------------------------------------------------------------- 扩展名清单 ----
def test_extension_lists_are_sane():
    assert ".jpg" in assoc.IMAGE_EXTS
    assert ".png" in assoc.IMAGE_EXTS
    assert ".dcm" in assoc.DICOM_EXTS
    assert ".cr2" in assoc.RAW_EXTS
    # 不能有重复（重复会导致重复写注册表）
    all_exts = assoc.IMAGE_EXTS + assoc.DICOM_EXTS + assoc.RAW_EXTS
    assert len(all_exts) == len(set(all_exts)), "扩展名有重复"
    # 全部小写带点
    for e in all_exts:
        assert e.startswith(".") and e == e.lower(), e


def test_progids_are_distinct():
    assert len({assoc.PROG_IMAGE, assoc.PROG_DICOM, assoc.PROG_RAW}) == 3


# ---------------------------------------------------------------- 注册 ----
def test_register_requires_frozen():
    """源码运行不应注册（会指向 python.exe，把用户的图片关联搞坏）。"""
    src = assoc.is_installed()
    if not src:
        ok, errors = assoc.register()
        assert ok == 0
        assert errors and "源码" in errors[0]


def test_register_and_unregister_roundtrip(tmp_path, monkeypatch):
    """用真实的注册表做一次往返（HKCU，安全可回滚）。"""
    import winreg

    # 假装是打包版，指向一个存在的 exe
    fake_exe = tmp_path / "Lumen.exe"
    fake_exe.write_bytes(b"MZ")
    monkeypatch.setattr(assoc, "is_installed", lambda: True)
    monkeypatch.setattr(assoc, "_executable", lambda: fake_exe)

    try:
        ok, errors = assoc.register([".jpg", ".png"])
        assert ok == 2, errors
        assert not errors, errors

        # 扩展名 → Lumen.Image
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                           r"Software\Classes\.jpg") as k:
            assert winreg.QueryValueEx(k, "")[0] == assoc.PROG_IMAGE

        # ProgID 的 open\command 必须**真的**建出来
        # （曾经因为 reg.exe 吃掉反斜杠而静默变成 opencommand）
        with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Classes\Lumen.Image\shell\open\command") as k:
            cmd = winreg.QueryValueEx(k, "")[0]
        assert str(fake_exe) in cmd, cmd
        assert "%1" in cmd, cmd

        # UserChoice 绝不能被我们动过
        try:
            with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion"
                    r"\Explorer\FileExts\.jpg\UserChoice") as k:
                before = winreg.QueryValueEx(k, "ProgId")[0]
        except OSError:
            before = None
        assoc.register([".jpg"])
        try:
            with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion"
                    r"\Explorer\FileExts\.jpg\UserChoice") as k:
                after = winreg.QueryValueEx(k, "ProgId")[0]
        except OSError:
            after = None
        assert before == after, "UserChoice 被改动了"

        # 撤销
        assoc.unregister()
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                               r"Software\Classes\Lumen.Image") as k:
                pytest.fail("Lumen.Image 没被删除")
        except OSError:
            pass
    finally:
        # 兜底清理，别在用户机器上留垃圾
        try:
            assoc.unregister()
        except Exception:
            pass


def test_current_associations_returns_dict():
    cur = assoc.current_associations()
    assert isinstance(cur, dict)
    if "错误" not in cur:
        assert ".jpg" in cur


# ---------------------------------------------------------------- 打开设置页
#
# 事故：Inno Setup 的 [Run] 里写了 `Filename: "ms-settings:defaultapps"`，
# 装完弹「Unable to execute file / CreateProcess failed; code 2」。
# 根因是 CreateProcess 只认文件路径，不认协议 URI。
# 下面两条把这个教训锁死。


def test_no_bare_ms_settings_exec():
    """源码里不许用 subprocess 直接跑 ms-settings:。

    CreateProcess 不认协议 URI → code 2「系统找不到指定的文件」。
    必须经 os.startfile 或 explorer.exe 走 ShellExecute。
    """
    import re
    src = (assoc.__file__)
    text = open(src, encoding="utf-8").read()
    # 允许出现在字符串/注释里，禁止出现在 Popen/run 的列表首项
    bad = re.findall(
        r"(?:Popen|run|call|check_output)\s*\(\s*\[?\s*[\"']ms-settings:",
        text)
    assert not bad, f"不要用 CreateProcess 跑协议 URI: {bad}"


def test_open_default_apps_falls_back_to_explorer(monkeypatch):
    """os.startfile 失败时要用 explorer.exe 兜底，且 explorer 一定走 ShellExecute。"""
    calls = []

    def boom(_):
        raise OSError("no association")

    monkeypatch.setattr(assoc.os, "startfile", boom, raising=False)
    monkeypatch.setattr(
        assoc.subprocess, "Popen",
        lambda args, *a, **k: calls.append(list(args)) or None)

    assoc.open_default_apps()
    assert calls, "startfile 失败后没有兜底"
    assert calls[0][0].lower().endswith("explorer.exe")
    assert calls[0][1] == "ms-settings:defaultapps"


def test_installer_run_entry_uses_shellexec():
    """安装脚本的 [Run] 若跑协议 URI，必须带 ``shellexec`` 标志。

    Inno Setup 的 [Run] 默认走 **CreateProcess**，只认文件路径；
    协议 URI（ms-settings:）必须由 ShellExecute 解析，否则
    "CreateProcess failed; code 2 / 系统找不到指定的文件"。

    也禁止用 ``{sys}\\explorer.exe`` 兜底 —— explorer.exe 不在
    system32 里（实测 C:\\Windows\\system32\\explorer.exe 不存在），
    会变成同一个报错，只是文件名换了。
    """
    from pathlib import Path
    iss = Path(assoc.__file__).resolve().parents[2] / "packaging" / "windows" / "installer.iss"
    if not iss.exists():
        pytest.skip("没有安装脚本")
    text = iss.read_text(encoding="utf-8")
    for line in text.splitlines():
        s = line.strip()
        if not s.startswith("Filename:"):
            continue
        body = s.split(";")[0]           # 去掉行尾注释
        filename = body.split("Filename:", 1)[1].strip()
        # 1) 协议 URI 必须配 shellexec（Flags 在后面的字段里，查整行）
        if "ms-settings:" in filename:
            assert "shellexec" in s.lower(), (
                f"[Run] 跑协议 URI 却没带 shellexec（CreateProcess 会 code 2）: {s}")
        # 2) 不许用 {sys}\explorer.exe（那个路径不存在）
        assert "{sys}\\explorer.exe" not in body.lower().replace("/", "\\"), (
            f"[Run] 用了 {{sys}}\\explorer.exe，但 explorer.exe 不在 system32: {s}")
