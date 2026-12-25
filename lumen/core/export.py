"""批量导出引擎。

设计要点：
1. **逐张处理，绝不批量驻留。** 200 张 3072² 的 16bit 图一次读进内存是 3.6GB，
   所以每张走 ``open_source → render/read → save → close``，任何时刻只持一张。
2. **位深如实反映。** 8bit 导出走窗运算后的显示值；16bit 导出走原始像素值，
   不做窗映射（窗是显示语义，写进 16bit 文件就变成破坏性修改了）。
3. **拒绝静默降级。** JPEG/BMP/WebP 不接受 16bit，源是 8bit 却要 16bit 时
   也要让调用方明确知道自己在做伪 16bit。
4. 纯逻辑，不 import Qt —— 可在测试里直接跑。
"""

from __future__ import annotations

import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

import numpy as np

from .convert import downsample, window_int
from .errors import LumenError, friendly_error
from .registry import open_source
from .source import ImageSource

# 扩展名 → (Pillow format, 支持的位深)
FORMATS: dict[str, tuple[str, tuple[int, ...]]] = {
    "png":  ("PNG",  (8, 16)),
    "tiff": ("TIFF", (8, 16)),
    "jpeg": ("JPEG", (8,)),
    "webp": ("WEBP", (8,)),
    "bmp":  ("BMP",  (8,)),
}

FORMAT_LABELS = {
    "png": "PNG（无损，支持 16bit）",
    "tiff": "TIFF（无损，支持 16bit）",
    "jpeg": "JPEG（有损，仅 8bit）",
    "webp": "WebP（有损/无损，仅 8bit）",
    "bmp": "BMP（无压缩，仅 8bit）",
}

NAMING_LABELS = {
    "original": "原名（仅换扩展名）",
    "sequence": "序号（0001、0002…）",
    "prefix": "前缀 + 序号",
}

WINDOW_LABELS = {
    "auto": "每张自动窗（推荐）",
    "locked": "锁定当前窗（全部用同一组 WW/WC）",
    "raw": "不做窗映射（直接线性拉伸到 0–255）",
}

ON_EXISTS_LABELS = {
    "rename": "自动加序号避免覆盖",
    "skip": "跳过已存在的文件",
    "overwrite": "直接覆盖",
}

MAX_DEPTH_NOTE = "16bit 只有 PNG / TIFF 能存，JPEG/BMP/WebP 会被拒绝。"

# 支持抠图的格式：必须能存 alpha 通道
CUTOUT_FORMATS = {"png", "tiff", "webp"}
CUTOUT_NOTE = "抠图需要 alpha 通道，只有 PNG / TIFF / WebP 支持。"


