from __future__ import annotations

"""抠图对话框：自动抠图 + 手动修边（擦除/恢复）。

两种模式合在一个界面：
- **自动**：调容差/羽化/连通域策略，实时看结果；
- **手动**：在自动结果上用画笔修边（擦掉误留的背景、恢复误删的前景）。

预览用**降采样**的原图 + 掩码合成（不是全分辨率 RGBA）——
3000² 的全分辨率 RGBA 要 34MB，预览只需要屏幕能显示的那点。
真正的全分辨率在**保存时**算。

数据流：
    原图 RGB（全分辨率）
      ↓ 自动抠图 → alpha 掩码（全分辨率）
      ↓ 手动涂抹 → 只改掩码局部
      ↓ 保存时用全分辨率 RGB + 掩码合成 RGBA
"""

from pathlib import Path

import numpy as np
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QFileDialog, QFormLayout, QGroupBox, QHBoxLayout,
                               QLabel, QMessageBox, QPushButton, QSpinBox,
                               QVBoxLayout, QWidget)

from ..core.cutout import (CutoutOptions, build_alpha, build_alpha_streaming,
                            crop_to_content, remove_background)
from .mask_editor import MaskEditorView

PREVIEW_MAX = 1400        # 预览最长边（屏幕放得下就够）
BIG_STREAM_PIXELS = 12_000_000   # 超过 1200 万像素走流式路径
BAND_ROWS = 512           # 流式读取的行带高度


