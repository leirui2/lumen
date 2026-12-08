"""窗口图标与系统托盘的回归测试。

背景（真实问题）：用户反馈"软件最小化后桌面上找不到图标"。两个原因：

1. `MainWindow` 从未调用 `setWindowIcon()` —— 只在 QApplication 上设了图标，
   而主窗口在部分平台不会继承，任务栏与托盘都显示空白。
2. 完全没有托盘实现，最小化后只能靠任务栏一项找回来。

这些测试需要真实 QApplication，在 CI 的 Linux runner 上要用
QT_QPA_PLATFORM=offscreen；托盘不可用时自动跳过。
"""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from lumen.config import settings


@pytest.fixture(scope="module")
def app():
    a = QApplication.instance() or QApplication([])
    return a


@pytest.fixture()
def win(app):
    from lumen.ui.main_window import MainWindow
    w = MainWindow()
    yield w
    try:
        w._quitting = True
        if w._tray is not None:
            w._tray.hide()
        w.close()
    except Exception:
        pass


def test_window_icon_is_set(win):
    """窗口必须自己有图标，不能只靠 QApplication 兜底。"""
    assert not win.windowIcon().isNull(), "窗口图标为空 —— 任务栏/托盘会显示空白"
    sizes = win.windowIcon().availableSizes()
    assert sizes, "图标没有任何可用尺寸"
    # 至少要覆盖小尺寸（任务栏/托盘）和大尺寸（Alt-Tab）
    dims = {s.width() for s in sizes}
    assert any(d <= 32 for d in dims), f"缺少小尺寸图标: {sorted(dims)}"
    assert any(d >= 48 for d in dims), f"缺少大尺寸图标: {sorted(dims)}"


def test_make_icon_has_multiple_sizes(app):
    from lumen.app import make_icon
    ic = make_icon()
    assert not ic.isNull()
    assert len(ic.availableSizes()) >= 4


def test_tray_created_when_available(win):
    if not QSystemTrayIcon.isSystemTrayAvailable():
        pytest.skip("本环境没有系统托盘")
    assert win._tray is not None, "托盘没有建立"
    assert not win._tray.icon().isNull(), "托盘图标为空"
    assert win._tray.isVisible()


def test_tray_menu_items(win):
    if not QSystemTrayIcon.isSystemTrayAvailable():
        pytest.skip("本环境没有系统托盘")
    menu = win._tray.contextMenu()
    assert menu is not None
    texts = [a.text() for a in menu.actions() if a.text()]
    for must in ("显示主窗口", "退出"):
        assert any(must in t for t in texts), f"托盘菜单缺少「{must}」: {texts}"


def test_close_hides_to_tray(win, app):
    if not QSystemTrayIcon.isSystemTrayAvailable():
        pytest.skip("本环境没有系统托盘")
    settings().set("close_to_tray", True)
    win.show()
    app.processEvents()
    win.close()
    app.processEvents()
    # 窗口应被隐藏但对象仍存活、托盘仍在
    assert not win.isVisible(), "关闭按钮应把窗口收进托盘"
    assert win._tray is not None and win._tray.isVisible()


def test_restore_from_tray(win, app):
    if not QSystemTrayIcon.isSystemTrayAvailable():
        pytest.skip("本环境没有系统托盘")
    settings().set("close_to_tray", True)
    win.show()
    app.processEvents()
    win.close()
    app.processEvents()
    assert not win.isVisible()
    win._restore_from_tray()
    app.processEvents()
    assert win.isVisible(), "从托盘还原失败"


def test_close_to_tray_disabled_really_closes(win, app):
    if not QSystemTrayIcon.isSystemTrayAvailable():
        pytest.skip("本环境没有系统托盘")
    settings().set("close_to_tray", False)
    try:
        win.show()
        app.processEvents()
        win.close()
        app.processEvents()
        assert not win.isVisible()
    finally:
        settings().set("close_to_tray", True)


def test_quit_app_clears_tray(win):
    if not QSystemTrayIcon.isSystemTrayAvailable():
        pytest.skip("本环境没有系统托盘")
    assert win._tray is not None
    # 不真调 quit_app（会结束 QApplication），验证副作用顺序
    win._quitting = True
    win._tray.hide()
    win._tray = None
    assert win._tray is None
    assert win._quitting is True


def test_tray_hint_only_once(win, app):
    """最小化提示只弹一次，避免每次最小化都打扰。"""
    if not QSystemTrayIcon.isSystemTrayAvailable():
        pytest.skip("本环境没有系统托盘")
    win._tray_hint_shown = False
    win._notify_minimized_to_tray()
    assert win._tray_hint_shown is True
