"""缩略图后台线程池生成与两级缓存（L1 内存 LRU + L2 磁盘分片缓存）模块。

性能设计要点：
1. 缓存键严格按 `规范化路径 + 修改时间(mtime) + 文件大小(size) + 目标尺寸(max_edge)` 计算 SHA-256，
   原图一旦被替换或修改自动失效，未变动时跨会话秒级命中磁盘缓存。
2. L2 磁盘缓存按哈希前两位分 256 个子目录（`00`~`ff`）存储，带透明通道存 PNG、不透明存高质量 JPEG，
   并采用临时文件 + `os.replace` 原子落盘，彻底杜绝多线程并发读写半截文件。
3. 可见窗口动态队列（Visible-Window Queue）：列表高速滚动时直接覆盖待处理窗口队列，
   绝不向线程池堆积成千上万个过期任务，松开滚动条瞬间优先解码当前视口内的缩略图。
"""

from __future__ import annotations

import hashlib
import os
import threading
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QObject, QRunnable, QSize, Qt, QThreadPool, Signal
from PySide6.QtGui import QImage, QImageIOHandler, QImageReader

from kantu.app.config import RawDisplayMode, get_default_thumbnail_cache_dir
from kantu.core.archive import is_archive_member_path, read_archive_member_bytes
from kantu.core.cache import LRUMemoryCache
from kantu.core.image_loader import (
    RAW_DECODER_VERSION,
    RawDecodeOptions,
    decode_image_file,
    is_raw_path,
)
from kantu.core.playlist import FileEntry, normalize_path_key


def make_thumbnail_cache_key(
    path: Path,
    mtime: float,
    file_size: int,
    max_edge: int,
    *,
    raw_thumb_use_libraw: bool = False,
    raw_options: RawDecodeOptions | None = None,
    decoder_version: str = RAW_DECODER_VERSION,
) -> str:
    """按 `路径 + 修改时间 + 文件大小 + 缩略图边长`（RAW 附加 `解码器版本 + RAW 缩略图模式`）生成 SHA-256 缓存键。"""
    norm_path = normalize_path_key(path)
    base_str = f"{norm_path}|{mtime:.6f}|{file_size}|{max_edge}"
    if is_raw_path(path):
        opts = raw_options or RawDecodeOptions()
        if raw_thumb_use_libraw and opts.display_mode == RawDisplayMode.LIBRAW:
            ab_flag = 1 if opts.auto_bright else 0
            raw_tag = (
                f"{decoder_version}:libraw"
                f":wb={opts.white_balance.value}:ab={ab_flag}"
            )
        else:
            raw_tag = f"{decoder_version}:embedded"
        base_str = f"{base_str}|{raw_tag}"
    return hashlib.sha256(base_str.encode("utf-8", errors="replace")).hexdigest()


def _swaps_dimensions(transform: QImageIOHandler.Transformation) -> bool:
    return bool(transform & QImageIOHandler.Transformation.TransformationRotate90)


def _compute_thumb_size(width: int, height: int, max_edge: int) -> tuple[int, int]:
    if width <= 0 or height <= 0:
        return (max_edge, max_edge)
    longest = max(width, height)
    if longest <= max_edge:
        return (width, height)
    ratio = max_edge / float(longest)
    return (max(1, round(width * ratio)), max(1, round(height * ratio)))


