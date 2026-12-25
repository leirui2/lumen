from __future__ import annotations

"""批量导出对话框：格式/位深/缩放/命名 + 后台线程 + 进度 + 可取消。"""

import time
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Qt, Signal
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDialog,
                               QDialogButtonBox, QFileDialog, QFormLayout,
                               QGroupBox, QHBoxLayout, QLabel, QLineEdit,
                               QMessageBox, QPlainTextEdit, QProgressBar,
                               QRadioButton, QSpinBox, QVBoxLayout, QWidget)

from ..core.export import (FORMATS, FORMAT_LABELS, NAMING_LABELS,
                           ON_EXISTS_LABELS, WINDOW_LABELS, ExportItemResult,
                           ExportOptions, ExportReport, estimate_output_size,
                           export_files)
from ..core.errors import friendly_error
from ..core.registry import open_source


class _Worker(QObject):
    progress = Signal(int, int, str, bool)     # done, total, text, ok
    finished = Signal(object)                  # ExportReport

    def __init__(self, files: list[Path], out_dir: Path, opts: ExportOptions,
                 raw_overrides: dict[str, dict] | None = None) -> None:
        super().__init__()
        self._files = files
        self._out = out_dir
        self._opts = opts
        self._raw_overrides = dict(raw_overrides or {})
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        def on_progress(done: int, total: int, res: ExportItemResult) -> None:
            if res.ok:
                txt = f"✓ {res.out.name if res.out else res.src.name}"
                if res.message:
                    txt += f"（{res.message}）"
            else:
                txt = f"✗ {res.src.name}：{res.message[:120]}"
            self.progress.emit(done, total, txt, res.ok)

        try:
            report = export_files(self._files, self._out, self._opts,
                                  progress=on_progress,
                                  is_cancelled=lambda: self._cancel,
                                  raw_overrides=self._raw_overrides)
        except Exception as exc:
            report = ExportReport()
            report.items.append(ExportItemResult(Path(""), None, False,
                                                friendly_error(exc), 0))
        self.finished.emit(report)


