"""图像解码器（EXIF 方向、透明通道、超大图片降采样与按需 ROI、损坏图片容错）及主窗口离屏冒烟测试。"""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QElapsedTimer, QRect
from PySide6.QtWidgets import QApplication

from kantu.app.config import ConfigManager
from kantu.core.cache import DecodedImage
from kantu.core.image_loader import AsyncImageEngine, decode_high_res_roi, decode_image_file
from kantu.main import parse_cli_args
from kantu.ui.main_window import MainWindow


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def test_decode_rgba_png_and_svg(tmp_path: Path) -> None:
    """验证带透明通道的 PNG 与矢量 SVG 正确解码且保留 Alpha 通道。"""
    _ensure_qapp()

    png_path = tmp_path / "alpha.png"
    Image.new("RGBA", (64, 48), (255, 0, 0, 128)).save(png_path)
    res_png = decode_image_file(png_path)
    assert res_png.is_valid is True
    assert res_png.original_width == 64
    assert res_png.original_height == 48
    assert res_png.image.hasAlphaChannel() is True

    svg_path = tmp_path / "icon.svg"
    svg_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32">'
        '<circle cx="16" cy="16" r="14" fill="#3b82f6"/></svg>',
        encoding="utf-8",
    )
    res_svg = decode_image_file(svg_path)
    assert res_svg.is_valid is True
    assert res_svg.format_name == "SVG"
    assert res_svg.image.width() >= 1024


def test_decode_exif_orientation_auto_rotate(tmp_path: Path) -> None:
    """验证带有 EXIF Orientation=6 (顺时针 90°) 的宽图解码后自动旋转为竖图。"""
    _ensure_qapp()

    jpg_path = tmp_path / "rotated.jpg"
    raw_img = Image.new("RGB", (120, 60), (40, 120, 220))
    exif = raw_img.getexif()
    exif[0x0112] = 6  # Rotate 90 CW -> 期望显示尺寸变为 60×120
    raw_img.save(jpg_path, format="JPEG", exif=exif.tobytes())

    decoded = decode_image_file(jpg_path)
    assert decoded.is_valid is True
    assert decoded.original_width == 60
    assert decoded.original_height == 120
    assert decoded.image.width() == 60
    assert decoded.image.height() == 120


def test_decode_corrupted_and_empty_files_gracefully(tmp_path: Path) -> None:
    """验证损坏文件、0 字节文件与不存在文件均返回友好错误占位图而不抛异常。"""
    _ensure_qapp()

    broken_path = tmp_path / "corrupted.jpg"
    broken_path.write_bytes(b"\xff\xd8\xff\xe0NOT_A_VALID_JPEG_STREAM")
    res_broken = decode_image_file(broken_path)
    assert res_broken.is_valid is False
    assert res_broken.error is not None
    assert not res_broken.image.isNull()

    empty_path = tmp_path / "empty.png"
    empty_path.write_bytes(b"")
    res_empty = decode_image_file(empty_path)
    assert res_empty.is_valid is False
    assert res_empty.error is not None
    assert not res_empty.image.isNull()

    missing_res = decode_image_file(tmp_path / "not_exists.webp")
    assert missing_res.is_valid is False
    assert not missing_res.image.isNull()


def test_huge_image_downsampling_and_on_demand_roi(tmp_path: Path) -> None:
    """验证超大尺寸图像（例如 > 8192px）先降采样解码，且支持按需解码局部高清 ROI。"""
    _ensure_qapp()

    huge_path = tmp_path / "huge_9000x2000.png"
    # 构造 9000×2000 大图并在右下角写入特征绿色块
    huge_img = Image.new("RGB", (9000, 2000), (20, 20, 20))
    patch_block = Image.new("RGB", (200, 200), (0, 255, 0))
    huge_img.paste(patch_block, (8800, 1800))
    huge_img.save(huge_path, compress_level=1)

    decoded = decode_image_file(huge_path, max_preview_dim=2048)
    assert decoded.is_valid is True
    assert decoded.is_downsampled is True
    assert decoded.original_width == 9000
    assert decoded.original_height == 2000
    assert decoded.image.width() == 2048

    # 按需解码右下角 1:1 高清局部切片
    roi_res = decode_high_res_roi(
        huge_path,
        QRect(8800, 1800, 200, 200),
        original_width=9000,
        original_height=2000,
    )
    assert roi_res is not None
    rect, patch_qimg = roi_res
    assert rect == QRect(8800, 1800, 200, 200)
    assert patch_qimg.width() == 200
    assert patch_qimg.height() == 200
    center_color = patch_qimg.pixelColor(100, 100)
    assert center_color.green() > 240 and center_color.red() < 15


