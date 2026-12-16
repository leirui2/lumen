from __future__ import annotations

"""主窗口：把 FilePanel / ImageView / InfoPanel 串起来，负责文件流转与错误兜底。"""

import html
import time
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QSettings, QSize, Qt, Signal
from PySide6.QtGui import QAction, QGuiApplication, QKeySequence, QPixmap
from PySide6.QtWidgets import (QApplication, QFileDialog, QLabel, QMainWindow,
                               QMenu, QMessageBox, QSplitter, QStackedLayout,
                               QSystemTrayIcon, QToolButton, QWidget)

from ..config import (add_recent_folder, clear_recent_folders,
                      recent_folders, settings)
from ..core.convert import has_transparency, to_qimage
from ..core.errors import DecoderUnavailable, LumenError
from ..core.registry import ALL_EXT, open_source
from ..core.source import ImageSource
from .file_panel import FilePanel
from .image_view import ImageView
from .info_panel import InfoPanel, human_size
from .theme import DARK_QSS

FILE_FILTER = (
    "所有支持的文件 (" + " ".join(f"*{e}" for e in sorted(ALL_EXT)) + ");;"
    "图片 (*.jpg *.jpeg *.png *.bmp *.gif *.webp *.tif *.tiff *.ico *.svg *.heic *.avif);;"
    "DICOM (*.dcm *.dicom *.ima);;"
    "相机 RAW (*.cr2 *.cr3 *.nef *.arw *.raf *.orf *.rw2 *.dng *.pef);;"
    "全部文件 (*.*)"
)


