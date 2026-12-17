"""异常兜底测试：磁盘满 / 文件被占用 / 无权限 / 断网 / 坏缓存。

对应 P0-3：导出线程、缓存写入、更新下载三条路径在故障下
不崩、不抛栈，给用户可读的一句话。
"""

from __future__ import annotations

import errno
import sys
from pathlib import Path

import numpy as np
import pytest

from lumen.core import cache, export, updater
from lumen.core.errors import LumenError, friendly_error

UpdateError = updater.UpdateError


# ---------------------------------------------------------------- 翻译层 ----
def test_friendly_error_disk_full():
    msg = friendly_error(OSError(errno.ENOSPC, "No space left on device"))
    assert "磁盘空间不足" in msg
    assert "No space left on device" in msg      # 保留原始错误方便反馈


def test_friendly_error_permission():
    msg = friendly_error(PermissionError(errno.EACCES, "Permission denied"))
    assert "没有权限" in msg


def test_friendly_error_file_in_use():
    msg = friendly_error(OSError(13, "The process cannot access the file "
                                     "because it is being used by another process"))
    assert "占用" in msg


def test_friendly_error_missing():
    assert "不存在" in friendly_error(FileNotFoundError(2, "No such file"))


def test_friendly_error_timeout_and_network():
    assert "超时" in friendly_error(TimeoutError("timed out"))
    assert "网络" in friendly_error(ConnectionResetError("reset by peer"))


def test_friendly_error_passthrough_unknown():
    msg = friendly_error(ValueError("bad value"))
    assert "bad value" in msg and "ValueError" in msg


# ---------------------------------------------------------------- 导出 ----
def _png_sample(tmp_path: Path) -> Path:
    from PIL import Image
    p = tmp_path / "src.png"
    Image.fromarray(np.zeros((64, 64, 3), np.uint8)).save(p)
    return p


def test_export_out_dir_is_file_raises_readable(tmp_path):
    src = _png_sample(tmp_path)
    bogus = tmp_path / "not_a_dir.txt"
    bogus.write_text("x", encoding="utf-8")
    with pytest.raises(LumenError, match="不是目录"):
        export.export_files([src], bogus, export.ExportOptions(fmt="png"))


def test_export_out_dir_uncreatable_raises_readable(tmp_path):
    src = _png_sample(tmp_path)
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    out = blocker / "sub"            # 父路径是文件，mkdir 必失败
    with pytest.raises(LumenError) as ei:
        export.export_files([src], out, export.ExportOptions(fmt="png"))
    msg = str(ei.value)
    assert "无法创建输出目录" in msg and "原始错误" in msg


def test_export_disk_full_is_readable_and_cleans_partial(tmp_path, monkeypatch):
    src = _png_sample(tmp_path)
    out_dir = tmp_path / "out"

    def fake_save(path, arr, opts):
        Path(path).write_bytes(b"half-written")     # 模拟写一半磁盘满
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(export, "_save", fake_save)
    rep = export.export_files([src], out_dir, export.ExportOptions(fmt="png"))
    assert rep.ok_count == 0 and rep.fail_count == 1
    msg = rep.items[0].message
    assert "磁盘空间不足" in msg
    assert not list(out_dir.iterdir()), "失败后留下了半截输出文件"


def test_export_file_in_use_is_readable(tmp_path, monkeypatch):
    src = _png_sample(tmp_path)
    out_dir = tmp_path / "out"

    def fake_save(path, arr, opts):
        raise PermissionError(13, "The process cannot access the file because "
                                  "it is being used by another process")

    monkeypatch.setattr(export, "_save", fake_save)
    rep = export.export_files([src], out_dir, export.ExportOptions(fmt="png"))
    assert rep.fail_count == 1
    assert "占用" in rep.items[0].message


def test_export_progress_exception_does_not_break(tmp_path):
    src = _png_sample(tmp_path)
    out_dir = tmp_path / "out"

    def bad_progress(done, total, res):
        raise RuntimeError("window closed")

    rep = export.export_files([src], out_dir, export.ExportOptions(fmt="png"),
                              progress=bad_progress)
    assert rep.ok_count == 1


# ---------------------------------------------------------------- 更新下载 ----
class _Resp:
    def __init__(self, body: bytes = b"x" * 64):
        self._body = body
        self._sent = False
        self.headers = {"Content-Length": str(len(body))}

    def read(self, n=-1):
        if self._sent:
            return b""
        self._sent = True
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def close(self):
        pass


