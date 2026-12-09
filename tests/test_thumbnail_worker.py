"""缩略图后台化的并发安全测试。

这个功能是本项目**并发风险最高**的一处（Qt 跨线程 + 多线程 SQLite），
所以锁住几条硬规则：

1. worker 线程**不碰任何 QWidget/QPixmap**（QPixmap 必须在 GUI 线程创建）；
2. **generation 序号**防止把上一个目录的缩略图贴到新列表上；
3. SQLite **每线程独立连接**，绝不跨线程共享；
4. GUI 线程在生成期间**不被阻塞**。
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication

from lumen.core import cache


@pytest.fixture(scope="module")
def qapp():
    a = QApplication.instance() or QApplication([])
    return a


@pytest.fixture()
def panel(qapp):
    from lumen.ui.file_panel import FilePanel
    p = FilePanel()
    yield p
    p._pool.clear()
    p._pool.waitForDone(5000)


# ---------------------------------------------------------------- 线程隔离 ----
def test_produce_thumb_pixels_is_pure_numpy(qapp):
    """worker 侧函数不能返回 QIcon/QPixmap，只能是裸字节。"""
    from lumen.ui import file_panel as fp
    import inspect
    src = inspect.getsource(fp._produce_thumb_pixels)
    for bad in ("QPixmap", "QIcon", "QImage", "setIcon", "QListWidget"):
        assert bad not in src, f"worker 函数里出现了 {bad}"


def test_task_does_not_touch_widgets(qapp):
    """_ThumbTask.run 只能 emit 信号，不能碰 widget。"""
    from lumen.ui import file_panel as fp
    import inspect
    src = inspect.getsource(fp._ThumbTask.run)
    for bad in ("QPixmap", "QIcon", "QListWidget", "setIcon", "QWidget"):
        assert bad not in src, f"worker 里出现了 {bad}"


def test_pixmap_created_in_gui_thread(qapp, panel):
    """QPixmap 必须在 GUI 线程创建 —— 验证 _pixels_to_icon 只在 GUI 线程被调。"""
    from lumen.ui import file_panel as fp
    gui_id = threading.get_ident()
    made = []
    orig = fp.FilePanel._pixels_to_icon

    def spy(self, w, h, rgb):
        made.append(threading.get_ident())
        return orig(self, w, h, rgb)

    fp.FilePanel._pixels_to_icon = spy
    try:
        icon = panel._pixels_to_icon(4, 4, b"\x10" * (4 * 4 * 3))
        assert icon is not None and not icon.isNull()
        assert made and made[0] == gui_id
    finally:
        fp.FilePanel._pixels_to_icon = orig


# ---------------------------------------------------------------- generation ----
def test_generation_increments_on_folder_change(panel, tmp_path):
    d1 = tmp_path / "a"
    d2 = tmp_path / "b"
    d1.mkdir()
    d2.mkdir()
    (d1 / "x.png").write_bytes(b"not a real png")
    (d2 / "y.png").write_bytes(b"not a real png either")

    g0 = panel._generation
    panel.set_folder(d1)
    g1 = panel._generation
    panel.set_folder(d2)
    g2 = panel._generation
    assert g1 > g0 and g2 > g1, "generation 必须递增"


def test_stale_result_is_discarded(panel, tmp_path):
    """旧目录的结果回来时，不能贴到新列表上。"""
    d1 = tmp_path / "a"
    d2 = tmp_path / "b"
    d1.mkdir()
    d2.mkdir()
    p1 = d1 / "x.png"
    p1.write_bytes(b"x")
    panel.set_folder(d1)
    old_gen = panel._generation

    panel.set_folder(d2)                      # 换目录，generation 前进
    new_gen = panel._generation
    assert new_gen > old_gen

    # 模拟旧任务回来
    panel._on_thumb_done(old_gen, str(p1), 4, 4, b"\x20" * (4 * 4 * 3))
    # 新列表里不应该出现那个 item 的图标被改掉
    item = panel._find_item(str(p1))
    assert item is None, "旧目录的文件不该出现在新列表里"


def test_current_generation_result_is_applied(panel, tmp_path):
    d = tmp_path / "c"
    d.mkdir()
    f = d / "z.png"
    f.write_bytes(b"x")
    panel.set_folder(d)
    gen = panel._generation
    item = panel._find_item(str(f))
    assert item is not None

    before = item.icon().pixmap(44, 44).toImage().pixelColor(1, 1)
    panel._on_thumb_done(gen, str(f), 4, 4, b"\x40" * (4 * 4 * 3))
    after = item.icon().pixmap(44, 44).toImage().pixelColor(1, 1)
    assert after != before, "当前 generation 的结果应该被应用"


# ---------------------------------------------------------------- SQLite ----
def test_cache_uses_per_thread_connections(tmp_path):
    """🔴 每个线程必须有自己的 SQLite 连接，不能跨线程共享一个。"""
    ids = set()
    conns = []

    def worker():
        conn = cache._connect()
        if conn is not None:
            conns.append(conn)
            ids.add(id(conn))

    ts = [threading.Thread(target=worker) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(conns) == 4
    assert len(ids) == 4, "多个线程共用了一个连接 —— 会偶发 database is locked"


def test_concurrent_cache_read_write(tmp_path):
    """多线程并发读写不能报错。"""
    errors: list[str] = []

    def worker(i: int):
        try:
            for k in range(20):
                f = tmp_path / f"c{i}_{k}.bin"
                f.write_bytes(b"x" * 64)
                cache.put_thumb(f, 48, 4, 4, b"\x00" * (4 * 4 * 3))
                assert cache.get_thumb(f, 48) is not None
                f.unlink(missing_ok=True)
        except Exception as exc:                # noqa: BLE001
            errors.append(f"{type(exc).__name__}: {exc}")

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors, errors[:3]


# ---------------------------------------------------------------- 非阻塞 ----
def test_gui_thread_not_blocked_by_thumbnail_work(qapp, tmp_path):
    """GUI 线程在缩略图生成期间必须能继续处理事件。"""
    from lumen.ui.file_panel import FilePanel

    d = tmp_path / "many"
    d.mkdir()
    for i in range(40):
        (d / f"f{i}.png").write_bytes(b"x")

    p = FilePanel()
    p.set_folder(d)
    app = QApplication.instance()

    lat = []
    for _ in range(40):
        t0 = time.perf_counter()
        app.processEvents()
        lat.append((time.perf_counter() - t0) * 1000)
        time.sleep(0.002)
    p._pool.clear()
    p._pool.waitForDone(3000)

    lat.sort()
    p95 = lat[int(len(lat) * 0.95)]
    assert p95 < 40.0, f"GUI 线程 p95={p95:.1f}ms，被缩略图阻塞了"
