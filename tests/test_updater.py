"""更新模块测试：版本比较、产物选择、校验和、安装类型判定。

不发真实网络请求 —— 用 monkeypatch 替换 _get，保证测试离线可跑。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from lumen.core import updater
from lumen.core.updater import (ReleaseAsset, ReleaseInfo, UpdateError,
                                asset_candidates, detect_install_kind,
                                is_newer, parse_checksums, parse_version,
                                verify_checksum)


# ---------------------------------------------------------------- 版本 ----
@pytest.mark.parametrize("a,b,expect", [
    ("0.1.0.11", "0.1.0.10", True),
    ("0.1.0.10", "0.1.0.11", False),
    ("0.1.0.11", "0.1.0.11", False),
    ("v0.2.0", "0.1.0", True),
    ("0.1.0", "0.1.0.0", False),     # 末尾 0 视作相等
    ("1.0.0", "0.9.9", True),
    ("0.1.0", "0.1", False),
    ("0.10.0", "0.9.0", True),       # 逐段数值比较，不是字符串比较
])
def test_is_newer(a, b, expect):
    assert is_newer(a, b) is expect


@pytest.mark.parametrize("text,expect", [
    ("v0.1.0.11", (0, 1, 0, 11)),   # 只去末尾 0；中间/前导的 0 保留
    ("0.1.0", (0, 1)),
    ("1.2.3", (1, 2, 3)),
    ("", ()),
    ("abc", ()),
    ("v", ()),
])
def test_parse_version(text, expect):
    assert parse_version(text) == expect


def test_parse_version_keeps_inner_zeros():
    """0.1.0.11 不能被压成 (1,11)、也不能和 1.11 混淆。"""
    assert parse_version("0.1.0.11") == (0, 1, 0, 11)
    assert parse_version("0.1.0.11") != parse_version("1.11")
    # 元组逐位比较：1.11 的首位 1 > 0，所以确实更新（语义正确）
    assert is_newer("1.11", "0.1.0.11")
    # 反向不成立
    assert not is_newer("0.1.0.11", "1.11")
    # 但如果内层 0 被误删成 (1,11)，就会与 1.11 相等 —— 这才是要防的
    assert parse_version("0.1.0.11") != (1, 11)


def test_parse_version_strips_prerelease_suffix():
    assert parse_version("0.2.0-beta.1") == (0, 2)
    # 预发布后缀不能参与数值比较，否则 0.2.0-beta 会 > 0.2.0
    assert parse_version("0.2.0-beta.1") == parse_version("0.2.0")


# ---------------------------------------------------------------- 产物 ----
def _rel(assets):
    return ReleaseInfo(tag="v9.9.9", version="9.9.9",
                       assets=[ReleaseAsset(name=n, url="http://x/" + n)
                               for n in assets])


WINDOWS_ASSETS = [
    "Lumen-9.9.9-windows-x64-portable.exe",
    "Lumen-9.9.9-windows-x64-setup.exe",
    "Lumen-9.9.9-windows-x64.zip",
    "Lumen-9.9.9-linux-x64.AppImage",
    "Lumen-9.9.9-linux-x64.deb",
    "Lumen-9.9.9-macos-arm64.dmg",
    "SHA256SUMS.txt",
]


def test_pick_installed_windows_gets_setup():
    r = _rel(WINDOWS_ASSETS)
    a = r.pick_asset("installed")
    if updater.current_platform() == "windows":
        assert a is not None
        assert "setup.exe" in a.name


def test_pick_portable_windows_gets_portable():
    r = _rel(WINDOWS_ASSETS)
    a = r.pick_asset("portable")
    if updater.current_platform() == "windows":
        assert a is not None
        assert "portable.exe" in a.name


def test_pick_never_returns_checksum():
    r = _rel(["SHA256SUMS.txt"])
    assert r.pick_asset("portable") is None
    # 纯 checksum 的 release 不会把 checksum 当产物
    assert r.checksum_asset() is not None


def test_checksum_asset_found():
    r = _rel(WINDOWS_ASSETS)
    a = r.checksum_asset()
    assert a is not None and a.name == "SHA256SUMS.txt"


def test_asset_candidates_order():
    for kind in ("installed", "portable"):
        cands = asset_candidates(kind)
        assert cands, kind
        assert isinstance(cands[0], str)


def test_detect_install_kind_returns_valid():
    assert detect_install_kind() in ("installed", "portable")


# ---------------------------------------------------------------- 校验和 ----
SAMPLE_SUMS = """\
0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef  Lumen-9.9.9-windows-x64-setup.exe
fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210 *Lumen-9.9.9-linux-x64.AppImage
# a comment
malformed line without hash
"""


def test_parse_checksums():
    m = parse_checksums(SAMPLE_SUMS)
    assert len(m) == 2
    assert "Lumen-9.9.9-windows-x64-setup.exe" in m
    # 星号前缀（二进制模式标记）要剥掉
    assert "Lumen-9.9.9-linux-x64.AppImage" in m
    assert m["Lumen-9.9.9-windows-x64-setup.exe"].startswith("0123456789")


def test_verify_checksum_ok(tmp_path):
    f = tmp_path / "a.bin"
    f.write_bytes(b"hello lumen")
    import hashlib
    good = hashlib.sha256(b"hello lumen").hexdigest()
    verify_checksum(f, good)          # 不抛


def test_verify_checksum_mismatch(tmp_path):
    f = tmp_path / "a.bin"
    f.write_bytes(b"hello lumen")
    with pytest.raises(UpdateError, match="校验和不匹配"):
        verify_checksum(f, "0" * 64)


def test_verify_checksum_case_insensitive(tmp_path):
    f = tmp_path / "a.bin"
    f.write_bytes(b"x")
    import hashlib
    h = hashlib.sha256(b"x").hexdigest()
    verify_checksum(f, h.upper())


# ---------------------------------------------------------------- 网络（打桩）---
def test_fetch_latest_picks_highest_version(monkeypatch):
    payload = [
        {"tag_name": "v0.1.0.5", "prerelease": True, "assets": [], "draft": False},
        {"tag_name": "v0.1.0.11", "prerelease": True, "assets": [], "draft": False},
        {"tag_name": "v0.1.0.9", "prerelease": True, "assets": [], "draft": False},
    ]
    monkeypatch.setattr(updater, "_get", lambda url, **kw: payload)
    r = updater.fetch_latest("0.1.0.1", include_prerelease=True)
    assert r is not None
    assert r.version == "0.1.0.11"


def test_fetch_latest_returns_none_when_current(monkeypatch):
    payload = [{"tag_name": "v0.1.0.11", "draft": False, "assets": []}]
    monkeypatch.setattr(updater, "_get", lambda url, **kw: payload)
    assert updater.fetch_latest("0.1.0.11") is None


def test_fetch_latest_ignores_drafts(monkeypatch):
    payload = [
        {"tag_name": "v9.9.9", "draft": True, "assets": []},
        {"tag_name": "v0.2.0", "draft": False, "assets": []},
    ]
    monkeypatch.setattr(updater, "_get", lambda url, **kw: payload)
    r = updater.fetch_latest("0.1.0")
    assert r is not None and r.version == "0.2.0"


def test_fetch_latest_survives_network_error(monkeypatch):
    """网络全挂时应安静地返回 None（静默检查不该弹错误框）。

    注意与"仓库没有版本"区分：后者才是 UpdateError。
    """
    def boom(url, **kw):
        raise UpdateError("连不上 GitHub")
    monkeypatch.setattr(updater, "_get", boom)
    assert updater.fetch_latest("0.1.0") is None


def test_fetch_latest_empty_repo_raises(monkeypatch):
    """仓库一个 release 都没有 —— 这属于配置问题，要明确告诉用户。"""
    monkeypatch.setattr(updater, "_get", lambda url, **kw: [])
    with pytest.raises(UpdateError, match="还没有发布"):
        updater.fetch_latest("0.1.0")


def test_fetch_latest_all_prerelease_no_latest_endpoint(monkeypatch):
    """全是 prerelease 时不能去打 /releases/latest —— 它必然 404。

    这是真实踩过的坑：上游全是 prerelease，latest 端点恒 404，
    结果把"已是最新"误报成"检查失败"。
    """
    calls = []

    def fake_get(url, **kw):
        calls.append(url)
        if url.endswith("/releases/latest"):
            raise AssertionError("不应该请求 latest 端点")
        return [{"tag_name": "v0.1.0.14", "prerelease": True,
                 "draft": False, "assets": []}]

    monkeypatch.setattr(updater, "_get", fake_get)
    r = updater.fetch_latest("0.1.0")
    assert r is not None and r.version == "0.1.0.14"
    assert not any("latest" in c for c in calls)


def test_download_and_verify(monkeypatch, tmp_path):
    """端到端：下载 → 校验 → 文件就位。"""
    body = b"L" * 5000
    import hashlib
    digest = hashlib.sha256(body).hexdigest()

    class FakeResp:
        def __init__(self):
            self._pos = 0
            self.headers = {"Content-Length": str(len(body))}

        def read(self, n=-1):
            if self._pos >= len(body):
                return b""
            chunk = body[self._pos:self._pos + 1024]
            self._pos += len(chunk)
            return chunk

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(updater.urllib.request, "urlopen",
                        lambda req, timeout=None: FakeResp())

    seen = []
    asset = ReleaseAsset(name="pkg.exe", url="http://x/pkg.exe", size=len(body))
    f = updater.download_asset(asset, tmp_path,
                               progress=lambda d, t: seen.append((d, t)))
    assert f.exists() and f.read_bytes() == body
    assert seen and seen[-1][0] == len(body)
    verify_checksum(f, digest)


def test_download_cleans_part_on_cancel(monkeypatch, tmp_path):
    class FakeResp:
        headers = {"Content-Length": "10000"}

        def read(self, n=-1):
            return b"x" * 1024

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(updater.urllib.request, "urlopen",
                        lambda req, timeout=None: FakeResp())

    asset = ReleaseAsset(name="pkg.exe", url="http://x/pkg.exe")
    with pytest.raises(UpdateError, match="取消"):
        updater.download_asset(asset, tmp_path, is_cancelled=lambda: True)
    assert not list(tmp_path.glob("*.part"))


# ---------------------------------------------------------------- 展示 ----
def test_human_size():
    assert updater.human_size(0) == "0.0 B"
    assert "MB" in updater.human_size(5 * 1024 * 1024)


def test_install_hint_for_portable(tmp_path):
    hint = updater.install_hint(tmp_path / "new.exe")
    if detect_install_kind() == "portable":
        assert "免安装" in hint
    else:
        assert hint == ""
