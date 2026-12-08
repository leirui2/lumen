from __future__ import annotations

"""图像视图：缩放、平移、旋转、双击切换适应/1:1。

缩放锚定鼠标位置；1:1 时一个屏幕像素对应一个图像像素（不含旋转）。
"""

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPixmap, QTransform
from PySide6.QtWidgets import QGraphicsPixmapItem, QGraphicsScene, QGraphicsView

from .theme import VIEW_BG

MIN_SCALE = 0.02
MAX_SCALE = 64.0
CHECKER = 8          # 透明区棋盘格边长（场景像素）


class ImageView(QGraphicsView):
    scaleChanged = Signal(float)      # 显示百分比，如 137.0
    doubleClicked = Signal()
    # 右键拖拽 = 调窗宽窗位（放射科标准操作）。
    # 水平拖 = 窗宽（对比度），垂直拖 = 窗位（亮度）。
    windowDragStarted = Signal()
    windowDragged = Signal(float, float)   # (dx, dy) 归一化增量
    windowDragFinished = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self._item = QGraphicsPixmapItem()
        self._item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self._scene.addItem(self._item)
        self.setScene(self._scene)

        self.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
            | QPainter.RenderHint.TextAntialiasing
        )
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setBackgroundBrush(QColor(VIEW_BG))
        self.setFrameShape(QGraphicsView.Shape.NoFrame)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.SmartViewportUpdate)

        self._fit_mode = True
        self._rotation = 0
        self._has_image = False
        self._has_alpha = False
        self._checker = True
        self._brush = None
        self._win_drag = False
        self._win_last = QPointF()

    # ---- 内容 ----------------------------------------------------------
    def set_pixmap(self, pm: QPixmap, keep_fit: bool = True, has_alpha: bool | None = None) -> None:
        self._item.setPixmap(pm)
        self._scene.setSceneRect(QRectF(pm.rect()))
        self._has_image = not pm.isNull()
        self._rotation = 0
        self._item.setRotation(0)
        # QPixmap.hasAlphaChannel() 在 Windows 上对不透明图也返回 True，
        # 所以由调用方按源数组算好再传进来；没传就退回 pixmap 判断。
        self._has_alpha = pm.hasAlphaChannel() if has_alpha is None else bool(has_alpha)
        if keep_fit:
            self.fit_to_window()
        else:
            self._emit_scale()

    def clear(self) -> None:
        self._item.setPixmap(QPixmap())
        self._scene.setSceneRect(QRectF())
        self._has_image = False
        self._has_alpha = False
        self.resetTransform()
        self._rotation = 0
        self._emit_scale()

    def has_image(self) -> bool:
        return self._has_image

    def is_fit_mode(self) -> bool:
        return self._fit_mode

    def set_checkerboard(self, on: bool) -> None:
        self._checker = on
        self.viewport().update()

    def refit_if_fit(self) -> None:
        """窗口/布局尺寸变了之后，若仍处于适应模式就重算缩放。"""
        if self._fit_mode and self._has_image:
            self.fit_to_window()

    # ---- 绘制：透明图用棋盘格衬底 --------------------------------------
    def drawBackground(self, painter: QPainter, rect: QRectF) -> None:
        painter.fillRect(rect, QColor(VIEW_BG))
        if not (self._checker and self._has_alpha):
            return
        sr = self._scene.sceneRect()
        if sr.isEmpty():
            return
        area = sr.intersected(rect)
        if area.isEmpty():
            return
        if painter.worldTransform().m11() < 0.25:
            painter.fillRect(area, QColor("#2a2d33"))   # 缩太小就退化成灰底
            return
        # 棋盘格固定在屏幕像素上（不随缩放变化），所以换到设备坐标画纹理
        dev = painter.worldTransform().mapRect(area).adjusted(-1, -1, 1, 1)
        painter.save()
        painter.resetTransform()
        painter.fillRect(dev, self._checker_brush())
        painter.restore()

    def _checker_brush(self):
        if self._brush is None:
            pm = QPixmap(CHECKER * 2, CHECKER * 2)
            pm.fill(QColor("#2f333a"))
            p = QPainter(pm)
            p.fillRect(0, 0, CHECKER, CHECKER, QColor("#22252a"))
            p.fillRect(CHECKER, CHECKER, CHECKER, CHECKER, QColor("#22252a"))
            p.end()
            self._brush = QBrush(pm)
        return self._brush

    # ---- 缩放 ----------------------------------------------------------
    def fit_to_window(self) -> None:
        if not self._has_image:
            return
        self._fit_mode = True
        self._apply_fit()
        self._emit_scale()

    def _apply_fit(self) -> None:
        """自己算适应缩放。

        不用 fitInView：在 QSplitter + QStackedLayout 宿主里它算出来的比例
        只按高度约束（实测 800x600 图进 772x734 视口得到 1.22 而不是 0.96），
        所以这里按视口尺寸直接算。

        - 不放大：小图保持 1:1 居中
        - 旋转 90/270 时用交换后的有效宽高
        - 留 2px 余量，避免缩略图上恰好触发滚动条
        """
        pm = self._item.pixmap()
        if pm.isNull():
            return
        swapped = self._rotation % 180 != 0
        iw, ih = (pm.height(), pm.width()) if swapped else (pm.width(), pm.height())
        if iw <= 0 or ih <= 0:
            return
        vp = self.viewport().size()
        aw = max(vp.width() - 2, 16)
        ah = max(vp.height() - 2, 16)
        s = min(aw / iw, ah / ih)
        s = min(s, 1.0)                      # 小图不放大
        s = max(s, MIN_SCALE)
        self.setTransform(QTransform().scale(s, s))
        self.centerOn(self._item)

    def actual_size(self) -> None:
        if not self._has_image:
            return
        self._fit_mode = False
        self.resetTransform()
        self.centerOn(self._item)
        self._emit_scale()

    def zoom_by(self, factor: float, anchor: QPointF | None = None) -> None:
        if not self._has_image:
            return
        cur = self.transform().m11()
        target = cur * factor
        if target < MIN_SCALE:
            factor = MIN_SCALE / cur
        elif target > MAX_SCALE:
            factor = MAX_SCALE / cur
        if abs(factor - 1.0) < 1e-6:
            return
        self._fit_mode = False
        if anchor is None:
            self.scale(factor, factor)
        else:
            # PySide6 的 mapToScene 没有 QPointF 重载（只有 QPoint），
            # 直接传 QPointF 会 TypeError，所以这里显式取整。
            a = QPoint(int(round(anchor.x())), int(round(anchor.y())))
            old_anchor = self.transformationAnchor()
            self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
            before = self.mapToScene(a)
            self.scale(factor, factor)
            after = self.mapToScene(a)
            self.translate(after.x() - before.x(), after.y() - before.y())
            self.setTransformationAnchor(old_anchor)
        self._emit_scale()

    def wheelEvent(self, event) -> None:
        if not self._has_image:
            return
        delta = event.angleDelta().y()
        if delta == 0:
            return
        # 每格约 1.25 倍；触控板小 delta 也能线性响应
        factor = 1.0018 ** delta
        if delta > 0:
            factor = max(factor, 1.06)
        else:
            factor = min(factor, 1 / 1.06)
        self.zoom_by(factor, event.position())
        event.accept()

    # ---- 旋转 / 镜像 ---------------------------------------------------
    def rotate(self, degrees: int = 90) -> None:
        if not self._has_image:
            return
        self._rotation = (self._rotation + degrees) % 360
        self._item.setTransformOriginPoint(self._item.pixmap().width() / 2, self._item.pixmap().height() / 2)
        t = QTransform().rotate(self._rotation)
        self._item.setTransform(t)
        self._scene.setSceneRect(self._item.sceneBoundingRect())
        if self._fit_mode:
            self.fit_to_window()

    def reset_transform(self) -> None:
        if not self._has_image:
            return
        self._rotation = 0
        self._item.setTransform(QTransform())
        self._scene.setSceneRect(QRectF(self._item.pixmap().rect()))
        self.fit_to_window()

    def rotation(self) -> int:
        return self._rotation

    # ---- 事件 ----------------------------------------------------------
    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.doubleClicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    # ---- 右键拖拽调窗 --------------------------------------------------
    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.RightButton and self._has_image:
            self._win_drag = True
            self._win_last = event.position()
            self.setCursor(Qt.CursorShape.SizeAllCursor)
            self.windowDragStarted.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._win_drag:
            pos = event.position()
            # 用视口尺寸归一化，不同窗口大小手感一致
            w = max(1, self.viewport().width())
            h = max(1, self.viewport().height())
            dx = (pos.x() - self._win_last.x()) / w
            dy = (pos.y() - self._win_last.y()) / h
            self._win_last = pos
            if abs(dx) > 0 or abs(dy) > 0:
                self.windowDragged.emit(dx, dy)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.RightButton and self._win_drag:
            self._win_drag = False
            self.unsetCursor()
            self.windowDragFinished.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._fit_mode and self._has_image:
            self._apply_fit()
            self._emit_scale()

    def _emit_scale(self) -> None:
        self.scaleChanged.emit(round(self.transform().m11() * 100, 1))