def generate_thumbnail_image(
    entry: FileEntry,
    max_edge: int = 120,
    cancel_check: threading.Event | None = None,
    raw_thumb_use_libraw: bool = False,
    raw_options: RawDecodeOptions | None = None,
) -> QImage | None:
    """在后台线程生成单张缩略图 `QImage`（绝不触碰 `QPixmap`）。"""
    if cancel_check is not None and cancel_check.is_set():
        return None

    path = entry.path
    ext = entry.ext.lower()
    is_raw = is_raw_path(path)

    # 快速通道（跳过 SVG/PSD/TGA/HEIF 以及所有相机 RAW，防止 Qt TIFF 插件误读 RAW 子 IFD）
    if (not is_raw) and ext not in (".svg", ".svgz", ".psd", ".tga", ".heic", ".heif", ".avif", ".hif"):
        qba_holder: QByteArray | None = None
        qbuf_holder: QBuffer | None = None
        if is_archive_member_path(path):
            try:
                raw_data, _, _ = read_archive_member_bytes(path)
                qba_holder = QByteArray(raw_data)
                qbuf_holder = QBuffer(qba_holder)
                qbuf_holder.open(QIODevice.OpenModeFlag.ReadOnly)
                reader = QImageReader(qbuf_holder)
            except Exception:
                reader = QImageReader()
        else:
            reader = QImageReader(str(path))

        reader.setAutoTransform(True)
        if reader.canRead():
            raw_size = reader.size()
            transform = reader.transformation()
            if raw_size.isValid() and raw_size.width() > 0 and raw_size.height() > 0:
                if _swaps_dimensions(transform):
                    orig_w, orig_h = raw_size.height(), raw_size.width()
                else:
                    orig_w, orig_h = raw_size.width(), raw_size.height()
                tw, th = _compute_thumb_size(orig_w, orig_h, max_edge)
                reader.setScaledSize(QSize(tw, th))

            if cancel_check is not None and cancel_check.is_set():
                return None

            qimg = reader.read()
            if not qimg.isNull():
                if max(qimg.width(), qimg.height()) > max_edge:
                    qimg = qimg.scaled(
                        max_edge,
                        max_edge,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                return qimg

    if cancel_check is not None and cancel_check.is_set():
        return None

    # 通用回退通道：复用统一解码器（RAW 默认用内嵌预览极速出图，勾选“缩略图也使用真实解码”时走 LibRaw）
    effective_raw_opts: RawDecodeOptions | None = raw_options
    if is_raw:
        opts = raw_options or RawDecodeOptions()
        if raw_thumb_use_libraw and opts.display_mode == RawDisplayMode.LIBRAW:
            effective_raw_opts = opts
        else:
            effective_raw_opts = RawDecodeOptions(display_mode=RawDisplayMode.EMBEDDED)

    decoded = decode_image_file(
        path=path,
        cancel_check=(cancel_check.is_set if cancel_check is not None else None),
        max_preview_dim=max(256, max_edge * 2),
        raw_options=effective_raw_opts,
        raw_full_size=False,
    )
    if decoded.image.isNull():
        return None

    qimg = decoded.image
    if max(qimg.width(), qimg.height()) > max_edge:
        qimg = qimg.scaled(
            max_edge,
            max_edge,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    return qimg


class ThumbnailDiskCache:
    """分片式磁盘缩略图缓存管理器（线程安全，原子落盘，支持容量上限淘汰）。"""

    def __init__(
        self,
        cache_dir: Path | None = None,
        max_bytes: int = 512 * 1024 * 1024,
    ) -> None:
        self._cache_dir: Path = cache_dir or get_default_thumbnail_cache_dir()
        self._max_bytes: int = max(16 * 1024 * 1024, int(max_bytes))
        self._lock = threading.Lock()

    @property
    def cache_dir(self) -> Path:
        """磁盘缓存根目录。"""
        return self._cache_dir

    @property
    def max_bytes(self) -> int:
        """磁盘缓存容量上限（字节）。"""
        return self._max_bytes

    def set_cache_dir(self, new_dir: Path) -> None:
        with self._lock:
            self._cache_dir = new_dir

    def set_max_bytes(self, new_max_bytes: int) -> None:
        with self._lock:
            self._max_bytes = max(16 * 1024 * 1024, int(new_max_bytes))

    def get(self, cache_key: str) -> QImage | None:
        """从磁盘读取已缓存的缩略图；未命中或损坏返回 None。"""
        bucket = self._cache_dir / cache_key[:2]
        for suffix in (".jpg", ".png"):
            candidate = bucket / f"{cache_key}{suffix}"
            if not candidate.is_file():
                continue
            reader = QImageReader(str(candidate))
            img = reader.read()
            if not img.isNull():
                return img
            # 若缓存文件意外损坏则清理
            try:
                candidate.unlink(missing_ok=True)
            except OSError:
                pass
        return None

    def put(self, cache_key: str, image: QImage) -> Path | None:
        """将缩略图原子写入磁盘缓存（带 Alpha 存 PNG，不透明存 JPEG）。"""
        if image.isNull():
            return None

        has_alpha = image.hasAlphaChannel()
        ext = ".png" if has_alpha else ".jpg"
        fmt = "PNG" if has_alpha else "JPG"
        quality = -1 if has_alpha else 85

        bucket = self._cache_dir / cache_key[:2]
        target = bucket / f"{cache_key}{ext}"
        if target.is_file():
            return target

        tmp_name = f".{cache_key}.{os.getpid()}.{threading.get_ident()}.tmp{ext}"
        tmp_path = bucket / tmp_name
        try:
            bucket.mkdir(parents=True, exist_ok=True)
            ok = image.save(str(tmp_path), fmt, quality)
            if not ok:
                tmp_path.unlink(missing_ok=True)
                return None
            os.replace(tmp_path, target)
            return target
        except OSError:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            return None

    def prune_to_limit(self, override_max_bytes: int | None = None) -> int:
        """扫描缓存目录并在超出上限时按修改时间从旧到新清理，返回删除的文件数。"""
        limit = override_max_bytes if override_max_bytes is not None else self._max_bytes
        if not self._cache_dir.is_dir():
            return 0

        files_info: list[tuple[float, int, Path]] = []
        total_bytes = 0

        try:
            with os.scandir(self._cache_dir) as root_it:
                for sub in root_it:
                    if not sub.is_dir(follow_symlinks=False):
                        continue
                    try:
                        with os.scandir(sub.path) as sub_it:
                            for f in sub_it:
                                if not f.is_file(follow_symlinks=False) or f.name.startswith("."):
                                    continue
                                st = f.stat(follow_symlinks=False)
                                total_bytes += st.st_size
                                files_info.append((st.st_mtime, st.st_size, Path(f.path)))
                    except OSError:
                        continue
        except OSError:
            return 0

        if total_bytes <= limit:
            return 0

        # 回落到上限的 88% 水位线，避免每次写入都频繁触发清理
        target_bytes = int(limit * 0.88)
        files_info.sort(key=lambda item: item[0])

        removed = 0
        for _, size, fpath in files_info:
            if total_bytes <= target_bytes:
                break
            try:
                fpath.unlink(missing_ok=True)
                total_bytes -= size
                removed += 1
            except OSError:
                continue
        return removed

    def clear(self) -> int:
        """清空全部磁盘缓存缩略图文件，返回清理的文件数。"""
        return self.prune_to_limit(override_max_bytes=0)


@dataclass(frozen=True, slots=True)
class _ThumbTaskItem:
    """单个可见项缩略图请求描述。"""

    entry: FileEntry
    path_key: str
    cache_key: str
    max_edge: int
    raw_thumb_use_libraw: bool
    raw_options: RawDecodeOptions


class _ThumbWorkerSignals(QObject):
    """缩略图后台线程回传信号载体。"""

    ready = Signal(str, str, QImage)  # path_key, cache_key, thumbnail_qimage


class _ThumbPumpRunnable(QRunnable):
    """从共享可见窗口队列持续消费任务的工作单元。"""

    def __init__(self, provider: AsyncThumbnailProvider) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._provider = provider

    def run(self) -> None:
        self._provider._worker_loop()


class _DiskPruneRunnable(QRunnable):
    """低优先级后台磁盘容量淘汰任务。"""

    def __init__(self, disk_cache: ThumbnailDiskCache) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._disk_cache = disk_cache

    def run(self) -> None:
        self._disk_cache.prune_to_limit()


class AsyncThumbnailProvider(QObject):
    """可见区域缩略图异步加载调度器（L1 内存 LRU + L2 磁盘缓存 + 动态窗口队列）。"""

    thumbnail_ready = Signal(str, QImage)  # path_key (normalize_path_key), QImage

    def __init__(
        self,
        thumb_size: int = 120,
        cache_dir: Path | None = None,
        disk_limit_mb: int = 512,
        ram_limit_mb: int = 48,
        raw_thumb_use_libraw: bool = False,
        raw_options: RawDecodeOptions | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._thumb_size: int = max(64, min(320, thumb_size))
        self._raw_thumb_use_libraw: bool = raw_thumb_use_libraw
        self._raw_options: RawDecodeOptions = raw_options or RawDecodeOptions()
        self._l1_cache: LRUMemoryCache[str, QImage] = LRUMemoryCache(
            max_bytes=max(16, ram_limit_mb) * 1024 * 1024
        )
        self._disk_cache = ThumbnailDiskCache(
            cache_dir=cache_dir,
            max_bytes=max(64, disk_limit_mb) * 1024 * 1024,
        )

        self._pool = QThreadPool(self)
        cpu_count = os.cpu_count() or 4
        self._max_workers: int = max(2, min(4, cpu_count))
        self._pool.setMaxThreadCount(self._max_workers)

        self._queue_lock = threading.Lock()
        self._pending_queue: deque[_ThumbTaskItem] = deque()
        self._in_flight: set[str] = set()
        self._active_workers: int = 0
        self._disk_writes_since_prune: int = 0
        self._prune_running: bool = False
        self._stop_event = threading.Event()

        self._signals = _ThumbWorkerSignals()
        self._signals.ready.connect(self._on_worker_thumb_ready)

    @property
    def thumb_size(self) -> int:
        """当前缩略图目标长边像素尺寸。"""
        return self._thumb_size

    @property
    def disk_cache(self) -> ThumbnailDiskCache:
        """底层磁盘缓存实例。"""
        return self._disk_cache

    def set_thumb_size(self, thumb_size: int) -> None:
        """动态更新缩略图长边尺寸。"""
        self._thumb_size = max(64, min(320, int(thumb_size)))

    def set_raw_options(
        self,
        raw_options: RawDecodeOptions,
        raw_thumb_use_libraw: bool,
    ) -> None:
        """更新 RAW 缩略图解码策略（切换后将产生新缓存键并重新加载可见缩略图）。"""
        self._raw_options = raw_options
        self._raw_thumb_use_libraw = raw_thumb_use_libraw

    def make_key_for_entry(self, entry: FileEntry) -> str:
        """计算某个 `FileEntry` 在当前尺寸与 RAW 缩略图策略下的缓存键。"""
        return make_thumbnail_cache_key(
            entry.path,
            entry.mtime,
            entry.size,
            self._thumb_size,
            raw_thumb_use_libraw=self._raw_thumb_use_libraw,
            raw_options=self._raw_options,
        )

    def get_cached_memory(self, entry: FileEntry) -> QImage | None:
        """仅查询 L1 内存缓存（供 `QListView` 绘制委托 0ms 无阻塞读取，绝不触发磁盘 I/O）。"""
        key = self.make_key_for_entry(entry)
        return self._l1_cache.get(key)

    def request_visible_entries(self, visible_entries: list[FileEntry]) -> None:
        """更新当前视口可见条目列表，立即丢弃已滚出屏幕的旧排队请求并唤醒工作线程。"""
        if self._stop_event.is_set():
            return

        new_items: list[_ThumbTaskItem] = []
        for entry in visible_entries:
            ckey = self.make_key_for_entry(entry)
            if self._l1_cache.contains(ckey):
                continue
            new_items.append(
                _ThumbTaskItem(
                    entry=entry,
                    path_key=normalize_path_key(entry.path),
                    cache_key=ckey,
                    max_edge=self._thumb_size,
                    raw_thumb_use_libraw=self._raw_thumb_use_libraw,
                    raw_options=self._raw_options,
                )
            )

        workers_to_spawn = 0
        with self._queue_lock:
            self._pending_queue.clear()
            for item in new_items:
                if item.cache_key not in self._in_flight:
                    self._pending_queue.append(item)

            needed = min(len(self._pending_queue), self._max_workers - self._active_workers)
            if needed > 0:
                self._active_workers += needed
                workers_to_spawn = needed

        for _ in range(workers_to_spawn):
            self._pool.start(_ThumbPumpRunnable(self))

    def shutdown(self) -> None:
        """关闭应用时清空待办队列并安全等待后台缩略图线程退出。"""
        self._stop_event.set()
        with self._queue_lock:
            self._pending_queue.clear()
        self._pool.clear()
        self._pool.waitForDone(1500)

    def _worker_loop(self) -> None:
        """后台工作线程循环：依次弹出当前可见项，优先查 L2 磁盘缓存，未命中则解码并回写。"""
        try:
            while not self._stop_event.is_set():
                with self._queue_lock:
                    if not self._pending_queue:
                        return
                    task = self._pending_queue.popleft()
                    if task.cache_key in self._in_flight:
                        continue
                    self._in_flight.add(task.cache_key)

                try:
                    if self._l1_cache.contains(task.cache_key):
                        continue

                    # 1. 先查 L2 磁盘缓存
                    img = self._disk_cache.get(task.cache_key)
                    wrote_to_disk = False

                    # 2. 未命中磁盘缓存则在后台生成并原子写入磁盘
                    if img is None and not self._stop_event.is_set():
                        img = generate_thumbnail_image(
                            entry=task.entry,
                            max_edge=task.max_edge,
                            cancel_check=self._stop_event,
                            raw_thumb_use_libraw=task.raw_thumb_use_libraw,
                            raw_options=task.raw_options,
                        )
                        if img is not None and not img.isNull() and not self._stop_event.is_set():
                            self._disk_cache.put(task.cache_key, img)
                            wrote_to_disk = True

                    if img is not None and not img.isNull() and not self._stop_event.is_set():
                        byte_sz = max(1, int(img.sizeInBytes()))
                        self._l1_cache.put(task.cache_key, img, byte_sz)
                        try:
                            self._signals.ready.emit(task.path_key, task.cache_key, img)
                        except RuntimeError:
                            return

                    if wrote_to_disk:
                        self._maybe_schedule_prune()
                finally:
                    with self._queue_lock:
                        self._in_flight.discard(task.cache_key)
        finally:
            with self._queue_lock:
                self._active_workers = max(0, self._active_workers - 1)

    def _maybe_schedule_prune(self) -> None:
        should_prune = False
        with self._queue_lock:
            self._disk_writes_since_prune += 1
            if self._disk_writes_since_prune >= 150 and not self._prune_running:
                self._disk_writes_since_prune = 0
                self._prune_running = True
                should_prune = True

        if should_prune and not self._stop_event.is_set():
            self._pool.start(_DiskPruneRunnable(self._disk_cache), -10)
            with self._queue_lock:
                self._prune_running = False

    def _on_worker_thumb_ready(
        self,
        path_key: str,
        _cache_key: str,
        image: QImage,
    ) -> None:
        if not self._stop_event.is_set() and not image.isNull():
            self.thumbnail_ready.emit(path_key, image)
