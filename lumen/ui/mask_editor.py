"""抠图编辑视图：可缩放/平移 + 掩码手动修边（擦除/恢复）。

设计要点：

1. **编辑的是"掩码"不是像素。** 手动修边只改 alpha 通道，
   RGB 永远是原始像素 → 反复涂抹不会有画质劣化，颜色也永远准确。

2. **视图持有全分辨率掩码**，内部维护一份**降采样预览**（最长边
   PREVIEW_MAX）。这样：
   - 鼠标坐标 → 图像坐标的换算只在一处；
   - 预览重建只处理小图，代价几毫秒；
   - 保存时直接用全分辨率掩码，不需要再算。

3. **只画脏区**：涂抹完只重绘受影响的那一小块预览。

坐标体系（Qt 的坑）：
    QGraphicsView.scene 坐标 = 预览图像像素坐标
    QGraphicsView.viewport 坐标 = 屏幕坐标
    mapToScene(viewport坐标) → 预览坐标
    预览坐标 ÷ 预览缩放比 → 全分辨率图像坐标
"""

from __future__ import annotations

import numpy as np
from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QGraphicsView

from .image_view import ImageView

PREVIEW_MAX = 1400        # 预览最长边


class MaskEditorView(ImageView):
    """带画笔的抠图编辑视图。

    信号：
        maskChanged(QRect)          —— 全分辨率掩码被修改的区域（图像坐标）
        beforePatch(QRect, object)  —— (区域, 修改**前**的像素副本)
                                        撤销栈必须用"修改前"的像素，
                                        否则撤销等于又写了一遍修改后的值。
    """

    maskChanged = Signal(QRect)
    beforePatch = Signal(QRect, object)

    ERASE = "erase"
    RESTORE = "restore"

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setDragMode(QGraphicsView.DragMode.NoDrag)   # 自己处理鼠标
        self.setMouseTracking(True)

        self._rgb_full: np.ndarray | None = None    # (H,W,3) uint8 原图
        self._alpha_full: np.ndarray | None = None  # (H,W) uint8 掩码
        self._rgb_prev: np.ndarray | None = None    # 降采样预览的 RGB
        self._alpha_prev: np.ndarray | None = None  # 降采样预览的掩码

        self._tool = self.ERASE
        self._brush_px = 24                     # 全分辨率图像坐标下的笔刷直径
        self._drawing = False

    # ---- 数据 ----------------------------------------------------------
    def set_image(self, rgb: np.ndarray, alpha: np.ndarray) -> None:
        """设置原图与掩码（全分辨率），并建立预览。"""
        self._rgb_full = np.ascontiguousarray(rgb)
        self._alpha_full = np.ascontiguousarray(alpha)
        self._rebuild_preview()
        self._apply_preview()

    def _rebuild_preview(self) -> None:
        """重建降采样预览（RGB + 掩码）。"""
        assert self._rgb_full is not None and self._alpha_full is not None
        h, w = self._alpha_full.shape[:2]
        scale = min(1.0, PREVIEW_MAX / max(h, w))
        if scale < 1.0:
            yi = (np.arange(int(h * scale))).astype(np.intp)
            xi = (np.arange(int(w * scale))).astype(np.intp)
            self._rgb_prev = np.ascontiguousarray(self._rgb_full[yi][:, xi])
            self._alpha_prev = np.ascontiguousarray(self._alpha_full[yi][:, xi])
        else:
            self._rgb_prev = self._rgb_full
            self._alpha_prev = self._alpha_full
        self._prev_scale = scale

    def _apply_preview(self) -> None:
        """把预览贴到画面上。"""
        if self._rgb_prev is None or self._alpha_prev is None:
            return
        pm = self._compose_preview()
        self.set_pixmap(pm, keep_fit=True, has_alpha=True)

    def _compose_preview(self) -> QPixmap:
        assert self._rgb_prev is not None and self._alpha_prev is not None
        h, w = self._alpha_prev.shape[:2]
        rgba = np.empty((h, w, 4), np.uint8)
        rgba[:, :, :3] = self._rgb_prev
        rgba[:, :, 3] = self._alpha_prev
        img = QImage(rgba.data, w, h, w * 4, QImage.Format.Format_RGBA8888)
        pm = QPixmap.fromImage(img)
        self._keep_rgba = rgba        # QImage 不拷贝数据，必须留住
        return pm

    # ---- 工具 ----------------------------------------------------------
    def set_tool(self, tool: str) -> None:
        self._tool = tool
        self.viewport().update()

    def set_brush_px(self, px: int) -> None:
        self._brush_px = max(1, int(px))
        self.viewport().update()

    def brush_px(self) -> int:
        return self._brush_px

    def alpha_full(self) -> np.ndarray | None:
        return self._alpha_full

    # ---- 坐标换算 ------------------------------------------------------
    def _view_to_image(self, view_pos) -> tuple[float, float]:
        """视口坐标 → 全分辨率图像坐标。

        ⚠️ PySide6 的 ``mapToScene`` **没有 QPointF 重载**（只有 QPoint），
        传 QPointF 会 TypeError —— 这个坑 Lumen 在主视图里踩过一次，
        这里再踩一次。必须先取整成 QPoint。
        """
        p = QPoint(int(round(view_pos.x())), int(round(view_pos.y())))
        scene_pos = self.mapToScene(p)
        s = getattr(self, "_prev_scale", 1.0) or 1.0
        return scene_pos.x() / s, scene_pos.y() / s

    # ---- 鼠标 ----------------------------------------------------------
    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self._alpha_full is None:
            super().mousePressEvent(event)
            return
        self._drawing = True
        self._paint_at(event.position())
        event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._drawing:
            self._paint_at(event.position())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._drawing and event.button() == Qt.MouseButton.LeftButton:
            self._drawing = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _paint_at(self, view_pos) -> None:
        """落笔：修改全分辨率掩码，然后更新预览对应区域。"""
        if self._alpha_full is None:
            return
        ix, iy = self._view_to_image(view_pos)
        h, w = self._alpha_full.shape[:2]
        ix, iy = int(round(ix)), int(round(iy))
        if ix < 0 or iy < 0 or ix >= w or iy >= h:
            return

        r = max(1, self._brush_px // 2)
        x0, x1 = max(0, ix - r), min(w, ix + r + 1)
        y0, y1 = max(0, iy - r), min(h, iy + r + 1)
        if x1 <= x0 or y1 <= y0:
            return

        yy, xx = np.ogrid[y0:y1, x0:x1]
        disk = ((xx - ix) ** 2 + (yy - iy) ** 2) <= r * r

        val = 0 if self._tool == self.ERASE else 255
        region = self._alpha_full[y0:y1, x0:x1]
        before = region.copy()
        region[disk] = val
        if np.array_equal(before, region):
            return

        # 🔴 撤销栈必须拿到**修改前**的像素。
        # 之前是在这里 copy 了一份 before 但没发出去，对话框存的是
        # "修改后"的区域 → 撤销时又写了一遍修改后的值，等于没撤销。
        self.beforePatch.emit(QRect(x0, y0, x1 - x0, y1 - y0), before)

        self._sync_preview_region(x0, y0, x1 - x0, y1 - y0)
        self.viewport().update()
        self.maskChanged.emit(QRect(x0, y0, x1 - x0, y1 - y0))
    def _sync_preview_region(self, ix: int, iy: int, iw: int, ih: int) -> None:
        """把全分辨率掩码的变化同步到降采样预览。

        做法：把受影响区域**整体重新采样**（不是逐像素对齐）——
        预览本来就是降采样的"近似"，局部重新采样不会引入可见误差，
        但代码简单得多、不会算错偏移。
        """
        if self._alpha_prev is None:
            return
        s = getattr(self, "_prev_scale", 1.0) or 1.0
        if s >= 1.0:
            self._alpha_prev = self._alpha_full
            return
        # 受影响区域在预览里的范围（留 1 像素余量防漏）
        px0 = max(0, int(ix * s) - 1)
        py0 = max(0, int(iy * s) - 1)
        px1 = min(self._alpha_prev.shape[1], int((ix + iw) * s) + 2)
        py1 = min(self._alpha_prev.shape[0], int((iy + ih) * s) + 2)
        if px1 <= px0 or py1 <= py0:
            return
        # 预览像素 → 源像素索引（最近邻）
        src_y = (np.arange(py0, py1) / s).astype(np.intp)
        src_x = (np.arange(px0, px1) / s).astype(np.intp)
        src_y = np.clip(src_y, 0, self._alpha_full.shape[0] - 1)
        src_x = np.clip(src_x, 0, self._alpha_full.shape[1] - 1)
        self._alpha_prev[py0:py1, px0:px1] = \
            self._alpha_full[np.ix_(src_y, src_x)]

    # ---- 绘制 ----------------------------------------------------------
    def refresh_region(self, x: int, y: int, w: int, h: int) -> None:
        """外部请求刷新（撤销/重做后调用）。

        参数是**全分辨率图像坐标**。撤销直接改了全分辨率掩码，
        所以要把受影响的预览区域重新采样一次（而不是整体重建，
        预览够大，整体重建也就几毫秒，但局部更省）。
        """
        if self._alpha_prev is None:
            self._rebuild_preview()
            self._apply_preview()
            return
        s = getattr(self, "_prev_scale", 1.0) or 1.0
        if s >= 1.0:
            self._alpha_prev = self._alpha_full
            self._apply_preview()
            return
        px0 = max(0, int(x * s) - 1)
        py0 = max(0, int(y * s) - 1)
        px1 = min(self._alpha_prev.shape[1], int((x + w) * s) + 2)
        py1 = min(self._alpha_prev.shape[0], int((y + h) * s) + 2)
        if px1 <= px0 or py1 <= py0:
            self._rebuild_preview()
        else:
            src_y = np.clip((np.arange(py0, py1) / s).astype(np.intp),
                            0, self._alpha_full.shape[0] - 1)
            src_x = np.clip((np.arange(px0, px1) / s).astype(np.intp),
                            0, self._alpha_full.shape[1] - 1)
            self._alpha_prev[py0:py1, px0:px1] = \
                self._alpha_full[np.ix_(src_y, src_x)]
        self._apply_preview()

    def drawForeground(self, painter: QPainter, rect: QRectF) -> None:
        """画笔位置提示圈。"""
        super().drawForeground(painter, rect)
        if self._alpha_full is None:
            return
        if not (self._drawing or self._tool == self.ERASE):
            return
        pos = self.mapFromScene(self.mapToScene(self.cursor().pos()))
        # 笔刷在屏幕上恒定大小 → 图像坐标下要除以 scale
        scale = self.transform().m11() or 1.0
        r_screen = max(3.0, self._brush_px * scale / 2.0)
        painter.save()
        pen = QColor(255, 80, 80) if self._tool == self.ERASE else QColor(80, 200, 255)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(pos), r_screen, r_screen)
        painter.restore()
