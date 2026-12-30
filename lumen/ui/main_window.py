from __future__ import annotations

"""主窗口：把 FilePanel / ImageView / InfoPanel 串起来，负责文件流转与错误兜底。"""

import html
import time
from collections import deque
from pathlib import Path

from PySide6.QtCore import (QEvent, QObject, QRunnable, QSettings, QSize,
                            QThreadPool, QTimer, Qt, Signal)
from PySide6.QtGui import QAction, QActionGroup, QGuiApplication, QKeySequence, QPixmap
from PySide6.QtWidgets import (QApplication, QFileDialog, QLabel, QMainWindow,
                               QMenu, QMessageBox, QSpinBox, QSplitter,
                               QStackedLayout, QSystemTrayIcon, QToolButton,
                               QWidget)

from ..config import (add_recent_folder, clear_recent_folders,
                      recent_folders, settings)
from ..core.bareraw import BareRawSource, RawGeometryRequired
from ..core.colormap import COLORMAP_LABELS
from ..core.convert import has_transparency, to_qimage
from ..core.errors import (DecoderUnavailable, LumenError, friendly_error)
from ..core.frames import FrameWindow, PlaybackState, prefetch_order
from ..core.measure import compute_measurement
from ..core.registry import ALL_EXT, open_source
from ..core.source import ImageSource
from .file_panel import FilePanel
from .image_view import ImageView
from .info_panel import InfoPanel, human_size
from .theme import DARK_QSS


class _PrefetchSignals(QObject):
    done = Signal(int, int, object)      # epoch, index, array | None


_PREFETCH_SIGNALS = _PrefetchSignals()


