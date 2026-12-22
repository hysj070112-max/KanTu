"""相机 RAW 真实解码（LibRaw）、三阶段渐进式显示、方向防二次旋转及双级缓存失效专项单元测试。

所有测试均使用内存合成像素与 `rawpy.imread` 桩对象，绝不依赖任何个人照片文件；
若运行环境未安装可选插件 `rawpy` 则自动跳过。
"""

from __future__ import annotations

import io
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PIL import Image
from PySide6.QtCore import QElapsedTimer
from PySide6.QtWidgets import QApplication

from kantu.app.config import (
    ConfigManager,
    RawDisplayMode,
    RawWhiteBalance,
    ZoomMode,
)
from kantu.core.image_loader import (
    RAW_DECODER_VERSION,
    RAW_SOURCE_EMBEDDED,
    RAW_SOURCE_LIBRAW_FULL,
    RAW_SOURCE_LIBRAW_HALF,
    RAWPY_AVAILABLE,
    AsyncImageEngine,
    RawDecodeOptions,
    decode_image_file,
    make_image_cache_key,
)
from kantu.core.thumbnail import make_thumbnail_cache_key
from kantu.ui.context_menu import build_potplayer_context_menu
from kantu.ui.main_window import MainWindow


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _make_jpeg_bytes(
    width: int,
    height: int,
    rgb: tuple[int, int, int],
    exif_orientation: int = 1,
    top_left_marker: tuple[int, int, int] | None = None,
) -> bytes:
    """生成带可选 EXIF Orientation 与左上角特征色块的合成 JPEG 字节流。"""
    img = Image.new("RGB", (width, height), rgb)
    if top_left_marker is not None:
        patch_img = Image.new("RGB", (min(20, width), min(20, height)), top_left_marker)
        img.paste(patch_img, (0, 0))
    buf = io.BytesIO()
    if exif_orientation != 1:
        exif = img.getexif()
        exif[0x0112] = exif_orientation
        img.save(buf, format="JPEG", quality=98, subsampling=0, exif=exif.tobytes())
    else:
        img.save(buf, format="JPEG", quality=98, subsampling=0)
    return buf.getvalue()


@dataclass
class _FakeRawSizes:
    width: int
    height: int
    flip: int = 0
    iwidth: int = 0
    iheight: int = 0


@dataclass
class _FakeRawThumb:
    format: Any
    data: Any


class _FakeRawContext:
    """模拟 `rawpy.RawPy` 上下文对象，记录 `extract_thumb` 与 `postprocess` 调用行为。"""

    def __init__(
        self,
        *,
        sizes: _FakeRawSizes,
        thumb: _FakeRawThumb | None,
        half_rgb_factory: Any,
        full_rgb_factory: Any | None = None,
        call_log: dict[str, Any] | None = None,
        postprocess_delay_sec: float = 0.0,
    ) -> None:
        self.sizes = sizes
        self._thumb = thumb
        self._half_rgb_factory = half_rgb_factory
        self._full_rgb_factory = full_rgb_factory or half_rgb_factory
        self._log = call_log if call_log is not None else {}
        self._delay = postprocess_delay_sec
        self.other = None

    def __enter__(self) -> _FakeRawContext:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        return None

    def extract_thumb(self) -> _FakeRawThumb:
        self._log["extract_thumb_calls"] = self._log.get("extract_thumb_calls", 0) + 1
        if self._thumb is None:
            raise RuntimeError("No embedded thumbnail")
        return self._thumb

    def postprocess(self, **kwargs: Any) -> Any:
        if self._delay > 0:
            time.sleep(self._delay)
        calls = self._log.setdefault("postprocess_calls", [])
        calls.append(dict(kwargs))
        if kwargs.get("half_size", False):
            return self._half_rgb_factory()
        return self._full_rgb_factory()


