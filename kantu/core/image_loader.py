"""统一图像解码接口、动图多帧/多页 TIFF 支持、可选插件探测与多线程预加载引擎。

阶段三新增能力：
1. GIF / 动态 WebP / APNG 多帧后台预合成解码（上限受控于 96MB 帧缓冲保护），
   支持 UI 零 I/O 流畅循环播放、暂停、0.25x~4.0x 变速以及 O(1) 逐帧前进与逐帧后退。
2. 多页 TIFF 文档页数识别与指定 `page_index` 按需异步翻页解码，避免多页高分扫描件一次性爆内存。
3. 识别并返回色彩模式（RGB / RGBA / 灰度 / CMYK / 索引色等）供右侧信息面板与 OSD 展示。
"""

from __future__ import annotations

import io
import math
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from PIL import Image, ImageSequence, UnidentifiedImageError
from PySide6.QtCore import (
    QBuffer,
    QByteArray,
    QIODevice,
    QObject,
    QPointF,
    QRect,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QColorSpace,
    QImage,
    QImageIOHandler,
    QImageReader,
    QPainter,
    QPen,
    QPolygonF,
)
from PySide6.QtSvg import QSvgRenderer

from kantu.app.config import RawDisplayMode, RawWhiteBalance
from kantu.core.archive import (
    is_archive_member_path,
    read_archive_member_bytes,
    split_archive_member_path,
)
from kantu.core.cache import DecodedImage, LRUMemoryCache
from kantu.core.playlist import normalize_path_key

Image.MAX_IMAGE_PIXELS = 1_000_000_000
QImageReader.setAllocationLimit(1024)

HUGE_IMAGE_DIM_THRESHOLD: Final[int] = 8192
HUGE_IMAGE_PIXELS_THRESHOLD: Final[int] = 36_000_000
DEFAULT_PREVIEW_MAX_DIM: Final[int] = 4096
DEFAULT_ROI_MAX_DIM: Final[int] = 3072
MAX_FULL_RAW_DIM: Final[int] = 16384

# RAW 解码器缓存协议版本号与标准显示来源文案
RAW_DECODER_VERSION: Final[str] = "raw_v2"
RAW_SOURCE_LIBRAW_HALF: Final[str] = "RAW · LibRaw 解码（半尺寸）"
RAW_SOURCE_LIBRAW_FULL: Final[str] = "RAW · LibRaw 解码（全尺寸）"
RAW_SOURCE_EMBEDDED: Final[str] = "RAW · 相机内嵌预览"
RAW_SOURCE_PLACEHOLDER: Final[str] = "RAW · 相机内嵌预览（RAW 解码中…）"


@dataclass(frozen=True, slots=True)
class RawDecodeOptions:
    """相机 RAW 解码配置快照（用于解码线程与缓存键隔离，避免全局状态）。"""

    display_mode: RawDisplayMode = RawDisplayMode.LIBRAW
    white_balance: RawWhiteBalance = RawWhiteBalance.CAMERA
    auto_bright: bool = True  # True 对应 LibRaw no_auto_bright=False（默认开启）

    def cache_signature(self, stage: str = "half") -> str:
        """生成带解码器版本号与模式参数的缓存键后缀。"""
        if self.display_mode == RawDisplayMode.EMBEDDED:
            return f"{RAW_DECODER_VERSION}:embedded"
        ab_flag = 1 if self.auto_bright else 0
        return (
            f"{RAW_DECODER_VERSION}:libraw"
            f":wb={self.white_balance.value}:ab={ab_flag}:{stage}"
        )

# 单个动图全帧预合成内存安全阈值（96 MB）与最大帧数保护
MAX_ANIMATION_BUFFER_BYTES: Final[int] = 96 * 1024 * 1024
MAX_ANIMATION_FRAMES: Final[int] = 500


def _probe_heif_plugin() -> bool:
    """尝试注册可选的 pillow-heif 插件，缺失时优雅降级。"""
    try:
        import pillow_heif  # type: ignore[import-not-found]

        pillow_heif.register_heif_opener()
        return True
    except Exception:
        return False


def _probe_rawpy_plugin() -> bool:
    """尝试探测可选的 rawpy 插件，缺失时优雅降级。"""
    try:
        import rawpy  # type: ignore[import-not-found]  # noqa: F401

        return True
    except Exception:
        return False


HEIF_AVAILABLE: Final[bool] = _probe_heif_plugin()
RAWPY_AVAILABLE: Final[bool] = _probe_rawpy_plugin()

_BASE_EXTENSIONS: Final[frozenset[str]] = frozenset(
    {
        ".jpg",
        ".jpeg",
        ".jpe",
        ".jfif",
        ".png",
        ".apng",
        ".bmp",
        ".dib",
        ".gif",
        ".webp",
        ".tif",
        ".tiff",
        ".ico",
        ".cur",
        ".svg",
        ".svgz",
        ".tga",
        ".icb",
        ".vda",
        ".vst",
        ".psd",
        ".ppm",
        ".pgm",
        ".pbm",
        ".xbm",
        ".xpm",
    }
)

_HEIF_EXTENSIONS: Final[frozenset[str]] = frozenset({".heic", ".heif", ".avif", ".hif"})
_RAW_EXTENSIONS: Final[frozenset[str]] = frozenset(
    {
        ".rw2",
        ".cr2",
        ".cr3",
        ".nef",
        ".nrw",
        ".arw",
        ".srf",
        ".sr2",
        ".dng",
        ".orf",
        ".raf",
        ".pef",
        ".srw",
        ".3fr",
        ".erf",
        ".kdc",
        ".mos",
        ".mrw",
        ".x3f",
    }
)


def is_raw_path(path: Path | str) -> bool:
    """判断本地路径或 ZIP/CBZ 压缩包内虚拟路径是否为相机 RAW 文件。"""
    split_res = split_archive_member_path(path)
    ext = (
        Path(split_res[1]).suffix.lower()
        if split_res is not None
        else Path(str(path)).suffix.lower()
    )
    return ext in _RAW_EXTENSIONS


def get_supported_extensions() -> set[str]:
    """返回当前运行环境下支持打开的全部图片扩展名集合（含小写点号前缀）。"""
    exts: set[str] = set(_BASE_EXTENSIONS)
    for fmt_bytes in QImageReader.supportedImageFormats():
        fmt = bytes(fmt_bytes).decode("ascii", errors="ignore").strip().lower()
        if fmt and fmt not in ("pdf",):
            exts.add(f".{fmt}")
    if HEIF_AVAILABLE:
        exts.update(_HEIF_EXTENSIONS)
    if RAWPY_AVAILABLE:
        exts.update(_RAW_EXTENSIONS)
    return exts


class _DecodeCancelledError(Exception):
    """内部异常：标识当前解码任务已被更新的导航请求取消。"""


def _check_cancel(cancel_check: Callable[[], bool] | None) -> None:
    if cancel_check is not None and cancel_check():
        raise _DecodeCancelledError()


def _describe_pil_mode(mode: str) -> str:
    """将 Pillow 色彩模式转换为易读说明。"""
    mapping = {
        "1": "黑白二值 (1-bit)",
        "L": "灰度 (8-bit)",
        "LA": "灰度+透明 (LA)",
        "P": "索引调色板 (8-bit)",
        "PA": "索引+透明 (PA)",
        "RGB": "RGB (24-bit)",
        "RGBA": "RGBA (32-bit 透明)",
        "CMYK": "CMYK (印刷四色)",
        "YCbCr": "YCbCr",
        "I": "整数灰度 (32-bit)",
        "I;16": "高位深灰度 (16-bit)",
        "F": "浮点灰度 (32-bit)",
    }
    return mapping.get(mode, mode)


def _describe_qimage_color_mode(qimg: QImage) -> str:
    """从 QImage 推断可读色彩模式。"""
    if qimg.isGrayscale():
        return f"灰度 ({qimg.depth()}-bit)"
    if qimg.hasAlphaChannel():
        return "RGBA (32-bit 透明)"
    return f"RGB ({max(24, qimg.depth())}-bit)"


def _is_srgb_profile_description(desc: str) -> bool:
    """判断 ICC 描述名是否已属于标准 sRGB 色彩空间。"""
    low = desc.strip().casefold()
    if not low:
        return False
    return (
        low in ("srgb", "srgb iec61966-2.1", "srgb built-in", "srgb color space profile")
        or (low.startswith("srgb") and "p3" not in low and "adobe" not in low and "linear" not in low)
    )


def _apply_qt_icc_to_srgb(qimg: QImage, enable_icc: bool) -> tuple[QImage, str]:
    """在工作线程中检测并转换 Qt QImage 内嵌 ICC 广色域配置（如 Display P3 / AdobeRGB）至 sRGB。"""
    cs = qimg.colorSpace()
    if not cs.isValid():
        return (qimg, "")

    desc = cs.description().strip()
    srgb_cs = QColorSpace(QColorSpace.NamedColorSpace.SRgb)
    is_already_srgb = (
        cs == srgb_cs
        or (
            cs.primaries() == QColorSpace.Primaries.SRgb
            and cs.transferFunction() == QColorSpace.TransferFunction.SRgb
        )
    )
    if is_already_srgb:
        return (qimg, desc or "sRGB")

    label_base = desc or "自定义 ICC"
    if not enable_icc:
        return (qimg, f"{label_base}（未转换）")

    work = qimg
    if work.format() in (
        QImage.Format.Format_Indexed8,
        QImage.Format.Format_Mono,
        QImage.Format.Format_MonoLSB,
    ):
        work = work.convertToFormat(
            QImage.Format.Format_ARGB32 if work.hasAlphaChannel() else QImage.Format.Format_RGB32
        )
        work.setColorSpace(cs)

    converted = work.convertedToColorSpace(srgb_cs)
    if not converted.isNull():
        return (converted, f"{label_base} → sRGB")
    return (qimg, label_base)


