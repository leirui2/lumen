"""共享 fixture：QApplication 与 MainWindow。"""

from __future__ import annotations

import pytest


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture()
def app_and_win(qapp):
    from lumen.ui.main_window import MainWindow
    w = MainWindow()
    yield w
    try:
        w._quitting = True
        if w._tray is not None:
            w._tray.hide()
        w.close()
    except Exception:
        pass