class ExportDialog(QDialog):
    def __init__(self, files: list[Path], parent: QWidget | None = None,
                 default_dir: Path | None = None,
                 raw_overrides: dict[str, dict] | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("批量导出")
        self.resize(660, 660)
        self._files = [Path(f) for f in files]
        self._raw_overrides = dict(raw_overrides or {})
        self._thread: QThread | None = None
        self._worker: _Worker | None = None
        self._report: ExportReport | None = None
        self._close_when_done = False

        self._build()
        self._sync_depth_choices()
        self._update_summary()

    # ---------------- 构建 ----------------
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(10)

        n = len(self._files)
        total_bytes = 0
        for f in self._files:
            try:
                total_bytes += f.stat().st_size
            except OSError:
                pass
        head = QLabel(f"<b>{n}</b> 个文件，共 <b>{total_bytes / 2**20:.1f} MB</b>")
        root.addWidget(head)

        # --- 输出目录 ---
        g_dir = QGroupBox("输出位置")
        h = QHBoxLayout(g_dir)
        self.ed_out = QLineEdit(str(self._guess_dir()))
        btn = QDialogButtonBox(QDialogButtonBox.StandardButton.Open)
        btn.clicked.connect(self._pick_dir)
        h.addWidget(self.ed_out, 1)
        h.addWidget(btn)
        root.addWidget(g_dir)

        # --- 格式 ---
        g_fmt = QGroupBox("输出格式")
        form = QFormLayout(g_fmt)
        self.cb_fmt = QComboBox()
        for key, label in FORMAT_LABELS.items():
            self.cb_fmt.addItem(label, key)
        self.cb_fmt.currentIndexChanged.connect(self._sync_depth_choices)
        form.addRow("格式", self.cb_fmt)
        self.cb_depth = QComboBox()
        form.addRow("位深", self.cb_depth)

        self.sp_quality = QSpinBox()
        self.sp_quality.setRange(50, 100)
        self.sp_quality.setValue(92)
        self.sp_quality.setSuffix(" %")
        form.addRow("质量（有损格式）", self.sp_quality)
        self.cb_fmt.currentIndexChanged.connect(self._sync_quality_state)
        root.addWidget(g_fmt)

        # --- 尺寸 ---
        g_size = QGroupBox("尺寸")
        hs = QHBoxLayout(g_size)
        self.rb_orig = QRadioButton("原始尺寸（不缩放）")
        self.rb_max = QRadioButton("限制长边")
        self.sp_max = QSpinBox()
        self.sp_max.setRange(64, 16384)
        self.sp_max.setValue(2048)
        self.sp_max.setSuffix(" px")
        self.sp_max.setEnabled(False)
        self.rb_orig.setChecked(True)
        self.rb_orig.toggled.connect(lambda on: self.sp_max.setEnabled(not on))
        hs.addWidget(self.rb_orig)
        hs.addSpacing(16)
        hs.addWidget(self.rb_max)
        hs.addWidget(self.sp_max)
        hs.addStretch(1)
        root.addWidget(g_size)

        # --- 命名 ---
        g_name = QGroupBox("命名与冲突")
        form2 = QFormLayout(g_name)
        self.cb_naming = QComboBox()
        for key, label in NAMING_LABELS.items():
            self.cb_naming.addItem(label, key)
        self.cb_naming.currentIndexChanged.connect(self._sync_naming_state)
        form2.addRow("命名", self.cb_naming)

        hpre = QHBoxLayout()
        self.ed_prefix = QLineEdit("export")
        self.ed_prefix.setEnabled(False)
        self.sp_start = QSpinBox()
        self.sp_start.setRange(0, 999999)
        self.sp_start.setValue(1)
        self.sp_start.setMinimumWidth(80)
        # 前缀框吃掉余量，序号框定宽 —— 否则窄窗口下"起始序号"标签
        # 会被挤到前缀框文字上。
        hpre.addWidget(self.ed_prefix, 1)
        lbl_start = QLabel("起始序号")
        lbl_start.setMinimumWidth(56)
        hpre.addWidget(lbl_start)
        hpre.addWidget(self.sp_start)
        form2.addRow("前缀 / 序号", hpre)

        self.cb_exists = QComboBox()
        for key, label in ON_EXISTS_LABELS.items():
            self.cb_exists.addItem(label, key)
        form2.addRow("同名文件", self.cb_exists)
        root.addWidget(g_name)

        # --- 窗（仅 DICOM 有意义）---
        g_win = QGroupBox("窗宽窗位（DICOM 8bit 导出时生效）")
        hw = QHBoxLayout(g_win)
        self.cb_window = QComboBox()
        for key, label in WINDOW_LABELS.items():
            self.cb_window.addItem(label, key)
        hw.addWidget(self.cb_window, 1)
        root.addWidget(g_win)
        self.g_win = g_win

        self.chk_frames = QCheckBox("多帧文件展开为多张（DICOM 序列）")
        self.chk_frames.setChecked(True)
        root.addWidget(self.chk_frames)

        # --- 抠图 ---
        g_cut = QGroupBox("自动抠图（纯色背景转透明）")
        form3 = QFormLayout(g_cut)
        self.chk_cutout = QCheckBox("启用抠图")
        self.chk_cutout.setChecked(False)
        self.chk_cutout.toggled.connect(self._sync_cutout_state)
        form3.addRow("", self.chk_cutout)

        self.sp_cut_tol = QSpinBox()
        self.sp_cut_tol.setRange(0, 255)
        self.sp_cut_tol.setValue(24)
        self.sp_cut_tol.setSuffix(" / 255")
        form3.addRow("容差", self.sp_cut_tol)

        self.sp_cut_feather = QSpinBox()
        self.sp_cut_feather.setRange(0, 64)
        self.sp_cut_feather.setValue(1)
        self.sp_cut_feather.setSuffix(" px")
        form3.addRow("边缘羽化", self.sp_cut_feather)

        self.chk_cut_crop = QCheckBox("裁掉透明边")
        self.chk_cut_crop.setChecked(False)
        form3.addRow("", self.chk_cut_crop)
        root.addWidget(g_cut)
        self.g_cut = g_cut

        # --- 提示 ---
        # 必须在抠图组之后创建：_sync_cutout_state() 会调 _update_summary()，
        # 而后者要写 lbl_note。
        self.lbl_note = QLabel()
        self.lbl_note.setWordWrap(True)
        self.lbl_note.setObjectName("hint")
        root.addWidget(self.lbl_note)

        self._sync_cutout_state()

        # --- 进度 ---
        self.bar = QProgressBar()
        self.bar.setVisible(False)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(500)
        self.log.setVisible(False)
        self.log.setMinimumHeight(150)
        root.addWidget(self.bar)
        root.addWidget(self.log, 1)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("开始导出")
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("关闭")
        self.buttons.accepted.connect(self._start)
        self.buttons.rejected.connect(self._on_close)
        root.addWidget(self.buttons)

        self._has_dicom = any(f.suffix.lower() in (".dcm", ".dicom", ".ima") for f in self._files)
        self.g_win.setVisible(self._has_dicom)

    def _guess_dir(self) -> Path:
        if self._files:
            base = self._files[0].parent
            return base / "导出"
        return Path.home() / "导出"

    # ---------------- 联动 ----------------
    def _current_fmt(self) -> str:
        return self.cb_fmt.currentData() or "png"

    def _sync_depth_choices(self) -> None:
        fmt = self._current_fmt()
        depths = FORMATS[fmt][1]
        cur = self.cb_depth.currentData()
        self.cb_depth.blockSignals(True)
        self.cb_depth.clear()
        for d in depths:
            self.cb_depth.addItem(f"{d} bit" + ("（原始位深，无损）" if d == 16 else "（屏幕所见）"), d)
        if cur in depths:
            self.cb_depth.setCurrentIndex(depths.index(cur))
        else:
            # 从 16bit 格式切到 JPEG 时落到 8bit
            self.cb_depth.setCurrentIndex(0)
        self.cb_depth.blockSignals(False)
        self._sync_quality_state()
        self._sync_cutout_state()
        self._update_summary()

    def _sync_quality_state(self) -> None:
        fmt = self._current_fmt()
        self.sp_quality.setEnabled(fmt in ("jpeg", "webp"))

    def _sync_naming_state(self) -> None:
        naming = self.cb_naming.currentData()
        self.ed_prefix.setEnabled(naming == "prefix")
        self.sp_start.setEnabled(naming != "original")

    def _sync_cutout_state(self) -> None:
        """抠图需要 alpha 通道，只有 PNG / TIFF / WebP 支持。"""
        on = self.chk_cutout.isChecked()
        self.sp_cut_tol.setEnabled(on)
        self.sp_cut_feather.setEnabled(on)
        self.chk_cut_crop.setEnabled(on)
        if on and self._current_fmt() not in ("png", "tiff", "webp"):
            self.lbl_note.setText(
                "抠图需要 alpha 通道，当前格式不支持。\n"
                "请改选 PNG / TIFF / WebP。")
        else:
            self._update_summary()

    def _options(self) -> ExportOptions:
        fmt = self._current_fmt()
        depth = self.cb_depth.currentData() or 8
        max_size = 0 if self.rb_orig.isChecked() else self.sp_max.value()
        return ExportOptions(
            fmt=fmt,
            depth=int(depth),
            quality=self.sp_quality.value(),
            max_size=max_size,
            naming=self.cb_naming.currentData() or "original",
            prefix=self.ed_prefix.text().strip() or "export",
            start=self.sp_start.value(),
            on_exists=self.cb_exists.currentData() or "rename",
            window_mode=self.cb_window.currentData() or "auto",
            expand_frames=self.chk_frames.isChecked(),
            cutout=self.chk_cutout.isChecked(),
            cutout_tolerance=int(self.sp_cut_tol.value()),
            cutout_edge_only=True,
            cutout_feather=int(self.sp_cut_feather.value()),
            cutout_crop=self.chk_cut_crop.isChecked(),
        )

    def _update_summary(self) -> None:
        opts = self._options()
        sample = 0
        for f in self._files[:1]:
            try:
                sample = f.stat().st_size
            except OSError:
                sample = 0
        est_each = estimate_output_size(self._files[0], opts) if self._files else "—"
        n = len(self._files)
        lines = [f"每张{sample and est_each or '—'}，{n} 张合计约见下（估算）。"]

        if opts.depth == 16:
            lines.append("16bit 导出写入原始像素值，不做窗映射，逐像素无损。")
        else:
            lines.append("8bit 导出是屏幕所见（已套窗宽窗位），256 级灰阶。")
        if opts.fmt == "jpeg":
            lines.append(f"JPEG 是有损压缩：质量 {opts.quality}% 实测 PSNR "
                         f"{'≈44dB（肉眼无差）' if opts.quality >= 92 else '≈42dB' if opts.quality >= 85 else '≈40dB'}。")
            lines.append("若怕失真，请改选 PNG 或 TIFF。")
        if opts.fmt in ("png", "tiff"):
            lines.append("无损压缩，画质零损失。")
        if opts.cutout:
            lines.append(f"已启用抠图：容差 {opts.cutout_tolerance}/255，"
                         f"羽化 {opts.cutout_feather}px，"
                         "只去掉与图像边缘连通的纯色背景。")
        self.lbl_note.setText("\n".join(lines))

    # ---------------- 动作 ----------------
    def _pick_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "选择输出目录", self.ed_out.text())
        if d:
            self.ed_out.setText(d)

    def _start(self) -> None:
        out_dir = Path(self.ed_out.text().strip())
        if not str(out_dir):
            QMessageBox.warning(self, "缺少输出目录", "请先选择输出目录。")
            return
        if out_dir.exists() and not out_dir.is_dir():
            QMessageBox.warning(
                self, "输出位置无效",
                f"输出位置是一个文件，不是文件夹：\n{out_dir}\n\n"
                "请改选一个目录。")
            return
        opts = self._options()
        try:
            opts.validate()
        except Exception as exc:
            QMessageBox.warning(self, "参数不合法", str(exc))
            return
        # 当前显示的窗（锁定模式用）
        from ..core.dicom import DicomSource
        for f in self._files:
            try:
                s = open_source(f)
                try:
                    if isinstance(s, DicomSource):
                        w = s.default_window()
                        if w:
                            opts.locked_window = w
                        break
                finally:
                    s.close()
            except Exception:
                continue

        self.bar.setVisible(True)
        self.log.setVisible(True)
        self.log.clear()
        self.bar.setRange(0, len(self._files))
        self.bar.setValue(0)
        for w in (self.cb_fmt, self.cb_depth, self.cb_naming, self.cb_exists,
                  self.cb_window, self.ed_out, self.ed_prefix, self.sp_max,
                  self.sp_quality, self.sp_start, self.rb_orig, self.rb_max,
                  self.chk_frames, self.chk_cutout, self.sp_cut_tol,
                  self.sp_cut_feather, self.chk_cut_crop):
            w.setEnabled(False)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("中止")

        self._close_when_done = False
        try:
            self._thread = QThread(self)
            self._worker = _Worker(self._files, out_dir, opts, self._raw_overrides)
            self._worker.moveToThread(self._thread)
            self._thread.started.connect(self._worker.run)
            self._worker.progress.connect(self._on_progress)
            self._worker.finished.connect(self._on_finished)
            self._thread.start()
        except Exception as exc:                          # noqa: BLE001
            # 线程起不来（系统资源耗尽等）：恢复界面并给可读提示，绝不崩。
            self._thread = None
            self._worker = None
            self.bar.setVisible(False)
            self.log.setVisible(False)
            for w in (self.cb_fmt, self.cb_depth, self.cb_naming, self.cb_exists,
                      self.cb_window, self.ed_out, self.ed_prefix, self.sp_max,
                      self.sp_quality, self.sp_start, self.rb_orig, self.rb_max,
                      self.chk_frames, self.chk_cutout, self.sp_cut_tol,
                      self.sp_cut_feather, self.chk_cut_crop):
                w.setEnabled(True)
            self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(True)
            self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("关闭")
            QMessageBox.warning(self, "导出无法启动", friendly_error(exc))

    def _on_progress(self, done: int, total: int, text: str, ok: bool) -> None:
        self.bar.setMaximum(total)
        self.bar.setValue(done)
        self.log.appendPlainText(text)

    def _on_finished(self, report: ExportReport) -> None:
        self._report = report
        if self._thread:
            self._thread.quit()
            self._thread.wait(3000)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("再次导出")
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(True)
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("关闭")
        for w in (self.cb_fmt, self.cb_depth, self.cb_naming, self.cb_exists,
                  self.cb_window, self.ed_out, self.ed_prefix, self.sp_max,
                  self.sp_quality, self.sp_start, self.rb_orig, self.rb_max,
                  self.chk_frames, self.chk_cutout, self.sp_cut_tol,
                  self.sp_cut_feather, self.chk_cut_crop):
            w.setEnabled(True)
        self.ed_prefix.setEnabled(self.cb_naming.currentData() == "prefix")
        self.sp_start.setEnabled(self.cb_naming.currentData() != "original")
        self.sp_max.setEnabled(not self.rb_orig.isChecked())
        self._sync_cutout_state()
        self._sync_quality_state()
        self.g_win.setVisible(self._has_dicom)

        summary = (f"完成：成功 {report.ok_count}，失败 {report.fail_count}，"
                   f"共写入 {report.total_bytes / 2**20:.2f} MB")
        if report.cancelled:
            summary = "已中止。" + summary
        self.log.appendPlainText("\n" + summary)
        self._thread = None
        self._worker = None
        if self._close_when_done:
            self.accept()

    def _on_close(self) -> None:
        if self._worker and self._thread and self._thread.isRunning():
            self._worker.cancel()
            # 不立即关闭：等后台线程退出后由 _on_finished 自动关窗，
            # 否则窗口先被销毁、线程还在跑后台任务。
            self._close_when_done = True
            self.lbl_note.setText("正在中止导出…")
            return
        self.accept()

    def closeEvent(self, event) -> None:
        t = self._thread
        if self._worker and t and t.isRunning():
            self._worker.cancel()
        if t is not None:
            try:
                if t.isRunning():
                    t.quit()
                    if not t.wait(3000):
                        # 线程还卡在解码里：不能直接销毁 QThread（"Destroyed while
                        # thread is still running" 会直接崩）。等它自然结束再回收。
                        self._close_when_done = True
                        self.lbl_note.setText("正在中止导出，完成后窗口会自动关闭…")
                        event.ignore()
                        return
            except RuntimeError:
                pass
            self._thread = None
            self._worker = None
        super().closeEvent(event)

    def report(self) -> ExportReport | None:
        return self._report
