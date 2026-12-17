"""检查更新与自动升级。

设计要点：

1. **只认 GitHub Releases 的 tag 与 assets**，不做增量补丁 —— 每平台一个
   完整包，简单可靠。
2. **区分安装版与免安装版**。这决定"能不能自动装"：
   - 安装版（Inno Setup / deb / dmg）：下载后可直接拉起安装程序，重启即新版。
   - 免安装版（portable.exe / AppImage / zip）：文件正被自己占用，
     Windows 上无法自我替换，只能下载到旁边并提示用户手动换。
3. **校验和必查**。Release 里带 SHA256SUMS.txt，下载完必须逐字节比对，
   不匹配就删掉并报错。
4. **不静默安装**。用户点了按钮才下载，装之前还要再确认一次。

整个模块不 import Qt，便于测试。
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .errors import (LumenError, friendly_error, is_disk_full,
                     is_file_in_use, is_permission)

REPO = "leirui2/lumen"
API_LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
API_LIST = f"https://api.github.com/repos/{REPO}/releases"

USER_AGENT = "Lumen-Updater"
TIMEOUT = 20


class UpdateError(LumenError):
    """检查/下载/安装过程中的可预期失败。message 直接展示给用户。"""


class _FatalUpdateError(UpdateError):
    """本机写入类失败（磁盘满/无权限/被占用）：重试其他下载源没有意义。"""


# ---------------------------------------------------------------- 版本号 ----
_VERSION_RE = re.compile(r"^v?(\d+(?:\.\d+)*)(?:[-+].*)?$")


def parse_version(text: str) -> tuple[int, ...]:
    """把 "v0.1.0.11" / "0.1.0" 解析成可比较的元组。

    只去掉**末尾**的 0，且至少保留一位：
    0.1.0 → (0,1)，0.1.0.0 → (0,1)，0.1.0.11 → (0,1,0,11)。
    不能把中间或前导的 0 也删掉，否则 0.1.0.11 会变成 (1,11)，
    和 1.11 撞车。
    """
    m = _VERSION_RE.match((text or "").strip())
    if not m:
        return ()
    parts = [int(x) for x in m.group(1).split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def is_newer(latest: str, current: str) -> bool:
    a, b = parse_version(latest), parse_version(current)
    if not a or not b:
        return False
    return a > b


# ---------------------------------------------------------------- 平台 ----
def current_platform() -> str:
    s = sys.platform
    if s == "win32":
        return "windows"
    if s == "darwin":
        return "macos"
    return "linux"


def current_arch() -> str:
    m = platform.machine().lower()
    if m in ("x86_64", "amd64"):
        return "x64"
    if m in ("arm64", "aarch64"):
        return "arm64"
    return m


def detect_install_kind() -> str:
    """判断当前是安装版还是免安装版。

    判据按可靠性从高到低：
    1. Windows 安装版：exe 位于 Program Files / %LOCALAPPDATA%\\Programs，
       或同目录有 Inno Setup 写的 unins*.exe。
    2. macOS：在 /Applications 下算安装版。
    3. Linux：在 /opt 或 /usr 下算安装版（deb 的布局）。
    4. 其余按免安装处理（含 PyInstaller onefile 解包、源码运行）。
    """
    exe = Path(sys.executable).resolve()
    plat = current_platform()

    if plat == "windows":
        # Inno Setup 的卸载器是强证据
        if list(exe.parent.glob("unins*.exe")):
            return "installed"
        low = str(exe).lower().replace("/", "\\")
        for marker in ("\\program files\\", "\\program files (x86)\\", "\\programs\\lumen\\"):
            if marker in low:
                return "installed"
        return "portable"

    if plat == "macos":
        # 打包后的 exe 在 Lumen.app/Contents/MacOS/
        s = str(exe)
        if "/Applications/" in s or "/Applications/" in os.getcwd():
            return "installed"
        if ".app/Contents/MacOS/" in s:
            return "installed" if s.startswith("/Applications/") else "portable"
        return "portable"

    for prefix in ("/opt/", "/usr/"):
        if str(exe).startswith(prefix):
            return "installed"
    return "portable"


def asset_candidates(install_kind: str | None = None) -> list[str]:
    """按优先级列出本平台可能的产物名（用子串匹配，不含版本号）。

    安装版优先挑安装包；免安装版优先挑 portable / AppImage。
    注意 `.zip` 的产物名是 `windows-x64.zip`（没有额外连字符），
    所以不能简单拼 "windows-x64-" + ".zip"。
    """
    plat, arch = current_platform(), current_arch()
    kind = install_kind or detect_install_kind()
    prefix = f"{plat}-{arch}"

    if plat == "windows":
        if kind == "installed":
            return [f"{prefix}-setup.exe", f"{prefix}.zip", f"{prefix}-portable.exe"]
        return [f"{prefix}-portable.exe", f"{prefix}.zip", f"{prefix}-setup.exe"]

    if plat == "macos":
        if kind == "installed":
            return [f"{prefix}.dmg", f"{prefix}-portable.zip"]
        return [f"{prefix}-portable.zip", f"{prefix}.dmg"]

    # linux（产物名固定 x64）
    if kind == "installed":
        return ["linux-x64.deb", "linux-x64.AppImage", "linux-x64.tar.gz"]
    return ["linux-x64.AppImage", "linux-x64-portable", "linux-x64.tar.gz"]


# ---------------------------------------------------------------- 数据 ----
@dataclass
class ReleaseAsset:
    name: str
    url: str
    size: int = 0

    @property
    def is_checksum(self) -> bool:
        return self.name.upper().startswith("SHA256")


@dataclass
class ReleaseInfo:
    tag: str
    version: str
    name: str = ""
    notes: str = ""
    page_url: str = ""
    prerelease: bool = False
    published_at: str = ""
    assets: list[ReleaseAsset] = field(default_factory=list)

    def pick_asset(self, install_kind: str | None = None) -> ReleaseAsset | None:
        wanted = asset_candidates(install_kind)
        for key in wanted:
            for a in self.assets:
                if a.is_checksum:
                    continue
                if key.lower() in a.name.lower():
                    return a
        return None

    def checksum_asset(self) -> ReleaseAsset | None:
        for a in self.assets:
            if a.is_checksum:
                return a
        return None


# ---------------------------------------------------------------- 网络 ----
# GitHub 加速镜像。国内直连 GitHub 下载 Release 经常很慢或失败，
# 通过镜像走 CDN 通常快得多。
#
# ⚠️ **格式很关键**：多数镜像是 `前缀 + 完整原始 URL`，
# 不是 `前缀 + 路径`。实测（同一个 60MB 文件）：
#     https://gh-proxy.com/https://github.com/...   → 正常
#     https://gh-proxy.com/leirui2/lumen/...        → HTTP 404
# 下面每一项都是按这个格式写的。
#
# 规则：
# - 镜像只影响 **asset 下载**（大文件），API 查询仍走直连（数据量小，
#   且镜像对 API 支持不稳定）。
# - 镜像失败要**自动回退直连**，不能因为镜像挂了就不让用户更新。
# - 镜像列表可在设置里改（逗号分隔）。
DEFAULT_MIRRORS = [
    "https://gh-proxy.com/https://github.com/",
    "https://ghproxy.net/https://github.com/",
    "https://ghfast.top/https://github.com/",
]

# 镜像请求超时（秒）—— 比直连短，挂了要赶紧回退
MIRROR_TIMEOUT = 25


def get_mirrors() -> list[str]:
    """取启用的镜像列表（从设置读）。

    - ``update_use_mirror=False`` → 不用镜像（只直连）
    - ``update_mirrors`` 非空 → 用它（逗号分隔）
      其中单独一项 ``-`` 表示"完全不用镜像"（等同关掉开关）
    - 否则 → 用内置默认列表
    """
    try:
        from ..config import settings
        if not settings().get("update_use_mirror", True):
            return []
        raw = settings().get("update_mirrors", "")
        if isinstance(raw, str) and raw.strip():
            items = [x.strip() for x in raw.replace("\n", ",").split(",")]
            items = [x for x in items if x]
            if items == ["-"]:
                return []
            return items
    except Exception:
        pass
    return list(DEFAULT_MIRRORS)


def mirror_url(url: str, mirror: str) -> str:
    """把 GitHub 下载地址套上镜像前缀。

    格式：`镜像前缀 + 完整原始 URL`。
    前缀本身已经含 `https://github.com/` 的情况，直接拼路径即可。
    """
    if not mirror:
        return url
    base = mirror.rstrip("/")
    if not base.endswith("/"):
        base += "/"
    # 前缀已经写全了原始 URL 的域名（形如 .../https://github.com/），
    # 这时把原始 URL 的域名部分去掉，只留路径。
    for host in ("https://github.com/", "http://github.com/"):
        if base.endswith(host):
            return base + url[len(host):]
    # 否则是"前缀 + 完整原 URL"的形式
    return base + url


def _open(url: str, *, raw: bool, timeout: int):
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/octet-stream" if raw else "application/vnd.github+json",
    })
    return urllib.request.urlopen(req, timeout=timeout)


def _get(url: str, *, raw: bool = False, timeout: int = TIMEOUT):
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/octet-stream" if raw else "application/vnd.github+json",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read() if raw else r.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise UpdateError(
                "没有找到可用的发行版。\n"
                "可能是仓库还没有发布过正式版本，或网络被拦截。"
            ) from exc
        if exc.code == 403:
            raise UpdateError(
                "GitHub 接口限流（403）。\n请过几分钟再试。"
            ) from exc
        raise UpdateError(f"GitHub 返回错误：HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise UpdateError(
            f"连不上 GitHub：{exc.reason}\n请检查网络或代理设置。"
        ) from exc
    except TimeoutError as exc:
        raise UpdateError("请求超时，请稍后重试。") from exc
    except Exception as exc:                                  # noqa: BLE001
        raise UpdateError(friendly_error(exc)) from exc

    if raw:
        return data
    # 公共 Wi-Fi 登录页 / 代理拦截会返回 HTML 而不是 JSON：
    # 直接 json.loads 会抛 JSONDecodeError 栈到调用方，这里翻成可读提示。
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise UpdateError(
            "GitHub 返回的内容无法解析（可能被网络拦截或需要网页登录）。\n"
            "请检查网络/代理设置后再试。") from exc


def _to_release(data: dict) -> ReleaseInfo:
    assets = [
        ReleaseAsset(name=a.get("name", ""), url=a.get("browser_download_url", ""),
                     size=int(a.get("size") or 0))
        for a in data.get("assets", [])
    ]
    tag = data.get("tag_name", "") or ""
    ver = tag[1:] if tag.startswith("v") else tag
    return ReleaseInfo(
        tag=tag,
        version=ver,
        name=data.get("name", "") or "",
        notes=data.get("body", "") or "",
        page_url=data.get("html_url", "") or "",
        prerelease=bool(data.get("prerelease")),
        published_at=data.get("published_at", "") or "",
        assets=assets,
    )


def fetch_latest(current: str, *, include_prerelease: bool = True) -> ReleaseInfo | None:
    """取最新版本，没有更新时返回 None。

    **不能依赖 /releases/latest**：这个端点只返回「非预发布且非草稿」的
    最新版；本项目 main 推送生成的都是 prerelease，该端点会一直 404。
    所以先拉列表自己挑最高版本，列表为空或全失败时才退回 latest。

    之前踩过：list 分支判定"无更新"返回 None 之后继续往下走，
    又去打 /releases/latest，于是把"已是最新"误报成"检查失败"。
    """
    if include_prerelease:
        try:
            items = _get(API_LIST + "?per_page=30")
        except UpdateError:
            items = None

        if isinstance(items, list):
            if not items:
                raise UpdateError(
                    "这个仓库还没有发布过任何版本。\n"
                    "等第一次 Release 生成后再来检查。"
                )
            releases = [_to_release(d) for d in items
                        if isinstance(d, dict) and not d.get("draft")
                        and d.get("tag_name")]
            releases = [r for r in releases if parse_version(r.version)]
            if not releases:
                raise UpdateError(
                    "拿到的发行版信息里没有可识别的版本号。\n"
                    "可能是仓库刚建、Release 还没生成完。"
                )
            releases.sort(key=lambda r: parse_version(r.version), reverse=True)
            newest = releases[0]
            return newest if is_newer(newest.version, current) else None
        # 列表请求本身失败 -> 落到下面的 latest 兜底

    # 只看正式版（include_prerelease=False）才走 latest
    try:
        data = _get(API_LATEST)
    except UpdateError:
        # 只有预发布时这里必然 404；此时明确告诉调用方"没有正式版"
        return None
    if not isinstance(data, dict):
        return None
    rel = _to_release(data)
    return rel if is_newer(rel.version, current) else None


def parse_checksums(text: str) -> dict[str, str]:
    """解析 sha256sum 输出，返回 {文件名: 小写 hash}。"""
    out: dict[str, str] = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) >= 2 and len(parts[0]) == 64:
            name = parts[1].lstrip("*").strip()
            out[name] = parts[0].lower()
    return out


def _safe_unlink(path: Path) -> None:
    """删临时文件；文件被占用/权限不足时删除本身也会抛，绝不能盖住原始失败。"""
    try:
        path.unlink(missing_ok=True)
    except Exception:
        pass


def download_asset(
    asset: ReleaseAsset,
    dest_dir: Path,
    *,
    progress: Callable[[int, int], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> Path:
    """流式下载（大文件不能一次读进内存）。

    **走镜像加速**：先试 gh-proxy 等镜像前缀，失败自动回退直连。
    镜像只是"更快的路"，不是"唯一的路"——镜像全挂时必须还能直连。
    """
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
    except Exception as exc:                                  # noqa: BLE001
        raise UpdateError(
            f"无法创建下载目录：{dest_dir}\n{friendly_error(exc)}") from exc
    dest = dest_dir / asset.name
    part = dest.with_suffix(dest.suffix + ".part")

    mirrors = get_mirrors()
    # 直连放在最后，作为兜底
    attempts: list[tuple[str, str]] = []
    for m in mirrors:
        attempts.append((mirror_url(asset.url, m), f"镜像 {m.rstrip('/')}"))
    attempts.append((asset.url, "直连"))

    last_err: Exception | None = None
    for url, label in attempts:
        # 取消是用户意图：发起请求**之前**就要查，
        # 否则会白白请求一个源才发现用户已经取消。
        if is_cancelled and is_cancelled():
            _safe_unlink(part)
            raise UpdateError("已取消下载。")
        try:
            _download_to(asset, url, part, progress, is_cancelled)
            try:
                part.replace(dest)
            except Exception as exc:                          # noqa: BLE001
                # 临时文件写完了却放不到位：磁盘满/目标被占用/无权限。
                # 换镜像重下也解决不了，直接给可读原因。
                _safe_unlink(part)
                raise _FatalUpdateError(friendly_error(exc)) from exc
            return dest
        except _FatalUpdateError as exc:
            _safe_unlink(part)
            raise exc
        except UpdateError as exc:
            last_err = exc
            _safe_unlink(part)
            # 取消是用户意图，不要回退到下一个源
            if "已取消" in str(exc):
                raise
            continue
        except Exception as exc:                       # noqa: BLE001
            last_err = exc
            _safe_unlink(part)
            continue

    if isinstance(last_err, UpdateError):
        raise UpdateError(f"下载失败（已尝试 {len(attempts)} 个源）：{last_err}")
    raise UpdateError(
        f"下载失败（已尝试 {len(attempts)} 个源）："
        f"{friendly_error(last_err) if last_err else '未知错误'}")


def _download_to(asset: ReleaseAsset, url: str, part: Path,
                 progress, is_cancelled) -> None:
    """把 asset 下载到 part（临时文件）。

    网络类失败统一转成 UpdateError（由上层换下一个源重试）；
    本机写入类失败（磁盘满/无权限/被占用）是致命的，不重试，直接报可读原因。
    """
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/octet-stream",
    })
    resp = None
    try:
        resp = urllib.request.urlopen(req, timeout=MIRROR_TIMEOUT)
        total = int(resp.headers.get("Content-Length") or asset.size or 0)
        done = 0
        try:
            f = open(part, "wb")
        except Exception as exc:                           # noqa: BLE001
            raise _FatalUpdateError(friendly_error(exc)) from exc
        with f:
            while True:
                if is_cancelled and is_cancelled():
                    raise UpdateError("已取消下载。")
                try:
                    chunk = resp.read(256 * 1024)
                except UpdateError:
                    raise
                except TimeoutError as exc:
                    raise UpdateError("下载超时：网络长时间没有响应。") from exc
                except Exception as exc:                  # noqa: BLE001
                    raise UpdateError(
                        "下载中断：网络连接断开或服务器提前关闭了连接。\n"
                        f"原始错误: {type(exc).__name__}: {exc}") from exc
                if not chunk:
                    break
                try:
                    f.write(chunk)
                    f.flush()
                except Exception as exc:                  # noqa: BLE001
                    if (is_disk_full(exc) or is_file_in_use(exc)
                            or is_permission(exc)):
                        raise _FatalUpdateError(friendly_error(exc)) from exc
                    raise UpdateError(friendly_error(exc)) from exc
                done += len(chunk)
                if progress:
                    progress(done, total)
    except (UpdateError, _FatalUpdateError):
        raise
    except urllib.error.HTTPError as exc:
        raise UpdateError(f"HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise UpdateError(f"连不上下载源：{exc.reason}") from exc
    except TimeoutError as exc:
        raise UpdateError("下载超时：网络长时间没有响应。") from exc
    except Exception as exc:                       # noqa: BLE001
        raise UpdateError(friendly_error(exc)) from exc
    finally:
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass


def sha256_of(path: Path, *, chunk: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            while True:
                b = f.read(chunk)
                if not b:
                    break
                h.update(b)
    except Exception as exc:                                   # noqa: BLE001
        raise UpdateError(f"读取下载文件失败：{friendly_error(exc)}") from exc
    return h.hexdigest()


def verify_checksum(file: Path, expected: str) -> None:
    actual = sha256_of(file)
    if actual.lower() != (expected or "").lower():
        raise UpdateError(
            "校验和不匹配，文件可能下载不完整或被篡改。\n"
            f"期望 {expected[:16]}…\n实际 {actual[:16]}…"
        )


# ---------------------------------------------------------------- 安装 ----
def _wait_script_win() -> str:
    """生成一个"等主进程退出后再装"的批处理。

    为什么必须这样：Windows 不允许替换正在运行的可执行文件。
    桌面上那个 exe 还开着，直接启动安装包会被它自己占用。
    """
    return (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        ":wait\r\n"
        "tasklist /FI \"PID eq {pid}\" 2>nul | find \"{pid}\" >nul\r\n"
        "if not errorlevel 1 (\r\n"
        "  timeout /t 1 /nobreak >nul\r\n"
        "  goto wait\r\n"
        ")\r\n"
        "start \"\" \"{installer}\" {args}\r\n"
        "del \"%~f0\"\r\n"
    )


def launch_installer(file: Path, *, silent: bool = False) -> None:
    """拉起安装程序。调用后本进程应立即退出。"""
    plat = current_platform()
    suffix = file.suffix.lower()
    try:
        _launch_installer(file, plat, suffix, silent)
    except UpdateError:
        raise
    except Exception as exc:                                   # noqa: BLE001
        raise UpdateError(
            f"无法启动安装程序：{file}\n{friendly_error(exc)}\n"
            f"请手动运行该文件，或到发布页下载。") from exc


def _launch_installer(file: Path, plat: str, suffix: str, silent: bool) -> None:
    if plat == "windows":
        args = "/SILENT /CLOSEAPPLICATIONS /RESTARTAPPLICATIONS" if silent else ""
        if getattr(sys, "frozen", False):
            script = Path(tempfile.gettempdir()) / "lumen_update.bat"
            script.write_text(
                _wait_script_win().format(pid=os.getpid(),
                                          installer=str(file), args=args),
                encoding="utf-8", newline="")
            subprocess.Popen(
                ["cmd.exe", "/c", "start", "", str(script)],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                close_fds=True,
            )
        else:
            subprocess.Popen([str(file)] + ([args] if args else []))
        return

    if plat == "macos":
        if suffix == ".dmg":
            subprocess.Popen(["open", str(file)])
        elif suffix == ".zip":
            subprocess.Popen(["open", "-R", str(file)])   # 在访达里显示
        else:
            subprocess.Popen(["open", str(file)])
        return

    # Linux：deb 用系统安装器；AppImage 直接换文件
    if suffix == ".deb":
        for cmd in (["xdg-open", str(file)],
                    ["pkexec", "dpkg", "-i", str(file)]):
            try:
                subprocess.Popen(cmd)
                return
            except (FileNotFoundError, PermissionError):
                continue
        raise UpdateError(
            "无法自动调用安装程序。\n请手动执行：\n"
            f"sudo dpkg -i {file}"
        )
    subprocess.Popen(["xdg-open", str(file.parent)])
    return


def install_hint(file: Path) -> str:
    """给免安装版的手动替换说明。"""
    kind = detect_install_kind()
    plat = current_platform()
    exe = Path(sys.executable).resolve()

    if kind == "installed":
        return ""

    if plat == "windows":
        return (
            "当前是免安装版，程序文件正在运行，无法自动替换。\n\n"
            f"新版本已下载到：\n{file}\n\n"
            "请关闭 Lumen，然后用新版覆盖旧版（或直接运行新版）。"
        )
    if plat == "macos":
        return (
            "当前是免安装版。\n\n"
            f"新版本已下载到：\n{file}\n\n"
            "请解压后替换现有的 Lumen.app。"
        )
    return (
        "当前是免安装版。\n\n"
        f"新版本已下载到：\n{file}\n\n"
        "请给它可执行权限后替换旧文件：\n"
        f"chmod +x {file.name}"
    )


def update_cache_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    p = Path(base) / "Lumen" / "update"
    try:
        p.mkdir(parents=True, exist_ok=True)
    except Exception as exc:                                   # noqa: BLE001
        raise UpdateError(f"无法创建更新缓存目录：{p}\n{friendly_error(exc)}") from exc
    return p


def cleanup_old_downloads(keep: Path | None = None) -> None:
    """清掉上次残留的 .part 与旧包，避免缓存无限增长。

    清理是尽力而为：目录建不出来/被占用/没权限都不能拦住更新本身，
    所有异常在这里吞掉。
    """
    try:
        d = update_cache_dir()
        for p in d.iterdir():
            if not p.is_file():
                continue
            if keep is not None and p == keep:
                continue
            if p.suffix == ".part" or p.suffix in (".exe", ".dmg", ".zip",
                                                   ".deb", ".AppImage"):
                _safe_unlink(p)
    except Exception:
        pass


def human_size(n: int) -> str:
    f = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if f < 1024:
            return f"{f:.1f} {unit}"
        f /= 1024
    return f"{f:.1f} TB"
