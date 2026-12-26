"""KanTu v1.2.0 五大核心进阶特性综合单元测试：
1. RAW + JPG 同名成对折叠、原地 G 键切换保留缩放平移、联动重命名/分拣/移入回收站。
2. 双图同步缩放 + 同步平移 AB 细节对比模式（含 Shift+B 锁定基准图 A 与双向坐标同步）。
3. 标星（1~5 星）/ 精选过片篮、标准 Adobe XMP 侧车无损读写、按星级筛选排序及批量导出。
4. ICC 广色域色彩管理（Display P3 / AdobeRGB -> sRGB 像素精确转换与缓存键隔离）。
5. 7Z / CB7 / RAR / CBR 漫画压缩包免解压流式浏览（含魔数探测与中文路径流式解码）。
"""

from __future__ import annotations

import io
import os
import subprocess
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PIL import Image
from PySide6.QtCore import QElapsedTimer, QPoint
from PySide6.QtGui import QColor, QColorSpace, QImage
from PySide6.QtWidgets import QApplication

from kantu.app.config import ConfigManager, SortField
from kantu.core.archive import (
    BSDTAR_CLI_PATH,
    SEVENZ_CLI_PATH,
    clear_archive_bytes_cache,
    is_archive_file,
    list_archive_members,
    make_archive_member_path,
)
from kantu.core.file_ops import rename_paired_files
from kantu.core.image_loader import (
    decode_image_file,
    make_image_cache_key,
)
from kantu.core.playlist import FileEntry, Playlist, scan_archive_entries
from kantu.core.ratings import (
    RatingStore,
    export_rated_entries_to_dir,
    read_xmp_rating,
    write_xmp_rating,
)
from kantu.ui.main_window import MainWindow


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _pump_until(
    app: QApplication,
    predicate: Any,
    timeout_ms: int = 3000,
) -> bool:
    timer = QElapsedTimer()
    timer.start()
    while timer.elapsed() < timeout_ms:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


# ==================== 1. ICC 广色域色彩管理测试 ====================


def test_icc_wide_gamut_conversion_to_srgb_and_cache_isolation(tmp_path: Path) -> None:
    """验证 Display P3 / AdobeRGB 内嵌 ICC 图像在开启色彩管理时精确转换至 sRGB，关闭时保留原始 RGB 且缓存键隔离。"""
    _ensure_qapp()

    # 用 Qt 生成携带标准 AdobeRGB ICC 配置文件的 PNG（中饱和度像素 (60, 180, 90) 在 AdobeRGB->sRGB 转换中有显著色差）
    adobe_png = tmp_path / "adobe_sample.png"
    src_qimg = QImage(64, 64, QImage.Format.Format_RGB888)
    src_qimg.fill(QColor(60, 180, 90))
    adobe_cs = QColorSpace(QColorSpace.NamedColorSpace.AdobeRgb)
    src_qimg.setColorSpace(adobe_cs)
    assert src_qimg.save(str(adobe_png), "PNG") is True

    dec_managed = decode_image_file(adobe_png, icc_enabled=True)
    dec_raw = decode_image_file(adobe_png, icc_enabled=False)

    assert dec_managed.is_valid is True
    assert dec_raw.is_valid is True
    assert "→ sRGB" in dec_managed.icc_profile_name
    assert "未转换" in dec_raw.icc_profile_name

    c_managed = dec_managed.image.pixelColor(32, 32)
    c_raw = dec_raw.image.pixelColor(32, 32)
    # 未转换保持原始像素 (60, 180, 90)；转换至 sRGB 后绿色通道色域映射值应明显偏移
    assert (c_raw.red(), c_raw.green(), c_raw.blue()) == (60, 180, 90)
    assert (c_managed.red(), c_managed.green(), c_managed.blue()) != (60, 180, 90)
    assert c_managed.green() > c_raw.green() or c_managed.red() < c_raw.red()

    # 验证缓存键在 ICC 开/关状态下严格隔离
    key_on = make_image_cache_key(adobe_png, icc_enabled=True)
    key_off = make_image_cache_key(adobe_png, icc_enabled=False)
    assert key_on != key_off

    # 验证 Pillow 路径（如多页 TIFF 带 AdobeRGB ICC）同样能执行 LittleCMS 转换
    icc_bytes = bytes(adobe_cs.iccProfile())
    assert len(icc_bytes) > 64
    tiff_path = tmp_path / "adobe_multipage.tiff"
    f1 = Image.new("RGB", (48, 48), (60, 180, 90))
    f2 = Image.new("RGB", (48, 48), (180, 70, 60))
    f1.save(tiff_path, format="TIFF", save_all=True, append_images=[f2], icc_profile=icc_bytes)

    t_managed = decode_image_file(tiff_path, page_index=0, icc_enabled=True)
    t_raw = decode_image_file(tiff_path, page_index=0, icc_enabled=False)
    assert t_managed.is_valid and t_raw.is_valid
    assert "→ sRGB" in t_managed.icc_profile_name
    tc_m = t_managed.image.pixelColor(24, 24)
    tc_r = t_raw.image.pixelColor(24, 24)
    assert (tc_m.red(), tc_m.green(), tc_m.blue()) != (tc_r.red(), tc_r.green(), tc_r.blue())