def test_raw_cache_keys_differ_by_mode_params_stage_and_version() -> None:
    """验证切换 RAW 显示模式、白平衡、自动亮度、半/全尺寸及缩略图模式时，内存与磁盘缓存 key 均严格隔离。"""
    sample_rw2 = Path("sample_folder/P10001.RW2")
    sample_jpg = Path("sample_folder/P10001.JPG")

    opt_libraw_default = RawDecodeOptions(
        display_mode=RawDisplayMode.LIBRAW,
        white_balance=RawWhiteBalance.CAMERA,
        auto_bright=True,
    )
    opt_embedded = RawDecodeOptions(display_mode=RawDisplayMode.EMBEDDED)
    opt_auto_wb = RawDecodeOptions(
        display_mode=RawDisplayMode.LIBRAW,
        white_balance=RawWhiteBalance.AUTO,
        auto_bright=True,
    )
    opt_no_ab = RawDecodeOptions(
        display_mode=RawDisplayMode.LIBRAW,
        white_balance=RawWhiteBalance.CAMERA,
        auto_bright=False,
    )

    k_half = make_image_cache_key(sample_rw2, raw_options=opt_libraw_default, raw_stage="half")
    k_full = make_image_cache_key(sample_rw2, raw_options=opt_libraw_default, raw_stage="full")
    k_emb = make_image_cache_key(sample_rw2, raw_options=opt_embedded, raw_stage="half")
    k_awb = make_image_cache_key(sample_rw2, raw_options=opt_auto_wb, raw_stage="half")
    k_noab = make_image_cache_key(sample_rw2, raw_options=opt_no_ab, raw_stage="half")

    assert RAW_DECODER_VERSION in k_half
    assert RAW_DECODER_VERSION in k_emb
    assert len({k_half, k_full, k_emb, k_awb, k_noab}) == 5

    # 非 RAW 常规图片不受 RAW 选项影响
    assert make_image_cache_key(sample_jpg, raw_options=opt_libraw_default) == make_image_cache_key(
        sample_jpg, raw_options=opt_embedded
    )

    # 磁盘缩略图缓存 key 测试：RAW 包含版本号与模式签名，模式或解码器版本改变即产生新 key
    tk_emb = make_thumbnail_cache_key(
        sample_rw2,
        1700000000.0,
        20_000_000,
        120,
        raw_thumb_use_libraw=False,
        raw_options=opt_libraw_default,
    )
    tk_libraw_cam = make_thumbnail_cache_key(
        sample_rw2,
        1700000000.0,
        20_000_000,
        120,
        raw_thumb_use_libraw=True,
        raw_options=opt_libraw_default,
    )
    tk_libraw_awb = make_thumbnail_cache_key(
        sample_rw2,
        1700000000.0,
        20_000_000,
        120,
        raw_thumb_use_libraw=True,
        raw_options=opt_auto_wb,
    )
    tk_old_ver = make_thumbnail_cache_key(
        sample_rw2,
        1700000000.0,
        20_000_000,
        120,
        raw_thumb_use_libraw=False,
        raw_options=opt_libraw_default,
        decoder_version="raw_v1",
    )
    assert len({tk_emb, tk_libraw_cam, tk_libraw_awb, tk_old_ver}) == 4