def _apply_pil_icc_to_srgb(pil_img: Image.Image, enable_icc: bool) -> tuple[Image.Image, str]:
    """在工作线程中使用 LittleCMS (PIL.ImageCms) 检测并转换非 sRGB 内嵌 ICC 广色域图像至 sRGB。"""
    icc_raw = pil_img.info.get("icc_profile")
    if not isinstance(icc_raw, (bytes, bytearray)) or not icc_raw:
        return (pil_img, "")

    try:
        from PIL import ImageCms

        src_prof = ImageCms.ImageCmsProfile(io.BytesIO(icc_raw))
        desc = (ImageCms.getProfileDescription(src_prof) or "").strip()
    except Exception:
        return (pil_img, "Embedded ICC")

    label_base = desc or "Embedded ICC"
    if pil_img.mode != "CMYK" and _is_srgb_profile_description(label_base):
        return (pil_img, label_base)

    if not enable_icc:
        return (pil_img, f"{label_base}（未转换）")

    try:
        from PIL import ImageCms

        srgb_prof = ImageCms.createProfile("sRGB")
        has_alpha = (
            pil_img.mode in ("RGBA", "LA", "PA", "RGBa")
            or (pil_img.mode == "P" and "transparency" in pil_img.info)
        )
        src_for_cms = pil_img
        if pil_img.mode == "P":
            src_for_cms = pil_img.convert("RGBA" if has_alpha else "RGB")
        elif pil_img.mode in ("1", "I", "I;16", "I;16L", "I;16B", "F"):
            return (pil_img, label_base)

        out_mode = "RGBA" if has_alpha else "RGB"
        converted = ImageCms.profileToProfile(
            src_for_cms,
            src_prof,
            srgb_prof,
            outputMode=out_mode,
        )
        if converted is not None:
            return (converted, f"{label_base} → sRGB")
    except Exception:
        pass
    return (pil_img, label_base)


