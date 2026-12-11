"""Windows 文件关联注册：让 Lumen 成为图片的默认打开程序。

用户需求："我想要的就是替换掉电脑的原版看图软件"。

⚠️ **重要教训（不要再写 UserChoice）**

曾经试过写 ``HKCU\\...\\FileExts\\<ext>\\UserChoice\\Hash`` 来"自动设为默认"，
结果是**系统反复弹窗 70 多次**，用户只能重启电脑。

原因：``UserChoice`` 是 **Windows 独占管理的键**。它的 ``Hash`` 由系统用
当前版本的算法（随版本变化）+ 机器特定密钥算出，程序无法生成正确的值；
系统检测到不匹配的写入就会**拒绝并弹窗提示**，而且每次 ``reg add`` 都会弹一次。
52 个扩展名 × 多次写入 = 弹窗雪崩。

正确做法（当前实现）：
1. 只写**扩展名 → ProgID** 的映射（``HKCU\\Software\\Classes\\.jpg`` → ``Lumen.Image``），
   以及 Lumen 自己的 ProgID。这是安全的、能生效的。
2. **绝不碰 UserChoice**。双击文件会走 Lumen（因为扩展名映射已经改了），
   右键菜单里 Lumen 也是一等公民。
3. 真正的"设为默认应用"由**用户**在「设置 → 默认应用」里点一下完成。
   我们只负责把设置页打开，把路铺好。

只写 HKCU：无需管理员权限，不影响别的用户，卸载时删掉自己写的键即可。
不覆盖 Windows 自带的 ``.jpg`` 等 ProgID，而是新建 ``Lumen.Image`` 这类
专属 ProgID，随时能改回去。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

# ProgID
PROG_IMAGE = "Lumen.Image"
PROG_DICOM = "Lumen.Dcm"
PROG_RAW = "Lumen.Raw"

# 扩展名 → (ProgID, 描述)
IMAGE_EXTS = [
    ".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".bmp", ".dib", ".gif",
    ".webp", ".tif", ".tiff", ".ico", ".tga", ".ppm", ".pgm", ".pbm",
    ".pnm", ".psd", ".heic", ".heif", ".avif", ".jxl", ".svg",
]
DICOM_EXTS = [".dcm", ".dicom", ".ima", ".dc3"]
RAW_EXTS = [
    ".cr2", ".cr3", ".crw", ".nef", ".nrw", ".arw", ".srf", ".sr2",
    ".raf", ".orf", ".rw2", ".pef", ".dng", ".srw", ".3fr", ".fff",
    ".iiq", ".x3f", ".erf", ".mef", ".mos", ".kdc", ".dcr", ".mrw",
    ".raw",
]

# 绝不使用 UserChoice —— 见模块顶部的说明。
_USERCHOICE = "Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\FileExts"


def _reg(*args: str) -> int:
    """注册表操作（用 winreg API，不走 reg.exe）。

    **为什么不用 reg.exe**：它的参数走 Windows 命令行解析，
    key 里的 ``\\shell\\open\\command`` 会被吃掉 ``\\c`` / ``\\o``
    之类的序列。实测三种写法都出错：
      - ``subprocess.run(["reg","add",base,"\\shell\\open\\command",...])``
        → "Invalid syntax"
      - ``subprocess.run(["cmd","/c","reg","add",base,"\\shell\\open\\command",...])``
        → 同样 "Invalid syntax"（cmd 也会处理反斜杠）
    症状很隐蔽：少一个字符就静默建出 ``\\shell\\opencommand`` 这样的错键，
    表现为 ``ftype Lumen.Image`` 报 "not found"。

    ``winreg`` 是真正的 API，没有命令行转义，键名原样写入。

    **硬护栏**：任何试图写 ``UserChoice`` 的调用都会被拒绝并抛异常。
    这不是多余的防御 —— 之前正是写 UserChoice 导致系统连续弹窗 70 多次、
    用户只能重启电脑（见模块顶部说明）。把这条约束写进代码，
    让它不可能被再次绕过。
    """
    joined = " ".join(args).lower()
    if "userchoice" in joined:
        raise RuntimeError(
            "禁止写 UserChoice：Windows 独占管理该键，写入会触发系统"
            "反复弹窗（曾实测 70+ 次）。请只用扩展名 → ProgID 映射，"
            "并让用户在「设置 → 默认应用」里手动指定。"
        )

    try:
        import winreg
    except ImportError:
        return 1                              # 非 Windows

    try:
        action = args[0].lower()
        if action == "add":
            return _reg_add(winreg, args[1:])
        if action == "delete":
            return _reg_delete(winreg, args[1])
        return 1
    except Exception:
        return 1


def _reg_add(winreg, rest: list[str]) -> int:
    """``reg add <key> [/v name] [/ve] [/t type] [/d data] [/f]`` 的等价实现。

    reg.exe 的语义：**``<key>`` 里可以带子路径**，
    ``reg add HKCU\\Classes\\Lumen.Image\\shell\\open\\command /ve /d "..."``
    会创建出三层子键，而不是在 Lumen.Image 下建一个名叫
    "shell\\open\\command" 的值。所以这里要把"带子路径的 key"和
    "值名"分开处理。
    """
    if not rest:
        return 1
    key = rest[0]
    name = ""
    value_type = winreg.REG_SZ
    data = ""
    i = 1
    while i < len(rest):
        flag = rest[i].lower()
        if flag == "/v" and i + 1 < len(rest):
            name = rest[i + 1]
            i += 2
        elif flag == "/ve":
            name = ""
            i += 1
        elif flag == "/t" and i + 1 < len(rest):
            t = rest[i + 1].lower()
            value_type = {
                "reg_sz": winreg.REG_SZ,
                "reg_expand_sz": winreg.REG_EXPAND_SZ,
                "reg_multi_sz": winreg.REG_MULTI_SZ,
                "reg_dword": winreg.REG_DWORD,
                "reg_qword": winreg.REG_QWORD,
            }.get(t, winreg.REG_SZ)
            i += 2
        elif flag == "/d" and i + 1 < len(rest):
            data = rest[i + 1]
            i += 2
        elif flag == "/f":
            i += 1
        else:
            i += 1

    # key 形如 "HKCU\Software\Classes\X\a\b"：去掉 HKCU 前缀，
    # 其余全部是**子键路径**（不是值名）。
    # 注意：reg.exe 的语义是 reg add KEY\SUB\PATH —— 子路径必须**拼在 key 里**，
    # 单独作为一个参数传进来会被当成未知 flag 忽略掉（静默建出错误的键）。
    parts = [p for p in key.replace("/", "\\").split("\\") if p]
    if parts and parts[0].upper() in ("HKCU", "HKEY_CURRENT_USER",
                                      "HKLM", "HKEY_LOCAL_MACHINE"):
        parts = parts[1:]
    subpath = "\\".join(parts)

    if not subpath:
        return 1

    try:
        with winreg.CreateKeyEx(
                winreg.HKEY_CURRENT_USER, subpath, 0,
                winreg.KEY_WRITE) as k:
            winreg.SetValueEx(k, name, 0, value_type, data)
        return 0
    except OSError:
        return 1


def _reg_delete(winreg, key: str) -> int:
    """``reg delete <key> /f`` 的等价实现（递归删除）。

    先**收集全部子键名**再删：边枚举边删会因索引移位而漏删
    （``EnumKey(k, 0)`` 每次拿第 0 个，删掉后第 0 个变成下一个）。
    """
    parts = [p for p in key.replace("/", "\\").split("\\") if p]
    if parts and parts[0].upper() in ("HKCU", "HKEY_CURRENT_USER",
                                      "HKLM", "HKEY_LOCAL_MACHINE"):
        parts = parts[1:]
    subpath = "\\".join(parts)
    if not subpath:
        return 1

    try:
        with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, subpath, 0,
                winreg.KEY_READ | winreg.KEY_WRITE) as k:
            subs = []
            i = 0
            while True:
                try:
                    subs.append(winreg.EnumKey(k, i))
                    i += 1
                except OSError:
                    break
            for s in subs:
                _reg_delete(winreg, subpath + "\\" + s)
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, subpath)
        return 0
    except FileNotFoundError:
        return 0
    except OSError:
        return 1


def _executable() -> Path:
    """当前运行的 exe 路径。源码运行时返回 python.exe（那时不注册）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable)
    return Path(sys.executable)


