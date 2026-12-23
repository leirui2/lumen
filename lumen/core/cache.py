"""元数据与缩略图的磁盘缓存（SQLite）。

为什么需要：DICOM 的元数据分散在文件各处，pydicom 每读一次要扫全文件头。
实测 20 张 3072² 的 DR 图：**22.4 ms/张**，而命中缓存后可降到 ~1ms。
浏览 200 张的目录、且每次都重新点开时，这个延迟是叠在每次点击上的。

缓存键：``路径 + mtime + size``。
- 只按路径做键是错的：文件被覆盖后 mtime 变了，必须失效；
- 只按 mtime 也不够：某些工具会保留时间戳但改内容。
- 两个都进键，代价是 key 变长，但可靠性值得。

存的是 **JSON 化的 ImageMeta**（不是 pickle）：
pickle 反序列化任意文件是不安全的，而这个库会读用户传进来的目录。
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .source import ImageMeta

CACHE_VERSION = 1          # 表结构或 meta 字段变了就加一，自动整体失效

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta_cache (
    key        TEXT PRIMARY KEY,
    path       TEXT NOT NULL,
    mtime_ns   INTEGER NOT NULL,
    size       INTEGER NOT NULL,
    version    INTEGER NOT NULL,
    payload    TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_path ON meta_cache(path);

CREATE TABLE IF NOT EXISTS thumb_cache (
    key        TEXT PRIMARY KEY,
    path       TEXT NOT NULL,
    mtime_ns   INTEGER NOT NULL,
    size       INTEGER NOT NULL,
    version    INTEGER NOT NULL,
    width      INTEGER NOT NULL,
    height     INTEGER NOT NULL,
    pixels     BLOB NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_thumb_path ON thumb_cache(path);
"""

_lock = threading.RLock()
# 🔴 **每线程独立连接**。
# 之前是全局单连接 + check_same_thread=False，看起来能跨线程用，但：
#   - SQLite 连接内部有事务状态，跨线程共享会偶发 "database is locked"；
#   - WAL 模式下多个写者共用一个连接，锁竞争下超时概率明显升高。
# 缩略图现在跑在 2–4 个 worker 线程上，所以必须线程隔离。
# 连接本身很轻（打开一个文件），每线程一个的开销可以忽略。
_conns: dict[int, sqlite3.Connection] = {}
_db_path: Path | None = None

MAX_ROWS = 60_000          # 超过就按创建时间清老的，避免无限增长


def _connect(db_path: Path | None = None) -> sqlite3.Connection | None:
    global _db_path
    tid = threading.get_ident()
    with _lock:
        conn = _conns.get(tid)
        if conn is not None:
            return conn
        try:
            if db_path is None:
                from ..config import cache_dir
                db_path = cache_dir() / "index.db"
            db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(db_path), timeout=15,
                                   check_same_thread=True)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=15000")
            conn.executescript(_SCHEMA)
            conn.commit()
            _conns[tid] = conn
            _db_path = db_path
            return conn
        except Exception:
            # 缓存失败绝不能影响主流程：直接退化成"没有缓存"
            return None


def close() -> None:
    global _db_path
    with _lock:
        for conn in list(_conns.values()):
            try:
                conn.close()
            except Exception:
                pass
        _conns.clear()
        _db_path = None


def clear() -> None:
    conn = _connect()
    if conn is None:
        return
    with _lock:
        try:
            conn.execute("DELETE FROM meta_cache")
            conn.execute("DELETE FROM thumb_cache")
            conn.commit()
        except Exception:
            pass


