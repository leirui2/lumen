"""直方图面板控件（P1-4）。

画的是"当前显示数组"的 256 级灰度分布（纵轴取 log1p，否则工业 DR
的大面积暗背景会把峰值拉成一堵墙，尾部细节全看不见）。
纯绘制控件：数据来自 ``core.histogram.histogram_counts``，不碰解码。
"""

from __future__ import annotations

import numpy as np
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from ..core.histogram import histogram_counts


class HistogramWidget(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._hist = np.zeros(256, dtype=np.int64)
        self._empty = True
        self.setObjectName("histogram")
        self.setMinimumHeight(84)
        self.setMaximumHeight(132)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Preferred)
        self.setToolTip("显示灰度分布（纵轴对数缩放），调窗时实时更新")

    # ---- 数据 ----------------------------------------------------------
    def clear(self) -> None:
        self._hist = np.zeros(256, dtype=np.int64)
        self._empty = True
        self.update()

    def set_array(self, arr) -> None:
        """接受显示用的 uint8 数组（灰度/RGB/RGBA）；None 清空。"""
        if arr is None:
            self.clear()
            return
        try:
            self.set_hist(histogram_counts(arr))
        except Exception:
            self.clear()

    def set_hist(self, hist) -> None:
        h = np.asarray(hist, dtype=np.int64).ravel()
        if h.size != 256:
            padded = np.zeros(256, dtype=np.int64)
            n = min(256, h.size)
            padded[:n] = h[:n]
            h = padded
        self._hist = np.maximum(h, 0)
        self._empty = int(self._hist.sum()) == 0
        self.update()

    def hist(self) -> np.ndarray:
        return self._hist

    def is_empty(self) -> bool:
        return self._empty

    # ---- 绘制 ----------------------------------------------------------
    def paintEvent(self, event) -> None:
        p = QPainter(self)
        r = self.rect()
        p.fillRect(r, QColor("#17191d"))
        p.setPen(QPen(QColor("#2a2d33"), 1))
        p.drawRect(r.adjusted(0, 0, -1, -1))
        if self._empty or r.width() <= 6 or r.height() <= 6:
            p.end()
            return

        v = np.log1p(self._hist.astype(np.float64))
        vmax = float(v.max()) or 1.0
        plot = QRectF(1.0, 1.0, float(r.width() - 2), float(r.height() - 2))
        cols = max(1, int(plot.width()))
        n = 256
        if cols >= n:
            heights = (v / vmax).astype(np.float64)
        else:
            # 控件比 256px 窄时按列聚合取最大值，避免只画了前几列
            edges = np.linspace(0, n, cols + 1).astype(int)
            heights = np.array([
                float(v[edges[i]:max(edges[i] + 1, edges[i + 1])].max())
                for i in range(cols)
            ], dtype=np.float64) / vmax

        k = len(heights)
        drawable = max(1.0, plot.height() - 2.0)
        path = QPainterPath()
        path.moveTo(plot.left(), plot.bottom())
        for i, hv in enumerate(heights):
            x = plot.left() + i * (plot.width() / k)
            y = plot.bottom() - float(hv) * drawable
            path.lineTo(x, y)
        path.lineTo(plot.right(), plot.bottom())
        path.closeSubpath()
        p.fillPath(path, QColor(61, 139, 253, 92))
        p.setPen(QPen(QColor("#3d8bfd"), 1))
        for i, hv in enumerate(heights):
            x0 = plot.left() + i * (plot.width() / k)
            x1 = plot.left() + (i + 1) * (plot.width() / k)
            y = plot.bottom() - float(hv) * drawable
            p.drawLine(int(x0), int(y), int(min(x1, plot.right())), int(y))
        p.end()
