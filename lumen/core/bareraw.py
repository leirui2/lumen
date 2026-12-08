from __future__ import annotations

"""裸 .raw / 无头二进制：没有自描述头，必须靠同名 sidecar 描述。

sidecar 查找顺序（首个命中即用）：
  frame0001.raw.json  →  frame.json  →  frame0001.json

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
"""

import json
from pathlib import Path

import numpy as np

from .convert import downsample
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


def sidecar_candidates(path: Path) -> list[Path]:
    return [path.with_suffix(path.suffix + ".json"), path.with_suffix(".json")]


def find_sidecar(path: Path) -> Path | None:
    for c in sidecar_candidates(path):
        if c.is_file():
            return c
    return None


class BareRawSource(ImageSource):
    def __init__(self, path: str | Path) -> None:
        super().__init__(path)
        sc = find_sidecar(self.path)
        if sc is None:
            raise DecoderUnavailable(
                "这是无头二进制 RAW，没有自描述头，需要同名 sidecar 描述文件。\n\n"
                f"在同一目录新建：{self.path.stem}{self.path.suffix}.json\n"
                "内容（把 width/height 改成实际值）：\n\n"
                + json.dumps({**SIDECAR_TEMPLATE, "width": 2048, "height": 1536}, indent=2, ensure_ascii=False)
            )
        try:
            cfg = json.loads(sc.read_text(encoding="utf-8"))
        except Exception as exc:
            raise DecoderUnavailable(f"sidecar 解析失败：{sc}\n{exc}") from exc

        w = int(cfg.get("width") or 0)
        h = int(cfg.get("height") or 0)
        if w <= 0 or h <= 0:
            raise DecoderUnavailable(f"sidecar 缺少有效的 width/height：{sc}")

        self._cfg = cfg
        self._sc = sc
        bits = int(cfg.get("bit_depth") or 16)
        self._channels = int(cfg.get("channels") or 1)
        self._order = "<" if str(cfg.get("byte_order", "little")).lower().startswith("l") else ">"
        self._header = int(cfg.get("header_bytes") or 0)
        self._stride = cfg.get("stride_bytes")
        self._bits = bits

        extra = {
            "描述文件": str(sc),
            "位深": f"{bits} bit",
            "通道": str(self._channels),
            "字节序": "little" if self._order == "<" else "big",
            "头部跳过": f"{self._header} B",
            "Bayer 排列": str(cfg.get("pattern") or "(无)"),
            "数据布局": str(cfg.get("layout") or "interleaved"),
        }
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
                f"文件比 sidecar 描述的小：需要 {need} 字节，实际 {size} 字节。\n"
                f"检查 width/height/bit_depth/channels 是否正确。"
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
