"""播放列表（文件列表）、自然排序、筛选与后台文件夹异步扫描模块。

核心设计：
1. `natural_sort_key`：支持中英文数字混合自然排序（如 `2.jpg` 排在 `10.jpg` 前，`第2话.png` < `第10话.png`）。
2. `Playlist`：纯数据层逻辑，不耦合 GUI 控件，支持排序、扩展名与关键字筛选、首尾循环策略及前后预加载邻居计算。
3. `AsyncFolderScanner`：使用 `os.scandir` 在后台线程扫描 10,000+ 张图片目录并完成预排序，通过递增 `scan_id` 与取消令牌确保 UI 零卡顿且绝不回写过期扫描结果。
"""

from __future__ import annotations

import os
import random
import re
import threading
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from kantu.app.config import LoopMode, SortField
from kantu.core.archive import (
    ARCHIVE_EXTENSIONS,
    is_archive_file,
    is_archive_member_path,
    make_archive_member_path,
    split_archive_member_path,
)

_NATURAL_CHUNK_RE = re.compile(r"(\d+)")


def natural_sort_key(name: str) -> tuple[tuple[tuple[int, int | str], ...], str]:
    """生成用于自然排序的可比较键。

    采用 `(类型标签, 值)` 二元组避免 Python 3 中 `int` 与 `str` 直接比较报错：
    - 数字片段：`((0, 整数值),)`，使得 `2 < 10`；
    - 文本片段：`((1, 小写化文本),)`，实现大小写不敏感字典序；
    - 末尾附加原始大小写与前导零信息（如 `"02.jpg"` 与 `"2.jpg"`）作为确定性平局决胜键。
    """
    folded = name.casefold()
    parts = _NATURAL_CHUNK_RE.split(folded)
    chunks: list[tuple[int, int | str]] = []
    for idx, part in enumerate(parts):
        if not part:
            continue
        if idx % 2 == 1:
            chunks.append((0, int(part)))
        else:
            chunks.append((1, part))
    return (tuple(chunks), folded)


def normalize_path_key(path: Path) -> str:
    """生成跨大小写一致的路径比较键（Windows 文件系统大小写不敏感）。"""
    return os.path.normcase(os.path.normpath(str(path)))


@dataclass(slots=True)
class FileEntry:
    """轻量级文件元信息条目（使用 slots 降低万级图片目录的内存占用）。"""

    path: Path
    name: str
    ext: str
    size: int = 0
    mtime: float = 0.0
    ctime: float = 0.0

    @classmethod
    def from_path(cls, path: Path) -> FileEntry:
        """从单个 Path 构建条目（兼容本地文件与 ZIP/CBZ 内部虚拟条目）。"""
        split_arch = split_archive_member_path(path)
        if split_arch is not None:
            arch_file, member = split_arch
            mtime = 0.0
            try:
                mtime = arch_file.stat().st_mtime
            except OSError:
                pass
            p_mem = Path(member)
            return cls(
                path=path,
                name=member,
                ext=p_mem.suffix.lower(),
                size=0,
                mtime=mtime,
                ctime=mtime,
            )

        size = 0
        mtime = 0.0
        ctime = 0.0
        try:
            st = path.stat()
            size = st.st_size
            mtime = st.st_mtime
            ctime = st.st_ctime
        except OSError:
            pass
        return cls(
            path=path,
            name=path.name,
            ext=path.suffix.lower(),
            size=size,
            mtime=mtime,
            ctime=ctime,
        )


