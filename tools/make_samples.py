"""生成自测样本（不依赖任何现成素材）。

用法：
    python tools/make_samples.py [输出目录=./samples]
"""

from __future__ import annotations

import json
import math
import struct
import sys
from pathlib import Path

import numpy as np


# ---------------------------------------------------------------- 位图 ----
def make_photo(w: int, h: int) -> np.ndarray:
    """合成一张有细节的假照片：渐变天空 + 棋盘 + 圆环 + 噪声。"""
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    r = xx / w
    g = yy / h
    img = np.empty((h, w, 3), np.float32)
    img[..., 0] = 40 + 180 * r
    img[..., 1] = 60 + 120 * (1 - g)
    img[..., 2] = 90 + 100 * np.sin(xx / w * math.pi * 2) * 0.5 + 60

    # 棋盘
    cell = max(8, w // 24)
    board = ((xx // cell).astype(int) + (yy // cell).astype(int)) % 2
    img += (board[..., None] * 18 - 9)

    # 圆环
    cx, cy = w * 0.62, h * 0.45
    d = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2) / (min(w, h) * 0.30)
    ring = (np.abs(d - 1.0) < 0.04).astype(np.float32) * 120
    img += ring[..., None]

    rng = np.random.default_rng(7)
    img += rng.normal(0, 4, img.shape).astype(np.float32)
    return np.clip(img, 0, 255).astype(np.uint8)


def make_big_photo(w: int = 6000, h: int = 4500) -> np.ndarray:
    """27Mpx 的整图（用于内存回归护栏）。

    分带生成：整幅一次性算 float32 中间量会吃掉 300MB+，CI 小内存机
    会看到"生成脚本自己 OOM"。这里每带 256 行，峰值只有几十 MB。
    """
    out = np.empty((h, w, 3), np.uint8)
    band = 256
    for y0 in range(0, h, band):
        y1 = min(h, y0 + band)
        yy = np.arange(y0, y1, dtype=np.float32)[:, None]
        xx = np.arange(w, dtype=np.float32)[None, :]
        r = 30 + 190 * (xx / w)
        g = 50 + 150 * (yy / h)
        b = 120 + 100 * np.sin(xx / 180.0) * np.cos(yy / 140.0)
        stripe = (((xx // 37).astype(np.int32)
                   + (yy // 41).astype(np.int32)) % 2) * 22.0
        v = np.stack([r + stripe, g + stripe, b + 0.7 * stripe], axis=-1)
        out[y0:y1] = np.clip(v, 0, 255).astype(np.uint8)
    return out


def make_alpha(w: int, h: int) -> np.ndarray:
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    d = np.sqrt((xx - w / 2) ** 2 + (yy - h / 2) ** 2) / (min(w, h) / 2)
    rgba = np.zeros((h, w, 4), np.uint8)
    rgba[..., 0] = (200 * (xx / w)).astype(np.uint8)
    rgba[..., 1] = (200 * (yy / h)).astype(np.uint8)
    rgba[..., 2] = 240
    rgba[..., 3] = np.clip((1 - d) * 255, 0, 255).astype(np.uint8)
    return rgba


def make_16bit(w: int, h: int) -> np.ndarray:
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    v = 800 + 600 * np.sin(xx / 37.0) * np.cos(yy / 53.0) + 1200 * (xx / w)
    return np.clip(v, 0, 4095).astype(np.uint16)


# ---------------------------------------------------------------- DICOM ---
def make_dicom(path: Path, frames: int = 1, rows: int = 512, cols: int = 512,
               bits: int = 12, compressed: str | None = None) -> None:
    from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
    from pydicom.uid import ExplicitVRLittleEndian, generate_uid

    yy, xx = np.mgrid[0:rows, 0:cols].astype(np.float32)
    vol = np.empty((frames, rows, cols), np.uint16)
    for f in range(frames):
        cx = cols / 2 + math.cos(f / max(1, frames) * math.tau) * cols * 0.18
        cy = rows / 2 + math.sin(f / max(1, frames) * math.tau) * rows * 0.18
        body = 1000 - 600 * np.exp(-(((xx - cx) ** 2 + (yy - cy) ** 2) / (2 * (cols * 0.22) ** 2)))
        body += 300 * (np.abs(xx - cols * 0.5) < cols * 0.06)   # 模拟脊椎
        vol[f] = np.clip(body * (1 + f * 0.01), 0, (1 << bits) - 1).astype(np.uint16)

    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"      # CT Image Storage
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    meta.ImplementationClassUID = generate_uid()

    ds = FileDataset(str(path), {}, file_meta=meta, preamble=b"\0" * 128)
    ds.SOPClassUID = meta.MediaStorageSOPClassUID
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    ds.SpecificCharacterSet = "ISO_IR 192"   # UTF-8，否则中文机构名编码失败
    ds.PatientName = "ZHANG^SAN"
    ds.PatientID = "PID-000123"
    ds.PatientBirthDate = "19750312"
    ds.PatientSex = "M"
    ds.StudyDate = "20261118"
    ds.StudyTime = "101530"
    ds.StudyDescription = "Lumen 自测序列"
    ds.SeriesDescription = "Synthetic CT"
    ds.Modality = "CT"
    ds.Manufacturer = "Lumen Lab"
    ds.InstitutionName = "Lumen 测试"
    ds.AccessionNumber = "ACC-2026-1118"
    ds.StudyInstanceUID = generate_uid()
    ds.SeriesInstanceUID = generate_uid()
    ds.StudyID = "1"
    ds.SeriesNumber = 1
    ds.InstanceNumber = 1
    ds.SliceThickness = "1.25"
    ds.Rows = rows
    ds.Columns = cols
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.BitsAllocated = 16
    ds.BitsStored = bits
    ds.HighBit = bits - 1
    ds.PixelRepresentation = 0
    ds.RescaleSlope = 1.0
    ds.RescaleIntercept = -1024.0
    ds.PixelSpacing = [0.5, 0.5]      # 0.5 mm/px：测量换算物理单位（P1-1）
    ds.WindowCenter = 40
    ds.WindowWidth = 400
    ds.NumberOfFrames = frames
    ds.PixelData = vol.tobytes()
    if compressed:
        # 压缩样本（J2K）必须先把 file_meta 设成未压缩语法再调 compress()
        ds.compress(compressed)
    ds.save_as(str(path), enforce_file_format=True)


# ---------------------------------------------------------------- RAW -----
def make_bare_raw(dirpath: Path, w: int = 1024, h: int = 768) -> None:
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    base = 2000 + 900 * np.sin(xx / 40.0) + 700 * np.cos(yy / 60.0)
    cfa = np.zeros((h, w, 3), np.float32)
    # RGGB
    cfa[0::2, 0::2, 0] = base[0::2, 0::2]            # R
    cfa[1::2, 1::2, 2] = base[1::2, 1::2] * 0.9      # B
    g = ((base[0::2, 1::2] + base[1::2, 0::2]) / 2) * 0.95
    cfa[0::2, 1::2, 1] = g
    cfa[1::2, 0::2, 1] = g
    raw = np.clip(cfa.sum(axis=2), 0, 4095).astype(np.uint16)
    p = dirpath / "cfaraw_1024x768_12bit.raw"
    p.write_bytes(raw.tobytes())
    sidecar = {
        "width": w, "height": h, "bit_depth": 12, "channels": 1,
        "byte_order": "little", "header_bytes": 0, "pattern": "RGGB",
    }
    (dirpath / (p.name + ".json")).write_text(
        json.dumps(sidecar, indent=2, ensure_ascii=False), encoding="utf-8"
    )


# ---------------------------------------------------------------- main ----
def main(argv: list[str]) -> int:
    root = Path(argv[1] if len(argv) > 1 else "samples").resolve()
    dirs = {n: root / n for n in ("bitmap", "dcm", "raw")}
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)

    from PIL import Image

    print(f"[1/5] 位图 → {dirs['bitmap']}")
    photo = make_photo(3000, 2000)
    Image.fromarray(photo).save(dirs["bitmap"] / "photo_3000x2000.jpg", quality=88)
    Image.fromarray(photo[::2, ::2]).save(dirs["bitmap"] / "photo_1500x1000.png")
    Image.fromarray(make_alpha(800, 600), "RGBA").save(dirs["bitmap"] / "alpha_800x600.png")
    Image.fromarray(make_16bit(1200, 900)).save(dirs["bitmap"] / "gradient16_1200x900.tif")
    small = photo[::6, ::6][:333, :500]          # 裁成整尺寸，方便断言
    Image.fromarray(small).save(dirs["bitmap"] / "small_500x333.webp", quality=80)
    Image.fromarray(small).save(dirs["bitmap"] / "small_500x333.bmp")
    Image.fromarray(photo[::8, ::8][:250, :375]).save(dirs["bitmap"] / "anim_375x250.gif")
    # 27Mpx 大图：内存护栏（P0-4）拿它当基准
    Image.fromarray(make_big_photo(6000, 4500)).save(
        dirs["bitmap"] / "photo_6000x4500.jpg", quality=85)

    print(f"[2/5] DICOM 单帧 → {dirs['dcm']}")
    make_dicom(dirs["dcm"] / "ct_single_512.dcm", frames=1)
    print(f"[3/5] DICOM 多帧 → {dirs['dcm']}")
    make_dicom(dirs["dcm"] / "ct_series_60.dcm", frames=60)

    # 压缩语法样本（JPEG2000 Lossless）：需要 pylibjpeg + pylibjpeg-openjpeg。
    # 没装时跳过并提示，不让样本生成失败（其余样本不依赖它）。
    try:
        from pydicom.uid import JPEG2000Lossless
        make_dicom(dirs["dcm"] / "ct_j2k_single_512.dcm", frames=1,
                   compressed=JPEG2000Lossless)
        make_dicom(dirs["dcm"] / "ct_j2k_series_8.dcm", frames=8, rows=256,
                   cols=256, compressed=JPEG2000Lossless)
    except Exception as exc:
        print(f"  跳过压缩 DICOM 样本（需要 pylibjpeg-openjpeg）：{type(exc).__name__}: {exc}")

    print(f"[4/5] 裸 RAW + sidecar → {dirs['raw']}")
    make_bare_raw(dirs["raw"])

    print("[5/5] 坏文件（验证错误兜底）")
    (root / "bitmap" / "broken.jpg").write_bytes(b"\xff\xd8\xff\xe0not-a-real-jpeg" + b"\0" * 64)
    (root / "dcm" / "broken.dcm").write_bytes(b"\0" * 200)

    total = sum(1 for p in root.rglob("*") if p.is_file())
    print(f"完成：{root}（{total} 个文件）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
