"""测量工具核心数学：长度 / 角度 / 矩形 ROI 统计（P1-1）。

纯函数，不依赖 Qt / 具体解码器：
- 输入坐标统一是**图像像素坐标** (x, y)，x 向右、y 向下；
- 物理换算用 ``Spacing = (row_mm, col_mm)``：y 方向乘 row_mm，x 方向乘 col_mm
  （DICOM PixelSpacing 的第一个值是行间距，别写反了）；
- DICOM 的 RescaleSlope / RescaleIntercept 只做线性换算：
  mean = mean0·slope + intercept，std = std0·|slope|。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

Spacing = tuple[float, float]        # (row_mm, col_mm)


@dataclass
class RoiStats:
    """矩形 ROI 统计结果。像素范围是数组坐标 ``[x0, x1) × [y0, y1)``。"""

    x0: int = 0
    y0: int = 0
    x1: int = 0
    y1: int = 0
    width_px: float = 0.0
    height_px: float = 0.0
    area_px: float = 0.0
    width_mm: float | None = None
    height_mm: float | None = None
    area_mm2: float | None = None
    count: int = 0
    mean: float = 0.0
    std: float = 0.0
    min: float = 0.0
    max: float = 0.0


@dataclass
class Measurement:
    """一次测量：kind ∈ {"length", "angle", "rect"}。"""

    kind: str
    points: list[tuple[float, float]] = field(default_factory=list)
    label: str = ""
    px: float = 0.0
    mm: float | None = None
    angle_deg: float | None = None
    roi: RoiStats | None = None


# ---------------------------------------------------------------- 几何 ----
def distance_px(p1, p2) -> tuple[float, float, float]:
    """返回 (dx, dy, 像素长度)。"""
    dx = float(p2[0]) - float(p1[0])
    dy = float(p2[1]) - float(p1[1])
    return dx, dy, math.hypot(dx, dy)


def distance_mm(p1, p2, spacing: Spacing | None) -> float | None:
    """按像素间距换算物理长度（mm）。x 用 col_mm，y 用 row_mm。"""
    if not spacing:
        return None
    dx = float(p2[0]) - float(p1[0])
    dy = float(p2[1]) - float(p1[1])
    row_mm, col_mm = float(spacing[0]), float(spacing[1])
    return math.hypot(dx * col_mm, dy * row_mm)


def angle_deg(p1, vertex, p2) -> float:
    """三点夹角（度），vertex 为顶点，范围 0–180。"""
    v1 = (float(p1[0]) - float(vertex[0]), float(p1[1]) - float(vertex[1]))
    v2 = (float(p2[0]) - float(vertex[0]), float(p2[1]) - float(vertex[1]))
    n1 = math.hypot(*v1)
    n2 = math.hypot(*v2)
    if n1 == 0.0 or n2 == 0.0:
        return 0.0
    cos = (v1[0] * v2[0] + v1[1] * v2[1]) / (n1 * n2)
    cos = max(-1.0, min(1.0, cos))
    return math.degrees(math.acos(cos))


def rect_pixel_bounds(p1, p2, shape: tuple[int, ...] | None = None
                      ) -> tuple[int, int, int, int]:
    """两个拖动点 → 整数像素矩形 ``(x0, y0, x1, y1)``（右/下边界不含）。

    ``shape`` 是数组形状 (H, W[, C])，用于裁剪到图内。
    """
    x0 = int(math.floor(min(float(p1[0]), float(p2[0]))))
    x1 = int(math.ceil(max(float(p1[0]), float(p2[0]))))
    y0 = int(math.floor(min(float(p1[1]), float(p2[1]))))
    y1 = int(math.ceil(max(float(p1[1]), float(p2[1]))))
    if shape is not None and len(shape) >= 2:
        h, w = int(shape[0]), int(shape[1])
        x0 = max(0, min(w, x0))
        x1 = max(0, min(w, x1))
        y0 = max(0, min(h, y0))
        y1 = max(0, min(h, y1))
    return x0, y0, x1, y1


# ---------------------------------------------------------------- ROI ----
def _to_gray_stats_array(arr: np.ndarray) -> np.ndarray:
    """ROI 统计只对灰度做；彩色取整数亮度（与直方图同一套系数）。"""
    a = np.asarray(arr)
    if a.ndim == 2:
        return a
    if a.ndim == 3:
        if a.shape[2] == 1:
            return a[:, :, 0]
        if a.shape[2] >= 3:
            sub = a[..., :3].astype(np.uint16)
            return ((sub[..., 0] * 77 + sub[..., 1] * 150
                     + sub[..., 2] * 29) >> 8).astype(np.uint8)
        return a[:, :, 0]
    raise ValueError(f"不支持的数组形状: {a.shape}")


def roi_stats(
    arr: np.ndarray,
    p1,
    p2,
    *,
    spacing: Spacing | None = None,
    slope: float = 1.0,
    intercept: float = 0.0,
    source_scale: float = 1.0,
) -> RoiStats:
    """矩形 ROI 的像素统计。

    - ``arr``：原始像素数组（通常全分辨率；大图可传降采样数组并给
      ``source_scale = 源宽 / 数组宽``，面积按源像素折算）；
    - ``spacing``：(row_mm, col_mm)；
    - ``slope/intercept``：原始像素 → 物理值的线性变换；
    - 均值为物理值空间的均值，标准差为总体标准差（ddof=0）。
    - 区域完全在图外或为空时返回 count=0（不抛异常）。
    """
    a = _to_gray_stats_array(arr)
    h, w = a.shape[:2]
    x0, y0, x1, y1 = rect_pixel_bounds(p1, p2, (h, w))
    wpx = x1 - x0
    hpx = y1 - y0
    scale = max(1e-6, float(source_scale))
    src_w = wpx * scale
    src_h = hpx * scale
    area_px = src_w * src_h

    width_mm = height_mm = area_mm2 = None
    if spacing:
        row_mm, col_mm = float(spacing[0]), float(spacing[1])
        width_mm = src_w * col_mm
        height_mm = src_h * row_mm
        area_mm2 = area_px * row_mm * col_mm

    stats = RoiStats(
        x0=x0, y0=y0, x1=x1, y1=y1,
        width_px=src_w, height_px=src_h, area_px=area_px,
        width_mm=width_mm, height_mm=height_mm, area_mm2=area_mm2,
    )
    if wpx <= 0 or hpx <= 0:
        return stats

    region = a[y0:y1, x0:x1]
    r = region.astype(np.float32, copy=False)
    mean0 = float(r.mean(dtype=np.float64))
    std0 = float(r.std(dtype=np.float64))
    min0 = float(region.min())
    max0 = float(region.max())

    s = float(slope)
    b = float(intercept)
    stats.count = int(region.size)
    stats.mean = mean0 * s + b
    stats.std = std0 * abs(s)
    v1, v2 = min0 * s + b, max0 * s + b
    stats.min, stats.max = (v1, v2) if v1 <= v2 else (v2, v1)
    return stats


# ---------------------------------------------------------------- 组装 ----
def _fmt_number(v: float) -> str:
    if abs(v) >= 100:
        return f"{v:.0f}"
    if abs(v) >= 10:
        return f"{v:.1f}"
    return f"{v:.2f}"


def measure_length(p1, p2, spacing: Spacing | None = None) -> Measurement:
    dx, dy, px = distance_px(p1, p2)
    mm = distance_mm(p1, p2, spacing)
    label = f"{px:.1f} px" + (f" / {mm:.2f} mm" if mm is not None else "")
    return Measurement(kind="length", points=[tuple(p1), tuple(p2)],
                       label=label, px=px, mm=mm)


def measure_angle(p1, vertex, p2) -> Measurement:
    ang = angle_deg(p1, vertex, p2)
    return Measurement(kind="angle", points=[tuple(p1), tuple(vertex), tuple(p2)],
                       label=f"{ang:.1f}°", angle_deg=ang)


def measure_rect(
    p1,
    p2,
    arr: np.ndarray | None = None,
    *,
    spacing: Spacing | None = None,
    slope: float = 1.0,
    intercept: float = 0.0,
    source_scale: float = 1.0,
) -> Measurement:
    """矩形 ROI 测量。``arr`` 为空时只给几何尺寸（面积），统计量不可用。"""
    if arr is None:
        x0, y0, x1, y1 = rect_pixel_bounds(p1, p2)
        scale = max(1e-6, float(source_scale))
        wpx = (x1 - x0) * scale
        hpx = (y1 - y0) * scale
        area = wpx * hpx
        mm_w = mm_h = mm_a = None
        if spacing:
            mm_w = wpx * spacing[1]
            mm_h = hpx * spacing[0]
            mm_a = area * spacing[0] * spacing[1]
        roi = RoiStats(x0=x0, y0=y0, x1=x1, y1=y1,
                       width_px=wpx, height_px=hpx, area_px=area,
                       width_mm=mm_w, height_mm=mm_h, area_mm2=mm_a)
        label = f"{wpx:.0f}×{hpx:.0f} px · 面积 {area:.0f} px²"
        if mm_a is not None:
            label += f" / {mm_a:.2f} mm²"
        return Measurement(kind="rect", points=[tuple(p1), tuple(p2)],
                           label=label, roi=roi)

    roi = roi_stats(arr, p1, p2, spacing=spacing, slope=slope,
                    intercept=intercept, source_scale=source_scale)
    if roi.count == 0:
        label = "矩形 ROI（区域内无像素）"
    else:
        parts = [f"{roi.width_px:.0f}×{roi.height_px:.0f} px"]
        if roi.width_mm is not None and roi.height_mm is not None:
            parts.append(f"{roi.width_mm:.2f}×{roi.height_mm:.2f} mm")
        area = f"面积 {roi.area_px:.0f} px²"
        if roi.area_mm2 is not None:
            area += f" / {roi.area_mm2:.2f} mm²"
        parts.append(area)
        parts.append(f"均值 {_fmt_number(roi.mean)}")
        parts.append(f"标准差 {_fmt_number(roi.std)}")
        label = " · ".join(parts)
    return Measurement(kind="rect", points=[tuple(p1), tuple(p2)],
                       label=label, roi=roi)


def compute_measurement(
    kind: str,
    points: list[tuple[float, float]],
    arr: np.ndarray | None = None,
    *,
    spacing: Spacing | None = None,
    slope: float = 1.0,
    intercept: float = 0.0,
    source_scale: float = 1.0,
) -> Measurement:
    """按工具类型派发。点数不足时抛 ValueError（调用方应保证不会发生）。"""
    if kind == "length":
        if len(points) < 2:
            raise ValueError("长度测量需要 2 个点")
        return measure_length(points[0], points[1], spacing)
    if kind == "angle":
        if len(points) < 3:
            raise ValueError("角度测量需要 3 个点")
        return measure_angle(points[0], points[1], points[2])
    if kind == "rect":
        if len(points) < 2:
            raise ValueError("矩形 ROI 需要 2 个点")
        return measure_rect(points[0], points[1], arr, spacing=spacing,
                            slope=slope, intercept=intercept,
                            source_scale=source_scale)
    raise ValueError(f"未知测量类型: {kind}")
