"""阶段二综合测试：万张图片虚拟化列表性能、最近文件/收藏夹、相邻文件夹跳跃、面板显隐及目录监视。"""

from __future__ import annotations

import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QElapsedTimer
from PySide6.QtWidgets import QApplication

from kantu.app.config import ConfigManager
from kantu.core.playlist import FileEntry, find_adjacent_image_folder
from kantu.ui.folder_tree import list_direct_subfolders
from kantu.ui.main_window import MainWindow
from kantu.ui.playlist_panel import PlaylistListModel
from kantu.ui.thumbnail_strip import ThumbnailStripModel


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_10000_items_virtualized_models_fast_reset(tmp_path: Path) -> None:
    """验证 10,000 张图片载入虚拟化播放列表模型与缩略图模型耗时极短且零逐项 Widget 创建。"""
    _ensure_qapp()
    entries = [
        FileEntry(
            path=tmp_path / f"img_{i}.jpg",
            name=f"img_{i}.jpg",
            ext=".jpg",
            size=1024 * (i % 50 + 1),
            mtime=1700000000.0 + i,
            ctime=1700000000.0 + i,
        )
        for i in range(10_000)
    ]

    pl_model = PlaylistListModel()
    th_model = ThumbnailStripModel()

    t0 = time.perf_counter()
    pl_model.set_entries(entries, current_row=5000)
    th_model.set_entries(entries, current_row=5000)
    pl_model.set_current_row(5001)
    th_model.set_current_row(5001)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert pl_model.rowCount() == 10_000
    assert th_model.rowCount() == 10_000
    assert elapsed_ms < 500.0, f"10,000 项虚拟化模型重置耗时异常: {elapsed_ms:.1f}ms"


def test_recent_paths_and_bookmarks_persistence(tmp_path: Path) -> None:
    """验证最近打开列表去重、置顶、20 条上限及收藏夹持久化。"""
    cfg_path = tmp_path / "config.json"
    mgr = ConfigManager(config_path=cfg_path)
    cfg = mgr.load()

    for i in range(25):
        cfg.add_recent_path(tmp_path / f"pic_{i}.jpg")
    assert len(cfg.recent_paths) == 20
    assert cfg.recent_paths[0].endswith("pic_24.jpg")

    # 重复打开旧路径应将其提升到第 0 位且不增加总长度
    cfg.add_recent_path(tmp_path / "pic_10.jpg")
    assert len(cfg.recent_paths) == 20
    assert cfg.recent_paths[0].endswith("pic_10.jpg")

    bm_dir = tmp_path / "fav_album"
    bm_dir.mkdir()
    assert cfg.add_bookmark(bm_dir) is True
    assert cfg.add_bookmark(bm_dir) is False
    assert cfg.is_bookmarked(bm_dir) is True
    assert mgr.save() is True

    mgr2 = ConfigManager(config_path=cfg_path)
    cfg2 = mgr2.load()
    assert cfg2.is_bookmarked(bm_dir) is True
    assert len(cfg2.recent_paths) == 20
    assert cfg2.remove_bookmark(bm_dir) is True
    assert cfg2.is_bookmarked(bm_dir) is False


def test_adjacent_folder_skips_empty_and_natural_orders(tmp_path: Path) -> None:
    """验证相邻文件夹查找按自然顺序（ch_2 -> ch_10）并自动跳过无图片的空目录。"""
    ch1 = tmp_path / "ch_1"
    ch2 = tmp_path / "ch_2"
    ch3_empty = tmp_path / "ch_3_empty"
    ch10 = tmp_path / "ch_10"
    for d in (ch1, ch2, ch3_empty, ch10):
        d.mkdir()

    (ch1 / "a.jpg").write_bytes(b"1")
    (ch2 / "b.png").write_bytes(b"1")
    (ch3_empty / "readme.txt").write_text("no images here", encoding="utf-8")
    (ch10 / "c.webp").write_bytes(b"1")

    subdirs = list_direct_subfolders(tmp_path)
    assert [d.name for d in subdirs] == ["ch_1", "ch_2", "ch_3_empty", "ch_10"]

    exts = {".jpg", ".png", ".webp"}
    assert find_adjacent_image_folder(ch2, exts, forward=True) == ch10
    assert find_adjacent_image_folder(ch10, exts, forward=False) == ch2
    assert find_adjacent_image_folder(ch10, exts, forward=True) is None


def test_main_window_panels_multi_drop_and_watcher(tmp_path: Path) -> None:
    """端到端测试：F5/F6/F7 面板显隐与全屏自动恢复、多文件拖放列表及目录监视自动刷新。"""
    app = _ensure_qapp()

    album = tmp_path / "album"
    album.mkdir()
    for name in ("1.jpg", "2.jpg"):
        Image.new("RGB", (200, 150), (80, 120, 160)).save(album / name)

    cfg_mgr = ConfigManager(config_path=tmp_path / "cfg.json")
    cfg = cfg_mgr.load()
    cfg.thumbnail_cache_dir = str(tmp_path / "thumb_cache")
    win = MainWindow(config_manager=cfg_mgr)
    win.show()

    # 1. 验证默认三面板可见，F5 收起左侧目录树后进入全屏再退出全屏能精确恢复原显隐组合
    assert win.folder_tree.isVisible() is True
    assert win.playlist_panel.isVisible() is True
    assert win.thumbnail_strip.isVisible() is True

    win.toggle_folder_tree_panel()  # F5 收起目录树
    assert win.folder_tree.isVisible() is False

    win.toggle_fullscreen()
    assert win.folder_tree.isVisible() is False
    assert win.playlist_panel.isVisible() is False
    assert win.thumbnail_strip.isVisible() is False

    win.toggle_fullscreen()
    assert win.folder_tree.isVisible() is False
    assert win.playlist_panel.isVisible() is True
    assert win.thumbnail_strip.isVisible() is True

    # 2. 打开文件夹后测试外部新增图片触发 FolderWatcher 自动刷新播放列表
    win.open_path(album)
    timer = QElapsedTimer()
    timer.start()
    while timer.elapsed() < 2000 and win.playlist.total_count != 2:
        app.processEvents()
        time.sleep(0.01)
    assert win.playlist.total_count == 2

    # 模拟向正在浏览的目录新写入第 3 张图片
    Image.new("RGB", (200, 150), (180, 60, 90)).save(album / "3.jpg")
    timer.restart()
    while timer.elapsed() < 2500 and win.playlist.total_count != 3:
        app.processEvents()
        time.sleep(0.02)
    assert win.playlist.total_count == 3
    assert win.playlist_panel.model.rowCount() == 3
    assert win.thumbnail_strip.model.rowCount() == 3

    # 3. 测试多文件拖放直接组建自定义播放列表
    win.open_multiple_dropped_paths([album / "1.jpg", album / "3.jpg"])
    app.processEvents()
    assert win.playlist.total_count == 2
    assert [e.name for e in win.playlist.entries] == ["1.jpg", "3.jpg"]

    win.close()