def _stat_key(path: Path) -> tuple[str, int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    key = f"{CACHE_VERSION}|{path.resolve()}|{st.st_mtime_ns}|{st.st_size}"
    return key, st.st_mtime_ns, st.st_size


# ---------------------------------------------------------------- meta ----
def _meta_to_dict(meta: ImageMeta) -> dict[str, Any]:
    return {
        "path": str(meta.path),
        "format": meta.format,
        "width": meta.width,
        "height": meta.height,
        "frames": meta.frames,
        "bit_depth": meta.bit_depth,
        "channels": meta.channels,
        "dtype": meta.dtype,
        "size_bytes": meta.size_bytes,
        "compressed": meta.compressed,
        "extra": {str(k): str(v) for k, v in (meta.extra or {}).items()},
    }


def _dict_to_meta(d: dict[str, Any]) -> ImageMeta:
    return ImageMeta(
        path=Path(d["path"]),
        format=d.get("format", "unknown"),
        width=int(d.get("width", 0)),
        height=int(d.get("height", 0)),
        frames=int(d.get("frames", 1)),
        bit_depth=int(d.get("bit_depth", 8)),
        channels=int(d.get("channels", 3)),
        dtype=d.get("dtype", "uint8"),
        size_bytes=int(d.get("size_bytes", 0)),
        compressed=d.get("compressed"),
        extra=dict(d.get("extra") or {}),
    )


def get_meta(path: Path) -> ImageMeta | None:
    conn = _connect()
    if conn is None:
        return None
    sk = _stat_key(path)
    if sk is None:
        return None
    key, _, _ = sk
    with _lock:
        try:
            row = conn.execute(
                "SELECT payload FROM meta_cache WHERE key=?", (key,)).fetchone()
        except Exception:
            return None
    if not row:
        return None
    try:
        return _dict_to_meta(json.loads(row[0]))
    except Exception:
        return None


def put_meta(path: Path, meta: ImageMeta) -> None:
    conn = _connect()
    if conn is None:
        return
    sk = _stat_key(path)
    if sk is None:
        return
    key, mtime_ns, size = sk
    try:
        payload = json.dumps(_meta_to_dict(meta), ensure_ascii=False)
    except Exception:
        return
    with _lock:
        try:
            conn.execute(
                "INSERT OR REPLACE INTO meta_cache "
                "(key,path,mtime_ns,size,version,payload,created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (key, str(path), mtime_ns, size, CACHE_VERSION, payload,
                 time.time()))
            conn.commit()
        except Exception:
            pass


# ---------------------------------------------------------------- thumb ----
def get_thumb(path: Path, size: int) -> tuple[int, int, bytes] | None:
    """返回 (width, height, 原始像素字节)。"""
    conn = _connect()
    if conn is None:
        return None
    sk = _stat_key(path)
    if sk is None:
        return None
    key, _, _ = sk
    key = f"{key}|s{size}"
    with _lock:
        try:
            row = conn.execute(
                "SELECT width,height,pixels FROM thumb_cache WHERE key=?",
                (key,)).fetchone()
        except Exception:
            return None
    if not row:
        return None
    return int(row[0]), int(row[1]), row[2]


def put_thumb(path: Path, size: int, width: int, height: int,
              pixels: bytes) -> None:
    conn = _connect()
    if conn is None:
        return
    sk = _stat_key(path)
    if sk is None:
        return
    key, mtime_ns, fsize = sk
    key = f"{key}|s{size}"
    with _lock:
        try:
            conn.execute(
                "INSERT OR REPLACE INTO thumb_cache "
                "(key,path,mtime_ns,size,version,width,height,pixels,created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (key, str(path), mtime_ns, fsize, CACHE_VERSION,
                 width, height, sqlite3.Binary(pixels), time.time()))
            conn.commit()
        except Exception:
            pass


def drop_file(path: Path) -> None:
    """清掉某个文件的元数据与缩略图缓存。

    裸 RAW 的 sidecar（.raw.json）被写/改时，RAW 自身的 mtime+size 没变，
    _stat_key 无法感知 —— 由 write_sidecar 调用这里主动失效。
    """
    conn = _connect()
    if conn is None:
        return
    key = str(path)
    with _lock:
        try:
            conn.execute("DELETE FROM meta_cache WHERE path=?", (key,))
            conn.execute("DELETE FROM thumb_cache WHERE path=?", (key,))
            conn.commit()
        except Exception:
            pass


# ---------------------------------------------------------------- 维护 ----
def prune(max_rows: int = MAX_ROWS) -> None:
    """超过上限时按创建时间清掉最老的一半，避免缓存无限膨胀。"""
    conn = _connect()
    if conn is None:
        return
    with _lock:
        try:
            for table in ("meta_cache", "thumb_cache"):
                n = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                if n <= max_rows:
                    continue
                keep = max_rows // 2
                conn.execute(
                    f"DELETE FROM {table} WHERE key NOT IN "
                    f"(SELECT key FROM {table} ORDER BY created_at DESC LIMIT ?)",
                    (keep,))
            conn.commit()
        except Exception:
            pass


def stats() -> dict[str, int]:
    conn = _connect()
    if conn is None:
        return {"meta": 0, "thumb": 0, "bytes": 0}
    with _lock:
        try:
            m = conn.execute("SELECT COUNT(*) FROM meta_cache").fetchone()[0]
            t = conn.execute("SELECT COUNT(*) FROM thumb_cache").fetchone()[0]
            b = 0
            if _db_path and _db_path.exists():
                b = _db_path.stat().st_size
            return {"meta": int(m), "thumb": int(t), "bytes": int(b)}
        except Exception:
            return {"meta": 0, "thumb": 0, "bytes": 0}
