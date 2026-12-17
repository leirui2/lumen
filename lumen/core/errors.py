"""解码器可预期的失败类型 —— UI 据此给出人话提示，而不是抛栈。"""

from __future__ import annotations

import errno

# Windows 错误码（只在错误码里出现，避免依赖 pywin32 / ctypes）
_WIN_DISK_FULL = (39, 112)          # ERROR_HANDLE_DISK_FULL / ERROR_DISK_FULL
_WIN_IN_USE = (32, 33)              # ERROR_SHARING_VIOLATION / ERROR_LOCK_VIOLATION
_WIN_ACCESS = (5,)                  # ERROR_ACCESS_DENIED


class LumenError(Exception):
    """所有可预期错误的基类。"""


class DecoderUnavailable(LumenError):
    """缺依赖/缺描述文件，但文件本身可识别。message 要能直接展示给用户。"""


class UnsupportedFormat(LumenError):
    """认得出格式，但这一版不打算支持。"""


def is_disk_full(exc: BaseException) -> bool:
    """判断是不是"磁盘写满"类错误（跨平台，含 Windows 的 112/39）。"""
    if not isinstance(exc, OSError):
        return False
    if getattr(exc, "errno", None) == errno.ENOSPC:
        return True
    if getattr(exc, "winerror", None) in _WIN_DISK_FULL:
        return True
    text = str(exc).lower()
    return ("no space left" in text or "not enough space" in text
            or "disk full" in text or "磁盘空间不足" in text)


def is_file_in_use(exc: BaseException) -> bool:
    """文件被其他程序占用（Windows 共享冲突）—— 换目录解决不了，要关占用者。"""
    if not isinstance(exc, OSError):
        return False
    if getattr(exc, "winerror", None) in _WIN_IN_USE:
        return True
    text = str(exc).lower()
    return ("being used by another process" in text
            or "另一个程序正在使用" in text
            or "sharing violation" in text)


def is_permission(exc: BaseException) -> bool:
    if isinstance(exc, PermissionError):
        return True
    if isinstance(exc, OSError):
        if getattr(exc, "errno", None) in (errno.EACCES, errno.EPERM):
            return True
        if getattr(exc, "winerror", None) in _WIN_ACCESS:
            return True
    return False


def friendly_error(exc: BaseException) -> str:
    """把底层异常翻译成用户能看懂、知道下一步做什么的一句话。

    覆盖四类现场最常见的失败：磁盘满、文件被占用、无权限/只读、断网超时。
    保留原始错误附在最后，方便反馈问题时不丢信息。
    """

    def with_raw(hint: str) -> str:
        raw = str(exc).strip()
        if not raw:
            return hint
        return f"{hint}\n原始错误: {type(exc).__name__}: {raw}"

    code = getattr(exc, "errno", None)
    text = str(exc).lower()

    if is_disk_full(exc):
        return with_raw("磁盘空间不足，写入失败。请清理磁盘空间或更换输出位置后重试。")

    if code == errno.EROFS:
        return with_raw("目标位置是只读文件系统，无法写入。请更换输出位置。")

    if is_file_in_use(exc):
        return with_raw(
            "文件正被其他程序占用，无法写入或替换。\n"
            "请关闭占用该文件的程序后重试。")

    if is_permission(exc):
        return with_raw(
            "没有权限写入目标位置。\n"
            "请换一个可写目录，或检查文件是否只读、是否被安全软件拦截。")

    if isinstance(exc, FileNotFoundError):
        return with_raw("指定的文件或目录不存在（可能已被移动或删除）。")

    if isinstance(exc, FileExistsError):
        return with_raw("目标路径已被同名文件占用，无法创建目录或文件。")

    if isinstance(exc, IsADirectoryError):
        return with_raw("目标是一个目录，不能当作文件写入。")

    if isinstance(exc, NotADirectoryError):
        return with_raw("路径中有一段是文件而不是目录，无法继续。")

    if isinstance(exc, TimeoutError) or "timed out" in text:
        return with_raw("连接超时。请检查网络连接后重试。")

    # 网络类（含 urllib 的 URLError / ConnectionReset / SSL）
    if isinstance(exc, ConnectionError) or "connection" in text or "ssl" in text:
        return with_raw("网络连接失败或中断。请检查网络或代理设置后重试。")

    if isinstance(exc, OSError):
        return with_raw("系统 I/O 错误，操作未完成。")

    raw = str(exc).strip()
    return f"{type(exc).__name__}: {raw}" if raw else type(exc).__name__
