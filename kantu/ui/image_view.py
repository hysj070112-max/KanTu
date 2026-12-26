"""基于 QGraphicsView 的高性能主图片显示画布。

阶段五完整版特性：
1. 双页并排漫画模式（支持“从左到右”与日漫“从右到左”阅读顺序，两页自动等高对齐并保留书脊间距）。
2. 局部高清放大镜（按住 `Z` 键、按住鼠标中键临时唤出，或 `Shift+Z` 常驻锁定）：
   实时显示光标周围像素级锐利放大镜片、中心十字准星、原图坐标 `(X, Y)`、`RGB(r, g, b)` 与 `#HEX` 颜色值及色块。
3. 独立光标像素坐标与颜色值浮标（按 `C` 键开关常驻，按 `Alt+C` 一键复制光标处 `#HEX` 色值）。
4. 完整保留鼠标中心平滑缩放、拖拽平移、屏幕恒定尺寸透明棋盘格、动图播放控制、视图无损旋转翻转、超大图片按需高清 ROI 切片及幻灯片交叉淡化过渡。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final

from PySide6.QtCore import (
    QEasingCurve,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QContextMenuEvent,
    QFont,
    QFontMetrics,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QResizeEvent,
    QTransform,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsPixmapItem,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from kantu.app.config import TransparentBgMode, WheelAction, ZoomMode
from kantu.app.i18n import Translator
from kantu.core.cache import DecodedImage

MIN_ZOOM_FACTOR: Final[float] = 0.01   # 1%
MAX_ZOOM_FACTOR: Final[float] = 64.0   # 6400%
ZOOM_STEP_RATIO: Final[float] = 1.20   # 键盘 +/- 单步缩放倍率
ANIM_SPEED_PRESETS: Final[tuple[float, ...]] = (0.25, 0.5, 1.0, 1.5, 2.0, 4.0)


@dataclass(frozen=True, slots=True)
class PixelSample:
    """光标下方采样到的原图像素坐标与色彩信息。"""

    orig_x: int
    orig_y: int
    buf_x: int
    buf_y: int
    color: QColor
    source_image: QImage
    page_tag: str = ""  # 双页模式下区分 "左页" / "右页"

    @property
    def hex_rgb(self) -> str:
        return f"#{self.color.red():02X}{self.color.green():02X}{self.color.blue():02X}"

    @property
    def rgb_text(self) -> str:
        if self.source_image.hasAlphaChannel():
            return f"RGBA({self.color.red()}, {self.color.green()}, {self.color.blue()}, {self.color.alpha()})"
        return f"RGB({self.color.red()}, {self.color.green()}, {self.color.blue()})"


def _build_checkerboard_brush(cell_px: int = 8) -> QBrush:
    tile = QPixmap(cell_px * 2, cell_px * 2)
    c_dark = QColor("#1b1b1e")
    c_light = QColor("#28282d")
    tile.fill(c_dark)
    painter = QPainter(tile)
    painter.fillRect(0, 0, cell_px, cell_px, c_light)
    painter.fillRect(cell_px, cell_px, cell_px, cell_px, c_light)
    painter.end()
    return QBrush(tile)


class ImageView(QGraphicsView):
    """主图像渲染画布。"""

    zoom_changed = Signal(float)
    viewport_synced_changed = Signal()
    transform_changed = Signal()
    animation_state_changed = Signal()
    loupe_state_changed = Signal(bool)
    prev_requested = Signal()
    next_requested = Signal()
    fullscreen_toggle_requested = Signal()
    context_menu_requested = Signal(QPoint)
    open_file_requested = Signal()
    open_folder_requested = Signal()
    viewport_mouse_moved = Signal(QPoint)
    roi_requested = Signal(Path, QRect, int, int)
    full_raw_requested = Signal(Path)

    def __init__(
        self,
        translator: Translator,
        zoom_mode: ZoomMode = ZoomMode.SHRINK_LARGE,
        wheel_action: WheelAction = WheelAction.NAVIGATE,
        transparent_bg: TransparentBgMode = TransparentBgMode.CHECKERBOARD,
        background_color: str = "#141414",
        smooth_scaling: bool = True,
        show_pixel_hud: bool = False,
        loupe_zoom: float = 4.0,
        show_welcome: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("ImageView")
        self._tr = translator

        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)

        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        self.setAcceptDrops(False)
        self.viewport().setAcceptDrops(False)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)

        # 显示配置
        self._zoom_mode: ZoomMode = zoom_mode
        self._wheel_action: WheelAction = wheel_action
        self._transparent_bg: TransparentBgMode = transparent_bg
        self._bg_color: QColor = QColor(background_color)
        self._smooth_scaling: bool = smooth_scaling
        self._checker_brush: QBrush = _build_checkerboard_brush(8)
        self._frameless_drag_mode: bool = False

        # 当前单页/双页图像状态
        self._current_decoded: DecodedImage | None = None
        self._secondary_decoded: DecodedImage | None = None
        self._is_dual_display: bool = False
        self._dual_rtl: bool = False
        self._orig_width: int = 0
        self._orig_height: int = 0
        self._preview_scale_ratio: float = 1.0
        self._has_alpha: bool = False
        self._zoom_factor: float = 1.0
        self._manual_zoom_active: bool = False
        self._wheel_nav_accum: int = 0

        # 视图无损旋转与镜像状态
        self._rotation_deg: int = 0
        self._flip_h: bool = False
        self._flip_v: bool = False

        # 放大镜与像素坐标拾色器状态
        self._loupe_key_held: bool = False
        self._loupe_mouse_held: bool = False
        self._loupe_locked: bool = False
        self._loupe_zoom: float = max(2.0, min(16.0, loupe_zoom))
        self._show_pixel_hud: bool = show_pixel_hud
        self._last_cursor_vp_pos: QPoint = QPoint(-1, -1)

        # 动图播放状态机
        self._anim_frames: list[QImage] = []
        self._anim_durations: list[int] = []
        self._anim_index: int = 0
        self._anim_playing: bool = False
        self._anim_speed: float = 1.0
        self._anim_timer = QTimer(self)
        self._anim_timer.setSingleShot(True)
        self._anim_timer.timeout.connect(self._advance_animation_tick)

        # 幻灯片淡入淡出过渡
        self._fade_snapshot: QPixmap | None = None
        self._fade_opacity: float = 0.0
        self._fade_anim = QVariantAnimation(self)
        self._fade_anim.setDuration(280)
        self._fade_anim.setStartValue(1.0)
        self._fade_anim.setEndValue(0.0)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.OutQuad)
        self._fade_anim.valueChanged.connect(self._on_fade_value_changed)
        self._fade_anim.finished.connect(self._on_fade_finished)

        # 图元层：主图 + 双页副图 + 超大图局部高清 ROI
        self._base_item = QGraphicsPixmapItem()
        self._secondary_item = QGraphicsPixmapItem()
        self._secondary_item.setVisible(False)
        self._roi_item = QGraphicsPixmapItem()
        self._roi_item.setZValue(1.0)
        self._roi_item.setVisible(False)
        self._scene.addItem(self._base_item)
        self._scene.addItem(self._secondary_item)
        self._scene.addItem(self._roi_item)
        self._apply_smooth_hint()

        # 左键平移与 AB 双视口同步状态
        self._is_panning: bool = False
        self._last_pan_pos: QPoint = QPoint()
        self._applying_viewport_sync: bool = False
        self._corner_badge_text: str = ""
        self._corner_badge_accent: QColor = QColor("#38bdf8")

        # 超大图高清 ROI 定时器
        self._roi_debounce_timer = QTimer(self)
        self._roi_debounce_timer.setSingleShot(True)
        self._roi_debounce_timer.setInterval(120)
        self._roi_debounce_timer.timeout.connect(self._emit_roi_if_needed)

        # 欢迎页浮层
        self._show_welcome = show_welcome
        self._welcome_card = self._build_welcome_overlay()
        if not self._show_welcome:
            self._welcome_card.setVisible(False)
        self._reposition_welcome_card()

    @property
    def zoom_factor(self) -> float:
        return self._zoom_factor

    @property
    def zoom_mode(self) -> ZoomMode:
        return self._zoom_mode

    @property
    def transparent_bg_mode(self) -> TransparentBgMode:
        return self._transparent_bg

    @property
    def has_image(self) -> bool:
        return self._current_decoded is not None

    @property
    def is_dual_display_active(self) -> bool:
        """当前画面是否正处于实际并排展示两张图片的状态。"""
        return self._is_dual_display and self._secondary_decoded is not None

    @property
    def rotation_degrees(self) -> int:
        return self._rotation_deg

    @property
    def is_flipped_horizontal(self) -> bool:
        return self._flip_h

    @property
    def is_flipped_vertical(self) -> bool:
        return self._flip_v

    @property
    def is_animated(self) -> bool:
        return len(self._anim_frames) > 1

    @property
    def is_animation_playing(self) -> bool:
        return self._anim_playing and self.is_animated

    @property
    def animation_frame_index(self) -> int:
        return self._anim_index

    @property
    def animation_frame_count(self) -> int:
        return len(self._anim_frames) if self.is_animated else 1

    @property
    def animation_speed(self) -> float:
        return self._anim_speed

    @property
    def is_loupe_active(self) -> bool:
        return (
            self._loupe_key_held or self._loupe_mouse_held or self._loupe_locked
        ) and self.has_image

    @property
    def is_loupe_locked(self) -> bool:
        return self._loupe_locked

    @property
    def is_pixel_hud_enabled(self) -> bool:
        return self._show_pixel_hud

    @property
    def current_decoded_image(self) -> DecodedImage | None:
        return self._current_decoded

    # -------------------- AB 双视口同步缩放/平移与角标 API --------------------

    def set_corner_badge(self, text: str, accent_hex: str = "#38bdf8") -> None:
        """设置或清空视口右上角状态胶囊（专用于 AB 对比模式区分 A 基准图 / B 对比图）。"""
        clean = text.strip()
        color = QColor(accent_hex)
        if not color.isValid():
            color = QColor("#38bdf8")
        if self._corner_badge_text == clean and self._corner_badge_accent == color:
            return
        self._corner_badge_text = clean
        self._corner_badge_accent = color
        self.viewport().update()

    def clear_image(self) -> None:
        """清空当前画布像素内容（例如 AB 对比副视口退出或无目标图时）。"""
        self._roi_debounce_timer.stop()
        self._clear_roi_overlay()
        self._stop_animation_internal()
        self._current_decoded = None
        self._secondary_decoded = None
        self._is_dual_display = False
        self._orig_width = 0
        self._orig_height = 0
        self._base_item.setPixmap(QPixmap())
        self._secondary_item.setPixmap(QPixmap())
        self._secondary_item.setVisible(False)
        self._welcome_card.setVisible(self._show_welcome)
        self.viewport().update()

    def get_normalized_viewport_state(self) -> tuple[float, float, float, int, int, bool] | None:
        """提取当前视口的归一化中心点 `(rel_cx, rel_cy)`、缩放倍率、原图尺寸与是否手动缩放。"""
        if not self.has_image or self._orig_width <= 0 or self._orig_height <= 0:
            return None
        vp_center_scene = self.mapToScene(self.viewport().rect().center())
        rel_cx = vp_center_scene.x() / float(self._orig_width)
        rel_cy = vp_center_scene.y() / float(self._orig_height)
        return (
            rel_cx,
            rel_cy,
            self._zoom_factor,
            self._orig_width,
            self._orig_height,
            self._manual_zoom_active or self._zoom_mode == ZoomMode.LOCKED,
        )

    def apply_synced_viewport_state(
        self,
        rel_cx: float,
        rel_cy: float,
        source_zoom: float,
        source_orig_w: int,
        source_orig_h: int,
        is_manual_zoom: bool,
    ) -> None:
        """由外部同步另一个对比视口的归一化中心点与等效视觉放大倍率（零循环信号反弹）。"""
        if not self.has_image or self._orig_width <= 0 or self._orig_height <= 0:
            return
        self._applying_viewport_sync = True
        try:
            if not is_manual_zoom:
                self._manual_zoom_active = False
                self._apply_auto_zoom()
            else:
                width_ratio = (
                    float(source_orig_w) / float(self._orig_width)
                    if source_orig_w > 0
                    else 1.0
                )
                target_zoom = max(
                    MIN_ZOOM_FACTOR,
                    min(MAX_ZOOM_FACTOR, source_zoom * width_ratio),
                )
                self._manual_zoom_active = True
                self._zoom_factor = target_zoom
                self._apply_smooth_hint()
                self.setTransform(self._compose_view_transform(target_zoom))
                self.centerOn(rel_cx * self._orig_width, rel_cy * self._orig_height)
                self._check_full_raw_upgrade_needed()
                self._schedule_roi_check()
            self.viewport().update()
        finally:
            self._applying_viewport_sync = False

    def _notify_viewport_synced(self) -> None:
        if not self._applying_viewport_sync and self.has_image:
            self.viewport_synced_changed.emit()

    # -------------------- 放大镜与像素拾色控制 --------------------

    def set_loupe_key_held(self, held: bool) -> None:
        """由主窗口按住/松开快捷键 `Z` 驱动临时放大镜显隐。"""
        if self._loupe_key_held == held:
            return
        self._loupe_key_held = held
        if self._last_cursor_vp_pos.x() < 0:
            self._last_cursor_vp_pos = self.viewport().rect().center()
        self.loupe_state_changed.emit(self.is_loupe_active)
        if self.is_loupe_active:
            self._check_full_raw_upgrade_needed()
        self.viewport().update()

    def toggle_loupe_lock(self) -> bool:
        """锁定或关闭常驻局部放大镜（`Shift+Z`）。"""
        self._loupe_locked = not self._loupe_locked
        if self._last_cursor_vp_pos.x() < 0:
            self._last_cursor_vp_pos = self.viewport().rect().center()
        self.loupe_state_changed.emit(self.is_loupe_active)
        if self.is_loupe_active:
            self._check_full_raw_upgrade_needed()
        self.viewport().update()
        return self._loupe_locked

    def set_loupe_zoom(self, ratio: float) -> None:
        self._loupe_zoom = max(2.0, min(16.0, float(ratio)))
        if self.is_loupe_active:
            self.viewport().update()

    def set_pixel_hud_enabled(self, enabled: bool) -> None:
        self._show_pixel_hud = enabled
        if self._last_cursor_vp_pos.x() < 0:
            self._last_cursor_vp_pos = self.viewport().rect().center()
        self.viewport().update()

    def sample_current_cursor_pixel(self) -> PixelSample | None:
        """采样当前鼠标指针（若未进入视口则取视口中心）下方的精确原图像素坐标与色彩。"""
        vp_pos = (
            self._last_cursor_vp_pos
            if self.viewport().rect().contains(self._last_cursor_vp_pos)
            else self.viewport().rect().center()
        )
        return self.sample_pixel_at_viewport_pos(vp_pos)

    def sample_pixel_at_viewport_pos(self, vp_pos: QPoint) -> PixelSample | None:
        """将视口坐标逆变换到对应单页/双页图像缓冲区，提取原图坐标与颜色值。"""
        if self._current_decoded is None or not self._current_decoded.is_valid:
            return None

        scene_pt = self.mapToScene(vp_pos)

        # 构建候选页列表：(pixmap_item, DecodedImage, QImage, 页标签)
        primary_qimg = (
            self._anim_frames[self._anim_index]
            if (self.is_animated and 0 <= self._anim_index < len(self._anim_frames))
            else self._current_decoded.image
        )
        candidates: list[tuple[QGraphicsPixmapItem, DecodedImage, QImage, str]] = []
        if self._is_dual_display and self._secondary_decoded is not None and self._secondary_item.isVisible():
            p1_tag = "右页" if self._dual_rtl else "左页"
            p2_tag = "左页" if self._dual_rtl else "右页"
            candidates.append((self._base_item, self._current_decoded, primary_qimg, p1_tag))
            candidates.append(
                (self._secondary_item, self._secondary_decoded, self._secondary_decoded.image, p2_tag)
            )
        else:
            candidates.append((self._base_item, self._current_decoded, primary_qimg, ""))

        for item, dec, qimg, tag in candidates:
            if qimg.isNull():
                continue
            local_pt = item.mapFromScene(scene_pt)
            bx = int(local_pt.x())
            by = int(local_pt.y())
            bw, bh = qimg.width(), qimg.height()
            if 0 <= bx < bw and 0 <= by < bh:
                ow = dec.original_width if dec.original_width > 0 else bw
                oh = dec.original_height if dec.original_height > 0 else bh
                orig_x = min(ow - 1, max(0, int(local_pt.x() * (ow / float(bw)))))
                orig_y = min(oh - 1, max(0, int(local_pt.y() * (oh / float(bh)))))
                return PixelSample(
                    orig_x=orig_x,
                    orig_y=orig_y,
                    buf_x=bx,
                    buf_y=by,
                    color=qimg.pixelColor(bx, by),
                    source_image=qimg,
                    page_tag=tag,
                )
        return None

    # -------------------- 基础模式设置与单页/双页上屏 --------------------

    def set_frameless_drag_mode(self, enabled: bool) -> None:
        self._frameless_drag_mode = enabled

    def set_zoom_mode(self, mode: ZoomMode) -> None:
        self._zoom_mode = mode
        self._manual_zoom_active = False
        if self._current_decoded is not None:
            self._apply_auto_zoom()

    def set_wheel_action(self, action: WheelAction) -> None:
        self._wheel_action = action
        self._wheel_nav_accum = 0

    def set_transparent_bg_mode(self, mode: TransparentBgMode) -> None:
        self._transparent_bg = mode
        self.viewport().update()

    def set_background_color(self, hex_color: str) -> None:
        color = QColor(hex_color)
        if color.isValid():
            self._bg_color = color
            self.viewport().update()

    def set_smooth_scaling(self, enabled: bool) -> None:
        self._smooth_scaling = enabled
        self._apply_smooth_hint()
        self.viewport().update()

    def prepare_crossfade(self) -> None:
        if not self.has_image or not self.isVisible():
            return
        self._fade_anim.stop()
        self._fade_snapshot = self.viewport().grab()
        self._fade_opacity = 1.0

    def display_decoded_image(
        self,
        decoded: DecodedImage,
        preserve_orientation: bool = False,
    ) -> None:
        """单页模式渲染图像上屏。"""
        self._roi_debounce_timer.stop()
        self._clear_roi_overlay()
        self._stop_animation_internal()

        self._is_dual_display = False
        self._secondary_decoded = None
        self._secondary_item.setVisible(False)
        self._secondary_item.setPixmap(QPixmap())

        if not preserve_orientation:
            self._rotation_deg = 0
            self._flip_h = False
            self._flip_v = False

        self._current_decoded = decoded
        self._welcome_card.setVisible(False)

        if decoded.is_valid and decoded.is_animated and decoded.frames and len(decoded.frames) > 1:
            self._anim_frames = list(decoded.frames)
            if decoded.frame_durations_ms and len(decoded.frame_durations_ms) == len(self._anim_frames):
                self._anim_durations = list(decoded.frame_durations_ms)
            else:
                self._anim_durations = [100] * len(self._anim_frames)
            self._anim_index = 0
            initial_qimg = self._anim_frames[0]
        else:
            initial_qimg = decoded.image

        pixmap = QPixmap.fromImage(initial_qimg)
        self._base_item.setPixmap(pixmap)
        self._base_item.setPos(0.0, 0.0)

        if decoded.is_valid and decoded.original_width > 0 and decoded.original_height > 0:
            self._orig_width = decoded.original_width
            self._orig_height = decoded.original_height
            self._has_alpha = initial_qimg.hasAlphaChannel()

            pw = max(1, pixmap.width())
            ph = max(1, pixmap.height())
            sx = self._orig_width / float(pw)
            sy = self._orig_height / float(ph)
            self._base_item.setTransform(QTransform.fromScale(sx, sy))
            self._preview_scale_ratio = min(
                pw / float(self._orig_width),
                ph / float(self._orig_height),
            )
        else:
            self._orig_width = max(1, pixmap.width())
            self._orig_height = max(1, pixmap.height())
            self._has_alpha = False
            self._base_item.setTransform(QTransform())
            self._preview_scale_ratio = 1.0

        self._scene.setSceneRect(0.0, 0.0, float(self._orig_width), float(self._orig_height))

        if not decoded.is_valid:
            fit_scale = min(
                1.0,
                max(1, self.viewport().width() - 40) / float(self._orig_width),
                max(1, self.viewport().height() - 80) / float(self._orig_height),
            )
            self._set_zoom_internal(fit_scale, center_scene=True)
        elif self._zoom_mode == ZoomMode.LOCKED:
            self._set_zoom_internal(self._zoom_factor, center_scene=True)
        else:
            self._manual_zoom_active = False
            self._apply_auto_zoom()

        if self.is_animated:
            self._anim_playing = True
            self._schedule_next_anim_frame()
        self.animation_state_changed.emit()

        if self._fade_snapshot is not None and not self._fade_snapshot.isNull():
            self._fade_anim.stop()
            self._fade_anim.start()

        self._check_full_raw_upgrade_needed()
        self._schedule_roi_check()
        self.viewport().update()

    def upgrade_decoded_image_in_place(self, decoded: DecodedImage) -> None:
        """无闪烁原地升级当前图像的像素缓冲（用于 RAW 内嵌占位 -> 半尺寸真实解码 -> 全尺寸精解及实时模式对比）。

        严格保持用户当前的缩放比例、视口平移锚点、无损旋转与翻转状态，不触发黑屏或淡入重闪。
        """
        if (
            not self.has_image
            or self._is_dual_display
            or not decoded.is_valid
            or decoded.is_animated
        ):
            self.display_decoded_image(decoded, preserve_orientation=True)
            return

        self._roi_debounce_timer.stop()
        self._clear_roi_overlay()

        prev_w = max(1, self._orig_width)
        prev_h = max(1, self._orig_height)
        vp_center_scene = self.mapToScene(self.viewport().rect().center())
        rel_cx = vp_center_scene.x() / float(prev_w)
        rel_cy = vp_center_scene.y() / float(prev_h)
        was_manual_zoom = self._manual_zoom_active
        saved_zoom = self._zoom_factor

        self._current_decoded = decoded
        self._welcome_card.setVisible(False)

        pixmap = QPixmap.fromImage(decoded.image)
        self._base_item.setPixmap(pixmap)
        self._base_item.setPos(0.0, 0.0)

        pw = max(1, pixmap.width())
        ph = max(1, pixmap.height())
        self._orig_width = max(1, decoded.original_width if decoded.original_width > 0 else pw)
        self._orig_height = max(1, decoded.original_height if decoded.original_height > 0 else ph)
        self._has_alpha = decoded.image.hasAlphaChannel()

        sx = self._orig_width / float(pw)
        sy = self._orig_height / float(ph)
        self._base_item.setTransform(QTransform.fromScale(sx, sy))
        self._preview_scale_ratio = min(
            pw / float(self._orig_width),
            ph / float(self._orig_height),
        )
        self._scene.setSceneRect(0.0, 0.0, float(self._orig_width), float(self._orig_height))

        if was_manual_zoom or self._zoom_mode == ZoomMode.LOCKED:
            adj_zoom = saved_zoom
            if self._orig_width != prev_w:
                adj_zoom = saved_zoom * (prev_w / float(self._orig_width))
            clamped = max(MIN_ZOOM_FACTOR, min(MAX_ZOOM_FACTOR, adj_zoom))
            self._manual_zoom_active = was_manual_zoom
            self._zoom_factor = clamped
            self._apply_smooth_hint()
            self.setTransform(self._compose_view_transform(clamped))
            self.centerOn(rel_cx * self._orig_width, rel_cy * self._orig_height)
            self.zoom_changed.emit(self._zoom_factor)
        else:
            self._apply_auto_zoom()

        self._check_full_raw_upgrade_needed()
        self._schedule_roi_check()
        self.viewport().update()

    def display_dual_decoded_images(
        self,
        primary: DecodedImage,
        secondary: DecodedImage,
        right_to_left: bool = False,
    ) -> None:
        """双页并排漫画模式渲染：将两页按统一视觉高度齐平并排排版（支持从左到右与日漫从右到左）。"""
        if not primary.is_valid or not secondary.is_valid:
            self.display_decoded_image(primary)
            return

        self._roi_debounce_timer.stop()
        self._clear_roi_overlay()
        self._stop_animation_internal()

        self._rotation_deg = 0
        self._flip_h = False
        self._flip_v = False

        self._current_decoded = primary
        self._secondary_decoded = secondary
        self._is_dual_display = True
        self._dual_rtl = right_to_left
        self._welcome_card.setVisible(False)

        pix1 = QPixmap.fromImage(primary.image)
        pix2 = QPixmap.fromImage(secondary.image)

        w1 = max(1, primary.original_width or pix1.width())
        h1 = max(1, primary.original_height or pix1.height())
        w2 = max(1, secondary.original_width or pix2.width())
        h2 = max(1, secondary.original_height or pix2.height())

        # 按较高一页对齐整本书页高度，保证扫描尺寸略微不同的两页严丝合缝
        spread_h = max(h1, h2)
        disp_w1 = max(1, round(w1 * (spread_h / float(h1))))
        disp_w2 = max(1, round(w2 * (spread_h / float(h2))))
        gutter = max(4, round(spread_h * 0.004))

        self._base_item.setPixmap(pix1)
        self._secondary_item.setPixmap(pix2)
        self._secondary_item.setVisible(True)

        sx1 = disp_w1 / float(max(1, pix1.width()))
        sy1 = spread_h / float(max(1, pix1.height()))
        sx2 = disp_w2 / float(max(1, pix2.width()))
        sy2 = spread_h / float(max(1, pix2.height()))

        self._base_item.setTransform(QTransform.fromScale(sx1, sy1))
        self._secondary_item.setTransform(QTransform.fromScale(sx2, sy2))

        if right_to_left:
            # 日漫阅读顺序：右侧放当前第 i 页 (primary)，左侧放第 i+1 页 (secondary)
            self._secondary_item.setPos(0.0, 0.0)
            self._base_item.setPos(float(disp_w2 + gutter), 0.0)
        else:
            # 从左到右阅读顺序：左侧放第 i 页 (primary)，右侧放第 i+1 页 (secondary)
            self._base_item.setPos(0.0, 0.0)
            self._secondary_item.setPos(float(disp_w1 + gutter), 0.0)

        self._orig_width = disp_w1 + gutter + disp_w2
        self._orig_height = spread_h
        self._has_alpha = (
            primary.image.hasAlphaChannel() or secondary.image.hasAlphaChannel()
        )
        self._preview_scale_ratio = 1.0

        self._scene.setSceneRect(0.0, 0.0, float(self._orig_width), float(self._orig_height))

        if self._zoom_mode == ZoomMode.LOCKED:
            self._set_zoom_internal(self._zoom_factor, center_scene=True)
        else:
            self._manual_zoom_active = False
            self._apply_auto_zoom()

        self.animation_state_changed.emit()

        if self._fade_snapshot is not None and not self._fade_snapshot.isNull():
            self._fade_anim.stop()
            self._fade_anim.start()

        self.viewport().update()

    # -------------------- 动图播放控制 --------------------

    def toggle_animation_playback(self) -> bool:
        if not self.is_animated:
            return False
        if self._anim_playing:
            self._anim_playing = False
            self._anim_timer.stop()
        else:
            self._anim_playing = True
            self._schedule_next_anim_frame()
        self.animation_state_changed.emit()
        return self._anim_playing

    def step_animation_frame(self, step: int) -> int:
        if not self.is_animated:
            return 0
        self._anim_playing = False
        self._anim_timer.stop()
        self._anim_index = (self._anim_index + step) % len(self._anim_frames)
        self._render_current_anim_frame()
        self.animation_state_changed.emit()
        return self._anim_index

    def set_animation_speed(self, speed: float) -> float:
        self._anim_speed = max(0.1, min(8.0, float(speed)))
        if self._anim_playing and self.is_animated:
            self._schedule_next_anim_frame()
        self.animation_state_changed.emit()
        return self._anim_speed

    def cycle_animation_speed(self) -> float:
        for preset in ANIM_SPEED_PRESETS:
            if preset > self._anim_speed + 0.01:
                return self.set_animation_speed(preset)
        return self.set_animation_speed(ANIM_SPEED_PRESETS[0])

    # -------------------- 视图无损旋转与翻转 --------------------

    def rotate_left(self) -> int:
        if not self.has_image:
            return self._rotation_deg
        self._rotation_deg = (self._rotation_deg - 90) % 360
        self._reapply_view_after_orientation_change()
        return self._rotation_deg

    def rotate_right(self) -> int:
        if not self.has_image:
            return self._rotation_deg
        self._rotation_deg = (self._rotation_deg + 90) % 360
        self._reapply_view_after_orientation_change()
        return self._rotation_deg

    def rotate_180(self) -> int:
        if not self.has_image:
            return self._rotation_deg
        self._rotation_deg = (self._rotation_deg + 180) % 360
        self._reapply_view_after_orientation_change()
        return self._rotation_deg

    def flip_horizontal(self) -> bool:
        if not self.has_image:
            return self._flip_h
        self._flip_h = not self._flip_h
        self._reapply_view_after_orientation_change()
        return self._flip_h

    def flip_vertical(self) -> bool:
        if not self.has_image:
            return self._flip_v
        self._flip_v = not self._flip_v
        self._reapply_view_after_orientation_change()
        return self._flip_v

    def reset_orientation(self) -> None:
        if not self.has_image:
            return
        self._rotation_deg = 0
        self._flip_h = False
        self._flip_v = False
        self._reapply_view_after_orientation_change()

    def get_current_display_qimage(self) -> QImage | None:
        if self._current_decoded is None or not self._current_decoded.is_valid:
            return None
        if self.is_animated and 0 <= self._anim_index < len(self._anim_frames):
            src = self._anim_frames[self._anim_index]
        else:
            src = self._current_decoded.image
        if src.isNull():
            return None

        if self._rotation_deg == 0 and not self._flip_h and not self._flip_v:
            return src.copy()

        mat = QTransform()
        mat.scale(-1.0 if self._flip_h else 1.0, -1.0 if self._flip_v else 1.0)
        mat.rotate(float(self._rotation_deg))
        return src.transformed(mat, Qt.TransformationMode.SmoothTransformation)

    # -------------------- 超大图 ROI 与缩放控制 --------------------

    def apply_roi_patch(self, path: Path, clamped_rect: QRect, patch_image: QImage) -> None:
        if (
            self._current_decoded is None
            or not self._current_decoded.is_valid
            or self._is_dual_display
            or self.is_animated
        ):
            return
        if self._current_decoded.path != path:
            return
        if patch_image.isNull() or clamped_rect.isEmpty():
            return

        patch_pix = QPixmap.fromImage(patch_image)
        pw = max(1, patch_pix.width())
        ph = max(1, patch_pix.height())
        sx = clamped_rect.width() / float(pw)
        sy = clamped_rect.height() / float(ph)

        self._roi_item.setPixmap(patch_pix)
        self._roi_item.setPos(float(clamped_rect.x()), float(clamped_rect.y()))
        self._roi_item.setTransform(QTransform.fromScale(sx, sy))
        self._roi_item.setVisible(True)
        self.viewport().update()

    def zoom_in(self) -> None:
        if not self.has_image:
            return
        self.zoom_at_viewport_pos(
            self._zoom_factor * ZOOM_STEP_RATIO,
            self.viewport().rect().center(),
        )

    def zoom_out(self) -> None:
        if not self.has_image:
            return
        self.zoom_at_viewport_pos(
            self._zoom_factor / ZOOM_STEP_RATIO,
            self.viewport().rect().center(),
        )

    def zoom_to_original(self) -> None:
        if not self.has_image:
            return
        self._manual_zoom_active = True
        self.zoom_at_viewport_pos(1.0, self.viewport().rect().center())

    def zoom_to_fit_toggle(self) -> None:
        if not self.has_image:
            return
        if self._manual_zoom_active:
            self._manual_zoom_active = False
            self._apply_auto_zoom()
            return

        if self._zoom_mode == ZoomMode.SHRINK_LARGE:
            target_scale = self._calculate_mode_zoom(ZoomMode.FIT_WINDOW)
            if abs(target_scale - self._zoom_factor) > 1e-3:
                self._manual_zoom_active = True
                self._set_zoom_internal(target_scale, center_scene=True)
                return
        self._manual_zoom_active = False
        self._apply_auto_zoom()

    def zoom_at_viewport_pos(self, target_zoom: float, vp_pos: QPoint) -> None:
        if not self.has_image:
            return
        clamped = max(MIN_ZOOM_FACTOR, min(MAX_ZOOM_FACTOR, target_zoom))
        self._manual_zoom_active = True

        anchor_scene: QPointF = self.mapToScene(vp_pos)
        self._zoom_factor = clamped
        self._apply_smooth_hint()
        self.setTransform(self._compose_view_transform(clamped))

        mapped_vp: QPoint = self.mapFromScene(anchor_scene)
        delta: QPoint = mapped_vp - vp_pos
        self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() + delta.x())
        self.verticalScrollBar().setValue(self.verticalScrollBar().value() + delta.y())

        self.zoom_changed.emit(self._zoom_factor)
        self._notify_viewport_synced()
        self._check_full_raw_upgrade_needed()
        self._schedule_roi_check()

    # -------------------- 绘制背景、放大镜、拾色 HUD 与错误卡片 --------------------

    def drawBackground(self, painter: QPainter, rect: QRectF) -> None:
        painter.fillRect(rect, self._bg_color)

        if (
            self._current_decoded is not None
            and self._current_decoded.is_valid
            and self._has_alpha
            and self._transparent_bg == TransparentBgMode.CHECKERBOARD
            and self._orig_width > 0
            and self._orig_height > 0
        ):
            img_scene_rect = QRectF(0.0, 0.0, float(self._orig_width), float(self._orig_height))
            visible_img_rect = rect.intersected(img_scene_rect)
            if not visible_img_rect.isEmpty():
                painter.save()
                mapped_poly = self.mapFromScene(visible_img_rect)
                vp_rect = mapped_poly.boundingRect()
                painter.resetTransform()
                painter.fillRect(vp_rect, self._checker_brush)
                painter.restore()

    def drawForeground(self, painter: QPainter, rect: QRectF) -> None:
        super().drawForeground(painter, rect)

        # 1. 幻灯片淡入淡出快照层
        if (
            self._fade_snapshot is not None
            and not self._fade_snapshot.isNull()
            and self._fade_opacity > 0.005
        ):
            painter.save()
            painter.resetTransform()
            painter.setOpacity(self._fade_opacity)
            painter.drawPixmap(0, 0, self._fade_snapshot)
            painter.restore()

        # 2. 局部高清放大镜（Loupe）或底部像素坐标/颜色值 HUD
        if self.is_loupe_active:
            self._draw_loupe_lens(painter)
        elif self._show_pixel_hud and self.has_image:
            self._draw_pixel_hud_pill(painter)

        # 2.5 AB 对比模式右上角视图身份角标（如 "A · P1011121.JPG · 200%"）
        if self._corner_badge_text:
            self._draw_corner_badge(painter)

        # 3. 损坏或不支持文件的错误说明卡片
        decoded = self._current_decoded
        if decoded is None or decoded.is_valid or not decoded.error:
            return

        painter.save()
        painter.resetTransform()

        vp_w = self.viewport().width()
        vp_h = self.viewport().height()
        box_w = min(560, max(280, vp_w - 48))
        box_h = 90
        box_x = (vp_w - box_w) // 2
        box_y = min(vp_h - box_h - 56, (vp_h // 2) + 85)
        box_rect = QRect(box_x, max(16, box_y), box_w, box_h)

        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setBrush(QColor(24, 20, 22, 225))
        painter.setPen(QPen(QColor("#5c3236"), 1))
        painter.drawRoundedRect(box_rect, 8, 8)

        title_font = QFont("Microsoft YaHei UI", 11)
        title_font.setBold(True)
        painter.setFont(title_font)
        painter.setPen(QColor("#f87171"))
        painter.drawText(
            box_rect.adjusted(14, 10, -14, -44),
            Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextSingleLine,
            f"{self._tr.tr('error.load_failed')}：{decoded.path.name}",
        )

        detail_font = QFont("Microsoft YaHei UI", 9)
        painter.setFont(detail_font)
        painter.setPen(QColor("#d4d4d8"))
        metrics = painter.fontMetrics()
        elided = metrics.elidedText(
            decoded.error,
            Qt.TextElideMode.ElideMiddle,
            box_w - 28,
        )
        painter.drawText(
            box_rect.adjusted(14, 42, -14, -10),
            Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
            elided,
        )
        painter.restore()

    def _draw_loupe_lens(self, painter: QPainter) -> None:
        """在光标旁绘制局部放大镜片、中心像素准星及实时坐标/色值铭牌。"""
        vp_pos = (
            self._last_cursor_vp_pos
            if self.viewport().rect().contains(self._last_cursor_vp_pos)
            else self.viewport().rect().center()
        )
        sample = self.sample_pixel_at_viewport_pos(vp_pos)
        if sample is None:
            return

        lens_size = 210
        info_h = 46
        card_w = lens_size
        card_h = lens_size + info_h

        vp_w = self.viewport().width()
        vp_h = self.viewport().height()

        # 默认在光标右下方偏移 22px，靠近右/下窗口边缘时自动翻转到左/上方防止出界
        lx = vp_pos.x() + 22
        ly = vp_pos.y() + 22
        if lx + card_w > vp_w - 10:
            lx = max(10, vp_pos.x() - card_w - 22)
        if ly + card_h > vp_h - 10:
            ly = max(10, vp_pos.y() - card_h - 22)

        card_rect = QRect(lx, ly, card_w, card_h)
        lens_rect = QRect(lx, ly, lens_size, lens_size)
        info_rect = QRect(lx, ly + lens_size, card_w, info_h)

        # 计算采样半径（每个源像素在放大镜中占据 pixel_step 屏幕像素，保持奇数格严格对齐中心像素）
        eff_mag = max(4.0, self._loupe_zoom * max(1.0, self._zoom_factor))
        half_cells = max(4, round((lens_size / eff_mag) / 2.0))
        grid_count = half_cells * 2 + 1

        patch = QImage(grid_count, grid_count, QImage.Format.Format_ARGB32_Premultiplied)
        patch.fill(self._bg_color)

        src = sample.source_image
        sw, sh = src.width(), src.height()
        src_x0 = sample.buf_x - half_cells
        src_y0 = sample.buf_y - half_cells

        intersect_src = QRect(src_x0, src_y0, grid_count, grid_count).intersected(
            QRect(0, 0, sw, sh)
        )
        if not intersect_src.isEmpty():
            dst_x = intersect_src.x() - src_x0
            dst_y = intersect_src.y() - src_y0
            p_patch = QPainter(patch)
            if src.hasAlphaChannel() and self._transparent_bg == TransparentBgMode.CHECKERBOARD:
                p_patch.fillRect(
                    QRect(dst_x, dst_y, intersect_src.width(), intersect_src.height()),
                    QColor("#26262c"),
                )
            p_patch.drawImage(QPoint(dst_x, dst_y), src, intersect_src)
            p_patch.end()

        painter.save()
        painter.resetTransform()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 卡片整体圆角裁剪与底色
        clip_path = QPainterPath()
        clip_path.addRoundedRect(QRectF(card_rect), 10.0, 10.0)
        painter.setClipPath(clip_path)

        # 绘制锐利像素级放大图像（不插值模糊，看清每一个真实像素块）
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        painter.drawImage(lens_rect, patch)

        # 绘制正中心采样像素方框与十字准星线
        cell_px = lens_size / float(grid_count)
        center_box = QRectF(
            lens_rect.left() + half_cells * cell_px,
            lens_rect.top() + half_cells * cell_px,
            cell_px,
            cell_px,
        )
        cx = center_box.center().x()
        cy = center_box.center().y()

        cross_pen = QPen(QColor(255, 255, 255, 130), 1.0)
        painter.setPen(cross_pen)
        painter.drawLine(QPointF(lens_rect.left(), cy), QPointF(center_box.left(), cy))
        painter.drawLine(QPointF(center_box.right(), cy), QPointF(lens_rect.right(), cy))
        painter.drawLine(QPointF(cx, lens_rect.top()), QPointF(cx, center_box.top()))
        painter.drawLine(QPointF(cx, center_box.bottom()), QPointF(cx, lens_rect.bottom()))

        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor("#38bdf8"), 1.5))
        painter.drawRect(center_box)

        # 底部双行坐标与颜色读数区
        painter.fillRect(info_rect, QColor(18, 18, 24, 242))
        painter.setPen(QPen(QColor("#32323e"), 1))
        painter.drawLine(info_rect.topLeft(), info_rect.topRight())

        # 色块预览
        swatch_rect = QRect(info_rect.left() + 8, info_rect.top() + 9, 26, 28)
        painter.setBrush(sample.color)
        painter.setPen(QPen(QColor("#e4e4e7"), 1))
        painter.drawRoundedRect(swatch_rect, 4, 4)

        font_info = QFont("Consolas", 8)
        font_info.setStyleHint(QFont.StyleHint.Monospace)
        painter.setFont(font_info)
        painter.setPen(QColor("#f4f4f5"))

        tag_prefix = f"[{sample.page_tag}] " if sample.page_tag else ""
        line1 = f"{tag_prefix}X:{sample.orig_x} Y:{sample.orig_y}"
        line2 = f"{sample.hex_rgb} ({sample.color.red()},{sample.color.green()},{sample.color.blue()})"

        text_left = swatch_rect.right() + 8
        avail_tw = info_rect.right() - text_left - 6
        painter.drawText(
            QRect(text_left, info_rect.top() + 5, avail_tw, 18),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            line1,
        )
        painter.setPen(QColor("#93c5fd"))
        painter.drawText(
            QRect(text_left, info_rect.top() + 23, avail_tw, 18),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            line2,
        )

        # 取消裁剪绘制外发光边框
        painter.setClipping(False)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor("#60a5fa"), 1.6))
        painter.drawRoundedRect(QRectF(card_rect), 10.0, 10.0)
        painter.restore()

    def _draw_pixel_hud_pill(self, painter: QPainter) -> None:
        """在视口左下角常驻绘制轻巧的光标像素坐标与颜色拾取胶囊。"""
        sample = self.sample_current_cursor_pixel()
        if sample is None:
            return

        painter.save()
        painter.resetTransform()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        hud_font = QFont("Consolas", 9)
        painter.setFont(hud_font)
        fm = QFontMetrics(hud_font)

        tag_prefix = f"{sample.page_tag} · " if sample.page_tag else ""
        text = f"{tag_prefix}XY({sample.orig_x}, {sample.orig_y}) · {sample.rgb_text} · {sample.hex_rgb}"
        tw = fm.horizontalAdvance(text)
        pill_w = tw + 44
        pill_h = 28
        pill_x = 14
        pill_y = max(14, self.viewport().height() - pill_h - 62)
        pill_rect = QRect(pill_x, pill_y, pill_w, pill_h)

        painter.setBrush(QColor(18, 18, 24, 222))
        painter.setPen(QPen(QColor(96, 165, 250, 120), 1))
        painter.drawRoundedRect(pill_rect, 6, 6)

        swatch = QRect(pill_x + 8, pill_y + 6, 16, 16)
        painter.setBrush(sample.color)
        painter.setPen(QPen(QColor("#f4f4f5"), 1))
        painter.drawRoundedRect(swatch, 3, 3)

        painter.setPen(QColor("#e4e4e7"))
        painter.drawText(
            QRect(swatch.right() + 8, pill_y, tw + 8, pill_h),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            text,
        )
        painter.restore()

    def _draw_corner_badge(self, painter: QPainter) -> None:
        """在视口右上角绘制紧凑半透明 AB 对比身份角标。"""
        painter.save()
        painter.resetTransform()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        badge_font = QFont("Microsoft YaHei UI", 9)
        badge_font.setBold(True)
        painter.setFont(badge_font)
        fm = QFontMetrics(badge_font)

        pct = round(self._zoom_factor * 100) if self.has_image else 0
        full_txt = f"{self._corner_badge_text}  ·  {pct}%" if pct > 0 else self._corner_badge_text
        max_w = max(120, self.viewport().width() - 32)
        elided = fm.elidedText(full_txt, Qt.TextElideMode.ElideMiddle, max_w - 22)
        tw = fm.horizontalAdvance(elided)
        pill_w = tw + 22
        pill_h = 26
        pill_x = max(12, self.viewport().width() - pill_w - 14)
        pill_y = 14
        rect = QRect(pill_x, pill_y, pill_w, pill_h)

        painter.setBrush(QColor(18, 20, 26, 224))
        border_c = QColor(self._corner_badge_accent)
        border_c.setAlpha(185)
        painter.setPen(QPen(border_c, 1.2))
        painter.drawRoundedRect(rect, 6, 6)

        painter.setPen(self._corner_badge_accent)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, elided)
        painter.restore()

    # -------------------- 鼠标与键盘事件 --------------------

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        self.context_menu_requested.emit(event.globalPos())
        event.accept()

    def wheelEvent(self, event: QWheelEvent) -> None:
        angle_y = event.angleDelta().y()
        if angle_y == 0:
            event.ignore()
            return

        ctrl_held = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
        if ctrl_held or self._wheel_action == WheelAction.ZOOM:
            if not self.has_image:
                event.accept()
                return
            steps = angle_y / 120.0
            factor = 1.16**steps
            vp_pos = event.position().toPoint()
            self.zoom_at_viewport_pos(self._zoom_factor * factor, vp_pos)
            event.accept()
            return

        if (self._wheel_nav_accum > 0 and angle_y < 0) or (
            self._wheel_nav_accum < 0 and angle_y > 0
        ):
            self._wheel_nav_accum = 0
        self._wheel_nav_accum += angle_y
        if self._wheel_nav_accum >= 120:
            self._wheel_nav_accum = 0
            self.prev_requested.emit()
        elif self._wheel_nav_accum <= -120:
            self._wheel_nav_accum = 0
            self.next_requested.emit()
        event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        pos = event.position().toPoint()
        self._last_cursor_vp_pos = pos

        # 按住鼠标中键亦可单手即时唤出局部放大镜
        if event.button() == Qt.MouseButton.MiddleButton and self.has_image:
            self._loupe_mouse_held = True
            self.loupe_state_changed.emit(self.is_loupe_active)
            self._check_full_raw_upgrade_needed()
            self.viewport().update()
            event.accept()
            return

        if event.button() == Qt.MouseButton.LeftButton:
            alt_held = bool(event.modifiers() & Qt.KeyboardModifier.AltModifier)
            if self._frameless_drag_mode and (alt_held or not self._is_pannable()):
                win_handle = self.window().windowHandle()
                if win_handle is not None:
                    win_handle.startSystemMove()
                    event.accept()
                    return

            if self.has_image:
                self._is_panning = True
                self._last_pan_pos = pos
                if self._is_pannable():
                    self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position().toPoint()
        self._last_cursor_vp_pos = pos
        self.viewport_mouse_moved.emit(pos)

        if self._is_panning and (event.buttons() & Qt.MouseButton.LeftButton):
            delta = pos - self._last_pan_pos
            self._last_pan_pos = pos
            if not delta.isNull():
                self.horizontalScrollBar().setValue(
                    self.horizontalScrollBar().value() - delta.x()
                )
                self.verticalScrollBar().setValue(
                    self.verticalScrollBar().value() - delta.y()
                )
                self._notify_viewport_synced()
                self._schedule_roi_check()
            if self.is_loupe_active or self._show_pixel_hud:
                self.viewport().update()
            event.accept()
            return

        if self.is_loupe_active or self._show_pixel_hud:
            self.viewport().update()

        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.MiddleButton and self._loupe_mouse_held:
            self._loupe_mouse_held = False
            self.loupe_state_changed.emit(self.is_loupe_active)
            self.viewport().update()
            event.accept()
            return

        if event.button() == Qt.MouseButton.LeftButton and self._is_panning:
            self._is_panning = False
            self.viewport().unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._is_panning = False
            self.viewport().unsetCursor()
            self.fullscreen_toggle_requested.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        event.ignore()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._reposition_welcome_card()
        if (
            self._current_decoded is not None
            and self._current_decoded.is_valid
            and not self._manual_zoom_active
            and self._zoom_mode != ZoomMode.LOCKED
        ):
            self._apply_auto_zoom()
        self._schedule_roi_check()

    # -------------------- 内部辅助计算 --------------------

    def _effective_oriented_dimensions(self) -> tuple[int, int]:
        if self._rotation_deg % 180 != 0:
            return (self._orig_height, self._orig_width)
        return (self._orig_width, self._orig_height)

    def _compose_view_transform(self, zoom: float) -> QTransform:
        sx = zoom * (-1.0 if self._flip_h else 1.0)
        sy = zoom * (-1.0 if self._flip_v else 1.0)
        mat = QTransform()
        mat.scale(sx, sy)
        if self._rotation_deg != 0:
            mat.rotate(float(self._rotation_deg))
        return mat

    def _reapply_view_after_orientation_change(self) -> None:
        if not self._manual_zoom_active and self._zoom_mode != ZoomMode.LOCKED:
            self._apply_auto_zoom()
        else:
            self._set_zoom_internal(self._zoom_factor, center_scene=True)
        self.transform_changed.emit()
        self.viewport().update()

    def _stop_animation_internal(self) -> None:
        self._anim_timer.stop()
        self._anim_playing = False
        self._anim_frames.clear()
        self._anim_durations.clear()
        self._anim_index = 0

    def _schedule_next_anim_frame(self) -> None:
        if not self._anim_playing or not self.is_animated:
            return
        raw_ms = (
            self._anim_durations[self._anim_index]
            if 0 <= self._anim_index < len(self._anim_durations)
            else 100
        )
        interval_ms = max(12, round(raw_ms / max(0.1, self._anim_speed)))
        self._anim_timer.start(interval_ms)

    def _advance_animation_tick(self) -> None:
        if not self._anim_playing or not self.is_animated:
            return
        self._anim_index = (self._anim_index + 1) % len(self._anim_frames)
        self._render_current_anim_frame()
        self.animation_state_changed.emit()
        self._schedule_next_anim_frame()

    def _render_current_anim_frame(self) -> None:
        if not (0 <= self._anim_index < len(self._anim_frames)):
            return
        frame_qimg = self._anim_frames[self._anim_index]
        self._has_alpha = frame_qimg.hasAlphaChannel()
        self._base_item.setPixmap(QPixmap.fromImage(frame_qimg))

    def _on_fade_value_changed(self, val: object) -> None:
        if isinstance(val, (int, float)):
            self._fade_opacity = float(val)
            self.viewport().update()

    def _on_fade_finished(self) -> None:
        self._fade_opacity = 0.0
        self._fade_snapshot = None
        self.viewport().update()

    def _is_pannable(self) -> bool:
        eff_w, eff_h = self._effective_oriented_dimensions()
        if eff_w <= 0 or eff_h <= 0:
            return False
        scaled_w = eff_w * self._zoom_factor
        scaled_h = eff_h * self._zoom_factor
        return (
            scaled_w > self.viewport().width() + 1
            or scaled_h > self.viewport().height() + 1
        )

    def _apply_smooth_hint(self) -> None:
        use_smooth = self._smooth_scaling and (self._zoom_factor < 8.0)
        mode = (
            Qt.TransformationMode.SmoothTransformation
            if use_smooth
            else Qt.TransformationMode.FastTransformation
        )
        self._base_item.setTransformationMode(mode)
        self._secondary_item.setTransformationMode(mode)
        self._roi_item.setTransformationMode(mode)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, use_smooth)

    def _calculate_mode_zoom(self, mode: ZoomMode) -> float:
        eff_w, eff_h = self._effective_oriented_dimensions()
        if eff_w <= 0 or eff_h <= 0:
            return 1.0
        vw = max(1, self.viewport().width())
        vh = max(1, self.viewport().height())
        rw = vw / float(eff_w)
        rh = vh / float(eff_h)

        if mode == ZoomMode.FIT_WINDOW:
            return min(rw, rh)
        if mode == ZoomMode.SHRINK_LARGE:
            return min(1.0, rw, rh)
        if mode == ZoomMode.FILL_WINDOW:
            return max(rw, rh)
        if mode == ZoomMode.FIT_WIDTH:
            return rw
        if mode == ZoomMode.FIT_HEIGHT:
            return rh
        if mode == ZoomMode.ORIGINAL_100:
            return 1.0
        return self._zoom_factor

    def _apply_auto_zoom(self) -> None:
        target = self._calculate_mode_zoom(self._zoom_mode)
        self._set_zoom_internal(target, center_scene=True)

    def _set_zoom_internal(self, zoom: float, center_scene: bool = False) -> None:
        clamped = max(MIN_ZOOM_FACTOR, min(MAX_ZOOM_FACTOR, zoom))
        self._zoom_factor = clamped
        self._apply_smooth_hint()
        self.setTransform(self._compose_view_transform(clamped))
        if center_scene and self._orig_width > 0 and self._orig_height > 0:
            self.centerOn(self._orig_width / 2.0, self._orig_height / 2.0)
        self.zoom_changed.emit(self._zoom_factor)
        self._notify_viewport_synced()
        self._check_full_raw_upgrade_needed()

    def _check_full_raw_upgrade_needed(self) -> None:
        """当处于 LibRaw 半尺寸图像且缩放到 ≥100% 或激活局部放大镜时，请求后台全尺寸精解。"""
        decoded = self._current_decoded
        if (
            decoded is None
            or not decoded.is_valid
            or not decoded.can_upgrade_full_raw
            or self._is_dual_display
        ):
            return
        if self._zoom_factor >= 0.995 or self.is_loupe_active:
            self.full_raw_requested.emit(decoded.path)

    def _clear_roi_overlay(self) -> None:
        self._roi_item.setVisible(False)
        self._roi_item.setPixmap(QPixmap())

    def _schedule_roi_check(self) -> None:
        decoded = self._current_decoded
        if (
            decoded is None
            or not decoded.is_valid
            or not decoded.is_downsampled
            or bool(decoded.raw_source_label)
            or self._is_dual_display
            or self.is_animated
        ):
            self._clear_roi_overlay()
            return

        if self._zoom_factor <= self._preview_scale_ratio * 1.15:
            self._roi_debounce_timer.stop()
            self._clear_roi_overlay()
            return

        self._roi_debounce_timer.start()

    def _emit_roi_if_needed(self) -> None:
        decoded = self._current_decoded
        if (
            decoded is None
            or not decoded.is_valid
            or not decoded.is_downsampled
            or bool(decoded.raw_source_label)
            or self._is_dual_display
            or self.is_animated
        ):
            return
        if self._zoom_factor <= self._preview_scale_ratio * 1.15:
            return

        vp_rect = self.viewport().rect()
        visible_scene = self.mapToScene(vp_rect).boundingRect()
        pad_x = visible_scene.width() * 0.20
        pad_y = visible_scene.height() * 0.20
        padded = visible_scene.adjusted(-pad_x, -pad_y, pad_x, pad_y)
        img_bounds = QRectF(0.0, 0.0, float(self._orig_width), float(self._orig_height))
        target_rect = padded.intersected(img_bounds).toAlignedRect()

        if not target_rect.isEmpty():
            self.roi_requested.emit(
                decoded.path,
                target_rect,
                self._orig_width,
                self._orig_height,
            )

    def _build_welcome_overlay(self) -> QFrame:
        card = QFrame(self.viewport())
        card.setObjectName("WelcomeCard")

        vbox = QVBoxLayout(card)
        vbox.setContentsMargins(32, 26, 32, 26)
        vbox.setSpacing(12)

        lbl_title = QLabel(self._tr.tr("welcome.title"), card)
        lbl_title.setObjectName("WelcomeTitle")
        lbl_title.setAlignment(Qt.AlignmentFlag.AlignCenter)

        lbl_sub = QLabel(self._tr.tr("welcome.subtitle"), card)
        lbl_sub.setObjectName("WelcomeSubtitle")
        lbl_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(12)

        btn_open_file = QPushButton(self._tr.tr("welcome.open_file"), card)
        btn_open_file.setObjectName("WelcomePrimaryBtn")
        btn_open_file.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn_open_file.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_open_file.clicked.connect(self.open_file_requested.emit)

        btn_open_dir = QPushButton(self._tr.tr("welcome.open_folder"), card)
        btn_open_dir.setObjectName("WelcomeSecondaryBtn")
        btn_open_dir.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn_open_dir.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_open_dir.clicked.connect(self.open_folder_requested.emit)

        btn_row.addStretch(1)
        btn_row.addWidget(btn_open_file)
        btn_row.addWidget(btn_open_dir)
        btn_row.addStretch(1)

        vbox.addWidget(lbl_title)
        vbox.addWidget(lbl_sub)
        vbox.addSpacing(6)
        vbox.addLayout(btn_row)

        card.adjustSize()
        return card

    def _reposition_welcome_card(self) -> None:
        if not hasattr(self, "_welcome_card") or self._welcome_card is None:
            return
        self._welcome_card.adjustSize()
        vp_w = self.viewport().width()
        vp_h = self.viewport().height()
        cw = self._welcome_card.width()
        ch = self._welcome_card.height()
        self._welcome_card.move(max(12, (vp_w - cw) // 2), max(12, (vp_h - ch) // 2 - 16))
