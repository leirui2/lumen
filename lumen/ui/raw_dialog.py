from __future__ import annotations

"""无头 RAW 的「RAW 参数」对话框（仿 ImageJ 的 Import → Raw）。

每次打开裸 .raw 都先经过这里，而不是悄悄按推断直接开：
- 参数来源优先「之前的描述文件 .raw.json」，没有就「自动推断」（前缀 / 字节数），
  两者都在顶部标明来源，用户可二次确认，也可直接改；
- 实时按「偏移 + 宽×高×通道×字节 == 文件大小」校验，不吻合时禁用「确认打开」；
- 「保存参数到 .raw.json」按钮：手动修改后点一下即物理写盘，下次打开从文件读。
"""

from pathlib import Path

from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox,
                               QFormLayout, QLabel, QPushButton, QSpinBox,
                               QVBoxLayout, QWidget)

from ..core.bareraw import (SIDECAR_TEMPLATE, propose_geometry,
                            validate_geometry, write_sidecar)

BIT_DEPTH_CHOICES = (
    ("8 bit（每通道 1 字节）", 8),
    ("16 bit（每通道 2 字节，工业 RAW 常见）", 16),
    ("32 bit 浮点（每通道 4 字节）", 32),
)
CHANNEL_CHOICES = (
    ("1（灰度）", 1),
    ("3（RGB 交错）", 3),
    ("4（RGBA 交错）", 4),
)
BYTE_ORDER_CHOICES = (
    ("小端（little，常见）", "little"),
    ("大端（big）", "big"),
)


