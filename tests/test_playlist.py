"""播放列表导航、排序、筛选、预加载邻居与目录扫描单元测试。"""

from __future__ import annotations

import threading
from pathlib import Path

from kantu.app.config import LoopMode, SortField
from kantu.core.playlist import FileEntry, Playlist, scan_directory_entries


def _make_entries(folder: Path) -> list[FileEntry]:
    """构造测试用无序 FileEntry 列表。"""
    specs = [
        ("10.jpg", ".jpg", 3000, 100.0),
        ("2.jpg", ".jpg", 1000, 300.0),
        ("1.png", ".png", 2000, 200.0),
        ("cover_20.webp", ".webp", 500, 400.0),
        ("cover_3.webp", ".webp", 4500, 50.0),
    ]
    return [
        FileEntry(
            path=folder / name,
            name=name,
            ext=ext,
            size=size,
            mtime=mtime,
            ctime=mtime,
        )
        for name, ext, size, mtime in specs
    ]


def test_playlist_natural_sort_and_target_anchor(tmp_path: Path) -> None:
    """验证载入条目后默认按自然排序，且精确锚定目标单图索引。"""
    pl = Playlist()
    entries = _make_entries(tmp_path)
    target = tmp_path / "10.jpg"

    selected = pl.set_entries(entries, folder=tmp_path, target_path=target)
    assert selected == target
    names = [e.name for e in pl.entries]
    assert names == ["1.png", "2.jpg", "10.jpg", "cover_3.webp", "cover_20.webp"]
    assert pl.current_index == 2


def test_playlist_navigation_loop_and_stop(tmp_path: Path) -> None:
    """验证首尾边界在 LOOP 与 STOP 策略下的翻页行为。"""
    pl = Playlist()
    pl.set_entries(_make_entries(tmp_path), folder=tmp_path)

    assert pl.last() == tmp_path / "cover_20.webp"
    # STOP 模式下到最后一张不再前进
    assert pl.next(LoopMode.STOP) is None
    assert pl.current_path == tmp_path / "cover_20.webp"
    # LOOP 模式下循环回第一张
    assert pl.next(LoopMode.LOOP) == tmp_path / "1.png"
    assert pl.current_index == 0

    # 第一张向前翻页测试
    assert pl.prev(LoopMode.STOP) is None
    assert pl.prev(LoopMode.LOOP) == tmp_path / "cover_20.webp"


def test_playlist_sorting_preserves_current_image(tmp_path: Path) -> None:
    """验证切换排序字段与升降序时保持当前正在观看的图片不丢失。"""
    pl = Playlist()
    pl.set_entries(_make_entries(tmp_path), folder=tmp_path, target_path=tmp_path / "2.jpg")
    assert pl.current_path == tmp_path / "2.jpg"

    # 按文件大小降序排列
    pl.set_sorting(SortField.SIZE, ascending=False)
    assert [e.size for e in pl.entries] == [4500, 3000, 2000, 1000, 500]
    assert pl.current_path == tmp_path / "2.jpg"
    assert pl.current_index == 3

    # 按修改时间升序排列
    pl.set_sorting(SortField.MTIME, ascending=True)
    assert [e.name for e in pl.entries] == [
        "cover_3.webp",
        "10.jpg",
        "1.png",
        "2.jpg",
        "cover_20.webp",
    ]
    assert pl.current_path == tmp_path / "2.jpg"


def test_playlist_filtering_by_ext_and_keyword(tmp_path: Path) -> None:
    """验证按扩展名与关键字组合筛选。"""
    pl = Playlist()
    pl.set_entries(_make_entries(tmp_path), folder=tmp_path, target_path=tmp_path / "cover_20.webp")

    pl.set_filter(extensions={"webp"}, keyword="cover")
    assert [e.name for e in pl.entries] == ["cover_3.webp", "cover_20.webp"]
    assert pl.current_path == tmp_path / "cover_20.webp"
    assert pl.current_index == 1

    # 清除筛选后恢复全部 5 张
    pl.set_filter(extensions=None, keyword="")
    assert pl.total_count == 5


def test_preload_neighbor_paths_direction_priority(tmp_path: Path) -> None:
    """验证前后各 2 张预加载路径顺序遵循浏览方向优先级并正确去重。"""
    pl = Playlist()
    pl.set_entries(_make_entries(tmp_path), folder=tmp_path, target_path=tmp_path / "10.jpg")
    # 顺序为: [0: 1.png, 1: 2.jpg, 2: 10.jpg, 3: cover_3.webp, 4: cover_20.webp]

    fwd = pl.get_neighbor_paths(radius=2, prefer_forward=True, loop_mode=LoopMode.LOOP)
    assert [p.name for p in fwd] == ["cover_3.webp", "2.jpg", "cover_20.webp", "1.png"]

    bwd = pl.get_neighbor_paths(radius=2, prefer_forward=False, loop_mode=LoopMode.LOOP)
    assert [p.name for p in bwd] == ["2.jpg", "cover_3.webp", "1.png", "cover_20.webp"]


def test_scan_directory_entries_and_cancellation(tmp_path: Path) -> None:
    """验证后台目录扫描过滤非图片文件、自然排序及取消令牌即时生效。"""
    (tmp_path / "10.jpg").write_bytes(b"fake")
    (tmp_path / "2.png").write_bytes(b"fake")
    (tmp_path / "notes.txt").write_text("hello", encoding="utf-8")
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "1.webp").write_bytes(b"fake")

    exts = {".jpg", ".png", ".webp"}
    flat_res = scan_directory_entries(tmp_path, exts, recursive=False)
    assert [e.name for e in flat_res] == ["2.png", "10.jpg"]

    rec_res = scan_directory_entries(tmp_path, exts, recursive=True)
    assert [e.name for e in rec_res] == ["1.webp", "2.png", "10.jpg"]

    cancelled = threading.Event()
    cancelled.set()
    assert scan_directory_entries(tmp_path, exts, cancel_event=cancelled) == []
