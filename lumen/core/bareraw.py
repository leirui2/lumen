from __future__ import annotations

"""裸 .raw / 无头二进制 / 带自描述头的 RAW（IRAW）。

参数来源优先级（首个命中即用，能确定就直接打开、不弹框）：
  1. 调用方显式传入 override（UI 对话框确认 / 菜单修改 / 测试）
  2. 同名 sidecar：frame0001.raw.json  →  frame.json  →  frame0001.json
  3. 自描述文件头 sniff_iraw()：magic「IRAW」+ 宽高/位深/通道/偏移（须与文件大小吻合）
  4. 自动推断（infer_geometry）：文件名前缀 PE/PP/PF，或已知规格字节数表；
     只有「推算字节数 == 文件实际大小」才算命中，绝不凭字节数硬拆宽高
  5. 全都没有 → 抛 RawGeometryRequired，由 UI 弹框向用户询问（仿 ImageJ）
（TIFF/DNG 容器魔数的嗅探在 registry.sniff_tiff_kind，会直接走对应的位图 / 相机 RAW 解码器。）

sidecar 格式（全部字段除 width/height 外可省）：
{
  "width": 4096,
  "height": 3000,
  "bit_depth": 12,          // 8 / 10 / 12 / 14 / 16 / 32
  "channels": 1,            // 1=Gray, 3=RGB
  "byte_order": "little",   // little | big
  "header_bytes": 0,        // 文件头需要跳过的字节数
  "stride_bytes": null,     // 每行字节数；null 表示紧排
  "pattern": "RGGB",        // Bayer 排列，M1 不做 demosaic，仅标注
  "layout": "planar"        // planar | interleaved（channels>1 时）
}

显示：高位深灰度不能走 auto_normalize 的全图 min/max —— 厂家 RAW 的四角遮罩
是 0（~3%），会把下界拉到 0，有效区只占 8bit 的二十来个灰阶（发白、缺陷被抹平）。
robust_display() 剔除 0 与占位码后只在有效像元内取 P0.5~P99.5 做映射窗。
"""

import json
import struct
from pathlib import Path

import numpy as np

from .convert import auto_normalize, downsample
from .errors import DecoderUnavailable
from .source import ImageMeta, ImageSource

SIDECAR_TEMPLATE = {
    "width": 0,
    "height": 0,
    "bit_depth": 16,
    "channels": 1,
    "byte_order": "little",
    "header_bytes": 0,
    "stride_bytes": None,
    "pattern": "",
    "layout": "interleaved",
}

# 已知工业面板规格（16bit 单通道小端无头）：文件名前缀 → (宽, 高)
PREFIX_SPECS = {
    "PE": (1000, 1500),
    "PP": (1200, 1650),
    "PF": (1300, 1800),
}
# 字节数 → (宽, 高)：无前缀 / 前缀被截断的文件（如 3.raw、-7.raw）兜底
BYTE_SPECS = {
    3_000_000: (1000, 1500),
    3_960_000: (1200, 1650),
    4_680_000: (1300, 1800),
}
PLACEHOLDER_VALUE = 20000   # 占位/饱和码：在有效像元外，不参与稳健窗


def _defaults(width: int, height: int) -> dict:
    return {**SIDECAR_TEMPLATE, "width": int(width), "height": int(height)}


def infer_geometry(path: Path) -> tuple[dict | None, str]:
    """按已知规格自动推断。返回 (cfg, 来源说明)；不能唯一定位返回 (None, "")。

    只在「推算字节数 == 文件实际大小」时命中 —— 字节数反推并不唯一，
    不在已知规格表里的一律交给人填，猜错宽高会显示成斜纹/撕裂。
    """
    try:
        size = path.stat().st_size
    except OSError:
        return None, ""
    pre = path.stem[:2].upper()
    if len(pre) == 2 and pre in PREFIX_SPECS:
        w, h = PREFIX_SPECS[pre]
        if w * h * 2 == size:
            return _defaults(w, h), f"文件名前缀 {pre}"
    if size in BYTE_SPECS:
        w, h = BYTE_SPECS[size]
        return _defaults(w, h), f"文件大小（{size:,} B = {w}×{h}×2）"
    return None, ""


def suggest_geometry(path: Path) -> dict | None:
    """给对话框预填：即使字节数不吻合，也按前缀 / 大小给出候选。"""
    try:
        size = path.stat().st_size
    except OSError:
        return None
    pre = path.stem[:2].upper()
    if len(pre) == 2 and pre in PREFIX_SPECS:
        return _defaults(*PREFIX_SPECS[pre])
    if size in BYTE_SPECS:
        return _defaults(*BYTE_SPECS[size])
    return None