@pytest.mark.skipif(not RAWPY_AVAILABLE, reason="rawpy not installed")
def test_libraw_decode_never_uses_extract_thumb_and_passes_exact_params(tmp_path: Path) -> None:
    """验证默认真实解码路径绝不调用 extract_thumb 作为最终图像，且传给 LibRaw 的色彩/白平衡/AHD 参数准确。"""
    _ensure_qapp()
    rawpy = pytest.importorskip("rawpy")
    np = pytest.importorskip("numpy")

    rw2_path = tmp_path / "synthetic_test.rw2"
    rw2_path.write_bytes(b"SYNTHETIC_RW2_HEADER_DATA")

    # 内嵌预览设为高饱和纯红 (245, 15, 15)，而真实 LibRaw 传感器解码设为柔和青绿 (55, 165, 130)
    styled_jpeg = _make_jpeg_bytes(320, 240, (245, 15, 15))
    sensor_half = np.full((240, 320, 3), (55, 165, 130), dtype=np.uint8)
    sensor_full = np.full((480, 640, 3), (55, 165, 130), dtype=np.uint8)

    call_log: dict[str, Any] = {}

    def _fake_imread(_src: Any) -> _FakeRawContext:
        return _FakeRawContext(
            sizes=_FakeRawSizes(width=640, height=480, flip=0),
            thumb=_FakeRawThumb(format=rawpy.ThumbFormat.JPEG, data=styled_jpeg),
            half_rgb_factory=lambda: sensor_half.copy(),
            full_rgb_factory=lambda: sensor_full.copy(),
            call_log=call_log,
        )

    with patch("rawpy.imread", side_effect=_fake_imread):
        # 1. 默认模式（真实 RAW 解码 · 半尺寸）
        dec_real = decode_image_file(
            rw2_path,
            raw_options=RawDecodeOptions(
                display_mode=RawDisplayMode.LIBRAW,
                white_balance=RawWhiteBalance.CAMERA,
                auto_bright=True,
            ),
            raw_full_size=False,
        )
        assert dec_real.is_valid is True
        assert call_log.get("extract_thumb_calls", 0) == 0, "真实解码路径严禁调用 extract_thumb 作为最终画面"
        assert len(call_log["postprocess_calls"]) == 1
        pp_kwargs = call_log["postprocess_calls"][0]
        assert pp_kwargs["half_size"] is True
        assert pp_kwargs["use_camera_wb"] is True
        assert pp_kwargs["use_auto_wb"] is False
        assert pp_kwargs["output_color"] == rawpy.ColorSpace.sRGB
        assert pp_kwargs["output_bps"] == 8
        assert pp_kwargs["demosaic_algorithm"] == rawpy.DemosaicAlgorithm.AHD
        assert pp_kwargs["no_auto_bright"] is False
        assert "user_flip" not in pp_kwargs, "方向应交给 LibRaw 自动处理，禁止额外传 user_flip"

        px = dec_real.image.pixelColor(100, 100)
        assert (px.red(), px.green(), px.blue()) == (55, 165, 130)
        assert dec_real.raw_source_label == RAW_SOURCE_LIBRAW_HALF
        assert dec_real.original_width == 640
        assert dec_real.original_height == 480
        assert dec_real.can_upgrade_full_raw is True

        # 2. 自动白平衡 + 关闭自动亮度 + 全尺寸解码
        dec_full = decode_image_file(
            rw2_path,
            raw_options=RawDecodeOptions(
                display_mode=RawDisplayMode.LIBRAW,
                white_balance=RawWhiteBalance.AUTO,
                auto_bright=False,
            ),
            raw_full_size=True,
        )
        pp_full_kwargs = call_log["postprocess_calls"][1]
        assert pp_full_kwargs["half_size"] is False
        assert pp_full_kwargs["use_camera_wb"] is False
        assert pp_full_kwargs["use_auto_wb"] is True
        assert pp_full_kwargs["no_auto_bright"] is True
        assert dec_full.raw_source_label == RAW_SOURCE_LIBRAW_FULL
        assert dec_full.image.width() == 640
        assert dec_full.image.height() == 480
        assert dec_full.can_upgrade_full_raw is False

        # 3. 切换到“相机内嵌预览”模式：此时应输出机内照片风格 JPEG 红色画面
        dec_emb = decode_image_file(
            rw2_path,
            raw_options=RawDecodeOptions(display_mode=RawDisplayMode.EMBEDDED),
        )
        assert dec_emb.is_valid is True
        assert dec_emb.raw_source_label == RAW_SOURCE_EMBEDDED
        px_emb = dec_emb.image.pixelColor(100, 100)
        assert px_emb.red() > 230 and px_emb.green() < 35