class RawGeometryDialog(QDialog):
    """展示（描述文件 / 自动推断）并确认裸 RAW 的尺寸参数。"""

    def __init__(self, path: str | Path, suggested: dict | None = None,
                 parent: QWidget | None = None,
                 initial: dict | None = None) -> None:
        super().__init__(parent)
        self.path = Path(path)
        try:
            self._file_size = self.path.stat().st_size
        except OSError:
            self._file_size = 0
        base, self.source_note = propose_geometry(self.path, suggested)
        if initial:
            merged = dict(SIDECAR_TEMPLATE)
            merged.update(initial)
            base, self.source_note = merged, "当前打开参数"
        self._saved_cfg: dict | None = None
        self.saved_path: Path | None = None

        self.setWindowTitle("RAW 参数 — 确认 / 修改后打开")
        self.resize(580, 430)
        root = QVBoxLayout(self)
        root.setSpacing(10)

        hint = QLabel(
            f"<b>{self.path.name}</b>　{self._file_size:,} 字节<br>"
            "裸 RAW 的宽×高来自文件头、描述文件或手动指定"
            "（与 ImageJ 的 Import → Raw 相同）。"
            "核对参数后点「确认打开」；不对可直接修改；"
            "想下次沿用，点「保存参数到 .raw.json」。")
        hint.setWordWrap(True)
        hint.setObjectName("hint")
        root.addWidget(hint)

        self.lbl_source = QLabel("参数来源：" + self.source_note)
        self.lbl_source.setWordWrap(True)
        self.lbl_source.setStyleSheet("color:#61afef;")
        root.addWidget(self.lbl_source)

        form = QFormLayout()

        self.sp_width = QSpinBox()
        self.sp_width.setRange(1, 100_000)
        self.sp_width.setSuffix(" px")
        self.sp_width.setValue(max(1, int(base.get("width") or 1000)))
        form.addRow("宽（width）", self.sp_width)

        self.sp_height = QSpinBox()
        self.sp_height.setRange(1, 100_000)
        self.sp_height.setSuffix(" px")
        self.sp_height.setValue(max(1, int(base.get("height") or 1500)))
        form.addRow("高（height）", self.sp_height)

        self.cb_bits = QComboBox()
        for label, val in BIT_DEPTH_CHOICES:
            self.cb_bits.addItem(label, val)
        idx = self.cb_bits.findData(int(base.get("bit_depth") or 16))
        self.cb_bits.setCurrentIndex(idx if idx >= 0 else 1)
        form.addRow("位深", self.cb_bits)

        self.cb_channels = QComboBox()
        for label, val in CHANNEL_CHOICES:
            self.cb_channels.addItem(label, val)
        idx = self.cb_channels.findData(int(base.get("channels") or 1))
        self.cb_channels.setCurrentIndex(idx if idx >= 0 else 0)
        form.addRow("通道", self.cb_channels)

        self.cb_order = QComboBox()
        for label, val in BYTE_ORDER_CHOICES:
            self.cb_order.addItem(label, val)
        order = str(base.get("byte_order", "little") or "little").lower()
        idx = self.cb_order.findData(
            "little" if order.startswith("l") else "big")
        self.cb_order.setCurrentIndex(idx if idx >= 0 else 0)
        form.addRow("字节序", self.cb_order)

        self.sp_header = QSpinBox()
        self.sp_header.setRange(0, 2_000_000_000)
        self.sp_header.setSuffix(" B")
        self.sp_header.setValue(max(0, int(base.get("header_bytes") or 0)))
        form.addRow("文件头偏移（header_bytes）", self.sp_header)
        root.addLayout(form)

        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        root.addWidget(self.lbl_status)

        self.lbl_save = QLabel("")
        self.lbl_save.setWordWrap(True)
        root.addWidget(self.lbl_save)

        self._buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel)
        btn_ok = self._buttons.button(QDialogButtonBox.StandardButton.Ok)
        if btn_ok is not None:
            btn_ok.setText("确认打开")
        btn_cancel = self._buttons.button(QDialogButtonBox.StandardButton.Cancel)
        if btn_cancel is not None:
            btn_cancel.setText("取消")
        self.btn_save = QPushButton(f"保存参数到 {self.path.name}.json")
        self.btn_save.setToolTip(
            "把当前参数写入文件旁的描述文件，下次打开直接从它读取")
        self._buttons.addButton(self.btn_save,
                                QDialogButtonBox.ButtonRole.ActionRole)
        self._buttons.accepted.connect(self.accept)
        self._buttons.rejected.connect(self.reject)
        self.btn_save.clicked.connect(self._save_sidecar)
        root.addWidget(self._buttons)

        for sp in (self.sp_width, self.sp_height, self.sp_header):
            sp.valueChanged.connect(self._on_changed)
        for cb in (self.cb_bits, self.cb_channels, self.cb_order):
            cb.currentIndexChanged.connect(self._on_changed)
        self._revalidate()

    # ---- 取值 / 校验 ----------------------------------------------------
    def values(self) -> dict:
        cfg = dict(SIDECAR_TEMPLATE)
        cfg.update({
            "width": int(self.sp_width.value()),
            "height": int(self.sp_height.value()),
            "bit_depth": int(self.cb_bits.currentData()),
            "channels": int(self.cb_channels.currentData()),
            "byte_order": str(self.cb_order.currentData()),
            "header_bytes": int(self.sp_header.value()),
        })
        return cfg

    def validation(self) -> tuple[bool, str]:
        return validate_geometry(self.values(), self._file_size)

    def _on_changed(self) -> None:
        if self._saved_cfg is not None and self.values() != self._saved_cfg:
            self.lbl_save.setText("参数已修改，尚未保存（再点一次保存按钮）")
            self.lbl_save.setStyleSheet("color:#e5c07b;")
        self._revalidate()

    def _revalidate(self) -> None:
        ok, msg = self.validation()
        self.lbl_status.setText(("✓ " if ok else "✗ ") + msg)
        self.lbl_status.setStyleSheet(
            f"color:{'#98c379' if ok else '#e06c75'};")
        btn_ok = self._buttons.button(QDialogButtonBox.StandardButton.Ok)
        if btn_ok is not None:
            btn_ok.setEnabled(ok)
        self.btn_save.setEnabled(ok)

    # ---- 物理保存参数 ---------------------------------------------------
    def _save_sidecar(self) -> None:
        ok, msg = self.validation()
        if not ok:
            self.lbl_save.setText("✗ 参数无效，未保存：" + msg)
            self.lbl_save.setStyleSheet("color:#e06c75;")
            return
        cfg = self.values()
        try:
            target = write_sidecar(self.path, cfg)
        except OSError as exc:
            self.lbl_save.setText(f"✗ 保存失败：{exc}")
            self.lbl_save.setStyleSheet("color:#e06c75;")
            return
        self.saved_path = target
        self._saved_cfg = cfg
        self.source_note = f"描述文件 {target.name}"
        self.lbl_source.setText("参数来源：" + self.source_note)
        self.lbl_save.setText(f"✓ 已保存到 {target.name}（下次打开将从该文件读取）")
        self.lbl_save.setStyleSheet("color:#98c379;")
