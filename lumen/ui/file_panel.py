from __future__ import annotations

"""左侧文件列表：同目录可识别图像 + **后台**惰性缩略图。

缩略图为什么要放后台线程（实测）：
    冷缓存 21ms/张（3072² 的 DICOM），几百张图的目录要卡几秒。
    原来在 UI 线程用 QTimer 时间片做，界面全程卡住——翻列表、拖滚动条、
    缩放全都失灵。

线程模型（严格遵守 Qt 规则）：
- **worker 线程只做纯计算**：numpy 解码、SQLite 读写，**不碰任何 QWidget/QPixmap**。
- **所有 Qt 对象操作只在 GUI 线程**：QPixmap 必须在 GUI 线程创建。
- 结果通过信号传回 GUI 线程再转成图标。
- **generation 序号防过期覆盖**：切换文件夹后，上一批还没跑完的任务
  即使回来了也直接丢弃——否则会往新列表的 item 上贴旧目录的图。

SQLite 连接**每线程独立**（`cache.py` 里按线程懒加载），绝不在线程间共享。
"""

import threading
from collections import deque
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QLabel, QListWidget,
                               QListWidgetItem, QVBoxLayout, QWidget)

from ..config import settings
from ..core.registry import is_supported, open_source

_ROLE_PATH = Qt.ItemDataRole.UserRole + 1


def _placeholder_icon(size: int = 48) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(QColor("#2a2d33"))
    p = QPainter(pm)
    p.setPen(QColor("#4a5059"))
    p.drawRect(0, 0, size - 1, size - 1)
    p.end()
    return QIcon(pm)


# ---------------------------------------------------------------- 后台 ----
class _ThumbSignals(QObject):
    done = Signal(int, str, int, int, bytes)      # generation, path, w, h, rgb


# 模块级单例：QRunnable 不是 QObject，不能带信号，所以信号挂在这个
# 独立的 QObject 上。它是线程安全的（信号可以跨线程 emit）。
_THUMB_SIGNALS = _ThumbSignals()


class _ThumbTask(QRunnable):
    """在 worker 线程里生成缩略图的**像素数据**（不含任何 Qt 对象）。

    返回的是 (w, h, RGB888 字节)，由 GUI 线程转成 QIcon。
    """

    def __init__(self, path: Path, size: int, generation: int) -> None:
        super().__init__()
        self.path = path
        self.size = size
        self.generation = generation
        self.setAutoDelete(True)

    def run(self) -> None:
        # 每个 runnable 在 worker 线程里跑，信号是线程安全的
        try:
            w, h, rgb = _produce_thumb_pixels(self.path, self.size)
        except Exception:
            w = h = 0
            rgb = b""
        _THUMB_SIGNALS.done.emit(self.generation, str(self.path), w, h, rgb)


def _produce_thumb_pixels(path: Path, size: int) -> tuple[int, int, bytes]:
    """生成缩略图像素（纯 numpy，不碰 Qt）。

    实测（20 张 3072² DR）：缩略图 38.2ms/张，而元数据只要 1.6ms
    —— 缩略图要真读像素、降采样、套窗，是 15 倍的重活。
    缓存键含 mtime+size，文件改动会自动失效。
    """
    from ..core import cache

    # 先查磁盘缓存
    cached = cache.get_thumb(path, size)
    if cached is not None:
        w, h, raw = cached
        if len(raw) == w * h * 3:
            return w, h, raw

    src = open_source(path)
    try:
        arr = src.thumbnail(size)
    finally:
        src.close()
    if arr is None:
        return 0, 0, b""

    # 统一存成 RGB888，回读最省事
    if arr.ndim == 2:
        rgb = np.repeat(arr[:, :, None], 3, axis=2)
    elif arr.shape[2] == 4:
        rgb = arr[:, :, :3]
    else:
        rgb = arr
    rgb = np.ascontiguousarray(rgb, dtype=np.uint8)
    cache.put_thumb(path, size, rgb.shape[1], rgb.shape[0], rgb.tobytes())
    return int(rgb.shape[1]), int(rgb.shape[0]), rgb.tobytes()


