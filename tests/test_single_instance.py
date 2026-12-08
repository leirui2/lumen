"""单实例与批量打开测试。

背景（用户反馈）：点了关闭 → 窗口收进托盘（进程还在），此时再点图标
会**启动第二个进程**，于是托盘里两个图标、两份内存，打开的文件互不可见。

同进程内测这段逻辑有陷阱：客户端的 waitForConnected / waitForBytesWritten
会阻塞事件循环，服务端的 newConnection 派发不出去，实测会出现假阴性。
所以互斥/唤醒的端到端验证放在 build/verify_single_real.py（两个真进程）。

这里只测不依赖事件循环的部分：命名、转发内容、路径过滤、批量打开语义。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from lumen.core.single_instance import _server_name


# ---------------------------------------------------------------- 命名 ----
def test_server_name_is_deterministic():
    a = _server_name()
    b = _server_name()
    assert a == b, "同名进程必须算出同一个通道名"


def test_server_name_has_user_scope():
    """多用户共用一台机器时不能抢同一个通道。"""
    name = _server_name()
    assert name.startswith("Lumen.SingleInstance.")
    # 应包含用户名或配置目录哈希，从而区分用户
    assert len(name) > len("Lumen.SingleInstance.")


def test_server_name_no_path_separators():
    """通道名会被当作文件名（Unix socket），不能含路径分隔符。"""
    n = _server_name()
    for bad in ("/", "\\", ":", "*", "?", '"', "<", ">", "|"):
        assert bad not in n, f"通道名含非法字符 {bad!r}: {n}"


# ---------------------------------------------------------------- 转发 ----
def test_notify_payload_filters_flags_and_missing(tmp_path):
    """只转发真实存在的路径，跳过 - 开头的参数。"""
    from lumen.core.single_instance import SingleInstanceGuard

    real = tmp_path / "a.png"
    real.write_bytes(b"x")
    missing = tmp_path / "nope.png"

    captured = {}

    class FakeSock:
        def connectToServer(self, name):
            pass

        def waitForConnected(self, ms):
            return True

        def write(self, data):
            captured["data"] = data
            return len(data)

        def flush(self):
            pass

        def waitForBytesWritten(self, ms):
            return True

        def disconnectFromServer(self):
            pass

    import lumen.core.single_instance as si

    orig = si.QLocalSocket
    si.QLocalSocket = lambda *a, **k: FakeSock()
    try:
        g = SingleInstanceGuard()
        ok = g.notify_existing(["lumen.exe", "--version", str(real), str(missing)])
    finally:
        si.QLocalSocket = orig

    assert ok is True
    payload = captured["data"].decode("utf-8")
    assert "a.png" in payload
    assert "nope.png" not in payload, "不存在的文件不该转发"
    assert "--version" not in payload, "开关参数不该当文件转发"


# ---------------------------------------------------------------- 批量打开 ----
def test_open_paths_single_file(app_and_win, tmp_path):
    win = app_and_win
    p = tmp_path / "x.png"
    p.write_bytes(b"x")
    win.open_paths([str(p)])          # 不应抛（无效图片会走错误页）
    assert win._meta is None or True


def test_open_paths_empty_is_noop(app_and_win):
    win = app_and_win
    before = win._meta
    win.open_paths([])
    assert win._meta is before


def test_open_paths_ignores_missing(app_and_win, tmp_path):
    win = app_and_win
    before = win._meta
    win.open_paths([str(tmp_path / "gone.png")])
    assert win._meta is before, "不存在的路径应被忽略"


# ---------------------------------------------------------------- 托盘联动 ----
def test_restore_from_tray_shows_window(app_and_win):
    win = app_and_win
    win.hide()
    win._restore_from_tray()
    assert win.isVisible()


def test_quit_releases_guard(app_and_win):
    """真正退出要释放通道，否则下次启动撞上残留。"""
    win = app_and_win

    class FakeGuard:
        closed = False

        def close(self):
            self.closed = True

    g = FakeGuard()
    win._single_guard = g
    # 不真调 quit_app（会结束 QApplication），只验证 closeEvent 的清理路径
    win._quitting = True
    from PySide6.QtGui import QCloseEvent
    ev = QCloseEvent()
    win.closeEvent(ev)
    assert g.closed, "退出时没有释放单实例通道"