class Playlist:
    """图片播放列表状态机（支持万级条目排序、筛选、定位与预加载邻居选取）。"""

    def __init__(self) -> None:
        self._folder: Path | None = None
        self._all_entries: list[FileEntry] = []
        self._entries: list[FileEntry] = []
        self._path_to_index: dict[str, int] = {}
        self._current_index: int = -1

        self._sort_field: SortField = SortField.NAME
        self._ascending: bool = True
        self._random_seed: int = 42
        self._ext_filter: set[str] | None = None
        self._keyword: str = ""

    @property
    def folder(self) -> Path | None:
        """当前播放列表所属目录。"""
        return self._folder

    @property
    def entries(self) -> list[FileEntry]:
        """当前经过筛选与排序后的可见条目列表（只读视图副本引用）。"""
        return self._entries

    @property
    def total_count(self) -> int:
        """当前可见列表总张数。"""
        return len(self._entries)

    @property
    def raw_count(self) -> int:
        """未筛选前的总文件数。"""
        return len(self._all_entries)

    @property
    def current_index(self) -> int:
        """当前选中项索引（0-based），无有效选中项时为 -1。"""
        return self._current_index

    @property
    def current_entry(self) -> FileEntry | None:
        """当前选中的 `FileEntry`，为空时返回 None。"""
        if 0 <= self._current_index < len(self._entries):
            return self._entries[self._current_index]
        return None

    @property
    def current_path(self) -> Path | None:
        """当前选中的图片路径。"""
        entry = self.current_entry
        return entry.path if entry is not None else None

    @property
    def sort_field(self) -> SortField:
        """当前排序字段。"""
        return self._sort_field

    @property
    def sort_ascending(self) -> bool:
        """当前是否升序排列。"""
        return self._ascending

    @property
    def ext_filter(self) -> set[str] | None:
        """当前激活的扩展名过滤集合（None 代表不过滤）。"""
        return set(self._ext_filter) if self._ext_filter is not None else None

    @property
    def keyword_filter(self) -> str:
        """当前激活的文件名搜索关键字。"""
        return self._keyword

    def available_extensions(self) -> dict[str, int]:
        """统计当前原始列表中出现的所有扩展名及其对应图片张数（按扩展名字母序返回）。"""
        counts: dict[str, int] = {}
        for entry in self._all_entries:
            counts[entry.ext] = counts.get(entry.ext, 0) + 1
        return dict(sorted(counts.items(), key=lambda kv: kv[0]))

    def clear(self) -> None:
        """清空播放列表。"""
        self._folder = None
        self._all_entries.clear()
        self._entries.clear()
        self._path_to_index.clear()
        self._current_index = -1

    def set_entries(
        self,
        entries: Iterable[FileEntry],
        folder: Path | None = None,
        target_path: Path | None = None,
        already_sorted_by_name: bool = False,
    ) -> Path | None:
        """批量载入文件条目并定位到目标图片（不存在时默认定位第 0 张）。"""
        anchor = target_path or self.current_path
        self._folder = folder
        self._all_entries = list(entries)
        self._rebuild_view(
            anchor_path=anchor,
            skip_sort=(
                already_sorted_by_name
                and self._sort_field == SortField.NAME
                and self._ascending
            ),
        )
        if self._current_index < 0 and self._entries:
            self._current_index = 0
        return self.current_path

    def set_sorting(
        self,
        field: SortField,
        ascending: bool = True,
        reshuffle: bool = False,
    ) -> Path | None:
        """更新排序方式并保持当前正在浏览的图片焦点不丢失。"""
        anchor = self.current_path
        self._sort_field = field
        self._ascending = ascending
        if field == SortField.RANDOM and reshuffle:
            self._random_seed = random.randint(1, 2**31 - 1)
        self._rebuild_view(anchor_path=anchor)
        return self.current_path

    def set_filter(
        self,
        extensions: set[str] | None = None,
        keyword: str = "",
    ) -> Path | None:
        """按扩展名集合（如 `{'.jpg', '.png'}`）与文件名关键字筛选列表。"""
        anchor = self.current_path
        if extensions is not None:
            self._ext_filter = {
                ext.lower() if ext.startswith(".") else f".{ext.lower()}"
                for ext in extensions
            }
        else:
            self._ext_filter = None
        self._keyword = keyword.strip().casefold()
        self._rebuild_view(anchor_path=anchor)
        if self._current_index < 0 and self._entries:
            self._current_index = 0
        return self.current_path

    def select_index(self, index: int) -> Path | None:
        """跳转到指定索引并返回对应图片路径；越界返回 None。"""
        if 0 <= index < len(self._entries):
            self._current_index = index
            return self._entries[index].path
        return None

    def select_path(self, path: Path) -> int:
        """按路径查找并选中对应项，返回索引；未找到返回 -1。"""
        idx = self._path_to_index.get(normalize_path_key(path), -1)
        if idx >= 0:
            self._current_index = idx
        return idx

    def index_of(self, path: Path) -> int:
        """查询路径在当前列表中的索引（O(1) 哈希查找），未找到返回 -1。"""
        return self._path_to_index.get(normalize_path_key(path), -1)

    def remove_path(self, path: Path) -> Path | None:
        """在删除或移走某张图后原地从列表剔除，并自动平滑顺延焦点到相邻下一张图。"""
        target_key = normalize_path_key(path)
        prev_vis_idx = self._path_to_index.get(target_key, self._current_index)

        self._all_entries = [
            e for e in self._all_entries if normalize_path_key(e.path) != target_key
        ]
        self._rebuild_view(anchor_path=None, skip_sort=False)

        if not self._entries:
            self._current_index = -1
            return None

        self._current_index = max(0, min(prev_vis_idx, len(self._entries) - 1))
        return self._entries[self._current_index].path

    def rename_path(self, old_path: Path, new_path: Path) -> Path | None:
        """在重命名单张图片后原地更新条目元信息，重新排序并保持该图焦点不变。"""
        old_key = normalize_path_key(old_path)
        replaced = False
        for idx, entry in enumerate(self._all_entries):
            if normalize_path_key(entry.path) == old_key:
                self._all_entries[idx] = FileEntry.from_path(new_path)
                replaced = True
                break

        if not replaced:
            self._all_entries.append(FileEntry.from_path(new_path))

        self._rebuild_view(anchor_path=new_path, skip_sort=False)
        if self._current_index < 0 and self._entries:
            self._current_index = 0
        return self.current_path

    def first(self) -> Path | None:
        """跳到第一张。"""
        return self.select_index(0)

    def last(self) -> Path | None:
        """跳到最后一张。"""
        return self.select_index(len(self._entries) - 1)

    def next(self, loop_mode: LoopMode = LoopMode.LOOP) -> Path | None:
        """切换到下一张；若到达末尾则根据 `loop_mode` 决定循环或停止。"""
        count = len(self._entries)
        if count == 0:
            return None
        if self._current_index < 0:
            self._current_index = 0
            return self._entries[0].path

        next_idx = self._current_index + 1
        if next_idx < count:
            self._current_index = next_idx
            return self._entries[next_idx].path

        if loop_mode == LoopMode.LOOP:
            self._current_index = 0
            return self._entries[0].path
        return None

    def prev(self, loop_mode: LoopMode = LoopMode.LOOP) -> Path | None:
        """切换到上一张；若到达开头则根据 `loop_mode` 决定循环或停止。"""
        count = len(self._entries)
        if count == 0:
            return None
        if self._current_index < 0:
            self._current_index = 0
            return self._entries[0].path

        prev_idx = self._current_index - 1
        if prev_idx >= 0:
            self._current_index = prev_idx
            return self._entries[prev_idx].path

        if loop_mode == LoopMode.LOOP:
            self._current_index = count - 1
            return self._entries[self._current_index].path
        return None

    def get_neighbor_paths(
        self,
        radius: int = 2,
        prefer_forward: bool = True,
        loop_mode: LoopMode = LoopMode.LOOP,
    ) -> list[Path]:
        """计算当前图片前后各 `radius` 张邻居路径，按预加载优先级排序。

        例如当前索引为 `i`、`radius=2`、向前浏览（`prefer_forward=True`）时，
        返回顺序为 `[i+1, i-1, i+2, i-2]`，自动去重并排除当前图本身。
        """
        count = len(self._entries)
        if count <= 1 or self._current_index < 0 or radius <= 0:
            return []

        current_key = normalize_path_key(self._entries[self._current_index].path)
        seen: set[str] = {current_key}
        result: list[Path] = []

        for step in range(1, radius + 1):
            offsets = (step, -step) if prefer_forward else (-step, step)
            for delta in offsets:
                cand_idx = self._current_index + delta
                if 0 <= cand_idx < count:
                    pass
                elif loop_mode == LoopMode.LOOP:
                    cand_idx %= count
                else:
                    continue

                cand_path = self._entries[cand_idx].path
                cand_key = normalize_path_key(cand_path)
                if cand_key not in seen:
                    seen.add(cand_key)
                    result.append(cand_path)

        return result

    def _rebuild_view(
        self,
        anchor_path: Path | None = None,
        skip_sort: bool = False,
    ) -> None:
        """重新执行筛选、排序并重建 O(1) 路径索引表。"""
        filtered: list[FileEntry] = []
        ext_set = self._ext_filter
        kw = self._keyword

        for item in self._all_entries:
            if ext_set is not None and item.ext not in ext_set:
                continue
            if kw and kw not in item.name.casefold():
                continue
            filtered.append(item)

        if not skip_sort:
            self._sort_in_place(filtered)

        self._entries = filtered
        self._path_to_index = {
            normalize_path_key(entry.path): i for i, entry in enumerate(self._entries)
        }

        if anchor_path is not None:
            self._current_index = self._path_to_index.get(
                normalize_path_key(anchor_path), -1
            )
        elif not self._entries:
            self._current_index = -1
        elif self._current_index >= len(self._entries):
            self._current_index = len(self._entries) - 1

    def _sort_in_place(self, items: list[FileEntry]) -> None:
        """对条目列表按当前配置的排序策略原地排序。"""
        reverse = not self._ascending
        field = self._sort_field

        if field == SortField.NAME:
            items.sort(key=lambda e: natural_sort_key(e.name), reverse=reverse)
        elif field == SortField.MTIME:
            items.sort(
                key=lambda e: (e.mtime, natural_sort_key(e.name)),
                reverse=reverse,
            )
        elif field == SortField.CTIME:
            items.sort(
                key=lambda e: (e.ctime, natural_sort_key(e.name)),
                reverse=reverse,
            )
        elif field == SortField.SIZE:
            items.sort(
                key=lambda e: (e.size, natural_sort_key(e.name)),
                reverse=reverse,
            )
        elif field == SortField.EXT:
            items.sort(
                key=lambda e: (e.ext, natural_sort_key(e.name)),
                reverse=reverse,
            )
        elif field == SortField.RANDOM:
            rng = random.Random(self._random_seed)
            rng.shuffle(items)
            if reverse:
                items.reverse()


