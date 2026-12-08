"""深色主题。看图软件必须让画面成为唯一焦点 —— UI 全部灰阶，不留彩色。"""

DARK_QSS = """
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
QMenu { background: #212429; border: 1px solid #33373e; padding: 4px; }
QMenu::item { padding: 5px 24px 5px 12px; border-radius: 3px; }
QMenu::item:selected { background: #33465e; }
QMenu::separator { height: 1px; background: #33373e; margin: 4px 8px; }
QMessageBox { background: #212429; }
QToolTip { background: #2a2d33; color: #d7dae0; border: 1px solid #3d424a; padding: 4px; }
"""

VIEW_BG = "#101215"
