"""阶段三综合单元测试：动图播放与逐帧变速、多页 TIFF 翻页、EXIF/GPS 解析、视图旋转翻转、OSD、幻灯片与分级右键菜单。"""

from __future__ import annotations

import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import ExifTags, Image
from PySide6.QtCore import QElapsedTimer
from PySide6.QtWidgets import QApplication

from kantu.app.config import ConfigManager
from kantu.app.i18n import Translator
from kantu.core.exif import extract_image_metadata
from kantu.core.image_loader import decode_image_file
from kantu.ui.context_menu import build_potplayer_context_menu
from kantu.ui.image_view import ImageView
from kantu.ui.main_window import MainWindow


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_animated_gif_and_webp_playback_and_frame_stepping(tmp_path: Path) -> None:
    """验证多帧 GIF 与动态 WebP 解码、播放暂停、双向逐帧进退与倍速切换。"""
    _ensure_qapp()

    frames_pil = [
        Image.new("RGBA", (64, 48), (255, 0, 0, 255)),
        Image.new("RGBA", (64, 48), (0, 255, 0, 255)),
        Image.new("RGBA", (64, 48), (0, 0, 255, 255)),
        Image.new("RGBA", (64, 48), (255, 255, 0, 255)),
    ]
    gif_path = tmp_path / "anim.gif"
    frames_pil[0].save(
        gif_path,
        save_all=True,
        append_images=frames_pil[1:],
        duration=[60, 80, 100, 120],
        loop=0,
    )

    webp_path = tmp_path / "anim.webp"
    frames_pil[0].save(
        webp_path,
        save_all=True,
        append_images=frames_pil[1:3],
        duration=70,
        loop=0,
    )

    dec_gif = decode_image_file(gif_path)
    assert dec_gif.is_valid is True
    assert dec_gif.is_animated is True
    assert dec_gif.frame_count == 4
    assert dec_gif.byte_size >= dec_gif.image.sizeInBytes() * 4

    dec_webp = decode_image_file(webp_path)
    assert dec_webp.is_valid is True
    assert dec_webp.is_animated is True
    assert dec_webp.frame_count == 3

    view = ImageView(translator=Translator("zh_CN"))
    view.display_decoded_image(dec_gif)
    assert view.is_animated is True
    assert view.is_animation_playing is True
    assert view.animation_frame_index == 0

    # 逐帧后退应自动暂停并环绕跳到最后一帧 (index 3)
    assert view.step_animation_frame(-1) == 3
    assert view.is_animation_playing is False
    # 逐帧前进环绕回第 0 帧，再前进到第 1 帧
    assert view.step_animation_frame(1) == 0
    assert view.step_animation_frame(1) == 1

    # 倍速与恢复播放
    assert view.set_animation_speed(2.0) == 2.0
    assert view.toggle_animation_playback() is True
    assert view.toggle_animation_playback() is False


def test_multipage_tiff_on_demand_page_decoding(tmp_path: Path) -> None:
    """验证多页 TIFF 识别总页数并按 page_index 精准解码对应页像素。"""
    _ensure_qapp()

    pages = [
        Image.new("RGB", (80, 60), (240, 10, 10)),
        Image.new("RGB", (80, 60), (10, 240, 10)),
        Image.new("RGB", (80, 60), (10, 10, 240)),
    ]
    tiff_path = tmp_path / "doc.tiff"
    pages[0].save(tiff_path, save_all=True, append_images=pages[1:])

    p0 = decode_image_file(tiff_path, page_index=0)
    assert p0.is_valid is True
    assert p0.is_multipage is True
    assert p0.page_count == 3
    assert p0.page_index == 0
    assert p0.image.pixelColor(40, 30).red() > 220

    p2 = decode_image_file(tiff_path, page_index=2)
    assert p2.is_valid is True
    assert p2.page_index == 2
    assert p2.image.pixelColor(40, 30).blue() > 220


def test_exif_camera_and_gps_extraction(tmp_path: Path) -> None:
    """验证相机厂商去重、镜头、光圈、分数快门、ISO、等效焦距、拍摄时间与 GPS 十进制转换。"""
    jpg_path = tmp_path / "photo_exif.jpg"
    img = Image.new("RGB", (400, 300), (100, 140, 180))
    exif = img.getexif()
    exif[0x010F] = "Canon"
    exif[0x0110] = "Canon EOS R5"
    exif[ExifTags.IFD.Exif] = {
        0xA434: "RF 50mm F1.2 L USM",
        0x829D: 1.8,          # FNumber -> f/1.8
        0x829A: 0.004,        # ExposureTime -> 1/250 s
        0x8827: 100,          # ISO 100
        0x920A: 35.0,         # 35 mm
        0xA405: 52,           # 等效 52 mm
        0x9003: "2026:05:01 16:20:30",
    }
    exif[ExifTags.IFD.GPSInfo] = {
        1: "N",
        2: (31.0, 13.0, 49.5),   # 31.230417° N
        3: "E",
        4: (121.0, 28.0, 25.3),  # 121.473694° E
    }

    img.save(jpg_path, format="JPEG", exif=exif.tobytes())

    meta = extract_image_metadata(jpg_path)
    assert meta.has_exif is True
    assert meta.camera == "Canon EOS R5"
    assert meta.lens == "RF 50mm F1.2 L USM"
    assert meta.aperture == "f/1.8"
    assert meta.shutter == "1/250 s"
    assert meta.iso == "ISO 100"
    assert meta.focal_length == "35 mm (等效 52 mm)"
    assert meta.date_taken == "2026-05-01 16:20:30"
    assert "31.230417° N" in meta.gps
    assert "121.473694° E" in meta.gps