def test_download_disk_full_is_fatal_and_readable(tmp_path, monkeypatch):
    """下载完成但落盘失败（磁盘满）：立即报可读原因，不白白重试各镜像。"""
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append(req.full_url)
        return _Resp()

    monkeypatch.setattr(updater.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(updater, "get_mirrors", lambda: ["https://m1/", "https://m2/"])

    def disk_full(self, target):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(Path, "replace", disk_full)
    asset = updater.ReleaseAsset(name="pkg.exe", url="https://github.com/x/pkg.exe")
    with pytest.raises(UpdateError) as ei:
        updater.download_asset(asset, tmp_path)
    assert "磁盘空间不足" in str(ei.value)
    assert len(calls) == 1, f"本机磁盘满不该换镜像重试：{calls}"
    assert not list(tmp_path.glob("*.part"))


def test_download_network_failure_is_readable(tmp_path, monkeypatch):
    def boom(req, timeout=None):
        raise ConnectionResetError("reset by peer")

    monkeypatch.setattr(updater.urllib.request, "urlopen", boom)
    monkeypatch.setattr(updater, "get_mirrors", lambda: [])
    asset = updater.ReleaseAsset(name="a.bin", url="https://github.com/x/a.bin")
    with pytest.raises(UpdateError) as ei:
        updater.download_asset(asset, tmp_path)
    assert "网络连接失败或中断" in str(ei.value)


def test_download_read_timeout_is_readable(tmp_path, monkeypatch):
    class SlowResp(_Resp):
        def read(self, n=-1):
            raise TimeoutError("timed out")

    monkeypatch.setattr(updater.urllib.request, "urlopen",
                        lambda req, timeout=None: SlowResp())
    monkeypatch.setattr(updater, "get_mirrors", lambda: [])
    asset = updater.ReleaseAsset(name="a.bin", url="https://github.com/x/a.bin")
    with pytest.raises(UpdateError) as ei:
        updater.download_asset(asset, tmp_path)
    assert "超时" in str(ei.value)
    assert not list(tmp_path.glob("*.part"))


def test_download_dir_uncreatable_is_readable(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    asset = updater.ReleaseAsset(name="a.bin", url="https://github.com/x/a.bin")
    with pytest.raises(UpdateError) as ei:
        updater.download_asset(asset, blocker / "sub")
    msg = str(ei.value)
    assert "无法创建下载目录" in msg and "原始错误" in msg


def test_fetch_latest_invalid_json_is_readable(monkeypatch):
    def fake_urlopen(req, timeout=None):
        return _Resp(b"<html>please login to wifi</html>")

    monkeypatch.setattr(updater.urllib.request, "urlopen", fake_urlopen)
    import urllib.error
    with pytest.raises(UpdateError) as ei:
        updater._get(updater.API_LIST)
    assert "无法解析" in str(ei.value)
    assert not isinstance(ei.value, urllib.error.URLError)


def test_verify_checksum_missing_file_is_readable(tmp_path):
    with pytest.raises(UpdateError) as ei:
        updater.verify_checksum(tmp_path / "missing.bin", "0" * 64)
    assert "读取下载文件失败" in str(ei.value)
    assert "不存在" in str(ei.value)


def test_cleanup_old_downloads_never_raises(monkeypatch):
    def boom():
        raise UpdateError("无法创建更新缓存目录")
    monkeypatch.setattr(updater, "update_cache_dir", boom)
    updater.cleanup_old_downloads()          # 不应抛


# ---------------------------------------------------------------- 缓存 ----
def test_cache_unwritable_never_blocks_open(tmp_path, monkeypatch):
    """缓存目录不可写（磁盘满/只读）时，看图主流程必须照常工作。"""
    def boom():
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("lumen.config.cache_dir", boom)
    cache.close()
    try:
        sample = Path(__file__).resolve().parents[1] / "samples" / "bitmap" / "small_500x333.bmp"
        if not sample.exists():
            pytest.skip("缺少样本")
        cache.put_meta(sample, None)          # type: ignore[arg-type]  不应抛
        assert cache.get_meta(sample) is None
        assert cache.get_thumb(sample, 48) is None
        cache.put_thumb(sample, 48, 2, 2, b"\0" * 12)   # 不应抛
        assert cache.prune(10) is None
        assert cache.stats()["meta"] == 0
        from lumen.core.registry import open_source
        with open_source(sample) as src:
            arr = src.render(0, 200)
            assert arr.ndim in (2, 3)
    finally:
        cache.close()


def test_cache_corrupt_db_returns_none(tmp_path, monkeypatch):
    """index.db 损坏（断电/磁盘满写坏）时当作无缓存，不能弹栈。"""
    (tmp_path / "index.db").write_bytes(b"this is definitely not sqlite" * 10)
    monkeypatch.setattr("lumen.config.cache_dir", lambda: tmp_path)
    cache.close()
    try:
        assert cache.get_meta(tmp_path / "x.png") is None
        cache.put_meta(tmp_path / "x.png", None)        # type: ignore[arg-type]
        assert cache.get_thumb(tmp_path / "x.png", 48) is None
    finally:
        cache.close()
