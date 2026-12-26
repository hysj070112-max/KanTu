"""ZIP / CBZ / 7Z / CB7 / RAR / CBR 漫画压缩包免解压虚拟路径与零临时文件内存流式读取模块。

设计架构：
1. 采用 `Path("archive/vol01.cb7::ch01/001.jpg")` 虚拟复合路径格式（以 `::` 分隔归档文件路径与内部条目路径），
   使 `Playlist`、`AsyncImageEngine`、`LRUMemoryCache`、`AsyncThumbnailProvider` 无需改动接口签名即可无缝复用。
2. 四级零落盘解码后端（自动探测并优雅降级）：
   - Tier 0（内置标准库 `zipfile`）：原生支持 `.zip` / `.cbz`，以及魔数为 `PK\\x03\\x04` 的误命名 `.cbr`/`.cb7`。
   - Tier 1（系统 7-Zip CLI `7z.exe`）：全 Unicode (`-sccUTF-8`)，支持 `.7z`/`.cb7`/`.rar`/`.cbr`（含 RAR5），
     列表使用 `7z l -slt -sccUTF-8`，读取单页使用 `7z x -so -sccUTF-8` 直接管道输出至内存。
   - Tier 2（可选 Python 插件 `py7zr` / `rarfile`）：若环境中已安装对应插件则作为跨平台流式后端。
   - Tier 3（Windows 10/11 原生内置 `C:\\Windows\\System32\\tar.exe` / libarchive `bsdtar`）：
     无需安装任何外部软件，开箱即支持 `.7z`/`.cb7`/`.rar`/`.cbr` 的免解压列表与 `-xOf` 内存流式读取。
3. 所有外部子进程在 Windows 下严格传入 `CREATE_NO_WINDOW`，绝不闪烁黑框；并内置轻量线程安全内存微缓存
   （24 MB），避免同一页图像解码与 EXIF 读取对固实压缩包执行两次管道解压。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import zipfile
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final

ZIP_ARCHIVE_EXTENSIONS: Final[frozenset[str]] = frozenset({".zip", ".cbz"})
SEVENZ_ARCHIVE_EXTENSIONS: Final[frozenset[str]] = frozenset({".7z", ".cb7"})
RAR_ARCHIVE_EXTENSIONS: Final[frozenset[str]] = frozenset({".rar", ".cbr"})
ALL_KNOWN_ARCHIVE_EXTENSIONS: Final[frozenset[str]] = (
    ZIP_ARCHIVE_EXTENSIONS | SEVENZ_ARCHIVE_EXTENSIONS | RAR_ARCHIVE_EXTENSIONS
)
ARCHIVE_SEP: Final[str] = "::"

_WIN_NO_WINDOW: Final[int] = (
    getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform == "win32" else 0
)
_RAW_CACHE_MAX_BYTES: Final[int] = 24 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class ArchiveMemberMeta:
    """压缩包内单个文件条目的轻量级元数据。"""

    name: str
    size: int = 0
    mtime: float = 0.0


def _probe_py7zr() -> bool:
    try:
        import py7zr  # type: ignore[import-not-found]  # noqa: F401

        return True
    except Exception:
        return False


def _probe_rarfile() -> bool:
    try:
        import rarfile  # type: ignore[import-not-found]  # noqa: F401

        return True
    except Exception:
        return False


def find_7z_executable() -> str | None:
    """自动探测系统 7-Zip 可执行文件（PATH、常见安装路径与 Windows 注册表）。"""
    for name in ("7z", "7za", "7zz"):
        found = shutil.which(name)
        if found:
            return found

    if sys.platform == "win32":
        candidates = [
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "7-Zip" / "7z.exe",
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "7-Zip" / "7z.exe",
        ]
        for cand in candidates:
            if cand.is_file():
                return str(cand)

        try:
            import winreg

            for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    with winreg.OpenKey(root, r"Software\7-Zip") as key:
                        folder, _ = winreg.QueryValueEx(key, "Path")
                        exe = Path(str(folder)) / "7z.exe"
                        if exe.is_file():
                            return str(exe)
                except OSError:
                    continue
        except Exception:
            pass
    return None


def find_bsdtar_executable() -> str | None:
    """探测支持 libarchive（可直读 7z/RAR）的 Windows 原生 bsdtar (`tar.exe`)。"""
    if sys.platform == "win32":
        sys_tar = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "tar.exe"
        if sys_tar.is_file():
            return str(sys_tar)
    found = shutil.which("bsdtar")
    return found


PY7ZR_AVAILABLE: Final[bool] = _probe_py7zr()
RARFILE_AVAILABLE: Final[bool] = _probe_rarfile()
SEVENZ_CLI_PATH: Final[str | None] = find_7z_executable()
BSDTAR_CLI_PATH: Final[str | None] = find_bsdtar_executable()


def get_supported_archive_extensions() -> frozenset[str]:
    """根据当前系统可用后端动态返回支持的漫画压缩包扩展名集合。"""
    exts: set[str] = set(ZIP_ARCHIVE_EXTENSIONS)
    if SEVENZ_CLI_PATH or BSDTAR_CLI_PATH or PY7ZR_AVAILABLE:
        exts.update(SEVENZ_ARCHIVE_EXTENSIONS)
    if SEVENZ_CLI_PATH or BSDTAR_CLI_PATH or RARFILE_AVAILABLE:
        exts.update(RAR_ARCHIVE_EXTENSIONS)
    return frozenset(exts)


ARCHIVE_EXTENSIONS: Final[frozenset[str]] = get_supported_archive_extensions()


def describe_archive_backends() -> str:
    """返回适合“关于”窗口显示的压缩包后端能力描述。"""
    parts: list[str] = ["ZIP / CBZ (内置)"]
    ext_tags: list[str] = []
    if SEVENZ_ARCHIVE_EXTENSIONS.issubset(ARCHIVE_EXTENSIONS):
        ext_tags.append("7Z / CB7")
    if RAR_ARCHIVE_EXTENSIONS.issubset(ARCHIVE_EXTENSIONS):
        ext_tags.append("RAR / CBR")

    if ext_tags:
        backends: list[str] = []
        if SEVENZ_CLI_PATH:
            backends.append("7-Zip CLI")
        if PY7ZR_AVAILABLE:
            backends.append("py7zr")
        if RARFILE_AVAILABLE:
            backends.append("rarfile")
        if BSDTAR_CLI_PATH and not SEVENZ_CLI_PATH:
            backends.append("Windows libarchive")
        elif BSDTAR_CLI_PATH:
            backends.append("libarchive 兜底")
        parts.append(f"{' · '.join(ext_tags)} ({' / '.join(backends)})")
    return "；".join(parts)


class _MemberBytesMicroCache:
    """轻量级线程安全字节微缓存（24MB），减少同一压缩包条目在解码与 EXIF 读取间的重复管道调用。"""

    def __init__(self, max_bytes: int = _RAW_CACHE_MAX_BYTES) -> None:
        self._max_bytes = max_bytes
        self._used_bytes = 0
        self._store: OrderedDict[tuple[str, float, str], tuple[bytes, int, float]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: tuple[str, float, str]) -> tuple[bytes, int, float] | None:
        with self._lock:
            val = self._store.get(key)
            if val is None:
                return None
            self._store.move_to_end(key, last=True)
            return val

    def put(self, key: tuple[str, float, str], value: tuple[bytes, int, float]) -> None:
        size = len(value[0])
        if size <= 0 or size > self._max_bytes:
            return
        with self._lock:
            old = self._store.pop(key, None)
            if old is not None:
                self._used_bytes -= len(old[0])
            while self._store and (self._used_bytes + size > self._max_bytes):
                _, evicted = self._store.popitem(last=False)
                self._used_bytes -= len(evicted[0])
            self._store[key] = value
            self._used_bytes += size

    def clear(self) -> None:
        with self._lock:
            self._store.clear()
            self._used_bytes = 0


_MEMBER_BYTES_CACHE = _MemberBytesMicroCache()


def clear_archive_bytes_cache() -> None:
    """清空压缩包条目原始字节微缓存。"""
    _MEMBER_BYTES_CACHE.clear()


def _has_zip_magic(archive_path: Path) -> bool:
    """快速检测文件头魔数是否为 ZIP（兼容将 ZIP 改名为 .cbr/.cb7 的常见漫画包）。"""
    try:
        with archive_path.open("rb") as fh:
            magic = fh.read(4)
        return magic in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
    except OSError:
        return False


def is_archive_file(path: Path) -> bool:
    """判断路径是否为存在的本地支持压缩包文件（ZIP / CBZ / 7Z / CB7 / RAR / CBR）。"""
    if ARCHIVE_SEP in str(path):
        return False
    return path.suffix.lower() in ARCHIVE_EXTENSIONS and path.is_file()


def is_archive_member_path(path: Path | str) -> bool:
    """判断路径是否指向压缩包内部的虚拟图片条目（含 `::` 分隔符）。"""
    return ARCHIVE_SEP in str(path)


def make_archive_member_path(archive_path: Path, member_name: str) -> Path:
    """构造指向压缩包内某张图片的虚拟 `Path` 对象。"""
    clean_member = member_name.replace("\\", "/").lstrip("/")
    return Path(f"{archive_path}{ARCHIVE_SEP}{clean_member}")


def split_archive_member_path(virtual_path: Path | str) -> tuple[Path, str] | None:
    """拆分虚拟路径为 `(本地压缩包 Path, 内部条目名)`；非虚拟路径返回 None。"""
    raw = str(virtual_path)
    if ARCHIVE_SEP not in raw:
        return None
    arch_part, _, member_part = raw.partition(ARCHIVE_SEP)
    member_norm = member_part.replace("\\", "/").lstrip("/")
    if not arch_part or not member_norm:
        return None
    return (Path(arch_part), member_norm)


def display_name_for_path(path: Path) -> str:
    """返回适合标题栏和播放列表展示的文件名（对压缩包内部条目保留相对子路径或基本名）。"""
    split_res = split_archive_member_path(path)
    if split_res is None:
        return path.name
    _, member = split_res
    return member


def _parse_7z_timestamp(raw_str: str, fallback: float) -> float:
    cleaned = raw_str.strip()
    if not cleaned:
        return fallback
    # 7-Zip 输出格式示例："2026-12-22 22:44:36.1906497" 或 "2026-12-22 22:44:36"
    base = cleaned.split(".")[0].strip()
    try:
        return datetime.strptime(base, "%Y-%m-%d %H:%M:%S").timestamp()
    except ValueError:
        return fallback


def _list_via_zipfile(archive_path: Path, arch_mtime: float) -> list[ArchiveMemberMeta]:
    members: list[ArchiveMemberMeta] = []
    with zipfile.ZipFile(archive_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            norm_name = info.filename.replace("\\", "/").lstrip("/")
            if not norm_name or norm_name.endswith("/"):
                continue
            try:
                mtime_ts = datetime(*info.date_time).timestamp()
            except Exception:
                mtime_ts = arch_mtime
            members.append(
                ArchiveMemberMeta(name=norm_name, size=int(info.file_size), mtime=mtime_ts)
            )
    return members


def _list_via_7z_cli(
    exe_path: str,
    archive_path: Path,
    arch_mtime: float,
) -> list[ArchiveMemberMeta]:
    proc = subprocess.run(
        [exe_path, "l", "-slt", "-sccUTF-8", "-y", str(archive_path)],
        capture_output=True,
        creationflags=_WIN_NO_WINDOW,
        timeout=30,
    )
    if proc.returncode != 0:
        raise OSError(proc.stderr.decode("utf-8", errors="replace").strip() or "7z 列表读取失败")

    text = proc.stdout.decode("utf-8", errors="replace")
    sep_idx = text.find("----------")
    if sep_idx < 0:
        return []
    body = text[sep_idx + 10 :]

    members: list[ArchiveMemberMeta] = []
    cur_path = ""
    cur_size = 0
    cur_mtime = arch_mtime
    cur_is_dir = False

    def _flush() -> None:
        nonlocal cur_path, cur_size, cur_mtime, cur_is_dir
        if cur_path and not cur_is_dir:
            norm = cur_path.replace("\\", "/").lstrip("/")
            if norm and not norm.endswith("/"):
                members.append(ArchiveMemberMeta(name=norm, size=cur_size, mtime=cur_mtime))
        cur_path = ""
        cur_size = 0
        cur_mtime = arch_mtime
        cur_is_dir = False

    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line:
            _flush()
            continue
        if line.startswith("Path = "):
            cur_path = line[7:].strip()
        elif line.startswith("Size = "):
            try:
                cur_size = int(line[7:].strip() or "0")
            except ValueError:
                cur_size = 0
        elif line.startswith("Modified = "):
            cur_mtime = _parse_7z_timestamp(line[11:], arch_mtime)
        elif line.startswith("Folder = "):
            if line[9:].strip() == "+":
                cur_is_dir = True
        elif line.startswith("Attributes = "):
            attrs = line[13:].strip().upper()
            if attrs.startswith("D"):
                cur_is_dir = True
    _flush()
    return members


def _decode_bsdtar_text(raw_bytes: bytes) -> str:
    try:
        return raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        if sys.platform == "win32":
            return raw_bytes.decode("mbcs", errors="replace")
        return raw_bytes.decode("utf-8", errors="replace")


def _list_via_bsdtar(
    tar_exe: str,
    archive_path: Path,
    arch_mtime: float,
) -> list[ArchiveMemberMeta]:
    proc = subprocess.run(
        [tar_exe, "-tf", str(archive_path)],
        capture_output=True,
        creationflags=_WIN_NO_WINDOW,
        timeout=30,
    )
    if proc.returncode != 0:
        raise OSError(
            _decode_bsdtar_text(proc.stderr).strip() or "tar(libarchive) 列表读取失败"
        )

    text = _decode_bsdtar_text(proc.stdout)
    members: list[ArchiveMemberMeta] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.endswith("/") or line.endswith("\\"):
            continue
        norm = line.replace("\\", "/").lstrip("/")
        if norm:
            members.append(ArchiveMemberMeta(name=norm, size=0, mtime=arch_mtime))
    return members


def _list_via_py7zr(archive_path: Path, arch_mtime: float) -> list[ArchiveMemberMeta]:
    import py7zr  # type: ignore[import-not-found]

    members: list[ArchiveMemberMeta] = []
    with py7zr.SevenZipFile(archive_path, mode="r") as z7:
        for info in z7.list():
            if getattr(info, "is_directory", False):
                continue
            norm = str(info.filename).replace("\\", "/").lstrip("/")
            if not norm or norm.endswith("/"):
                continue
            size = int(getattr(info, "uncompressed", 0) or 0)
            ct = getattr(info, "creationtime", None)
            mtime_ts = ct.timestamp() if isinstance(ct, datetime) else arch_mtime
            members.append(ArchiveMemberMeta(name=norm, size=size, mtime=mtime_ts))
    return members


def _list_via_rarfile(archive_path: Path, arch_mtime: float) -> list[ArchiveMemberMeta]:
    import rarfile  # type: ignore[import-not-found]

    members: list[ArchiveMemberMeta] = []
    with rarfile.RarFile(archive_path, mode="r") as rf:
        for info in rf.infolist():
            if info.is_dir():
                continue
            norm = str(info.filename).replace("\\", "/").lstrip("/")
            if not norm or norm.endswith("/"):
                continue
            try:
                mtime_ts = datetime(*info.date_time).timestamp()
            except Exception:
                mtime_ts = arch_mtime
            members.append(
                ArchiveMemberMeta(name=norm, size=int(info.file_size), mtime=mtime_ts)
            )
    return members


def list_archive_members(archive_path: Path) -> list[ArchiveMemberMeta]:
    """免解压列出压缩包内的全部文件条目（支持 ZIP / CBZ / 7Z / CB7 / RAR / CBR）。"""
    if not archive_path.is_file():
        return []
    try:
        arch_mtime = archive_path.stat().st_mtime
    except OSError:
        arch_mtime = 0.0

    ext = archive_path.suffix.lower()
    if ext in ZIP_ARCHIVE_EXTENSIONS or _has_zip_magic(archive_path):
        try:
            return _list_via_zipfile(archive_path, arch_mtime)
        except (OSError, zipfile.BadZipFile):
            if ext in ZIP_ARCHIVE_EXTENSIONS:
                return []

    if ext in SEVENZ_ARCHIVE_EXTENSIONS:
        if SEVENZ_CLI_PATH:
            try:
                return _list_via_7z_cli(SEVENZ_CLI_PATH, archive_path, arch_mtime)
            except Exception:
                pass
        if PY7ZR_AVAILABLE:
            try:
                return _list_via_py7zr(archive_path, arch_mtime)
            except Exception:
                pass
        if BSDTAR_CLI_PATH:
            try:
                return _list_via_bsdtar(BSDTAR_CLI_PATH, archive_path, arch_mtime)
            except Exception:
                pass
        return []

    if ext in RAR_ARCHIVE_EXTENSIONS:
        if SEVENZ_CLI_PATH:
            try:
                return _list_via_7z_cli(SEVENZ_CLI_PATH, archive_path, arch_mtime)
            except Exception:
                pass
        if RARFILE_AVAILABLE:
            try:
                return _list_via_rarfile(archive_path, arch_mtime)
            except Exception:
                pass
        if BSDTAR_CLI_PATH:
            try:
                return _list_via_bsdtar(BSDTAR_CLI_PATH, archive_path, arch_mtime)
            except Exception:
                pass
        return []

    return []


def _read_member_via_zipfile(
    archive_path: Path,
    member_name: str,
    archive_mtime: float,
) -> tuple[bytes, int, float]:
    with zipfile.ZipFile(archive_path, "r") as zf:
        try:
            info = zf.getinfo(member_name)
        except KeyError:
            alt_name = member_name.replace("/", "\\")
            info = zf.getinfo(alt_name)
        data = zf.read(info)
        try:
            mtime_ts = datetime(*info.date_time).timestamp()
        except Exception:
            mtime_ts = archive_mtime
        return (data, info.file_size, mtime_ts)


def _read_member_via_7z_cli(
    exe_path: str,
    archive_path: Path,
    member_name: str,
    archive_mtime: float,
) -> tuple[bytes, int, float]:
    # 7-Zip 的 `x -so` 支持正斜杠或反斜杠路径精确匹配并直接流式写入 stdout
    for cand in (member_name, member_name.replace("/", "\\")):
        proc = subprocess.run(
            [exe_path, "x", "-so", "-sccUTF-8", "-y", str(archive_path), "--", cand],
            capture_output=True,
            creationflags=_WIN_NO_WINDOW,
            timeout=60,
        )
        if proc.returncode == 0 and proc.stdout:
            return (proc.stdout, len(proc.stdout), archive_mtime)
    raise FileNotFoundError(f"7-Zip 无法从压缩包中提取条目：{member_name}")


def _read_member_via_bsdtar(
    tar_exe: str,
    archive_path: Path,
    member_name: str,
    archive_mtime: float,
) -> tuple[bytes, int, float]:
    for cand in (member_name, member_name.replace("/", "\\")):
        proc = subprocess.run(
            [tar_exe, "-xOf", str(archive_path), cand],
            capture_output=True,
            creationflags=_WIN_NO_WINDOW,
            timeout=60,
        )
        if proc.returncode == 0 and proc.stdout:
            return (proc.stdout, len(proc.stdout), archive_mtime)
    raise FileNotFoundError(f"tar(libarchive) 无法从压缩包中提取条目：{member_name}")


def _read_member_via_py7zr(
    archive_path: Path,
    member_name: str,
    archive_mtime: float,
) -> tuple[bytes, int, float]:
    import py7zr  # type: ignore[import-not-found]

    with py7zr.SevenZipFile(archive_path, mode="r") as z7:
        res = z7.read([member_name])
        bio = res.get(member_name)
        if bio is None:
            alt = member_name.replace("/", "\\")
            res = z7.read([alt])
            bio = res.get(alt)
        if bio is None:
            raise FileNotFoundError(f"py7zr 无法读取条目：{member_name}")
        data = bio.read()
        return (data, len(data), archive_mtime)


def _read_member_via_rarfile(
    archive_path: Path,
    member_name: str,
    archive_mtime: float,
) -> tuple[bytes, int, float]:
    import rarfile  # type: ignore[import-not-found]

    with rarfile.RarFile(archive_path, mode="r") as rf:
        try:
            info = rf.getinfo(member_name)
        except KeyError:
            info = rf.getinfo(member_name.replace("/", "\\"))
        data = rf.read(info)
        try:
            mtime_ts = datetime(*info.date_time).timestamp()
        except Exception:
            mtime_ts = archive_mtime
        return (data, int(info.file_size), mtime_ts)


def read_archive_member_bytes(virtual_path: Path) -> tuple[bytes, int, float]:
    """从压缩包零落盘流式读取单个成员原始字节，返回 `(data_bytes, uncompressed_size, mtime_ts)`。"""
    split_res = split_archive_member_path(virtual_path)
    if split_res is None:
        raise ValueError(f"不是有效的压缩包虚拟路径：{virtual_path}")

    archive_path, member_name = split_res
    if not archive_path.is_file():
        raise FileNotFoundError(f"压缩包不存在：{archive_path}")

    archive_mtime = archive_path.stat().st_mtime
    cache_key = (os.path.normcase(os.path.normpath(str(archive_path))), archive_mtime, member_name)
    cached = _MEMBER_BYTES_CACHE.get(cache_key)
    if cached is not None:
        return cached

    ext = archive_path.suffix.lower()
    result: tuple[bytes, int, float] | None = None
    last_err: Exception | None = None

    if ext in ZIP_ARCHIVE_EXTENSIONS or _has_zip_magic(archive_path):
        try:
            result = _read_member_via_zipfile(archive_path, member_name, archive_mtime)
        except Exception as exc:
            last_err = exc
            if ext in ZIP_ARCHIVE_EXTENSIONS:
                raise

    if result is None and ext in SEVENZ_ARCHIVE_EXTENSIONS:
        if SEVENZ_CLI_PATH:
            try:
                result = _read_member_via_7z_cli(
                    SEVENZ_CLI_PATH, archive_path, member_name, archive_mtime
                )
            except Exception as exc:
                last_err = exc
        if result is None and PY7ZR_AVAILABLE:
            try:
                result = _read_member_via_py7zr(archive_path, member_name, archive_mtime)
            except Exception as exc:
                last_err = exc
        if result is None and BSDTAR_CLI_PATH:
            try:
                result = _read_member_via_bsdtar(
                    BSDTAR_CLI_PATH, archive_path, member_name, archive_mtime
                )
            except Exception as exc:
                last_err = exc

    if result is None and ext in RAR_ARCHIVE_EXTENSIONS:
        if SEVENZ_CLI_PATH:
            try:
                result = _read_member_via_7z_cli(
                    SEVENZ_CLI_PATH, archive_path, member_name, archive_mtime
                )
            except Exception as exc:
                last_err = exc
        if result is None and RARFILE_AVAILABLE:
            try:
                result = _read_member_via_rarfile(archive_path, member_name, archive_mtime)
            except Exception as exc:
                last_err = exc
        if result is None and BSDTAR_CLI_PATH:
            try:
                result = _read_member_via_bsdtar(
                    BSDTAR_CLI_PATH, archive_path, member_name, archive_mtime
                )
            except Exception as exc:
                last_err = exc

    if result is None:
        raise OSError(f"无法读取压缩包条目 {member_name}：{last_err or '缺少可用解压后端'}")

    _MEMBER_BYTES_CACHE.put(cache_key, result)
    return result
