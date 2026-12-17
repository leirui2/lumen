"""深色主题。看图软件必须让画面成为唯一焦点 —— UI 全部灰阶，不留彩色。

QSS 里的图片路径必须是**绝对路径**才可靠：Qt 的 QSS 相对路径基准是
进程工作目录，而不是样式表所在目录。所以这里在导入时把
``lumen/resources`` 解析成绝对路径再插进样式表。
"""

from __future__ import annotations

from pathlib import Path


def _res_path(name: str) -> str:
    """返回 resource 的绝对 POSIX 路径，供 QSS 的 url() 使用。"""
    import sys

    base = getattr(sys, "_MEIPASS", None)
    cands = []
    if base:
        cands += [Path(base) / "lumen" / "resources", Path(base) / "resources"]
    cands.append(Path(__file__).resolve().parent.parent / "resources")
    for d in cands:
        p = d / name
        if p.exists():
            return p.as_posix()
    return ""


_ARROW = _res_path("arrow_down.png")
_ARROW_UP = _res_path("arrow_up.png")
_ARROW_DIS = _res_path("arrow_down_disabled.png")
_CHECK = _res_path("check_white.png")


def _arrow_rule(path: str) -> str:
    if not path:
        return "image: none;"
    return 'image: url("%s");' % path


_TEMPLATE = """
QWidget { background: #1b1d21; color: #d7dae0; font-family: "Microsoft YaHei UI","Segoe UI"; font-size: 12px; }
QMainWindow::separator { background: #2a2d33; width: 1px; height: 1px; }
QToolBar { background: #212429; border: none; padding: 3px; spacing: 2px; }
QToolBar QToolButton { padding: 5px 8px; border-radius: 4px; color: #c8ccd4; }
QToolBar QToolButton:hover { background: #2e3238; }
QToolBar QToolButton:checked { background: #33465e; color: #ffffff; }
QToolButton:disabled { color: #5a5f68; }
QSplitter::handle { background: #2a2d33; }
QSplitter::handle:horizontal { width: 3px; }
QSplitter::handle:hover { background: #3d8bfd; }
QStatusBar { background: #212429; color: #a8adb6; }
QStatusBar::item { border: none; }
QTreeWidget, QListWidget { background: #17191d; border: 1px solid #2a2d33; outline: none; }
QTreeWidget::item, QListWidget::item { padding: 2px 4px; border-radius: 3px; }
QListWidget::item:selected { background: #33465e; color: #fff; }
QListWidget::item:hover { background: #24272c; }
QTreeWidget::item:selected { background: #33465e; color: #fff; }
QHeaderView::section { background: #212429; color: #9aa0a8; border: none; padding: 4px 6px; }
QScrollBar:vertical { background: #1b1d21; width: 10px; margin: 0; }
QScrollBar::handle:vertical { background: #3a3f47; min-height: 30px; border-radius: 5px; }
QScrollBar::handle:vertical:hover { background: #4a5059; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar:horizontal { background: #1b1d21; height: 10px; }
QScrollBar::handle:horizontal { background: #3a3f47; min-width: 30px; border-radius: 5px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QSlider::groove:horizontal { height: 4px; background: #2f333a; border-radius: 2px; }
QSlider::handle:horizontal { width: 12px; margin: -4px 0; border-radius: 6px; background: #5a6472; }
QSlider::handle:horizontal:hover { background: #3d8bfd; }
QLabel#hint { color: #6c727c; }
QLabel#title { color: #e6e8ec; font-weight: 600; }
QToolButton#histToggle { background: transparent; color: #c8ccd4; border: none;
    padding: 2px 4px; text-align: left; font-weight: 600; }
QToolButton#histToggle:hover { color: #ffffff; background: #24272c; border-radius: 3px; }
QToolButton#playToggle { background: #2f333a; color: #e2e5ea; border: 1px solid #3a3f47;
    border-radius: 4px; padding: 2px 10px; }
QToolButton#playToggle:hover { background: #3a3f47; border-color: #4a5059; }
QToolButton#playToggle:disabled { background: #202329; color: #6a7079; }
QMenu { background: #212429; border: 1px solid #33373e; padding: 4px; }
QMenu::item { padding: 5px 24px 5px 12px; border-radius: 3px; }
QMenu::item:selected { background: #33465e; }
QMenu::separator { height: 1px; background: #33373e; margin: 4px 8px; }
QMessageBox { background: #212429; }
QToolTip { background: #2a2d33; color: #d7dae0; border: 1px solid #3d424a; padding: 4px; }

/* ---- 输入类控件 ----
   这批样式以前完全缺失，导致导出对话框里格式下拉框、输入框都回落到
   系统的浅色调色板：深底上的浅色块，选中项几乎看不见。 */

QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox, QAbstractSpinBox {
    background: #262a30;
    color: #e2e5ea;
    border: 1px solid #3a3f47;
    border-radius: 4px;
    padding: 4px 8px;
    min-height: 20px;
    selection-background-color: #33465e;
    selection-color: #ffffff;
}
QComboBox:hover, QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover {
    border-color: #4a5059;
}
QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border-color: #3d8bfd;
    background: #2a2f36;
}
QComboBox:disabled, QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {
    background: #202329;
    color: #6a7079;
    border-color: #2f333a;
}

/* 下拉箭头：QSS 的 border 三角技巧在 Fusion + 部分 Qt 版本下不渲染
   （表现为右侧一个空白方块）。这里用内联 SVG 画一个真正的箭头；
   留 border 三角写法会掉进同一个坑。 */
QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: center right;
    width: 22px;
    border-left: 1px solid #3a3f47;
    background: #2f333a;
    border-top-right-radius: 4px;
    border-bottom-right-radius: 4px;
}
QComboBox::drop-down:hover { background: #3a3f47; }
QComboBox::down-arrow {
    __ARROW__
    width: 10px;
    height: 10px;
}
QComboBox::down-arrow:disabled {
    __ARROW_DIS__
    width: 10px;
    height: 10px;
}

/* 下拉弹出层：这是「选中项看不出来」的元凶 —— 弹层是独立顶层窗口，
   不写这段就用系统默认浅色，hover/选中项与背景同色。 */
QComboBox QAbstractItemView {
    background: #262a30;
    color: #e2e5ea;
    border: 1px solid #3a3f47;
    border-radius: 4px;
    padding: 3px;
    outline: none;
    selection-background-color: #3d8bfd;
    selection-color: #ffffff;
}
QComboBox QAbstractItemView::item {
    min-height: 24px;
    padding: 3px 8px;
    border-radius: 3px;
    color: #e2e5ea;
    background: transparent;
}
QComboBox QAbstractItemView::item:selected {
    background: #3d8bfd;
    color: #ffffff;
}
QComboBox QAbstractItemView::item:hover {
    background: #33465e;
    color: #ffffff;
}

/* 数字框的上下按钮：与下拉框同一坑 —— border 三角在 Fusion 下不渲染，
   统一改用 PNG 图标。 */
QSpinBox::up-button, QDoubleSpinBox::up-button,
QSpinBox::down-button, QDoubleSpinBox::down-button {
    background: #2f333a;
    border: none;
    width: 16px;
}
QSpinBox::up-button:hover, QSpinBox::down-button:hover,
QDoubleSpinBox::up-button:hover, QDoubleSpinBox::down-button:hover {
    background: #3a3f47;
}
QSpinBox::up-button, QDoubleSpinBox::up-button {
    subcontrol-origin: border;
    subcontrol-position: top right;
    border-top-right-radius: 4px;
    border-bottom: 1px solid #3a3f47;
}
QSpinBox::down-button, QDoubleSpinBox::down-button {
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    border-bottom-right-radius: 4px;
}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {
    __ARROW_UP__
    width: 9px;
    height: 9px;
}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {
    __ARROW__
    width: 9px;
    height: 9px;
}

/* ---- 按钮 ---- */
QPushButton {
    background: #2f333a;
    color: #e2e5ea;
    border: 1px solid #3a3f47;
    border-radius: 4px;
    padding: 6px 16px;
    min-height: 20px;
}
QPushButton:hover { background: #3a3f47; border-color: #4a5059; }
QPushButton:pressed { background: #262a30; }
QPushButton:default { border-color: #3d8bfd; }
QPushButton:disabled { background: #202329; color: #6a7079; border-color: #2f333a; }

/* ---- 分组框 ---- */
QGroupBox {
    border: 1px solid #33373e;
    border-radius: 5px;
    margin-top: 14px;
    padding-top: 8px;
    font-weight: 600;
    color: #c8ccd4;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 8px;
    padding: 0 5px;
    color: #9aa0a8;
}

/* ---- 复选 / 单选 ---- */
QCheckBox, QRadioButton { color: #d7dae0; spacing: 7px; }
QCheckBox:disabled, QRadioButton:disabled { color: #6a7079; }
QCheckBox::indicator, QRadioButton::indicator {
    width: 14px; height: 14px;
    border: 1px solid #4a5059;
    background: #262a30;
}
QCheckBox::indicator { border-radius: 3px; }
QRadioButton::indicator { border-radius: 7px; }
QCheckBox::indicator:hover, QRadioButton::indicator:hover { border-color: #3d8bfd; }

/* 选中态：以前只改背景色，在深色底上几乎看不出来，现在带勾。
   注意 :checked 必须在 :hover 之后，否则 hover 会覆盖选中样式。 */
QCheckBox::indicator:checked {
    background: #3d8bfd;
    border-color: #3d8bfd;
    image: url("__CHECK__");
}
QCheckBox::indicator:checked:hover { background: #4d97ff; }

/* 单选的圆点用径向渐变画：纯 QSS 没法给 indicator 画内圆，
   用 border 加粗到 4px 会在高分屏上糊成一团。 */
QRadioButton::indicator:checked {
    background: qradialgradient(cx:0.5, cy:0.5, radius:0.5,
        fx:0.5, fy:0.5,
        stop:0 #ffffff, stop:0.45 #ffffff,
        stop:0.55 #3d8bfd, stop:1 #3d8bfd);
    border-color: #3d8bfd;
}
QRadioButton::indicator:checked:hover {
    background: qradialgradient(cx:0.5, cy:0.5, radius:0.5,
        fx:0.5, fy:0.5,
        stop:0 #ffffff, stop:0.45 #ffffff,
        stop:0.55 #4d97ff, stop:1 #4d97ff);
}

/* ---- 进度条与日志 ---- */
QProgressBar {
    background: #262a30;
    border: 1px solid #3a3f47;
    border-radius: 4px;
    height: 16px;
    text-align: center;
    color: #e2e5ea;
}
QProgressBar::chunk { background: #3d8bfd; border-radius: 3px; }
QPlainTextEdit, QTextEdit {
    background: #17191d;
    color: #c8ccd4;
    border: 1px solid #2a2d33;
    border-radius: 4px;
    selection-background-color: #33465e;
}
"""


def _build() -> str:
    css = _TEMPLATE
    css = css.replace("__ARROW_UP__", _arrow_rule(_ARROW_UP))
    css = css.replace("__ARROW_DIS__", _arrow_rule(_ARROW_DIS))
    css = css.replace("__ARROW__", _arrow_rule(_ARROW))
    css = css.replace("__CHECK__", _CHECK.replace("\\", "/") if _CHECK else "")
    return css


DARK_QSS = _build()

VIEW_BG = "#101215"
