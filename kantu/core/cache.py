"""按内存字节上限控制的线程安全 LRU 缓存模块。

用于缓存已解码的 `DecodedImage`（如默认 512MB 上限），支持后台预加载线程与 UI 主线程并发读写。
阶段三扩展：`DecodedImage` 支持携带动图多帧 `frames`、帧延时 `frame_durations_ms`、多页 TIFF 页码与色彩模式，
并精确汇总所有动图帧的总内存字节数纳入 LRU 淘汰控制。
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Generic, TypeVar

from PySide6.QtGui import QImage

K = TypeVar("K")
V = TypeVar("V")


@dataclass(frozen=True, slots=True)
class CacheStats:
    """缓存运行指标快照。"""

    item_count: int
    used_bytes: int
    max_bytes: int
    hits: int
    misses: int


@dataclass(slots=True)
class DecodedImage:
    """统一图像解码结果载体（可在工作线程与 UI 线程间安全传递）。"""

    path: Path
    image: QImage
    original_width: int
    original_height: int
    file_size: int
    format_name: str
    color_mode: str = "RGB"
    is_downsampled: bool = False
    is_animated: bool = False
    frames: list[QImage] | None = None
    frame_durations_ms: list[int] | None = None
    page_count: int = 1
    page_index: int = 0
    raw_source_label: str = ""
    icc_profile_name: str = ""
    is_raw_placeholder: bool = False
    can_upgrade_full_raw: bool = False
    error: str | None = None

    @property
    def is_valid(self) -> bool:
        """图像是否成功解码（无错误且像素非空）。"""
        return self.error is None and not self.image.isNull()

    @property
    def frame_count(self) -> int:
        """返回动图总帧数（静态图返回 1）。"""
        if self.is_animated and self.frames:
            return len(self.frames)
        return 1

    @property
    def is_multipage(self) -> bool:
        """是否为多页静态文档（如多页 TIFF，区别于自动循环播放的动图）。"""
        return (not self.is_animated) and self.page_count > 1

    @property
    def byte_size(self) -> int:
        """返回该解码结果占用的总内存字节数（动图精确累加全部帧字节开销）。"""
        if self.frames:
            total = sum(max(1, int(f.sizeInBytes())) for f in self.frames if not f.isNull())
            if total > 0:
                return total
        if self.image.isNull():
            return 1024
        raw_bytes = int(self.image.sizeInBytes())
        if raw_bytes > 0:
            return raw_bytes
        return max(1, self.image.width() * self.image.height() * 4)


@dataclass(slots=True)
class _CacheNode(Generic[V]):
    """LRU 内部存储节点，记录值及其精确字节开销。"""

    value: V
    byte_size: int


class LRUMemoryCache(Generic[K, V]):
    """按字节容量上限淘汰的线程安全 LRU 内存缓存。"""

    def __init__(self, max_bytes: int = 512 * 1024 * 1024) -> None:
        if max_bytes <= 0:
            raise ValueError("max_bytes 必须为正整数")
        self._max_bytes: int = int(max_bytes)
        self._used_bytes: int = 0
        self._hits: int = 0
        self._misses: int = 0
        self._store: OrderedDict[K, _CacheNode[V]] = OrderedDict()
        self._lock = threading.RLock()

    @property
    def max_bytes(self) -> int:
        """缓存容量上限（字节）。"""
        with self._lock:
            return self._max_bytes

    @property
    def used_bytes(self) -> int:
        """当前已占用内存（字节）。"""
        with self._lock:
            return self._used_bytes

    def __len__(self) -> int:
        """当前缓存条目数量。"""
        with self._lock:
            return len(self._store)

    def contains(self, key: K) -> bool:
        """检查键是否在缓存中（不改变 LRU 访问顺序）。"""
        with self._lock:
            return key in self._store

    def get(self, key: K) -> V | None:
        """读取缓存项并将其提升为最近使用（MRU）；未命中返回 None。"""
        with self._lock:
            node = self._store.get(key)
            if node is None:
                self._misses += 1
                return None
            self._store.move_to_end(key, last=True)
            self._hits += 1
            return node.value

    def peek(self, key: K) -> V | None:
        """读取缓存项但不改变其 LRU 顺序，也不计入命中统计。"""
        with self._lock:
            node = self._store.get(key)
            return node.value if node is not None else None

    def put(self, key: K, value: V, byte_size: int) -> bool:
        """写入缓存项，必要时自动淘汰最久未使用的旧条目。

        若单条数据本身已超过 `max_bytes` 上限，则拒绝入库并返回 False，严格保证内存不越界。
        """
        normalized_size = max(1, int(byte_size))
        with self._lock:
            if key in self._store:
                old_node = self._store.pop(key)
                self._used_bytes -= old_node.byte_size

            if normalized_size > self._max_bytes:
                return False

            while self._store and (self._used_bytes + normalized_size > self._max_bytes):
                _, evicted = self._store.popitem(last=False)
                self._used_bytes -= evicted.byte_size

            self._store[key] = _CacheNode(value=value, byte_size=normalized_size)
            self._used_bytes += normalized_size
            return True

    def remove(self, key: K) -> bool:
        """从缓存中移除指定键。存在并移除返回 True，否则返回 False。"""
        with self._lock:
            node = self._store.pop(key, None)
            if node is None:
                return False
            self._used_bytes -= node.byte_size
            return True

    def set_max_bytes(self, new_max_bytes: int) -> None:
        """动态调整缓存容量上限，若当前占用超出新上限则立即淘汰旧条目。"""
        if new_max_bytes <= 0:
            raise ValueError("new_max_bytes 必须为正整数")
        with self._lock:
            self._max_bytes = int(new_max_bytes)
            while self._store and self._used_bytes > self._max_bytes:
                _, evicted = self._store.popitem(last=False)
                self._used_bytes -= evicted.byte_size

    def clear(self) -> None:
        """清空所有缓存条目并重置占用计数。"""
        with self._lock:
            self._store.clear()
            self._used_bytes = 0

    def stats(self) -> CacheStats:
        """返回线程安全的缓存状态统计快照。"""
        with self._lock:
            return CacheStats(
                item_count=len(self._store),
                used_bytes=self._used_bytes,
                max_bytes=self._max_bytes,
                hits=self._hits,
                misses=self._misses,
            )
