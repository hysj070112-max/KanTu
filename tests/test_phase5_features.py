"""阶段五综合单元测试：ZIP/CBZ 免解压流式浏览、双页漫画模式（左→右 / 右→左 / 宽图独占）、
局部放大镜与像素拾色器、256 阶 RGB/亮度直方图以及 HEIF/AVIF 解码验证。
"""

from __future__ import annotations

import io
import os
import time
import uuid
import zipfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QElapsedTimer, QPoint
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from kantu.app.config import ConfigManager
from kantu.app.i18n import Translator
from kantu.core.archive import (
    is_archive_file,
    is_archive_member_path,
    make_archive_member_path,
    split_archive_member_path,
)
from kantu.core.histogram import compute_histogram_from_qimage
from kantu.core.image_loader import HEIF_AVAILABLE, decode_image_file
from kantu.core.playlist import scan_archive_entries
from kantu.ui.image_view import ImageView
from kantu.ui.main_window import MainWindow


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _create_sample_cbz(cbz_path: Path) -> None:
    """在磁盘创建包含乱序页码与宽幅跨页封底的测试 .cbz 漫画压缩包。"""
    pages: list[tuple[str, tuple[int, int], tuple[int, int, int]]] = [
        ("ch1/10.jpg", (200, 300), (20, 40, 220)),
        ("ch1/2.png", (200, 300), (20, 220, 40)),
        ("ch1/1.jpg", (200, 300), (220, 30, 30)),
        ("ch1/11_spread.jpg", (600, 300), (200, 180, 20)),  # 宽幅跨页大图
        ("__MACOSX/._1.jpg", (10, 10), (0, 0, 0)),          # 应被自动忽略的伪文件
    ]
    with zipfile.ZipFile(cbz_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for member_name, size, color in pages:
            buf = io.BytesIO()
            fmt = "PNG" if member_name.endswith(".png") else "JPEG"
            Image.new("RGB", size, color).save(buf, format=fmt)
            zf.writestr(member_name, buf.getvalue())


def test_zip_cbz_virtual_scan_and_memory_decode(tmp_path: Path) -> None:
    """验证 CBZ 压缩包免解压自然排序扫描、过滤 __MACOSX 伪文件及内存字节流直接解码。"""
    _ensure_qapp()
    cbz_file = tmp_path / "Vol_01.cbz"
    _create_sample_cbz(cbz_file)

    assert is_archive_file(cbz_file) is True
    entries = scan_archive_entries(cbz_file, {".jpg", ".png", ".webp"})
    assert [e.name for e in entries] == [
        "ch1/1.jpg",
        "ch1/2.png",
        "ch1/10.jpg",
        "ch1/11_spread.jpg",
    ]

    vpath = make_archive_member_path(cbz_file, "ch1/2.png")
    assert is_archive_member_path(vpath) is True
    assert split_archive_member_path(vpath) == (cbz_file, "ch1/2.png")

    decoded = decode_image_file(vpath)
    assert decoded.is_valid is True
    assert decoded.original_width == 200
    assert decoded.original_height == 300
    assert decoded.image.pixelColor(100, 150).green() > 200


def test_heif_avif_decoding_when_plugin_present(tmp_path: Path) -> None:
    """当环境已安装 pillow-heif 时，验证 AVIF / HEIF 图像无缝解码。"""
    _ensure_qapp()
    if not HEIF_AVAILABLE:
        return

    avif_path = tmp_path / "sample.avif"
    Image.new("RGB", (96, 64), (240, 80, 120)).save(avif_path, format="AVIF")
    decoded = decode_image_file(avif_path)
    assert decoded.is_valid is True
    assert decoded.original_width == 96
    assert decoded.original_height == 64


def test_rgb_and_luminance_histogram_calculation() -> None:
    """验证 256 阶 RGB 与 Rec.709 亮度直方图峰值分箱计算准确。"""
    _ensure_qapp()
    qimg = QImage(64, 64, QImage.Format.Format_RGB888)
    qimg.fill(QColor(250, 10, 120))

    hist = compute_histogram_from_qimage(Path("dummy.png"), qimg)
    assert hist is not None
    assert len(hist.r_bins) == 256
    assert hist.r_bins[250] == 64 * 64
    assert hist.g_bins[10] == 64 * 64
    assert hist.b_bins[120] == 64 * 64
    expected_y = (54 * 250 + 183 * 10 + 19 * 120) >> 8
    assert hist.luma_bins[expected_y] == 64 * 64


def test_dual_page_ltr_rtl_loupe_and_pixel_sampling(tmp_path: Path) -> None:
    """验证双页并排从左到右 vs 日漫从右到左坐标排布、放大镜开关及精准像素坐标/HEX 拾色。"""
    _ensure_qapp()

    p_red = tmp_path / "p1_red.png"
    p_blue = tmp_path / "p2_blue.png"
    Image.new("RGB", (100, 160), (255, 0, 0)).save(p_red)
    Image.new("RGB", (100, 160), (0, 0, 255)).save(p_blue)

    dec_red = decode_image_file(p_red)
    dec_blue = decode_image_file(p_blue)

    view = ImageView(translator=Translator("zh_CN"))
    view.resize(500, 400)

    # 1. 从左到右双页模式：左侧采样应为红色 p1 (#FF0000)，右侧采样应为蓝色 p2 (#0000FF)
    view.display_dual_decoded_images(dec_red, dec_blue, right_to_left=False)
    assert view.is_dual_display_active is True

    left_vp = view.mapFromScene(25.0, 80.0)
    right_vp = view.mapFromScene(float(view._orig_width - 25), 80.0)

    sample_l = view.sample_pixel_at_viewport_pos(left_vp)
    sample_r = view.sample_pixel_at_viewport_pos(right_vp)
    assert sample_l is not None and sample_l.hex_rgb == "#FF0000"
    assert sample_r is not None and sample_r.hex_rgb == "#0000FF"

    # 2. 切换日漫从右到左双页模式：右侧变为第 1 页红色 (#FF0000)，左侧变为第 2 页蓝色 (#0000FF)
    view.display_dual_decoded_images(dec_red, dec_blue, right_to_left=True)
    left_vp_rtl = view.mapFromScene(25.0, 80.0)
    right_vp_rtl = view.mapFromScene(float(view._orig_width - 25), 80.0)

    sample_l_rtl = view.sample_pixel_at_viewport_pos(left_vp_rtl)
    sample_r_rtl = view.sample_pixel_at_viewport_pos(right_vp_rtl)
    assert sample_l_rtl is not None and sample_l_rtl.hex_rgb == "#0000FF"
    assert sample_r_rtl is not None and sample_r_rtl.hex_rgb == "#FF0000"

    # 3. 验证按住 Z 键临时放大镜与常驻锁定切换及离屏渲染无异常
    view._last_cursor_vp_pos = QPoint(left_vp_rtl.x(), left_vp_rtl.y())
    view.set_loupe_key_held(True)
    assert view.is_loupe_active is True
    _ = view.viewport().grab()  # 触发完整 drawForeground 放大镜渲染管线
    view.set_loupe_key_held(False)
    assert view.is_loupe_active is False

    view.set_pixel_hud_enabled(True)
    _ = view.viewport().grab()  # 触发左下角像素拾色胶囊渲染管线


def test_main_window_cbz_manga_dual_page_and_histogram_e2e(tmp_path: Path) -> None:
    """端到端测试：主窗口直接打开 CBZ 压缩包、开启双页模式翻页步进 2 页、遇宽幅跨页自动单页展示及直方图联动。"""
    app = _ensure_qapp()

    cbz_path = tmp_path / "MangaVol1.cbz"
    _create_sample_cbz(cbz_path)

    cfg_mgr = ConfigManager(config_path=tmp_path / "cfg.json")
    cfg = cfg_mgr.load()
    cfg.thumbnail_cache_dir = str(tmp_path / "thumbs")
    cfg.single_instance = False
    cfg.dual_page_mode = True
    cfg.manga_right_to_left = True

    win = MainWindow(
        config_manager=cfg_mgr,
        ipc_server_name=f"KanTu_P5_{uuid.uuid4().hex[:8]}",
    )
    win.show()
    win.open_path(cbz_path)

    timer = QElapsedTimer()
    timer.start()
    while timer.elapsed() < 2500 and (
        win.playlist.total_count != 4
        or not win.image_view.is_dual_display_active
        or win.info_panel.histogram_widget.histogram_data is None
    ):
        app.processEvents()
        time.sleep(0.01)

    assert win.playlist.total_count == 4
    # 第 0 页 (1.jpg) 与第 1 页 (2.png) 均为竖图，应成对并排展示
    assert win.playlist.current_index == 0
    assert win.image_view.is_dual_display_active is True
    assert "1-2/4" in win.windowTitle()
    assert win.info_panel.histogram_widget.histogram_data is not None

    # 在双页并排状态下按“下一张”，应一次跨越 2 页来到 index 2 (10.jpg)
    # 且由于 index 3 (11_spread.jpg, 600×300) 是宽幅跨页横图，auto_single_wide_page 会让 index 2 单页展示不强行挤压
    win.show_next_image()
    timer.restart()
    while timer.elapsed() < 2000:
        app.processEvents()
        if (
            win.playlist.current_index == 2
            and win.current_decoded is not None
            and "10.jpg" in str(win.current_decoded.path)
            and not win.image_view.is_dual_display_active
        ):
            break
        time.sleep(0.01)

    assert win.playlist.current_index == 2
    assert win.image_view.is_dual_display_active is False

    # 此时再按“下一张”应只前进 1 页精准展示宽幅跨页图 index 3 (11_spread.jpg)
    win.show_next_image()
    timer.restart()
    while timer.elapsed() < 2000:
        app.processEvents()
        if (
            win.playlist.current_index == 3
            and win.current_decoded is not None
            and "11_spread.jpg" in str(win.current_decoded.path)
        ):
            break
        time.sleep(0.01)

    assert win.playlist.current_index == 3
    assert win.current_decoded is not None
    assert win.current_decoded.original_width == 600

    # 复制光标颜色到剪贴板测试
    win.copy_cursor_pixel_hex()
    cb_text = QApplication.clipboard().text()
    assert cb_text.startswith("#") and len(cb_text) == 7

    win.close()
