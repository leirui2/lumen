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
        self._alpha_full = None                     # (H,W) uint8 或 TiledMask
        self._rgb_prev: np.ndarray | None = None    # 降采样预览的 RGB
        self._alpha_prev: np.ndarray | None = None  # 降采样预览的掩码

        self._tool = self.ERASE
        self._brush_px = 24                     # 全分辨率图像坐标下的笔刷直径
        self._drawing = False

    # ---- 数据 ----------------------------------------------------------
    def set_image(self, rgb: np.ndarray, alpha) -> None:
        """设置原图与掩码，并建立预览。

        ``alpha`` 可以是普通 ndarray，也可以是 ``TiledMask``（超大图）。

        🔴 ``rgb`` 允许**已经是降采样的预览尺寸**（流式路径就是这样：
        全分辨率 RGB 根本不在内存里）。判断依据是尺寸是否与 alpha 一致 ——
        不一致就说明 rgb 已经是预览图，直接用，不再二次采样。
        """
        self._rgb_full = np.ascontiguousarray(rgb)
        self._alpha_full = alpha
        self._rebuild_preview()
        self._apply_preview()

    def _alpha_shape(self) -> tuple[int, int]:
        if self._alpha_full is None:
            return 0, 0
        return self._alpha_full.shape

    def _alpha_is_tiled(self) -> bool:
        from ..core.tiled_mask import TiledMask
        return isinstance(self._alpha_full, TiledMask)

    def _rebuild_preview(self) -> None:
        """重建降采样预览（RGB + 掩码）。

        两种情形：
        1. rgb 是全分辨率 → 按 scale 抽样；
        2. rgb 已经是预览尺寸（流式路径：全分辨率 RGB 不在内存）→ 直接用。

        超大图走 TiledMask 时，只读**需要的块**来拼预览，不全量展开。
        """
        assert self._rgb_full is not None and self._alpha_full is not None
        h, w = self._alpha_shape()
        scale = min(1.0, PREVIEW_MAX / max(h, w))
        ph, pw = (int(h * scale), int(w * scale)) if scale < 1.0 else (h, w)

        # ---- RGB ----
        rh, rw = self._rgb_full.shape[:2]
        if (rh, rw) == (ph, pw):
            # rgb 已经是预览尺寸，直接用（流式路径）
            self._rgb_prev = self._rgb_full
        elif scale < 1.0:
            # 🔴 必须 /scale 把索引铺满整张图。
            # 写成 arange(ph) 只是"取前 ph 行" —— 等于左上角裁剪，
            # 而 alpha 那边用的是 /scale（全图缩放）。两者形状都是
            # (ph, pw) 所以不报错，但内容完全错位：画面是原图左上角
            # 被放大，透明通道却是整图缩放贴上去的 → 用户看到"扣乱了"。
            yi = np.clip((np.arange(ph) / scale).astype(np.intp), 0, rh - 1)
            xi = np.clip((np.arange(pw) / scale).astype(np.intp), 0, rw - 1)
            self._rgb_prev = np.ascontiguousarray(self._rgb_full[yi][:, xi])
        else:
            self._rgb_prev = self._rgb_full

        # ---- 掩码 ----
        if self._alpha_is_tiled():
            yi = (np.arange(ph) / scale).astype(np.intp) if scale < 1.0 \
                else np.arange(ph, dtype=np.intp)
            xi = (np.arange(pw) / scale).astype(np.intp) if scale < 1.0 \
                else np.arange(pw, dtype=np.intp)
            self._alpha_prev = self._read_tiled_preview(yi, xi)
        elif scale < 1.0:
            yi = (np.arange(ph) / scale).astype(np.intp)
            xi = (np.arange(pw) / scale).astype(np.intp)
            self._alpha_prev = np.ascontiguousarray(self._alpha_full[yi][:, xi])
        else:
            self._alpha_prev = self._alpha_full

        self._prev_scale = scale
        self._preview_shape = (ph, pw)

    def _read_tiled_preview(self, yi: np.ndarray, xi: np.ndarray) -> np.ndarray:
        """从 TiledMask 里取预览。

        逐像素读 tile 太慢（10000² 预览要读 196 万次）。
        做法：把预览行**按源图行分组**，同一源行的所有列一次性从
        对应的块里取 —— 复杂度降到"块数次"而不是"像素次"。

        ⚠️ xi 是降采样后的等距索引，同一块内的索引**不连续**
        （是 c0, c0+step, ... 而不是 c0..c1），所以必须按索引数组取，
        不能切成连续区间 —— 第一版按区间切，直接 broadcast 报错。
        """
        from ..core.tiled_mask import TILE
        out = np.full((yi.size, xi.size), 255, np.uint8)
        src = self._alpha_full
        col_tile = (xi // TILE).astype(np.intp)
        col_in = (xi % TILE).astype(np.intp)
        for i in range(yi.size):
            sy = int(yi[i])
            ty = sy // TILE
            row_in_tile = sy % TILE
            k = 0
            while k < xi.size:
                t0 = col_tile[k]
                k2 = k
                while k2 < xi.size and col_tile[k2] == t0:
                    k2 += 1
                tile = src._get_tile(ty, int(t0))
                # 同一块内按索引取（索引不连续）
                out[i, k:k2] = tile[row_in_tile, col_in[k:k2]]
                k = k2
        return out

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

    def set_all(self, value: int = 255) -> None:
        """把整张掩码刷成同一个值。

        ``255`` = 全部保留（**还原原图**），``0`` = 全部透明。
        用户报过"无法返回原图" —— 自动抠图一旦算错，没有退路只能关掉
        重开。这里给一条明确的一键还原。
        """
        if self._alpha_full is None:
            return
        value = 255 if int(value) >= 128 else 0
        h, w = self._alpha_shape()
        if self._alpha_is_tiled():
            self._alpha_full.fill_rect(0, h, 0, w, value)
        else:
            self._alpha_full[...] = value
        self._rebuild_preview()
        self._apply_preview()
        self.viewport().update()

    def alpha_full(self):
        """全分辨率掩码（ndarray 或 TiledMask）。"""
        return self._alpha_full

    def alpha_array(self) -> np.ndarray | None:
        """全分辨率掩码的 ndarray 形式（保存时用）。

        TiledMask 会被完整展开 —— 保存本来就要写整张图，
        这时一次性展开比反复读块快。
        """
        a = self._alpha_full
        if a is None:
            return None
        if self._alpha_is_tiled():
            return a.to_array()
        return a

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
        h, w = self._alpha_shape()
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

        if self._alpha_is_tiled():
            # TiledMask：读一块 → 改 → 写回（只碰这一块）
            before = self._alpha_full.copy_rect(y0, y1, c0=x0, c1=x1)
            region = before.copy()
            region[disk] = val
            if np.array_equal(before, region):
                return
            self._alpha_full.restore_rect(y0, y1, x0, x1, region)
        else:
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
