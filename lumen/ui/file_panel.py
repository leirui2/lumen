from __future__ import annotations

"""左侧文件列表：同目录可识别图像 + 惰性缩略图。

缩略图绝不阻塞 UI：一次定时器 tick 只做有限工作量，慢文件自动让位。
"""

from collections import deque
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, Signal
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


class FilePanel(QWidget):
    fileActivated = Signal(str)     # 双击/回车
    currentChanged = Signal(str)    # 单击

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._folder: Path | None = None
        self._paths: list[Path] = []
        self._queue: deque[tuple[QListWidgetItem, Path]] = deque()
        self._self_change = False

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

        self._timer = QTimer(self)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self._tick)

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

        self._timer.stop()
        self._queue.clear()
        self._list.clear()
        ph = _placeholder_icon()
        for p in entries:
            it = QListWidgetItem(ph, p.name)
            it.setData(_ROLE_PATH, str(p))
            it.setToolTip(f"{p.name}\n{p.parent}")
            self._list.addItem(it)
            self._queue.append((it, p))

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

    # ---- 缩略图批次 ----------------------------------------------------
    def _tick(self) -> None:
        import time
        deadline = time.perf_counter() + 0.008
        while self._queue and time.perf_counter() < deadline:
            item, path = self._queue.popleft()
            icon = self._make_icon(path)
            if icon is not None:
                item.setIcon(icon)
        if not self._queue:
            self._timer.stop()

    def _make_icon(self, path: Path) -> QIcon | None:
        try:
            size = settings().thumb_size
            src = open_source(path)
            try:
                arr = src.thumbnail(size)
            finally:
                src.close()
            if arr is None:
                return None
            from ..core.convert import to_qimage
            qimg, _keep = to_qimage(arr)
            pm = QPixmap.fromImage(qimg)
            if pm.isNull():
                return None
            scaled = pm.scaled(
                QSize(size * 2, size * 2),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            return QIcon(scaled)
        except Exception:
            return None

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
