from __future__ import annotations

"""右侧信息面板：文件属性 / 图像属性 / 格式专属元数据（DICOM tag、RAW 机型、EXIF）。"""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHeaderView, QLabel, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget

from ..core.source import ImageMeta


def human_size(n: int) -> str:
    if n <= 0:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB"]
    f = float(n)
    i = 0
    while f >= 1024 and i < len(units) - 1:
        f /= 1024.0
        i += 1
    return f"{f:.2f} {units[i]}" if i else f"{n} B"


class InfoPanel(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._title = QLabel("信息")
        self._title.setObjectName("title")
        self._tree = QTreeWidget()
        self._tree.setColumnCount(2)
        self._tree.setHeaderLabels(["属性", "值"])
        self._tree.setRootIsDecorated(True)
        self._tree.setAlternatingRowColors(False)
        self._tree.setWordWrap(True)
        self._tree.setTextElideMode(Qt.TextElideMode.ElideRight)
        # 属性名（尤其 "患者姓名 [PatientName]" 这种）会把值列挤没，
        # 所以固定第一列宽度并让值列吃掉余量。
        self._tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self._tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._tree.setColumnWidth(0, 132)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(4)
        lay.addWidget(self._title)
        lay.addWidget(self._tree, 1)
        self.setMinimumWidth(220)

    def clear(self) -> None:
        self._tree.clear()

    def set_meta(self, meta: ImageMeta | None, load_ms: float | None = None) -> None:
        self._tree.clear()
        if meta is None:
            self._title.setText("信息")
            return
        self._title.setText(meta.format)

        f = self._group("文件")
        self._row(f, "文件名", meta.path.name)
        self._row(f, "路径", str(meta.path.parent))
        self._row(f, "大小", human_size(meta.size_bytes))
        self._row(f, "扩展名", meta.path.suffix.lower() or "(无)")

        i = self._group("图像")
        self._row(i, "格式", meta.format)
        self._row(i, "尺寸", f"{meta.width} × {meta.height}")
        self._row(i, "像素数", f"{meta.pixels:,} ({meta.megapixels:.2f} MP)")
        self._row(i, "位深", f"{meta.bit_depth} bit / 通道")
        self._row(i, "通道", str(meta.channels))
        self._row(i, "数据类型", meta.dtype)
        if meta.frames > 1:
            self._row(i, "帧数", str(meta.frames))
        if meta.compressed is not None:
            self._row(i, "压缩", "是" if meta.compressed else "否")
        if load_ms is not None:
            self._row(i, "解码耗时", f"{load_ms:.0f} ms")

        extra = {k: v for k, v in (meta.extra or {}).items() if v not in (None, "", "None")}
        if extra:
            g = self._group("元数据")
            for k, v in extra.items():
                self._row(g, k, str(v))

    # ---- 小工具 --------------------------------------------------------
    def _group(self, title: str) -> QTreeWidgetItem:
        it = QTreeWidgetItem([title, ""])
        it.setFirstColumnSpanned(True)
        font = it.font(0)
        font.setBold(True)
        it.setFont(0, font)
        it.setForeground(0, Qt.GlobalColor.lightGray)
        self._tree.addTopLevelItem(it)
        it.setExpanded(True)
        return it

    def _row(self, parent: QTreeWidgetItem, key: str, value: str) -> None:
        child = QTreeWidgetItem([key, value])
        child.setToolTip(1, value)
        parent.addChild(child)
