from __future__ import annotations

"""应用入口：进程级设置、主题、图标、命令行参数、全局异常兜底。"""

import os
import sys
import traceback
from pathlib import Path

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QMessageBox

from . import APP_DISPLAY_NAME, APP_NAME, __version__
from .config import log_path
from .ui.theme import DARK_QSS


def _resource_path(name: str) -> Path:
    """定位打包进 exe / app bundle 的资源。

    PyInstaller 单文件模式把资源解到 ``sys._MEIPASS``；开发态用源码目录。
    """
    base = getattr(sys, "_MEIPASS", None)
    if base:
        for cand in (Path(base) / "lumen" / "resources", Path(base) / "resources"):
            if (cand / name).exists():
                return cand / name
        return Path(base) / name
    return Path(__file__).resolve().parent / "resources" / name


def make_icon(size: int = 128) -> QIcon:
    """优先用打包好的图标文件，找不到再回退到代码绘制。"""
    for cand in ("lumen.ico", "lumen.png"):
        p = _resource_path(cand)
        if p.exists():
            ic = QIcon(str(p))
            if not ic.isNull():
                return ic
    return _paint_icon(size)


def _paint_icon(size: int = 128) -> QIcon:
    """代码画图标，作为资源缺失时的兜底 —— 一个光圈 + 中心亮点。"""
    pm = QPixmap(size, size)
    pm.fill(QColor(0, 0, 0, 0))
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    c = size / 2.0
    # 光圈
    ring = QPainterPath()
    ring.addEllipse(c - size * 0.42, c - size * 0.42, size * 0.84, size * 0.84)
    ring.addEllipse(c - size * 0.28, c - size * 0.28, size * 0.56, size * 0.56)
    p.fillPath(ring, QColor("#3d8bfd"))
    # 光圈叶片刻痕
    pen = QPen(QColor(26, 28, 33, 200))
    pen.setWidthF(max(1.0, size * 0.02))
    p.setPen(pen)
    import math
    for i in range(6):
        a = math.radians(i * 60 + 15)
        p.drawLine(
            int(c + math.cos(a) * size * 0.30), int(c + math.sin(a) * size * 0.30),
            int(c + math.cos(a) * size * 0.40), int(c + math.sin(a) * size * 0.40),
        )
    # 中心
    p.setBrush(QColor("#e8eefc"))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(int(c - size * 0.10), int(c - size * 0.10), int(size * 0.20), int(size * 0.20))
    p.end()
    return QIcon(pm)


def _install_excepthook(app: QApplication) -> None:
    def hook(exc_type, exc_value, exc_tb):
        text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        try:
            with open(log_path(), "a", encoding="utf-8") as f:
                f.write(text + "\n")
        except Exception:
            pass
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        try:
            box = QMessageBox()
            box.setIcon(QMessageBox.Icon.Critical)
            box.setWindowTitle(f"{APP_DISPLAY_NAME} 出错了")
            box.setText(f"{exc_type.__name__}: {exc_value}")
            box.setDetailedText(text)
            box.exec()
        except Exception:
            sys.__excepthook__(exc_type, exc_value, exc_tb)

    sys.excepthook = hook


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)

    # ---- 无窗口的子命令：必须在创建 QApplication **之前**处理 ----
    #
    # 🔴 踩过的坑：--version 原来放在 QApplication 创建之后，于是
    # windowed 模式下（打包成无控制台的 exe）print 无处输出，
    # 进程直接进 GUI 事件循环**永远不退出** —— 自动化脚本调用
    # `Lumen.exe --version` 会挂死（实测等了 120 秒超时）。
    #
    # 修法：所有"报告信息然后退出"的子命令都在 QApplication 之前跑。

    # --register-associations / --unregister-associations：
    # 给安装器/脚本用的无窗口入口。注册完就退出，不启动 GUI。
    if "--register-associations" in argv or "--unregister-associations" in argv:
        from .core import assoc
        if "--unregister-associations" in argv:
            ok, errors = assoc.unregister()
        else:
            ok, errors = assoc.register()
        try:
            from .config import config_dir
            p = config_dir() / "assoc.log"
            p.write_text(
                f"ok={ok}\n" + "\n".join(errors), encoding="utf-8")
        except Exception:
            pass
        return 0 if ok > 0 or not errors else 1

    # --version：不打窗口，直接报告版本后退出。
    # 打包成 windowed exe 时 stdout 不可见，所以同时写一份到文件。
    if "--version" in argv or "-V" in argv:
        from . import APP_VERSION_DISPLAY
        from .core import updater
        info = (
            f"Lumen {APP_VERSION_DISPLAY}\n"
            f"version={__version__}\n"
            f"platform={updater.current_platform()} {updater.current_arch()}\n"
            f"install_kind={updater.detect_install_kind()}\n"
            f"frozen={bool(getattr(sys, 'frozen', False))}\n"
        )
        try:
            print(info, flush=True)
        except Exception:
            pass
        try:
            from .config import config_dir
            (config_dir() / "version.txt").write_text(info, encoding="utf-8")
        except Exception:
            pass
        return 0

    if sys.platform == "win32":
        # 让任务栏图标用的是自己的 AppUserModelID
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Lumen.Viewer")
        except Exception:
            pass
        os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")

    app = QApplication(argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_DISPLAY_NAME)
    app.setOrganizationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setStyle("Fusion")
    app.setStyleSheet(DARK_QSS)
    app.setWindowIcon(make_icon())

    _install_excepthook(app)

    # ---- 单实例 --------------------------------------------------------
    # 为什么必须做：关闭按钮会把窗口收进托盘（进程仍在），此时再点图标
    # 若放任启动，就会出现两个托盘图标、两份内存，且各自打开的文件互不可见。
    from .core.single_instance import SingleInstanceGuard

    guard = SingleInstanceGuard()
    if not guard.try_start():
        # 已有实例在跑：把"要打开的文件"交给它，并让窗口到前台，然后退出。
        if guard.notify_existing(argv):
            return 0
        # 极端情况：探测到实例但握手失败（对方卡死/权限问题）——
        # 与其让用户点不开，不如允许再开一个。
        app.processEvents()

    from .ui.main_window import MainWindow
    win = MainWindow()
    # 已有实例被再次启动时：还原窗口并把新请求的文件打开
    guard.activated.connect(win._restore_from_tray)
    guard.filesReceived.connect(win.open_paths)
    win._single_guard = guard          # 让退出时能清理 socket
    win.show()

    # 命令行 / 拖到图标上打开的文件
    opened = False
    for arg in argv[1:]:
        if arg.startswith("-"):
            continue
        p = Path(arg)
        if p.exists():
            win.open_path(p)
            opened = True
            break

    # 启动后静默检查更新（无网络/无新版时完全静默，不打扰）
    if os.environ.get("LUMEN_NO_UPDATE_CHECK") != "1":
        try:
            win._silent_update_check()
        except Exception:
            pass

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