def item_size(bit_depth: int) -> int:
    """位深 → 每像素每通道字节数（与 read() 的 dtype 选择一致）。"""
    b = int(bit_depth or 16)
    return 1 if b <= 8 else (2 if b <= 16 else 4)


IRAW_MAGIC = b"IRAW"
IRAW_HEADER_MIN = 32        # magic(4) + 7 × uint32(28)


def sniff_iraw(path: str | Path) -> tuple[dict | None, str]:
    """识别 IRAW 自描述头（有头工业 RAW，无需手动填宽高 / 偏移）。

    布局（小端 uint32）：
      0x00  magic "IRAW"
      0x04  version = 1
      0x08  header_bytes（像素数据偏移，>= 32）
      0x0C  width
      0x10  height
      0x14  bit_depth（8/10/12/14/16/32）
      0x18  channels（1/3/4）
      0x1C  byte_order（0=小端，1=大端）
    只在「字段合法 + header_bytes + 宽×高×通道×字节 == 文件大小」时命中；
    不吻合视作普通无头文件，继续走 sidecar / 推断 / 弹框。
    """
    p = Path(path)
    try:
        with open(p, "rb") as f:
            head = f.read(IRAW_HEADER_MIN)
        size = p.stat().st_size
    except OSError:
        return None, ""
    if len(head) < IRAW_HEADER_MIN or head[:4] != IRAW_MAGIC:
        return None, ""
    try:
        ver, header_bytes, width, height, bits, channels, bo = struct.unpack_from(
            "<7I", head, 4)
    except struct.error:
        return None, ""
    if ver != 1 or header_bytes < IRAW_HEADER_MIN or width <= 0 or height <= 0:
        return None, ""
    if bits not in (8, 10, 12, 14, 16, 32) or channels not in (1, 3, 4):
        return None, ""
    if header_bytes + width * height * channels * item_size(bits) != size:
        return None, ""
    cfg = _defaults(width, height)
    cfg.update({
        "bit_depth": bits,
        "channels": channels,
        "byte_order": "little" if bo == 0 else "big",
        "header_bytes": header_bytes,
    })
    return cfg, f"文件头 {IRAW_MAGIC.decode()} v{ver}"


def validate_geometry(cfg: dict, file_size: int) -> tuple[bool, str]:
    """校验「偏移 + 宽×高×通道×字节 == 文件大小」。

    必须完全吻合：对话框就是用来防止用户填错宽高的，而填错时
    「文件尾多出/不足」恰恰是最常见的错误形态（显示成斜纹或被切掉）。
    返回 (是否可打开, 提示文字)。
    """
    try:
        w = int(cfg.get("width") or 0)
        h = int(cfg.get("height") or 0)
        ch = int(cfg.get("channels") or 1)
        bits = int(cfg.get("bit_depth") or 16)
        header = int(cfg.get("header_bytes") or 0)
    except (TypeError, ValueError):
        return False, "参数不是有效数字"
    if w <= 0 or h <= 0:
        return False, "宽和高必须大于 0"
    if ch not in (1, 3, 4):
        return False, "通道数只支持 1 / 3 / 4"
    if header < 0:
        return False, "文件头偏移不能为负"
    need = header + w * h * ch * item_size(bits)
    desc = f"{w}×{h}×{ch}ch×{bits}bit + {header} B = {need:,} B"
    if need == file_size:
        return True, f"尺寸吻合：{desc}"
    if need < file_size:
        return False, (f"尺寸不吻合：按此参数需要 {need:,} B，文件有 {file_size:,} B"
                       f"（多出 {file_size - need:,} B，参数可能不正确）")
    return False, (f"数据不足：需要 {need:,} B，文件只有 {file_size:,} B"
                   f"（差 {need - file_size:,} B）")


def write_sidecar(path: str | Path, cfg: dict) -> Path:
    """把参数写成与 RAW 同名的 sidecar（<名>.raw.json），下次自动识别。"""
    p = Path(path)
    out = dict(SIDECAR_TEMPLATE)
    for k in SIDECAR_TEMPLATE:
        if k in cfg:
            out[k] = cfg[k]
    target = p.with_suffix(p.suffix + ".json")
    target.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n",
                      encoding="utf-8")
    # 元数据/缩略图缓存键只看 RAW 自身的 mtime+size，sidecar 变了不会失效 ——
    # 这里主动清掉该路径的缓存，防止旧尺寸继续被缩略图缓存命中。
    try:
        from . import cache
        cache.drop_file(p)
    except Exception:
        pass
    return target


