from __future__ import annotations

"""检查更新对话框：检查 → 显示版本说明 → 下载（带进度）→ 安装/提示。"""

import sys
from pathlib import Path

from PySide6.QtCore import (QMetaObject, QObject, QThread, QTimer, Qt, Signal,
                            Slot)
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QDialogButtonBox,
                               QGroupBox, QHBoxLayout, QLabel, QMessageBox,
                               QProgressBar, QPushButton, QTextBrowser,
                               QVBoxLayout, QWidget)

from .. import APP_VERSION_DISPLAY, __version__
from ..config import settings
from ..core import updater
from ..core.errors import friendly_error
from ..core.updater import ReleaseInfo, ReleaseAsset, UpdateError


class _CheckWorker(QObject):
    done = Signal(object, object)      # (ReleaseInfo|None, error|None)

    @Slot()
    def start(self) -> None:
        """在 **worker 线程**执行（由 invokeMethod + QueuedConnection 触发）。"""
        try:
            rel = updater.fetch_latest(__version__, include_prerelease=True)
            self.done.emit(rel, None)
        except Exception as exc:                       # noqa: BLE001
            self.done.emit(None, exc)


class _DownloadWorker(QObject):
    progress = Signal(int, int)
    done = Signal(object, object)      # (Path|None, error|None)

    def __init__(self, asset: ReleaseAsset, checksum: str | None, dest: Path) -> None:
        super().__init__()
        self._asset = asset
        self._checksum = checksum
        self._dest = dest
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    @Slot()
    def start(self) -> None:
        try:
            f = updater.download_asset(
                self._asset, self._dest,
                progress=lambda d, t: self.progress.emit(d, t),
                is_cancelled=lambda: self._cancel,
            )
            if self._checksum:
                updater.verify_checksum(f, self._checksum)
            self.done.emit(f, None)
        except Exception as exc:                       # noqa: BLE001
            self.done.emit(None, exc)