# ---------------------------------------------------------------- 面板 ----
class FilePanel(QWidget):
    fileActivated = Signal(str)     # 双击/回车
    currentChanged = Signal(str)    # 单击

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._folder: Path | None = None
        self._paths: list[Path] = []
        self._queue: deque[tuple[int, Path]] = deque()
        self._self_change = False
        # generation：每次 set_folder 自增。后台任务带回来的结果如果
        # generation 对不上，说明是上一个目录的，直接丢弃。
        self._generation = 0
        self._pending = 0            # 已提交但还没回来的任务数
        self._pool = QThreadPool(self)
        # 缩略图解码是 CPU 密集，线程别太多（会抢 UI 线程）
        self._pool.setMaxThreadCount(max(2, min(4, QThreadPool.globalInstance().maxThreadCount() - 1)))

        self._title = QLabel("文件夹")
        self._title.setObjectName("title")
        self._count = QLabel("")
        self._count.setObjectName("hint")

        self._list = QListWidget()
        self._list.setViewMode(QListWidget.ViewMode.ListMode)
        self._list.setIconSize(QSize(44, 44))
        self._list.setUniformItemSizes(True)
        self._list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._list.setSpacing(1)
        self._list.currentItemChanged.connect(self._on_current)
        self._list.itemDoubleClicked.connect(self._on_double)
        self._list.setToolTip("双击加载；上下键切换")
        self._list.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(4)
        lay.addWidget(self._title)
        lay.addWidget(self._count)
        lay.addWidget(self._list, 1)

        # 结果回 GUI 线程
        _THUMB_SIGNALS.done.connect(self._on_thumb_done,
                                    Qt.ConnectionType.QueuedConnection)

        # 提交任务：每 tick 只提交一批，UI 线程不阻塞
        self._timer = QTimer(self)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self._pump)

    # ---- 外部接口 ------------------------------------------------------
    def set_folder(self, folder: str | Path) -> None:
        folder = Path(folder)
        if not folder.is_dir():
            return
        self._folder = folder
        self._title.setText(folder.name or str(folder))
        self._title.setToolTip(str(folder))

        try:
            entries = sorted(
                (p for p in folder.iterdir() if p.is_file() and is_supported(p)),
                key=lambda p: p.name.lower(),
            )
        except OSError:
            entries = []
        self._paths = entries
        self._count.setText(f"{len(entries)} 个可识别文件")

        # 换目录 → generation 前进，旧的未完成任务结果全部作废
        self._generation += 1
        gen = self._generation

        self._timer.stop()
        self._queue.clear()
        self._list.clear()
        ph = _placeholder_icon()
        for p in entries:
            it = QListWidgetItem(ph, p.name)
            it.setData(_ROLE_PATH, str(p))
            it.setToolTip(f"{p.name}\n{p.parent}")
            self._list.addItem(it)
            self._queue.append((gen, p))

        self._pending = 0
        if entries:
            self._timer.start()

    def select_path(self, path: str | Path) -> None:
        target = str(Path(path))
        for i in range(self._list.count()):
            it = self._list.item(i)
            if it.data(_ROLE_PATH) == target:
                self._self_change = True
                self._list.setCurrentItem(it)
                self._list.scrollToItem(it, QAbstractItemView.ScrollHint.PositionAtCenter)
                self._self_change = False
                return

    def current_path(self) -> Path | None:
        it = self._list.currentItem()
        if not it:
            return None
        p = it.data(_ROLE_PATH)
        return Path(p) if p else None

    def sibling(self, delta: int) -> Path | None:
        """上下切换。返回目标路径，不改变选中（由主窗口决定成功后同步）。"""
        cur = self.current_path()
        if cur is None or not self._paths:
            return None
        try:
            i = self._paths.index(cur)
        except ValueError:
            return None
        j = i + delta
        if 0 <= j < len(self._paths):
            return self._paths[j]
        return None

    def folder(self) -> Path | None:
        return self._folder

    # ---- 缩略图调度 ----------------------------------------------------
    def _pump(self) -> None:
        """把队列里的任务丢给线程池。UI 线程只做"提交"，不等待。"""
        budget = 24          # 一次最多提交 24 个，避免瞬间塞爆队列
        submitted = 0
        while self._queue and submitted < budget:
            gen, path = self._queue.popleft()
            if gen != self._generation:
                continue                      # 过期任务，直接扔
            self._pool.start(_ThumbTask(path, settings().thumb_size, gen))
            self._pending += 1
            submitted += 1
        if not self._queue:
            self._timer.stop()

    def _on_thumb_done(self, generation: int, path: str,
                       w: int, h: int, rgb: bytes) -> None:
        """后台结果回到 GUI 线程。"""
        self._pending = max(0, self._pending - 1)
        if generation != self._generation:
            return                              # 上一个目录的结果，丢弃
        if w <= 0 or h <= 0 or not rgb:
            return
        try:
            icon = self._pixels_to_icon(w, h, rgb)
        except Exception:
            return
        if icon is None:
            return
        item = self._find_item(path)
        if item is not None:
            item.setIcon(icon)

    def _find_item(self, path: str) -> QListWidgetItem | None:
        for i in range(self._list.count()):
            it = self._list.item(i)
            if it.data(_ROLE_PATH) == path:
                return it
        return None

    def _pixels_to_icon(self, w: int, h: int, rgb: bytes) -> QIcon | None:
        """像素 → QIcon。**必须在 GUI 线程调用**（QPixmap 不能跨线程）。"""
        from PySide6.QtGui import QImage
        arr = np.frombuffer(rgb, dtype=np.uint8)
        if arr.size != w * h * 3:
            return None
        arr = arr.reshape(h, w, 3)
        qimg = QImage(arr.data, w, h, w * 3, QImage.Format.Format_RGB888)
        pm = QPixmap.fromImage(qimg)
        if pm.isNull():
            return None
        size = settings().thumb_size
        return QIcon(pm.scaled(
            QSize(size * 2, size * 2),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation))

    def wait_for_thumbs(self, timeout_ms: int = 30000) -> bool:
        """等所有已提交的缩略图任务回来（测试用）。"""
        import time
        deadline = time.perf_counter() + timeout_ms / 1000.0
        while self._pending > 0 and time.perf_counter() < deadline:
            QApplication_process_events()
            time.sleep(0.01)
        return self._pending == 0

    # ---- 公共接口（供 MainWindow 使用，别再摸私有属性）------------------
    def paths(self) -> list[Path]:
        """当前文件夹里的全部可识别文件（按显示顺序）。"""
        return list(self._paths)

    def first_path(self) -> Path | None:
        return self._paths[0] if self._paths else None

    def count(self) -> int:
        return len(self._paths)

    def index_of(self, path: str | Path) -> int:
        try:
            return self._paths.index(Path(path))
        except (ValueError, TypeError):
            return -1

    # ---- 内部槽 --------------------------------------------------------
    def _on_current(self, cur: QListWidgetItem | None, _prev=None) -> None:
        if self._self_change or cur is None:
            return
        p = cur.data(_ROLE_PATH)
        if p:
            self.currentChanged.emit(p)

    def _on_double(self, item: QListWidgetItem) -> None:
        p = item.data(_ROLE_PATH)
        if p:
            self.fileActivated.emit(p)


def QApplication_process_events() -> None:
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance()
    if app is not None:
        app.processEvents()