def test_main_window_end_to_end_smoke(tmp_path: Path) -> None:
    """离屏端到端冒烟测试：主窗口启动、打开单图自动异步扫目录、前后预加载、翻页、缩放与全屏。"""
    app = _ensure_qapp()

    img_dir = tmp_path / "gallery"
    img_dir.mkdir()
    for idx in (1, 2, 10):
        Image.new("RGB", (320, 240), (idx * 20, 100, 150)).save(img_dir / f"{idx}.jpg")

    cfg_mgr = ConfigManager(config_path=tmp_path / "config.json")
    cfg = cfg_mgr.load()
    cfg.thumbnail_cache_dir = str(tmp_path / "thumb_cache")

    win = MainWindow(config_manager=cfg_mgr)
    win.show()
    win.open_path(img_dir / "2.jpg")

    # 驱动事件循环等待后台解码与目录扫描完成（上限 2 秒）
    timer = QElapsedTimer()
    timer.start()
    while timer.elapsed() < 2000:
        app.processEvents()
        if (
            win.playlist.total_count == 3
            and win.image_view.has_image
            and len(win.image_engine.cache) >= 2
        ):
            break

    assert win.playlist.total_count == 3
    assert win.playlist.current_path == (img_dir / "2.jpg").resolve()
    assert "2.jpg" in win.windowTitle()
    assert "2/3" in win.windowTitle()

    # 切换到下一张（应为自然排序后的 10.jpg，且直接命中后台预加载缓存）
    win.show_next_image()
    app.processEvents()
    assert win.playlist.current_path == (img_dir / "10.jpg").resolve()
    assert "10.jpg" in win.windowTitle()

    # 测试缩放与全屏状态切换
    win.image_view.zoom_in()
    assert win.image_view.zoom_factor > 1.0
    win.image_view.zoom_to_original()
    assert abs(win.image_view.zoom_factor - 1.0) < 1e-6
    win.image_view.zoom_to_fit_toggle()

    win.toggle_fullscreen()
    assert win.isFullScreen() is True
    win.exit_fullscreen_or_close()
    assert win.isFullScreen() is False

    win.close()
    assert (tmp_path / "config.json").is_file()


def test_rapid_navigation_cancels_stale_requests(tmp_path: Path) -> None:
    """验证快速连续按方向键切图时，过期解码任务被取消或丢弃，最终仅发出最新一张主图信号。"""
    app = _ensure_qapp()

    paths: list[Path] = []
    for i in range(15):
        p = tmp_path / f"rapid_{i}.png"
        Image.new("RGB", (600, 400), (i * 15, 80, 160)).save(p)
        paths.append(p)

    engine = AsyncImageEngine(cache_limit_mb=64)
    emitted: list[Path] = []

    def on_ready(decoded: object) -> None:
        if isinstance(decoded, DecodedImage):
            emitted.append(decoded.path)

    engine.image_ready.connect(on_ready)

    # 模拟用户按住方向键连续触发 15 次切图
    for p in paths:
        engine.request_image(p)

    timer = QElapsedTimer()
    timer.start()
    while timer.elapsed() < 2000 and paths[-1] not in emitted:
        app.processEvents()

    engine.shutdown()
    assert emitted, "至少应收到最终目标图片的解码完成信号"
    assert emitted[-1] == paths[-1], "最后上屏的必须是最新请求的图片"


def test_cli_args_parsing() -> None:
    """验证命令行参数解析兼容文件路径与自定义配置路径。"""
    parsed = parse_cli_args(["samples/test.jpg", "--config", "samples/cfg.json"])
    assert parsed.path == "samples/test.jpg"
    assert parsed.config == "samples/cfg.json"