class UpdateDialog(QDialog):
    def __init__(self, parent: QWidget | None = None,
                 *, auto_check: bool = True) -> None:
        super().__init__(parent)
        self.setWindowTitle("检查更新")
        self.resize(620, 560)
        self._rel: ReleaseInfo | None = None
        self._asset: ReleaseAsset | None = None
        self._file: Path | None = None
        self._thread: QThread | None = None
        self._worker = None
        self._kind = updater.detect_install_kind()

        self._build()
        if auto_check:
            self._check()

    # ---------------- 构建 ----------------
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(10)

        self._lbl_cur = QLabel(
            f"当前版本 <b>{APP_VERSION_DISPLAY}</b>　·　"
            f"{updater.current_platform()} {updater.current_arch()}　·　"
            f"{'安装版' if self._kind == 'installed' else '免安装版'}")
        root.addWidget(self._lbl_cur)

        self._lbl_state = QLabel("正在检查…")
        self._lbl_state.setObjectName("title")
        root.addWidget(self._lbl_state)

        # ---- 下载加速 ----
        g_mirror = QGroupBox("下载加速")
        hm = QHBoxLayout(g_mirror)
        self.chk_mirror = QCheckBox("使用 GitHub 加速镜像")
        self.chk_mirror.setChecked(bool(settings().get("update_use_mirror", True)))
        self.chk_mirror.toggled.connect(self._toggle_mirror)
        hm.addWidget(self.chk_mirror)
        self.lbl_mirror = QLabel(self._mirror_text())
        self.lbl_mirror.setObjectName("hint")
        hm.addWidget(self.lbl_mirror, 1)
        self._mirror_edit = QPushButton("配置镜像…")
        self._mirror_edit.setToolTip("自定义镜像地址列表")
        self._mirror_edit.clicked.connect(self._edit_mirrors)
        hm.addWidget(self._mirror_edit)
        root.addWidget(g_mirror)

        self._notes = QTextBrowser()
        self._notes.setOpenExternalLinks(True)
        self._notes.setVisible(False)
        root.addWidget(self._notes, 1)

        self._bar = QProgressBar()
        self._bar.setVisible(False)
        self._bar.setTextVisible(True)
        root.addWidget(self._bar)

        self._lbl_detail = QLabel("")
        self._lbl_detail.setObjectName("hint")
        self._lbl_detail.setWordWrap(True)
        root.addWidget(self._lbl_detail)

        row = QHBoxLayout()
        self._btn_page = QPushButton("打开发布页")
        self._btn_page.setVisible(False)
        self._btn_page.clicked.connect(self._open_page)
        row.addWidget(self._btn_page)
        row.addStretch(1)

        self._buttons = QDialogButtonBox()
        self._btn_action = QPushButton("下载并安装")
        self._btn_action.setDefault(True)
        self._btn_action.setVisible(False)
        self._btn_action.clicked.connect(self._start_download)
        self._btn_close = QPushButton("关闭")
        self._btn_close.clicked.connect(self.reject)
        self._buttons.addButton(self._btn_action,
                                QDialogButtonBox.ButtonRole.AcceptRole)
        self._buttons.addButton(self._btn_close,
                                QDialogButtonBox.ButtonRole.RejectRole)
        row.addWidget(self._buttons)
        root.addLayout(row)

    # ---------------- 下载加速 ----------------
    def _mirror_text(self) -> str:
        mirrors = updater.get_mirrors()
        if not mirrors:
            return "（当前只用直连 GitHub）"
        return "　" + "、".join(m.rstrip("/").replace("https://", "") for m in mirrors[:3]) \
            + ("…" if len(mirrors) > 3 else "")

    def _toggle_mirror(self, on: bool) -> None:
        """开关加速。

        两种状态都要更新提示文案 —— 之前只在"关闭"时写 _lbl_detail，
        重新勾选后那句"已关闭加速，下载将直连 GitHub"还留在界面上，
        看起来像没生效。
        """
        s = settings()
        s.set("update_use_mirror", bool(on))
        s.save()
        self.lbl_mirror.setText(self._mirror_text())
        if on:
            n = len(updater.get_mirrors())
            self._lbl_detail.setText(
                f"已开启加速：下载会依次尝试 {n} 个镜像，失败自动回退直连 GitHub。")
        else:
            self._lbl_detail.setText("已关闭加速，下载将直连 GitHub。")

    def _edit_mirrors(self) -> None:
        """编辑自定义镜像列表。"""
        from .settings_dialog import MirrorListDialog

        s = settings()
        current = s.get("update_mirrors", "") or ""
        dlg = MirrorListDialog(current, self)
        if dlg.exec() != MirrorListDialog.DialogCode.Accepted:
            return
        s.set("update_mirrors", dlg.value())
        s.save()
        self.lbl_mirror.setText(self._mirror_text())
        self._lbl_detail.setText(
            "镜像列表已保存。下次下载时生效。")
        self._mirror_edit.setText(dlg.summary())

    # ---------------- 检查 ----------------
    def _check(self) -> None:
        # 🔴 QThread **必须给 parent**（= 对话框），否则：
        #   self._thread = None 之后 QThread 立刻被 GC 回收，
        #   而线程还在跑 → "QThread: Destroyed while thread is still running" → 崩溃。
        # 同理 worker 也要有 parent，否则 moveToThread 后没人持有它。
        self._thread = QThread(self)
        # worker **不能有 parent**：它 moveToThread 到了 worker 线程，
        # 而 parent 必须在 GUI 线程，Qt 会报
        # "Cannot create children for a parent that is in a different thread"。
        # 生命周期靠 self._worker 持有引用 + finished 时 deleteLater。
        self._worker = _CheckWorker()
        self._worker.moveToThread(self._thread)
        # 🔴 触发 worker 的正确姿势：`invokeMethod(..., QueuedConnection)`。
        #
        # 三种写法的坑（都实测踩过）：
        #  a) thread.started.connect(worker.run)
        #     → run 是普通 Python 方法不是槽，started 在 **GUI 线程**处理，
        #       网络请求在 GUI 线程同步跑（界面卡死）；
        #  b) QTimer.singleShot(0, worker.run)
        #     → 静态重载会把 receiver 当成**当前线程**的 child，
        #       在 worker 线程里建出跨线程对象 → Qt 报
        #       "Cannot create children for a parent that is in a different thread"；
        #  c) QTimer(worker) 实例
        #     → 同 b，parent 线程归属错乱。
        #
        # invokeMethod + QueuedConnection 是 Qt 官方推荐做法：
        # 事件投递给 worker 所在线程的事件循环，在那里执行 start()。
        QMetaObject.invokeMethod(self._worker, "start",
                                Qt.ConnectionType.QueuedConnection)
        self._thread.start()
        self._worker.done.connect(self._on_checked)
        self._thread.finished.connect(self._on_thread_finished)

    def _on_checked(self, rel: ReleaseInfo | None, err: Exception | None) -> None:
        # 注意：**不要**在这里 wait 线程（会阻塞 GUI 线程）。
        # 只请求退出；对象回收交给 _on_thread_finished。
        self._request_quit()
        if err is not None:
            self._lbl_state.setText("检查失败")
            msg = str(err) if isinstance(err, UpdateError) else friendly_error(err)
            self._lbl_detail.setText(msg)
            self._btn_action.setVisible(False)
            return
        if rel is None:
            self._lbl_state.setText(f"已是最新版本（{APP_VERSION_DISPLAY}）")
            self._lbl_detail.setText("没有发现更新的版本。")
            return

        self._rel = rel
        self._asset = rel.pick_asset(self._kind)
        self._lbl_state.setText(f"发现新版本 {rel.version}")
        body = rel.notes.strip() or "(本次发布没有填写说明)"
        extra = ""
        if self._asset is None:
            extra = ("<p style='color:#e0a15c'><b>没有找到适配本平台的产物。</b>"
                     "可以打开发布页手动选择。</p>")
        elif self._kind == "portable":
            extra = ("<p style='color:#9aa0a8'>当前是<b>免安装版</b>："
                     "新版会下载到本地，需要你手动替换文件"
                     "（程序正在运行，无法自我覆盖）。</p>")
        else:
            extra = ("<p style='color:#9aa0a8'>当前是<b>安装版</b>："
                     "下载完成后会自动启动安装程序，Lumen 会先退出。</p>")

        size = updater.human_size(self._asset.size) if self._asset else "—"
        self._notes.setHtml(
            f"<div style='line-height:1.6'>{extra}"
            f"<p><b>本次更新内容</b></p>"
            f"<pre style='white-space:pre-wrap;font-size:12px'>{body}</pre>"
            f"<p style='color:#9aa0a8'>下载体积约 {size}</p></div>")
        self._notes.setVisible(True)
        self._btn_page.setVisible(True)
        self._btn_action.setVisible(self._asset is not None)
        self._btn_action.setText("下载并安装" if self._kind == "installed"
                                 else "下载新版本")

    # ---------------- 下载 ----------------
    def _start_download(self) -> None:
        if not self._rel or not self._asset:
            return
        self._btn_action.setEnabled(False)
        self._btn_close.setEnabled(False)
        self._bar.setVisible(True)
        self._bar.setRange(0, 100)
        self._bar.setValue(0)
        self._lbl_detail.setText("正在准备下载…")

        checksum = None
        ca = self._rel.checksum_asset()
        if ca:
            try:
                raw = updater._get(ca.url, raw=True).decode("utf-8", "replace")
                sums = updater.parse_checksums(raw)
                checksum = sums.get(self._asset.name)
            except Exception:                          # noqa: BLE001
                checksum = None
        if checksum is None:
            self._lbl_detail.setText("注意：本次发布没有可用校验和，将跳过校验。")

        try:
            updater.cleanup_old_downloads()
            dest_dir = updater.update_cache_dir()
            self._thread = QThread(self)
            self._worker = _DownloadWorker(self._asset, checksum, dest_dir)
            self._worker.moveToThread(self._thread)
            # 同 _check：用 invokeMethod + QueuedConnection 在 worker 线程触发
            QMetaObject.invokeMethod(self._worker, "start",
                                    Qt.ConnectionType.QueuedConnection)
            self._worker.progress.connect(self._on_progress)
            self._worker.done.connect(self._on_downloaded)
            self._thread.finished.connect(self._on_thread_finished)
            self._thread.start()
        except Exception as exc:                       # noqa: BLE001
            # 下载目录建不出来（磁盘满/无权限）或线程起不来：恢复界面 + 人话
            self._thread = None
            self._worker = None
            self._bar.setVisible(False)
            self._btn_action.setEnabled(True)
            self._btn_close.setEnabled(True)
            self._lbl_state.setText("下载失败")
            msg = str(exc) if isinstance(exc, UpdateError) else friendly_error(exc)
            self._lbl_detail.setText(msg)

    def _on_progress(self, done: int, total: int) -> None:
        if total > 0:
            self._bar.setMaximum(total)
            self._bar.setValue(done)
            pct = done * 100 // total
            self._bar.setFormat(f"{pct}%  "
                                f"{updater.human_size(done)} / "
                                f"{updater.human_size(total)}")
        else:
            self._bar.setFormat(updater.human_size(done))

    def _on_downloaded(self, f: Path | None, err: Exception | None) -> None:
        self._request_quit()
        self._btn_close.setEnabled(True)
        self._bar.setVisible(False)

        if err is not None:
            self._lbl_state.setText("下载失败")
            msg = str(err) if isinstance(err, UpdateError) else friendly_error(err)
            self._lbl_detail.setText(msg)
            self._btn_action.setEnabled(True)
            return

        self._file = f
        self._lbl_state.setText("下载完成")

        if self._kind == "installed":
            ok = QMessageBox.question(
                self, "准备安装",
                f"新版本已下载并校验通过：\n{f}\n\n"
                "现在启动安装程序？\n\n"
                "Lumen 会先关闭，安装完成后重新打开即可用新版。",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if ok != QMessageBox.StandardButton.Yes:
                self._lbl_detail.setText(f"安装包已保存到：\n{f}")
                self._btn_action.setEnabled(True)
                return
            try:
                updater.launch_installer(f, silent=False)
            except Exception as exc:                   # noqa: BLE001
                QMessageBox.warning(self, "无法启动安装程序", str(exc))
                self._lbl_detail.setText(f"请手动运行：\n{f}")
                self._btn_action.setEnabled(True)
                return
            # 安装器已拉起，本进程退出，让出文件占用
            QApplication.quit()
            return

        # 免安装版：只能提示手动替换
        self._lbl_detail.setText(updater.install_hint(f))
        self._btn_action.setEnabled(True)
        self._btn_action.setText("打开所在文件夹")
        try:
            self._btn_action.clicked.disconnect()
        except (RuntimeError, TypeError):
            pass
        self._btn_action.clicked.connect(self._open_folder)

    # ---------------- 杂项 ----------------
    def _open_page(self) -> None:
        if not self._rel or not self._rel.page_url:
            return
        import webbrowser
        webbrowser.open(self._rel.page_url)

    def _open_folder(self) -> None:
        if not self._file:
            return
        import subprocess
        d = str(self._file.parent)
        try:
            if sys.platform == "win32":
                subprocess.Popen(["explorer", "/select,", str(self._file)])
            elif sys.platform == "darwin":
                subprocess.Popen(["open", "-R", str(self._file)])
            else:
                subprocess.Popen(["xdg-open", d])
        except Exception as exc:                       # noqa: BLE001
            self._lbl_detail.setText(
                f"无法打开所在文件夹：{friendly_error(exc)}\n"
                f"文件位置：{self._file}")

    def _request_quit(self) -> None:
        """请求 worker 线程的事件循环退出（不阻塞 GUI 线程）。"""
        t = self._thread
        if t is None:
            return
        try:
            t.quit()
        except RuntimeError:
            pass

    def _on_thread_finished(self) -> None:
        """worker 线程真正结束后回收对象。"""
        t = self._thread
        self._thread = None
        w = self._worker
        self._worker = None
        if w is not None:
            try:
                w.deleteLater()
            except RuntimeError:
                pass
        if t is not None:
            try:
                t.deleteLater()
            except RuntimeError:
                pass
        self._worker = None

    def closeEvent(self, event) -> None:
        if isinstance(self._worker, _DownloadWorker):
            self._worker.cancel()
        # 只请求退出，不 wait（否则阻塞 GUI 线程）
        self._request_quit()
        super().closeEvent(event)
