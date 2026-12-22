"""ZIP / CBZ 压缩包漫画免解压虚拟路径与内存流式读取模块。

设计架构：
1. 采用 `Path("archive/vol01.cbz::ch01/001.jpg")` 虚拟复合路径格式（以 `::` 分隔归档文件路径与内部条目路径），
   使现有 `Playlist`、`AsyncImageEngine`、`LRUMemoryCache`、`AsyncThumbnailProvider` 无需改动信号签名即可无缝复用。
2. 零临时磁盘解压：目录扫描仅读取 ZIP 末尾中央目录表（Central Directory，百兆压缩包耗时 < 10ms），
   看图与生成缩略图时在工作线程直接将单张条目解压至内存字节流 `bytes` 送入解码器。
"""

from __future__ import annotations

import zipfile
from datetime import datetime
from pathlib import Path
from typing import Final

ARCHIVE_EXTENSIONS: Final[frozenset[str]] = frozenset({".zip", ".cbz"})
ARCHIVE_SEP: Final[str] = "::"


def is_archive_file(path: Path) -> bool:
    """判断路径是否为存在的本地 ZIP / CBZ 压缩包文件。"""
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


def read_archive_member_bytes(virtual_path: Path) -> tuple[bytes, int, float]:
    """从压缩包流式读取单个成员的原始字节数据，返回 `(data_bytes, uncompressed_size, mtime_ts)`。"""
    split_res = split_archive_member_path(virtual_path)
    if split_res is None:
        raise ValueError(f"不是有效的压缩包虚拟路径：{virtual_path}")

    archive_path, member_name = split_res
    if not archive_path.is_file():
        raise FileNotFoundError(f"压缩包不存在：{archive_path}")

    archive_mtime = archive_path.stat().st_mtime
    with zipfile.ZipFile(archive_path, "r") as zf:
        # 优先精确匹配，兼容部分 Windows 打包器使用反斜杠的旧式 ZIP 条目
        try:
            info = zf.getinfo(member_name)
        except KeyError:
            alt_name = member_name.replace("/", "\\")
            info = zf.getinfo(alt_name)

        data = zf.read(info)
        try:
            dt = datetime(*info.date_time)
            mtime_ts = dt.timestamp()
        except Exception:
            mtime_ts = archive_mtime

        return (data, info.file_size, mtime_ts)
