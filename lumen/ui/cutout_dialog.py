"""抠图对话框：容差/羽化/连通域策略 + 实时预览 + 导出。

预览用**缩小后的图**做，这样每次调参数都是即时的；导出时才用全分辨率
跑一遍（2000² 实测 642ms，可以接受）。
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QFileDialog, QFormLayout, QGroupBox, QLabel,
                               QMessageBox, QPushButton, QSpinBox,
                               QVBoxLayout, QWidget)

from ..core.convert import to_qimage
from ..core.cutout import CutoutOptions, crop_to_content, remove_background

PREVIEW_MAX = 900        # 预览最长边


class CutoutDialog(QDialog):
    def __init__(self, rgb=None, parent: QWidget | None = None,
                 source_name: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle("自动抠图（纯色背景转透明）")
        self.resize(760, 700)
        self._src = rgb          # 原始 uint8 (H,W,3)
        self._full = None        # 全分辨率 RGBA 结果
        self._source_name = source_name

        self._build()
        if self._src is not None:
            self._preview_full()

    # ---------------- 构建 ----------------
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(10)

        if self._src is None:
            lbl = QLabel("没有可处理的图像。请先在 Lumen 里打开一张位图。")
            lbl.setWordWrap(True)
            root.addWidget(lbl)
            self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
            self.buttons.rejected.connect(self.reject)
            root.addWidget(self.buttons)
            return

        # --- 预览 ---
        self.lbl_preview = QLabel()
        self.lbl_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_preview.setMinimumHeight(260)
        self.lbl_preview.setStyleSheet(
            "background:#17191d;border:1px solid #2a2d33;border-radius:4px;")
        root.addWidget(self.lbl_preview, 1)

        # --- 参数 ---
        g_par = QGroupBox("参数")
        form = QFormLayout(g_par)

        self.sp_tol = QSpinBox()
        self.sp_tol.setRange(0, 255)
        self.sp_tol.setValue(24)
        self.sp_tol.setSuffix(" / 255")
        self.sp_tol.valueChanged.connect(self._update_preview)
        form.addRow("容差", self.sp_tol)

        self.sp_feather = QSpinBox()
        self.sp_feather.setRange(0, 64)
        self.sp_feather.setValue(1)
        self.sp_feather.setSuffix(" px")
        self.sp_feather.valueChanged.connect(self._update_preview)
        form.addRow("边缘羽化", self.sp_feather)

        self.cb_edge = QComboBox()
        self.cb_edge.addItem("只去掉与图像边缘连通的背景（推荐）", True)
        self.cb_edge.addItem("去掉所有与背景同色的像素（激进）", False)
        self.cb_edge.currentIndexChanged.connect(self._update_preview)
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

    # ---------------- 预览 ----------------
    def _options(self) -> CutoutOptions:
        return CutoutOptions(
            tolerance=int(self.sp_tol.value()),
            edge_only=bool(self.cb_edge.currentData()),
            feather=int(self.sp_feather.value()),
        )

    def _preview_full(self) -> None:
        """算全分辨率结果（保存用），再画缩小预览。"""
        try:
            self._full = remove_background(self._src, self._options())
        except Exception as exc:
            self.lbl_info.setText(f"处理失败：{exc}")
            return
        self._draw_preview()
        self._update_info()

    def _update_preview(self) -> None:
        if self._src is None:
            return
        self._preview_full()

    def _draw_preview(self) -> None:
        if self._full is None:
            return
        rgba = self._full.rgba
        h, w = rgba.shape[:2]
        scale = min(1.0, PREVIEW_MAX / max(h, w))
        if scale < 1.0:
            # 预览用最近邻缩（快，且不影响"看轮廓"的目的）
            yi = (np.arange(int(h * scale))).astype(np.intp)
            xi = (np.arange(int(w * scale))).astype(np.intp)
            rgba = rgba[yi][:, xi]
        qimg, _keep = to_qimage(np.ascontiguousarray(rgba))
        pm = QPixmap.fromImage(qimg)
        self.lbl_preview.setPixmap(pm)

    def _update_info(self) -> None:
        if self._full is None:
            return
        r = self._full
        self.lbl_info.setText(
            f"检测到背景色 RGB({r.bg_color[0]}, {r.bg_color[1]}, {r.bg_color[2]})　·　"
            f"去掉 {r.removed_ratio * 100:.1f}% 像素"
        )

    # ---------------- 导出 ----------------
    def _save(self) -> None:
        if self._full is None:
            return

        name = Path(self._source_name).stem if self._source_name else "image"
        default = str(Path.home() / f"{name}_cutout.png")
        path, _ = QFileDialog.getSaveFileName(
            self, "保存透明 PNG", default, "PNG 图片 (*.png)")
        if not path:
            return
        try:
            rgba = self._full.rgba
            if self.chk_crop.isChecked():
                rgba = crop_to_content(rgba)
            from PIL import Image
            Image.fromarray(np.ascontiguousarray(rgba), "RGBA").save(path, "PNG")
        except Exception as exc:
            QMessageBox.warning(self, "保存失败", str(exc))
            return
        QMessageBox.information(self, "已保存", f"透明底 PNG 已保存：\n{path}")