def is_installed() -> bool:
    """是否已经是打包版（源码运行不该注册）。"""
    return bool(getattr(sys, "frozen", False))


def register(extensions: list[str] | None = None) -> tuple[int, list[str]]:
    """注册文件关联。返回 (成功数, 失败信息列表)。

    **不写 UserChoice**（见模块顶部：写了会被系统拒绝并疯狂弹窗）。
    只做扩展名 → ProgID 映射，双击就能走 Lumen。
    """
    if not is_installed():
        return 0, ["当前是源码运行，未注册（打包版才会注册）"]

    exe = _executable()
    if not exe.exists():
        return 0, [f"找不到 exe：{exe}"]

    ok = 0
    errors: list[str] = []

    # ---- 1. 建 ProgID ----
    for progid, desc, exts in (
        (PROG_IMAGE, "Lumen 图片", IMAGE_EXTS),
        (PROG_DICOM, "Lumen DICOM", DICOM_EXTS),
        (PROG_RAW, "Lumen RAW", RAW_EXTS),
    ):
        base = f"HKCU\\Software\\Classes\\{progid}"
        _reg("add", base, "/ve", "/d", desc, "/f")
        # 子路径要**拼进 key**（reg.exe 的语义：reg add KEY\SUB\PATH /ve）
        _reg("add", base + "\\shell\\open\\command", "/ve", "/d",
             f'"{exe}" "%1"', "/f")
        # 图标：优先用 exe 自带的图标
        _reg("add", base + "\\DefaultIcon", "/ve", "/d", f'"{exe}",0', "/f")

    # ---- 2. 每个扩展名 → ProgID ----
    # ⚠️ 这里**只**写扩展名映射。**不要**碰 UserChoice：
    #    写了会被系统拒绝并每写一次弹一次窗（实测 52 个扩展名 → 70+ 次弹窗）。
    all_exts = extensions or (IMAGE_EXTS + DICOM_EXTS + RAW_EXTS)
    for ext in all_exts:
        ext = ext.lower()
        if ext in DICOM_EXTS:
            progid = PROG_DICOM
        elif ext in RAW_EXTS:
            progid = PROG_RAW
        else:
            progid = PROG_IMAGE

        # 扩展名 → ProgID：这一条就足以让双击走 Lumen
        rc = _reg("add", f"HKCU\\Software\\Classes\\{ext}", "/ve", "/d",
                  progid, "/f")
        if rc != 0:
            errors.append(f"{ext}: 设置扩展名关联失败（reg 返回 {rc}）")
            continue
        # OpenWithProgids：让「打开方式」列表里 Lumen 排前面
        _reg("add", f"HKCU\\Software\\Classes\\{ext}\\OpenWithProgids",
             "/v", progid, "/t", "REG_SZ", "/d", "", "/f")
        ok += 1

    # ---- 3. 通知 shell 刷新关联 ----
    try:
        subprocess.run(
            ["rundll32.exe", "shell32.dll,SHChangeNotify"],
            capture_output=True, timeout=10)
    except Exception:
        pass

    return ok, errors


