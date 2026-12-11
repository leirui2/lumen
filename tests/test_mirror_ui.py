"""加速镜像配置与开关的 UI 行为测试。

覆盖两个真实反馈：
1. 取消加速后提示"已关闭加速"，**重新勾选后提示没恢复**（用户以为没生效）；
2. 镜像列表要能自己配置，且格式容易写错 → 提供编辑器 + 校验 + 连通性测试。
"""

from __future__ import annotations

import pytest

from lumen.core import updater


@pytest.fixture()
def settings_guard():
    """改动 settings 后自动还原。"""
    from lumen.config import settings
    s = settings()
    old = (s.get("update_use_mirror"), s.get("update_mirrors"))
    yield s
    s.set("update_use_mirror", old[0])
    s.set("update_mirrors", old[1])


# ---------------------------------------------------------------- 开关文案 ----
def test_toggle_updates_text_both_ways(qapp, settings_guard):
    """关闭 → 重新勾选 → 文案必须跟着变回来。"""
    from lumen.ui.update_dialog import UpdateDialog

    dlg = UpdateDialog(auto_check=False)
    try:
        dlg.chk_mirror.setChecked(False)
        assert "已关闭" in dlg._lbl_detail.text(), dlg._lbl_detail.text()
        dlg.chk_mirror.setChecked(True)
        after = dlg._lbl_detail.text()
        assert "已开启" in after, f"重开后文案没恢复: {after!r}"
        assert "已关闭" not in after, f"重开后仍显示『已关闭』: {after!r}"
    finally:
        dlg.reject()


def test_mirror_text_reflects_state(qapp, settings_guard):
    from lumen.ui.update_dialog import UpdateDialog

    settings_guard.set("update_use_mirror", False)
    dlg = UpdateDialog(auto_check=False)
    try:
        assert "直连" in dlg._mirror_text()
    finally:
        dlg.reject()


# ---------------------------------------------------------------- 镜像列表 ----
def test_dash_means_no_mirror(settings_guard):
    """单独一项 '-' 表示完全不用镜像。"""
    settings_guard.set("update_use_mirror", True)
    settings_guard.set("update_mirrors", "-")
    assert updater.get_mirrors() == []


def test_empty_uses_defaults(settings_guard):
    settings_guard.set("update_use_mirror", True)
    settings_guard.set("update_mirrors", "")
    assert updater.get_mirrors() == updater.DEFAULT_MIRRORS


def test_custom_list_used(settings_guard):
    settings_guard.set("update_use_mirror", True)
    settings_guard.set("update_mirrors",
                       "https://a.com/https://github.com/,https://b.com/https://github.com/")
    got = updater.get_mirrors()
    assert len(got) == 2
    assert got[0].startswith("https://a.com/")


# ---------------------------------------------------------------- 编辑器 ----
def test_editor_converts_between_formats(qapp):
    """内部是逗号分隔，界面上是每行一个。"""
    from lumen.ui.settings_dialog import MirrorListDialog

    d = MirrorListDialog("https://a.com/https://github.com/,\n"
                         "https://b.com/https://github.com/")
    assert d.ed.toPlainText().count("\n") == 1
    assert d.value().count(",") == 1


def test_editor_empty_stays_empty(qapp):
    from lumen.ui.settings_dialog import MirrorListDialog
    assert MirrorListDialog("").value() == ""


def test_editor_adds_trailing_slash(qapp):
    from lumen.ui.settings_dialog import MirrorListDialog
    assert MirrorListDialog("https://x.com").value() == "https://x.com/"


def test_editor_skips_comments(qapp):
    from lumen.ui.settings_dialog import MirrorListDialog
    d = MirrorListDialog("# 这是注释\nhttps://x.com/")
    assert d.value() == "https://x.com/"


def test_editor_warns_about_bad_format(qapp):
    """不含 github.com 的地址要给出警告（那种格式会 404）。"""
    from lumen.ui.settings_dialog import MirrorListDialog
    d = MirrorListDialog("https://bad.com/")
    d._update_status()
    assert "⚠" in d.lbl_status.text(), d.lbl_status.text()


def test_editor_accepts_good_format(qapp):
    from lumen.ui.settings_dialog import MirrorListDialog
    d = MirrorListDialog("https://ok.com/https://github.com/")
    d._update_status()
    assert "通过" in d.lbl_status.text(), d.lbl_status.text()


def test_editor_summary(qapp):
    from lumen.ui.settings_dialog import MirrorListDialog
    d = MirrorListDialog("https://a.com/,https://b.com/")
    assert "2" in d.summary()
    assert MirrorListDialog("").summary() == "（使用内置默认列表）"


# ---------------------------------------------------------------- 主界面入口 ----
def test_main_window_has_settings_action(app_and_win):
    win = app_and_win
    assert hasattr(win, "act_settings")
    assert hasattr(win, "_open_settings")
