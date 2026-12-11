"""自动抠图：把"纯色/近纯色背景"转成透明。

核心思路（三步，全部纯 numpy，不依赖 scipy/OpenCV）：

1. **估计背景色**：取图像四边一圈像素的**逐通道中位数**。中位数比均值
   抗干扰——物体即使压到某个边角，边框里仍有大量背景像素。
2. **算相似掩码**：每像素与背景色的**各通道最大差** ≤ 容差就算"像背景"。
   用最大差（而非平均差）才不会把"接近背景但某个通道差很多"的物体吃掉。
3. **只去掉与图像边缘连通的背景**：这一步是关键。纯色物体内部可能和背景
   同色（比如白底上的白色标签），若不限制连通性会把物体也挖空。
   连通域用**扫描线 + 并查集**实现（不用 scipy），大图也只占 O(行数) 的
   Python 循环。

羽化用 Pillow 的 GaussianBlur 只作用在 alpha 通道上，彩色数据零损失。

位深约定：抠图是**显示语义**（"看起来像什么颜色"），所以只在 8bit 上做。
16bit 原始数据不做抠图——那样会破坏归档数据。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .errors import LumenError


@dataclass
class CutoutOptions:
    """抠图参数。

    tolerance: 逐通道最大允许差（0–255）。越小越严格。
    edge_only: 只去掉与图像边缘连通的背景。关掉更激进（连物体内部的
               同色区域也挖掉）。
    feather:   边缘羽化半径（像素，0 = 硬边）。
    """

    tolerance: int = 24
    edge_only: bool = True
    feather: int = 1

    def validate(self) -> None:
        if not 0 <= int(self.tolerance) <= 255:
            raise LumenError("容差必须在 0–255 之间")
        if int(self.feather) < 0 or int(self.feather) > 64:
            raise LumenError("羽化半径必须在 0–64 像素之间")


@dataclass
class CutoutResult:
    rgba: np.ndarray                 # (H, W, 4) uint8
    bg_color: tuple[int, int, int]
    removed_ratio: float             # 被判定为背景的像素占比 0–1
    components: int                 # 去掉的连通域个数


# ---------------------------------------------------------------- 颜色 ----
def _to_rgb(arr: np.ndarray) -> np.ndarray:
    """任意形状 → (H, W, 3) uint8。灰度复制成三通道；带 alpha 的丢掉 alpha。

    ⚠️ 大图慎用：灰度图会被复制成 3 份（10000² 的 16bit 灰度
    → 200MB → 600MB）。大图路径请用 ``_row_view`` 按行取。
    """
    a = np.asarray(arr)
    if a.ndim == 2:
        if a.dtype != np.uint8:
            a = np.clip(a, 0, 255).astype(np.uint8)
        return np.repeat(a[:, :, None], 3, axis=2)
    if a.ndim == 3:
        if a.shape[2] == 1:
            if a.dtype != np.uint8:
                a = np.clip(a, 0, 255).astype(np.uint8)
            return np.repeat(a, 3, axis=2)
        if a.shape[2] >= 3:
            rgb = a[:, :, :3]
            if rgb.dtype != np.uint8:
                rgb = np.clip(rgb, 0, 255).astype(np.uint8)
            return np.ascontiguousarray(rgb)
    raise LumenError(f"不支持的形状：{a.shape}")


def _row_view(arr: np.ndarray, y0: int, y1: int) -> np.ndarray:
    """取第 y0..y1 行，转成 (行数, 3) uint8 —— 不复制整图。

    灰度图在这里才展开成 3 通道（只展开这一段），
    避免 10000² 灰度图一次性变成 600MB。
    """
    a = arr[y0:y1]
    if a.ndim == 2:
        if a.dtype != np.uint8:
            a = np.clip(a, 0, 255).astype(np.uint8)
        return np.repeat(a[:, :, None], 3, axis=2)
    if a.shape[2] == 1:
        if a.dtype != np.uint8:
            a = np.clip(a, 0, 255).astype(np.uint8)
        return np.repeat(a, 3, axis=2)
    rgb = a[:, :, :3]
    if rgb.dtype != np.uint8:
        rgb = np.clip(rgb, 0, 255).astype(np.uint8)
    return rgb


def _shape_of(arr: np.ndarray) -> tuple[int, int]:
    a = np.asarray(arr)
    if a.ndim == 2:
        return a.shape
    if a.ndim == 3 and a.shape[2] >= 1:
        return a.shape[0], a.shape[1]
    raise LumenError(f"不支持的形状：{a.shape}")


def estimate_background(arr: np.ndarray, ring: int = 2) -> tuple[int, int, int]:
    """估计背景色：四边一圈像素的逐通道中位数。

    ``ring`` 是取边几圈像素（默认 2）。图像太小时自动收窄。
    """
    h, w = _shape_of(arr)
    r = max(1, min(int(ring), max(1, min(h, w) // 4)))
    parts = [
        _row_view(arr, 0, r).reshape(-1, 3),
        _row_view(arr, h - r, h).reshape(-1, 3),
    ]
    if r < w:
        left = np.asarray(arr[:, :r])
        right = np.asarray(arr[:, w - r:])
        parts.append(_row_view(left, 0, left.shape[0]).reshape(-1, 3))
        parts.append(_row_view(right, 0, right.shape[0]).reshape(-1, 3))
    samples = np.concatenate(parts, axis=0)
    med = np.median(samples.astype(np.float32), axis=0)
    return (int(round(med[0])), int(round(med[1])), int(round(med[2])))


# ---------------------------------------------------------------- 连通域 ----
def _flood_from_border(mask: np.ndarray) -> np.ndarray:
    """标记与图像边界连通的背景像素（4 邻域）。

    实现：**扫描线 + 并查集**（同 `_label_components` 的思路，但只给
    与边界连通的段打标）。

    为什么不用"逐轮扩散"：那需要 O(深度) 轮全图扫描 —— 2000² 的实心方块
    要 1000 轮 × 4M 像素 = 40 亿次运算，实测 3.9 秒。扫描线只扫一遍。

    为什么不用 scipy.ndimage.label：不想为这一个功能引入 scipy 依赖
    （安装包会大 30MB+）。这里手写扫描线，段数少时很快。
    """
    h, w = mask.shape
    if not mask.any():
        return np.zeros((h, w), bool)

    labels = np.zeros((h, w), np.int32)
    parent = [0]

    def find(x: int) -> int:
        root = x
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:
            parent[x], x = root, parent[x]
        return root

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    next_label = 1
    for y in range(h):
        row = mask[y]
        if not row.any():
            continue
        diff = np.diff(np.concatenate(([0], row.astype(np.uint8), [0])))
        edges = np.flatnonzero(diff)
        prev_runs: list[tuple[int, int, int]] = []
        for k in range(0, len(edges), 2):
            s, e = int(edges[k]), int(edges[k + 1])
            lab = 0
            for ps, pe, pl in prev_runs:
                if s < pe and ps < e:
                    if lab == 0:
                        lab = pl
                    else:
                        union(lab, pl)
            if lab == 0:
                lab = next_label
                parent.append(lab)
                next_label += 1
            labels[y, s:e] = lab
            prev_runs.append((s, e, lab))

    # 找出所有碰到图像边界的段 → 它们的根就是"与边界连通"
    border = np.concatenate([labels[0, :], labels[h - 1, :],
                             labels[:, 0], labels[:, w - 1]])
    border = border[border > 0]
    if border.size == 0:
        return np.zeros((h, w), bool)

    roots = {find(int(v)) for v in np.unique(border)}
    out = np.zeros((h, w), bool)
    # 把与边界同根的标签全部标出
    flat = labels.reshape(-1)
    remap = np.zeros(next_label, bool)
    for i in range(1, next_label):
        remap[i] = find(i) in roots
    out = remap[flat].reshape(h, w)
    return out


def _label_components(mask: np.ndarray) -> tuple[np.ndarray, int]:
    """扫描线连通域标记（4 邻域）。

    返回 (labels int32, count)。labels 里 0 表示"不属于任何候选连通域"。
    用并查集合并跨行的段；纯 Python，但每行只处理"段"（run）而不是像素，
    3072² 的大图通常只有几千段，毫秒级。
    """
    h, w = mask.shape
    labels = np.zeros((h, w), np.int32)
    parent = [0]

    def find(x: int) -> int:
        root = x
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:      # 路径压缩
            parent[x], x = root, parent[x]
        return root

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    next_label = 1
    for y in range(h):
        row = mask[y]
        if not row.any():
            continue
        # 找出该行的连续段 [start, end)
        diff = np.diff(np.concatenate(([0], row.astype(np.uint8), [0])))
        edges = np.flatnonzero(diff)
        prev_runs: list[tuple[int, int, int]] = []
        for k in range(0, len(edges), 2):
            s, e = int(edges[k]), int(edges[k + 1])
            lab = 0
            for ps, pe, pl in prev_runs:
                if s < pe and ps < e:          # 与上一行某段重叠
                    if lab == 0:
                        lab = pl
                    else:
                        union(lab, pl)
            if lab == 0:
                lab = next_label
                parent.append(lab)
                next_label += 1
            labels[y, s:e] = lab
            prev_runs.append((s, e, lab))

    count = next_label - 1
    if count > 0:
        remap = np.zeros(next_label, np.int32)
        for i in range(1, next_label):
            remap[i] = find(i)
        labels = remap[labels]
    return labels, count


def _components_touching_border(labels: np.ndarray, count: int) -> np.ndarray:
    """标记所有"碰到了图像边缘"的连通域。"""
    if count == 0:
        return np.zeros(0, bool)
    border = np.concatenate([
        labels[0, :], labels[-1, :], labels[:, 0], labels[:, -1],
    ])
    border = border[border > 0]
    if border.size == 0:
        return np.zeros(count + 1, bool)
    touching = np.zeros(count + 1, bool)
    touching[np.unique(border)] = True
    touching[0] = False          # 0 是"不属于候选"的像素
    return touching


# ---------------------------------------------------------------- 主流程 ----
def build_alpha_streaming(
    band_factory,
    opts: CutoutOptions | None = None,
    bg_color: tuple[int, int, int] | None = None,
):
    """流式算 alpha。

    ``band_factory`` 必须是**可调用对象**，每次调用返回一个全新的
    ``(y0, y1, rgb)`` 生成器（例如 ``lambda: src.read_bands(512)``）。

    🔴 为什么必须是工厂而不是生成器本身：背景色要从**边框**估，
    而边框（下边界）在流的末尾 —— 不知道背景色就没法算"像背景"的段。
    所以必须扫两遍：第一遍只取边框样本，第二遍算段。
    生成器只能消费一次，因此这里要的是"能再开一次流"的工厂。

    （第一版直接存下所有行带，等于整图驻留 —— 流式就白做了。）

    内存对比（10000² RGB）：
        一次性解码      RGB 286MB + int16 diff 572MB ≈ 858MB
        流式            一个行带 15MB + 行段表（几十 KB）+ alpha 95MB

    返回 (TiledMask, 背景色, 去掉的像素数)。
    """
    if not callable(band_factory):
        raise LumenError(
            "build_alpha_streaming 需要可调用的 band_factory（能再开一次流），"
            "不能直接传生成器 —— 见函数文档。")

    o = opts or CutoutOptions()
    o.validate()
    tol = int(o.tolerance)

    # ---- 第一遍：只取边框样本（首带前 2 行 + 末带后 2 行 + 首末列）----
    first_band = None
    last_band = None
    total_h = 0
    total_w = 0
    for y0, y1, arr in band_factory():
        if first_band is None:
            first_band = arr
        last_band = arr
        total_h = max(total_h, y1)
        total_w = max(total_w, arr.shape[1])
    if first_band is None or total_h == 0:
        raise LumenError("没有读到任何像素")

    if bg_color is not None:
        bg = bg_color
    else:
        samples = [
            first_band[:2].reshape(-1, 3),
            first_band[:, :2].reshape(-1, 3),
            first_band[:, -2:].reshape(-1, 3),
            last_band[-2:].reshape(-1, 3),
            last_band[:, :2].reshape(-1, 3),
            last_band[:, -2:].reshape(-1, 3),
        ]
        smp = np.concatenate(samples, axis=0)
        med = np.median(smp.astype(np.float32), axis=0)
        bg = (int(round(med[0])), int(round(med[1])), int(round(med[2])))
    del first_band, last_band

    # ---- 第二遍：逐行算段（只存段，不存像素）----
    row_runs: list[list[tuple[int, int]]] = []
    bgv = np.asarray(bg, np.int16)
    for y0, y1, arr in band_factory():
        for i in range(arr.shape[0]):
            diff = np.abs(arr[i].astype(np.int16) - bgv)
            m = diff.max(axis=1) <= tol
            if not m.any():
                row_runs.append([])
                continue
            d = np.diff(np.concatenate(([0], m.astype(np.uint8), [0])))
            e = np.flatnonzero(d)
            row_runs.append([(int(e[k]), int(e[k + 1])) for k in range(0, len(e), 2)])

    return _runs_to_alpha(row_runs, o, bg, total_h, total_w)


def _runs_to_alpha(row_runs, opts: CutoutOptions, bg, h: int, w: int):
    """把"每行的背景段"合并成 alpha（流式与分块两条路径共用）。"""
    from .tiled_mask import TiledMask

    parent = [0]

    def find(x: int) -> int:
        r = x
        while parent[r] != r:
            r = parent[r]
        while parent[x] != r:
            parent[x], x = r, parent[x]
        return r

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    labels: list[list[tuple[int, int, int]]] = []
    nxt = 1
    prev: list[tuple[int, int, int]] = []
    for runs in row_runs:
        cur: list[tuple[int, int, int]] = []
        for s, e in runs:
            lab = 0
            for ps, pe, pl in prev:
                if s < pe and ps < e:
                    if lab == 0:
                        lab = pl
                    else:
                        union(lab, pl)
            if lab == 0:
                lab = nxt
                parent.append(lab)
                nxt += 1
            cur.append((s, e, lab))
        labels.append(cur)
        prev = cur

    roots = set()
    if labels:
        for s, e, lab in labels[0]:
            roots.add(find(lab))
        for s, e, lab in labels[-1]:
            roots.add(find(lab))
        for yi, cur in enumerate(labels):
            if yi in (0, len(labels) - 1):
                continue
            if cur:
                roots.add(find(cur[0][2]))
                roots.add(find(cur[-1][2]))

    out = TiledMask(h, w, fill=255)
    count = 0
    for yi, cur in enumerate(labels):
        for s, e, lab in cur:
            if (not opts.edge_only) or (find(lab) in roots):
                out.fill_rect(yi, yi + 1, s, e, 0)
                count += e - s
    return out, bg, count


def build_alpha(
    arr: np.ndarray,
    opts: CutoutOptions | None = None,
    bg_color: tuple[int, int, int] | None = None,
    *,
    tiled: bool = False,
):
    """算出 alpha 通道。

    返回 (alpha, 背景色, 去掉的连通域数)。
    alpha: 255=保留，0=透明。

    ``tiled=True`` 时返回 ``TiledMask`` 而不是 ndarray —— 超大图用，
    只存"被碰过的块"，避免整图驻留。
    """
    o = opts or CutoutOptions()
    o.validate()
    h, w = _shape_of(arr)
    if h < 3 or w < 3:
        alpha = np.full((h, w), 255, np.uint8)
        return alpha, (0, 0, 0), 0

    bg = bg_color if bg_color is not None else estimate_background(arr)

    if tiled:
        return _build_alpha_tiled(arr, o, bg, h, w)

    rgb = _to_rgb(arr)
    # 各通道最大差 <= 容差 → "像背景"
    diff = np.abs(rgb.astype(np.int16) - np.asarray(bg, np.int16))
    mask = diff.max(axis=2) <= int(o.tolerance)

    if o.edge_only:
        # 只去掉与图像边缘连通的背景。优先用 numpy 腐蚀（快），
        # 段数爆炸时（随机噪点）并查集会退化到几秒，腐蚀法只要几十轮。
        remove = _flood_from_border(mask)
        alpha = np.full((h, w), 255, np.uint8)
        alpha[remove] = 0
        count = int(np.count_nonzero(remove))
    else:
        labels, count = _label_components(mask)
        remove = labels > 0
        alpha = np.full((h, w), 255, np.uint8)
        alpha[remove] = 0

    return alpha, bg, count


def _build_alpha_tiled(arr, opts: CutoutOptions, bg, h: int, w: int):
    """超大图：按行流式算 alpha，写进 TiledMask。

    内存对比（10000² RGB）：
        一次性：_to_rgb 复制 + diff 用 int16 → 中间数组约 900MB
        流式  ：每次只处理 512 行 → 峰值约 50MB

    代价：边缘连通判定要在"行带"之间传递状态。这里用**两遍扫描**：
    第一遍算出每行的"背景段"；第二遍用并查集在行之间合并段，
    只保留与边界连通的段。
    """
    from .tiled_mask import TiledMask

    # ---- 第一遍：逐行算"像背景"的段 ----
    row_runs: list[list[tuple[int, int]]] = []
    band = 512
    bgv = np.asarray(bg, np.int16)
    tol = int(opts.tolerance)
    for y0 in range(0, h, band):
        y1 = min(h, y0 + band)
        rgb = _row_view(arr, y0, y1)
        diff = np.abs(rgb.astype(np.int16) - bgv)
        m = diff.max(axis=2) <= tol
        for i in range(m.shape[0]):
            row = m[i]
            if not row.any():
                row_runs.append([])
                continue
            d = np.diff(np.concatenate(([0], row.astype(np.uint8), [0])))
            e = np.flatnonzero(d)
            row_runs.append([(int(e[k]), int(e[k + 1])) for k in range(0, len(e), 2)])

    # ---- 第二遍：跨行合并段，标记与边界连通的 ----
    parent = [0]

    def find(x: int) -> int:
        r = x
        while parent[r] != r:
            r = parent[r]
        while parent[x] != r:
            parent[x], x = r, parent[x]
        return r

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    labels: list[list[tuple[int, int, int]]] = []
    nxt = 1
    prev: list[tuple[int, int, int]] = []
    for runs in row_runs:
        cur: list[tuple[int, int, int]] = []
        for s, e in runs:
            lab = 0
            for ps, pe, pl in prev:
                if s < pe and ps < e:
                    if lab == 0:
                        lab = pl
                    else:
                        union(lab, pl)
            if lab == 0:
                lab = nxt
                parent.append(lab)
                nxt += 1
            cur.append((s, e, lab))
        labels.append(cur)
        prev = cur

    # 与边界连通的根
    roots = set()
    if labels:
        for s, e, lab in labels[0]:
            roots.add(find(lab))
        for s, e, lab in labels[-1]:
            roots.add(find(lab))
        for yi, cur in enumerate(labels):
            if yi in (0, len(labels) - 1):
                continue
            if cur:
                roots.add(find(cur[0][2]))
            if cur:
                roots.add(find(cur[-1][2]))

    # ---- 写进 TiledMask ----
    out = TiledMask(h, w, fill=255)
    count = 0
    if opts.edge_only:
        for yi, cur in enumerate(labels):
            for s, e, lab in cur:
                if find(lab) in roots:
                    out.fill_rect(yi, yi + 1, s, e, 0)
                    count += e - s
    else:
        # 激进模式：所有段都去掉
        for yi, cur in enumerate(labels):
            for s, e, lab in cur:
                out.fill_rect(yi, yi + 1, s, e, 0)
                count += e - s

    return out, bg, count


def remove_background(
    arr: np.ndarray,
    opts: CutoutOptions | None = None,
    bg_color: tuple[int, int, int] | None = None,
) -> CutoutResult:
    """主入口：返回带 alpha 的 RGBA 数组。"""
    o = opts or CutoutOptions()
    o.validate()
    rgb = _to_rgb(arr)
    alpha, bg, count = build_alpha(rgb, o, bg_color)

    if int(o.feather) > 0:
        try:
            from PIL import Image, ImageFilter
            im = Image.fromarray(alpha, mode="L")
            im = im.filter(ImageFilter.GaussianBlur(float(o.feather)))
            alpha = np.asarray(im, dtype=np.uint8)
        except Exception:
            # 羽化失败不该让整个抠图失败，退回硬边
            pass

    rgba = np.empty((rgb.shape[0], rgb.shape[1], 4), np.uint8)
    rgba[:, :, :3] = rgb
    rgba[:, :, 3] = alpha
    ratio = float(np.count_nonzero(alpha == 0)) / max(1, alpha.size)
    return CutoutResult(rgba=rgba, bg_color=bg, removed_ratio=ratio, components=count)


def crop_to_content(rgba: np.ndarray, margin: int = 0) -> np.ndarray:
    """按 alpha 裁掉全透明的边（可选留 margin 像素白边）。"""
    a = np.asarray(rgba)
    if a.ndim != 3 or a.shape[2] < 4:
        return a
    alpha = a[:, :, 3]
    ys = np.flatnonzero(alpha.any(axis=1))
    xs = np.flatnonzero(alpha.any(axis=0))
    if ys.size == 0 or xs.size == 0:
        return a
    y0, y1 = int(ys[0]), int(ys[-1]) + 1
    x0, x1 = int(xs[0]), int(xs[-1]) + 1
    if margin > 0:
        y0 = max(0, y0 - margin)
        x0 = max(0, x0 - margin)
        y1 = min(a.shape[0], y1 + margin)
        x1 = min(a.shape[1], x1 + margin)
    return np.ascontiguousarray(a[y0:y1, x0:x1])


def preview_size(max_side: int = 640) -> int:
    """预览用目标宽度。"""
    return int(max_side)