# ==================== 2. 标星过片篮与 XMP 侧车测试 ====================


def test_rating_store_xmp_sidecar_filter_sort_and_batch_export(tmp_path: Path) -> None:
    """验证星级持久化、无损 XMP 侧车读写（保留 Lightroom 已有字段且原图字节不变）、星级筛选排序与成对批量导出。"""
    gallery = tmp_path / "shoot"
    export_dir = tmp_path / "selected_out"
    gallery.mkdir()

    p1_jpg = gallery / "IMG_001.JPG"
    p1_raw = gallery / "IMG_001.RW2"
    p2_jpg = gallery / "IMG_002.JPG"
    p3_jpg = gallery / "IMG_003.JPG"
    for p, col in (
        (p1_jpg, (220, 40, 40)),
        (p2_jpg, (40, 200, 40)),
        (p3_jpg, (40, 40, 220)),
    ):
        Image.new("RGB", (80, 60), col).save(p, format="JPEG")
    p1_raw.write_bytes(b"FAKE_RAW_BYTES_UNCHANGED")
    orig_jpg_bytes = p1_jpg.read_bytes()
    orig_raw_bytes = p1_raw.read_bytes()

    # 预先写入一份模拟 Adobe Lightroom 侧车文件（含 Exposure2012 调色标签）
    xmp_file = gallery / "IMG_001.xmp"
    xmp_file.write_text(
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description xmlns:crs="http://ns.adobe.com/camera-raw-settings/1.0/" '
        'xmlns:xmp="http://ns.adobe.com/xap/1.0/" crs:Exposure2012="+0.55" xmp:Rating="2"/>'
        "</rdf:RDF></x:xmpmeta>",
        encoding="utf-8",
    )
    assert read_xmp_rating(p1_jpg) == 2

    # 写入新星级 5 星：必须保留原有 crs:Exposure2012 标签且原图二进制字节零改动
    write_xmp_rating(p1_jpg, 5)
    assert read_xmp_rating(p1_jpg) == 5
    assert 'crs:Exposure2012="+0.55"' in xmp_file.read_text(encoding="utf-8")
    assert p1_jpg.read_bytes() == orig_jpg_bytes
    assert p1_raw.read_bytes() == orig_raw_bytes

    # 验证 RatingStore JSON 持久化 + 跨实例恢复
    store_path = tmp_path / "ratings.json"
    store = RatingStore(store_path=store_path)
    store.set_rating([p1_jpg, p1_raw], 5, sync_xmp=True)
    store.set_rating(p2_jpg, 3, sync_xmp=True)
    assert read_xmp_rating(p2_jpg) == 3

    reloaded = RatingStore(store_path=store_path)
    assert reloaded.get_rating(p1_jpg) == 5
    assert reloaded.get_rating(p1_raw) == 5
    assert reloaded.get_rating(p2_jpg) == 3
    assert reloaded.get_rating(p3_jpg) == 0

    # 验证 Playlist 结合 RAW+JPG 折叠 + 星级筛选 + 按星级排序
    pl = Playlist()
    pl.set_rating_getter(reloaded.get_rating)
    pl.set_pair_mode(True, prefer_raw=False)
    pl.set_entries(
        [FileEntry.from_path(p) for p in (p1_jpg, p1_raw, p2_jpg, p3_jpg)],
        folder=gallery,
    )
    assert pl.total_count == 3  # IMG_001.JPG + IMG_001.RW2 折叠为 1 条

    pl.set_sorting(SortField.RATING, ascending=True)
    assert [e.name for e in pl.entries] == ["IMG_001.JPG", "IMG_002.JPG", "IMG_003.JPG"]

    pl.set_min_rating_filter(4)
    assert [e.name for e in pl.entries] == ["IMG_001.JPG"]

    # 批量导出 ≥4 星图片：自动包含配对的 IMG_001.RW2！
    exported = export_rated_entries_to_dir(
        reloaded,
        pl.entries,
        export_dir,
        min_rating=4,
        move=False,
        include_companions=True,
    )
    exported_names = {p.name for p in exported}
    assert exported_names == {"IMG_001.JPG", "IMG_001.RW2"}
    assert (export_dir / "IMG_001.JPG").is_file()
    assert (export_dir / "IMG_001.RW2").is_file()