def _mem_mb() -> float | None:
    try:
        import psutil
        return psutil.Process().memory_info().rss / 2**20
    except Exception:
        return None


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Lumen 流明")
        self.resize(1280, 820)
        self.setAcceptDrops(True)
        # 必须显式设置窗口图标：QApplication.setWindowIcon() 只是给
        # 没有自己图标的窗口兜底，而主窗口在部分平台/主题下不会继承，
        # 结果任务栏与托盘都是空白。这里直接绑到窗口上。
        try:
            from ..app import make_icon
            self._app_icon = make_icon()
            self.setWindowIcon(self._app_icon)
        except Exception:
            self._app_icon = None

        self._source: ImageSource | None = None
        self._meta = None
        self._decoded_w = 0
        self._frame = 0
        self._keepalive = None
        self._loading = False
        self._fullscreen = False
        self._normal_state = None
        self._tray: QSystemTrayIcon | None = None
        self._tray_hint_shown = False
        self._quitting = False
        # 仅首领窗口进程持有单实例守卫；新开的窗口不碰它，也不跑启动更新检查
        self._is_primary = True
        self._peer_windows: list[MainWindow] = []

        # ---- 中央：叠一层提示文字 --------------------------------------
        self.view = ImageView()
        self.file_panel = FilePanel()
        self.info_panel = InfoPanel()

        self._hint = QLabel()
        self._hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._hint.setTextFormat(Qt.TextFormat.RichText)
        self._hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._hint.setStyleSheet("background: transparent;")

        center = QWidget()
        self._stack = QStackedLayout(center)
        self._stack.setStackingMode(QStackedLayout.StackingMode.StackAll)
        self._stack.addWidget(self.view)
        self._stack.addWidget(self._hint)
        center.setMinimumSize(320, 240)

        self._splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter.addWidget(self.file_panel)
        self._splitter.addWidget(center)
        self._splitter.addWidget(self.info_panel)
        self._splitter.setStretchFactor(0, 0)
        self._splitter.setStretchFactor(1, 1)
        self._splitter.setStretchFactor(2, 0)
        self._splitter.setSizes([230, 780, 270])
        self._splitter.setChildrenCollapsible(False)
        self.setCentralWidget(self._splitter)

        self._build_actions()
        self._build_toolbar()
        self._build_menu()
        self._build_statusbar()

        self.view.scaleChanged.connect(self._on_scale)
        self.view.doubleClicked.connect(self.toggle_fit_actual)
        self.view.windowDragStarted.connect(self._on_win_drag_start)
        self.view.windowDragged.connect(self._on_win_drag)
        self.view.windowDragFinished.connect(self._on_win_drag_end)
        self.file_panel.currentChanged.connect(self._on_list_current)
        self.file_panel.fileActivated.connect(self.open_path)

        self._restore_geometry()
        self._restore_geometry = lambda: None   # 新窗口不再重复覆盖位置
        self._show_welcome()
        self._setup_tray()
        try:
            self._tray_hint_shown = bool(settings().get("tray_hint_shown", False))
        except Exception:
            self._tray_hint_shown = False

    # ================= 构建 UI =========================================
    def _act(self, text: str, slot, shortcut=None, tip: str = "") -> QAction:
        a = QAction(text, self)
        a.triggered.connect(slot)
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
        a.setToolTip(tip or text)
        a.setStatusTip(tip or text)
        return a

    def _build_actions(self) -> None:
        self.act_open = self._act("打开文件", self.open_file_dialog, "Ctrl+O", "打开单个文件")
        self.act_open_dir = self._act("打开文件夹", self.open_folder_dialog, "Ctrl+Shift+O", "打开整个文件夹")
        self.act_open_new = self._act("在新窗口打开…", self.open_new_window_dialog,
                                      "Ctrl+Shift+N", "把选择的文件/文件夹放进新窗口，保留当前会话")
        self.act_open_new.setShortcutContext(Qt.ShortcutContext.ApplicationShortcut)
        self.act_prev = self._act("◀ 上一张", lambda: self._step(-1), "PgUp", "上一张 (PgUp / ←)")
        self.act_next = self._act("下一张 ▶", lambda: self._step(1), "PgDown", "下一张 (PgDown / →)")
        self.act_fit = self._act("适应窗口", self._fit, "0", "缩放到适合窗口 (0)")
        self.act_actual = self._act("1:1", self._actual, "1", "实际像素 (1)")
        self.act_zin = self._act("放大", lambda: self.view.zoom_by(1.25), "Ctrl+=", "放大")
        self.act_zout = self._act("缩小", lambda: self.view.zoom_by(1 / 1.25), "Ctrl+-", "缩小")
        self.act_rot_l = self._act("左转 90°", lambda: self.view.rotate(-90), "R", "逆时针旋转 90°")
        self.act_rot_r = self._act("右转 90°", lambda: self.view.rotate(90), "Shift+R", "顺时针旋转 90°")
        self.act_reset = self._act("重置视图", lambda: self.view.reset_transform() if self.view.has_image() else None, "Ctrl+0")
        self.act_full = self._act("全屏", self.toggle_fullscreen, "F11", "全屏 (F11)")
        self.act_prev_frame = self._act("上一帧", lambda: self._step_frame(-1), "[", "上一帧 (多帧文件)")
        self.act_next_frame = self._act("下一帧", lambda: self._step_frame(1), "]", "下一帧 (多帧文件)")
        self.act_quit = self._act("退出", self.quit_app, "Ctrl+Q", "完全退出 (Ctrl+Q)")
        self.act_about = self._act("关于 Lumen", self._about)
        self.act_update = self._act("检查更新…", self._check_update, "Ctrl+U",
                                    "从 GitHub 检查并安装新版本")
        self.act_checker = self._act("透明棋盘格", self._toggle_checker, "Ctrl+B", "透明区域显示棋盘格")
        self.act_checker.setCheckable(True)
        self.act_checker.setChecked(True)
        self.act_icc = self._act("色彩管理 (ICC)", self._toggle_icc, "Ctrl+I",
                                 "按 ICC 配置转换到显示器色彩空间")
        self.act_icc.setCheckable(True)
        self.act_icc.setChecked(bool(settings().get("icc_enabled", True)))
        self.act_win_reset = self._act("重置窗宽窗位", self._reset_window, "Ctrl+R",
                                       "回到文件的默认窗（DICOM）")
        self.act_export = self._act("导出当前图…", lambda: self._export(scope="current"),
                                    "Ctrl+E", "导出当前显示的这一张")
        self.act_export_all = self._act("批量导出文件夹…", lambda: self._export(scope="folder"),
                                        "Ctrl+Shift+E", "把当前文件夹里所有可识别文件批量导出")
        self.act_cutout = self._act("抠图编辑器…", self._cutout, "Ctrl+K",
                                    "自动抠纯色背景 + 手工修边")
        self.act_assoc = self._act("设为默认看图程序…", self._set_default_app,
                                   None, "让 Lumen 成为图片 / DICOM 的默认打开方式")
        self.act_settings = self._act("设置…", self._open_settings, None,
                                      "自定义镜像列表等设置")

        # 方向键也翻页（列表未拦截时生效）
        self.act_prev.setShortcuts([QKeySequence("PgUp"), QKeySequence("Left")])
        self.act_next.setShortcuts([QKeySequence("PgDown"), QKeySequence("Right")])

    def _build_toolbar(self) -> None:
        tb = self.addToolBar("主工具栏")
        tb.setMovable(False)
        tb.setIconSize(QSize(16, 16))
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        tb.addAction(self.act_open)
        # 「打开文件夹」带近期目录下拉：左键直接打开对话框，下拉箭头选最近用过的
        btn_dir = QToolButton(self)
        btn_dir.setDefaultAction(self.act_open_dir)
        btn_dir.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self._dir_menu = QMenu(btn_dir)
        self._dir_menu.aboutToShow.connect(self._rebuild_recent_menu)
        btn_dir.setMenu(self._dir_menu)
        self._dir_button = btn_dir
        self._rebuild_recent_menu()
        tb.addWidget(btn_dir)
        tb.addAction(self.act_open_new)
        tb.addSeparator()
        tb.addAction(self.act_export)
        tb.addAction(self.act_export_all)
        tb.addSeparator()
        tb.addAction(self.act_prev)
        tb.addAction(self.act_next)
        tb.addSeparator()
        tb.addAction(self.act_fit)
        tb.addAction(self.act_actual)
        tb.addAction(self.act_zin)
        tb.addAction(self.act_zout)
        tb.addSeparator()
        tb.addAction(self.act_rot_l)
        tb.addAction(self.act_rot_r)
        tb.addAction(self.act_reset)
        tb.addSeparator()
        tb.addAction(self.act_full)
        self._toolbar = tb

    def _build_menu(self) -> None:
        mb = self.menuBar()
        m_file = mb.addMenu("文件(&F)")
        m_file.addAction(self.act_open)
        m_file.addAction(self.act_open_dir)
        m_file.addAction(self.act_open_new)
        m_file.addSeparator()
        m_file.addAction(self.act_export)
        m_file.addAction(self.act_export_all)
        m_file.addSeparator()
        m_file.addAction(self.act_assoc)
        m_file.addSeparator()
        m_file.addAction(self.act_settings)
        m_file.addSeparator()
        m_file.addAction(self.act_quit)
        m_view = mb.addMenu("视图(&V)")
        for a in (self.act_fit, self.act_actual, self.act_zin, self.act_zout):
            m_view.addAction(a)
        m_view.addSeparator()
        for a in (self.act_rot_l, self.act_rot_r, self.act_reset):
            m_view.addAction(a)
        m_view.addSeparator()
        m_view.addAction(self.act_full)
        m_view.addAction(self.act_checker)
        m_view.addAction(self.act_icc)
        m_view.addAction(self.act_win_reset)
        m_view.addSeparator()
        m_view.addAction(self.act_cutout)
        m_frame = mb.addMenu("序列(&S)")
        m_frame.addAction(self.act_prev_frame)
        m_frame.addAction(self.act_next_frame)
        m_help = mb.addMenu("帮助(&H)")
        m_help.addAction(self.act_update)
        m_help.addSeparator()
        m_help.addAction(self.act_about)

    def _build_statusbar(self) -> None:
        sb = self.statusBar()
        self._lbl_info = QLabel("")
        self._lbl_zoom = QLabel("—")
        self._lbl_zoom.setMinimumWidth(64)
        self._lbl_zoom.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        sb.addWidget(self._lbl_info, 1)
        sb.addPermanentWidget(self._lbl_zoom)

    # ================= 文件入口 ========================================
    def open_file_dialog(self) -> None:
        start = str(self.file_panel.folder() or Path.home())
        path, _ = QFileDialog.getOpenFileName(self, "打开文件", start, FILE_FILTER)
        if path:
            p = Path(path)
            cur = self.file_panel.folder()
            try:
                same = cur is not None and cur.resolve() == p.parent.resolve()
            except Exception:
                same = cur == p.parent
            if cur is not None and not same:
                self.open_in_new_window(p)
            else:
                self.open_path(p)

    def open_folder_dialog(self) -> None:
        start = str(self.file_panel.folder() or Path.home())
        d = QFileDialog.getExistingDirectory(self, "打开文件夹", start)
        if d:
            self._open_folder_keeping_session(Path(d))

    # ---- 近期目录 + 新窗口 ---------------------------------------------
    def _close_child_windows(self) -> None:
        for w in self._top_windows():
            if w is self:
                continue
            try:
                w._quitting = True
                w._is_primary = False
                w.close()
            except Exception:
                pass
        self._peer_windows = []

    def _rebuild_recent_menu(self) -> None:
        """刷新「近期打开的文件夹」下拉菜单。"""
        menu = getattr(self, "_dir_menu", None)
        if menu is None:
            return
        menu.clear()
        items = recent_folders()
        if not items:
            act = menu.addAction("（还没有近期文件夹）")
            act.setEnabled(False)
        else:
            for d in items:
                a = menu.addAction(d)
                a.setToolTip(d)
                a.triggered.connect(lambda _=False, d=d: self._open_folder_keeping_session(Path(d)))
        menu.addSeparator()
        act_new = menu.addAction("浏览文件夹…")
        act_new.triggered.connect(self.open_folder_dialog)
        act_new2 = menu.addAction("在新窗口浏览文件夹…")
        act_new2.triggered.connect(lambda: self.open_new_window_dialog(folder_only=True))
        act_clear = menu.addAction("清除近期记录")
        act_clear.triggered.connect(self._clear_recent)
        act_clear.setEnabled(bool(items))

    def _clear_recent(self) -> None:
        clear_recent_folders()
        self._rebuild_recent_menu()

    def _open_folder_keeping_session(self, p: Path) -> None:
        """打开一个文件夹；若当前窗口已经浏览着别的文件夹，则开新窗口，不覆盖当前会话。"""
        cur = self.file_panel.folder()
        try:
            same = cur is not None and cur.resolve() == p.resolve()
        except Exception:
            same = cur == p
        add_recent_folder(str(p))
        if cur is not None and not same:
            self.open_in_new_window(p)
        else:
            self.open_path(p)
        self._rebuild_recent_menu()

    def open_in_new_window(self, path) -> "MainWindow":
        """在新窗口打开 path（文件或文件夹），当前窗口的列表与图片保持不变。"""
        p = Path(path)
        if p.is_dir():
            add_recent_folder(str(p))
        w = self._spawn_window()
        w.open_path(p)
        return w

    def _spawn_window(self) -> "MainWindow":
        w = MainWindow()
        w._is_primary = False
        w._window_child = True
        w._tray = None
        # 新窗口沿用当前窗口位置附近，避免完全重叠
        g = self.geometry()
        w.move(g.x() + 36, g.y() + 36)
        self._register_window(w)
        w.show()
        w.raise_()
        w.activateWindow()
        # 关闭子窗时从登记表里摘掉，避免悬空引用
        w.destroyed.connect(lambda _=None, w=w: self._unregister_window(w))
        return w

    def _register_window(self, w: "MainWindow") -> None:
        lst = getattr(self, "_peer_windows", None)
        if lst is None:
            lst = []
            self._peer_windows = lst
        lst.append(w)

    def _unregister_window(self, w: "MainWindow") -> None:
        lst = getattr(self, "_peer_windows", None)
        if lst is not None and w in lst:
            lst.remove(w)

    def _top_windows(self) -> list["MainWindow"]:
        return [w for w in QApplication.topLevelWidgets()
                if isinstance(w, MainWindow)]

    def open_new_window_dialog(self, folder_only: bool = False) -> None:
        start = str(self.file_panel.folder() or Path.home())
        if folder_only:
            d = QFileDialog.getExistingDirectory(self, "在新窗口打开文件夹", start)
            if d:
                self.open_in_new_window(Path(d))
            return
        path, _ = QFileDialog.getOpenFileName(self, "在新窗口打开文件", start, FILE_FILTER)
        if path:
            self.open_in_new_window(Path(path))

    def open_paths_in_new_window(self, paths: list) -> None:
        files = [Path(p) for p in paths if Path(p).exists()]
        if not files:
            return
        w = self._spawn_window()
        if len(files) == 1:
            w.open_path(files[0])
        else:
            w.open_path(files[0])
            w._notify(f"已在新窗口载入 {len(files)} 个文件")

    def open_path(self, path) -> None:
        p = Path(path)
        if p.is_dir():
            add_recent_folder(str(p))
            self.file_panel.set_folder(p)
            first = self.file_panel.first_path()
            if first is not None:
                self.file_panel.select_path(first)
                self._load_file(first)
            else:
                self._show_welcome(f"这个文件夹里没有可识别的图像\n{p}")
            return
        if not p.is_file():
            return
        if self.file_panel.folder() != p.parent:
            # 同一次界面操作里另开窗口，不要覆盖当前会话
            if getattr(self, "_redirect_to_new_window", False):
                self.open_in_new_window(p)
                return
            self.file_panel.set_folder(p.parent)
        self.file_panel.select_path(p)
        self._load_file(p)

    def _on_list_current(self, path: str) -> None:
        if not self._loading:
            self._load_file(Path(path))

    def _step(self, delta: int) -> None:
        nxt = self.file_panel.sibling(delta)
        if nxt is not None:
            self.file_panel.select_path(nxt)
            self._load_file(nxt)

    def _step_frame(self, delta: int) -> None:
        if not self._source or (self._meta and self._meta.frames <= 1):
            return
        frames = self._meta.frames
        self._frame = max(0, min(frames - 1, self._frame + delta))
        self._reload(self._target_width(), keep_fit=True)

    # ================= 加载 ============================================
    def _target_width(self) -> int:
        """按视口需要的显示宽度。

        只留 1.1 倍余量（光标缩放几下才需要真重解）。之前用 1.3，
        3072² 的 DICOM 会以 1835 宽常驻，窗口计算量是 1400 宽的 1.7 倍，
        而屏幕上根本看不出差别。
        """
        vw = self.view.viewport().width()
        try:
            dpr = self.devicePixelRatioF()
        except Exception:
            dpr = 1.0
        want = int(max(320, vw * dpr * 1.1))
        return int(min(want, settings().display_max_width))

    # ---- 右键拖拽调窗（WW/WC）------------------------------------------
    def _on_win_drag_start(self) -> None:
        """开始调窗前记录基准值。只对灰度 DICOM 有意义。"""
        from ..core.dicom import DicomSource
        if not isinstance(self._source, DicomSource):
            self._win_state = None
            return
        base = self._source.default_window()
        if not base:
            self._win_state = None
            return
        # 从"当前生效的窗"继续：用户可能已经调过一轮
        c, w = getattr(self, "_win_current", None) or base
        # st = [基准WC, 基准WW, 累积dx, 累积dy]
        self._win_state = [float(c), float(w), 0.0, 0.0]

    def _on_win_drag(self, dx: float, dy: float) -> None:
        if not getattr(self, "_win_state", None):
            return
        from ..core.dicom import DicomSource
        if not isinstance(self._source, DicomSource):
            return

        st = self._win_state
        # st = [基准WC, 基准WW, 累积dx, 累积dy]
        # 必须基于**拖拽起点**累积增量。若拿上一帧结果继续乘，
        # 每一小步都会被重复放大，手感是一顿一顿的。
        st[2] += dx
        st[3] += dy
        base_c, base_w = st[0], st[1]

        # 灵敏度：拖满整个视口宽度 ≈ 窗宽变化 2 倍。
        # 之前用 *2.0 系数配 1.0 视口，拖 60px 就把 400 撑到 5000（12 倍），
        # 完全不可用。现在按"横跨全宽 = ×2"标定。
        w_new = base_w * max(0.05, (1.0 + st[2] * 2.0))

        # 窗位用数据跨度标定：拖满整个视口高度 ≈ 跨 1 个 span。
        # 符号约定（与放射科阅片习惯一致）：
        #   向上拖 → 窗位升高 → 画面变暗；向下拖 → 变亮。
        # 注意 qt 的 y 轴向下为正，所以 dy<0 是向上，公式里用 +。
        span = max(float(self._source.raw_range() or 4096), 256.0)
        c_new = base_c + st[3] * span

        w_new = max(1.0, min(w_new, span * 6))
        c_new = max(-span * 2, min(c_new, span * 3))

        self._win_current = (c_new, w_new)
        self._reload_window(c_new, w_new)

    def _on_win_drag_end(self) -> None:
        self._win_state = None

    def _reload_window(self, center: float, width: float) -> None:
        """只重算窗，不重新解码像素 —— 走 DicomSource 内部的单帧缓存。"""
        from ..core.dicom import DicomSource
        if not isinstance(self._source, DicomSource):
            return
        try:
            arr = self._source.render(self._frame, self._target_width(),
                                      center=center, width=width)
            qimg, keep = to_qimage(arr)
            from PySide6.QtGui import QPixmap
            pm = QPixmap.fromImage(qimg)
            self._keepalive = keep
            # 保持当前缩放与位置：调窗不应该跳视图
            keep_fit = self.view.is_fit_mode()
            scale = self.view.transform().m11()
            self.view.set_pixmap(pm, keep_fit=keep_fit)
            if not keep_fit:
                self.view.resetTransform()
                self.view.scale(scale, scale)
            self._decoded_w = int(arr.shape[1])
            self._lbl_info.setText(
                f"{self._meta.path.name if self._meta else ''}　·　"
                f"WW {width:.0f} / WC {center:.0f}")
        except Exception:
            pass

    def _reset_window(self) -> None:
        """回到文件的默认窗（DICOM 标签或自动窗）。"""
        self._win_current = None
        from ..core.dicom import DicomSource
        if isinstance(self._source, DicomSource):
            base = self._source.default_window()
            if base:
                self._reload_window(*base)

    # ---- 色彩管理 ------------------------------------------------------
    def _target_color_space(self):
        """目标色彩空间（显示器 ICC，取不到退回 sRGB）。带缓存。"""
        cs = getattr(self, "_target_cs", None)
        if cs is not None:
            return cs, getattr(self, "_target_cs_name", "sRGB")
        from ..core import color as colormod
        try:
            cs, name = colormod.monitor_color_space()
        except Exception:
            cs, name = colormod.srgb_space(), "sRGB"
        self._target_cs = cs
        self._target_cs_name = name
        return cs, name

    # ---- 大图保护 ------------------------------------------------------
    def _full_res_allowed(self) -> tuple[bool, str]:
        """能否安全地按 1:1 全分辨率解码。

        实测 10000×10000 的 16bit 图全量显示：+361MB 内存、1.25 秒。
        这不是"慢一点"的问题 —— 再大就会把机器拖进交换区。
        另外部分显卡的纹理上限是 16384，超了直接失败而不是降级。
        """
        m = self._meta
        if m is None:
            return True, ""
        s = settings()
        px = m.pixels
        long_side = max(m.width, m.height)

        if long_side > s.max_side_pixels:
            return False, (
                f"这张图单边 {long_side}px，超过 {s.max_side_pixels}px 的安全上限。\n"
                "1:1 显示需要一次性把整幅图放进显存，部分显卡会直接失败。"
            )
        if px > s.max_full_pixels:
            need = px * max(1, m.channels) * (2 if m.bit_depth > 8 else 1) / 2 ** 20
            return False, (
                f"这张图 {px / 1e6:.0f} 百万像素，1:1 全分辨率\n"
                f"预计需要约 {need:.0f} MB 内存，超过安全阈值 "
                f"{s.max_full_pixels / 1e6:.0f} 百万像素。"
            )
        return True, ""

    def _show_too_large(self, reason: str) -> None:
        """大图拒绝全量解码时的提示（不弹模态框，避免打断浏览）。"""
        self._lbl_zoom.setText("1:1 受限")
        self._lbl_info.setText(
            f"{self._meta.path.name if self._meta else ''}　·　"
            f"已按 {self._decoded_w}px 显示（大图保护）")
        QMessageBox.information(
            self, "大图保护",
            reason + "\n\n"
            "已改用按视口缩放的清晰显示。\n"
            "如果确实需要逐像素查看，可以在设置里调高\n"
            "%APPDATA%\\Lumen\\settings.json 的 max_full_pixels，\n"
            "或先用「批量导出」把图缩小到可处理尺寸。")

    def _load_file(self, path: Path) -> None:
        if self._loading:
            return
        self._loading = True
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        t0 = time.perf_counter()
        try:
            self._close_source()
            src = open_source(path)
            self._source = src
            self._meta = src.meta
            self._frame = 0
            arr = src.render(0, self._target_width())
            dt = (time.perf_counter() - t0) * 1000
            self._apply_array(arr)
            self.info_panel.set_meta(src.meta, dt)
            self._update_title()
            self._hide_hint()
            self._update_status()
        except DecoderUnavailable as exc:
            self._show_error(path, str(exc), kind="缺依赖")
        except LumenError as exc:
            self._show_error(path, str(exc))
        except Exception as exc:  # 兜底：任何解码异常都不许炸窗口
            self._show_error(path, f"{type(exc).__name__}: {exc}")
        finally:
            QApplication.restoreOverrideCursor()
            self._loading = False

    def _apply_array(self, arr) -> None:
        qimg, keep = to_qimage(arr)
        # ICC 色彩管理：目标是显示器配置，源取图像内嵌 ICC。
        # 关掉时原样返回，不影响性能与正确性（只是颜色可能偏饱和）。
        self._color_note = ""
        try:
            from ..core import color as colormod
            if settings().get("icc_enabled", True):
                target, tname = self._target_color_space()
                qimg2, note = colormod.convert_qimage(
                    qimg, self._source.icc_profile() if self._source else None,
                    target_space=target, enabled=True)
                qimg = qimg2
                self._color_note = note
                self._target_cs_name = tname
        except Exception:
            self._color_note = ""
        pm = QPixmap.fromImage(qimg)
        self._keepalive = keep
        self.view.set_pixmap(pm, keep_fit=True, has_alpha=has_transparency(arr))
        self._decoded_w = int(arr.shape[1])

    def _reload(self, target_w: int | None, keep_fit: bool = True) -> None:
        if not self._source:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        t0 = time.perf_counter()
        try:
            arr = self._source.render(self._frame, target_w)
            dt = (time.perf_counter() - t0) * 1000
            qimg, keep = to_qimage(arr)
            pm = QPixmap.fromImage(qimg)
            self._keepalive = keep
            self.view.set_pixmap(pm, keep_fit=keep_fit, has_alpha=has_transparency(arr))
            self._decoded_w = int(arr.shape[1])
            if self._meta:
                self.info_panel.set_meta(self._meta, dt)
            self._update_status()
        except Exception as exc:
            self._show_error(self._source.path, f"{type(exc).__name__}: {exc}")
        finally:
            QApplication.restoreOverrideCursor()

    def _close_source(self) -> None:
        if self._source:
            try:
                self._source.close()
            except Exception:
                pass
        self._source = None

    # ================= 视图动作 ========================================
    def _fit(self) -> None:
        if not self.view.has_image():
            return
        # 从 1:1 退回适应窗口时，把全分辨率解码结果换成降采样版，
        # 否则 27Mpx 图的 100MB 纹理会一直挂在 QPixmap 里。
        if self._meta and self._decoded_w > self._target_width() * 1.15:
            self._reload(self._target_width(), keep_fit=True)
            return
        self.view.fit_to_window()

    def _actual(self) -> None:
        if not self.view.has_image():
            return
        need_full = self._meta and self._decoded_w < self._meta.width * 0.95
        if need_full:
            ok, reason = self._full_res_allowed()
            if not ok:
                # 超过安全阈值：保持当前的视口解码结果，只把缩放到 1:1
                # （相当于放大已有像素，仍可逐屏平移查看，不会爆内存）
                self.view.actual_size()
                self._show_too_large(reason)
                return
            self._reload(None, keep_fit=False)   # 1:1 需要全分辨率
        self.view.actual_size()

    def toggle_fit_actual(self) -> None:
        if not self.view.has_image():
            return
        if self.view.is_fit_mode() or self.view.transform().m11() < 0.98:
            self._actual()
        else:
            self._fit()

    def toggle_fullscreen(self) -> None:
        if self._fullscreen:
            self._restore_chrome()
            self.showNormal()
            if self._normal_state is not None:
                self.setWindowState(self._normal_state)
            self._fullscreen = False
        else:
            self._normal_state = self.windowState()
            self._hide_chrome()
            self.showFullScreen()
            self._fullscreen = True
        # 全屏切换是异步的：让布局先跑一轮，再按新视口重算适应缩放
        QApplication.processEvents()
        self.view.refit_if_fit()

    def _hide_chrome(self) -> None:
        self._toolbar.setVisible(False)
        self.menuBar().setVisible(False)
        self.statusBar().setVisible(False)
        self.file_panel.setVisible(False)
        self.info_panel.setVisible(False)

    def _restore_chrome(self) -> None:
        self._toolbar.setVisible(True)
        self.menuBar().setVisible(True)
        self.statusBar().setVisible(True)
        self.file_panel.setVisible(True)
        self.info_panel.setVisible(True)

    def _toggle_checker(self, on: bool) -> None:
        self.view.set_checkerboard(on)

    def _toggle_icc(self, on: bool) -> None:
        """切换色彩管理：立刻按新设置重解当前图。"""
        s = settings()
        s.set("icc_enabled", bool(on))
        s.save()
        # 目标空间缓存可能因设置变化而失效
        self._target_cs = None
        if self._source:
            self._reload(self._target_width(), keep_fit=True)

    # ================= 导出 ============================================
    def _export(self, scope: str = "current") -> None:
        from .export_dialog import ExportDialog

        if scope == "current":
            cur = self._meta.path if self._meta else self.file_panel.current_path()
            if not cur:
                QMessageBox.information(self, "导出", "当前没有打开的文件。")
                return
            files = [cur]
        else:
            folder = self.file_panel.folder()
            if not folder:
                QMessageBox.information(self, "批量导出", "请先打开一个文件夹。")
                return
            files = self.file_panel.paths()
            if not files:
                QMessageBox.information(self, "批量导出", "这个文件夹里没有可识别的文件。")
                return

        dlg = ExportDialog(files, self)
        dlg.exec()

    # ================= 文件关联（设为默认看图程序）===================
    def _open_settings(self) -> None:
        """打开设置（目前只有镜像列表编辑器）。"""
        from .settings_dialog import MirrorListDialog
        s = settings()
        dlg = MirrorListDialog(s.get("update_mirrors", "") or "", self)
        if dlg.exec() == MirrorListDialog.DialogCode.Accepted:
            s.set("update_mirrors", dlg.value())
            s.save()
            self._notify(f"设置已保存：{dlg.summary()}")

    def _set_default_app(self) -> None:
        """把 Lumen 关联为图片 / DICOM / RAW 的打开方式。

        Windows 出于安全设计**不允许程序静默抢走"默认应用"**：
        ``UserChoice`` 键由系统独占管理，程序写入会被拒绝并**反复弹窗**
        （踩过这个坑，曾导致 70+ 次弹窗、用户只能重启电脑）。
        所以这里只做安全且有效的部分：
        1. 写扩展名 → Lumen 专属 ProgID（双击就走 Lumen，"打开方式"里也有）；
        2. 打开「设置 → 默认应用」引导用户点一下，那一步必须由人完成。
        """
        from ..core import assoc

        if not assoc.is_installed():
            QMessageBox.information(
                self, "设为默认看图程序",
                "当前是源码运行，无法注册文件关联。\n\n"
                "请先安装打包版（Releases 里的 setup.exe），"
                "安装时勾选「关联图片与 DICOM 文件」即可。")
            return

        try:
            ok, errors = assoc.register()
        except Exception as exc:
            QMessageBox.warning(self, "注册失败", str(exc))
            return

        if ok <= 0:
            msg = "\n".join(errors) or "没有扩展名注册成功。"
            QMessageBox.warning(self, "注册失败", msg)
            return

        assoc.open_default_apps()
        QMessageBox.information(
            self, "已注册",
            f"已把 {ok} 种格式关联到 Lumen：\n"
            "· 图片（JPG / PNG / BMP / WebP / TIFF / GIF / SVG …）\n"
            "· DICOM（.dcm / .dicom / .ima）\n"
            "· 相机 RAW（CR2 / CR3 / NEF / ARW / DNG …）\n\n"
            "已打开「默认应用」设置页。\n\n"
            "Windows 不允许程序静默抢占默认应用（防恶意软件的设计），"
            "需要你在那一页点一下「Lumen 流明」→「 设为默认值」。\n\n"
            "在此之前，双击这些文件已经会走 Lumen。")

    # ================= 抠图 ============================================
    def _cutout(self) -> None:
        """抠图编辑器：自动抠纯色背景 + 手工修边。

        取的是**原始全分辨率像素**，不是屏幕上降采样过的 —— 抠图要在
        原始数据上做边界判定，缩放后的像素会让容差失去意义。
        """
        from .cutout_dialog import CutoutDialog

        if not self._source or not self._meta:
            QMessageBox.information(self, "自动抠图", "请先打开一张位图。")
            return
        if self._meta.channels not in (1, 3, 4):
            QMessageBox.information(
                self, "自动抠图",
                f"当前是 {self._meta.format}（{self._meta.channels} 通道），"
                "只有位图（灰度 / RGB / RGBA）能做纯色背景抠图。")
            return

        try:
            # 位深不是 8bit 的先归一化到 8bit：抠图是显示语义
            arr = self._source.read(self._frame, None)
        except Exception as exc:
            QMessageBox.warning(self, "无法读取像素", str(exc))
            return

        import numpy as np
        from ..core.convert import auto_normalize
        if arr.dtype != np.uint8:
            arr = auto_normalize(arr)
        if arr.ndim == 3 and arr.shape[2] == 4:
            arr = arr[:, :, :3]
        if arr.ndim == 3 and arr.shape[2] == 1:
            arr = arr[:, :, 0]
        if arr.ndim != 2 and arr.ndim != 3:
            QMessageBox.information(self, "自动抠图", "这张图的通道数不支持抠图。")
            return

        dlg = CutoutDialog(np.ascontiguousarray(arr), self,
                            self._meta.path.name)
        dlg.exec()

    def _on_scale(self, pct: float) -> None:
        self._lbl_zoom.setText(f"{pct:.0f}%")

    # ================= 状态 / 提示 =====================================
    def _update_title(self) -> None:
        if self._meta:
            name = self._meta.path.name
            self.setWindowTitle(f"{name} — {self._meta.describe()} — Lumen 流明")
        else:
            self.setWindowTitle("Lumen 流明")

    def _update_status(self) -> None:
        if not self._meta:
            self._lbl_info.setText("")
            return
        m = self._meta
        parts = [m.path.name, m.format, m.describe()]
        if m.size_bytes:
            parts.append(human_size(m.size_bytes))
        if m.frames > 1:
            parts.append(f"帧 {self._frame + 1}/{m.frames}")
        mem = _mem_mb()
        if mem:
            parts.append(f"内存 {mem:.0f} MB")
        self._lbl_info.setText("　·　".join(parts))

    def _show_hint(self) -> None:
        # StackAll 模式下 current widget 才在最上层；ImageView 的
        # drawBackground 画满不透明底色，不切 current 就会被它盖住。
        self._stack.setCurrentWidget(self._hint)
        self._hint.show()
        self._hint.raise_()

    def _show_welcome(self, msg: str = "") -> None:
        text = msg or (
            "<div style='color:#8a9099;font-size:14px;line-height:1.8'>"
            "<b style='font-size:22px;color:#c8ccd4'>Lumen 流明</b><br><br>"
            "拖入文件或文件夹 · Ctrl+O 打开文件 · Ctrl+Shift+O 打开文件夹<br>"
            "滚轮缩放 · 双击切换适应/1:1 · 方向键翻页 · F11 全屏<br><br>"
            "<span style='color:#5f656e'>DICOM · 相机 RAW · JPEG/PNG/TIFF/WebP</span></div>"
        )
        self._hint.setText(text)
        self._show_hint()

    def _hide_hint(self) -> None:
        self._hint.hide()
        self._stack.setCurrentWidget(self.view)

    def _show_error(self, path: Path, msg: str, kind: str = "无法显示") -> None:
        self.view.clear()
        self.info_panel.set_meta(None)
        self._meta = None
        self._lbl_zoom.setText("—")
        self.setWindowTitle(f"{path.name} — Lumen 流明")
        # 标题居中，正文/JSON 模板左对齐 —— 否则多行模板会被逐行居中，很难照抄
        body = html.escape(msg).replace("\n", "<br>")
        self._hint.setText(
            f"<div style='color:#a8adb6;font-size:13px;line-height:1.7'>"
            f"<div align='center'><b style='color:#e06c75;font-size:15px'>{kind}</b>"
            f"<br><br><span style='color:#c8ccd4'>{html.escape(path.name)}</span></div>"
            f"<br><div align='left' style='color:#c8ccd4'>{body}</div></div>"
        )
        self._show_hint()
        self._lbl_info.setText(f"{path.name}　·　{kind}")

    # ================= 系统托盘 ========================================
    def _setup_tray(self) -> None:
        """建立托盘图标（默认关闭）。

        默认**不建托盘**：Lumen 要当系统看图程序用，用户按 X 就该退出，
        而不是缩到通知区让人找不到进程、还多占一份内存。
        需要时可在设置里开 show_tray_icon。
        """
        if self._tray is not None:
            return
        if not settings().get("show_tray_icon", False):
            return
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        if self._app_icon is None:
            return

        tray = QSystemTrayIcon(self._app_icon, self)
        tray.setToolTip("Lumen 流明")

        menu = QMenu(self)
        act_show = menu.addAction("显示主窗口")
        act_show.triggered.connect(self._restore_from_tray)
        menu.addSeparator()
        act_open = menu.addAction("打开文件…")
        act_open.triggered.connect(self._tray_open_file)
        act_open_dir = menu.addAction("打开文件夹…")
        act_open_dir.triggered.connect(self._tray_open_folder)
        menu.addSeparator()
        act_quit = menu.addAction("退出")
        act_quit.triggered.connect(self.quit_app)
        tray.setContextMenu(menu)
        # 菜单要留住引用，否则会被回收
        self._tray_menu = menu

        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self._tray = tray

    def _on_tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger,
                      QSystemTrayIcon.ActivationReason.DoubleClick):
            if self.isVisible() and not self.isMinimized():
                self.hide()
            else:
                self._restore_from_tray()

    def _restore_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()
        if self._fullscreen:
            self.showFullScreen()

    def open_paths(self, paths: list) -> None:
        """批量打开（供单实例转发、多文件拖拽等调用）。"""
        files = [Path(p) for p in paths if Path(p).exists()]
        if not files:
            return
        # 已经有浏览会话时，不覆盖它：新请求放进新窗口
        if self.file_panel.folder() is not None:
            self.open_paths_in_new_window(paths)
            return
        if len(files) == 1:
            self.open_path(files[0])
            return
        parents = {f.parent for f in files}
        if len(parents) == 1:
            self.open_path(files[0])
            self._notify(f"已载入 {len(files)} 个文件（同目录）")
        else:
            self.open_path(files[0])
            self._notify(
                f"收到 {len(files)} 个来自不同文件夹的文件，已打开第一个。\n"
                "文件列表按文件夹组织，建议放在同一目录再整批浏览。")

    def _tray_open_file(self) -> None:
        self._restore_from_tray()
        self.open_file_dialog()

    def _tray_open_folder(self) -> None:
        self._restore_from_tray()
        self.open_folder_dialog()

    def _notify_minimized_to_tray(self) -> None:
        """第一次最小化时提示一次"已缩到托盘"，之后不再打扰。"""
        if self._tray is None or self._tray_hint_shown:
            return
        self._tray_hint_shown = True
        try:
            self._tray.showMessage(
                "Lumen 仍在运行",
                "已最小化到系统托盘，点击托盘图标即可重新打开。",
                QSystemTrayIcon.MessageIcon.Information,
                4000,
            )
        except Exception:
            pass
        try:
            settings().set("tray_hint_shown", True)
        except Exception:
            pass

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        # 最小化只在**开了托盘**时才提示；默认没有托盘，缩到任务栏就是标准行为，
        # 不该弹气泡打扰用户。
        if event.type() == QEvent.Type.WindowStateChange:
            if self.isMinimized() and self._tray is not None:
                self._notify_minimized_to_tray()

    def quit_app(self) -> None:
        """真正退出（托盘菜单用）。区别于 close()，后者按设置可能只是隐藏。"""
        self._quitting = True
        if self._is_primary:
            self._close_child_windows()
        if self._tray is not None:
            self._tray.hide()
            self._tray = None
        # 释放单实例通道，否则下次启动会撞上残留 socket
        g = getattr(self, "_single_guard", None)
        if g is not None:
            try:
                g.close()
            except Exception:
                pass
        self._close_source()
        self._save_geometry()
        QApplication.quit()

    # ================= 窗口事件 ========================================
    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            if self._fullscreen:
                self.toggle_fullscreen()
            else:
                self.close()
            event.accept()
            return
        super().keyPressEvent(event)

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        """支持拖入多个文件。

        以前只取 urls[0]，拖 10 张进去只开 1 张，其余静默丢弃 ——
        用户会以为软件坏了。现在的语义：
        - 单个目录 → 打开该目录
        - 单/多文件 → 若都在同一目录，打开并定位到第一个被拖的；
          来自不同目录时，退化为只打开第一个（列表模型不适合跨目录混合）
        """
        urls = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        paths = [Path(u) for u in urls if u]
        if not paths:
            return
        event.acceptProposedAction()
        # 拖入内容时，若当前窗口已打开某个文件夹，新内容另开窗口，
        # 不把正在浏览的图片列表冲掉。
        if self.file_panel.folder() is not None:
            self.open_paths_in_new_window(paths)
            return

        dirs = [p for p in paths if p.is_dir()]
        if dirs:
            self.open_path(dirs[0])
            return

        files = [p for p in paths if p.is_file()]
        if not files:
            return
        if len(files) == 1:
            self.open_path(files[0])
            return

        parents = {f.parent for f in files}
        if len(parents) == 1:
            # 同一目录：整批进列表，定位到第一个
            self.open_path(files[0])
            self._notify(f"已载入 {len(files)} 个文件（同目录），从第一个开始浏览")
        else:
            # 跨目录：列表模型只表达单目录，只开第一个并说明原因
            self.open_path(files[0])
            self._notify(
                f"拖入了 {len(files)} 个来自不同文件夹的文件。\n"
                "文件列表按文件夹组织，已打开第一个；"
                "建议把它们放进同一目录再整批浏览。")

    def _notify(self, text: str) -> None:
        if self._tray is not None:
            try:
                self._tray.showMessage("Lumen", text,
                                       QSystemTrayIcon.MessageIcon.Information, 4000)
                return
            except Exception:
                pass
        self.statusBar().showMessage(text.replace("\n", " "), 6000)

    def closeEvent(self, event) -> None:
        # 默认：**点 X 直接退出程序**。Lumen 要当系统看图程序，
        # 用户按 X 就该关掉；缩到托盘反而让人找不到进程。
        # 想保留托盘行为可在设置里开 close_to_tray / show_tray_icon。
        if (self._tray is not None and not self._quitting
                and settings().get("close_to_tray", False)):
            event.ignore()
            self.hide()
            self._notify_minimized_to_tray()
            return
        self._close_source()
        self._save_geometry()
        # 真正退出时释放单实例通道（只由首领窗口负责）
        if self._is_primary:
            self._close_child_windows()
            g = getattr(self, "_single_guard", None)
            if g is not None:
                try:
                    g.close()
                except Exception:
                    pass
        super().closeEvent(event)

    def _restore_geometry(self) -> None:
        try:
            s = QSettings("Lumen", "Lumen")
            g = s.value("window/geometry")
            if g:
                self.restoreGeometry(g)
            sp = s.value("window/splitter")
            if sp:
                self._splitter.restoreState(sp)
        except Exception:
            pass

    def _save_geometry(self) -> None:
        try:
            s = QSettings("Lumen", "Lumen")
            s.setValue("window/geometry", self.saveGeometry())
            s.setValue("window/splitter", self._splitter.saveState())
        except Exception:
            pass

    def _about(self) -> None:
        from .. import APP_VERSION_DISPLAY
        from ..core import updater
        kind = "安装版" if updater.detect_install_kind() == "installed" else "免安装版"
        QMessageBox.about(
            self,
            "关于 Lumen",
            f"<b>Lumen 流明</b> {APP_VERSION_DISPLAY}<br><br>"
            "轻量看图器：DICOM / 相机 RAW / 常见位图<br>"
            "PySide6 · 视口驱动解码 · 16bit 直通显示<br><br>"
            f"<span style='color:#888'>{kind}　·　"
            f"{updater.current_platform()} {updater.current_arch()}<br>"
            "https://github.com/leirui2/lumen</span>",
        )

    # ================= 更新 ============================================
    def _check_update(self) -> None:
        from .update_dialog import UpdateDialog
        dlg = UpdateDialog(self, auto_check=True)
        dlg.exec()

    def _silent_update_check(self) -> None:
        """启动后台静默检查。有新版本才提示，失败完全静默。

        不阻塞界面：用 QTimer 延后 3 秒再发起，避免拖慢启动。
        """
        from PySide6.QtCore import QTimer
        try:
            from ..config import settings
            if not settings().get("check_update_on_start", True):
                return
        except Exception:
            pass
        QTimer.singleShot(3000, self._do_silent_check)

    def _do_silent_check(self) -> None:
        from PySide6.QtCore import QThread
        from ..core import updater
        from .. import __version__

        try:
            from ..config import settings
            skipped = settings().get("skipped_version", "")
        except Exception:
            skipped = ""

        class _W(QObject):
            done = Signal(object, object)

            def run(self_inner) -> None:
                try:
                    self_inner.done.emit(
                        updater.fetch_latest(__version__, include_prerelease=True),
                        None)
                except Exception as exc:              # noqa: BLE001
                    self_inner.done.emit(None, exc)

        thread = QThread(self)
        worker = _W()
        worker.moveToThread(thread)
        thread.started.connect(worker.run)

        def on_done(rel, err):
            thread.quit()
            thread.wait(2000)
            if err is not None or rel is None:
                return
            if skipped and skipped == rel.version:
                return
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Information)
            box.setWindowTitle("有新版本")
            box.setText(f"Lumen 发现新版本 <b>{rel.version}</b>。")
            box.setInformativeText("现在就查看更新内容并下载吗？")
            btn_now = box.addButton("立即查看", QMessageBox.ButtonRole.AcceptRole)
            btn_skip = box.addButton("跳过这个版本", QMessageBox.ButtonRole.ActionRole)
            box.addButton("以后再说", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() is btn_now:
                self._check_update()
            elif box.clickedButton() is btn_skip:
                try:
                    from ..config import settings
                    s = settings()
                    s.set("skipped_version", rel.version)
                    s.save()
                except Exception:
                    pass

        worker.done.connect(on_done)
        self._update_thread = thread
        self._update_worker = worker
        thread.start()