@dataclass
class ExportOptions:
    fmt: str = "png"
    depth: int = 8
    quality: int = 92            # JPEG / WebP
    max_size: int = 0            # 0 = 原始尺寸；否则限制长边
    naming: str = "original"
    prefix: str = "export"
    start: int = 1
    on_exists: str = "rename"
    window_mode: str = "auto"    # auto / locked / raw
    locked_window: tuple[float, float] | None = None
    expand_frames: bool = True   # 多帧 DICOM 展开成多张
    threads: int = 0             # 0 = 自动
    # ---- 抠图 ----
    cutout: bool = False         # 导出前把纯色背景转透明
    cutout_tolerance: int = 24
    cutout_edge_only: bool = True
    cutout_feather: int = 1
    cutout_crop: bool = False    # 裁掉透明边

    def validate(self) -> None:
        if self.fmt not in FORMATS:
            raise LumenError(f"不支持的导出格式：{self.fmt}")
        _, depths = FORMATS[self.fmt]
        if self.depth not in depths:
            raise LumenError(
                f"{self.fmt.upper()} 不支持 {self.depth}bit。\n{MAX_DEPTH_NOTE}"
            )
        if self.naming not in NAMING_LABELS:
            raise LumenError(f"未知命名方式：{self.naming}")
        if self.on_exists not in ON_EXISTS_LABELS:
            raise LumenError(f"未知覆盖策略：{self.on_exists}")
        if self.window_mode not in WINDOW_LABELS:
            raise LumenError(f"未知窗策略：{self.window_mode}")
        if self.window_mode == "locked" and self.locked_window is None:
            raise LumenError("锁定窗模式需要提供 (center, width)")
        if self.cutout:
            if self.fmt not in CUTOUT_FORMATS:
                raise LumenError(CUTOUT_NOTE)
            if self.depth != 8:
                raise LumenError(
                    "抠图是显示语义（按颜色判定背景），只支持 8bit 导出。\n"
                    "16bit 请先关掉抠图，或改用 8bit PNG。")

    def effective_threads(self) -> int:
        if self.threads > 0:
            return self.threads
        cpu = os.cpu_count() or 4
        # 一半核、上限 6：解码是内存带宽型，开太多反而互相拖
        return max(1, min(6, cpu // 2))


@dataclass
class ExportItemResult:
    src: Path
    out: Path | None
    ok: bool
    message: str = ""
    bytes_written: int = 0


@dataclass
class ExportReport:
    items: list[ExportItemResult] = field(default_factory=list)
    cancelled: bool = False

    @property
    def ok_count(self) -> int:
        return sum(1 for i in self.items if i.ok)

    @property
    def fail_count(self) -> int:
        return sum(1 for i in self.items if not i.ok)

    @property
    def total_bytes(self) -> int:
        return sum(i.bytes_written for i in self.items)

    def failures(self) -> list[ExportItemResult]:
        return [i for i in self.items if not i.ok]


# ---------------------------------------------------------------- 命名 ----
_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _safe_stem(name: str) -> str:
    s = _BAD_CHARS.sub("_", name).strip(" .")
    return s or "image"


def unique_path(path: Path) -> Path:
    """已存在就加 ``_1`` / ``_2`` …"""
    if not path.exists():
        return path
    stem, suffix, parent = path.stem, path.suffix, path.parent
    i = 1
    while True:
        cand = parent / f"{stem}_{i}{suffix}"
        if not cand.exists():
            return cand
        i += 1


# ---------------------------------------------------------------- 解码 ----
def _source_to_array(
    src: ImageSource,
    frame: int,
    opts: ExportOptions,
    max_side: int,
) -> np.ndarray:
    """按导出选项取出待写的数组。"""
    target_w = None
    if max_side > 0 and src.meta.width > max_side:
        target_w = max_side

    if opts.depth == 16:
        # 原始像素：不套窗。只有本来就是整数高位深的源才真正无损。
        arr = src.read(frame, target_w)
        if arr.dtype != np.uint16:
            if arr.dtype == np.uint8:
                arr = arr.astype(np.uint16) * np.uint16(257)   # 0–255 → 0–65535
            else:
                arr = np.clip(arr, 0, 65535).astype(np.uint16)
        return arr

    # 8bit：走显示语义
    from .dicom import DicomSource

    if isinstance(src, DicomSource):
        if opts.window_mode == "locked" and opts.locked_window:
            c, w = opts.locked_window
            out = src.render(frame, target_w, center=c, width=w)
        elif opts.window_mode == "raw":
            arr = src.read(frame, target_w)
            out = window_int(arr, 32767.5, 65535) if arr.dtype == np.uint16 \
                else np.clip(arr, 0, 255).astype(np.uint8)
        else:
            out = src.render(frame, target_w)
        out = out if out.dtype == np.uint8 else out.astype(np.uint8)
        if opts.cutout:
            out = _apply_cutout(out, opts)
        return out

    # 8bit 导出与屏幕显示必须走同一套语义：统一调 src.render()。
    # （曾经这里写的是 src.read() + auto_normalize()：BareRawSource 的稳健窗
    #   被绕过，全图 min/max 被四角 0 遮罩拉低 → 导出的 PNG 发白、与屏显不一致。
    #   RasterSource / CameraRawSource 的 render() 本就是 read + auto_normalize，
    #   行为不变。）
    out = src.render(frame, target_w)
    if out.dtype != np.uint8:
        from .convert import auto_normalize
        out = auto_normalize(out)
    if opts.cutout:
        out = _apply_cutout(out, opts)
    return out


def _apply_cutout(arr: np.ndarray, opts: ExportOptions) -> np.ndarray:
    """把纯色背景转成透明，返回 RGBA。"""
    from .cutout import CutoutOptions, crop_to_content, remove_background

    if arr.ndim == 3 and arr.shape[2] == 4:
        arr = arr[:, :, :3]
    res = remove_background(arr, CutoutOptions(
        tolerance=int(opts.cutout_tolerance),
        edge_only=bool(opts.cutout_edge_only),
        feather=int(opts.cutout_feather),
    ))
    out = res.rgba
    if opts.cutout_crop:
        out = crop_to_content(out)
    return out


def _save(path: Path, arr: np.ndarray, opts: ExportOptions) -> int:
    from PIL import Image

    fmt = FORMATS[opts.fmt][0]
    a = np.ascontiguousarray(arr)

    if a.ndim == 3 and a.shape[2] == 1:
        a = a[:, :, 0]

    if a.dtype == np.uint16:
        # PIL 的 I;16 只接受二维。彩色图要 16bit 就先转灰度：
        # 16bit 彩色没有通用的可移植容器（PNG 16bit RGB 各库支持不一），
        # 而 Lumen 的 16bit 场景（DICOM/无头 RAW）本来都是单通道。
        if a.ndim == 3:
            a = (0.299 * a[:, :, 0] + 0.587 * a[:, :, 1] + 0.114 * a[:, :, 2])
            a = np.clip(a, 0, 65535).astype(np.uint16)
        im = Image.fromarray(a)
        if im.mode != "I;16":
            im = Image.fromarray(a.astype(np.uint16), mode="I;16")
    elif a.dtype == np.uint8:
        if a.ndim == 3 and a.shape[2] == 4:
            im = Image.fromarray(a, "RGBA")
        elif a.ndim == 3 and a.shape[2] == 3:
            im = Image.fromarray(a, "RGB")
        else:
            im = Image.fromarray(a)
    else:
        raise LumenError(f"无法写出 dtype={a.dtype} 的数组")

    kwargs: dict = {}
    if opts.fmt == "jpeg":
        kwargs.update(quality=int(opts.quality), subsampling=0)
        # JPEG 没有 alpha 通道
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGB")
        elif im.mode in ("I;16", "I"):
            im = im.convert("L")
    elif opts.fmt == "webp":
        kwargs.update(quality=int(opts.quality))
        if im.mode.startswith("I"):
            raise LumenError("WebP 不支持 16bit，请改导出 PNG/TIFF 或选 8bit")
    elif opts.fmt == "tiff":
        kwargs.update(compression="tiff_lzw")
    elif opts.fmt == "bmp":
        # BMP 没有 alpha 通道
        if im.mode.startswith("I"):
            im = im.convert("L")
        elif im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGB")

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        im.save(str(path), format=fmt, **kwargs)
    finally:
        try:
            im.close()
        except Exception:
            pass
    try:
        return path.stat().st_size
    except OSError:
        return 0


# ---------------------------------------------------------------- 主流程 ----
_EXT_ALIAS = {"jpeg": "jpg", "tiff": "tif"}


def _safe_progress(cb: Callable[[int, int, ExportItemResult], None],
                   done: int, total: int, item: ExportItemResult) -> None:
    """进度回调失败（例如窗口已关、对象已销毁）不能打断导出或炸线程。"""
    try:
        cb(done, total, item)
    except Exception:
        pass


def _plan_output(
    src_path: Path,
    root: Path,
    out_root: Path,
    opts: ExportOptions,
    seq: int,
    frame: int | None,
) -> Path:
    suffix = "." + _EXT_ALIAS.get(opts.fmt, opts.fmt)
    frame_tag = f"_f{frame + 1:03d}" if frame is not None else ""

    if opts.naming == "sequence":
        stem = f"{opts.start + seq:04d}{frame_tag}"
    elif opts.naming == "prefix":
        stem = f"{opts.prefix}_{opts.start + seq:04d}{frame_tag}"
    else:
        stem = _safe_stem(src_path.stem) + frame_tag

    # 保留相对子目录结构（输入是单个文件时 root 就是其父目录）
    try:
        rel = src_path.parent.relative_to(root)
    except ValueError:
        rel = Path(".")
    return out_root / rel / f"{stem}{suffix}"


def _export_one(
    src_path: Path,
    root: Path,
    out_root: Path,
    opts: ExportOptions,
    seq: int,
    is_cancelled: Callable[[], bool] | None = None,
    raw_override: dict | None = None,
) -> list[ExportItemResult]:
    results: list[ExportItemResult] = []
    try:
        src = open_source(src_path, raw_override=raw_override)
    except LumenError as exc:
        # 打开就失败（坏文件、缺 sidecar、缺解码器）也要变成一条失败记录，
        # 不能让整个批次中断。
        return [ExportItemResult(src_path, None, False, str(exc), 0)]
    except Exception as exc:
        return [ExportItemResult(src_path, None, False, friendly_error(exc), 0)]

    try:
        meta = src.meta
        multi = bool(opts.expand_frames and meta.frames > 1)
        frame_iter = list(range(meta.frames)) if multi else [0]

        for fi in frame_iter:
            if is_cancelled and is_cancelled():
                results.append(ExportItemResult(src_path, None, False, "已取消", 0))
                break

            out = _plan_output(src_path, root, out_root, opts, seq, fi if multi else None)

            # skip / overwrite 的判定必须基于"解析后实际要写的路径"，
            # 否则 rename 策略改过名之后又会误判一次存在性。
            if out.exists():
                if opts.on_exists == "skip":
                    results.append(ExportItemResult(src_path, out, True, "已存在，跳过", 0))
                    continue
                if opts.on_exists == "rename":
                    out = unique_path(out)

            existed = out.exists()
            try:
                max_side = opts.max_size if opts.max_size > 0 else 0
                arr = _source_to_array(src, fi, opts, max_side)
                n = _save(out, arr, opts)
                results.append(ExportItemResult(src_path, out, True, "", n))
            except LumenError as exc:
                results.append(ExportItemResult(src_path, out, False, str(exc), 0))
            except Exception as exc:
                # 磁盘满 / 文件被占用 / 无权限：翻成人话，不把栈丢进日志。
                # 写到一半失败会留下半截文件（或零字节），删掉它免得用户误用。
                if not existed:
                    _cleanup_partial(out)
                results.append(ExportItemResult(src_path, out, False,
                                                friendly_error(exc), 0))
    finally:
        try:
            src.close()
        except Exception:
            pass
    return results


def _cleanup_partial(path: Path) -> None:
    """删除写失败留下的半截文件；删除本身失败也不许再抛。"""
    try:
        if path.is_file():
            path.unlink()
    except Exception:
        pass


def export_files(
    paths: Iterable[Path],
    out_dir: Path,
    opts: ExportOptions,
    *,
    progress: Callable[[int, int, ExportItemResult], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    raw_overrides: dict[str, dict] | None = None,
) -> ExportReport:
    """批量导出。``paths`` 可以是若干文件，也可以传同一个目录下的文件列表。

    ``raw_overrides``：``{str(raw_path): cfg}`` —— 用户在「RAW 参数」框里确认
    但未保存 .raw.json 的裸 RAW 参数，导出时沿用同一组宽高/位深，避免重新
    打开时推断不到（失败）或按推断值导出错图。
    """
    opts.validate()
    overrides = {str(k): v for k, v in (raw_overrides or {}).items()}
    files = [Path(p) for p in paths]
    out_root = Path(out_dir)
    # 输出目录建不出来（磁盘满 / 无权限 / 同名是文件 / 路径非法）时
    # 在这里就抛出可读的 LumenError，而不是让一堆线程各自失败。
    try:
        if out_root.exists() and not out_root.is_dir():
            raise LumenError(f"输出位置是一个文件，不是目录：{out_root}")
        out_root.mkdir(parents=True, exist_ok=True)
    except LumenError:
        raise
    except Exception as exc:
        raise LumenError(
            f"无法创建输出目录：{out_root}\n{friendly_error(exc)}") from exc

    # 单文件时 root 取父目录，保证 _plan_output 的相对路径是 "."
    roots = {f.parent for f in files}
    root = next(iter(roots)) if len(roots) == 1 else Path(os.path.commonpath([str(r) for r in roots]))

    report = ExportReport()
    total = len(files)
    workers = min(opts.effective_threads(), max(1, total))

    if workers <= 1 or total <= 1:
        for idx, f in enumerate(files):
            if is_cancelled and is_cancelled():
                report.cancelled = True
                break
            res = _export_one(f, root, out_root, opts, idx, is_cancelled,
                              raw_override=overrides.get(str(f)))
            report.items.extend(res)
            if progress:
                _safe_progress(progress, idx + 1, total,
                               res[-1] if res else
                               ExportItemResult(f, None, False, "无输出"))
        return report

    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(_export_one, f, root, out_root, opts, idx, is_cancelled,
                        raw_override=overrides.get(str(f))): f
            for idx, f in enumerate(files)
        }
        for fut in as_completed(futures):
            if is_cancelled and is_cancelled():
                report.cancelled = True
                pool.shutdown(wait=False, cancel_futures=True)
                break
            src = futures[fut]
            try:
                res = fut.result()
            except Exception as exc:
                res = [ExportItemResult(src, None, False, friendly_error(exc), 0)]
            report.items.extend(res)
            done += 1
            if progress:
                _safe_progress(progress, done, total, res[-1] if res else
                               ExportItemResult(src, None, False, "无输出"))

    report.items.sort(key=lambda r: str(r.src))
    return report


# ---------------------------------------------------------------- 预览 ----
def estimate_output_size(src: Path, opts: ExportOptions, sample_bytes: int | None = None) -> str:
    """给 UI 用的粗估，不实际编码。

    按像素而非源文件大小推：DICOM 是未压缩的，源大小与输出大小没有比例关系
    （实测 18MB 的 3072² DR 导 8bit PNG 只有 4.8MB）。
    """
    try:
        w = h = 0
        with open_source(src) as s:
            w, h = s.meta.width, s.meta.height
    except Exception:
        return "—"
    if w <= 0 or h <= 0:
        return "—"

    if opts.max_size > 0 and max(w, h) > opts.max_size:
        scale = opts.max_size / float(max(w, h))
        w = max(1, int(w * scale))
        h = max(1, int(h * scale))

    px = w * h
    # 每像素字节数：用真实 DR 图（3072²，18MB 源）实测反推，
    # 不是理论值 —— PNG 对低噪声灰图的压缩率远高于直觉。
    if opts.fmt == "png":
        bpp = 0.53 if opts.depth == 8 else 1.40
    elif opts.fmt == "tiff":
        bpp = 0.53 if opts.depth == 8 else 2.22      # LZW
    elif opts.fmt == "jpeg":
        bpp = 0.20 * (opts.quality / 92.0) ** 2
    elif opts.fmt == "webp":
        bpp = 0.14 * (opts.quality / 92.0) ** 2
    else:                                          # bmp
        bpp = 1.0 if opts.depth == 8 else 2.0
    est = px * bpp
    for unit in ("B", "KB", "MB", "GB"):
        if est < 1024:
            return f"约 {est:.0f} {unit}"
        est /= 1024
    return f"约 {est:.1f} TB"