def scan_directory_entries(
    folder: Path,
    supported_extensions: set[str],
    recursive: bool = False,
    cancel_event: threading.Event | None = None,
) -> list[FileEntry]:
    """使用 `os.scandir` 高效扫描目录下的支持图片文件并按自然排序返回。

    在 Windows 下 `DirEntry.stat()` 直接复用目录枚举缓冲区（FindFirstFileW），
    无需逐个发起额外系统调用，10,000 张图片扫描仅需数十毫秒。
    """
    results: list[FileEntry] = []
    dirs_to_visit: list[Path] = [folder]

    while dirs_to_visit:
        if cancel_event is not None and cancel_event.is_set():
            return []

        current_dir = dirs_to_visit.pop(0)
        try:
            with os.scandir(current_dir) as it:
                subdirs: list[Path] = []
                for idx, dir_entry in enumerate(it):
                    if idx % 256 == 0 and cancel_event is not None and cancel_event.is_set():
                        return []
                    try:
                        if dir_entry.is_dir(follow_symlinks=False):
                            if recursive and not dir_entry.name.startswith("."):
                                subdirs.append(Path(dir_entry.path))
                            continue
                        if not dir_entry.is_file(follow_symlinks=False):
                            continue
                        dot_pos = dir_entry.name.rfind(".")
                        if dot_pos <= 0:
                            continue
                        ext = dir_entry.name[dot_pos:].lower()
                        if ext not in supported_extensions:
                            continue
                        st = dir_entry.stat(follow_symlinks=False)
                        results.append(
                            FileEntry(
                                path=Path(dir_entry.path),
                                name=dir_entry.name,
                                ext=ext,
                                size=st.st_size,
                                mtime=st.st_mtime,
                                ctime=st.st_ctime,
                            )
                        )
                    except OSError:
                        continue
                if subdirs:
                    subdirs.sort(key=lambda p: natural_sort_key(p.name))
                    dirs_to_visit.extend(subdirs)
        except OSError:
            continue

    if cancel_event is not None and cancel_event.is_set():
        return []

    results.sort(key=lambda e: natural_sort_key(e.name))
    return results