class _FramePrefetchTask(QRunnable):
    """后台预读一帧并渲染成显示数组（worker 线程不碰任何 Qt 控件）。"""

    def __init__(self, epoch: int, index: int, render_fn) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._epoch = int(epoch)
        self._index = int(index)
        self._fn = render_fn

    def run(self) -> None:
        try:
            arr = self._fn()
        except Exception:
            arr = None
        _PREFETCH_SIGNALS.done.emit(self._epoch, self._index, arr)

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
        self._raw_override: dict | None = None   # 当前裸 RAW 在对话框确认的参数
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

        # ---- 显示状态 / 伪彩 / 测量 / 播放预读 ----
        self._display_arr = None          # 当前显示的 uint8 数组
        self._win_current: tuple[float, float] | None = None
        self._win_state = None
        self._color_note = ""
        try:
            _cm = str(settings().get("colormap", "gray") or "gray")
        except Exception:
            _cm = "gray"
        self._colormap = _cm if _cm in COLORMAP_LABELS else "gray"
        self._voi_lut: int | None = None
        self._last_measure = None
        self._measure_kind: str | None = None
        self._prefetch_source: ImageSource | None = None
        self._frame_cache = FrameWindow()
        self._play_state: PlaybackState | None = None
        self._prefetch_epoch = 0
        self._prefetch_inflight: set[int] = set()
        self._prefetch_queue: deque[int] = deque()
        self._prefetch_width = 0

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
        self.view.measureCompleted.connect(self._on_measure_completed)
        self.file_panel.currentChanged.connect(self._on_list_current)
        self.file_panel.fileActivated.connect(self.open_path)

        # ---- 多帧播放定时器 / 预读线程池 ----
        self._play_timer = QTimer(self)
        self._play_timer.timeout.connect(self._on_play_tick)
        self._prefetch_timer = QTimer(self)
        self._prefetch_timer.setInterval(0)
        self._prefetch_timer.timeout.connect(self._pump_prefetch)
        self._prefetch_pool = QThreadPool(self)
        self._prefetch_pool.setMaxThreadCount(1)
        _PREFETCH_SIGNALS.done.connect(
            self._on_prefetch_done, Qt.ConnectionType.QueuedConnection)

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
        self.act_raw_options = self._act("RAW 解码选项…", self._open_raw_options, None,
                                         "相机 RAW 的 demosaic 算法与半尺寸开关")
        self.act_raw_params = self._act("RAW 参数…", self._open_raw_params, None,
                                        "查看 / 修改当前裸 RAW 的宽高、位深、字节序与文件头偏移")

        # ---- 多帧播放（P0-2）----
        self.act_play = self._act("播放序列", self._toggle_play, "Space",
                                  "多帧序列播放 / 暂停（空格）")
        self.act_play.setShortcutContext(Qt.ShortcutContext.ApplicationShortcut)
        self.act_play.setEnabled(False)

        # ---- 测量工具（P1-1）----
        self.act_measure_len = self._act(
            "长度测量", lambda checked=False: self._on_measure_action("length", checked),
            "M", "左键拖动测量长度；Esc 退出")
        self.act_measure_angle = self._act(
            "角度测量", lambda checked=False: self._on_measure_action("angle", checked),
            "Shift+M", "依次点 3 个点测量夹角（第 2 个是顶点）；Esc 退出")
        self.act_measure_rect = self._act(
            "矩形 ROI", lambda checked=False: self._on_measure_action("rect", checked),
            "Ctrl+M", "左键拖出矩形，统计均值/标准差/面积；Esc 退出")
        self._measure_group = QActionGroup(self)
        self._measure_group.setExclusive(False)
        for a in (self.act_measure_len, self.act_measure_angle, self.act_measure_rect):
            a.setCheckable(True)
            a.setShortcutContext(Qt.ShortcutContext.ApplicationShortcut)
            self._measure_group.addAction(a)
        self.act_measure_clear = self._act(
            "清除测量", self._clear_measures, "Ctrl+Shift+M", "清除当前图的全部测量标注")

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
        # 伪彩 / DICOM VOI LUT 子菜单（P1-2），内容随当前文件重建
        self._cmap_menu = m_view.addMenu("伪彩")
        m_view.addSeparator()
        m_view.addAction(self.act_cutout)
        self._rebuild_colormap_menu()
        m_frame = mb.addMenu("序列(&S)")
        m_frame.addAction(self.act_prev_frame)
        m_frame.addAction(self.act_next_frame)
        m_frame.addSeparator()
        m_frame.addAction(self.act_play)
        m_tool = mb.addMenu("工具(&T)")
        m_tool.addAction(self.act_measure_len)
        m_tool.addAction(self.act_measure_angle)
        m_tool.addAction(self.act_measure_rect)
        m_tool.addSeparator()
        m_tool.addAction(self.act_measure_clear)
        m_tool.addSeparator()
        m_tool.addAction(self.act_raw_options)
        m_tool.addAction(self.act_raw_params)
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

        # ---- 多帧播放控件（只在多帧文件显示）----
        self._lbl_fps = QLabel("帧率")
        self._lbl_fps.setObjectName("hint")
        self._sp_fps = QSpinBox()
        self._sp_fps.setRange(1, 60)
        self._sp_fps.setSuffix(" fps")
        self._sp_fps.setToolTip("播放帧率（1–60 fps）")
        self._sp_fps.setMinimumWidth(74)
        try:
            _fps = int(round(float(settings().get("playback_fps", 10) or 10)))
        except Exception:
            _fps = 10
        self._sp_fps.blockSignals(True)
        self._sp_fps.setValue(max(1, min(60, _fps)))
        self._sp_fps.blockSignals(False)
        self._sp_fps.valueChanged.connect(self._on_fps_changed)
        self._btn_play = QToolButton()
        self._btn_play.setObjectName("playToggle")
        self._btn_play.setText("▶ 播放")
        self._btn_play.setToolTip("播放 / 暂停多帧序列（空格）")
        self._btn_play.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextOnly)
        self._btn_play.clicked.connect(self._toggle_play)
        for w in (self._lbl_fps, self._sp_fps, self._btn_play):
            w.setVisible(False)
            sb.addPermanentWidget(w)
        self._update_play_ui()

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
        # 手动翻帧时先暂停播放，避免定时器同时抢着前进
        if self._play_state and self._play_state.playing:
            self._stop_playback()
        frames = self._meta.frames
        nxt = max(0, min(frames - 1, self._frame + delta))
        if nxt == self._frame:
            return
        self._goto_frame(nxt)

    # ---- 多帧播放与预读（P0-2）-----------------------------------------
    def _ensure_play_state(self) -> PlaybackState | None:
        if self._meta is None or self._meta.frames <= 1:
            self._play_state = None
            return None
        if self._play_state is None or self._play_state.total != self._meta.frames:
            try:
                fps = float(settings().get("playback_fps", 10) or 10)
            except Exception:
                fps = 10.0
            self._play_state = PlaybackState(self._meta.frames, fps, self._frame)
        self._sync_fps_spin()
        return self._play_state

    def _sync_fps_spin(self) -> None:
        sp = getattr(self, "_sp_fps", None)
        if sp is None:
            return
        fps = int(round(self._play_state.fps)) if self._play_state else 10
        sp.blockSignals(True)
        sp.setValue(max(1, min(60, fps)))
        sp.blockSignals(False)

    def _toggle_play(self) -> None:
        st = self._ensure_play_state()
        if st is None:
            self._notify("当前不是多帧文件，无法播放")
            return
        if st.playing:
            st.pause()
            self._play_timer.stop()
        else:
            st.set_index(self._frame)
            if st.start():
                self._play_timer.start(st.interval_ms())
                self._start_prefetch()
            else:
                self._play_timer.stop()
        self._update_play_ui()

    def _stop_playback(self) -> None:
        timer = getattr(self, "_play_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
        if self._play_state is not None:
            self._play_state.pause()
        if getattr(self, "_btn_play", None) is not None:
            self._update_play_ui()

    def _on_play_tick(self) -> None:
        st = self._play_state
        if st is None or not st.playing:
            self._play_timer.stop()
            return
        idx = st.advance()
        self._goto_frame(idx, from_playback=True)

    def _on_fps_changed(self, value: int) -> None:
        st = self._ensure_play_state()
        if st is not None:
            st.set_fps(float(value))
            if self._play_timer.isActive():
                self._play_timer.setInterval(st.interval_ms())
        try:
            s = settings()
            s.set("playback_fps", float(value))
            s.save()
        except Exception:
            pass

    def _update_play_ui(self) -> None:
        multi = bool(self._meta is not None and self._meta.frames > 1)
        playing = bool(self._play_state is not None and self._play_state.playing)
        btn = getattr(self, "_btn_play", None)
        if btn is not None:
            btn.setVisible(multi)
            self._sp_fps.setVisible(multi)
            self._lbl_fps.setVisible(multi)
            btn.setText("⏸ 暂停" if playing else "▶ 播放")
        act = getattr(self, "act_play", None)
        if act is not None:
            act.setEnabled(multi)
            act.setText("暂停播放" if playing else "播放序列")
            self.act_prev_frame.setEnabled(multi)
            self.act_next_frame.setEnabled(multi)

    def _goto_frame(self, index: int, from_playback: bool = False) -> None:
        """切换到指定帧：优先用 ±32 帧缓存，没有则同步解码并预读。"""
        if self._meta is None or self._source is None:
            return
        index = max(0, min(self._meta.frames - 1, int(index)))
        self._frame = index
        if self._play_state is not None:
            self._play_state.set_index(index)
        self._frame_cache.set_center(index)
        cached = self._frame_cache.get(index)
        if cached is not None:
            self._apply_array(cached, keep_fit=True)
            if not from_playback:
                self.info_panel.set_meta(self._meta, None)
            self._update_status()
        else:
            self._reload(self._target_width(), keep_fit=True)
        self._update_play_ui()
        self._start_prefetch()

    # ---- 预读（后台线程 + 有界窗口）-------------------------------------
    def _invalidate_frame_cache(self) -> None:
        self._prefetch_epoch += 1
        self._prefetch_width = 0
        cache = getattr(self, "_frame_cache", None)
        if cache is not None:
            cache.clear()
        queue = getattr(self, "_prefetch_queue", None)
        if queue is not None:
            queue.clear()
        inflight = getattr(self, "_prefetch_inflight", None)
        if inflight is not None:
            inflight.clear()
        timer = getattr(self, "_prefetch_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
        pool = getattr(self, "_prefetch_pool", None)
        if pool is not None:
            try:
                pool.clear()
            except Exception:
                pass

    def _start_prefetch(self, center: int | None = None) -> None:
        """按当前帧组织 ±32 帧预读；调窗拖拽中不预读。"""
        if (self._source is None or self._meta is None
                or self._meta.frames <= 1 or self._play_state is None):
            return
        center = self._frame if center is None else int(center)
        if center < 0 or center >= self._meta.frames:
            return
        tw = max(256, min(self._target_width(), 4096))
        if self._prefetch_width and self._prefetch_width != tw:
            # 视口宽度变了：旧尺寸的缓存作废
            self._invalidate_frame_cache()
        self._prefetch_width = tw
        self._frame_cache.set_center(center)
        if self._win_state is not None:
            return
        if self._prefetch_source is None:
            try:
                self._prefetch_source = open_source(self._meta.path)
            except Exception:
                self._prefetch_source = None
                return
        order = prefetch_order(center, self._meta.frames, ahead=32, behind=8)
        self._prefetch_queue.clear()
        for i in order:
            if i in self._frame_cache or i in self._prefetch_inflight:
                continue
            self._prefetch_queue.append(i)
        if self._prefetch_queue:
            self._pump_prefetch()

    def _pump_prefetch(self) -> None:
        if self._meta is None or self._prefetch_source is None:
            self._prefetch_timer.stop()
            return
        while self._prefetch_queue and not self._prefetch_inflight:
            idx = self._prefetch_queue.popleft()
            if idx in self._frame_cache or idx == self._frame:
                continue
            self._prefetch_inflight.add(idx)
            epoch = self._prefetch_epoch
            tw = self._prefetch_width or self._target_width()
            opts = self._render_opts()
            source = self._prefetch_source
            cm = opts.get("colormap")
            c = opts.get("center")
            w = opts.get("width")
            voi = opts.get("voi_lut")

            def render(index=idx, _src=source, _tw=tw, _cm=cm,
                       _c=c, _w=w, _v=voi):
                from ..core.dicom import DicomSource
                kw = {}
                if _cm and _cm != "gray":
                    kw["colormap"] = _cm
                if isinstance(_src, DicomSource):
                    if _v is not None:
                        kw["voi_lut"] = _v
                    elif _c is not None and _w is not None:
                        kw["center"] = _c
                        kw["width"] = _w
                return _src.render(index, _tw, **kw)

            self._prefetch_pool.start(_FramePrefetchTask(epoch, idx, render))
        if not self._prefetch_queue:
            self._prefetch_timer.stop()

    def _on_prefetch_done(self, epoch: int, index: int, arr) -> None:
        if epoch != self._prefetch_epoch:
            return                      # 过期结果（换了文件/窗口/尺寸），丢弃
        self._prefetch_inflight.discard(index)
        if arr is not None and self._meta is not None:
            try:
                self._frame_cache.put(index, arr)
            except Exception:
                pass
        self._pump_prefetch()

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
        # 窗变了，预读缓存里的帧是用旧窗渲染的 → 作废；拖完再重建
        self._invalidate_frame_cache()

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
        # 拖拽结束：按新窗重建预读缓存
        self._start_prefetch()

    def _reload_window(self, center: float, width: float) -> None:
        """只重算窗，不重新解码像素 —— 走 DicomSource 内部的单帧缓存。"""
        from ..core.dicom import DicomSource
        if not isinstance(self._source, DicomSource):
            return
        try:
            opts: dict = {"center": center, "width": width}
            if self._colormap and self._colormap != "gray":
                opts["colormap"] = self._colormap
            arr = self._source.render(self._frame, self._target_width(), **opts)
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
            self._display_arr = arr
            try:
                self.info_panel.set_histogram(arr)      # P1-4：调窗实时刷新
            except Exception:
                pass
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
            self._invalidate_frame_cache()
            if base:
                self._reload_window(*base)
            self._start_prefetch()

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

    def _render_opts(self) -> dict:
        """当前生效的显示选项（伪彩 / VOI LUT / 调窗）—— 所有渲染入口共用。"""
        opts: dict = {}
        if self._colormap and self._colormap != "gray":
            opts["colormap"] = self._colormap
        from ..core.dicom import DicomSource
        if isinstance(self._source, DicomSource):
            if self._voi_lut is not None:
                opts["voi_lut"] = self._voi_lut
            elif self._win_current:
                opts["center"], opts["width"] = self._win_current
        return opts

    def _render_current(self, target_w):
        return self._source.render(self._frame, target_w, **self._render_opts())

    def _load_file(self, path: Path, raw_override: dict | None = None) -> None:
        if self._loading:
            return
        self._loading = True
        # 裸 RAW 的参数来源优先级在 BareRawSource 里：override > sidecar >
        # 自描述文件头（IRAW）> 已知规格推断；能确定尺寸就直接打开（不弹框），
        # 只有全都没有时才在下面 except RawGeometryRequired 里弹「RAW 参数」框。
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        t0 = time.perf_counter()
        retry = False
        retry_override: dict | None = None
        try:
            self._stop_playback()
            self._close_source()
            self.view.clear_measures()
            self._exit_measure_mode()
            self._voi_lut = None
            self._win_current = None
            self._win_state = None
            self._last_measure = None
            self._play_state = None
            src = open_source(path, raw_override=raw_override)
            self._source = src
            self._raw_override = dict(raw_override) if raw_override else None
            self._meta = src.meta
            self._frame = 0
            arr = self._render_current(self._target_width())
            dt = (time.perf_counter() - t0) * 1000
            self._apply_array(arr)
            self.info_panel.set_meta(src.meta, dt)
            self._update_title()
            self._hide_hint()
            self._rebuild_colormap_menu()
            self._ensure_play_state()
            self._update_play_ui()
            self._update_status()
            self._start_prefetch()
        except RawGeometryRequired as exc:
            # 未知规格的无头 RAW：弹「RAW 参数」框让用户填 / 确认（仿 ImageJ）
            QApplication.restoreOverrideCursor()
            cfg = self._ask_raw_geometry(path, exc.suggested)
            if cfg is None:
                self._show_error(
                    path,
                    "未确认参数，文件没有打开。\n\n"
                    "这个 .raw 没有可识别的文件头，也没有同名 .raw.json，"
                    "且不在已知规格里，软件无法确定它的宽×高。\n"
                    "重新打开该文件会再次弹出；也可以在对话框里手动填写并点"
                    "「保存参数到 .raw.json」，以后就不再询问。",
                    kind="RAW 参数未确认")
            else:
                retry = True
                retry_override = cfg
        except DecoderUnavailable as exc:
            self._show_error(path, str(exc), kind="缺依赖")
        except LumenError as exc:
            self._show_error(path, str(exc))
        except Exception as exc:  # 兜底：任何解码异常都不许炸窗口
            self._show_error(path, friendly_error(exc))
        finally:
            while QApplication.overrideCursor() is not None:
                QApplication.restoreOverrideCursor()
            self._loading = False
        if retry:
            self._load_file(path, raw_override=retry_override)

    def _ask_raw_geometry(self, path: Path, suggested: dict | None = None,
                          initial: dict | None = None) -> dict | None:
        """弹「RAW 参数」框：展示来源（文件头/描述文件/推断）、可修改与保存 sidecar。

        用户点「确认打开」返回 (width/height/... cfg)；取消/关闭返回 None。
        ``initial`` 非空时用它预填（菜单「RAW 参数…」修改当前打开参数用）。
        """
        from .raw_dialog import RawGeometryDialog
        dlg = RawGeometryDialog(path, suggested, self, initial=initial)
        try:
            if dlg.exec() != RawGeometryDialog.DialogCode.Accepted:
                return None
            return dlg.values()
        finally:
            dlg.deleteLater()

    def _open_raw_params(self) -> None:
        """工具 → RAW 参数…：手动查看 / 修改当前裸 RAW 的宽高、位深、偏移。"""
        if not (isinstance(self._source, BareRawSource) and self._meta is not None):
            self._notify("当前没有打开裸 RAW 文件（.raw / .bin16 / .gray16）。")
            return
        path = self._meta.path
        cur = self._source.config() if hasattr(self._source, "config") else None
        cfg = self._ask_raw_geometry(path, None, initial=cur)
        if cfg is not None:
            self._load_file(path, raw_override=cfg)

    def _apply_array(self, arr, keep_fit: bool = True) -> None:
        self._display_arr = arr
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
        self.view.set_pixmap(pm, keep_fit=keep_fit, has_alpha=has_transparency(arr))
        if self._meta is not None:
            self.view.set_source_size(self._meta.width, self._meta.height)
        self._decoded_w = int(arr.shape[1])
        try:
            self.info_panel.set_histogram(arr)          # P1-4
        except Exception:
            pass

    def _reload(self, target_w: int | None, keep_fit: bool = True) -> None:
        if not self._source:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        t0 = time.perf_counter()
        try:
            arr = self._render_current(target_w)
            dt = (time.perf_counter() - t0) * 1000
            self._apply_array(arr, keep_fit=keep_fit)
            if self._meta:
                self.info_panel.set_meta(self._meta, dt)
            self._update_status()
        except LumenError as exc:
            self._show_error(self._source.path, str(exc))
        except Exception as exc:
            self._show_error(self._source.path, friendly_error(exc))
        finally:
            QApplication.restoreOverrideCursor()

    def _close_source(self) -> None:
        self._stop_playback()
        self._invalidate_frame_cache()
        self._prefetch_source = None
        self._display_arr = None
        if self._source:
            try:
                self._source.close()
            except Exception:
                pass
        self._source = None
        self._raw_override = None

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

    # ================= 伪彩 / VOI LUT（P1-2）=============================
    def _rebuild_colormap_menu(self) -> None:
        menu = getattr(self, "_cmap_menu", None)
        if menu is None:
            return
        menu.clear()
        self._cmap_actions = {}
        for key, label in COLORMAP_LABELS.items():
            a = menu.addAction(label)
            a.setCheckable(True)
            a.setChecked(self._voi_lut is None and key == self._colormap)
            a.triggered.connect(lambda _=False, k=key: self._set_colormap(k))
            self._cmap_actions[key] = a
        luts = []
        from ..core.dicom import DicomSource
        if isinstance(self._source, DicomSource):
            try:
                luts = self._source.voi_luts()
            except Exception:
                luts = []
        if luts:
            menu.addSeparator()
            for i, info in enumerate(luts):
                name = info.get("name") or f"VOI LUT #{i + 1}"
                a = menu.addAction(f"VOI LUT：{name}")
                a.setCheckable(True)
                a.setChecked(self._voi_lut == i)
                a.setToolTip(
                    f"文件自带 VOI LUT：{info.get('entries', 0)} 项，"
                    f"起始值 {info.get('first', 0)}")
                a.triggered.connect(lambda _=False, idx=i: self._set_voi_lut(idx))
        menu.addSeparator()
        a_reset = menu.addAction("恢复默认（灰度 + 文件窗）")
        a_reset.triggered.connect(lambda _=False: self._reset_display_style())

    def _after_display_change(self) -> None:
        self._invalidate_frame_cache()
        self._rebuild_colormap_menu()
        if self._source is not None:
            self._reload(self._target_width(), keep_fit=self.view.is_fit_mode())
            self._start_prefetch()

    def _set_colormap(self, key: str) -> None:
        if key not in COLORMAP_LABELS:
            return
        self._colormap = key
        self._voi_lut = None
        try:
            s = settings()
            s.set("colormap", key)
            s.save()
        except Exception:
            pass
        self._after_display_change()

    def _set_voi_lut(self, index: int) -> None:
        self._voi_lut = int(index)
        self._colormap = "gray"
        try:
            s = settings()
            s.set("colormap", "gray")
            s.save()
        except Exception:
            pass
        self._after_display_change()

    def _reset_display_style(self) -> None:
        self._colormap = "gray"
        self._voi_lut = None
        self._win_current = None
        try:
            s = settings()
            s.set("colormap", "gray")
            s.save()
        except Exception:
            pass
        self._after_display_change()

    # ================= 测量工具（P1-1）===================================
    def _on_measure_action(self, kind: str, checked: bool) -> None:
        if not checked:
            if self.view.measure_tool() == kind:
                self.view.set_measure_tool(None)
                self._measure_kind = None
            return
        if not self._meta or not self.view.has_image():
            self._notify("请先打开一张图片再使用测量工具")
            self._uncheck_measure_actions()
            return
        for a, k in ((self.act_measure_len, "length"),
                     (self.act_measure_angle, "angle"),
                     (self.act_measure_rect, "rect")):
            a.setChecked(k == kind)
        self._measure_kind = kind
        self.view.set_measure_tool(kind)
        tips = {
            "length": "长度测量：按住左键拖动 · Esc 退出",
            "angle": "角度测量：依次点 3 个点（第 2 个是顶点）· Esc 退出",
            "rect": "矩形 ROI：按住左键拖出区域，统计均值/标准差/面积 · Esc 退出",
        }
        self.statusBar().showMessage(tips.get(kind, ""), 6000)

    def _uncheck_measure_actions(self) -> None:
        for a in (getattr(self, "act_measure_len", None),
                  getattr(self, "act_measure_angle", None),
                  getattr(self, "act_measure_rect", None)):
            if a is not None:
                a.setChecked(False)

    def _exit_measure_mode(self) -> None:
        self._measure_kind = None
        self._uncheck_measure_actions()
        try:
            self.view.set_measure_tool(None)
            self.statusBar().clearMessage()
        except Exception:
            pass

    def _clear_measures(self) -> None:
        self.view.clear_measures()
        self._last_measure = None
        self.statusBar().showMessage("已清除测量标注", 3000)

    def _measure_array(self):
        """取 ROI 统计用的原始像素数组 → (arr, source_scale)。"""
        m, src = self._meta, self._source
        if m is None or src is None:
            return None, 1.0
        try:
            limit = int(settings().max_full_pixels)
            if m.pixels <= limit:
                return src.read(self._frame, None), 1.0
            # 超大图不做全量读取（内存红线）：读一份降采样原始值，
            # 面积按 source_scale 折算回源像素
            tw = 1024
            arr = src.read(self._frame, tw)
            scale = float(m.width) / max(1, int(arr.shape[1]))
            return arr, max(1.0, scale)
        except Exception:
            return None, 1.0

    def _on_measure_completed(self, mid: int, kind: str, points) -> None:
        spacing = None
        slope, intercept = 1.0, 0.0
        try:
            if self._source is not None:
                spacing = self._source.pixel_spacing()
                slope, intercept = self._source.value_transform()
        except Exception:
            spacing, slope, intercept = None, 1.0, 0.0

        arr, scale = None, 1.0
        pts = [(float(p[0]), float(p[1])) for p in points]
        if kind == "rect":
            arr, scale = self._measure_array()
            if arr is not None and scale != 1.0:
                pts = [(x / scale, y / scale) for x, y in pts]
        try:
            m = compute_measurement(kind, pts, arr, spacing=spacing,
                                    slope=slope, intercept=intercept,
                                    source_scale=scale)
            label = m.label
        except Exception as exc:
            m = None
            label = f"测量计算失败：{type(exc).__name__}"
        self._last_measure = m
        self.view.set_measure_label(mid, label)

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

        # 当前打开的是裸 RAW 且参数是对话框里确认的：导出沿用同一组参数，
        # 避免导出线程重新 open_source 时推断不到（失败）或按推断值导出错图。
        raw_overrides: dict[str, dict] = {}
        if (isinstance(self._source, BareRawSource) and self._raw_override
                and self._meta is not None):
            raw_overrides[str(self._meta.path)] = dict(self._raw_override)
        dlg = ExportDialog(files, self, raw_overrides=raw_overrides or None)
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

    def _open_raw_options(self) -> None:
        """RAW 解码选项：demosaic 算法 + 半尺寸开关（P1-3）。"""
        from .settings_dialog import RawOptionsDialog
        s = settings()
        dlg = RawOptionsDialog(str(s.get("raw_demosaic", "AHD") or "AHD"),
                               bool(s.get("raw_half_size", False)), self)
        if dlg.exec() == RawOptionsDialog.DialogCode.Accepted:
            algo, half = dlg.values()
            s.set("raw_demosaic", algo)
            s.set("raw_half_size", half)
            s.save()
            self._notify(f"RAW 解码选项已保存：{dlg.summary()}")
            from ..core.raw import CameraRawSource
            if isinstance(self._source, CameraRawSource):
                self._invalidate_frame_cache()
                self._reload(self._target_width(), keep_fit=self.view.is_fit_mode())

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
        self._stop_playback()
        self._play_state = None
        self._invalidate_frame_cache()
        self._display_arr = None
        self._last_measure = None
        self._voi_lut = None
        self._win_current = None
        self._exit_measure_mode()
        self.view.clear()
        self.info_panel.set_meta(None)
        self._meta = None
        self._lbl_zoom.setText("—")
        self.setWindowTitle(f"{path.name} — Lumen 流明")
        self._rebuild_colormap_menu()
        self._update_play_ui()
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
            # 测量模式优先：Esc 先取消正在画的，再退出测量，绝不误关窗口
            if self.view.measure_tool() is not None:
                if not self.view.cancel_measure_draft():
                    self._exit_measure_mode()
                event.accept()
                return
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
        # 后台静默更新检查可能还在跑：先请求退出并短等一下，
        # 避免窗口销毁时 QThread 仍在运行。
        th = getattr(self, "_update_thread", None)
        if th is not None:
            try:
                th.quit()
                th.wait(1500)
            except Exception:
                pass
            self._update_thread = None
            self._update_worker = None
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
        # 必须连到 self 的方法（QObject 槽），AutoConnection 才会排队回主线程。
        # 踩过的坑：原来连的是普通闭包 on_done —— PySide6 对非 QObject 接收者
        # 按直连处理，on_done 实际在 worker 线程里执行，QMessageBox.exec() 在
        # 非 GUI 线程弹模态框；若此时正开着「打开文件夹」下拉菜单，主窗口被
        # 模态机制禁用后没人恢复（WS_DISABLED、无可见弹窗、点什么都只响系统
        # 提示音），只能杀进程。
        worker.done.connect(self._on_silent_check_done)
        self._update_thread = thread
        self._update_worker = worker
        thread.start()

    def _on_silent_check_done(self, rel, err) -> None:
        """静默更新检查的回调（主线程）。"""
        thread = getattr(self, "_update_thread", None)
        if thread is not None:
            thread.quit()
            thread.wait(2000)
            self._update_thread = None
            self._update_worker = None
        if err is not None or rel is None:
            return
        try:
            skipped = settings().get("skipped_version", "")
        except Exception:
            skipped = ""
        if skipped and skipped == rel.version:
            return
        if not self.isVisible() or getattr(self, "_quitting", False):
            return
        # 下拉菜单 / 模态对话框还开着时不弹模态框：会和菜单的弹窗 grab 打架，
        # 把主窗口锁死在禁用状态。等关掉再试。
        if (QApplication.activePopupWidget() is not None
                or QApplication.activeModalWidget() is not None):
            QTimer.singleShot(
                600, lambda r=rel: self._on_silent_check_done(r, None))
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
                s = settings()
                s.set("skipped_version", rel.version)
                s.save()
            except Exception:
                pass