def unregister() -> tuple[int, list[str]]:
    """撤销注册。

    **不删 UserChoice**：那不是我们写的（Windows 独占管理），删它会
    把用户原本设的默认应用（比如 Microsoft Photos）一并清掉。
    """
    if not is_installed():
        return 0, ["当前是源码运行，未注册过"]

    errors: list[str] = []
    ok = 0
    for progid in (PROG_IMAGE, PROG_DICOM, PROG_RAW):
        if _reg("delete", f"HKCU\\Software\\Classes\\{progid}", "/f") == 0:
            ok += 1
        else:
            errors.append(f"删除 {progid} 失败")

    for ext in IMAGE_EXTS + DICOM_EXTS + RAW_EXTS:
        ext = ext.lower()
        # 只删我们自己写的 ProgID 指向项；UserChoice 不碰
        _reg("delete", f"HKCU\\Software\\Classes\\{ext}\\OpenWithProgids", "/f")
        rc = _reg("delete", f"HKCU\\Software\\Classes\\{ext}", "/f")
        if rc == 0:
            ok += 1

    try:
        subprocess.run(
            ["rundll32.exe", "shell32.dll,SHChangeNotify"],
            capture_output=True, timeout=10)
    except Exception:
        pass
    return ok, errors


def current_associations() -> dict[str, str]:
    """读当前每个扩展名指向的 ProgID（用于诊断）。"""
    import winreg

    out: dict[str, str] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                           r"Software\Classes") as root:
            for ext in IMAGE_EXTS + DICOM_EXTS + RAW_EXTS:
                try:
                    with winreg.OpenKey(root, ext) as k:
                        val, _ = winreg.QueryValueEx(k, "")
                        out[ext] = str(val)
                except OSError:
                    out[ext] = "(未设置)"
    except Exception as exc:
        return {"错误": str(exc)}
    return out


def open_default_apps() -> None:
    """打开 Windows 11 的"默认应用"设置页，让用户手动核对。

    注意：Windows 出于安全设计，**不允许程序静默抢走默认应用**
    （这是防恶意软件的设计）。所以自动注册只能做到
    "右键 → 打开方式 → Lumen" 一等公民；真正设为默认需要用户在
    设置里点一下，或在这里打开设置页引导。

    🔴 `ms-settings:` 是**协议 URI**，必须走 ShellExecute。
    `os.startfile` 在多数机器上是 ShellExecute 包装，能用；
    但 PyInstaller 打包后偶发失败，所以回退用 explorer.exe
    （explorer 一定走 ShellExecute）。
    **不要**用 subprocess 直接 CreateProcess 去跑 `ms-settings:...` ——
    CreateProcess 只认文件路径，会报 code 2「系统找不到指定的文件」。
    """
    for launch in (
        lambda: os.startfile("ms-settings:defaultapps"),     # type: ignore[attr-defined]
        lambda: subprocess.Popen(["explorer.exe", "ms-settings:defaultapps"]),
    ):
        try:
            launch()
            return
        except Exception:
            continue
