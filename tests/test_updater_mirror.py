"""更新模块的测试：镜像 URL 格式、回退、取消、校验和。

🔴 关键教训（实测踩过）：GitHub 加速镜像的 URL 格式是
**`前缀 + 完整原始 URL`**，不是 `前缀 + 路径`：
    https://gh-proxy.com/https://github.com/...   → 正常
    https://gh-proxy.com/leirui2/lumen/...        → HTTP 404
写错的话"加速"反而让下载全失败。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from lumen.core import updater

SAMPLE = ("https://github.com/leirui2/lumen/releases/download/v0.1.0.18/"
          "Lumen-0.1.0.18-windows-x64-portable.exe")


# ---------------------------------------------------------------- URL 格式 ----
def test_mirror_url_full_url_form():
    """前缀已含 github.com 域名 → 只拼路径。"""
    m = "https://gh-proxy.com/https://github.com/"
    got = updater.mirror_url(SAMPLE, m)
    assert got == ("https://gh-proxy.com/https://github.com/leirui2/lumen/"
                   "releases/download/v0.1.0.18/"
                   "Lumen-0.1.0.18-windows-x64-portable.exe")


def test_mirror_url_plain_prefix_appends_full_url():
    """前缀不含域名 → 拼完整原始 URL。"""
    m = "https://example.mirror/"
    got = updater.mirror_url(SAMPLE, m)
    assert got == "https://example.mirror/" + SAMPLE


def test_mirror_url_trailing_slash_normalised():
    a = updater.mirror_url(SAMPLE, "https://x.com/https://github.com")
    b = updater.mirror_url(SAMPLE, "https://x.com/https://github.com/")
    assert a == b


def test_mirror_url_empty_returns_original():
    assert updater.mirror_url(SAMPLE, "") == SAMPLE


def test_default_mirrors_use_full_url_form():
    """内置镜像必须用 `前缀 + 完整原 URL` 形式，否则会 404。"""
    for m in updater.DEFAULT_MIRRORS:
        assert "github.com" in m, f"镜像前缀格式不对: {m}"


# ---------------------------------------------------------------- 镜像列表 ----
def test_get_mirrors_default(monkeypatch):
    from lumen.config import settings
    s = settings()
    old_enable, old_list = s.get("update_use_mirror"), s.get("update_mirrors")
    try:
        s.set("update_use_mirror", True)
        s.set("update_mirrors", "")
        assert updater.get_mirrors() == updater.DEFAULT_MIRRORS
    finally:
        s.set("update_use_mirror", old_enable)
        s.set("update_mirrors", old_list)


def test_get_mirrors_disabled(monkeypatch):
    from lumen.config import settings
    s = settings()
    old = s.get("update_use_mirror")
    try:
        s.set("update_use_mirror", False)
        assert updater.get_mirrors() == []
    finally:
        s.set("update_use_mirror", old)


def test_get_mirrors_custom(monkeypatch):
    from lumen.config import settings
    s = settings()
    old_enable, old_list = s.get("update_use_mirror"), s.get("update_mirrors")
    try:
        s.set("update_use_mirror", True)
        s.set("update_mirrors", "https://a.com/, https://b.com/")
        got = updater.get_mirrors()
        assert got == ["https://a.com/", "https://b.com/"]
    finally:
        s.set("update_use_mirror", old_enable)
        s.set("update_mirrors", old_list)


# ---------------------------------------------------------------- 回退 ----
def test_download_falls_back_to_direct(monkeypatch, tmp_path):
    """镜像全挂时必须还能直连下载 —— 镜像是"更快的路"，不是"唯一的路"。"""
    tried = []

    class FakeResp:
        def __init__(self, body):
            self._b = body
            self.headers = {"Content-Length": str(len(body))}

        def read(self, n=-1):
            data, self._b = self._b, b""
            return data

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=None):
        url = req.full_url
        tried.append(url)
        if "gh-proxy" in url or "ghfast" in url or "ghproxy" in url:
            raise OSError("mirror down")
        return FakeResp(b"payload")

    monkeypatch.setattr(updater.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(updater, "get_mirrors",
                        lambda: ["https://gh-proxy.com/https://github.com/"])

    asset = updater.ReleaseAsset(name="a.bin", url=SAMPLE, size=7)
    out = updater.download_asset(asset, tmp_path)
    assert out.exists()
    assert out.read_bytes() == b"payload"
    # 试过镜像，最后是直连
    assert len(tried) >= 2, tried
    assert tried[-1] == SAMPLE, tried


def test_download_cancelled_stops_immediately(monkeypatch, tmp_path):
    """取消是用户意图，不能回退到下一个源继续下。"""
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(req.full_url)
        raise OSError("boom")

    monkeypatch.setattr(updater.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(updater, "get_mirrors",
                        lambda: ["https://m1/", "https://m2/"])

    asset = updater.ReleaseAsset(name="a.bin", url=SAMPLE)
    with pytest.raises(updater.UpdateError, match="已取消"):
        updater.download_asset(asset, tmp_path, is_cancelled=lambda: True)
    assert calls == [], "取消后不该发起任何请求"


def test_download_cleans_partial_file(monkeypatch, tmp_path):
    """失败时不能留下 .part 残片。"""
    def fake_urlopen(req, timeout=None):
        raise OSError("boom")

    monkeypatch.setattr(updater.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(updater, "get_mirrors", lambda: [])

    asset = updater.ReleaseAsset(name="a.bin", url=SAMPLE)
    with pytest.raises(updater.UpdateError):
        updater.download_asset(asset, tmp_path)
    assert not list(tmp_path.glob("*.part")), "留下了 .part 残片"


# ---------------------------------------------------------------- 校验和 ----
def test_verify_checksum_ok(tmp_path):
    import hashlib
    f = tmp_path / "a.bin"
    f.write_bytes(b"hello")
    updater.verify_checksum(f, hashlib.sha256(b"hello").hexdigest())


def test_verify_checksum_mismatch(tmp_path):
    f = tmp_path / "a.bin"
    f.write_bytes(b"hello")
    with pytest.raises(updater.UpdateError, match="校验和不匹配"):
        updater.verify_checksum(f, "0" * 64)


def test_parse_checksums():
    h1 = "a" * 64
    h2 = "b" * 64
    text = (
        f"{h1}  file1.bin\n"
        f"{h2} *file2.bin\n"
        "# comment\n"
        "not a checksum line\n"
    )
    got = updater.parse_checksums(text)
    assert got == {"file1.bin": h1, "file2.bin": h2}


# ---------------------------------------------------------------- 版本比较 ----
def test_parse_version_keeps_inner_zeros():
    assert updater.parse_version("0.1.0.11") == (0, 1, 0, 11)
    assert updater.parse_version("0.1.0") == (0, 1)


def test_is_newer():
    assert updater.is_newer("0.1.0.17", "0.1.0.16")
    assert not updater.is_newer("0.1.0.16", "0.1.0.17")
    assert not updater.is_newer("0.1.0.16", "0.1.0.16")
