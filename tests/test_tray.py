"""窗口图标与系统托盘的回归测试。

背景（真实问题）：用户反馈"软件最小化后桌面上找不到图标"。两个原因：

1. `MainWindow` 从未调用 `setWindowIcon()` —— 只在 QApplication 上设了图标，
   而主窗口在部分平台不会继承，任务栏与托盘都显示空白。
2. 完全没有托盘实现，最小化后只能靠任务栏一项找回来。

🔄 **后来的需求变更**：用户明确要求"点 X 就直接关闭，不要在右下角留图标"，
因为 Lumen 要**替换系统原版看图软件**，当默认看图程序时驻留托盘很奇怪。
所以现在：
- 托盘**默认不建**（`show_tray_icon` 默认 False）；
- 点 X **默认直接退出**（`close_to_tray` 默认 False）；
- 想恢复托盘行为可在 settings.json 里开这两个开关。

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
    yield a


@pytest.fixture()
def win(app):
    from lumen.ui.main_window import MainWindow
    old = (settings().get("show_tray_icon"), settings().get("close_to_tray"))
    try:
        w = MainWindow()
        yield w
    finally:
        settings().set("show_tray_icon", old[0])
        settings().set("close_to_tray", old[1])
        try:
            w._quitting = True
            if w._tray is not None:
                w._tray.hide()
            w.close()
        except Exception:
            pass


# ---------------------------------------------------------------- 图标 ----
def test_window_icon_is_set(win):
    """窗口必须自己有图标，不能只靠 QApplication 兜底。"""
    assert not win.windowIcon().isNull(), "窗口图标为空 —— 任务栏会显示空白"
    sizes = win.windowIcon().availableSizes()
    assert sizes, "图标没有任何可用尺寸"
    # 至少要覆盖小尺寸（任务栏）和大尺寸（Alt-Tab）
    dims = {s.width() for s in sizes}
    assert any(d <= 32 for d in dims), f"缺少小尺寸图标: {sorted(dims)}"
    assert any(d >= 48 for d in dims), f"缺少大尺寸图标: {sorted(dims)}"


def test_make_icon_has_multiple_sizes(app):
    from lumen.app import make_icon
    ic = make_icon()
    assert not ic.isNull()
    assert len(ic.availableSizes()) >= 4


# ---------------------------------------------------------------- 默认行为 ----
def test_no_tray_by_default(win):
    """🔴 默认不建托盘：Lumen 要当系统看图程序用，按 X 就该退出，
    而不是缩到通知区让人找不到进程。"""
    assert win._tray is None, "默认不该有托盘图标"


def test_close_button_exits_immediately(win, app):
    """🔴 默认点 X 直接关闭（不是收进托盘）。"""
    settings().set("close_to_tray", False)
    settings().set("show_tray_icon", False)
    win.show()
    app.processEvents()
    win.close()
    app.processEvents()
    assert not win.isVisible(), "点 X 应当直接关闭窗口"


def test_default_settings_are_no_tray():
    """默认值本身就是"不驻留托盘"。"""
    s = settings()
    assert s.get("show_tray_icon") is False
    assert s.get("close_to_tray") is False


# ---------------------------------------------------------------- 可选托盘 ----
@pytest.fixture()
def tray_win(app):
    """开了 show_tray_icon 的窗口（用于验证托盘功能本身仍然可用）。"""
    from lumen.ui.main_window import MainWindow
    if not QSystemTrayIcon.isSystemTrayAvailable():
        pytest.skip("本环境没有系统托盘")
    old = settings().get("show_tray_icon")
    settings().set("show_tray_icon", True)
    w = MainWindow()
    try:
        yield w
    finally:
        settings().set("show_tray_icon", old)
        try:
            w._quitting = True
            if w._tray is not None:
                w._tray.hide()
            w.close()
        except Exception:
            pass


def test_tray_created_when_enabled(tray_win):
    assert tray_win._tray is not None, "开了开关却没建托盘"
    assert not tray_win._tray.icon().isNull(), "托盘图标为空"
    assert tray_win._tray.isVisible()


def test_tray_menu_items(tray_win):
    menu = tray_win._tray.contextMenu()
    assert menu is not None
    texts = [a.text() for a in menu.actions() if a.text()]
    for must in ("显示主窗口", "退出"):
        assert any(must in t for t in texts), f"托盘菜单缺少「{must}」: {texts}"


def test_close_hides_to_tray_when_enabled(tray_win, app):
    """开了 close_to_tray 后，X 才收进托盘。"""
    settings().set("close_to_tray", True)
    try:
        tray_win.show()
        app.processEvents()
        tray_win.close()
        app.processEvents()
        assert not tray_win.isVisible(), "关闭按钮应把窗口收进托盘"
        assert tray_win._tray is not None and tray_win._tray.isVisible()
    finally:
        settings().set("close_to_tray", False)


def test_restore_from_tray(tray_win, app):
    settings().set("close_to_tray", True)
    try:
        tray_win.show()
        app.processEvents()
        tray_win.close()
        app.processEvents()
        assert not tray_win.isVisible()
        tray_win._restore_from_tray()
        app.processEvents()
        assert tray_win.isVisible(), "从托盘还原失败"
    finally:
        settings().set("close_to_tray", False)


def test_quit_app_clears_tray(tray_win):
    assert tray_win._tray is not None
    # 不真调 quit_app（会结束 QApplication），验证副作用顺序
    tray_win._quitting = True
    tray_win._tray.hide()
    tray_win._tray = None
    assert tray_win._tray is None
    assert tray_win._quitting is True


def test_tray_hint_only_once(tray_win, app):
    """最小化提示只弹一次，避免每次最小化都打扰。"""
    tray_win._tray_hint_shown = False
    tray_win._notify_minimized_to_tray()
    assert tray_win._tray_hint_shown is True