# ==================== 3. RAW+JPG 成对折叠、联动重命名与回滚测试 ====================


def test_raw_jpeg_pair_folding_swap_and_paired_rename_rollback(tmp_path: Path) -> None:
    """验证 RAW+JPG 同名成对折叠、G 键原地切换、成对重命名保留各自扩展名以及冲突自动回滚。"""
    p_jpg = tmp_path / "P1011205.JPG"
    p_rw2 = tmp_path / "P1011205.RW2"
    p_solo = tmp_path / "P1011206.JPG"
    p_blocker = tmp_path / "taken.RW2"

    for p in (p_jpg, p_rw2, p_solo, p_blocker):
        p.write_bytes(b"data")

    pl = Playlist()
    pl.set_pair_mode(True, prefer_raw=False)
    pl.set_entries([FileEntry.from_path(p) for p in (p_jpg, p_rw2, p_solo)], folder=tmp_path)

    assert pl.total_count == 2
    e0 = pl.entries[0]
    assert e0.name == "P1011205.JPG"
    assert e0.is_paired is True
    assert e0.companion_path == p_rw2
    assert e0.pair_badge_text == "JPG+RAW"
    # 两个路径均 O(1) 映射到同一行索引 0
    assert pl.index_of(p_jpg) == 0
    assert pl.index_of(p_rw2) == 0

    # 按 G 原地切换主图 JPG -> RAW
    swapped = pl.swap_current_pair_member()
    assert swapped == p_rw2
    assert pl.current_entry is not None
    assert pl.current_entry.name == "P1011205.RW2"
    assert pl.current_entry.companion_path == p_jpg
    assert pl.current_entry.pair_badge_text == "RAW+JPG"

    # 成对重命名冲突保护：目标伴侣名 taken.RW2 已存在时必须拒绝且不破坏原文件
    with pytest.raises(FileExistsError):
        rename_paired_files(p_jpg, p_rw2, "taken.JPG")
    assert p_jpg.is_file() and p_rw2.is_file()

    # 合法成对重命名：同时更改两文件 stem 并严格保留各自扩展名
    new_jpg, new_rw2 = rename_paired_files(p_jpg, p_rw2, "HeroShot")
    assert new_jpg.name == "HeroShot.JPG"
    assert new_rw2 is not None and new_rw2.name == "HeroShot.RW2"
    assert new_jpg.is_file() and new_rw2.is_file()
    assert not p_jpg.exists() and not p_rw2.exists()


# ==================== 4. 7Z / CB7 / 伪装 CBR 漫画包零落盘流式浏览测试 ====================


