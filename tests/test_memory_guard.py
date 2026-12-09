"""内存护栏：锁定"绝不整图解码"这条红线。

每项在**干净子进程**里跑 tools/mem_guard_probe.py，测相对 import 完成后的
私有提交增量。阈值是实测基线的 4 倍左右——既容得下 CI 波动，又能一眼抓住
"有人偷偷把整图读进内存"的回归（整图解码比阈值高一个数量级）。

基线（本机实测，5 次）：
    dicom_seek  2.7–3.1 MB   （全量 pixel_array 约 31 MB，差 10 倍）
    jpeg_render 4.6–5.9 MB   （全量解码约 55 MB，差 10 倍）
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "tools" / "mem_guard_probe.py"

# 阈值：基线 ×4，仍远低于"整图解码"的量级
DICOM_SEEK_LIMIT_MB = 12.0
JPEG_RENDER_LIMIT_MB = 20.0

# 私有提交这个指标只在 Windows 的 psutil 里有（Linux/macOS 的 memory_info
# 没有 .private）。护栏锁的是"本机回归"，CI 三平台里只有 Windows 能跑，
# 其余平台跳过——内存红线本来就是本机验收口径，不强求跨平台。
_requires_private = pytest.mark.skipif(
    sys.platform != "win32",
    reason="私有提交指标仅 Windows psutil 提供",
)


def _probe(scene: str) -> float:
    r = subprocess.run(
        [sys.executable, str(PROBE), scene],
        capture_output=True, text=True, timeout=180,
    )
    assert r.returncode == 0, f"探针失败: {r.stderr}"
    return float(r.stdout.strip())


def _require_samples():
    if not (ROOT / "samples" / "dcm" / "ct_series_60.dcm").exists():
        pytest.skip("缺样本，先跑 python tools/make_samples.py")


@pytest.mark.slow
@_requires_private
def test_dicom_seek_does_not_load_whole_file():
    _require_samples()
    mb = _probe("dicom_seek")
    assert mb < DICOM_SEEK_LIMIT_MB, (
        f"DICOM 读单帧私有提交 {mb:.1f} MB，超过 {DICOM_SEEK_LIMIT_MB} MB —— "
        "疑似退化成整文件 pixel_array 解码"
    )


@pytest.mark.slow
@_requires_private
def test_jpeg_render_stays_small():
    _require_samples()
    mb = _probe("jpeg_render")
    assert mb < JPEG_RENDER_LIMIT_MB, (
        f"JPEG 渲染 800px 私有提交 {mb:.1f} MB，超过 {JPEG_RENDER_LIMIT_MB} MB —— "
        "疑似退化成全量 RGB 解码（少了 draft 降采样）"
    )