def robust_display(arr: np.ndarray, low: float = 0.5,
                   high: float = 99.5) -> np.ndarray:
    """高位深灰度（无头工业 RAW）→ 可显示 uint8。

    剔除 0（四角遮罩 / 无效区）与占位码 20000，只在有效像元内取
    P0.5~P99.5 作为映射窗；有效区外压黑。8bit 与彩色数组保持原逻辑。
    """
    a = np.asarray(arr)
    if a.dtype == np.uint8:
        return a
    if a.ndim != 2:
        return auto_normalize(a)
    valid = (a != 0) & (a < PLACEHOLDER_VALUE)
    if int(valid.sum()) < 64:
        return auto_normalize(a)
    v = a[valid]
    if v.size > 2_000_000:      # 大图抽样取分位，避免多复制一份
        v = v[:: max(1, v.size // 2_000_000)]
    lo, hi = np.percentile(v, [low, high])
    lo, hi = float(lo), float(hi)
    if hi <= lo:
        hi = lo + 1.0
    out = (a.astype(np.float32) - lo) * (255.0 / (hi - lo))
    np.clip(out, 0, 255, out=out)
    u8 = out.astype(np.uint8)
    u8[~valid] = 0
    return u8


class RawGeometryRequired(DecoderUnavailable):
    """裸 RAW 缺 sidecar、也无法自动推断：UI 应弹「RAW 参数」对话框询问。"""

    def __init__(self, path: Path, suggested: dict | None = None) -> None:
        self.suggested = dict(suggested) if suggested else None
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        super().__init__(
            f"{path.name} 是无头二进制 RAW（{size:,} B），没有文件头，也没有同名"
            "描述文件，无法自动确定宽×高。\n请像 ImageJ 一样填写宽/高/位深/字节序，"
            "或为它生成同名 .raw.json 描述文件。")


def sidecar_candidates(path: Path) -> list[Path]:
    return [path.with_suffix(path.suffix + ".json"), path.with_suffix(".json")]


def find_sidecar(path: Path) -> Path | None:
    for c in sidecar_candidates(path):
        if c.is_file():
            return c
    return None


def load_sidecar(path: Path) -> tuple[dict | None, Path | None]:
    """读同名 sidecar（JSON）。返回 (cfg, sidecar 路径)。

    缺失 / 解析失败 / width,height 无效 → (None, 路径|None)。
    与 BareRawSource 不同：这里不抛异常 —— 对话框用它取「之前的配置」，
    描述文件坏了就退回自动推断，让用户还能改了再保存覆盖。
    """
    sc = find_sidecar(path)
    if sc is None:
        return None, None
    try:
        raw = json.loads(sc.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None, sc
        w = int(raw.get("width") or 0)
        h = int(raw.get("height") or 0)
    except Exception:
        return None, sc
    if w <= 0 or h <= 0:
        return None, sc
    cfg = dict(SIDECAR_TEMPLATE)
    cfg.update(raw)
    return cfg, sc


def propose_geometry(path: str | Path,
                     suggested: dict | None = None) -> tuple[dict, str]:
    """对话框预填值：描述文件 > 自动推断 > 传入候选 > 通用默认。

    返回 (cfg, 来源说明)。来源说明直接展示给用户，让他知道这组数字
    是「之前保存过的」还是「这次按规则推出来的」。
    """
    p = Path(path)
    cfg, sc = load_sidecar(p)
    if cfg is not None:
        return cfg, f"描述文件 {sc.name}"
    bad = f"描述文件 {sc.name} 无效已忽略；" if sc is not None else ""

    hcfg, hnote = sniff_iraw(p)
    if hcfg is not None:
        return hcfg, f"{bad}{hnote}"

    cfg, note = infer_geometry(p)
    if cfg is not None:
        return cfg, f"{bad}自动推断（{note}）"

    if suggested:
        merged = dict(SIDECAR_TEMPLATE)
        merged.update(suggested)
        return merged, f"{bad}候选值（未与文件大小核对，请检查）"

    fallback = {**SIDECAR_TEMPLATE, "width": 1000, "height": 1500}
    return fallback, f"{bad}未识别到已知规格，请按厂家参数填写"


class BareRawSource(ImageSource):
    def __init__(self, path: str | Path,
                 override: dict | None = None) -> None:
        super().__init__(path)
        self._override = dict(override) if override else None
        self._sc: Path | None = None

        sc = find_sidecar(self.path)
        cfg: dict | None = None
        source_note = ""
        # 优先级：本次显式 override > sidecar（上次保存的配置）> 自描述文件头 >
        # 已知规格推断 > 抛 RawGeometryRequired 让 UI 弹框。
        if self._override is not None:
            cfg = dict(self._override)
            source_note = "打开时手动指定"
            self._sc = sc
        else:
            if sc is not None:
                try:
                    sc_cfg = json.loads(sc.read_text(encoding="utf-8"))
                except Exception as exc:
                    raise DecoderUnavailable(f"sidecar 解析失败：{sc}\n{exc}") from exc
                if not isinstance(sc_cfg, dict):
                    raise DecoderUnavailable(f"sidecar 不是 JSON 对象：{sc}")
                if (int(sc_cfg.get("width") or 0) > 0
                        and int(sc_cfg.get("height") or 0) > 0):
                    cfg = sc_cfg
                    source_note = f"sidecar：{sc.name}"
                    self._sc = sc
            if cfg is None:
                hcfg, hnote = sniff_iraw(self.path)
                if hcfg is not None:
                    cfg = hcfg
                    source_note = hnote
            if cfg is None:
                cfg, note = infer_geometry(self.path)
                if cfg is not None:
                    source_note = "按" + note + "推断"

        if cfg is None:
            raise RawGeometryRequired(self.path, suggest_geometry(self.path))

        w = int(cfg.get("width") or 0)
        h = int(cfg.get("height") or 0)
        if w <= 0 or h <= 0:
            raise RawGeometryRequired(self.path, suggest_geometry(self.path))

        merged = dict(SIDECAR_TEMPLATE)
        merged.update(cfg)
        cfg = merged

        self._cfg = cfg
        bits = int(cfg.get("bit_depth") or 16)
        self._channels = int(cfg.get("channels") or 1)
        self._order = "<" if str(cfg.get("byte_order", "little")).lower().startswith("l") else ">"
        self._header = int(cfg.get("header_bytes") or 0)
        self._stride = cfg.get("stride_bytes")
        self._bits = bits

        extra = {
            "尺寸来源": source_note,
            "位深": f"{bits} bit",
            "通道": str(self._channels),
            "字节序": "little" if self._order == "<" else "big",
            "头部跳过": f"{self._header} B",
            "Bayer 排列": str(cfg.get("pattern") or "(无)"),
            "数据布局": str(cfg.get("layout") or "interleaved"),
        }
        if self._sc is not None:
            extra["描述文件"] = str(self._sc)
        dt = "uint16" if bits <= 16 else "float32"
        self.meta = ImageMeta(
            path=self.path,
            format="RAW(无头)",
            width=w,
            height=h,
            frames=1,
            bit_depth=bits,
            channels=self._channels,
            dtype=dt,
            size_bytes=self.path.stat().st_size,
            extra=extra,
        )

    def config(self) -> dict:
        """当前生效的参数（供对话框「RAW 参数…」预填 / 再次修改）。"""
        return dict(self._cfg)

    def read(self, index: int = 0, target_w: int | None = None) -> np.ndarray:
        w, h, ch = self.meta.width, self.meta.height, self._channels
        bits = self._bits
        if bits <= 8:
            dt = np.dtype("u1")
        elif bits <= 16:
            dt = np.dtype(self._order + "u2")
        else:
            dt = np.dtype(self._order + "f4")

        count = w * h * ch
        need = self._header + count * dt.itemsize
        size = self.path.stat().st_size
        if size < need:
            raise DecoderUnavailable(
                f"文件比描述参数的小：需要 {need} 字节，实际 {size} 字节。\n"
                f"检查 width/height/bit_depth/channels/header_bytes 是否正确。"
            )

        arr = np.fromfile(str(self.path), dtype=dt, count=count, offset=self._header)
        arr = arr.reshape((h, w) if ch == 1 else (h, w, ch))
        arr = arr.astype(dt.newbyteorder("="), copy=False)

        # 12/14bit 数据通常放在 16bit 容器里
        if bits <= 16 and bits > 8 and arr.dtype == np.uint16:
            shift = 16 - bits
            if shift > 0:
                mx = int(arr.max()) if arr.size else 0
                if mx and mx < (1 << bits):  # 值域未左对齐，按有效位归一
                    arr = (arr.astype(np.uint16) << np.uint16(shift))

        if target_w:
            arr = downsample(arr, target_w)
        return arr

    def render(self, index: int = 0, target_w: int | None = None,
               **opts) -> np.ndarray:
        """裸 RAW 走稳健窗：剔除 0 黑边与占位码后按有效区分位拉伸。"""
        arr = self.read(index, target_w)
        out = robust_display(arr)
        colormap = opts.get("colormap")
        if colormap and colormap != "gray" and out.ndim == 2:
            from .colormap import apply_colormap
            out = apply_colormap(out, colormap)
        return out