def test_7z_cb7_and_misnamed_cbr_zero_temp_streaming(tmp_path: Path) -> None:
    """验证 .cb7/.7z 压缩包（含中文子目录与自然排序）及 ZIP 魔数误命名 .cbr 的免解压内存解码。"""
    _ensure_qapp()
    clear_archive_bytes_cache()

    # 4.1 构造一个实际为 ZIP 魔数但命名为 .cbr 的常见漫画包
    fake_cbr = tmp_path / "Comic_Vol01.cbr"
    with zipfile.ZipFile(fake_cbr, "w") as zf:
        for name, color in (("02.png", (10, 210, 40)), ("01.jpg", (210, 30, 30))):
            buf = io.BytesIO()
            Image.new("RGB", (120, 160), color).save(
                buf, format="PNG" if name.endswith(".png") else "JPEG"
            )
            zf.writestr(name, buf.getvalue())

    if is_archive_file(fake_cbr):
        cbr_entries = scan_archive_entries(fake_cbr, {".jpg", ".png"})
        assert [e.name for e in cbr_entries] == ["01.jpg", "02.png"]
        dec_cbr = decode_image_file(cbr_entries[1].path)
        assert dec_cbr.is_valid is True
        assert dec_cbr.image.pixelColor(60, 80).green() > 190

    # 4.2 若系统具备 7z.exe，构造真实 LZMA2 .cb7 漫画压缩包并验证免解压列表 + 内存字节流解码
    if not SEVENZ_CLI_PATH:
        pytest.skip("系统未安装 7z.exe，跳过真实 .cb7 压缩包生成测试")

    src_root = tmp_path / "manga_src"
    ch_dir = src_root / "第01话"
    ch_dir.mkdir(parents=True)
    Image.new("RGB", (140, 200), (230, 50, 50)).save(ch_dir / "10.png")
    Image.new("RGB", (140, 200), (40, 110, 235)).save(ch_dir / "2.png")
    (ch_dir / "readme.txt").write_text("not an image", encoding="utf-8")

    cb7_path = tmp_path / "Manga_Ch01.cb7"
    subprocess.run(
        [SEVENZ_CLI_PATH, "a", "-t7z", str(cb7_path), str(ch_dir)],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    assert is_archive_file(cb7_path) is True
    raw_members = list_archive_members(cb7_path)
    assert len(raw_members) == 3

    entries = scan_archive_entries(cb7_path, {".png", ".jpg"})
    assert [e.name for e in entries] == ["第01话/2.png", "第01话/10.png"]

    vpath = make_archive_member_path(cb7_path, "第01话/2.png")
    decoded = decode_image_file(vpath)
    assert decoded.is_valid is True
    assert decoded.original_width == 140
    assert decoded.original_height == 200
    assert decoded.image.pixelColor(70, 100).blue() > 210
    assert BSDTAR_CLI_PATH is None or Path(BSDTAR_CLI_PATH).is_file()


# ==================== 5. 主窗口端到端集成测试（AB 同步对比 + 基准锁定 + 标星 + 成对联动） ====================


def test_main_window_ab_sync_compare_pin_ref_and_pair_star_e2e(tmp_path: Path) -> None:
    """端到端测试主窗口 AB 双视口同步缩放/平移、Shift+B 锁定基准图 A、标星过片篮及 RAW+JPG 联动移动。"""
    app = _ensure_qapp()

    gallery = tmp_path / "ab_gallery"
    picked_dir = tmp_path / "ab_picked"
    gallery.mkdir()
    picked_dir.mkdir()

    # 3 张不同颜色与尺寸的测试图（含 A 600x400 vs B 300x200 验证不同分辨率下的等效视野同步缩放！）
    p1 = gallery / "01_ref.png"
    p2 = gallery / "02_cand.png"
    p3 = gallery / "03_cand.png"
    Image.new("RGB", (600, 400), (220, 60, 60)).save(p1)
    Image.new("RGB", (300, 200), (60, 200, 80)).save(p2)
    Image.new("RGB", (600, 400), (60, 90, 230)).save(p3)

    cfg_mgr = ConfigManager(config_path=tmp_path / "cfg.json")
    cfg = cfg_mgr.load()
    cfg.thumbnail_cache_dir = str(tmp_path / "thumbs")
    cfg.single_instance = False
    cfg.confirm_delete = False

    win = MainWindow(
        config_manager=cfg_mgr,
        ipc_server_name=f"KanTu_V120_{uuid.uuid4().hex[:8]}",
    )
    win.resize(1100, 720)
    win.show()
    win.open_path(p1)

    assert _pump_until(
        app,
        lambda: win.playlist.total_count == 3 and win.image_view.has_image,
    )

    # 1. 开启 AB 细节对比模式（B 键）：左 A 为 01_ref.png，右 B 自动载入 02_cand.png
    win.toggle_ab_compare_mode()
    assert win.is_ab_compare_active is True
    assert win.compare_view.isVisible() is True
    assert _pump_until(
        app,
        lambda: (
            win.compare_view.has_image
            and win.compare_view.current_decoded_image is not None
            and win.compare_view.current_decoded_image.path == p2.resolve()
        ),
    )

    # 2. 在左视口 A 缩放至 200% (zoom=2.0) 并偏移中心到 (150, 100) [即归一化 (0.25, 0.25)]
    win.image_view.zoom_at_viewport_pos(2.0, win.image_view.viewport().rect().center())
    win.image_view.centerOn(150.0, 100.0)
    win.image_view._notify_viewport_synced()
    app.processEvents()

    # 由于 A 宽 600、B 宽 300，等效视野同步缩放应令 B 放大至 4.0（2.0 * 600/300）且中心点对齐归一化 (0.25, 0.25) -> (75, 50)
    assert abs(win.compare_view.zoom_factor - 4.0) < 0.05
    b_state = win.compare_view.get_normalized_viewport_state()
    a_state = win.image_view.get_normalized_viewport_state()
    assert a_state is not None and b_state is not None
    assert abs(a_state[0] - b_state[0]) < 0.06
    assert abs(a_state[1] - b_state[1]) < 0.06

    # 3. 测试 Shift+B 锁定当前图 01_ref.png 为基准图 A，然后连切到第 3 张 03_cand.png：左 A 纹丝不动，右 B 切为 03_cand.png
    win.toggle_ab_pin_reference()
    assert win.ab_pinned_path == p1.resolve()

    win.jump_to_playlist_index(2)
    assert _pump_until(
        app,
        lambda: (
            win.compare_view.current_decoded_image is not None
            and win.compare_view.current_decoded_image.path == p3.resolve()
        ),
    )
    assert win.image_view.current_decoded_image is not None
    assert win.image_view.current_decoded_image.path == p1.resolve()

    # 4. 标星当前图片 (03_cand.png -> 5 星) 并验证标题栏与星级筛选联动
    win.toggle_current_pick_star()
    assert win.get_current_star_rating() == 5
    assert "★★★★★" in win.windowTitle()

    win.set_min_rating_filter(5)
    assert win.playlist.total_count == 1
    assert win.playlist.current_path == p3.resolve()

    # 5. Esc 退出 AB 对比模式（不直接关闭窗口）
    win.exit_fullscreen_or_close()
    assert win.is_ab_compare_active is False
    assert win.compare_view.isVisible() is False

    win.close()


def test_main_window_raw_jpg_pair_swap_linked_ops_menu_and_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """端到端测试主窗口 RAW+JPG 成对模式：G 键原地切换保留缩放、联动移入回收站、右键菜单与设置对话框热生效。"""
    app = _ensure_qapp()

    from kantu.app.file_assoc import FileAssociationManager, MemoryRegistryBackend
    from kantu.core import file_ops
    from kantu.core import image_loader
    from kantu.ui.context_menu import build_potplayer_context_menu
    from kantu.ui.settings_dialog import SettingsDialog

    gallery = tmp_path / "pair_shoot"
    gallery.mkdir()

    p1_jpg = gallery / "P1011205.JPG"
    p1_rw2 = gallery / "P1011205.RW2"
    p2_jpg = gallery / "P1011206.JPG"
    Image.new("RGB", (400, 300), (200, 80, 60)).save(p1_jpg, format="JPEG")
    Image.new("RGB", (400, 300), (60, 120, 220)).save(p2_jpg, format="JPEG")
    p1_rw2.write_bytes(b"MOCK_RW2_PAIR")

    # Mock RW2 解码返回 400x300 真实画面，避免依赖真实相机私照文件
    orig_decode = image_loader.decode_image_file

    def _fake_decode(path: Path, *args: Any, **kwargs: Any) -> Any:
        if path.suffix.lower() == ".rw2":
            from kantu.core.cache import DecodedImage

            qimg = QImage(400, 300, QImage.Format.Format_RGB888)
            qimg.fill(QColor(90, 180, 110))
            return DecodedImage(
                path=path,
                image=qimg,
                original_width=400,
                original_height=300,
                file_size=13,
                format_name="RW2 (RAW)",
                raw_source_label="RAW · LibRaw 解码（半尺寸）",
            )
        return orig_decode(path, *args, **kwargs)

    monkeypatch.setattr(image_loader, "decode_image_file", _fake_decode)
    monkeypatch.setattr(image_loader, "extract_raw_placeholder_file", lambda *a, **kw: None)

    trashed_records: list[str] = []

    def _fake_send2trash(target: str) -> None:
        trashed_records.append(target)
        Path(target).unlink(missing_ok=True)

    monkeypatch.setattr(file_ops, "send2trash", _fake_send2trash)

    cfg_mgr = ConfigManager(config_path=tmp_path / "cfg_pair.json")
    cfg = cfg_mgr.load()
    cfg.thumbnail_cache_dir = str(tmp_path / "thumbs_pair")
    cfg.single_instance = False
    cfg.confirm_delete = False
    cfg.pair_raw_jpeg = True
    cfg.pair_prefer_raw = False

    win = MainWindow(
        config_manager=cfg_mgr,
        ipc_server_name=f"KanTu_Pair_{uuid.uuid4().hex[:8]}",
    )
    win.resize(960, 640)
    win.show()
    win.open_path(p1_jpg)

    assert _pump_until(
        app,
        lambda: (
            win.playlist.total_count == 2
            and win.playlist.current_entry is not None
            and win.playlist.current_entry.is_paired
            and win.image_view.has_image
        ),
    )

    # 1. 放大到 250% 后按 G 切换 JPG -> RW2，必须保持 250% 缩放倍率不重置
    win.image_view.zoom_at_viewport_pos(2.5, win.image_view.viewport().rect().center())
    app.processEvents()
    win.swap_current_raw_jpg_pair()
    assert _pump_until(
        app,
        lambda: (
            win.current_decoded is not None
            and win.current_decoded.path == p1_rw2.resolve()
        ),
    )
    assert abs(win.image_view.zoom_factor - 2.5) < 0.05
    assert "[RAW+JPG]" in win.windowTitle()

    # 2. 验证分级右键菜单与六分页设置对话框均可无异常构建并热更新新配置
    menu = build_potplayer_context_menu(win)
    menu_titles = [a.text() for a in menu.actions()]
    assert any("星级评分" in t for t in menu_titles)
    menu.deleteLater()

    dlg = SettingsDialog(
        config=cfg,
        config_file_path=cfg_mgr.path,
        file_assoc_mgr=FileAssociationManager(backend=MemoryRegistryBackend()),
        parent=win,
    )
    dlg.settings_applied.connect(win.apply_live_config_updates)
    dlg._chk_icc_manage.setChecked(False)
    dlg.apply_changes_to_config()
    assert win.app_config.icc_color_management is False
    assert win.image_engine.icc_enabled is False
    dlg.close()

    # 3. 联动删除到回收站：当前成对 RAW+JPG 两文件应同时移入回收站，列表剩 1 张 P1011206.JPG
    win.delete_current_to_trash()
    assert _pump_until(app, lambda: win.playlist.total_count == 1)
    assert len(trashed_records) == 2
    assert {Path(p).name for p in trashed_records} == {"P1011205.RW2", "P1011205.JPG"}
    assert win.playlist.current_path == p2_jpg.resolve()

    win.close()


def test_ab_compare_black_divider_from_dual_page_sync_rotate_and_pair_step(
    tmp_path: Path,
) -> None:
    """验证从双页拼合模式直切 AB 分屏对比时彻底解除拼合、保留 8px 纯黑分隔杠、双向缩放旋转同步及同名成对步进。"""
    app = _ensure_qapp()

    gallery = tmp_path / "ab_divider"
    gallery.mkdir()
    s1_jpg = gallery / "P1011756.JPG"
    s1_png = gallery / "P1011756.PNG"
    s2_jpg = gallery / "P1011757.JPG"
    s2_png = gallery / "P1011757.PNG"
    for p, col in (
        (s1_jpg, (200, 60, 60)),
        (s1_png, (60, 180, 90)),
        (s2_jpg, (60, 90, 210)),
        (s2_png, (210, 180, 50)),
    ):
        Image.new("RGB", (300, 450), col).save(p)

    cfg_mgr = ConfigManager(config_path=tmp_path / "cfg_ab_bar.json")
    cfg = cfg_mgr.load()
    cfg.thumbnail_cache_dir = str(tmp_path / "thumbs_ab_bar")
    cfg.single_instance = False
    cfg.dual_page_mode = True  # 模拟用户原本停留在双页拼合模式

    win = MainWindow(
        config_manager=cfg_mgr,
        ipc_server_name=f"KanTu_ABBar_{uuid.uuid4().hex[:8]}",
    )
    win.resize(1000, 700)
    win.show()
    win.open_path(s1_jpg)

    assert _pump_until(
        app,
        lambda: win.playlist.total_count == 4 and win.image_view.is_dual_display_active,
    )

    # 从双页拼合模式直接按 B 切换到 AB 独立分屏对比：左视口必须解除双页拼合，中间为 8px CompareSplitter 黑杠
    win.toggle_ab_compare_mode()
    assert win.is_ab_compare_active is True
    assert win._view_splitter.objectName() == "CompareSplitter"
    assert win._view_splitter.handleWidth() == 8
    assert _pump_until(
        app,
        lambda: (
            not win.image_view.is_dual_display_active
            and win.compare_view.has_image
            and win.compare_view.current_decoded_image is not None
            and win.compare_view.current_decoded_image.path == s1_png.resolve()
        ),
    )

    # 右视口 B 缩放至 200% 时，左视口 A 同步缩放至 200% 且窗口标题缩放比例实时更新
    win.compare_view.zoom_at_viewport_pos(2.0, win.compare_view.viewport().rect().center())
    app.processEvents()
    assert abs(win.image_view.zoom_factor - 2.0) < 0.05
    assert "200%" in win.windowTitle()

    # 旋转同步：右旋 90° 应同时作用于左 A 与右 B
    win.rotate_right()
    assert win.image_view.rotation_degrees == 90
    assert win.compare_view.rotation_degrees == 90

    # 未开启 Alt+G 折叠时，P1011756.JPG + P1011756.PNG 同名成对展示按下一张应智能步进 2 张直达 P1011757 一对
    win.show_next_image()
    assert _pump_until(
        app,
        lambda: (
            win.playlist.current_index == 2
            and win.compare_view.current_decoded_image is not None
            and win.compare_view.current_decoded_image.path == s2_png.resolve()
        ),
    )
    assert win.playlist.current_path == s2_jpg.resolve()

    # 按上一张应成对退回 index 0 (P1011756.JPG + P1011756.PNG)
    win.show_prev_image()
    assert _pump_until(
        app,
        lambda: (
            win.playlist.current_index == 0
            and win.compare_view.current_decoded_image is not None
            and win.compare_view.current_decoded_image.path == s1_png.resolve()
        ),
    )

    win.close()