def test_view_rotation_flip_non_destructive(tmp_path: Path) -> None:
    """验证视图旋转 90°/180° 与水平/垂直翻转只改变显示与导出图像，不修改磁盘原文件。"""
    _ensure_qapp()

    src_path = tmp_path / "rect.png"
    pil_img = Image.new("RGB", (100, 40), (30, 30, 30))
    # 左上角涂成纯红块便于校验旋转与翻转方位
    pil_img.paste(Image.new("RGB", (20, 20), (255, 0, 0)), (0, 0))
    pil_img.save(src_path)
    orig_bytes = src_path.read_bytes()

    decoded = decode_image_file(src_path)
    view = ImageView(translator=Translator("zh_CN"))
    view.resize(400, 400)
    view.display_decoded_image(decoded)

    # 顺时针旋转 90° 后：原宽高 100×40 应变为 40×100，左上角红块移至右上角
    assert view.rotate_right() == 90
    exported_rot = view.get_current_display_qimage()
    assert exported_rot is not None
    assert exported_rot.width() == 40
    assert exported_rot.height() == 100
    assert exported_rot.pixelColor(35, 5).red() > 240

    # 再做屏幕水平翻转：右上角红块应镜像至左上角
    assert view.flip_horizontal() is True
    exported_flip = view.get_current_display_qimage()
    assert exported_flip is not None
    assert exported_flip.pixelColor(5, 5).red() > 240

    # 重置后恢复 100×40
    view.reset_orientation()
    assert view.rotation_degrees == 0
    assert view.is_flipped_horizontal is False
    assert src_path.read_bytes() == orig_bytes


def test_main_window_slideshow_osd_exif_and_context_menu(tmp_path: Path) -> None:
    """端到端验证主窗口：Tab OSD、右侧 EXIF 信息页、幻灯片单轮播完自动停止、迷你模式与分级右键菜单。"""
    app = _ensure_qapp()

    gallery = tmp_path / "slides"
    gallery.mkdir()
    for i in range(1, 4):
        Image.new("RGB", (240, 160), (i * 60, 100, 180)).save(gallery / f"{i}.jpg")

    cfg_mgr = ConfigManager(config_path=tmp_path / "cfg.json")
    cfg = cfg_mgr.load()
    cfg.thumbnail_cache_dir = str(tmp_path / "thumbs")
    cfg.slideshow_interval_sec = 0.5
    cfg.slideshow_loop = False
    cfg.slideshow_fade = True

    win = MainWindow(config_manager=cfg_mgr)
    win.show()
    win.open_path(gallery / "1.jpg")

    timer = QElapsedTimer()
    timer.start()
    while timer.elapsed() < 2000 and (
        win.playlist.total_count != 3 or win.info_panel.current_metadata is None
    ):
        app.processEvents()
        time.sleep(0.01)

    assert win.playlist.total_count == 3
    assert win.info_panel.current_metadata is not None
    assert win.info_panel.current_metadata.file_name == "1.jpg"

    # 1. 切换 Tab 常驻信息 OSD 与右侧 EXIF 信息标签页
    win.toggle_info_osd()
    assert win.osd_overlay.is_info_visible is True
    win.show_exif_info_tab()
    assert win.right_panel.current_tab == 1

    # 2. 构建类 PotPlayer 完整分级右键菜单并核验核心子菜单与快捷键展示列
    ctx_menu = build_potplayer_context_menu(win)
    top_titles = [act.text() for act in ctx_menu.actions() if act.text()]
    assert any("打开图片" in t and "\t" in t for t in top_titles)
    assert any("幻灯片" in t for t in top_titles)
    assert any("视图与窗口" in t for t in top_titles)
    assert any("缩放" in t for t in top_titles)
    assert any("旋转与翻转" in t for t in top_titles)
    assert any("排序与边界行为" in t for t in top_titles)
    assert any("面板显示" in t for t in top_titles)
    assert any("文件操作" in t for t in top_titles)

    # 3. 启动不循环幻灯片（0.5s 间隔），验证自动推进至第 3 张并自动结束停止
    win.toggle_slideshow()
    assert win.is_slideshow_running is True
    timer.restart()
    while timer.elapsed() < 2500 and win.is_slideshow_running:
        app.processEvents()
        time.sleep(0.02)

    assert win.playlist.current_index == 2
    assert win.is_slideshow_running is False

    # 4. 测试无边框迷你模式进出恢复
    win.toggle_mini_mode()
    assert win.is_mini_mode is True
    win.toggle_mini_mode()
    assert win.is_mini_mode is False

    win.close()