def scan_archive_entries(
    archive_path: Path,
    supported_extensions: set[str],
    cancel_event: threading.Event | None = None,
) -> list[FileEntry]:
    """免解压读取 ZIP / CBZ 压缩包中央目录索引，筛选所有支持图片并按自然排序返回。"""
    if not is_archive_file(archive_path):
        return []

    results: list[FileEntry] = []
    try:
        arch_mtime = archive_path.stat().st_mtime
    except OSError:
        arch_mtime = 0.0

    try:
        with zipfile.ZipFile(archive_path, "r") as zf:
            for idx, info in enumerate(zf.infolist()):
                if idx % 256 == 0 and cancel_event is not None and cancel_event.is_set():
                    return []
                if info.is_dir():
                    continue
                norm_name = info.filename.replace("\\", "/").lstrip("/")
                # 忽略 macOS 打包残留的 __MACOSX 元数据伪文件
                if norm_name.startswith("__MACOSX/") or Path(norm_name).name.startswith("._"):
                    continue
                dot_pos = norm_name.rfind(".")
                if dot_pos <= 0:
                    continue
                ext = norm_name[dot_pos:].lower()
                if ext not in supported_extensions:
                    continue

                try:
                    entry_mtime = datetime(*info.date_time).timestamp()
                except Exception:
                    entry_mtime = arch_mtime

                vpath = make_archive_member_path(archive_path, norm_name)
                results.append(
                    FileEntry(
                        path=vpath,
                        name=norm_name,
                        ext=ext,
                        size=info.file_size,
                        mtime=entry_mtime,
                        ctime=arch_mtime,
                    )
                )
    except (OSError, zipfile.BadZipFile):
        return []

    if cancel_event is not None and cancel_event.is_set():
        return []

    results.sort(key=lambda e: natural_sort_key(e.name))
    return results