@pytest.mark.skipif(not RAWPY_AVAILABLE, reason="rawpy not installed")
def test_portrait_raw_not_rotated_twice_in_libraw_or_embedded(tmp_path: Path) -> None:
    """验证竖拍 RAW（如 flip=6 顺时针 90°）在 LibRaw 真实解码与三种固件内嵌预览下均只旋转一次，绝不被旋转两次。"""
    _ensure_qapp()
    rawpy = pytest.importorskip("rawpy")
    np = pytest.importorskip("numpy")

    rw2_portrait = tmp_path / "portrait_shot.rw2"
    rw2_portrait.write_bytes(b"SYNTHETIC_PORTRAIT_RW2")

    # 传感器未旋转原始尺寸为 400(宽)×300(高)，竖拍 flip=6，LibRaw postprocess 输出已是旋转后的 300(宽)×400(高)
    def _make_libraw_oriented_array(h: int, w: int) -> Any:
        arr = np.full((h, w, 3), (40, 40, 45), dtype=np.uint8)
        # 在 LibRaw 已摆正的左上角写入亮青色标记块 (10, 220, 250)
        arr[0:20, 0:20] = (10, 220, 250)
        return arr

    # 场景 A：LibRaw 半尺寸 (150×200) 与全尺寸 (300×400) 竖拍输出不应被二次旋转回横幅
    with patch(
        "rawpy.imread",
        side_effect=lambda _s: _FakeRawContext(
            sizes=_FakeRawSizes(width=400, height=300, flip=6),
            thumb=None,
            half_rgb_factory=lambda: _make_libraw_oriented_array(200, 150),
            full_rgb_factory=lambda: _make_libraw_oriented_array(400, 300),
        ),
    ):
        dec_half = decode_image_file(
            rw2_portrait,
            raw_options=RawDecodeOptions(display_mode=RawDisplayMode.LIBRAW),
            raw_full_size=False,
        )
        assert dec_half.image.width() == 150
        assert dec_half.image.height() == 200
        assert dec_half.original_width == 300
        assert dec_half.original_height == 400
        tl_half = dec_half.image.pixelColor(5, 5)
        assert (tl_half.red(), tl_half.green(), tl_half.blue()) == (10, 220, 250)

        dec_full = decode_image_file(
            rw2_portrait,
            raw_options=RawDecodeOptions(display_mode=RawDisplayMode.LIBRAW),
            raw_full_size=True,
        )
        assert dec_full.image.width() == 300
        assert dec_full.image.height() == 400
        tl_full = dec_full.image.pixelColor(5, 5)
        assert (tl_full.red(), tl_full.green(), tl_full.blue()) == (10, 220, 250)

    # 场景 B1：内嵌 JPEG 为横幅 200×150 且自带内部 EXIF Orientation=6，同时 raw.sizes.flip=6 -> 只转 1 次变为 150×200
    jpeg_with_inner_exif = _make_jpeg_bytes(200, 150, (60, 60, 60), exif_orientation=6)
    with patch(
        "rawpy.imread",
        side_effect=lambda _s: _FakeRawContext(
            sizes=_FakeRawSizes(width=400, height=300, flip=6),
            thumb=_FakeRawThumb(format=rawpy.ThumbFormat.JPEG, data=jpeg_with_inner_exif),
            half_rgb_factory=lambda: _make_libraw_oriented_array(200, 150),
        ),
    ):
        dec_b1 = decode_image_file(
            rw2_portrait,
            raw_options=RawDecodeOptions(display_mode=RawDisplayMode.EMBEDDED),
        )
        assert dec_b1.image.width() == 150
        assert dec_b1.image.height() == 200

    # 场景 B2：内嵌 JPEG 已被机身固件预旋转为竖幅 150×200 (EXIF Orientation=1)，且 raw.sizes.flip=6 -> 不得再转第 2 次
    jpeg_already_portrait = _make_jpeg_bytes(
        150, 200, (60, 60, 60), exif_orientation=1, top_left_marker=(20, 240, 100)
    )
    with patch(
        "rawpy.imread",
        side_effect=lambda _s: _FakeRawContext(
            sizes=_FakeRawSizes(width=400, height=300, flip=6),
            thumb=_FakeRawThumb(format=rawpy.ThumbFormat.JPEG, data=jpeg_already_portrait),
            half_rgb_factory=lambda: _make_libraw_oriented_array(200, 150),
        ),
    ):
        dec_b2 = decode_image_file(
            rw2_portrait,
            raw_options=RawDecodeOptions(display_mode=RawDisplayMode.EMBEDDED),
        )
        assert dec_b2.image.width() == 150
        assert dec_b2.image.height() == 200
        tl_b2 = dec_b2.image.pixelColor(5, 5)
        assert tl_b2.green() > 210 and tl_b2.red() < 50

    # 场景 B3：内嵌 JPEG 为未旋转横幅 200×150 且无内部 EXIF (Orientation=1)，靠 raw.sizes.flip=6 旋转 1 次为 150×200
    jpeg_unrotated_no_exif = _make_jpeg_bytes(200, 150, (60, 60, 60), exif_orientation=1)
    with patch(
        "rawpy.imread",
        side_effect=lambda _s: _FakeRawContext(
            sizes=_FakeRawSizes(width=400, height=300, flip=6),
            thumb=_FakeRawThumb(format=rawpy.ThumbFormat.JPEG, data=jpeg_unrotated_no_exif),
            half_rgb_factory=lambda: _make_libraw_oriented_array(200, 150),
        ),
    ):
        dec_b3 = decode_image_file(
            rw2_portrait,
            raw_options=RawDecodeOptions(display_mode=RawDisplayMode.EMBEDDED),
        )
        assert dec_b3.image.width() == 150
        assert dec_b3.image.height() == 200


