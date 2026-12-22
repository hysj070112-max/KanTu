"""缩略图缓存键、分片磁盘缓存容量淘汰及后台可见窗口加载引擎单元测试。"""

from __future__ import annotations

import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QElapsedTimer
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from kantu.core.playlist import FileEntry, normalize_path_key
from kantu.core.thumbnail import (
    AsyncThumbnailProvider,
    ThumbnailDiskCache,
    make_thumbnail_cache_key,
)


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_thumbnail_cache_key_changes_on_mtime_or_size() -> None:
    """验证缓存键按路径+修改时间+大小+尺寸生成，任一变化立即产生新 key，Windows 大小写路径一致。"""
    k1 = make_thumbnail_cache_key(Path(r"samples\IMG_01.JPG"), 1700000000.5, 409600, 120)
    k1_lower = make_thumbnail_cache_key(Path(r"SAMPLES\img_01.jpg"), 1700000000.5, 409600, 120)
    assert k1 == k1_lower

    k_diff_mtime = make_thumbnail_cache_key(Path(r"samples\IMG_01.JPG"), 1700000001.5, 409600, 120)
    k_diff_size = make_thumbnail_cache_key(Path(r"samples\IMG_01.JPG"), 1700000000.5, 409601, 120)
    k_diff_edge = make_thumbnail_cache_key(Path(r"samples\IMG_01.JPG"), 1700000000.5, 409600, 160)

    assert k1 != k_diff_mtime
    assert k1 != k_diff_size
    assert k1 != k_diff_edge


def test_disk_cache_put_get_opaque_and_transparent(tmp_path: Path) -> None:
    """验证不透明图存 JPEG、带透明通道图存 PNG 且读取后完整保留 Alpha。"""
    _ensure_qapp()
    disk = ThumbnailDiskCache(cache_dir=tmp_path / "thumbs")

    opaque = QImage(80, 60, QImage.Format.Format_RGB888)
    opaque.fill(QColor(200, 100, 50))
    saved_jpg = disk.put("a1b2c3d4_opaque", opaque)
    assert saved_jpg is not None and saved_jpg.suffix == ".jpg"
    loaded_jpg = disk.get("a1b2c3d4_opaque")
    assert loaded_jpg is not None and loaded_jpg.width() == 80

    alpha_img = QImage(64, 64, QImage.Format.Format_ARGB32)
    alpha_img.fill(QColor(20, 180, 240, 120))
    saved_png = disk.put("e5f6a7b8_alpha", alpha_img)
    assert saved_png is not None and saved_png.suffix == ".png"
    loaded_png = disk.get("e5f6a7b8_alpha")
    assert loaded_png is not None and loaded_png.hasAlphaChannel() is True


def test_disk_cache_prune_to_limit(tmp_path: Path) -> None:
    """验证磁盘缓存超出容量上限时按修改时间从旧到新清理旧文件。"""
    _ensure_qapp()
    disk = ThumbnailDiskCache(cache_dir=tmp_path / "prune_cache")

    keys: list[str] = []
    for i in range(6):
        key = f"{i:02x}" + ("a" * 62)
        keys.append(key)
        img = QImage(120, 120, QImage.Format.Format_ARGB32)
        img.fill(QColor(i * 30, 90, 150, 200))
        fpath = disk.put(key, img)
        assert fpath is not None
        # 显式拉开各文件 mtime 顺序
        ts = 1700000000.0 + i * 10.0
        os.utime(fpath, (ts, ts))

    # 强制裁剪到很小的字节上限，最早写入的 keys[0] 应被清理，最新的 keys[-1] 应保留
    removed = disk.prune_to_limit(override_max_bytes=1500)
    assert removed >= 1
    assert disk.get(keys[0]) is None


def test_async_thumbnail_provider_visible_window(tmp_path: Path) -> None:
    """验证后台缩略图引擎生成可见项缩略图并同时写入 L1 内存与 L2 磁盘缓存。"""
    app = _ensure_qapp()

    entries: list[FileEntry] = []
    for i in range(4):
        p = tmp_path / f"photo_{i}.jpg"
        Image.new("RGB", (640, 480), (40 * i, 120, 200)).save(p)
        entries.append(FileEntry.from_path(p))

    provider = AsyncThumbnailProvider(
        thumb_size=120,
        cache_dir=tmp_path / "provider_disk",
        disk_limit_mb=64,
        ram_limit_mb=16,
    )
    ready_keys: set[str] = set()
    provider.thumbnail_ready.connect(lambda pkey, _img: ready_keys.add(pkey))

    provider.request_visible_entries(entries)

    timer = QElapsedTimer()
    timer.start()
    while timer.elapsed() < 3000 and len(ready_keys) < len(entries):
        app.processEvents()
        time.sleep(0.01)

    provider.shutdown()
    assert len(ready_keys) == 4
    for entry in entries:
        assert normalize_path_key(entry.path) in ready_keys
        cached_mem = provider.get_cached_memory(entry)
        assert cached_mem is not None and max(cached_mem.width(), cached_mem.height()) <= 120
        ckey = provider.make_key_for_entry(entry)
        assert provider.disk_cache.get(ckey) is not None
