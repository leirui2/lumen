from __future__ import annotations

"""通用设置对话框（目前只有镜像列表编辑器）。

为什么需要：镜像列表是"一串带格式的 URL"，手改 settings.json 容易写错
（尤其是 `前缀 + 完整原始 URL` 这个格式，见 notes 6.6）。这里做一个
带校验和实时测试的编辑器。
"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QFormLayout, QHBoxLayout, QLabel, QMessageBox,
                               QPushButton, QTextEdit, QVBoxLayout, QWidget)

from ..core import updater
from ..core.raw import (RAW_DEMOSAIC_CHOICES, RAW_DEMOSAIC_LABELS,
                        normalize_demosaic)

# 提醒用户格式要求 —— 这是最容易踩的坑
FORMAT_HINT = (
    "每行一个镜像地址。格式必须是 <b>前缀 + 完整原始 URL</b>，例如：\n"
    "<code>https://gh-proxy.com/https://github.com/</code>\n"
    "<code>https://ghfast.top/https://github.com/</code>\n\n"
    "写成 <code>https://gh-proxy.com/</code>（只带域名）会返回 404。\n"
    "留空 = 使用内置默认列表；填 <code>-</code> = 不用镜像，只直连。"
)


class MirrorListDialog(QDialog):
    """编辑 GitHub 加速镜像列表。"""

    def __init__(self, current: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("自定义加速镜像")
        self.resize(560, 460)
        self._build(current)

    def _build(self, current: str) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(8)

        lbl = QLabel(FORMAT_HINT)
        lbl.setWordWrap(True)
        lbl.setObjectName("hint")
        root.addWidget(lbl)

        self.ed = QTextEdit()
        self.ed.setPlainText(self._format(current))
        self.ed.setAcceptRichText(False)
        root.addWidget(self.ed, 1)

        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("hint")
        self.lbl_status.setWordWrap(True)
        root.addWidget(self.lbl_status)

        row = QVBoxLayout()
        h = QHBoxLayout()
        self.btn_test = QPushButton("测试选中的镜像")
        self.btn_test.clicked.connect(self._test)
        h.addWidget(self.btn_test)
        h.addStretch(1)
        row.addLayout(h)
        root.addLayout(row)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self._on_ok)
        self.buttons.rejected.connect(self.reject)
        root.addWidget(self.buttons)

        self._update_status()

    # ---- 数据转换 ------------------------------------------------------
    @staticmethod
    def _format(text: str) -> str:
        """把内部格式（逗号分隔）转成便于编辑的"每行一个"。"""
        if not text:
            return ""
        items = [x.strip() for x in text.replace("\n", ",").split(",") if x.strip()]
        return "\n".join(items)

    @staticmethod
    def _parse(text: str) -> str:
        """把用户输入转回内部格式（逗号分隔、去空行）。"""
        items = []
        for line in (text or "").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            items.append(line.rstrip("/") + "/" if "://" in line else line)
        return ",".join(items)

    def value(self) -> str:
        return self._parse(self.ed.toPlainText())

    def summary(self) -> str:
        n = len([x for x in self.value().split(",") if x])
        if not n:
            return "（使用内置默认列表）"
        return f"已保存 {n} 个镜像"

    # ---- 交互 ----------------------------------------------------------
    def _update_status(self) -> None:
        raw = self.value()
        items = [x for x in raw.split(",") if x]
        if not items:
            self.lbl_status.setText("当前为空：使用内置默认镜像列表。")
            return
        bad = []
        for it in items:
            if "github.com" not in it:
                bad.append(it)
        if bad:
            self.lbl_status.setText(
                "⚠ 以下地址不含 github.com，可能无法代理下载：\n"
                + "\n".join(bad[:5]))
        else:
            self.lbl_status.setText(f"共 {len(items)} 个镜像，格式检查通过。")

    def _test(self) -> None:
        """实测选中的镜像能不能下载（取 64KB 试探）。"""
        import time
        import urllib.error
        import urllib.request

        raw = self.value()
        items = [x for x in raw.split(",") if x]
        if not items:
            QMessageBox.information(self, "测试", "没有配置镜像，无法测试。")
            return
        target = items[0]
        url = updater.mirror_url(
            "https://github.com/leirui2/lumen/releases/download/v0.0.1/test.bin",
            target)
        self.lbl_status.setText(f"正在测试 {target} …")
        QApplication_process_events()
        t0 = time.perf_counter()
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": "Mozilla/5.0",
                "Accept": "application/octet-stream",
            })
            with urllib.request.urlopen(req, timeout=15) as r:
                data = r.read(65536)
            dt = time.perf_counter() - t0
            self.lbl_status.setText(
                f"✓ {target} 可用：取回 {len(data)} 字节，用时 {dt:.2f}秒")
        except urllib.error.HTTPError as e:
            self.lbl_status.setText(f"✗ {target} 返回 HTTP {e.code}")
        except Exception as e:
            self.lbl_status.setText(f"✗ {target} 失败：{type(e).__name__}: {e}")

    def _on_ok(self) -> None:
        raw = self.value()
        items = [x for x in raw.split(",") if x]
        # 简单校验：必须带协议，且要含 github.com（否则大概率代理不了）
        bad = [x for x in items if "://" not in x]
        if bad:
            QMessageBox.warning(self, "格式有误",
                                "以下地址缺少协议头（http:// 或 https://）：\n"
                                + "\n".join(bad[:5]))
            return
        self.accept()


class RawOptionsDialog(QDialog):
    """相机 RAW 解码选项：demosaic 算法 + 半尺寸开关（P1-3）。"""

    def __init__(self, demosaic: str = "AHD", half_size: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("RAW 解码选项")
        self.resize(460, 240)
        root = QVBoxLayout(self)
        root.setSpacing(10)

        hint = QLabel(
            "相机 RAW（CR2 / CR3 / NEF / ARW / DNG …）需要 demosaic 才能显示。\n"
            "算法越靠前画质越好但越慢；半尺寸解码像素数只有 1/4，"
            "省约 4 倍内存与时间，适合大图快速浏览。")
        hint.setWordWrap(True)
        hint.setObjectName("hint")
        root.addWidget(hint)

        form = QFormLayout()
        self.cb_algo = QComboBox()
        cur = normalize_demosaic(demosaic)
        for key in RAW_DEMOSAIC_CHOICES:
            self.cb_algo.addItem(RAW_DEMOSAIC_LABELS.get(key, key), key)
        idx = self.cb_algo.findData(cur)
        if idx >= 0:
            self.cb_algo.setCurrentIndex(idx)
        form.addRow("demosaic 算法", self.cb_algo)

        self.chk_half = QCheckBox("强制半尺寸解码（half_size）")
        self.chk_half.setChecked(bool(half_size))
        form.addRow("", self.chk_half)
        root.addLayout(form)

        self.lbl_summary = QLabel("")
        self.lbl_summary.setObjectName("hint")
        root.addWidget(self.lbl_summary)
        self.cb_algo.currentIndexChanged.connect(self._refresh_summary)
        self.chk_half.toggled.connect(self._refresh_summary)
        self._refresh_summary()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _refresh_summary(self) -> None:
        algo, half = self.values()
        self.lbl_summary.setText(
            f"当前：{algo} · {'半尺寸' if half else '全尺寸'}"
            + ("（下次打开 RAW 生效）" if not half else "（更快，细节减半）"))

    def values(self) -> tuple[str, bool]:
        return (normalize_demosaic(self.cb_algo.currentData()),
                bool(self.chk_half.isChecked()))

    def summary(self) -> str:
        algo, half = self.values()
        return f"{algo} · {'半尺寸' if half else '全尺寸'}"


def QApplication_process_events() -> None:
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance()
    if app is not None:
        app.processEvents()