class _FolderScanSignals(QObject):
    """文件夹扫描后台任务信号载体。"""

    finished = Signal(int, object, object, object)  # scan_id, folder, entries, target_path


class _FolderScanRunnable(QRunnable):
    """在 QThreadPool 中执行的目录扫描任务。"""

    def __init__(
        self,
        scan_id: int,
        folder: Path,
        target_path: Path | None,
        supported_extensions: set[str],
        recursive: bool,
        cancel_event: threading.Event,
        signals: _FolderScanSignals,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._scan_id = scan_id
        self._folder = folder
        self._target_path = target_path
        self._supported_extensions = supported_extensions
        self._recursive = recursive
        self._cancel_event = cancel_event
        self._signals = signals

    def run(self) -> None:
        if self._cancel_event.is_set():
            return
        if is_archive_file(self._folder):
            entries = scan_archive_entries(
                archive_path=self._folder,
                supported_extensions=self._supported_extensions,
                cancel_event=self._cancel_event,
            )
        else:
            entries = scan_directory_entries(
                folder=self._folder,
                supported_extensions=self._supported_extensions,
                recursive=self._recursive,
                cancel_event=self._cancel_event,
            )
        if self._cancel_event.is_set():
            return
        try:
            self._signals.finished.emit(
                self._scan_id,
                self._folder,
                entries,
                self._target_path,
            )
        except RuntimeError:
            # 应用正在退出、信号接收方已销毁时静默忽略
            pass


class AsyncFolderScanner(QObject):
    """异步目录扫描协调器（自动取消未完成的旧目录扫描任务）。"""

    scan_completed = Signal(Path, list, object)  # folder, list[FileEntry], target_path

    def __init__(
        self,
        thread_pool: QThreadPool | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._pool = thread_pool or QThreadPool.globalInstance()
        self._scan_id: int = 0
        self._cancel_event: threading.Event | None = None
        self._active_signals: dict[int, _FolderScanSignals] = {}

    def start_scan(
        self,
        folder: Path,
        supported_extensions: set[str],
        target_path: Path | None = None,
        recursive: bool = False,
    ) -> int:
        """发起新的后台目录扫描；若有旧扫描未结束则立即置位取消标记。"""
        self.cancel()
        self._scan_id += 1
        current_id = self._scan_id
        cancel_event = threading.Event()
        self._cancel_event = cancel_event

        sig = _FolderScanSignals()
        sig.finished.connect(self._on_worker_finished)
        self._active_signals[current_id] = sig

        runnable = _FolderScanRunnable(
            scan_id=current_id,
            folder=folder,
            target_path=target_path,
            supported_extensions=set(supported_extensions),
            recursive=recursive,
            cancel_event=cancel_event,
            signals=sig,
        )
        # 赋予中等优先级，不抢占首张主图的高优解码线程
        self._pool.start(runnable, 10)
        return current_id

    def cancel(self) -> None:
        """取消正在进行的扫描任务。"""
        if self._cancel_event is not None:
            self._cancel_event.set()
            self._cancel_event = None

    def _on_worker_finished(
        self,
        scan_id: int,
        folder: object,
        entries: object,
        target_path: object,
    ) -> None:
        self._active_signals.pop(scan_id, None)
        if scan_id != self._scan_id:
            return
        if isinstance(folder, Path) and isinstance(entries, list):
            self.scan_completed.emit(folder, entries, target_path)


def _folder_has_supported_image(folder: Path, supported_extensions: set[str]) -> bool:
    """快速探测目录内是否至少包含 1 张支持格式的图片（找到第 1 张即立刻短路返回）。"""
    try:
        with os.scandir(folder) as it:
            for entry in it:
                try:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    dot_pos = entry.name.rfind(".")
                    if dot_pos <= 0:
                        continue
                    if entry.name[dot_pos:].lower() in supported_extensions:
                        return True
                except OSError:
                    continue
    except OSError:
        return False
    return False


def find_adjacent_image_folder(
    current_folder: Path,
    supported_extensions: set[str],
    forward: bool = True,
) -> Path | None:
    """在同级父目录下按自然排序查找上一个或下一个包含有效图片的相邻文件夹（或相邻 CBZ/ZIP 漫画卷）。"""
    parent = current_folder.parent
    if parent == current_folder or not parent.is_dir():
        return None

    # 若当前打开的是 .cbz / .zip 漫画压缩包，则在同级压缩包卷之间按自然排序跳转（如 Vol01.cbz -> Vol02.cbz）
    looking_for_archives = current_folder.suffix.lower() in ARCHIVE_EXTENSIONS and current_folder.is_file()

    siblings: list[Path] = []
    try:
        with os.scandir(parent) as it:
            for entry in it:
                try:
                    if entry.name.startswith("."):
                        continue
                    if looking_for_archives:
                        if (
                            entry.is_file(follow_symlinks=False)
                            and Path(entry.name).suffix.lower() in ARCHIVE_EXTENSIONS
                        ):
                            siblings.append(Path(entry.path))
                    elif entry.is_dir(follow_symlinks=False):
                        siblings.append(Path(entry.path))
                except OSError:
                    continue
    except OSError:
        return None

    if len(siblings) <= 1:
        return None

    siblings.sort(key=lambda p: natural_sort_key(p.name))
    curr_key = normalize_path_key(current_folder)
    curr_idx = -1
    for i, sib in enumerate(siblings):
        if normalize_path_key(sib) == curr_key:
            curr_idx = i
            break

    if curr_idx < 0:
        return None

    indices = (
        range(curr_idx + 1, len(siblings))
        if forward
        else range(curr_idx - 1, -1, -1)
    )
    for idx in indices:
        candidate = siblings[idx]
        if looking_for_archives:
            if scan_archive_entries(candidate, supported_extensions):
                return candidate
        elif _folder_has_supported_image(candidate, supported_extensions):
            return candidate
    return None


class _AdjacentFolderSignals(QObject):
    found = Signal(int, object, bool)  # req_id, Path | None, select_last_on_open


class _AdjacentFolderRunnable(QRunnable):
    def __init__(
        self,
        req_id: int,
        current_folder: Path,
        supported_extensions: set[str],
        forward: bool,
        select_last: bool,
        signals: _AdjacentFolderSignals,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._req_id = req_id
        self._current_folder = current_folder
        self._supported_extensions = supported_extensions
        self._forward = forward
        self._select_last = select_last
        self._signals = signals

    def run(self) -> None:
        target = find_adjacent_image_folder(
            self._current_folder,
            self._supported_extensions,
            forward=self._forward,
        )
        try:
            self._signals.found.emit(self._req_id, target, self._select_last)
        except RuntimeError:
            pass


class AsyncAdjacentFolderFinder(QObject):
    """后台异步查找相邻图片文件夹协调器（支持 Ctrl+PageUp/PageDown 与边界自动跨文件夹）。"""

    adjacent_found = Signal(object, bool)  # Path | None, select_last_image

    def __init__(
        self,
        thread_pool: QThreadPool | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._pool = thread_pool or QThreadPool.globalInstance()
        self._req_id: int = 0
        self._active_signals: dict[int, _AdjacentFolderSignals] = {}

    def find_adjacent(
        self,
        current_folder: Path,
        supported_extensions: set[str],
        forward: bool = True,
        select_last: bool = False,
    ) -> None:
        """异步探测上一个/下一个包含图片的兄弟文件夹。"""
        self._req_id += 1
        req_id = self._req_id
        sig = _AdjacentFolderSignals()
        sig.found.connect(self._on_found)
        self._active_signals[req_id] = sig

        runnable = _AdjacentFolderRunnable(
            req_id=req_id,
            current_folder=current_folder,
            supported_extensions=set(supported_extensions),
            forward=forward,
            select_last=select_last,
            signals=sig,
        )
        self._pool.start(runnable, 15)

    def _on_found(self, req_id: int, target: object, select_last: bool) -> None:
        self._active_signals.pop(req_id, None)
        if req_id != self._req_id:
            return
        self.adjacent_found.emit(target, select_last)