@pytest.mark.skipif(not RAWPY_AVAILABLE, reason="rawpy not installed")
def test_main_window_progressive_3_stage_raw_histogram_picker_and_mode_switch(
    tmp_path: Path,
) -> None:
    """端到端验证：第一步内嵌占位 -> 第二步半尺寸真实解码（直方图与取色器基于真实解码）-> ≥100%缩放/放大镜触发第三步全尺寸 -> 右键模式切换。"""
    app = _ensure_qapp()
    rawpy = pytest.importorskip("rawpy")
    np = pytest.importorskip("numpy")

    rw2_file = tmp_path / "P1000888.RW2"
    rw2_file.write_bytes(b"SYNTHETIC_PROGRESSIVE_RW2")

    # 用三种截然不同的纯色区分三阶段数据源：
    # Stage 1 内嵌预览 = 纯红 (240, 20, 20)
    # Stage 2 半尺寸 LibRaw (800×600) = 纯绿 (20, 210, 40)
    # Stage 3 全尺寸 LibRaw (1600×1200) = 纯蓝 (30, 80, 245)
    emb_red_jpeg = _make_jpeg_bytes(640, 480, (240, 20, 20))
    half_green = np.full((600, 800, 3), (20, 210, 40), dtype=np.uint8)
    full_blue = np.full((1200, 1600, 3), (30, 80, 245), dtype=np.uint8)
    call_log: dict[str, Any] = {}

    def _fake_imread(_src: Any) -> _FakeRawContext:
        return _FakeRawContext(
            sizes=_FakeRawSizes(width=1600, height=1200, flip=0),
            thumb=_FakeRawThumb(format=rawpy.ThumbFormat.JPEG, data=emb_red_jpeg),
            half_rgb_factory=lambda: half_green.copy(),
            full_rgb_factory=lambda: full_blue.copy(),
            call_log=call_log,
            postprocess_delay_sec=0.05,
        )

    cfg_mgr = ConfigManager(config_path=tmp_path / "config.json")
    cfg = cfg_mgr.load()
    cfg.single_instance = False
    cfg.thumbnail_cache_dir = str(tmp_path / "thumbs")
    cfg.zoom_mode = ZoomMode.FIT_WINDOW

    with patch("rawpy.imread", side_effect=_fake_imread):
        win = MainWindow(
            config_manager=cfg_mgr,
            ipc_server_name=f"KanTu_RAW_{uuid.uuid4().hex[:8]}",
        )
        win.resize(900, 650)  # 视口小于 1600×1200，适应窗口缩放比例 < 100%
        win.show()
        win.open_path(rw2_file)

        # 等待第二步半尺寸真实解码完成并计算完直方图与元数据
        timer = QElapsedTimer()
        timer.start()
        while timer.elapsed() < 3000:
            app.processEvents()
            if (
                win.current_decoded is not None
                and win.current_decoded.raw_source_label == RAW_SOURCE_LIBRAW_HALF
                and win.info_panel.histogram_widget.histogram_data is not None
                and win.info_panel.current_metadata is not None
                and win.info_panel.current_metadata.decode_source == RAW_SOURCE_LIBRAW_HALF
            ):
                break
            time.sleep(0.01)

        assert win.current_decoded is not None
        assert win.current_decoded.raw_source_label == RAW_SOURCE_LIBRAW_HALF
        assert win.osd_overlay.status_badge_text == ""
        assert win.image_view.zoom_factor < 0.99

        # 在未达到 100% 缩放且未开启放大镜前，绝不应提前触发耗时的全尺寸解码
        full_calls_before = [
            c for c in call_log.get("postprocess_calls", []) if not c.get("half_size", True)
        ]
        assert len(full_calls_before) == 0

        # 验证直方图与像素取色器均严格基于真实解码后的绿色画面（而非红色内嵌预览）
        hist_half = win.info_panel.histogram_widget.histogram_data
        assert hist_half is not None
        assert hist_half.g_bins[210] > 0 and hist_half.r_bins[240] == 0
        sample_half = win.image_view.sample_current_cursor_pixel()
        assert sample_half is not None and sample_half.hex_rgb == "#14D228"

        # 触发局部放大镜（或缩放到 ≥100%）：应自动触发第三步全尺寸 AHD 解码并原地无闪烁替换
        win.toggle_loupe_lock()
        timer.restart()
        while timer.elapsed() < 3000:
            app.processEvents()
            if (
                win.current_decoded is not None
                and win.current_decoded.raw_source_label == RAW_SOURCE_LIBRAW_FULL
                and win.info_panel.histogram_widget.histogram_data is not None
                and win.info_panel.histogram_widget.histogram_data.b_bins[245] > 0
            ):
                break
            time.sleep(0.01)

        assert win.current_decoded.raw_source_label == RAW_SOURCE_LIBRAW_FULL
        assert win.current_decoded.image.width() == 1600
        assert win.current_decoded.image.height() == 1200
        sample_full = win.image_view.sample_current_cursor_pixel()
        assert sample_full is not None and sample_full.hex_rgb == "#1E50F5"

        # 验证右键菜单包含“📷 RAW 显示方式”子菜单，且切换到“相机内嵌预览”后立即显示机内风格红图
        ctx_menu = build_potplayer_context_menu(win)
        menu_titles = [act.text() for act in ctx_menu.actions() if act.menu() is not None]
        assert any("RAW" in t for t in menu_titles)

        win.set_raw_display_mode(RawDisplayMode.EMBEDDED)
        timer.restart()
        while timer.elapsed() < 2000:
            app.processEvents()
            if (
                win.current_decoded is not None
                and win.current_decoded.raw_source_label == RAW_SOURCE_EMBEDDED
            ):
                break
            time.sleep(0.01)

        assert win.current_decoded.raw_source_label == RAW_SOURCE_EMBEDDED
        sample_emb = win.image_view.sample_current_cursor_pixel()
        assert sample_emb is not None and sample_emb.color.red() > 225

        win.close()


