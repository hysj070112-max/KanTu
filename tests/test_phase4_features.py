"""阶段四综合单元测试：轻量文件操作、防覆盖另存为、快速分拣、设置与快捷键录制冲突处理、HKCU 文件关联及单实例 IPC。"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PIL import Image
from PySide6.QtCore import QElapsedTimer
from PySide6.QtWidgets import QApplication

from kantu.app.config import ConfigManager, QuickSortSlot
from kantu.app.file_assoc import FileAssociationManager, MemoryRegistryBackend
from kantu.app.single_instance import SingleInstanceServer, try_forward_to_running_instance
from kantu.core.file_ops import (
    copy_or_move_file,
    rename_image_file,
    save_transformed_view_as,
    set_desktop_wallpaper,
    validate_filename,
)
from kantu.ui.main_window import MainWindow
from kantu.ui.settings_dialog import SettingsDialog


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_filename_validation_and_safe_ntfs_rename(tmp_path: Path) -> None:
    """验证非法文件名拦截、主名称补全扩展名、NTFS 大小写重命名及重名冲突保护。"""
    assert validate_filename("") is not None
    assert validate_filename("bad:name.jpg") is not None
    assert validate_filename("trailing_dot.") is not None
    assert validate_filename("CON.jpg") is not None
    assert validate_filename("正常照片_2026.jpg") is None

    p1 = tmp_path / "photo.jpg"
    p2 = tmp_path / "existing.jpg"
    p1.write_bytes(b"img1")
    p2.write_bytes(b"img2")

    # 仅输入主名称时自动保留原扩展名
    p1_renamed = rename_image_file(p1, "sunset")
    assert p1_renamed.name == "sunset.jpg"
    assert p1_renamed.is_file()

    # Windows 下仅改变大小写允许成功
    p1_case = rename_image_file(p1_renamed, "SUNSET.JPG")
    assert p1_case.is_file()

    # 与已有其他文件重名时拒绝覆盖
    with pytest.raises(FileExistsError):
        rename_image_file(p1_case, "existing.jpg")


def test_copy_move_save_rotated_and_wallpaper_transcode(tmp_path: Path) -> None:
    """验证复制/移动同名自动编号、旋转另存为严格禁止覆盖原图、以及壁纸自动转码。"""
    _ensure_qapp()

    src_dir = tmp_path / "src"
    dest_dir = tmp_path / "dest"
    src_dir.mkdir()
    dest_dir.mkdir()

    src_file = src_dir / "rect.png"
    img = Image.new("RGB", (120, 50), (30, 140, 220))
    img.save(src_file)

    # 连续两次复制到同一目标文件夹，第二次应自动命名为 rect (1).png，绝不覆盖
    c1 = copy_or_move_file(src_file, dest_dir, move=False)
    c2 = copy_or_move_file(src_file, dest_dir, move=False)
    assert c1.name == "rect.png"
    assert c2.name == "rect (1).png"
    assert src_file.is_file()

    # 旋转后另存为：若目标路径等于原路径（含大小写差异），必须抛出异常拒绝覆盖原图
    with pytest.raises(ValueError, match="禁止覆盖原图"):
        save_transformed_view_as(src_file, src_dir / "RECT.PNG", rotation_deg=90)

    saved_rot = save_transformed_view_as(
        src_file,
        tmp_path / "rect_rot90.png",
        rotation_deg=90,
    )
    assert saved_rot.is_file()
    with Image.open(saved_rot) as check_rot:
        assert check_rot.size == (50, 120)

    # 壁纸设置：对于 WebP 或带旋转的图像自动缓存 PNG 并调用注入的 SPI 接口（不修改宿主机真壁纸）
    webp_src = src_dir / "modern.webp"
    img.save(webp_src, format="WEBP")
    spi_received: list[str] = []
    wp_path = set_desktop_wallpaper(
        src_path=webp_src,
        rotation_deg=90,
        wallpaper_cache_dir=tmp_path / "wp_cache",
        spi_caller=lambda p: (spi_received.append(p) is None),
    )
    assert wp_path.suffix == ".png"
    assert wp_path.is_file()
    assert spi_received == [str(wp_path)]


def test_file_association_manager_with_memory_registry() -> None:
    """使用纯内存注册表后端验证 HKCU 文件关联一键注册与彻底注销（零宿主机副作用）。"""
    mem_reg = MemoryRegistryBackend()
    mgr = FileAssociationManager(backend=mem_reg)

    assert mgr.is_registered() is False
    assert mgr.get_registered_extensions() == set()

    reg_list = mgr.register_extensions(["jpg", ".png", ".WEBP", ".jpg"])
    assert reg_list == [".jpg", ".png", ".webp"]
    assert mgr.is_registered() is True
    assert mgr.get_registered_extensions() == {".jpg", ".png", ".webp"}
    assert mem_reg.notify_count == 1

    mgr.unregister_all()
    assert mgr.is_registered() is False
    assert mgr.get_registered_extensions() == set()
    assert mem_reg.notify_count == 2


def test_single_instance_named_pipe_ipc_forwarding(tmp_path: Path) -> None:
    """验证单实例本地命名管道监听与第二实例路径消息转发。"""
    app = _ensure_qapp()
    pipe_name = f"KanTu_Pytest_Pipe_{uuid.uuid4().hex[:10]}"

    # 无监听服务端时应返回 False
    assert try_forward_to_running_instance(tmp_path / "a.jpg", server_name=pipe_name) is False

    server = SingleInstanceServer(server_name=pipe_name)
    assert server.start() is True

    received_paths: list[str] = []
    server.activate_requested.connect(received_paths.append)

    target_img = tmp_path / "forwarded_photo.jpg"
    target_img.write_bytes(b"fake")

    # 启动真实独立子进程模拟第二次双击图片启动新实例并转发路径
    child_code = (
        "import sys; "
        "from kantu.app.single_instance import try_forward_to_running_instance; "
        "ok = try_forward_to_running_instance(sys.argv[1], server_name=sys.argv[2]); "
        "sys.exit(0 if ok else 2)"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", child_code, str(target_img), pipe_name],
        cwd=str(Path(__file__).resolve().parent.parent),
    )

    timer = QElapsedTimer()
    timer.start()
    while timer.elapsed() < 4000 and (not received_paths or proc.poll() is None):
        app.processEvents()
        time.sleep(0.01)

    ret_code = proc.wait(timeout=2.0)
    server.stop()
    server.deleteLater()
    app.processEvents()
    assert ret_code == 0
    assert len(received_paths) == 1
    assert Path(received_paths[0]) == target_img.resolve()


def test_main_window_quick_sort_rename_and_settings_shortcut_conflict(tmp_path: Path) -> None:
    """端到端验证主窗口原地重命名、快速分拣移动自动切下一张、以及设置对话框快捷键冲突解绑热生效。"""
    app = _ensure_qapp()

    gallery = tmp_path / "inbox"
    sorted_out = tmp_path / "picked"
    gallery.mkdir()
    sorted_out.mkdir()

    for idx in (1, 2, 3):
        Image.new("RGB", (160, 120), (idx * 50, 90, 140)).save(gallery / f"{idx}.jpg")

    cfg_mgr = ConfigManager(config_path=tmp_path / "config.json")
    cfg = cfg_mgr.load()
    cfg.thumbnail_cache_dir = str(tmp_path / "thumbs")
    cfg.single_instance = False
    cfg.quick_sort_slots[0] = QuickSortSlot(folder=str(sorted_out), action="move")

    pipe_name = f"KanTu_WinTest_{uuid.uuid4().hex[:8]}"
    win = MainWindow(config_manager=cfg_mgr, ipc_server_name=pipe_name)
    win.show()
    win.open_path(gallery / "1.jpg")

    timer = QElapsedTimer()
    timer.start()
    while timer.elapsed() < 2000 and win.playlist.total_count != 3:
        app.processEvents()
        time.sleep(0.01)
    assert win.playlist.total_count == 3

    # 1. 原地重命名 1.jpg -> 01_hero.jpg，焦点应继续保持在该图
    assert win.rename_current_file(new_name_override="01_hero.jpg") is True
    assert win.playlist.current_path == (gallery / "01_hero.jpg").resolve()
    assert "01_hero.jpg" in win.windowTitle()

    # 2. 触发快速分拣槽位 1 (move 移动到 picked 目录)，原列表应自动缩减为 2 张并顺延显示 2.jpg
    win.trigger_quick_sort_slot(0)
    timer.restart()
    while timer.elapsed() < 2000 and win.playlist.total_count != 2:
        app.processEvents()
        time.sleep(0.01)

    assert (sorted_out / "01_hero.jpg").is_file()
    assert win.playlist.total_count == 2
    assert win.playlist.current_path == (gallery / "2.jpg").resolve()

    # 3. 测试设置对话框快捷键冲突自动解绑与主窗口热应用
    dlg = SettingsDialog(
        config=cfg,
        config_file_path=cfg_mgr.path,
        file_assoc_mgr=FileAssociationManager(backend=MemoryRegistryBackend()),
        parent=win,
    )
    dlg.settings_applied.connect(win.apply_live_config_updates)

    # 将原本属于 nav.prev ("Left", "PageUp") 的 "Left" 改绑给 sort_slot.1，应自动把 "Left" 从 nav.prev 解绑而保留 "PageUp"
    ok = dlg.set_shortcut_for_action("sort_slot.1", ["Left"], auto_resolve_conflict=True)
    assert ok is True
    assert "Left" not in dlg.working_shortcuts["nav.prev"]
    assert "PageUp" in dlg.working_shortcuts["nav.prev"]

    dlg.apply_changes_to_config()
    assert win.shortcut_manager.primary_key_text("sort_slot.1") == "Left"
    assert win.shortcut_manager.primary_key_text("nav.prev") == "PageUp"
    dlg.close()

    win.close()
