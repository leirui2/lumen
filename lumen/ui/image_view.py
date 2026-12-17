from __future__ import annotations

"""图像视图：缩放、平移、旋转、双击切换适应/1:1、测量叠加层。

缩放锚定鼠标位置；1:1 时一个屏幕像素对应一个图像像素（不含旋转）。

测量叠加层（P1-1）：
- 图形顶点存**源图像素坐标**，不随窗口尺寸/解码分辨率/旋转变化；
- 绘制时经 ``item.sceneTransform()`` 映射到场景坐标，旋转/缩放后依然贴合；
- 标签/把手/圆弧在视口坐标里按固定像素尺寸画（cosmetic），不随缩放变粗。
"""

import math

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPen, QPixmap, QTransform
from PySide6.QtWidgets import QGraphicsPixmapItem, QGraphicsScene, QGraphicsView

from .theme import VIEW_BG

MIN_SCALE = 0.02
MAX_SCALE = 64.0
CHECKER = 8          # 透明区棋盘格边长（场景像素）

MEASURE_KINDS = ("length", "angle", "rect")
MEASURE_COLORS = {
    "length": "#3d8bfd",
    "angle": "#e0a15c",
    "rect": "#4ec97a",
}


class ImageView(QGraphicsView):
    scaleChanged = Signal(float)      # 显示百分比，如 137.0
    doubleClicked = Signal()
    # 右键拖拽 = 调窗宽窗位（放射科标准操作）。
    # 水平拖 = 窗宽（对比度），垂直拖 = 窗位（亮度）。
    windowDragStarted = Signal()
    windowDragged = Signal(float, float)   # (dx, dy) 归一化增量
    windowDragFinished = Signal()
    # 一次测量完成： (shape_id, kind, 源像素坐标点列表)
    measureCompleted = Signal(int, str, object)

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

        # ---- 源像素几何（测量坐标换算）----
        self._src_w = 0
        self._src_h = 0

        # ---- 测量叠加层 ----
        self._measure_kind: str | None = None
        self._measures: list[dict] = []
        self._next_measure_id = 1
        self._draft: dict | None = None
        self._angle_pts: list[tuple[float, float]] = []
        self._drag_measure = False

        # ---- 中键平移 ----
        self._panning = False
        self._pan_last = QPointF()

    # ---- 内容 ----------------------------------------------------------
    def set_pixmap(self, pm: QPixmap, keep_fit: bool = True, has_alpha: bool | None = None) -> None:
        self._item.setTransform(QTransform())
        self._item.setTransformOriginPoint(0.0, 0.0)
        self._item.setRotation(0)
        self._rotation = 0
        self._item.setPixmap(pm)
        self._scene.setSceneRect(QRectF(pm.rect()))
        self._has_image = not pm.isNull()
        # QPixmap.hasAlphaChannel() 在 Windows 上对不透明图也返回 True，
        # 所以由调用方按源数组算好再传进来；没传就退回 pixmap 判断。
        self._has_alpha = pm.hasAlphaChannel() if has_alpha is None else bool(has_alpha)
        if keep_fit:
            self.fit_to_window()
        else:
            self._emit_scale()

    def set_source_size(self, width: int, height: int) -> None:
        """登记源图像素尺寸（测量坐标用）。"""
        if width and height and width > 0 and height > 0:
            self._src_w = int(width)
            self._src_h = int(height)
            self.viewport().update()

    def _eff_source_size(self) -> tuple[int, int]:
        pm = self._item.pixmap()
        return (self._src_w or pm.width(), self._src_h or pm.height())

    def clear(self) -> None:
        self._item.setPixmap(QPixmap())
        self._scene.setSceneRect(QRectF())
        self._has_image = False
        self._has_alpha = False
        self.resetTransform()
        self._rotation = 0
        self._src_w = self._src_h = 0
        self._measures.clear()
        self._draft = None
        self._angle_pts = []
        self._drag_measure = False
        self._measure_kind = None
        self._panning = False
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.viewport().unsetCursor()
        self.viewport().setMouseTracking(False)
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

    # ---- 源坐标 ↔ 场景/视口 ---------------------------------------------
    def _src_to_scene_point(self, pt) -> QPointF | None:
        pm = self._item.pixmap()
        pw, ph = pm.width(), pm.height()
        if pw <= 0 or ph <= 0:
            return None
        sw, sh = self._eff_source_size()
        ix = float(pt[0]) * pw / float(sw)
        iy = float(pt[1]) * ph / float(sh)
        return self._item.sceneTransform().map(QPointF(ix, iy))

    def source_to_viewport(self, pt) -> QPointF | None:
        """源图像像素坐标 → 视口坐标（测试/叠加层定位用）。"""
        sp = self._src_to_scene_point(pt)
        if sp is None:
            return None
        return self.viewportTransform().map(sp)

    def viewport_to_source(self, pos) -> tuple[float, float] | None:
        """视口坐标 → 源图像像素坐标（越界钳到图内）。"""
        if not self._has_image:
            return None
        pm = self._item.pixmap()
        pw, ph = pm.width(), pm.height()
        if pw <= 0 or ph <= 0:
            return None
        scene_pt = self.viewportTransform().inverted()[0].map(QPointF(pos))
        inv, ok = self._item.sceneTransform().inverted()
        if not ok:
            return None
        ip = inv.map(scene_pt)
        sw, sh = self._eff_source_size()
        x = ip.x() * sw / float(pw)
        y = ip.y() * sh / float(ph)
        return (max(0.0, min(float(sw), x)),
                max(0.0, min(float(sh), y)))

    # ---- 测量工具 ------------------------------------------------------
    def measure_tool(self) -> str | None:
        return self._measure_kind

    def set_measure_tool(self, kind: str | None) -> None:
        if kind not in (None, *MEASURE_KINDS):
            raise ValueError(f"未知测量工具: {kind}")
        self._measure_kind = kind
        self._draft = None
        self._angle_pts = []
        self._drag_measure = False
        if kind is not None:
            self.setDragMode(QGraphicsView.DragMode.NoDrag)
            self.viewport().setCursor(Qt.CursorShape.CrossCursor)
            self.viewport().setMouseTracking(True)
        else:
            self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
            self.viewport().unsetCursor()
            self.viewport().setMouseTracking(False)
        self.viewport().update()

    def cancel_measure_draft(self) -> bool:
        """取消正在画的测量；有东西被取消返回 True。"""
        had = self._draft is not None or bool(self._angle_pts) or self._drag_measure
        self._draft = None
        self._angle_pts = []
        self._drag_measure = False
        self.viewport().update()
        return had

    def add_measure(self, kind: str, points, label: str = "") -> int:
        mid = self._next_measure_id
        self._next_measure_id += 1
        self._measures.append({
            "id": mid, "kind": kind,
            "points": [(float(p[0]), float(p[1])) for p in points],
            "label": label,
        })
        self.viewport().update()
        return mid

    def set_measure_label(self, mid: int, text: str) -> None:
        for m in self._measures:
            if m["id"] == mid:
                m["label"] = str(text)
                break
        self.viewport().update()

    def measures(self) -> list[dict]:
        return list(self._measures)

    def clear_measures(self) -> None:
        self._measures.clear()
        self._draft = None
        self._angle_pts = []
        self._drag_measure = False
        self.viewport().update()

    def _complete_measure(self, kind: str, pts: list[tuple[float, float]]) -> None:
        if kind == "length":
            if len(pts) < 2:
                return
            if math.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]) < 1.0:
                return
        elif kind == "rect":
            if len(pts) < 2:
                return
            if (abs(pts[1][0] - pts[0][0]) < 1.0
                    or abs(pts[1][1] - pts[0][1]) < 1.0):
                return
        elif kind == "angle":
            if len(pts) < 3:
                return
            v = pts[1]
            a = math.hypot(pts[0][0] - v[0], pts[0][1] - v[1])
            b = math.hypot(pts[2][0] - v[0], pts[2][1] - v[1])
            if a < 1.0 or b < 1.0:
                return
        mid = self.add_measure(kind, pts, "")
        self.measureCompleted.emit(mid, kind, [(float(p[0]), float(p[1])) for p in pts])

    # ---- 叠加层绘制 ----------------------------------------------------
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

    def drawForeground(self, painter: QPainter, rect: QRectF) -> None:
        super().drawForeground(painter, rect)
        if not self._has_image:
            return
        for m in self._measures:
            self._paint_measure(painter, m["kind"], m["points"],
                                m.get("label", ""), None, False)
        d = self._draft
        if d is not None:
            self._paint_measure(painter, d["kind"], d["points"], "",
                                d.get("cursor"), True)

    def _paint_measure(self, painter: QPainter, kind: str, points,
                       label: str, cursor, draft: bool) -> None:
        col = QColor(MEASURE_COLORS.get(kind, "#3d8bfd"))
        pen = QPen(col, 1.0)
        pen.setCosmetic(True)
        if draft:
            pen.setStyle(Qt.PenStyle.DashLine)
        raw = [self._src_to_scene_point(p) for p in points]
        pts = [p for p in raw if p is not None]
        cur_scene = self._src_to_scene_point(cursor) if cursor is not None else None
        if not pts:
            return

        anchor = pts[0]
        if kind == "length":
            p0 = pts[0]
            p1 = cur_scene if cur_scene is not None else (pts[1] if len(pts) > 1 else None)
            if p1 is None:
                return
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawLine(p0, p1)
            self._draw_handles(painter, col, [p0, p1])
            anchor = QPointF((p0.x() + p1.x()) / 2.0, (p0.y() + p1.y()) / 2.0)
        elif kind == "rect":
            p0 = pts[0]
            p1 = cur_scene if cur_scene is not None else (pts[1] if len(pts) > 1 else None)
            if p1 is None:
                return
            rf = QRectF(p0, p1).normalized()
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(rf)
            self._draw_handles(painter, col, [rf.topLeft(), rf.bottomRight()])
            anchor = rf.topLeft()
        else:  # angle：points = [p0, vertex(, p2)]
            p0 = pts[0]
            end = cur_scene if cur_scene is not None else (pts[2] if len(pts) > 2 else None)
            if len(pts) >= 2:
                vertex = pts[1]
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawLine(p0, vertex)
                if end is not None:
                    painter.drawLine(vertex, end)
                    self._draw_angle_arc(painter, col, vertex, p0, end,
                                         draft=draft)
                handles = [p0, vertex] + ([end] if end is not None else [])
                self._draw_handles(painter, col, handles)
                anchor = vertex
            else:
                if end is not None:
                    painter.setPen(pen)
                    painter.drawLine(p0, end)
                    self._draw_handles(painter, col, [p0, end])
                else:
                    self._draw_handles(painter, col, [p0])
                anchor = p0

        if label and not draft:
            self._draw_label(painter, anchor, label, col)

    def _draw_handles(self, painter: QPainter, col: QColor, scene_pts) -> None:
        painter.save()
        painter.resetTransform()
        painter.setPen(QPen(QColor("#ffffff"), 1))
        painter.setBrush(QBrush(col))
        for sp in scene_pts:
            vp = self.viewportTransform().map(sp)
            painter.drawEllipse(vp, 3.5, 3.5)
        painter.restore()

    def _draw_angle_arc(self, painter: QPainter, col: QColor, vertex: QPointF,
                        p0: QPointF, p2: QPointF, draft: bool) -> None:
        a1 = math.degrees(math.atan2(p0.y() - vertex.y(), p0.x() - vertex.x()))
        a2 = math.degrees(math.atan2(p2.y() - vertex.y(), p2.x() - vertex.x()))
        span = a2 - a1
        while span <= -180.0:
            span += 360.0
        while span > 180.0:
            span -= 360.0
        vv = self.viewportTransform().map(vertex)
        r = 16.0
        painter.save()
        painter.resetTransform()
        pen = QPen(col, 1.0)
        if draft:
            pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        # Qt 的 arc 角度逆时针为正，而屏幕 y 向下 → 取反
        painter.drawArc(QRectF(vv.x() - r, vv.y() - r, 2 * r, 2 * r),
                        int(round(-a1 * 16)), int(round(-span * 16)))
        painter.restore()

    def _draw_label(self, painter: QPainter, scene_pt: QPointF,
                    text: str, col: QColor) -> None:
        vp = self.viewportTransform().map(scene_pt)
        painter.save()
        painter.resetTransform()
        font = painter.font()
        font.setPointSizeF(9.0)
        painter.setFont(font)
        fm = painter.fontMetrics()
        tw = fm.horizontalAdvance(text)
        th = fm.height()
        vr = self.viewport().rect()
        x = float(vp.x()) + 8.0
        y = float(vp.y()) - th - 4.0
        x = max(4.0, min(x, max(4.0, vr.width() - tw - 12.0)))
        y = max(4.0, min(y, max(4.0, vr.height() - th - 6.0)))
        box = QRectF(x - 4.0, y - 2.0, tw + 8.0, th + 4.0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(16, 18, 21, 215))
        painter.drawRoundedRect(box, 3.0, 3.0)
        painter.setPen(col)
        painter.drawText(QPointF(x, y + fm.ascent()), text)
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
        self._item.setTransformOriginPoint(self._item.pixmap().width() / 2.0,
                                           self._item.pixmap().height() / 2.0)
        t = QTransform().rotate(self._rotation)
        self._item.setTransform(t)
        self._scene.setSceneRect(self._item.sceneBoundingRect())
        if self._fit_mode:
            self.fit_to_window()
        self.viewport().update()

    def reset_transform(self) -> None:
        if not self._has_image:
            return
        self._rotation = 0
        self._item.setTransform(QTransform())
        self._item.setTransformOriginPoint(0.0, 0.0)
        self._scene.setSceneRect(QRectF(self._item.pixmap().rect()))
        self.fit_to_window()

    def rotation(self) -> int:
        return self._rotation

    # ---- 事件 ----------------------------------------------------------
    def mouseDoubleClickEvent(self, event) -> None:
        if self._measure_kind is not None:
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self.doubleClicked.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    # ---- 右键拖拽调窗 / 中键平移 / 测量 ---------------------------------
    def mousePressEvent(self, event) -> None:
        if self._has_image and self._measure_kind is not None:
            if event.button() == Qt.MouseButton.LeftButton:
                pt = self.viewport_to_source(event.position())
                if pt is not None:
                    kind = self._measure_kind
                    if kind in ("length", "rect"):
                        self._draft = {"kind": kind, "points": [pt], "cursor": pt}
                        self._drag_measure = True
                    elif kind == "angle":
                        self._angle_pts.append(pt)
                        if len(self._angle_pts) == 1:
                            self._draft = {"kind": "angle", "points": [pt], "cursor": pt}
                        elif len(self._angle_pts) == 2:
                            self._draft = {"kind": "angle",
                                           "points": list(self._angle_pts), "cursor": pt}
                        else:
                            pts = list(self._angle_pts)
                            self._angle_pts = []
                            self._draft = None
                            self._complete_measure("angle", [pts[0], pts[1], pt])
                    self.viewport().update()
                    event.accept()
                    return
            elif event.button() == Qt.MouseButton.RightButton and (
                    self._draft is not None or self._angle_pts):
                self.cancel_measure_draft()
                event.accept()
                return

        if event.button() == Qt.MouseButton.MiddleButton and self._has_image:
            self._panning = True
            self._pan_last = event.position()
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return

        if event.button() == Qt.MouseButton.RightButton and self._has_image:
            self._win_drag = True
            self._win_last = event.position()
            self.viewport().setCursor(Qt.CursorShape.SizeAllCursor)
            self.windowDragStarted.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._panning:
            pos = event.position()
            delta = pos - self._pan_last
            self._pan_last = pos
            hb = self.horizontalScrollBar()
            vb = self.verticalScrollBar()
            hb.setValue(hb.value() - int(round(delta.x())))
            vb.setValue(vb.value() - int(round(delta.y())))
            event.accept()
            return
        if self._draft is not None and self._measure_kind is not None:
            pt = self.viewport_to_source(event.position())
            if pt is not None:
                self._draft["cursor"] = pt
                self.viewport().update()
            event.accept()
            return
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
        if event.button() == Qt.MouseButton.LeftButton and self._drag_measure:
            self._drag_measure = False
            pt = self.viewport_to_source(event.position())
            draft = self._draft
            self._draft = None
            self._angle_pts = []
            if draft is not None and pt is not None:
                self._complete_measure(draft["kind"], [draft["points"][0], pt])
            self.viewport().update()
            event.accept()
            return
        if event.button() == Qt.MouseButton.MiddleButton and self._panning:
            self._panning = False
            if self._measure_kind is not None:
                self.viewport().setCursor(Qt.CursorShape.CrossCursor)
            else:
                self.viewport().unsetCursor()
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton and self._win_drag:
            self._win_drag = False
            if self._measure_kind is not None:
                self.viewport().setCursor(Qt.CursorShape.CrossCursor)
            else:
                self.viewport().unsetCursor()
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