@pytest.mark.skipif(not RAWPY_AVAILABLE, reason="rawpy not installed")
def test_rapid_raw_navigation_discards_stale_results(tmp_path: Path) -> None:
    """验证快速连按方向键切换多张 RAW 时，过期的占位图与慢速解码结果被全部丢弃，不会覆盖最终图片。"""
    app = _ensure_qapp()
    rawpy = pytest.importorskip("rawpy")
    np = pytest.importorskip("numpy")

    raw_paths: list[Path] = []
    for idx in range(8):
        p = tmp_path / f"burst_{idx:02d}.rw2"
        p.write_bytes(f"RAW_BURST_{idx}".encode("ascii"))
        raw_paths.append(p)

    def _fake_imread(src: Any) -> _FakeRawContext:
        src_str = str(src)
        idx = int(Path(src_str).stem.split("_")[1])
        # 让前几张图解码更慢，模拟并发乱序完成竞争场景
        delay = 0.06 if idx < 7 else 0.01
        color = (idx * 25, 100, 200)
        emb = _make_jpeg_bytes(160, 120, (250, idx * 20, 10))
        arr = np.full((120, 160, 3), color, dtype=np.uint8)
        return _FakeRawContext(
            sizes=_FakeRawSizes(width=320, height=240, flip=0),
            thumb=_FakeRawThumb(format=rawpy.ThumbFormat.JPEG, data=emb),
            half_rgb_factory=lambda a=arr: a.copy(),
            postprocess_delay_sec=delay,
        )

    with patch("rawpy.imread", side_effect=_fake_imread):
        engine = AsyncImageEngine(cache_limit_mb=128)
        received: list[tuple[Path, str, int]] = []

        def _on_ready(dec: Any) -> None:
            px_r = dec.image.pixelColor(20, 20).red()
            received.append((dec.path, dec.raw_source_label, px_r))

        engine.image_ready.connect(_on_ready)

        for p in raw_paths:
            engine.request_image(p, preload_neighbors=[])

        timer = QElapsedTimer()
        timer.start()
        while timer.elapsed() < 3000:
            app.processEvents()
            if received and (
                received[-1][0] == raw_paths[-1]
                and received[-1][1] == RAW_SOURCE_LIBRAW_HALF
            ):
                break
            time.sleep(0.01)

        # 再多等待片刻，确保早期慢速线程即使跑完也不会冒出来覆盖当前画面
        time.sleep(0.12)
        app.processEvents()
        engine.shutdown()

        assert received, "应收到最终图片的解码结果"
        final_path, final_source, final_red = received[-1]
        assert final_path == raw_paths[-1]
        assert final_source == RAW_SOURCE_LIBRAW_HALF
        assert final_red == 7 * 25