def create_error_placeholder_image(width: int = 480, height: int = 320) -> QImage:
    """生成纯矢量绘制的深色错误占位图（不调用字体引擎，100% 线程安全）。"""
    img = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(QColor("#1c1c1e"))

    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    border_pen = QPen(QColor("#4a2c2c"), 2)
    painter.setPen(border_pen)
    painter.setBrush(QColor("#241c1c"))
    painter.drawRoundedRect(16, 16, width - 32, height - 32, 12, 12)

    cx = width / 2.0
    cy = height / 2.0 - 10.0
    triangle = QPolygonF(
        [
            QPointF(cx, cy - 46.0),
            QPointF(cx - 52.0, cy + 42.0),
            QPointF(cx + 52.0, cy + 42.0),
        ]
    )
    warn_pen = QPen(QColor("#e06c75"), 4.0)
    warn_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(warn_pen)
    painter.setBrush(QColor(224, 108, 117, 35))
    painter.drawPolygon(triangle)

    excl_pen = QPen(QColor("#e06c75"), 5.0)
    excl_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(excl_pen)
    painter.drawLine(QPointF(cx, cy - 16.0), QPointF(cx, cy + 14.0))
    painter.setBrush(QColor("#e06c75"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawEllipse(QPointF(cx, cy + 28.0), 3.5, 3.5)

    painter.end()
    return img


def _pil_to_qimage(pil_img: Image.Image) -> QImage:
    """将 Pillow Image 安全转换为拥有独立内存副本的 QImage。"""
    has_alpha = (
        pil_img.mode in ("RGBA", "LA", "PA", "RGBa")
        or (pil_img.mode == "P" and "transparency" in pil_img.info)
    )
    if has_alpha:
        rgba = pil_img.convert("RGBA")
        raw_bytes = rgba.tobytes("raw", "RGBA")
        qimg = QImage(
            raw_bytes,
            rgba.width,
            rgba.height,
            rgba.width * 4,
            QImage.Format.Format_RGBA8888,
        )
        return qimg.copy()

    if pil_img.mode in ("I;16", "I;16L", "I;16B", "I"):
        arr_img = pil_img.point(lambda x: x * (1.0 / 256.0)).convert("L").convert("RGB")
        raw_bytes = arr_img.tobytes("raw", "RGB")
        qimg = QImage(
            raw_bytes,
            arr_img.width,
            arr_img.height,
            arr_img.width * 3,
            QImage.Format.Format_RGB888,
        )
        return qimg.copy()

    rgb = pil_img.convert("RGB")
    raw_bytes = rgb.tobytes("raw", "RGB")
    qimg = QImage(
        raw_bytes,
        rgb.width,
        rgb.height,
        rgb.width * 3,
        QImage.Format.Format_RGB888,
    )
    return qimg.copy()


def _swaps_dimensions(transform: QImageIOHandler.Transformation) -> bool:
    return bool(transform & QImageIOHandler.Transformation.TransformationRotate90)


def _compute_scaled_size(width: int, height: int, max_dim: int) -> tuple[int, int]:
    if width <= 0 or height <= 0:
        return (1, 1)
    longest = max(width, height)
    if longest <= max_dim:
        return (width, height)
    ratio = max_dim / float(longest)
    return (max(1, round(width * ratio)), max(1, round(height * ratio)))


def _apply_pil_orientation(img: Image.Image, orientation: int) -> Image.Image:
    """按 EXIF Orientation (1..8) 标准显式执行无损几何变换。"""
    method_map = {
        2: Image.Transpose.FLIP_LEFT_RIGHT,
        3: Image.Transpose.ROTATE_180,
        4: Image.Transpose.FLIP_TOP_BOTTOM,
        5: Image.Transpose.TRANSPOSE,
        6: Image.Transpose.ROTATE_270,
        7: Image.Transpose.TRANSVERSE,
        8: Image.Transpose.ROTATE_90,
    }
    transpose_op = method_map.get(orientation)
    return img.transpose(transpose_op) if transpose_op is not None else img


def _decode_svg(path: Path, max_dim: int) -> DecodedImage:
    """使用 QSvgRenderer 矢量渲染 SVG/SVGZ。"""
    file_size = path.stat().st_size
    renderer = QSvgRenderer(str(path))
    if not renderer.isValid():
        raise ValueError("无效或损坏的 SVG 文件")

    default_size = renderer.defaultSize()
    orig_w = default_size.width() if default_size.width() > 0 else 1024
    orig_h = default_size.height() if default_size.height() > 0 else 1024

    render_w, render_h = orig_w, orig_h
    if max(render_w, render_h) < 1024:
        scale_up = 1024.0 / max(render_w, render_h)
        render_w = max(1, round(render_w * scale_up))
        render_h = max(1, round(render_h * scale_up))
    elif max(render_w, render_h) > max_dim:
        render_w, render_h = _compute_scaled_size(render_w, render_h, max_dim)

    image = QImage(render_w, render_h, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    renderer.render(painter)
    painter.end()

    return DecodedImage(
        path=path,
        image=image,
        original_width=render_w,
        original_height=render_h,
        file_size=file_size,
        format_name="SVG",
        color_mode="SVG 矢量 (RGBA)",
        is_downsampled=False,
    )


def _decode_animated_if_applicable(
    path: Path,
    file_size: int,
    cancel_check: Callable[[], bool] | None,
) -> DecodedImage | None:
    """检测并在后台预合成 GIF / 动态 WebP / APNG 的全部帧；若仅单帧静态图则返回 None。"""
    _check_cancel(cancel_check)
    with Image.open(path) as src_img:
        is_anim = bool(getattr(src_img, "is_animated", False))
        total_raw_frames = int(getattr(src_img, "n_frames", 1) or 1)
        if not is_anim or total_raw_frames <= 1:
            return None

        fmt_name = (src_img.format or path.suffix.lstrip(".") or "ANIM").upper()
        orig_w, orig_h = src_img.width, src_img.height
        orig_mode_desc = _describe_pil_mode(src_img.mode)

        frame_limit = min(total_raw_frames, MAX_ANIMATION_FRAMES)
        est_frame_bytes = max(1, orig_w * orig_h * 4)
        est_total_bytes = est_frame_bytes * frame_limit

        # 若超长/高分辨率动图预计超过 96MB 帧缓冲上限，自动等比缩放单帧尺寸以保护内存
        target_size: tuple[int, int] | None = None
        if est_total_bytes > MAX_ANIMATION_BUFFER_BYTES:
            ratio = math.sqrt(MAX_ANIMATION_BUFFER_BYTES / float(est_total_bytes))
            tw = max(1, round(orig_w * ratio))
            th = max(1, round(orig_h * ratio))
            target_size = (tw, th)

        default_dur = int(src_img.info.get("duration", 100) or 100)
        frames: list[QImage] = []
        durations: list[int] = []

        for idx, frame in enumerate(ImageSequence.Iterator(src_img)):
            if idx >= frame_limit:
                break
            _check_cancel(cancel_check)

            raw_dur = int(frame.info.get("duration", default_dur) or default_dur)
            # 遵循浏览器 GIF89a 规范：0ms 或 <=15ms 的异常帧间隔统一按 100ms 播放
            norm_dur = 100 if raw_dur <= 15 else min(60_000, raw_dur)

            rgba_frame = frame.convert("RGBA")
            if target_size is not None:
                rgba_frame = rgba_frame.resize(target_size, Image.Resampling.BILINEAR)
            frames.append(_pil_to_qimage(rgba_frame))
            durations.append(norm_dur)

        if not frames:
            return None

        return DecodedImage(
            path=path,
            image=frames[0],
            original_width=orig_w,
            original_height=orig_h,
            file_size=file_size,
            format_name=fmt_name,
            color_mode=orig_mode_desc,
            is_downsampled=(target_size is not None),
            is_animated=True,
            frames=frames,
            frame_durations_ms=durations,
            page_count=len(frames),
            page_index=0,
        )


def _decode_multipage_tiff(
    path: Path,
    file_size: int,
    page_index: int,
    max_preview_dim: int,
    cancel_check: Callable[[], bool] | None,
    icc_enabled: bool = True,
) -> DecodedImage | None:
    """检测并按需解码多页 TIFF 的第 `page_index` 页；若仅单页且 `page_index==0` 可返回 None 走常规通道。"""
    _check_cancel(cancel_check)
    with Image.open(path) as src_img:
        n_pages = max(1, int(getattr(src_img, "n_frames", 1) or 1))
        if n_pages <= 1 and page_index == 0:
            return None

        clamped_page = max(0, min(page_index, n_pages - 1))
        src_img.seek(clamped_page)
        _check_cancel(cancel_check)

        fmt_name = (src_img.format or "TIFF").upper()
        color_desc = _describe_pil_mode(src_img.mode)

        exif = src_img.getexif()
        orientation = int(exif.get(0x0112, 1))
        swapped = orientation in (5, 6, 7, 8)
        orig_w = src_img.height if swapped else src_img.width
        orig_h = src_img.width if swapped else src_img.height

        is_huge = (
            orig_w > HUGE_IMAGE_DIM_THRESHOLD
            or orig_h > HUGE_IMAGE_DIM_THRESHOLD
            or (orig_w * orig_h) > HUGE_IMAGE_PIXELS_THRESHOLD
        )

        working = src_img.copy()
        if "icc_profile" in src_img.info and "icc_profile" not in working.info:
            working.info["icc_profile"] = src_img.info["icc_profile"]
        if is_huge:
            working.thumbnail((max_preview_dim, max_preview_dim), Image.Resampling.BILINEAR)
        if orientation != 1:
            working = _apply_pil_orientation(working, orientation)
        working, icc_label = _apply_pil_icc_to_srgb(working, icc_enabled)
        _check_cancel(cancel_check)
        qimg = _pil_to_qimage(working)

        return DecodedImage(
            path=path,
            image=qimg,
            original_width=orig_w,
            original_height=orig_h,
            file_size=file_size,
            format_name=fmt_name,
            color_mode=color_desc,
            is_downsampled=is_huge,
            is_animated=False,
            page_count=n_pages,
            page_index=clamped_page,
            icc_profile_name=icc_label,
        )


def _apply_libraw_flip(img: Image.Image, libraw_flip: int) -> Image.Image:
    """按 LibRaw `raw.sizes.flip` 传感器方向码旋转内嵌预览图（仅用于缺少内部 EXIF 旋转标签的内嵌预览）。"""
    if libraw_flip == 3:
        return img.transpose(Image.Transpose.ROTATE_180)
    if libraw_flip == 5:
        return img.transpose(Image.Transpose.ROTATE_90)   # 逆时针 90° (270° CW)
    if libraw_flip == 6:
        return img.transpose(Image.Transpose.ROTATE_270)  # 顺时针 90°
    return img


def _numpy_rgb_to_qimage(rgb_array: Any) -> QImage:
    """将 LibRaw 输出的 8-bit sRGB 连续内存数组直接封装拷贝为 QImage，免去 Pillow 中转开销。"""
    try:
        import numpy as np

        contig = np.ascontiguousarray(rgb_array, dtype=np.uint8)
        if contig.ndim == 3 and contig.shape[2] == 3:
            h, w = int(contig.shape[0]), int(contig.shape[1])
            bytes_per_line = int(contig.strides[0])
            qimg = QImage(
                contig.data,
                w,
                h,
                bytes_per_line,
                QImage.Format.Format_RGB888,
            )
            return qimg.copy()
    except Exception:
        pass
    return _pil_to_qimage(Image.fromarray(rgb_array))


def _resolve_raw_oriented_sensor_size(sizes: Any) -> tuple[int, int, int]:
    """从 LibRaw `raw.sizes` 读取经方向校正后的目标传感器宽高与原始 `flip` 码。"""
    libraw_flip = int(getattr(sizes, "flip", 0) or 0)
    raw_w = int(getattr(sizes, "width", 0) or 0)
    raw_h = int(getattr(sizes, "height", 0) or 0)
    if raw_w > 0 and raw_h > 0:
        if libraw_flip in (5, 6):
            return (raw_h, raw_w, libraw_flip)
        return (raw_w, raw_h, libraw_flip)
    iw = int(getattr(sizes, "iwidth", 0) or 0)
    ih = int(getattr(sizes, "iheight", 0) or 0)
    return (max(0, iw), max(0, ih), libraw_flip)


def _extract_raw_embedded_preview(
    path: Path,
    file_size: int,
    max_preview_dim: int,
    cancel_check: Callable[[], bool] | None,
    raw_bytes: bytes | None = None,
    as_placeholder: bool = False,
) -> DecodedImage | None:
    """提取 RAW 相机内嵌 JPEG/Bitmap 预览图（保证竖拍最多只旋转一次，无可用内嵌图时返回 None）。"""
    import rawpy  # type: ignore[import-not-found]

    _check_cancel(cancel_check)
    source_obj: Any = io.BytesIO(raw_bytes) if raw_bytes is not None else str(path)
    split_res = split_archive_member_path(path)
    ext_source = Path(split_res[1]) if split_res is not None else Path(str(path))
    fmt_label = ext_source.suffix.lstrip(".").upper() or "RAW"

    with rawpy.imread(source_obj) as raw:
        sensor_w, sensor_h, libraw_flip = _resolve_raw_oriented_sensor_size(raw.sizes)
        thumb = raw.extract_thumb()
        _check_cancel(cancel_check)
        pil_preview: Image.Image | None = None

        if thumb.format == rawpy.ThumbFormat.JPEG:
            with Image.open(io.BytesIO(thumb.data)) as opened:
                inner_exif = opened.getexif()
                inner_orient = int(inner_exif.get(0x0112, 1))
                if inner_orient != 1:
                    # 内嵌 JPEG 自带 EXIF 方向标签：仅按该标签旋转一次，绝不叠加 libraw_flip
                    pil_preview = _apply_pil_orientation(opened.copy(), inner_orient)
                elif libraw_flip in (5, 6):
                    # 内嵌 JPEG 无旋转标签：仅当其长短边尚未被机身预旋转为竖幅时，才按传感器 flip 旋转一次
                    need_swap = (
                        sensor_w > 0
                        and sensor_h > 0
                        and sensor_w != sensor_h
                        and opened.width != opened.height
                        and ((opened.width > opened.height) != (sensor_w > sensor_h))
                    )
                    if need_swap or (sensor_w <= 0 and sensor_h <= 0):
                        pil_preview = _apply_libraw_flip(opened.copy(), libraw_flip)
                    else:
                        pil_preview = opened.copy()
                elif libraw_flip == 3:
                    pil_preview = _apply_libraw_flip(opened.copy(), 3)
                else:
                    pil_preview = opened.copy()
        elif (
            thumb.format == rawpy.ThumbFormat.BITMAP
            and hasattr(thumb.data, "shape")
            and max(int(thumb.data.shape[0]), int(thumb.data.shape[1])) >= 480
        ):
            bmp_pil = Image.fromarray(thumb.data)
            if libraw_flip in (5, 6):
                need_swap = (
                    sensor_w > 0
                    and sensor_h > 0
                    and sensor_w != sensor_h
                    and bmp_pil.width != bmp_pil.height
                    and ((bmp_pil.width > bmp_pil.height) != (sensor_w > sensor_h))
                )
                if need_swap or (sensor_w <= 0 and sensor_h <= 0):
                    bmp_pil = _apply_libraw_flip(bmp_pil, libraw_flip)
            elif libraw_flip == 3:
                bmp_pil = _apply_libraw_flip(bmp_pil, 3)
            pil_preview = bmp_pil

        if pil_preview is None:
            return None

        pw, ph = pil_preview.width, pil_preview.height
        if sensor_w > 0 and sensor_h > 0 and ((sensor_w > sensor_h) == (pw > ph) or pw == ph):
            rep_w = max(sensor_w, pw)
            rep_h = max(sensor_h, ph)
        else:
            rep_w, rep_h = pw, ph

        is_huge = (
            pw > HUGE_IMAGE_DIM_THRESHOLD
            or ph > HUGE_IMAGE_DIM_THRESHOLD
            or pw * ph > HUGE_IMAGE_PIXELS_THRESHOLD
        )
        if is_huge:
            tw, th = _compute_scaled_size(pw, ph, max_preview_dim)
            pil_preview = pil_preview.resize((tw, th), Image.Resampling.BILINEAR)

        _check_cancel(cancel_check)
        qimg = _pil_to_qimage(pil_preview)
        src_label = RAW_SOURCE_PLACEHOLDER if as_placeholder else RAW_SOURCE_EMBEDDED
        return DecodedImage(
            path=path,
            image=qimg,
            original_width=rep_w,
            original_height=rep_h,
            file_size=file_size,
            format_name=f"{fmt_label} (RAW)",
            color_mode=src_label,
            is_downsampled=(is_huge or rep_w > qimg.width()),
            raw_source_label=src_label,
            is_raw_placeholder=as_placeholder,
            can_upgrade_full_raw=False,
        )


def _decode_raw_libraw(
    path: Path,
    file_size: int,
    max_preview_dim: int,
    cancel_check: Callable[[], bool] | None,
    options: RawDecodeOptions,
    full_size: bool = False,
    raw_bytes: bytes | None = None,
) -> DecodedImage:
    """使用 LibRaw `raw.postprocess` 真实解码传感器 RAW 数据（绝不调用 `extract_thumb`，方向完全交给 LibRaw）。"""
    import rawpy  # type: ignore[import-not-found]

    _check_cancel(cancel_check)
    source_obj: Any = io.BytesIO(raw_bytes) if raw_bytes is not None else str(path)
    split_res = split_archive_member_path(path)
    ext_source = Path(split_res[1]) if split_res is not None else Path(str(path))
    fmt_label = ext_source.suffix.lstrip(".").upper() or "RAW"

    use_cam_wb = options.white_balance == RawWhiteBalance.CAMERA
    use_auto_wb = options.white_balance == RawWhiteBalance.AUTO
    no_auto_bright = not options.auto_bright

    with rawpy.imread(source_obj) as raw:
        sensor_w, sensor_h, _ = _resolve_raw_oriented_sensor_size(raw.sizes)
        _check_cancel(cancel_check)

        # 不传 user_flip，方向完全由 LibRaw 根据传感器元数据自动旋转一次，严禁后续再次手动旋转
        rgb_array = raw.postprocess(
            half_size=(not full_size),
            use_camera_wb=use_cam_wb,
            use_auto_wb=use_auto_wb,
            output_color=rawpy.ColorSpace.sRGB,
            output_bps=8,
            demosaic_algorithm=rawpy.DemosaicAlgorithm.AHD,
            no_auto_bright=no_auto_bright,
        )
        _check_cancel(cancel_check)

    qimg = _numpy_rgb_to_qimage(rgb_array)
    out_w, out_h = qimg.width(), qimg.height()

    if full_size:
        orig_w, orig_h = out_w, out_h
        cap_dim = MAX_FULL_RAW_DIM
    else:
        if sensor_w > 0 and sensor_h > 0:
            if (sensor_w > sensor_h) != (out_w > out_h) and out_w != out_h:
                sensor_w, sensor_h = sensor_h, sensor_w
            orig_w = max(sensor_w, out_w)
            orig_h = max(sensor_h, out_h)
        else:
            orig_w, orig_h = out_w * 2, out_h * 2
        cap_dim = max_preview_dim

    if out_w > cap_dim or out_h > cap_dim:
        tw, th = _compute_scaled_size(out_w, out_h, cap_dim)
        qimg = qimg.scaled(
            tw,
            th,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )

    src_label = RAW_SOURCE_LIBRAW_FULL if full_size else RAW_SOURCE_LIBRAW_HALF
    wb_tag = "相机白平衡" if use_cam_wb else "自动白平衡"
    return DecodedImage(
        path=path,
        image=qimg,
        original_width=orig_w,
        original_height=orig_h,
        file_size=file_size,
        format_name=f"{fmt_label} (RAW)",
        color_mode=f"sRGB (8-bit · {wb_tag})",
        is_downsampled=(not full_size) or (qimg.width() < orig_w),
        raw_source_label=src_label,
        is_raw_placeholder=False,
        can_upgrade_full_raw=(not full_size),
    )


def _decode_raw(
    path: Path,
    file_size: int,
    max_preview_dim: int,
    cancel_check: Callable[[], bool] | None,
    raw_bytes: bytes | None = None,
    raw_options: RawDecodeOptions | None = None,
    raw_full_size: bool = False,
) -> DecodedImage:
    """相机 RAW 解码分发器：默认执行 LibRaw 真实解码；仅在用户选定“相机内嵌预览”模式时输出内嵌 JPEG。"""
    opts = raw_options or RawDecodeOptions()
    if opts.display_mode == RawDisplayMode.EMBEDDED:
        try:
            embedded = _extract_raw_embedded_preview(
                path=path,
                file_size=file_size,
                max_preview_dim=max_preview_dim,
                cancel_check=cancel_check,
                raw_bytes=raw_bytes,
                as_placeholder=False,
            )
            if embedded is not None and embedded.is_valid:
                return embedded
        except _DecodeCancelledError:
            raise
        except Exception:
            pass
        # 少数无内嵌预览图的 DNG/RAW 文件自动回退到 LibRaw 半尺寸解码
        return _decode_raw_libraw(
            path=path,
            file_size=file_size,
            max_preview_dim=max_preview_dim,
            cancel_check=cancel_check,
            options=opts,
            full_size=False,
            raw_bytes=raw_bytes,
        )

    return _decode_raw_libraw(
        path=path,
        file_size=file_size,
        max_preview_dim=max_preview_dim,
        cancel_check=cancel_check,
        options=opts,
        full_size=raw_full_size,
        raw_bytes=raw_bytes,
    )


def extract_raw_placeholder_file(
    path: Path,
    cancel_check: Callable[[], bool] | None = None,
    max_preview_dim: int = DEFAULT_PREVIEW_MAX_DIM,
) -> DecodedImage | None:
    """渐进式第一步专用：毫秒级提取 RAW 内嵌预览作为临时占位图（失败或无内嵌图时静默返回 None）。"""
    if not RAWPY_AVAILABLE or not is_raw_path(path):
        return None
    try:
        _check_cancel(cancel_check)
        if is_archive_member_path(path):
            raw_bytes, uncomp_size, _ = read_archive_member_bytes(path)
            if not raw_bytes:
                return None
            return _extract_raw_embedded_preview(
                path=path,
                file_size=uncomp_size or len(raw_bytes),
                max_preview_dim=max_preview_dim,
                cancel_check=cancel_check,
                raw_bytes=raw_bytes,
                as_placeholder=True,
            )
        st = path.stat()
        if st.st_size <= 0:
            return None
        return _extract_raw_embedded_preview(
            path=path,
            file_size=st.st_size,
            max_preview_dim=max_preview_dim,
            cancel_check=cancel_check,
            raw_bytes=None,
            as_placeholder=True,
        )
    except Exception:
        return None


def _decode_with_qt(
    path: Path,
    file_size: int,
    max_preview_dim: int,
    cancel_check: Callable[[], bool] | None,
    icc_enabled: bool = True,
) -> DecodedImage | None:
    """优先使用 Qt C++ QImageReader 高速解码静态单帧图像，并在后台自动应用 ICC 色彩管理。"""
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    if not reader.canRead():
        return None

    _check_cancel(cancel_check)
    fmt_bytes = reader.format()
    fmt_name = (
        bytes(fmt_bytes).decode("ascii", errors="ignore").upper()
        or path.suffix.lstrip(".").upper()
        or "IMAGE"
    )

    raw_size = reader.size()
    transform = reader.transformation()
    is_downsampled = False

    if raw_size.isValid() and raw_size.width() > 0 and raw_size.height() > 0:
        raw_w, raw_h = raw_size.width(), raw_size.height()
        if _swaps_dimensions(transform):
            orig_w, orig_h = raw_h, raw_w
        else:
            orig_w, orig_h = raw_w, raw_h

        is_huge = (
            orig_w > HUGE_IMAGE_DIM_THRESHOLD
            or orig_h > HUGE_IMAGE_DIM_THRESHOLD
            or (orig_w * orig_h) > HUGE_IMAGE_PIXELS_THRESHOLD
        )
        if is_huge:
            scaled_w, scaled_h = _compute_scaled_size(orig_w, orig_h, max_preview_dim)
            reader.setScaledSize(QSize(scaled_w, scaled_h))
            is_downsampled = True
    else:
        orig_w, orig_h = 0, 0

    _check_cancel(cancel_check)
    qimg = reader.read()
    if qimg.isNull():
        return None

    _check_cancel(cancel_check)
    qimg, icc_label = _apply_qt_icc_to_srgb(qimg, icc_enabled)
    if orig_w <= 0 or orig_h <= 0:
        orig_w, orig_h = qimg.width(), qimg.height()

    return DecodedImage(
        path=path,
        image=qimg,
        original_width=orig_w,
        original_height=orig_h,
        file_size=file_size,
        format_name=fmt_name,
        color_mode=_describe_qimage_color_mode(qimg),
        is_downsampled=is_downsampled,
        icc_profile_name=icc_label,
    )


def _decode_with_pillow(
    path: Path,
    file_size: int,
    max_preview_dim: int,
    cancel_check: Callable[[], bool] | None,
    icc_enabled: bool = True,
) -> DecodedImage:
    """使用 Pillow 解码（覆盖 TGA、PSD、CMYK JPEG、16 位 TIFF、HEIC/AVIF 等）并应用 ICC 转换。"""
    _check_cancel(cancel_check)
    with Image.open(path) as src_img:
        fmt_name = (src_img.format or path.suffix.lstrip(".") or "IMAGE").upper()
        color_desc = _describe_pil_mode(src_img.mode)
        icc_bytes = src_img.info.get("icc_profile")
        exif = src_img.getexif()
        orientation = int(exif.get(0x0112, 1))
        swapped = orientation in (5, 6, 7, 8)
        orig_w = src_img.height if swapped else src_img.width
        orig_h = src_img.width if swapped else src_img.height

        is_huge = (
            orig_w > HUGE_IMAGE_DIM_THRESHOLD
            or orig_h > HUGE_IMAGE_DIM_THRESHOLD
            or (orig_w * orig_h) > HUGE_IMAGE_PIXELS_THRESHOLD
        )

        if is_huge:
            draft_target = (max_preview_dim, max_preview_dim)
            try:
                src_img.draft(None, draft_target)
            except Exception:
                pass
            _check_cancel(cancel_check)
            working = src_img.copy()
            working.thumbnail((max_preview_dim, max_preview_dim), Image.Resampling.BILINEAR)
            if orientation != 1:
                working = _apply_pil_orientation(working, orientation)
            if icc_bytes is not None and "icc_profile" not in working.info:
                working.info["icc_profile"] = icc_bytes
            working, icc_label = _apply_pil_icc_to_srgb(working, icc_enabled)
            _check_cancel(cancel_check)
            qimg = _pil_to_qimage(working)
        else:
            _check_cancel(cancel_check)
            transposed = (
                _apply_pil_orientation(src_img, orientation)
                if orientation != 1
                else src_img
            )
            orig_w, orig_h = transposed.width, transposed.height
            if icc_bytes is not None and "icc_profile" not in transposed.info:
                transposed.info["icc_profile"] = icc_bytes
            transposed, icc_label = _apply_pil_icc_to_srgb(transposed, icc_enabled)
            _check_cancel(cancel_check)
            qimg = _pil_to_qimage(transposed)

        return DecodedImage(
            path=path,
            image=qimg,
            original_width=orig_w,
            original_height=orig_h,
            file_size=file_size,
            format_name=fmt_name,
            color_mode=color_desc,
            is_downsampled=is_huge,
            icc_profile_name=icc_label,
        )


def _decode_from_memory_bytes(
    virtual_path: Path,
    member_ext: str,
    raw_bytes: bytes,
    file_size: int,
    max_preview_dim: int,
    page_index: int,
    cancel_check: Callable[[], bool] | None,
    raw_options: RawDecodeOptions | None = None,
    raw_full_size: bool = False,
    icc_enabled: bool = True,
) -> DecodedImage:
    """直接从内存字节流解码压缩包（ZIP / CBZ / 7Z / CB7 / RAR / CBR）内的单张图片，全程零临时文件落盘。"""
    _check_cancel(cancel_check)

    if member_ext in (".svg", ".svgz"):
        renderer = QSvgRenderer(QByteArray(raw_bytes))
        if not renderer.isValid():
            raise ValueError("压缩包内 SVG 数据损坏")
        def_sz = renderer.defaultSize()
        rw = def_sz.width() if def_sz.width() > 0 else 1024
        rh = def_sz.height() if def_sz.height() > 0 else 1024
        if max(rw, rh) < 1024:
            sc = 1024.0 / max(rw, rh)
            rw, rh = max(1, round(rw * sc)), max(1, round(rh * sc))
        elif max(rw, rh) > max_preview_dim:
            rw, rh = _compute_scaled_size(rw, rh, max_preview_dim)
        qimg = QImage(rw, rh, QImage.Format.Format_ARGB32_Premultiplied)
        qimg.fill(Qt.GlobalColor.transparent)
        painter = QPainter(qimg)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        renderer.render(painter)
        painter.end()
        return DecodedImage(
            path=virtual_path,
            image=qimg,
            original_width=rw,
            original_height=rh,
            file_size=file_size,
            format_name="SVG",
            color_mode="SVG 矢量 (RGBA)",
        )

    if member_ext in _RAW_EXTENSIONS and RAWPY_AVAILABLE:
        return _decode_raw(
            virtual_path,
            file_size,
            max_preview_dim,
            cancel_check,
            raw_bytes=raw_bytes,
            raw_options=raw_options,
            raw_full_size=raw_full_size,
        )

    # 常规漫画 JPG / PNG / WebP 优先通过 Qt QBuffer 内存高速解码
    if (
        page_index == 0
        and member_ext not in (".gif", ".psd", ".tga", ".heic", ".heif", ".avif", ".hif", ".tif", ".tiff")
    ):
        qba = QByteArray(raw_bytes)
        qbuf = QBuffer(qba)
        qbuf.open(QIODevice.OpenModeFlag.ReadOnly)
        reader = QImageReader(qbuf)
        reader.setAutoTransform(True)
        # 检查非动态单帧 WebP/PNG
        if reader.canRead() and reader.imageCount() <= 1:
            raw_sz = reader.size()
            tr = reader.transformation()
            is_down = False
            if raw_sz.isValid() and raw_sz.width() > 0 and raw_sz.height() > 0:
                orig_w = raw_sz.height() if _swaps_dimensions(tr) else raw_sz.width()
                orig_h = raw_sz.width() if _swaps_dimensions(tr) else raw_sz.height()
                if (
                    orig_w > HUGE_IMAGE_DIM_THRESHOLD
                    or orig_h > HUGE_IMAGE_DIM_THRESHOLD
                    or orig_w * orig_h > HUGE_IMAGE_PIXELS_THRESHOLD
                ):
                    sw, sh = _compute_scaled_size(orig_w, orig_h, max_preview_dim)
                    reader.setScaledSize(QSize(sw, sh))
                    is_down = True
            else:
                orig_w, orig_h = 0, 0
            _check_cancel(cancel_check)
            qimg = reader.read()
            qbuf.close()
            if not qimg.isNull():
                qimg, icc_label = _apply_qt_icc_to_srgb(qimg, icc_enabled)
                if orig_w <= 0 or orig_h <= 0:
                    orig_w, orig_h = qimg.width(), qimg.height()
                return DecodedImage(
                    path=virtual_path,
                    image=qimg,
                    original_width=orig_w,
                    original_height=orig_h,
                    file_size=file_size,
                    format_name=member_ext.lstrip(".").upper() or "IMAGE",
                    color_mode=_describe_qimage_color_mode(qimg),
                    is_downsampled=is_down,
                    icc_profile_name=icc_label,
                )

    # Pillow 内存流回退（覆盖压缩包内动图 GIF/WebP、多页 TIFF、PSD、TGA、HEIC 等）
    with Image.open(io.BytesIO(raw_bytes)) as src_img:
        fmt_name = (src_img.format or member_ext.lstrip(".") or "IMAGE").upper()
        color_desc = _describe_pil_mode(src_img.mode)
        is_anim = bool(getattr(src_img, "is_animated", False))
        n_frames = max(1, int(getattr(src_img, "n_frames", 1) or 1))

        if is_anim and n_frames > 1 and member_ext in (".gif", ".webp", ".png", ".apng"):
            frames: list[QImage] = []
            durations: list[int] = []
            default_dur = int(src_img.info.get("duration", 100) or 100)
            for idx, frame in enumerate(ImageSequence.Iterator(src_img)):
                if idx >= MAX_ANIMATION_FRAMES:
                    break
                _check_cancel(cancel_check)
                dur = int(frame.info.get("duration", default_dur) or default_dur)
                durations.append(100 if dur <= 15 else min(60_000, dur))
                frames.append(_pil_to_qimage(frame.convert("RGBA")))
            if frames:
                return DecodedImage(
                    path=virtual_path,
                    image=frames[0],
                    original_width=src_img.width,
                    original_height=src_img.height,
                    file_size=file_size,
                    format_name=fmt_name,
                    color_mode=color_desc,
                    is_animated=True,
                    frames=frames,
                    frame_durations_ms=durations,
                    page_count=len(frames),
                )

        target_page = max(0, min(page_index, n_frames - 1))
        if target_page > 0:
            src_img.seek(target_page)
        exif = src_img.getexif()
        orient = int(exif.get(0x0112, 1))
        swapped = orient in (5, 6, 7, 8)
        orig_w = src_img.height if swapped else src_img.width
        orig_h = src_img.width if swapped else src_img.height
        is_huge = (
            orig_w > HUGE_IMAGE_DIM_THRESHOLD
            or orig_h > HUGE_IMAGE_DIM_THRESHOLD
            or orig_w * orig_h > HUGE_IMAGE_PIXELS_THRESHOLD
        )
        work = src_img.copy()
        if "icc_profile" in src_img.info and "icc_profile" not in work.info:
            work.info["icc_profile"] = src_img.info["icc_profile"]
        if is_huge:
            work.thumbnail((max_preview_dim, max_preview_dim), Image.Resampling.BILINEAR)
        if orient != 1:
            work = _apply_pil_orientation(work, orient)
        work, icc_label = _apply_pil_icc_to_srgb(work, icc_enabled)
        _check_cancel(cancel_check)
        qimg = _pil_to_qimage(work)
        return DecodedImage(
            path=virtual_path,
            image=qimg,
            original_width=orig_w,
            original_height=orig_h,
            file_size=file_size,
            format_name=fmt_name,
            color_mode=color_desc,
            is_downsampled=is_huge,
            page_count=n_frames,
            page_index=target_page,
            icc_profile_name=icc_label,
        )


def decode_image_file(
    path: Path,
    cancel_check: Callable[[], bool] | None = None,
    max_preview_dim: int = DEFAULT_PREVIEW_MAX_DIM,
    page_index: int = 0,
    raw_options: RawDecodeOptions | None = None,
    raw_full_size: bool = False,
    icc_enabled: bool = True,
) -> DecodedImage:
    """统一同步解码入口（同时支持本地磁盘文件与 ZIP/CBZ/7Z/CB7/RAR/CBR 压缩包内虚拟路径）。"""
    _check_cancel(cancel_check)

    # 分支 A：压缩包内部虚拟条目免解压内存解码
    if is_archive_member_path(path):
        split_res = split_archive_member_path(path)
        member_ext = Path(split_res[1]).suffix.lower() if split_res else ""
        try:
            raw_bytes, uncomp_size, _ = read_archive_member_bytes(path)
            if not raw_bytes:
                return DecodedImage(
                    path=path,
                    image=create_error_placeholder_image(),
                    original_width=0,
                    original_height=0,
                    file_size=0,
                    format_name="EMPTY",
                    error="压缩包内该图片条目为空（0 字节）",
                )
            return _decode_from_memory_bytes(
                virtual_path=path,
                member_ext=member_ext,
                raw_bytes=raw_bytes,
                file_size=uncomp_size or len(raw_bytes),
                max_preview_dim=max_preview_dim,
                page_index=page_index,
                cancel_check=cancel_check,
                raw_options=raw_options,
                raw_full_size=raw_full_size,
                icc_enabled=icc_enabled,
            )
        except _DecodeCancelledError:
            raise
        except Exception as exc:
            return DecodedImage(
                path=path,
                image=create_error_placeholder_image(),
                original_width=0,
                original_height=0,
                file_size=0,
                format_name="ARCHIVE",
                error=f"无法读取压缩包内图片：{exc}",
            )

    try:
        st = path.stat()
        file_size = st.st_size
    except OSError as exc:
        return DecodedImage(
            path=path,
            image=create_error_placeholder_image(),
            original_width=0,
            original_height=0,
            file_size=0,
            format_name="ERROR",
            error=f"无法读取文件：{exc.strerror or exc}",
        )

    if file_size == 0:
        return DecodedImage(
            path=path,
            image=create_error_placeholder_image(),
            original_width=0,
            original_height=0,
            file_size=0,
            format_name="EMPTY",
            error="文件大小为 0 字节（空文件）",
        )

    ext = path.suffix.lower()

    try:
        if ext in (".svg", ".svgz"):
            return _decode_svg(path, max_preview_dim)

        if ext in _RAW_EXTENSIONS and RAWPY_AVAILABLE:
            return _decode_raw(
                path,
                file_size,
                max_preview_dim,
                cancel_check,
                raw_options=raw_options,
                raw_full_size=raw_full_size,
            )

        # 1. 动态图（GIF / 动态 WebP / APNG）多帧预合成检测
        if ext in (".gif", ".webp", ".png", ".apng") and page_index == 0:
            anim_decoded = _decode_animated_if_applicable(path, file_size, cancel_check)
            if anim_decoded is not None and anim_decoded.is_valid:
                return anim_decoded

        # 2. 多页 TIFF 文档检测与按页解码
        if ext in (".tif", ".tiff"):
            tiff_decoded = _decode_multipage_tiff(
                path,
                file_size,
                page_index=page_index,
                max_preview_dim=max_preview_dim,
                cancel_check=cancel_check,
                icc_enabled=icc_enabled,
            )
            if tiff_decoded is not None and tiff_decoded.is_valid:
                return tiff_decoded

        # 3. 常规单帧静态图像优先走高速 Qt QImageReader，特殊格式走 Pillow
        if ext not in (".psd", ".tga", ".heic", ".heif", ".avif", ".hif"):
            qt_decoded = _decode_with_qt(
                path,
                file_size,
                max_preview_dim,
                cancel_check,
                icc_enabled=icc_enabled,
            )
            if qt_decoded is not None and qt_decoded.is_valid:
                return qt_decoded

        return _decode_with_pillow(
            path,
            file_size,
            max_preview_dim,
            cancel_check,
            icc_enabled=icc_enabled,
        )

    except _DecodeCancelledError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, RuntimeError) as exc:
        return DecodedImage(
            path=path,
            image=create_error_placeholder_image(),
            original_width=0,
            original_height=0,
            file_size=file_size,
            format_name=ext.lstrip(".").upper() or "UNKNOWN",
            error=f"文件已损坏或格式不受支持（{exc}）",
        )
    except Exception as exc:
        return DecodedImage(
            path=path,
            image=create_error_placeholder_image(),
            original_width=0,
            original_height=0,
            file_size=file_size,
            format_name=ext.lstrip(".").upper() or "UNKNOWN",
            error=f"解码失败：{exc}",
        )


def decode_high_res_roi(
    path: Path,
    scene_rect: QRect,
    original_width: int,
    original_height: int,
    max_tile_dim: int = DEFAULT_ROI_MAX_DIM,
    cancel_check: Callable[[], bool] | None = None,
) -> tuple[QRect, QImage] | None:
    """按需解码超大图片（如 20000×20000）的指定高清局部区域（ROI）。"""
    _check_cancel(cancel_check)
    bounds = QRect(0, 0, original_width, original_height)
    clamped = scene_rect.intersected(bounds)
    if clamped.isEmpty() or clamped.width() <= 0 or clamped.height() <= 0:
        return None

    target_w, target_h = _compute_scaled_size(clamped.width(), clamped.height(), max_tile_dim)

    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    if (
        reader.canRead()
        and reader.transformation() == QImageIOHandler.Transformation.TransformationNone
    ):
        reader.setClipRect(clamped)
        if target_w != clamped.width() or target_h != clamped.height():
            reader.setScaledSize(QSize(target_w, target_h))
        _check_cancel(cancel_check)
        patch = reader.read()
        if not patch.isNull():
            return (clamped, patch)

    _check_cancel(cancel_check)
    try:
        with Image.open(path) as src_img:
            exif = src_img.getexif()
            orientation = int(exif.get(0x0112, 1))
            work = _apply_pil_orientation(src_img, orientation) if orientation != 1 else src_img
            _check_cancel(cancel_check)
            box = (
                clamped.x(),
                clamped.y(),
                clamped.x() + clamped.width(),
                clamped.y() + clamped.height(),
            )
            cropped = work.crop(box)
            if target_w != clamped.width() or target_h != clamped.height():
                cropped = cropped.resize((target_w, target_h), Image.Resampling.BILINEAR)
            _check_cancel(cancel_check)
            return (clamped, _pil_to_qimage(cropped))
    except _DecodeCancelledError:
        raise
    except Exception:
        return None


def make_image_cache_key(
    path: Path,
    page_index: int = 0,
    raw_options: RawDecodeOptions | None = None,
    raw_stage: str = "half",
    icc_enabled: bool = True,
) -> str:
    """计算内存 LRU 缓存键；对 RAW 文件附加解码器签名，对常规图在关闭 ICC 时隔离缓存键。"""
    base = normalize_path_key(path)
    if is_raw_path(path):
        opts = raw_options or RawDecodeOptions()
        return f"{base}#raw={opts.cache_signature(stage=raw_stage)}"
    key = base if page_index <= 0 else f"{base}#page={page_index}"
    return key if icc_enabled else f"{key}#icc=0"


def _make_cache_key(
    path: Path,
    page_index: int = 0,
    raw_options: RawDecodeOptions | None = None,
    raw_stage: str = "half",
    icc_enabled: bool = True,
) -> str:
    return make_image_cache_key(
        path=path,
        page_index=page_index,
        raw_options=raw_options,
        raw_stage=raw_stage,
        icc_enabled=icc_enabled,
    )


class _DecodeSignals(QObject):
    """后台解码任务回传 UI 主线程的信号载体。"""

    placeholder_ready = Signal(int, object)         # generation, DecodedImage (Stage 1 RAW 内嵌占位)
    primary_ready = Signal(int, object)             # generation, DecodedImage (常规或 Stage 2 半尺寸真实解码)
    full_raw_ready = Signal(int, object)            # generation, DecodedImage (Stage 3 全尺寸 AHD 解码)
    dual_ready = Signal(int, object, object)        # generation, DecodedImage, DecodedImage
    roi_ready = Signal(int, object, QRect, QImage)  # roi_gen, Path, clamped_rect, patch_img


class _RawPlaceholderRunnable(QRunnable):
    """渐进式第一步 Runnable：在独立轻量线程池提取 RAW 内嵌预览占位图，毫秒级响应切图。"""

    def __init__(
        self,
        generation: int,
        path: Path,
        cancel_event: threading.Event,
        signals: _DecodeSignals,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._generation = generation
        self._path = path
        self._cancel_event = cancel_event
        self._signals = signals

    def run(self) -> None:
        if self._cancel_event.is_set():
            return
        placeholder = extract_raw_placeholder_file(
            path=self._path,
            cancel_check=self._cancel_event.is_set,
        )
        if placeholder is None or not placeholder.is_valid or self._cancel_event.is_set():
            return
        try:
            self._signals.placeholder_ready.emit(self._generation, placeholder)
        except RuntimeError:
            pass


class _ImageDecodeRunnable(QRunnable):
    """主图或预加载解码 Runnable（支持 RAW 半尺寸真实解码与快速连翻预加载防抢占退避）。"""

    def __init__(
        self,
        generation: int,
        path: Path,
        page_index: int,
        cache_key: str,
        is_primary: bool,
        raw_options: RawDecodeOptions,
        icc_enabled: bool,
        cache: LRUMemoryCache[str, DecodedImage],
        cancel_event: threading.Event,
        signals: _DecodeSignals | None,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._generation = generation
        self._path = path
        self._page_index = page_index
        self._cache_key = cache_key
        self._is_primary = is_primary
        self._raw_options = raw_options
        self._icc_enabled = icc_enabled
        self._cache = cache
        self._cancel_event = cancel_event
        self._signals = signals

    def run(self) -> None:
        if self._cancel_event.is_set():
            return

        # 针对高开销 LibRaw 邻居预加载：等待 60ms 确认用户已停留在当前图，避免长按方向键连翻时耗尽 CPU
        if (
            not self._is_primary
            and is_raw_path(self._path)
            and self._raw_options.display_mode == RawDisplayMode.LIBRAW
        ):
            if self._cancel_event.wait(0.06):
                return

        cached = self._cache.get(self._cache_key)
        if cached is not None:
            if self._is_primary and self._signals is not None and not self._cancel_event.is_set():
                try:
                    self._signals.primary_ready.emit(self._generation, cached)
                except RuntimeError:
                    pass
            return

        try:
            decoded = decode_image_file(
                path=self._path,
                cancel_check=self._cancel_event.is_set,
                page_index=self._page_index,
                raw_options=self._raw_options,
                raw_full_size=False,
                icc_enabled=self._icc_enabled,
            )
        except _DecodeCancelledError:
            return

        if self._cancel_event.is_set():
            return

        if decoded.is_valid:
            self._cache.put(self._cache_key, decoded, decoded.byte_size)

        if self._is_primary and self._signals is not None and not self._cancel_event.is_set():
            try:
                self._signals.primary_ready.emit(self._generation, decoded)
            except RuntimeError:
                pass


class _RawFullDecodeRunnable(QRunnable):
    """渐进式第三步 Runnable：仅在用户缩放到 ≥100% 或使用放大镜时后台执行 LibRaw 全尺寸 AHD 解码。"""

    def __init__(
        self,
        generation: int,
        path: Path,
        cache_key: str,
        raw_options: RawDecodeOptions,
        cache: LRUMemoryCache[str, DecodedImage],
        cancel_event: threading.Event,
        signals: _DecodeSignals,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._generation = generation
        self._path = path
        self._cache_key = cache_key
        self._raw_options = raw_options
        self._cache = cache
        self._cancel_event = cancel_event
        self._signals = signals

    def run(self) -> None:
        if self._cancel_event.is_set():
            return
        cached = self._cache.get(self._cache_key)
        if cached is not None:
            if not self._cancel_event.is_set():
                try:
                    self._signals.full_raw_ready.emit(self._generation, cached)
                except RuntimeError:
                    pass
            return

        try:
            decoded = decode_image_file(
                path=self._path,
                cancel_check=self._cancel_event.is_set,
                raw_options=self._raw_options,
                raw_full_size=True,
            )
        except _DecodeCancelledError:
            return

        if self._cancel_event.is_set():
            return

        if decoded.is_valid:
            self._cache.put(self._cache_key, decoded, decoded.byte_size)
            try:
                self._signals.full_raw_ready.emit(self._generation, decoded)
            except RuntimeError:
                pass


class _DualImageDecodeRunnable(QRunnable):
    """双页漫画模式下在后台同时准备左右两张页码图像并一次性同步回传。"""

    def __init__(
        self,
        generation: int,
        first_path: Path,
        second_path: Path,
        raw_options: RawDecodeOptions,
        icc_enabled: bool,
        cache: LRUMemoryCache[str, DecodedImage],
        cancel_event: threading.Event,
        signals: _DecodeSignals,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._generation = generation
        self._first_path = first_path
        self._second_path = second_path
        self._raw_options = raw_options
        self._icc_enabled = icc_enabled
        self._cache = cache
        self._cancel_event = cancel_event
        self._signals = signals

    def _load_one(self, path: Path) -> DecodedImage:
        if is_raw_path(path) and self._raw_options.display_mode == RawDisplayMode.LIBRAW:
            full_k = _make_cache_key(
                path, 0, self._raw_options, raw_stage="full", icc_enabled=self._icc_enabled
            )
            c_full = self._cache.get(full_k)
            if c_full is not None:
                return c_full
        ckey = _make_cache_key(
            path, 0, self._raw_options, raw_stage="half", icc_enabled=self._icc_enabled
        )
        cached = self._cache.get(ckey)
        if cached is not None:
            return cached
        decoded = decode_image_file(
            path=path,
            cancel_check=self._cancel_event.is_set,
            raw_options=self._raw_options,
            raw_full_size=False,
            icc_enabled=self._icc_enabled,
        )
        if decoded.is_valid and not self._cancel_event.is_set():
            self._cache.put(ckey, decoded, decoded.byte_size)
        return decoded

    def run(self) -> None:
        if self._cancel_event.is_set():
            return
        try:
            dec1 = self._load_one(self._first_path)
            if self._cancel_event.is_set():
                return
            dec2 = self._load_one(self._second_path)
        except _DecodeCancelledError:
            return

        if not self._cancel_event.is_set():
            try:
                self._signals.dual_ready.emit(self._generation, dec1, dec2)
            except RuntimeError:
                pass


class _RoiDecodeRunnable(QRunnable):
    """超大图片高清局部切片按需解码 Runnable。"""

    def __init__(
        self,
        roi_gen: int,
        path: Path,
        scene_rect: QRect,
        orig_w: int,
        orig_h: int,
        cancel_event: threading.Event,
        signals: _DecodeSignals,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._roi_gen = roi_gen
        self._path = path
        self._scene_rect = QRect(scene_rect)
        self._orig_w = orig_w
        self._orig_h = orig_h
        self._cancel_event = cancel_event
        self._signals = signals

    def run(self) -> None:
        if self._cancel_event.is_set():
            return
        try:
            res = decode_high_res_roi(
                path=self._path,
                scene_rect=self._scene_rect,
                original_width=self._orig_w,
                original_height=self._orig_h,
                cancel_check=self._cancel_event.is_set,
            )
        except _DecodeCancelledError:
            return

        if res is None or self._cancel_event.is_set():
            return

        clamped_rect, patch_img = res
        try:
            self._signals.roi_ready.emit(self._roi_gen, self._path, clamped_rect, patch_img)
        except RuntimeError:
            pass


class AsyncImageEngine(QObject):
    """主图异步解码、RAW 三阶段渐进式升级、AB 对比副图解码、LRU 内存缓存与前后邻居预加载调度引擎。"""

    image_ready = Signal(object)                   # DecodedImage（含 RAW 占位 -> 半尺寸 -> 全尺寸渐进升级）
    compare_image_ready = Signal(object)           # DecodedImage（AB 细节对比右侧视口专用）
    dual_images_ready = Signal(object, object)     # DecodedImage (page 1), DecodedImage (page 2)
    roi_patch_ready = Signal(Path, QRect, QImage)  # path, clamped_rect, patch_image

    def __init__(
        self,
        cache_limit_mb: int = 512,
        raw_options: RawDecodeOptions | None = None,
        icc_enabled: bool = True,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._raw_options: RawDecodeOptions = raw_options or RawDecodeOptions()
        self._icc_enabled: bool = icc_enabled
        self._cache: LRUMemoryCache[str, DecodedImage] = LRUMemoryCache(
            max_bytes=cache_limit_mb * 1024 * 1024
        )

        # 物理隔离四类线程池，确保快速连翻 RAW 时 Stage 1 内嵌占位与当前主图绝不被预加载或全尺寸任务阻塞
        cpu_count = os.cpu_count() or 4
        self._fast_pool = QThreadPool(self)
        self._fast_pool.setMaxThreadCount(2)

        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(max(2, min(4, cpu_count)))

        self._preload_pool = QThreadPool(self)
        self._preload_pool.setMaxThreadCount(max(1, min(2, cpu_count // 2)))

        self._detail_pool = QThreadPool(self)
        self._detail_pool.setMaxThreadCount(1)

        self._generation: int = 0
        self._current_stage: int = 0  # 0=未上屏, 1=RAW内嵌占位, 2=常规/半尺寸LibRaw, 3=全尺寸LibRaw
        self._cancel_event: threading.Event | None = None
        self._active_signals: dict[int, _DecodeSignals] = {}

        # AB 细节对比副视口 B 独立代次状态（共享 LRU 内存缓存，绝不干扰主视口 A）
        self._compare_generation: int = 0
        self._compare_stage: int = 0
        self._compare_cancel_event: threading.Event | None = None
        self._active_compare_signals: dict[int, _DecodeSignals] = {}
        self._compare_full_inflight_gen: int = -1
        self._compare_full_cancel_event: threading.Event | None = None
        self._active_compare_full_signals: dict[int, _DecodeSignals] = {}

        self._full_raw_inflight_gen: int = -1
        self._full_raw_cancel_event: threading.Event | None = None
        self._active_full_signals: dict[int, _DecodeSignals] = {}

        self._roi_generation: int = 0
        self._roi_cancel_event: threading.Event | None = None
        self._active_roi_signals: dict[int, _DecodeSignals] = {}

    @property
    def cache(self) -> LRUMemoryCache[str, DecodedImage]:
        return self._cache

    @property
    def raw_options(self) -> RawDecodeOptions:
        return self._raw_options

    @property
    def icc_enabled(self) -> bool:
        return self._icc_enabled

    @property
    def is_full_raw_decoding(self) -> bool:
        """当前代次是否正在后台执行第三步 RAW 全尺寸精解。"""
        return self._full_raw_inflight_gen == self._generation and self._generation > 0

    def set_raw_options(self, options: RawDecodeOptions) -> None:
        """更新 RAW 解码策略（缓存键自带模式与参数签名，旧模式缓存自动隔离失效）。"""
        self._raw_options = options

    def set_icc_enabled(self, enabled: bool) -> None:
        """动态开关 ICC 广色域色彩管理（缓存键自动隔离，支持原图与转换图零闪烁对比）。"""
        self._icc_enabled = bool(enabled)

    def set_cache_limit_mb(self, limit_mb: int) -> None:
        self._cache.set_max_bytes(max(64, limit_mb) * 1024 * 1024)

    def invalidate_path(self, path: Path) -> None:
        for icc_flag in (True, False):
            self._cache.remove(
                _make_cache_key(path, 0, self._raw_options, raw_stage="half", icc_enabled=icc_flag)
            )
            self._cache.remove(
                _make_cache_key(path, 0, self._raw_options, raw_stage="full", icc_enabled=icc_flag)
            )
        self._cache.remove(
            _make_cache_key(
                path,
                0,
                RawDecodeOptions(display_mode=RawDisplayMode.EMBEDDED),
                raw_stage="half",
            )
        )

    def request_image(
        self,
        target_path: Path,
        preload_neighbors: list[Path] | None = None,
        page_index: int = 0,
    ) -> bool:
        """请求显示 `target_path`，对未命中缓存的真实解码 RAW 自动启用“内嵌预览占位 -> 半尺寸真实解码”渐进管线。"""
        self.cancel_pending()

        self._generation += 1
        current_gen = self._generation
        self._current_stage = 0
        cancel_event = threading.Event()
        self._cancel_event = cancel_event

        is_libraw_target = (
            RAWPY_AVAILABLE
            and is_raw_path(target_path)
            and self._raw_options.display_mode == RawDisplayMode.LIBRAW
        )

        # 若该 RAW 的全尺寸解码结果已在 LRU 缓存中，直接 0ms 一步到位呈现全尺寸真实画面
        cached: DecodedImage | None = None
        if is_libraw_target:
            full_key = _make_cache_key(
                target_path,
                page_index,
                self._raw_options,
                raw_stage="full",
                icc_enabled=self._icc_enabled,
            )
            cached = self._cache.get(full_key)
            if cached is not None:
                self._current_stage = 3

        target_key = _make_cache_key(
            target_path,
            page_index,
            self._raw_options,
            raw_stage="half",
            icc_enabled=self._icc_enabled,
        )
        if cached is None:
            cached = self._cache.get(target_key)
            if cached is not None:
                self._current_stage = 2

        hit = cached is not None

        if cached is not None:
            self.image_ready.emit(cached)
        else:
            sig = _DecodeSignals()
            sig.placeholder_ready.connect(self._on_placeholder_ready)
            sig.primary_ready.connect(self._on_primary_ready)
            self._active_signals[current_gen] = sig

            # 渐进式第一步：在独立 _fast_pool 中毫秒级提取内嵌预览图先行占位
            if is_libraw_target:
                placeholder_task = _RawPlaceholderRunnable(
                    generation=current_gen,
                    path=target_path,
                    cancel_event=cancel_event,
                    signals=sig,
                )
                self._fast_pool.start(placeholder_task, 200)

            # 渐进式第二步（或常规图像解码）：在主解码池执行 LibRaw half_size=True 真实解码
            primary_task = _ImageDecodeRunnable(
                generation=current_gen,
                path=target_path,
                page_index=page_index,
                cache_key=target_key,
                is_primary=True,
                raw_options=self._raw_options,
                icc_enabled=self._icc_enabled,
                cache=self._cache,
                cancel_event=cancel_event,
                signals=sig,
            )
            self._pool.start(primary_task, 100)

        if preload_neighbors:
            self._schedule_preloads(
                generation=current_gen,
                neighbors=preload_neighbors,
                cancel_event=cancel_event,
            )

        return hit

    def request_compare_image(self, target_path: Path) -> bool:
        """AB 细节对比右侧视口 B 异步解码请求（共享 LRU 缓存并支持 RAW 渐进式上屏）。"""
        self.cancel_compare_pending()
        self._compare_generation += 1
        comp_gen = self._compare_generation
        self._compare_stage = 0
        cancel_event = threading.Event()
        self._compare_cancel_event = cancel_event

        is_libraw_target = (
            RAWPY_AVAILABLE
            and is_raw_path(target_path)
            and self._raw_options.display_mode == RawDisplayMode.LIBRAW
        )

        cached: DecodedImage | None = None
        if is_libraw_target:
            full_key = _make_cache_key(
                target_path, 0, self._raw_options, raw_stage="full", icc_enabled=self._icc_enabled
            )
            cached = self._cache.get(full_key)
            if cached is not None:
                self._compare_stage = 3

        target_key = _make_cache_key(
            target_path, 0, self._raw_options, raw_stage="half", icc_enabled=self._icc_enabled
        )
        if cached is None:
            cached = self._cache.get(target_key)
            if cached is not None:
                self._compare_stage = 2

        if cached is not None:
            self.compare_image_ready.emit(cached)
            return True

        sig = _DecodeSignals()
        sig.placeholder_ready.connect(self._on_compare_placeholder_ready)
        sig.primary_ready.connect(self._on_compare_primary_ready)
        self._active_compare_signals[comp_gen] = sig

        if is_libraw_target:
            self._fast_pool.start(
                _RawPlaceholderRunnable(
                    generation=comp_gen,
                    path=target_path,
                    cancel_event=cancel_event,
                    signals=sig,
                ),
                180,
            )

        self._pool.start(
            _ImageDecodeRunnable(
                generation=comp_gen,
                path=target_path,
                page_index=0,
                cache_key=target_key,
                is_primary=True,
                raw_options=self._raw_options,
                icc_enabled=self._icc_enabled,
                cache=self._cache,
                cancel_event=cancel_event,
                signals=sig,
            ),
            95,
        )
        return False

    def request_compare_full_raw(self, target_path: Path) -> str:
        """AB 对比右侧视口 B 放大至 ≥100% 时按需升级全尺寸 LibRaw 精解。"""
        if (
            not RAWPY_AVAILABLE
            or not is_raw_path(target_path)
            or self._raw_options.display_mode != RawDisplayMode.LIBRAW
            or self._compare_generation <= 0
        ):
            return "ignored"
        if self._compare_stage >= 3:
            return "hit"

        full_key = _make_cache_key(
            target_path, 0, self._raw_options, raw_stage="full", icc_enabled=self._icc_enabled
        )
        cached_full = self._cache.get(full_key)
        if cached_full is not None:
            self._compare_stage = 3
            self._compare_full_inflight_gen = -1
            self.compare_image_ready.emit(cached_full)
            return "hit"

        if self._compare_full_inflight_gen == self._compare_generation:
            return "inflight"

        if self._compare_full_cancel_event is not None:
            self._compare_full_cancel_event.set()
        comp_gen = self._compare_generation
        self._compare_full_inflight_gen = comp_gen
        full_cancel = threading.Event()
        self._compare_full_cancel_event = full_cancel

        sig = _DecodeSignals()
        sig.full_raw_ready.connect(self._on_compare_full_raw_ready)
        self._active_compare_full_signals[comp_gen] = sig

        self._detail_pool.start(
            _RawFullDecodeRunnable(
                generation=comp_gen,
                path=target_path,
                cache_key=full_key,
                raw_options=self._raw_options,
                cache=self._cache,
                cancel_event=full_cancel,
                signals=sig,
            ),
            55,
        )
        return "started"

    def cancel_compare_pending(self) -> None:
        if self._compare_cancel_event is not None:
            self._compare_cancel_event.set()
            self._compare_cancel_event = None
        if self._compare_full_cancel_event is not None:
            self._compare_full_cancel_event.set()
            self._compare_full_cancel_event = None
        self._compare_full_inflight_gen = -1

    def request_full_raw(self, target_path: Path) -> str:
        """渐进式第三步：仅在缩放到 ≥100% 或使用放大镜时请求后台 LibRaw 全尺寸 AHD 解码。

        返回值：`"hit"`（已命中全尺寸缓存）、`"inflight"`（当前图已在全尺寸解码中）、
        `"started"`（已启动后台全尺寸任务）或 `"ignored"`（非 LibRaw 模式）。
        """
        if (
            not RAWPY_AVAILABLE
            or not is_raw_path(target_path)
            or self._raw_options.display_mode != RawDisplayMode.LIBRAW
            or self._generation <= 0
        ):
            return "ignored"

        if self._current_stage >= 3:
            return "hit"

        full_key = _make_cache_key(target_path, 0, self._raw_options, raw_stage="full")
        cached_full = self._cache.get(full_key)
        if cached_full is not None:
            self._current_stage = 3
            self._full_raw_inflight_gen = -1
            self.image_ready.emit(cached_full)
            return "hit"

        if self._full_raw_inflight_gen == self._generation:
            return "inflight"

        self.cancel_full_raw()
        current_gen = self._generation
        self._full_raw_inflight_gen = current_gen
        full_cancel = threading.Event()
        self._full_raw_cancel_event = full_cancel

        sig = _DecodeSignals()
        sig.full_raw_ready.connect(self._on_full_raw_ready)
        self._active_full_signals[current_gen] = sig

        full_task = _RawFullDecodeRunnable(
            generation=current_gen,
            path=target_path,
            cache_key=full_key,
            raw_options=self._raw_options,
            cache=self._cache,
            cancel_event=full_cancel,
            signals=sig,
        )
        self._detail_pool.start(full_task, 60)
        return "started"

    def request_dual_images(
        self,
        first_path: Path,
        second_path: Path,
        preload_neighbors: list[Path] | None = None,
    ) -> bool:
        """双页漫画模式请求：若两页均命中内存缓存则 0ms 同步发出，否则后台一次性成对解码。"""
        self.cancel_pending()

        self._generation += 1
        current_gen = self._generation
        self._current_stage = 0
        cancel_event = threading.Event()
        self._cancel_event = cancel_event

        k1 = _make_cache_key(
            first_path, 0, self._raw_options, raw_stage="half", icc_enabled=self._icc_enabled
        )
        k2 = _make_cache_key(
            second_path, 0, self._raw_options, raw_stage="half", icc_enabled=self._icc_enabled
        )
        c1 = self._cache.get(k1)
        c2 = self._cache.get(k2)
        both_hit = c1 is not None and c2 is not None

        if c1 is not None and c2 is not None:
            self._current_stage = 2
            self.dual_images_ready.emit(c1, c2)
        else:
            sig = _DecodeSignals()
            sig.dual_ready.connect(self._on_dual_ready)
            self._active_signals[current_gen] = sig
            dual_task = _DualImageDecodeRunnable(
                generation=current_gen,
                first_path=first_path,
                second_path=second_path,
                raw_options=self._raw_options,
                icc_enabled=self._icc_enabled,
                cache=self._cache,
                cancel_event=cancel_event,
                signals=sig,
            )
            self._pool.start(dual_task, 100)

        if preload_neighbors:
            self._schedule_preloads(
                generation=current_gen,
                neighbors=preload_neighbors,
                cancel_event=cancel_event,
            )
        return both_hit

    def schedule_preloads_for_current(self, preload_neighbors: list[Path]) -> None:
        if not preload_neighbors:
            return
        if self._cancel_event is None or self._cancel_event.is_set():
            self._cancel_event = threading.Event()
        self._schedule_preloads(
            generation=self._generation,
            neighbors=preload_neighbors,
            cancel_event=self._cancel_event,
        )

    def request_roi(
        self,
        path: Path,
        scene_rect: QRect,
        original_width: int,
        original_height: int,
    ) -> None:
        if is_raw_path(path):
            return
        self.cancel_roi()
        self._roi_generation += 1
        roi_gen = self._roi_generation
        cancel_event = threading.Event()
        self._roi_cancel_event = cancel_event

        sig = _DecodeSignals()
        sig.roi_ready.connect(self._on_roi_ready)
        self._active_roi_signals[roi_gen] = sig

        task = _RoiDecodeRunnable(
            roi_gen=roi_gen,
            path=path,
            scene_rect=scene_rect,
            orig_w=original_width,
            orig_h=original_height,
            cancel_event=cancel_event,
            signals=sig,
        )
        self._detail_pool.start(task, 50)

    def cancel_full_raw(self) -> None:
        if self._full_raw_cancel_event is not None:
            self._full_raw_cancel_event.set()
            self._full_raw_cancel_event = None
        self._full_raw_inflight_gen = -1
        self._detail_pool.clear()

    def cancel_roi(self) -> None:
        if self._roi_cancel_event is not None:
            self._roi_cancel_event.set()
            self._roi_cancel_event = None

    def cancel_pending(self) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()
            self._cancel_event = None
        self._fast_pool.clear()
        self._pool.clear()
        self._preload_pool.clear()
        self.cancel_full_raw()
        self.cancel_roi()

    def shutdown(self) -> None:
        self.cancel_pending()
        self.cancel_compare_pending()
        for pool in (self._fast_pool, self._pool, self._preload_pool, self._detail_pool):
            pool.clear()
        for pool in (self._fast_pool, self._pool, self._preload_pool, self._detail_pool):
            pool.waitForDone(1500)

    def _schedule_preloads(
        self,
        generation: int,
        neighbors: list[Path],
        cancel_event: threading.Event,
    ) -> None:
        for idx, neighbor_path in enumerate(neighbors):
            n_key = _make_cache_key(
                neighbor_path,
                0,
                self._raw_options,
                raw_stage="half",
                icc_enabled=self._icc_enabled,
            )
            if self._cache.contains(n_key):
                continue
            preload_task = _ImageDecodeRunnable(
                generation=generation,
                path=neighbor_path,
                page_index=0,
                cache_key=n_key,
                is_primary=False,
                raw_options=self._raw_options,
                icc_enabled=self._icc_enabled,
                cache=self._cache,
                cancel_event=cancel_event,
                signals=None,
            )
            self._preload_pool.start(preload_task, max(1, 10 - idx))

    def _on_placeholder_ready(self, generation: int, decoded: object) -> None:
        # 仅当同一代次的 Stage 2 真实解码尚未上屏时，才允许显示 Stage 1 内嵌预览占位图
        if generation != self._generation or self._current_stage >= 2:
            return
        if isinstance(decoded, DecodedImage):
            self._current_stage = 1
            self.image_ready.emit(decoded)

    def _on_primary_ready(self, generation: int, decoded: object) -> None:
        self._active_signals.pop(generation, None)
        if generation != self._generation or self._current_stage >= 3:
            return
        if isinstance(decoded, DecodedImage):
            self._current_stage = 2
            self.image_ready.emit(decoded)

    def _on_full_raw_ready(self, generation: int, decoded: object) -> None:
        self._active_full_signals.pop(generation, None)
        if self._full_raw_inflight_gen == generation:
            self._full_raw_inflight_gen = -1
        if generation != self._generation:
            return
        if isinstance(decoded, DecodedImage) and decoded.is_valid:
            self._current_stage = 3
            self.image_ready.emit(decoded)

    def _on_dual_ready(self, generation: int, dec1: object, dec2: object) -> None:
        self._active_signals.pop(generation, None)
        if generation != self._generation:
            return
        if isinstance(dec1, DecodedImage) and isinstance(dec2, DecodedImage):
            self._current_stage = 2
            self.dual_images_ready.emit(dec1, dec2)

    def _on_roi_ready(
        self,
        roi_gen: int,
        path: object,
        clamped_rect: QRect,
        patch_img: QImage,
    ) -> None:
        self._active_roi_signals.pop(roi_gen, None)
        if roi_gen != self._roi_generation:
            return
        if isinstance(path, Path) and not patch_img.isNull():
            self.roi_patch_ready.emit(path, clamped_rect, patch_img)

    def _on_compare_placeholder_ready(self, generation: int, decoded: object) -> None:
        if generation != self._compare_generation or self._compare_stage >= 2:
            return
        if isinstance(decoded, DecodedImage):
            self._compare_stage = 1
            self.compare_image_ready.emit(decoded)

    def _on_compare_primary_ready(self, generation: int, decoded: object) -> None:
        self._active_compare_signals.pop(generation, None)
        if generation != self._compare_generation or self._compare_stage >= 3:
            return
        if isinstance(decoded, DecodedImage):
            self._compare_stage = 2
            self.compare_image_ready.emit(decoded)

    def _on_compare_full_raw_ready(self, generation: int, decoded: object) -> None:
        self._active_compare_full_signals.pop(generation, None)
        if self._compare_full_inflight_gen == generation:
            self._compare_full_inflight_gen = -1
        if generation != self._compare_generation:
            return
        if isinstance(decoded, DecodedImage) and decoded.is_valid:
            self._compare_stage = 3
            self.compare_image_ready.emit(decoded)