class CutoutDialog(QDialog):
    def __init__(self, rgb=None, parent: QWidget | None = None,
                 source_name: str = "", source=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("抠图编辑器（自动 + 手动修边）")
        self.resize(900, 760)
        self._src = rgb          # 原始 uint8 (H,W,3)
        self._src_preview = rgb  # 预览用的 RGB（大图时是降采样后的）
        self._source = source    # ImageSource，可流式读（大图用）
        self._full = None        # 全分辨率 RGBA 结果（保存用）
        self._alpha: np.ndarray | None = None   # 全分辨率掩码（手动编辑用）
        self._source_name = source_name
        self._undo: list[tuple[QRect, np.ndarray]] = []
        self._redo: list[tuple[QRect, np.ndarray]] = []
        self._toast = ""          # 信息栏临时提示（_notify 用）

        self._build()
        if self._src is not None:
            self._recompute()

    # ---------------- 构建 ----------------
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(8)

        if self._src is None:
            lbl = QLabel("没有可处理的图像。请先在 Lumen 里打开一张位图。")
            lbl.setWordWrap(True)
            root.addWidget(lbl)
            self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
            self.buttons.rejected.connect(self.reject)
            root.addWidget(self.buttons)
            return

        # --- 工具栏 ---
        g_tool = QGroupBox("手动修边")
        ht = QHBoxLayout(g_tool)
        self.btn_erase = QPushButton("擦除背景 (E)")
        self.btn_restore = QPushButton("恢复前景 (B)")
        self.btn_erase.setCheckable(True)
        self.btn_restore.setCheckable(True)
        self.btn_erase.setChecked(True)
        btns = self.btn_erase
        self.btn_erase.clicked.connect(lambda: self._set_tool("erase"))
        self.btn_restore.clicked.connect(lambda: self._set_tool("restore"))
        ht.addWidget(self.btn_erase)
        ht.addWidget(self.btn_restore)
        ht.addSpacing(12)
        ht.addWidget(QLabel("笔刷大小"))
        self.sp_brush = QSpinBox()
        self.sp_brush.setRange(1, 512)
        self.sp_brush.setValue(24)
        self.sp_brush.setSuffix(" px")
        self.sp_brush.valueChanged.connect(self._on_brush)
        ht.addWidget(self.sp_brush)
        self.btn_undo = QPushButton("撤销 (Ctrl+Z)")
        self.btn_undo.clicked.connect(self._undo_step)
        ht.addWidget(self.btn_undo)
        self.btn_redo = QPushButton("重做 (Ctrl+Y)")
        self.btn_redo.clicked.connect(self._redo_step)
        ht.addWidget(self.btn_redo)
        ht.addSpacing(12)
        # 一键还原：自动抠图算错时不用关窗口重开（用户报过"无法返回原图"）
        self.btn_reset = QPushButton("还原原图 (R)")
        self.btn_reset.setToolTip("把整张掩码恢复成「全部不透明」，即完全不抠图")
        self.btn_reset.clicked.connect(self._reset_alpha)
        ht.addWidget(self.btn_reset)
        ht.addStretch(1)
        root.addWidget(g_tool)

        # --- 编辑视图 ---
        self.view = MaskEditorView()
        self.view.maskChanged.connect(self._on_mask_changed)
        self.view.beforePatch.connect(self._on_before_patch)
        root.addWidget(self.view, 1)

        # --- 自动参数 ---
        g_par = QGroupBox("自动抠图参数（改动会重算，手工修边将被清除）")
        form = QFormLayout(g_par)
        self.sp_tol = QSpinBox()
        self.sp_tol.setRange(0, 255)
        self.sp_tol.setValue(24)
        self.sp_tol.setSuffix(" / 255")
        self.sp_tol.valueChanged.connect(self._on_auto_changed)
        form.addRow("容差", self.sp_tol)

        self.sp_feather = QSpinBox()
        self.sp_feather.setRange(0, 64)
        self.sp_feather.setValue(1)
        self.sp_feather.setSuffix(" px")
        self.sp_feather.valueChanged.connect(self._on_auto_changed)
        form.addRow("边缘羽化", self.sp_feather)

        self.cb_edge = QComboBox()
        self.cb_edge.addItem("只去掉与图像边缘连通的背景（推荐）", True)
        self.cb_edge.addItem("去掉所有与背景同色的像素（激进）", False)
        self.cb_edge.currentIndexChanged.connect(self._on_auto_changed)
        form.addRow("连通域", self.cb_edge)

        self.chk_crop = QCheckBox("裁掉透明边（保存时）")
        self.chk_crop.setChecked(False)
        form.addRow("", self.chk_crop)
        root.addWidget(g_par)

        self.lbl_info = QLabel("")
        self.lbl_info.setObjectName("hint")
        self.lbl_info.setWordWrap(True)
        root.addWidget(self.lbl_info)

        # --- 按钮 ---
        self.buttons = QDialogButtonBox()
        self.btn_save = QPushButton("保存透明 PNG…")
        self.btn_save.clicked.connect(self._save)
        self.buttons.addButton(self.btn_save, QDialogButtonBox.ButtonRole.AcceptRole)
        self.btn_close = QPushButton("关闭")
        self.btn_close.clicked.connect(self.reject)
        self.buttons.addButton(self.btn_close, QDialogButtonBox.ButtonRole.RejectRole)
        root.addWidget(self.buttons)

    # ---------------- 自动抠图 ----------------
    def _options(self) -> CutoutOptions:
        return CutoutOptions(
            tolerance=int(self.sp_tol.value()),
            edge_only=bool(self.cb_edge.currentData()),
            feather=int(self.sp_feather.value()),
        )

    def _recompute(self) -> None:
        """重算全分辨率掩码并交给编辑视图。

        大图（超过阈值）走**流式**路径：源图不整份进内存，
        逐行带读、按需计算，最后写成 TiledMask。
        小图走普通路径（更快）。
        """
        try:
            alpha, bg, _count = self._build_mask()
        except Exception as exc:
            self.lbl_info.setText(f"处理失败：{exc}")
            return
        self._undo.clear()
        self._redo.clear()
        self.view.set_image(self._src_preview, alpha)
        self._update_info(bg)

    def _build_mask(self):
        """按图像大小选路径。

        ⚠️ 判断依据是**源文件的真实尺寸**，不是传进来的 ``self._src`` ——
        主窗口为了省内存传的是降采样后的 RGB，用它判断会永远走不到流式。
        """
        opts = self._options()
        h, w = self._src.shape[:2]
        if self._source is not None:
            m = getattr(self._source, "meta", None)
            if m is not None and getattr(m, "width", 0) and getattr(m, "height", 0):
                h, w = int(m.height), int(m.width)
        px = h * w

        self._src_preview = self._src

        if px > BIG_STREAM_PIXELS and hasattr(self._source, "read_bands"):
            # 流式：源图不整份驻留。传**工厂**（要扫两遍）
            alpha, bg, count = build_alpha_streaming(
                lambda: self._source.read_bands(BAND_ROWS), opts)
            return alpha, bg, count

        alpha, bg, count = build_alpha(self._src, opts)
        return alpha, bg, count

    def _on_auto_changed(self) -> None:
        """自动参数变了 → 重算（手工修边会被清除，要提示）。

        ⚠️ 顺序要紧：先 ``_recompute()``（它会调 ``_update_info`` 覆盖信息栏），
        再 ``_notify`` 追加提示。反过来的话提示会被立刻冲掉 —— 第一版就是
        先 notify 后 recompute，改容差时用户什么提示都看不到。
        """
        had_edits = bool(self._undo)
        self._recompute()
        if had_edits:
            self._notify("自动参数已改，手工修边被清除")

    def _notify(self, text: str) -> None:
        """底部信息栏临时提示（不弹框，避免打断涂抹）。

        🔴 这个方法之前只被调用、没被定义 —— 改一次容差就 AttributeError。
        现在补上：追加到信息栏末尾，3 秒后由下一次 _update_info 覆盖。
        """
        self._toast = text
        base = self.lbl_info.text().split("　·　")
        if text not in base:
            self.lbl_info.setText("　·　".join([*base, text]))
        from PySide6.QtCore import QTimer
        QTimer.singleShot(3000, self._clear_toast)

    def _clear_toast(self) -> None:
        self._toast = ""
        self._update_info()

    # ---------------- 手动修边 ----------------
    def _reset_alpha(self) -> None:
        """一键还原：整张掩码刷成 255（= 完全不抠图，显示原图）。

        用户报过"扣乱了而且无法返回原图" —— 之前唯一的退路是关掉重开。
        这里先把当前掩码压进撤销栈，再整体刷白，这样还原本身也能撤销。
        """
        alpha = self.view.alpha_full()
        if alpha is None:
            return
        h, w = alpha.shape[:2]
        before = alpha.copy() if not hasattr(alpha, "copy_rect") \
            else alpha.copy_rect(0, h, 0, w)
        self._undo.append((QRect(0, 0, w, h), np.array(before, copy=True)))
        if len(self._undo) > 60:
            self._undo.pop(0)
        self._redo.clear()
        self.view.set_all(255)
        self._update_buttons()
        self._update_info()
        self._notify("已还原为原图（可用撤销回来）")

    def _set_tool(self, tool: str) -> None:
        self.view.set_tool(tool)
        self.btn_erase.setChecked(tool == "erase")
        self.btn_restore.setChecked(tool == "restore")

    def _on_brush(self) -> None:
        self.view.set_brush_px(int(self.sp_brush.value()))

    def _on_mask_changed(self, rect: QRect) -> None:
        """掩码被修改（只用于刷新信息与按钮状态）。"""
        self._update_buttons()
        self._update_info()

    def _on_before_patch(self, rect: QRect, before) -> None:
        """记录撤销点：**修改前**的像素副本。

        必须用"修改前"的值，否则撤销时写回去的还是修改后的内容，
        等于没撤销（这是第一版的 bug）。
        """
        if before is None:
            return
        self._undo.append((QRect(rect), np.array(before, copy=True)))
        if len(self._undo) > 60:
            self._undo.pop(0)
        self._redo.clear()
        self._update_buttons()
        self._update_info()

    # ---- 撤销 / 重做 ---------------------------------------------------
    def _undo_step(self) -> None:
        if not self._undo:
            return
        rect, before = self._undo.pop()
        alpha = self.view.alpha_full()
        if alpha is None:
            return
        x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
        current = alpha[y:y + h, x:x + w].copy()
        alpha[y:y + h, x:x + w] = before
        self._redo.append((QRect(rect), current))
        self.view.refresh_region(x, y, w, h)
        self._update_buttons()
        self._update_info()

    def _redo_step(self) -> None:
        if not self._redo:
            return
        rect, after = self._redo.pop()
        alpha = self.view.alpha_full()
        if alpha is None:
            return
        x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
        before = alpha[y:y + h, x:x + w].copy()
        alpha[y:y + h, x:x + w] = after
        self._undo.append((QRect(rect), before))
        self.view.refresh_region(x, y, w, h)
        self._update_buttons()
        self._update_info()

    def _update_buttons(self) -> None:
        self.btn_undo.setEnabled(bool(self._undo))
        self.btn_redo.setEnabled(bool(self._redo))

    # ---------------- 信息 / 保存 ----------------
    def _update_info(self, bg=None) -> None:
        alpha = self.view.alpha_full()
        if alpha is None:
            return
        h, w = alpha.shape[:2]
        # 🔴 TiledMask 不是 ndarray：`alpha == 0` 返回 False（对象比较），
        # count_nonzero 得到 0 —— 会显示"透明 0.0%"。
        # 必须走它自己的 count_zero()。
        if hasattr(alpha, "count_zero"):
            transparent = int(alpha.count_zero())
        else:
            transparent = int(np.count_nonzero(alpha == 0))
        total = max(1, h * w)
        parts = [f"{w}×{h}", f"透明 {transparent * 100.0 / total:.1f}%"]
        if bg is not None:
            parts.insert(0, f"背景色 RGB({bg[0]}, {bg[1]}, {bg[2]})")
        if self._undo:
            parts.append(f"手工修改 {len(self._undo)} 步")
        self.lbl_info.setText("　·　".join(parts))

    def _save(self) -> None:
        alpha = self.view.alpha_array()
        if alpha is None or self._src is None:
            return
        name = Path(self._source_name).stem if self._source_name else "image"
        default = str(Path.home() / f"{name}_cutout.png")
        path, _ = QFileDialog.getSaveFileName(
            self, "保存透明 PNG", default, "PNG 图片 (*.png)")
        if not path:
            return
        try:
            from ..core.png_writer import write_rgba_png
            if self.chk_crop.isChecked():
                rgba = np.empty((alpha.shape[0], alpha.shape[1], 4), np.uint8)
                rgba[:, :, :3] = self._src
                rgba[:, :, 3] = alpha
                out = crop_to_content(rgba)
                write_rgba_png(path, out[:, :, :3], out[:, :, 3])
            else:
                write_rgba_png(path, self._src, alpha)
        except Exception as exc:
            QMessageBox.warning(self, "保存失败", str(exc))
            return
        QMessageBox.information(self, "已保存", f"透明底 PNG 已保存：\n{path}")

    # ---------------- 快捷键 ----------------
    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key == Qt.Key.Key_E:
            self._set_tool("erase")
            event.accept()
            return
        if key == Qt.Key.Key_B:
            self._set_tool("restore")
            event.accept()
            return
        if key == Qt.Key.Key_Z and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self._undo_step()
            event.accept()
            return
        if key == Qt.Key.Key_Y and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self._redo_step()
            event.accept()
            return
        if key == Qt.Key.Key_R and not (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            self._reset_alpha()
            event.accept()
            return
        super().keyPressEvent(event)
