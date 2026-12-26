"""KanTu 主窗口模块（阶段五完整收官版）。

全面集成：
1. 本地文件夹与 ZIP / CBZ 压缩包漫画免解压直接浏览（支持 Ctrl+O、命令行、拖放、最近文件与相邻漫画卷跳转）。
2. 双页并排漫画模式（`D` 键开关，`Shift+D` 切换从左到右 / 日漫从右到左，宽幅跨页大图自动单页独占，`Shift+←/→` 单页微调对齐）。
3. 局部高清放大镜（按住 `Z` 键或按住鼠标中键实时浮现，`Shift+Z` 锁定常驻）以及像素坐标与 RGB/#HEX 拾色浮标（`C` 键开关，`Alt+C` 复制色值）。
4. 后台 256 阶 RGB/亮度直方图异步计算与右侧 EXIF 信息面板联动。
5. 完整保留预加载缓存、虚拟化缩略图条、动图多帧与多页 TIFF、幻灯片淡入淡出、无损旋转翻转、轻量文件操作、六分页设置与单实例 IPC。
"""

from __future__ import annotations

import random
from pathlib import Path

from PySide6.QtCore import QByteArray, QEvent, QPoint, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QDragEnterEvent,
    QDropEvent,
    QIcon,
    QKeyEvent,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from kantu import (
    __app_display_name__,
    __app_name__,
    __credits__,
    __version__,
    get_package_resource_path,
)
from kantu.app.config import (
    QUICK_SORT_SLOT_COUNT,
    AppConfig,
    ConfigManager,
    LoopMode,
    QuickSortSlot,
    RawDisplayMode,
    RawWhiteBalance,
    SortField,
    TransparentBgMode,
    WheelAction,
    ZoomMode,
    get_default_thumbnail_cache_dir,
)
from kantu.app.i18n import Translator
from kantu.app.shortcuts import ShortcutManager
from kantu.app.single_instance import SingleInstanceServer
from kantu.core.archive import (
    ARCHIVE_EXTENSIONS,
    describe_archive_backends,
    display_name_for_path,
    is_archive_file,
    is_archive_member_path,
    split_archive_member_path,
)
from kantu.core.cache import DecodedImage
from kantu.core.exif import AsyncExifExtractor, ImageMetadata
from kantu.core.file_ops import (
    AsyncFileOpsExecutor,
    open_with_default_external_app,
    open_with_system_app_picker,
    rename_image_file,
    rename_paired_files,
    reveal_in_explorer,
)
from kantu.core.folder_watcher import FolderWatcher
from kantu.core.histogram import AsyncHistogramCalculator, HistogramData
from kantu.core.image_loader import (
    HEIF_AVAILABLE,
    RAWPY_AVAILABLE,
    AsyncImageEngine,
    RawDecodeOptions,
    get_supported_extensions,
    is_raw_path,
)
from kantu.core.playlist import (
    AsyncAdjacentFolderFinder,
    AsyncFolderScanner,
    FileEntry,
    Playlist,
    normalize_path_key,
)
from kantu.core.ratings import RatingStore, format_stars_text
from kantu.core.thumbnail import AsyncThumbnailProvider
from kantu.ui.context_menu import build_potplayer_context_menu
from kantu.ui.control_bar import ControlBar
from kantu.ui.folder_tree import FolderTreePanel
from kantu.ui.image_view import ImageView
from kantu.ui.info_panel import InfoPanel, RightSidePanel
from kantu.ui.osd import OsdOverlay
from kantu.ui.playlist_panel import PlaylistPanel
from kantu.ui.settings_dialog import SettingsDialog
from kantu.ui.thumbnail_strip import ThumbnailStrip


def format_file_size(num_bytes: int) -> str:
    """将字节数格式化为易读字符串（如 `4.25 MB`、`812 KB`）。"""
    if num_bytes < 1024:
        return f"{num_bytes} B"
    kb = num_bytes / 1024.0
    if kb < 1024.0:
        return f"{kb:.1f} KB" if kb < 100 else f"{kb:.0f} KB"
    mb = kb / 1024.0
    if mb < 1024.0:
        return f"{mb:.2f} MB"
    gb = mb / 1024.0
    return f"{gb:.2f} GB"


def _is_wide_spread_image(decoded: DecodedImage) -> bool:
    """判断单张图像是否为宽幅双页跨页图（宽 > 高 * 1.25）或动图，用于漫画双页模式智能单页独占。"""
    if decoded.is_animated:
        return True
    if decoded.original_width <= 0 or decoded.original_height <= 0:
        return False
    return decoded.original_width > decoded.original_height * 1.25


class _CanvasContainer(QWidget):
    """承载主画布、左上角 OSD 叠加层与底部悬浮控制栏的中央容器。"""

    resized = Signal()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.resized.emit()


class _StemPreselectRenameDialog(QDialog):
    """打开时自动仅选中扩展名之前主文件名的重命名输入对话框。"""

    def __init__(self, current_name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("重命名图片 (F2)")
        self.setMinimumWidth(380)

        vbox = QVBoxLayout(self)
        vbox.setSpacing(10)

        lbl = QLabel(f"原文件名：{current_name}\n请输入新文件名：", self)
        self._edit = QLineEdit(current_name, self)
        stem_len = len(Path(current_name).stem)
        if stem_len > 0:
            self._edit.setSelection(0, stem_len)
        else:
            self._edit.selectAll()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        vbox.addWidget(lbl)
        vbox.addWidget(self._edit)
        vbox.addWidget(buttons)

    @property
    def entered_name(self) -> str:
        return self._edit.text().strip()


class MainWindow(QMainWindow):
    """KanTu 主窗口。"""

    def __init__(
        self,
        config_manager: ConfigManager,
        ipc_server_name: str | None = None,
        ratings_path: Path | None = None,
    ) -> None:
        super().__init__()
        self._config_mgr = config_manager
        self._config = config_manager.config
        self._tr = Translator(self._config.language)
        self._supported_exts: set[str] = get_supported_extensions()
        is_dark = self._config.theme != "light"

        ico_path = get_package_resource_path("resources", "icons", "kantu.ico")
        if ico_path.is_file():
            self.setWindowIcon(QIcon(str(ico_path)))

        self.setAcceptDrops(True)

        # 核心异步业务组件
        self._rating_store = RatingStore(
            store_path=ratings_path or config_manager.path.with_name("ratings.json")
        )
        self._playlist = Playlist()
        self._playlist.set_rating_getter(self._rating_store.get_rating)
        self._playlist.set_pair_mode(
            enabled=self._config.pair_raw_jpeg,
            prefer_raw=self._config.pair_prefer_raw,
        )
        self._playlist.set_sorting(
            field=self._config.sort_field,
            ascending=self._config.sort_ascending,
        )
        self._folder_scanner = AsyncFolderScanner(parent=self)
        self._adjacent_finder = AsyncAdjacentFolderFinder(parent=self)
        self._folder_watcher = FolderWatcher(parent=self)
        self._exif_extractor = AsyncExifExtractor(parent=self)
        self._hist_calculator = AsyncHistogramCalculator(parent=self)
        self._file_ops = AsyncFileOpsExecutor(parent=self)
        self._ipc_server = SingleInstanceServer(
            server_name=ipc_server_name,
            parent=self,
        )
        initial_raw_opts = self._current_raw_options()
        self._image_engine = AsyncImageEngine(
            cache_limit_mb=self._config.cache_limit_mb,
            raw_options=initial_raw_opts,
            icc_enabled=self._config.icc_color_management,
            parent=self,
        )

        thumb_cache_dir = (
            Path(self._config.thumbnail_cache_dir).expanduser()
            if self._config.thumbnail_cache_dir
            else get_default_thumbnail_cache_dir()
        )
        self._thumb_provider = AsyncThumbnailProvider(
            thumb_size=self._config.thumbnail_size,
            cache_dir=thumb_cache_dir,
            disk_limit_mb=self._config.thumbnail_cache_limit_mb,
            raw_thumb_use_libraw=self._config.raw_thumbnail_use_libraw,
            raw_options=initial_raw_opts,
            parent=self,
        )

        # 运行期视图与导航状态
        self._current_decoded: DecodedImage | None = None
        self._secondary_decoded: DecodedImage | None = None
        self._compare_decoded: DecodedImage | None = None
        self._current_metadata: ImageMetadata | None = None
        self._view_load_seq: int = 0
        self._rendered_load_seq: int = -1
        self._preserve_view_on_reload_once: bool = False
        self._preserve_view_cross_path_once: bool = False
        self._preserve_orientation_once: bool = False
        self._suppress_zoom_osd: bool = False
        self._is_scanning_folder: bool = False
        self._scan_mode: str = "normal"
        self._fallback_index_on_refresh: int = 0
        self._last_nav_forward: bool = True
        self._was_maximized_before_fs: bool = False
        self._is_mini_mode: bool = False
        self._hovering_control_bar: bool = False

        # AB 双图同步细节对比状态
        self._ab_compare_active: bool = False
        self._ab_pinned_path: Path | None = None
        self._primary_target_path: Path | None = None
        self._compare_target_path: Path | None = None
        self._syncing_ab_viewports: bool = False

        # 幻灯片状态
        self._slideshow_timer = QTimer(self)
        self._slideshow_timer.timeout.connect(self._on_slideshow_tick)
        self._slideshow_deck: list[int] = []

        # 初始化窗口尺寸、置顶属性与主题样式
        self.resize(1280, 820)
        self.setMinimumSize(420, 300)
        if self._config.always_on_top:
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self._restore_window_geometry()
        self.apply_theme(self._config.theme)

        # 构建四区分割布局
        self._central = QWidget(self)
        self._central.setObjectName("CentralContainer")
        central_layout = QVBoxLayout(self._central)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.setSpacing(0)

        self._v_splitter = QSplitter(Qt.Orientation.Vertical, self._central)
        self._v_splitter.setChildrenCollapsible(False)

        self._h_splitter = QSplitter(Qt.Orientation.Horizontal, self._v_splitter)
        self._h_splitter.setChildrenCollapsible(False)

        # 1. 左侧目录树
        self._folder_tree = FolderTreePanel(
            translator=self._tr,
            bookmarks=self._config.bookmarks,
            recursive=self._config.include_subfolders,
            parent=self._h_splitter,
        )
        self._folder_tree.setMinimumWidth(160)

        # 2. 中央画布容器（内置水平分割条，平时仅显主画布，开启 AB 对比时左右双独立视口同步缩放/平移）
        self._canvas_container = _CanvasContainer(self._h_splitter)
        self._canvas_container.setObjectName("CanvasContainer")
        self._canvas_container.setMinimumWidth(280)
        canvas_layout = QVBoxLayout(self._canvas_container)
        canvas_layout.setContentsMargins(0, 0, 0, 0)
        canvas_layout.setSpacing(0)

        self._view_splitter = QSplitter(Qt.Orientation.Horizontal, self._canvas_container)
        self._view_splitter.setObjectName("CompareSplitter")
        self._view_splitter.setChildrenCollapsible(False)
        self._view_splitter.setHandleWidth(8)

        self._image_view = ImageView(
            translator=self._tr,
            zoom_mode=self._config.zoom_mode,
            wheel_action=self._config.wheel_action,
            transparent_bg=self._config.transparent_bg,
            background_color=self._config.background_color,
            smooth_scaling=self._config.smooth_scaling,
            show_pixel_hud=self._config.show_pixel_hud,
            loupe_zoom=self._config.loupe_zoom,
            show_welcome=True,
            parent=self._view_splitter,
        )
        self._compare_view = ImageView(
            translator=self._tr,
            zoom_mode=self._config.zoom_mode,
            wheel_action=self._config.wheel_action,
            transparent_bg=self._config.transparent_bg,
            background_color=self._config.background_color,
            smooth_scaling=self._config.smooth_scaling,
            show_pixel_hud=self._config.show_pixel_hud,
            loupe_zoom=self._config.loupe_zoom,
            show_welcome=False,
            parent=self._view_splitter,
        )
        self._compare_view.setVisible(False)
        self._view_splitter.addWidget(self._image_view)
        self._view_splitter.addWidget(self._compare_view)
        self._view_splitter.setStretchFactor(0, 1)
        self._view_splitter.setStretchFactor(1, 1)
        canvas_layout.addWidget(self._view_splitter)

        self._osd = OsdOverlay(
            info_visible=self._config.show_info_osd,
            parent=self._canvas_container,
        )
        self._osd.raise_()

        self._control_bar = ControlBar(
            translator=self._tr,
            checkerboard_enabled=(
                self._config.transparent_bg == TransparentBgMode.CHECKERBOARD
            ),
            dual_page_enabled=self._config.dual_page_mode,
            show_tree=self._config.show_folder_tree,
            show_playlist=self._config.show_playlist_panel,
            show_thumbs=self._config.show_thumbnail_strip,
            parent=self._canvas_container,
        )
        self._control_bar.raise_()

        # 3. 右侧双标签复合面板（播放列表 | EXIF+直方图）
        self._playlist_panel = PlaylistPanel(
            translator=self._tr,
            initial_sort=self._config.sort_field,
            initial_ascending=self._config.sort_ascending,
            is_dark=is_dark,
            show_close_button=False,
        )
        self._playlist_panel.set_recent_paths(self._config.recent_paths)
        self._playlist_panel.set_rating_getter(self._rating_store.get_entry_rating)

        self._info_panel = InfoPanel(translator=self._tr)

        self._right_panel = RightSidePanel(
            translator=self._tr,
            playlist_panel=self._playlist_panel,
            info_panel=self._info_panel,
            initial_tab=self._config.right_panel_tab,
            parent=self._h_splitter,
        )
        self._right_panel.setMinimumWidth(210)

        self._h_splitter.addWidget(self._folder_tree)
        self._h_splitter.addWidget(self._canvas_container)
        self._h_splitter.addWidget(self._right_panel)
        self._h_splitter.setStretchFactor(0, 0)
        self._h_splitter.setStretchFactor(1, 1)
        self._h_splitter.setStretchFactor(2, 0)

        # 4. 底部缩略图条
        self._thumbnail_strip = ThumbnailStrip(
            provider=self._thumb_provider,
            is_dark=is_dark,
            parent=self._v_splitter,
        )
        self._thumbnail_strip.set_rating_getter(self._rating_store.get_entry_rating)

        self._v_splitter.addWidget(self._h_splitter)
        self._v_splitter.addWidget(self._thumbnail_strip)
        self._v_splitter.setStretchFactor(0, 1)
        self._v_splitter.setStretchFactor(1, 0)

        central_layout.addWidget(self._v_splitter)
        self.setCentralWidget(self._central)

        self._apply_saved_panel_layout()

        self._bar_hide_timer = QTimer(self)
        self._bar_hide_timer.setSingleShot(True)
        self._bar_hide_timer.setInterval(1600)
        self._bar_hide_timer.timeout.connect(self._hide_control_bar_if_allowed)

        self._cursor_hide_timer = QTimer(self)
        self._cursor_hide_timer.setSingleShot(True)
        self._cursor_hide_timer.setInterval(2500)
        self._cursor_hide_timer.timeout.connect(self._hide_cursor_in_fullscreen)

        self._shortcut_mgr = ShortcutManager(self, self._config)
        self._register_shortcuts()
        self._connect_signals()

        self._reposition_overlays()
        self._update_title_bar()

    # -------------------- 公开属性 --------------------

    @property
    def app_config(self) -> AppConfig:
        return self._config

    @property
    def shortcut_manager(self) -> ShortcutManager:
        return self._shortcut_mgr

    @property
    def playlist(self) -> Playlist:
        return self._playlist

    @property
    def current_decoded(self) -> DecodedImage | None:
        return self._current_decoded

    @property
    def image_view(self) -> ImageView:
        return self._image_view

    @property
    def compare_view(self) -> ImageView:
        return self._compare_view

    @property
    def rating_store(self) -> RatingStore:
        return self._rating_store

    @property
    def is_ab_compare_active(self) -> bool:
        return self._ab_compare_active

    @property
    def ab_pinned_path(self) -> Path | None:
        return self._ab_pinned_path

    @property
    def image_engine(self) -> AsyncImageEngine:
        return self._image_engine

    @property
    def folder_tree(self) -> FolderTreePanel:
        return self._folder_tree

    @property
    def playlist_panel(self) -> PlaylistPanel:
        return self._playlist_panel

    @property
    def info_panel(self) -> InfoPanel:
        return self._info_panel

    @property
    def right_panel(self) -> RightSidePanel:
        return self._right_panel

    @property
    def thumbnail_strip(self) -> ThumbnailStrip:
        return self._thumbnail_strip

    @property
    def thumbnail_provider(self) -> AsyncThumbnailProvider:
        return self._thumb_provider

    @property
    def osd_overlay(self) -> OsdOverlay:
        return self._osd

    @property
    def ipc_server(self) -> SingleInstanceServer:
        return self._ipc_server

    @property
    def is_slideshow_running(self) -> bool:
        return self._slideshow_timer.isActive()

    @property
    def is_mini_mode(self) -> bool:
        return self._is_mini_mode

    def focusNextPrevChild(self, next_child: bool) -> bool:
        return False

    # -------------------- 按住 Z 键局部放大镜事件处理 --------------------

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if (
            event.key() == Qt.Key.Key_Z
            and not event.isAutoRepeat()
            and event.modifiers() == Qt.KeyboardModifier.NoModifier
        ):
            if self._ab_compare_active and self._compare_view.underMouse():
                self._compare_view.set_loupe_key_held(True)
            else:
                self._image_view.set_loupe_key_held(True)
            event.accept()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Z and not event.isAutoRepeat():
            self._image_view.set_loupe_key_held(False)
            self._compare_view.set_loupe_key_held(False)
            event.accept()
            return
        super().keyReleaseEvent(event)

    def changeEvent(self, event: QEvent) -> None:
        # 切出窗口失焦时自动复位按住 Z 键的状态，防止 Alt+Tab 后放大镜卡住
        if event.type() == QEvent.Type.ActivationChange and not self.isActiveWindow():
            self._image_view.set_loupe_key_held(False)
            self._compare_view.set_loupe_key_held(False)
        super().changeEvent(event)

    # -------------------- 双页漫画模式、放大镜与拾色器 API --------------------

    def toggle_dual_page_mode(self) -> None:
        """切换双页并排漫画模式（快捷键 D）。"""
        if self._ab_compare_active and not self._config.dual_page_mode:
            self.set_ab_compare_mode(False, silent=True)
        self._config.dual_page_mode = not self._config.dual_page_mode
        self._control_bar.set_dual_page_checked(self._config.dual_page_mode)
        dir_str = "右→左·日漫" if self._config.manga_right_to_left else "左→右"
        msg = (
            f"📖 双页漫画模式: 开启 ({dir_str})"
            if self._config.dual_page_mode
            else "📖 双页漫画模式: 关闭（单页）"
        )
        self._osd.show_toast(msg)
        if self._playlist.current_path is not None:
            self._load_playlist_current()

    def set_manga_right_to_left(self, rtl: bool) -> None:
        """设置双页阅读顺序：False=从左到右，True=从右到左（日漫）。"""
        self._config.manga_right_to_left = rtl
        self._osd.show_toast(
            "双页阅读方向: 从右到左（日漫 2|1）" if rtl else "双页阅读方向: 从左到右（1|2）"
        )
        if self._config.dual_page_mode and self._playlist.current_path is not None:
            self._load_playlist_current()

    def toggle_manga_direction(self) -> None:
        """快捷键 Shift+D 切换双页左右阅读顺序。"""
        self.set_manga_right_to_left(not self._config.manga_right_to_left)

    def set_auto_single_wide_page(self, enabled: bool) -> None:
        self._config.auto_single_wide_page = enabled
        self._osd.show_toast(
            "宽幅跨页自动单页显示: 开启" if enabled else "宽幅跨页自动单页显示: 关闭"
        )
        if self._config.dual_page_mode and self._playlist.current_path is not None:
            self._load_playlist_current()

    def step_single_page(self, delta: int) -> None:
        """在双页漫画模式下强制单步移动 ±1 页（Shift+← / Shift+→），用于纠正封面引起的跨页错位。"""
        total = self._playlist.total_count
        if total <= 0:
            return
        new_idx = self._playlist.current_index + (1 if delta >= 0 else -1)
        if 0 <= new_idx < total:
            self.jump_to_playlist_index(new_idx)
            self._osd.show_toast(f"单页对齐偏移 → 第 {new_idx + 1} 页")

    def toggle_loupe_lock(self) -> None:
        """常驻锁定或关闭局部放大镜（Shift+Z 或控制栏 🔍）。"""
        locked = self._image_view.toggle_loupe_lock()
        self._control_bar.set_loupe_checked(self._image_view.is_loupe_active)
        self._osd.show_toast(
            f"🔍 局部放大镜已锁定 ({self._config.loupe_zoom:g}x)"
            if locked
            else "🔍 局部放大镜已关闭"
        )

    def set_loupe_zoom(self, ratio: float) -> None:
        clamped = max(2.0, min(16.0, float(ratio)))
        self._config.loupe_zoom = clamped
        self._image_view.set_loupe_zoom(clamped)
        self._osd.show_toast(f"放大镜倍率: {clamped:g}x")

    def toggle_pixel_hud(self) -> None:
        """开关光标像素坐标与颜色值常驻胶囊（快捷键 C）。"""
        new_state = not self._image_view.is_pixel_hud_enabled
        self._config.show_pixel_hud = new_state
        self._image_view.set_pixel_hud_enabled(new_state)
        self._osd.show_toast("🎯 像素坐标与拾色: 开启" if new_state else "🎯 像素坐标与拾色: 关闭")

    def copy_cursor_pixel_hex(self) -> None:
        """复制光标下方像素的 `#RRGGBB` 颜色值到系统剪贴板（快捷键 Alt+C）。"""
        sample = self._image_view.sample_current_cursor_pixel()
        if sample is None:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(sample.hex_rgb)
            self._osd.show_toast(
                f"🎨 已复制颜色 {sample.hex_rgb}  XY({sample.orig_x},{sample.orig_y})"
            )

    # -------------------- AB 双图同步缩放细节对比、RAW+JPG 成对、星级过片篮与 ICC 管理 --------------------

    def toggle_ab_compare_mode(self) -> None:
        """开关双视口同步缩放/平移 AB 细节对比模式（快捷键 B）。"""
        self.set_ab_compare_mode(not self._ab_compare_active)

    def set_ab_compare_mode(self, enabled: bool, silent: bool = False) -> None:
        """设置 AB 细节对比模式开关。"""
        if enabled and self._playlist.total_count <= 0:
            if not silent:
                self._osd.show_toast("⚖ 请先打开图片再开启 AB 细节对比")
            self._control_bar.set_ab_compare_checked(False)
            return

        if enabled == self._ab_compare_active:
            return

        self._ab_compare_active = enabled
        self._control_bar.set_ab_compare_checked(enabled)

        if enabled:
            if self._config.dual_page_mode:
                self._config.dual_page_mode = False
                self._control_bar.set_dual_page_checked(False)
            self._compare_view.setVisible(True)
            half_w = max(160, (self._canvas_container.width() - 8) // 2)
            self._view_splitter.setSizes([half_w, half_w])
            self._load_playlist_current()
            QTimer.singleShot(0, self._realign_ab_viewports_after_layout)
            if not silent:
                self._osd.show_toast(
                    "⚖ AB 分屏对比已开启（中间黑杠分隔，放大/平移同步，Shift+B 锁定基准图 A）"
                )
        else:
            self._image_engine.cancel_compare_pending()
            self._ab_pinned_path = None
            self._compare_target_path = None
            self._compare_decoded = None
            self._image_view.set_corner_badge("")
            self._compare_view.set_corner_badge("")
            self._compare_view.clear_image()
            self._compare_view.setVisible(False)
            if self._playlist.current_path is not None:
                self._load_playlist_current()
            if not silent:
                self._osd.show_toast("⚖ AB 细节对比已关闭")
        self._update_title_bar()

    def toggle_ab_pin_reference(self) -> None:
        """锁定或解锁当前图片作为 AB 对比左侧基准图 A（快捷键 Shift+B）。"""
        if self._ab_pinned_path is not None:
            self._ab_pinned_path = None
            self._osd.show_toast("📌 已取消锁定 AB 对比基准图 A")
            if self._ab_compare_active and self._playlist.current_path is not None:
                self._load_playlist_current()
            return

        curr = self._playlist.current_path
        if curr is None:
            return
        self._ab_pinned_path = curr
        if not self._ab_compare_active:
            self.set_ab_compare_mode(True, silent=True)
        else:
            self._load_playlist_current()
        self._osd.show_toast(
            f"📌 已锁定基准图 A: {display_name_for_path(curr)}（切图将仅切换右侧图 B）"
        )

    def _resolve_ab_paths(self) -> tuple[Path | None, Path | None]:
        """计算 AB 细节对比模式下的左右视口目标路径 `(left_A, right_B)`。"""
        curr_entry = self._playlist.current_entry
        if curr_entry is None:
            return (None, None)

        # 1. 若用户锁定了基准图 A：左侧恒定显示基准图 A，右侧显示当前选中图（若当前就是基准图则自动取下一张或伴侣图）
        if self._ab_pinned_path is not None and (
            is_archive_member_path(self._ab_pinned_path) or self._ab_pinned_path.is_file()
        ):
            left_p = self._ab_pinned_path
            if normalize_path_key(curr_entry.path) != normalize_path_key(left_p):
                return (left_p, curr_entry.path)
            if curr_entry.companion_path is not None:
                return (left_p, curr_entry.companion_path)
            entries = self._playlist.entries
            cidx = self._playlist.current_index
            if cidx + 1 < len(entries):
                return (left_p, entries[cidx + 1].path)
            if cidx - 1 >= 0:
                return (left_p, entries[cidx - 1].path)
            return (left_p, left_p)

        # 2. 若当前条目为 RAW+JPG 同名成对条目：自动左侧放当前主图，右侧放配对伴侣图！
        if curr_entry.companion_path is not None:
            return (curr_entry.path, curr_entry.companion_path)

        # 3. 常规连拍序列：左侧当前图，右侧相邻下一张（末尾时取前一张）
        entries = self._playlist.entries
        cidx = self._playlist.current_index
        if cidx + 1 < len(entries):
            return (curr_entry.path, entries[cidx + 1].path)
        if cidx - 1 >= 0:
            return (curr_entry.path, entries[cidx - 1].path)
        return (curr_entry.path, curr_entry.path)

    def _update_ab_corner_badges(self, left_path: Path | None, right_path: Path | None) -> None:
        if not self._ab_compare_active:
            self._image_view.set_corner_badge("")
            self._compare_view.set_corner_badge("")
            return
        if left_path is not None:
            pin_prefix = "A 📌基准 · " if self._ab_pinned_path is not None else "A · "
            self._image_view.set_corner_badge(
                f"{pin_prefix}{display_name_for_path(left_path)}",
                "#38bdf8",
            )
        if right_path is not None:
            self._compare_view.set_corner_badge(
                f"B · {display_name_for_path(right_path)}",
                "#fbbf24",
            )

    def _realign_ab_viewports_after_layout(self) -> None:
        """进入 AB 分屏对比后等待 Qt 布局稳定，严格居中黑杠并重新对齐左右两视口缩放与视野。"""
        if not self._ab_compare_active or not self._compare_view.isVisible():
            return
        half_w = max(160, (self._canvas_container.width() - 8) // 2)
        self._view_splitter.setSizes([half_w, half_w])
        if self._image_view.has_image and self._compare_view.has_image:
            self._sync_ab_viewport(self._image_view, self._compare_view)

    def _sync_ab_viewport(self, source: ImageView, target: ImageView) -> None:
        """将 AB 对比中一侧视口的缩放倍率与归一化平移坐标实时同步到另一侧视口。"""
        if not self._ab_compare_active or self._syncing_ab_viewports:
            return
        if not target.isVisible() or not target.has_image:
            return
        state = source.get_normalized_viewport_state()
        if state is None:
            return
        self._syncing_ab_viewports = True
        try:
            target.apply_synced_viewport_state(*state)
        finally:
            self._syncing_ab_viewports = False
        self._control_bar.update_zoom_percent(self._image_view.zoom_factor)
        self._update_title_bar()
        if self._osd.is_info_visible:
            self._refresh_info_osd_text()
        self._image_view.viewport().update()
        self._compare_view.viewport().update()

    def _on_compare_full_raw_requested(self, path: Path) -> None:
        if (
            self._ab_compare_active
            and self._compare_target_path is not None
            and normalize_path_key(self._compare_target_path) == normalize_path_key(path)
        ):
            self._image_engine.request_compare_full_raw(path)

    def _on_compare_image_decoded(self, decoded_obj: object) -> None:
        if not self._ab_compare_active or not isinstance(decoded_obj, DecodedImage):
            return
        if (
            self._compare_target_path is not None
            and normalize_path_key(decoded_obj.path) != normalize_path_key(self._compare_target_path)
        ):
            return

        is_upgrade = (
            self._compare_decoded is not None
            and normalize_path_key(self._compare_decoded.path) == normalize_path_key(decoded_obj.path)
        )
        self._compare_decoded = decoded_obj
        self._syncing_ab_viewports = True
        try:
            if is_upgrade:
                self._compare_view.upgrade_decoded_image_in_place(decoded_obj)
            else:
                self._compare_view.display_decoded_image(decoded_obj, preserve_orientation=False)
        finally:
            self._syncing_ab_viewports = False

        # B 图解码完成后立即对齐左侧 A 图当前的缩放倍数与平移坐标
        self._sync_ab_viewport(self._image_view, self._compare_view)
        self._update_ab_corner_badges(self._primary_target_path, self._compare_target_path)

    def toggle_pair_raw_jpeg_mode(self) -> None:
        """快捷键 Alt+G 开关 RAW+JPG 同名成对折叠联动模式。"""
        self.set_pair_raw_jpeg_mode(not self._config.pair_raw_jpeg)

    def set_pair_raw_jpeg_mode(self, enabled: bool) -> None:
        """开启或关闭 RAW+JPG 同名成对折叠联动，并立即刷新列表与缩略图角标。"""
        if self._config.pair_raw_jpeg == enabled:
            return
        self._config.pair_raw_jpeg = enabled
        self._config_mgr.save()
        self._playlist.set_pair_mode(enabled=enabled, prefer_raw=self._config.pair_prefer_raw)
        self._sync_all_list_views()
        if self._playlist.current_path is not None:
            self._preserve_view_on_reload_once = True
            self._preserve_view_cross_path_once = True
            self._preserve_orientation_once = True
            self._load_playlist_current()
        pair_cnt = sum(1 for e in self._playlist.entries if e.is_paired)
        if enabled:
            self._osd.show_toast(
                f"🔗 RAW+JPG 成对联动: 开启（折叠 {pair_cnt} 组，按 G 原地切换 RAW ↔ JPG）"
            )
        else:
            self._osd.show_toast("🔗 RAW+JPG 成对联动: 关闭（已展开全部文件）")

    def set_pair_prefer_raw(self, prefer_raw: bool) -> None:
        """设置成对折叠默认优先显示 JPG（快）或 RAW。"""
        self._config.pair_prefer_raw = prefer_raw
        self._config_mgr.save()
        if self._config.pair_raw_jpeg:
            self._playlist.set_pair_mode(enabled=True, prefer_raw=prefer_raw)
            self._sync_all_list_views()
            if self._playlist.current_path is not None:
                self._preserve_view_on_reload_once = True
                self._preserve_view_cross_path_once = True
                self._load_playlist_current()
        self._osd.show_toast(
            "成对默认主图: 优先 RAW" if prefer_raw else "成对默认主图: 优先 JPG（最快）"
        )

    def swap_current_raw_jpg_pair(self) -> None:
        """快捷键 G：在 RAW+JPG 成对模式下原地无闪烁切换 RAW ↔ JPG，完整保留当前缩放与平移焦点。"""
        entry = self._playlist.current_entry
        if entry is None:
            return
        if not entry.is_paired:
            if not self._config.pair_raw_jpeg:
                self._osd.show_toast("请先按 Alt+G 开启 RAW+JPG 同名成对模式")
            else:
                self._osd.show_toast("当前图片没有同名配对的 RAW / JPG 文件")
            return

        new_path = self._playlist.swap_current_pair_member()
        if new_path is None:
            return
        self._sync_all_list_views()
        self._preserve_view_on_reload_once = True
        self._preserve_view_cross_path_once = True
        self._preserve_orientation_once = True
        self._load_playlist_current()
        kind_tag = "RAW" if is_raw_path(new_path) else "JPG"
        self._osd.show_toast(f"🔄 已切换至成对 {kind_tag}: {new_path.name}")

    def toggle_icc_color_management(self) -> None:
        """快捷键 Alt+I 开关 ICC 广色域色彩管理。"""
        self.set_icc_color_management(not self._config.icc_color_management)

    def set_icc_color_management(self, enabled: bool) -> None:
        """即时开关 ICC 广色域色彩管理（Display P3 / AdobeRGB / CMYK → sRGB），当前画面无闪烁刷新对比。"""
        if self._config.icc_color_management == enabled:
            return
        self._config.icc_color_management = enabled
        self._config_mgr.save()
        self._image_engine.set_icc_enabled(enabled)
        if self._playlist.current_path is not None:
            self._preserve_view_on_reload_once = True
            self._preserve_orientation_once = True
            self._load_playlist_current()
        self._osd.show_toast(
            "🎨 ICC 广色域色彩管理: 开启 (Display P3 / AdobeRGB → sRGB)"
            if enabled
            else "🎨 ICC 广色域色彩管理: 关闭（原始 RGB）"
        )

    def get_current_star_rating(self) -> int:
        entry = self._playlist.current_entry
        if entry is None:
            return 0
        return self._rating_store.get_entry_rating(entry)

    def toggle_current_pick_star(self) -> None:
        """快捷键 M 或控制栏 ☆ 按钮：一键标记/取消精选（5 星 ↔ 0 星），同步作用于 RAW+JPG 一对。"""
        entry = self._playlist.current_entry
        if entry is None:
            return
        new_val = self._rating_store.toggle_pick(
            entry.all_linked_paths(),
            pick_stars=5,
            sync_xmp=self._config.sync_xmp_sidecar,
        )
        self._after_rating_changed(new_val)

    def set_current_star_rating(self, stars: int) -> None:
        """为当前图片（含配对 RAW/JPG）设置 0~5 星级（绝不修改原图二进制）。"""
        entry = self._playlist.current_entry
        if entry is None:
            return
        new_val = self._rating_store.set_rating(
            entry.all_linked_paths(),
            stars,
            sync_xmp=self._config.sync_xmp_sidecar,
            auto_save=True,
        )
        self._after_rating_changed(new_val)

    def _after_rating_changed(self, new_stars: int) -> None:
        self._control_bar.set_star_rating(new_stars)
        if (
            self._playlist.min_rating_filter > 0
            or self._playlist.sort_field == SortField.RATING
        ):
            prev_p = self._playlist.current_path
            next_p = self._playlist.refresh_view_preserving_current()
            self._sync_all_list_views()
            if next_p is not None and (
                prev_p is None or normalize_path_key(next_p) != normalize_path_key(prev_p)
            ):
                self._load_playlist_current()
        else:
            self._playlist_panel.refresh_badges()
            self._thumbnail_strip.refresh_badges()

        self._update_title_bar()
        self._refresh_info_osd_text()
        if self._current_decoded is not None:
            self._exif_extractor.request_metadata(
                path=self._current_decoded.path,
                width=self._current_decoded.original_width,
                height=self._current_decoded.original_height,
                format_name=self._current_decoded.format_name,
                color_mode=self._current_decoded.color_mode,
                decode_source=self._current_decoded.raw_source_label,
                icc_profile=self._current_decoded.icc_profile_name,
                rating=new_stars,
            )

        if new_stars > 0:
            xmp_tip = " · 已同步 XMP" if self._config.sync_xmp_sidecar else ""
            self._osd.show_toast(
                f"⭐ 评分: {format_stars_text(new_stars, show_empty=True)} ({new_stars} 星{xmp_tip})"
            )
        else:
            self._osd.show_toast("☆ 已清除星级评分")

    def set_min_rating_filter(self, min_rating: int) -> None:
        """按最低星级筛选当前过片篮列表。"""
        prev_p = self._playlist.current_path
        next_p = self._playlist.set_min_rating_filter(min_rating)
        self._playlist_panel.set_min_rating_display(min_rating)
        self._sync_all_list_views()
        if next_p is not None and (
            prev_p is None or normalize_path_key(next_p) != normalize_path_key(prev_p)
        ):
            self._load_playlist_current()
        else:
            self._update_title_bar()
            self._refresh_info_osd_text()
        if min_rating <= 0:
            self._osd.show_toast("⭐ 星级筛选: 显示全部图片")
        else:
            self._osd.show_toast(
                f"⭐ 星级筛选: 仅显示 ≥{min_rating} 星（共 {self._playlist.total_count} 张）"
            )

    def set_sync_xmp_sidecar(self, enabled: bool) -> None:
        """开关标准 `.xmp` 侧车同步（兼容 Adobe Lightroom / Bridge）。"""
        self._config.sync_xmp_sidecar = enabled
        self._config_mgr.save()
        if enabled and self._playlist.entries:
            imported = self._rating_store.import_xmp_ratings_for_entries(self._playlist.entries)
            if imported > 0:
                self._playlist_panel.refresh_badges()
                self._thumbnail_strip.refresh_badges()
                self._control_bar.set_star_rating(self.get_current_star_rating())
        self._osd.show_toast(
            "📄 XMP 侧车同步: 开启（标星同步读写 .xmp）"
            if enabled
            else "📄 XMP 侧车同步: 关闭（仅保存在本地索引）"
        )

    def prompt_batch_export_rated(self, move: bool = False) -> None:
        """将当前目录所有已标星图片（含成对 RAW+JPG）后台批量复制或移动到目标文件夹。"""
        min_r = max(1, self._playlist.min_rating_filter)
        paths = self._rating_store.collect_rated_paths(
            self._playlist.entries,
            min_rating=min_r,
            include_companions=True,
        )
        if not paths:
            self._osd.show_toast(f"当前列表中没有 ≥{min_r} 星的本地图片可供导出")
            return

        action_word = "移动" if move else "复制"
        start_dir = (
            self._config.recent_target_dirs[0]
            if self._config.recent_target_dirs
            else self._get_initial_dialog_dir()
        )
        chosen = QFileDialog.getExistingDirectory(
            self,
            f"批量{action_word} {len(paths)} 个已标星文件（≥{min_r}★）到文件夹",
            start_dir,
        )
        if not chosen:
            return
        dest_dir = Path(chosen)
        self._config.add_recent_target_dir(dest_dir)
        self._config_mgr.save()
        self._file_ops.submit_batch_transfer(paths, dest_dir, move=move)

    def clear_current_list_ratings(self) -> None:
        """清除当前可见列表内全部图片的星级标记。"""
        rated_cnt = sum(
            1 for e in self._playlist.entries if self._rating_store.get_entry_rating(e) > 0
        )
        if rated_cnt <= 0:
            self._osd.show_toast("当前列表中没有已标星图片")
            return
        ans = QMessageBox.question(
            self,
            "清除星级标记",
            f"确定要清除当前列表中 {rated_cnt} 张图片的星级标记吗？\n（仅清除星级记录，绝不删除任何图片文件）",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        cleared = self._rating_store.clear_for_entries(
            self._playlist.entries,
            sync_xmp=self._config.sync_xmp_sidecar,
        )
        self._control_bar.set_star_rating(self.get_current_star_rating())
        if self._playlist.min_rating_filter > 0:
            self._playlist.set_min_rating_filter(0)
            self._playlist_panel.set_min_rating_display(0)
            self._sync_all_list_views()
        else:
            self._playlist_panel.refresh_badges()
            self._thumbnail_strip.refresh_badges()
        self._update_title_bar()
        self._refresh_info_osd_text()
        self._osd.show_toast(f"🧹 已清除 {cleared} 张图片的星级标记")

    # -------------------- 相机 RAW 显示模式与参数即时切换 --------------------

    def _current_raw_options(self) -> RawDecodeOptions:
        return RawDecodeOptions(
            display_mode=self._config.raw_display_mode,
            white_balance=self._config.raw_white_balance,
            auto_bright=self._config.raw_auto_bright,
        )

    def _sync_raw_engines_and_refresh(
        self,
        *,
        reload_current_if_raw: bool = True,
        refresh_thumbs: bool = False,
    ) -> None:
        new_opts = self._current_raw_options()
        self._image_engine.set_raw_options(new_opts)
        self._thumb_provider.set_raw_options(
            raw_options=new_opts,
            raw_thumb_use_libraw=self._config.raw_thumbnail_use_libraw,
        )
        if refresh_thumbs:
            self._thumbnail_strip.refresh_thumbnails()

        curr = self._playlist.current_path
        has_raw_on_screen = (curr is not None and is_raw_path(curr)) or (
            self._secondary_decoded is not None
            and is_raw_path(self._secondary_decoded.path)
        )
        if reload_current_if_raw and has_raw_on_screen:
            self._preserve_view_on_reload_once = True
            self._preserve_orientation_once = True
            self._load_playlist_current()

    def set_raw_display_mode(self, mode: RawDisplayMode) -> None:
        """快速切换 RAW 显示方式：真实 LibRaw 解码 vs 相机内嵌预览。"""
        if self._config.raw_display_mode == mode:
            return
        self._config.raw_display_mode = mode
        self._config_mgr.save()
        self._sync_raw_engines_and_refresh(
            reload_current_if_raw=True,
            refresh_thumbs=self._config.raw_thumbnail_use_libraw,
        )
        label = (
            "真实 RAW 解码 (LibRaw)"
            if mode == RawDisplayMode.LIBRAW
            else "相机内嵌预览（带相机风格）"
        )
        self._osd.show_toast(f"📷 RAW 显示方式: {label}")

    def set_raw_white_balance(self, wb: RawWhiteBalance) -> None:
        """快速切换 LibRaw 白平衡：相机白平衡 vs 自动白平衡。"""
        if self._config.raw_white_balance == wb:
            return
        self._config.raw_white_balance = wb
        self._config_mgr.save()
        self._sync_raw_engines_and_refresh(
            reload_current_if_raw=True,
            refresh_thumbs=self._config.raw_thumbnail_use_libraw,
        )
        wb_txt = "相机白平衡" if wb == RawWhiteBalance.CAMERA else "自动白平衡"
        self._osd.show_toast(f"📷 RAW 白平衡: {wb_txt}")

    def set_raw_auto_bright(self, enabled: bool) -> None:
        """快速开关 LibRaw 自动亮度拉伸（开 -> no_auto_bright=False）。"""
        if self._config.raw_auto_bright == enabled:
            return
        self._config.raw_auto_bright = enabled
        self._config_mgr.save()
        self._sync_raw_engines_and_refresh(
            reload_current_if_raw=True,
            refresh_thumbs=self._config.raw_thumbnail_use_libraw,
        )
        self._osd.show_toast("📷 RAW 自动亮度: 开启" if enabled else "📷 RAW 自动亮度: 关闭")

    def set_raw_thumbnail_use_libraw(self, enabled: bool) -> None:
        """快速切换 RAW 缩略图是否也使用 LibRaw 真实解码。"""
        if self._config.raw_thumbnail_use_libraw == enabled:
            return
        self._config.raw_thumbnail_use_libraw = enabled
        self._config_mgr.save()
        self._sync_raw_engines_and_refresh(
            reload_current_if_raw=False,
            refresh_thumbs=True,
        )
        self._osd.show_toast(
            "📷 RAW 缩略图: 使用真实解码" if enabled else "📷 RAW 缩略图: 使用内嵌预览（快速）"
        )

    # -------------------- 单实例唤醒与设置同步 --------------------

    def sync_single_instance_server(self) -> bool:
        if self._config.single_instance:
            return self._ipc_server.start()
        self._ipc_server.stop()
        return False

    def handle_external_instance_request(self, path_str: str) -> None:
        if self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

        if path_str:
            target = Path(path_str)
            if target.exists():
                self.open_path(target, record_recent=True)
                self._osd.show_toast(f"已在当前窗口打开: {target.name}")

    def open_settings_dialog(self, initial_tab: int = 0) -> None:
        dlg = SettingsDialog(
            config=self._config,
            config_file_path=self._config_mgr.path,
            clear_thumb_cache_cb=self._thumb_provider.disk_cache.clear,
            initial_tab=initial_tab,
            parent=self,
        )
        dlg.settings_applied.connect(self.apply_live_config_updates)
        dlg.exec()

    def apply_live_config_updates(self) -> None:
        self._tr.set_language(self._config.language)
        self.apply_theme(self._config.theme)

        self._image_view.set_background_color(self._config.background_color)
        self._image_view.set_transparent_bg_mode(self._config.transparent_bg)
        self._compare_view.set_background_color(self._config.background_color)
        self._compare_view.set_transparent_bg_mode(self._config.transparent_bg)
        self._control_bar.set_checkerboard_checked(
            self._config.transparent_bg == TransparentBgMode.CHECKERBOARD
        )
        self._image_view.set_smooth_scaling(self._config.smooth_scaling)
        self._image_view.set_loupe_zoom(self._config.loupe_zoom)
        self._image_view.set_wheel_action(self._config.wheel_action)
        self._image_view.set_zoom_mode(self._config.zoom_mode)
        self._compare_view.set_smooth_scaling(self._config.smooth_scaling)
        self._compare_view.set_loupe_zoom(self._config.loupe_zoom)
        self._compare_view.set_wheel_action(self._config.wheel_action)
        self._compare_view.set_zoom_mode(self._config.zoom_mode)
        self.set_control_bar_autohide(self._config.control_bar_autohide)

        prev_raw_opts = self._image_engine.raw_options
        new_raw_opts = self._current_raw_options()
        raw_opts_changed = new_raw_opts != prev_raw_opts
        icc_changed = self._image_engine.icc_enabled != self._config.icc_color_management
        pair_changed = (
            self._playlist.pair_raw_jpeg_enabled != self._config.pair_raw_jpeg
            or self._playlist.pair_prefer_raw != self._config.pair_prefer_raw
        )

        self._image_engine.set_cache_limit_mb(self._config.cache_limit_mb)
        self._image_engine.set_raw_options(new_raw_opts)
        self._image_engine.set_icc_enabled(self._config.icc_color_management)

        if pair_changed:
            self._playlist.set_pair_mode(
                enabled=self._config.pair_raw_jpeg,
                prefer_raw=self._config.pair_prefer_raw,
            )
            self._sync_all_list_views()

        new_thumb_dir = (
            Path(self._config.thumbnail_cache_dir).expanduser()
            if self._config.thumbnail_cache_dir
            else get_default_thumbnail_cache_dir()
        )
        self._thumb_provider.set_thumb_size(self._config.thumbnail_size)
        self._thumb_provider.set_raw_options(
            raw_options=new_raw_opts,
            raw_thumb_use_libraw=self._config.raw_thumbnail_use_libraw,
        )
        self._thumb_provider.disk_cache.set_cache_dir(new_thumb_dir)
        self._thumb_provider.disk_cache.set_max_bytes(
            self._config.thumbnail_cache_limit_mb * 1024 * 1024
        )
        self._thumbnail_strip.refresh_thumbnails()

        if self._playlist.current_path is not None:
            curr = self._playlist.current_path
            need_reload_raw = raw_opts_changed and (
                is_raw_path(curr)
                or (
                    self._secondary_decoded is not None
                    and is_raw_path(self._secondary_decoded.path)
                )
            )
            if need_reload_raw or icc_changed or pair_changed:
                self._preserve_view_on_reload_once = True
                self._preserve_view_cross_path_once = pair_changed
                self._preserve_orientation_once = True
                self._load_playlist_current()

        self._shortcut_mgr.rebuild_all()
        self.sync_single_instance_server()
        self._config_mgr.save()
        self._update_title_bar()
        self._osd.show_toast("⚙ 设置已保存并生效")

    # -------------------- 轻量文件操作 --------------------

    def _warn_if_readonly_archive_member(self, curr: Path | None) -> bool:
        if curr is not None and is_archive_member_path(curr):
            self._osd.show_toast("📦 压缩包内图片为只读模式")
            return True
        return False

    def delete_current_to_trash(self) -> None:
        entry = self._playlist.current_entry
        curr = entry.path if entry is not None else None
        if self._warn_if_readonly_archive_member(curr):
            return
        if entry is None or curr is None or not curr.is_file():
            return

        comp = (
            entry.companion_path
            if (self._config.pair_raw_jpeg and entry.companion_path and entry.companion_path.is_file())
            else None
        )

        if self._config.confirm_delete:
            box = QMessageBox(self)
            box.setWindowTitle("删除到回收站")
            box.setIcon(QMessageBox.Icon.Question)
            if comp is not None:
                box.setText(
                    f"确定要将以下成对图片（RAW + JPG 共 2 个文件）一起移入回收站吗？\n\n"
                    f"• {curr.name}\n• {comp.name}"
                )
            else:
                box.setText(f"确定要将以下图片移入回收站吗？\n\n{curr.name}")
            chk_no_ask = QCheckBox("今后删除不再弹出确认提示", box)
            box.setCheckBox(chk_no_ask)
            box.setStandardButtons(
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
            )
            box.setDefaultButton(QMessageBox.StandardButton.Yes)
            if box.exec() != QMessageBox.StandardButton.Yes:
                return
            if chk_no_ask.isChecked():
                self._config.confirm_delete = False
                self._config_mgr.save()

        self._image_engine.cancel_pending()
        self._file_ops.submit_trash(curr, companion_path=comp)

    def rename_current_file(self, new_name_override: str | None = None) -> bool:
        entry = self._playlist.current_entry
        curr = entry.path if entry is not None else None
        if self._warn_if_readonly_archive_member(curr):
            return False
        if entry is None or curr is None or not curr.is_file():
            return False

        comp = (
            entry.companion_path
            if (self._config.pair_raw_jpeg and entry.companion_path and entry.companion_path.is_file())
            else None
        )

        if new_name_override is not None:
            requested_name = new_name_override
        else:
            dlg = _StemPreselectRenameDialog(curr.name, self)
            if comp is not None:
                dlg.setWindowTitle(f"成对重命名 (同步更新 {comp.suffix})")
            if dlg.exec() != QDialog.DialogCode.Accepted:
                return False
            requested_name = dlg.entered_name

        if not requested_name or requested_name == curr.name:
            return False

        self._image_engine.cancel_pending()
        try:
            new_path, new_comp = rename_paired_files(curr, comp, requested_name)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "重命名失败", str(exc))
            return False

        self._image_engine.invalidate_path(curr)
        rename_pairs: list[tuple[Path, Path]] = [(curr, new_path)]
        self._rating_store.rename_path(curr, new_path, auto_save=False)
        if comp is not None and new_comp is not None:
            self._image_engine.invalidate_path(comp)
            rename_pairs.append((comp, new_comp))
            self._rating_store.rename_path(comp, new_comp, auto_save=False)
        self._rating_store.save()

        self._playlist.rename_paths(rename_pairs, anchor_path=new_path)
        self._record_recent(new_path)

        if self._current_decoded is not None and normalize_path_key(
            self._current_decoded.path
        ) == normalize_path_key(curr):
            self._current_decoded.path = new_path

        self._sync_all_list_views()
        self._update_title_bar()
        self._refresh_info_osd_text()
        self._exif_extractor.request_metadata(
            path=new_path,
            width=self._current_decoded.original_width if self._current_decoded else 0,
            height=self._current_decoded.original_height if self._current_decoded else 0,
            icc_profile=self._current_decoded.icc_profile_name if self._current_decoded else "",
            rating=self.get_current_star_rating(),
        )
        if new_comp is not None:
            self._osd.show_toast(f"✏ 已成对重命名: {new_path.name} + {new_comp.name}")
        else:
            self._osd.show_toast(f"✏ 已重命名为: {new_path.name}")
        return True

    def prompt_copy_current_to(self) -> None:
        curr = self._playlist.current_path
        if self._warn_if_readonly_archive_member(curr):
            return
        if curr is None or not curr.is_file():
            return
        start_dir = (
            self._config.recent_target_dirs[0]
            if self._config.recent_target_dirs
            else str(curr.parent)
        )
        chosen = QFileDialog.getExistingDirectory(self, "复制图片到文件夹", start_dir)
        if chosen:
            self.copy_or_move_current_to_dir(Path(chosen), move=False)

    def prompt_move_current_to(self) -> None:
        curr = self._playlist.current_path
        if self._warn_if_readonly_archive_member(curr):
            return
        if curr is None or not curr.is_file():
            return
        start_dir = (
            self._config.recent_target_dirs[0]
            if self._config.recent_target_dirs
            else str(curr.parent)
        )
        chosen = QFileDialog.getExistingDirectory(self, "移动图片到文件夹", start_dir)
        if chosen:
            self.copy_or_move_current_to_dir(Path(chosen), move=True)

    def copy_or_move_current_to_dir(
        self,
        dest_dir: Path,
        move: bool = False,
        slot_tag: str = "",
    ) -> None:
        entry = self._playlist.current_entry
        curr = entry.path if entry is not None else None
        if self._warn_if_readonly_archive_member(curr):
            return
        if entry is None or curr is None or not curr.is_file():
            return
        comp = (
            entry.companion_path
            if (self._config.pair_raw_jpeg and entry.companion_path and entry.companion_path.is_file())
            else None
        )
        if move:
            self._image_engine.cancel_pending()
        self._config.add_recent_target_dir(dest_dir)
        self._config_mgr.save()
        self._file_ops.submit_copy_or_move(
            src_path=curr,
            dest_dir=dest_dir,
            move=move,
            slot_tag=slot_tag,
            companion_path=comp,
        )

    def trigger_quick_sort_slot(self, slot_idx: int) -> None:
        curr = self._playlist.current_path
        if self._warn_if_readonly_archive_member(curr):
            return
        if curr is None or not curr.is_file():
            return
        if not (0 <= slot_idx < QUICK_SORT_SLOT_COUNT):
            return

        while len(self._config.quick_sort_slots) < QUICK_SORT_SLOT_COUNT:
            self._config.quick_sort_slots.append(QuickSortSlot())

        slot = self._config.quick_sort_slots[slot_idx]
        if not slot.folder or not Path(slot.folder).is_dir():
            chosen = QFileDialog.getExistingDirectory(
                self,
                f"为快速分拣槽位 {slot_idx + 1} 选择目标文件夹",
                self._get_initial_dialog_dir(),
            )
            if not chosen:
                return
            slot.folder = chosen
            self._config_mgr.save()

        dest = Path(slot.folder)
        is_move = slot.action == "move"
        self.copy_or_move_current_to_dir(
            dest_dir=dest,
            move=is_move,
            slot_tag=f"槽位{slot_idx + 1}",
        )

    def prompt_save_rotated_view_as(self) -> None:
        """将旋转/翻转后的视图另存为新文件（兼容本地图片与 ZIP/CBZ 内部图片导出）。"""
        curr = self._playlist.current_path
        if curr is None or not self._image_view.has_image:
            return

        split_arch = split_archive_member_path(curr)
        if split_arch is not None:
            arch_file, member_name = split_arch
            base_dir = arch_file.parent
            p_mem = Path(member_name)
            ext = p_mem.suffix.lower()
            stem = p_mem.stem
        else:
            if not curr.is_file():
                return
            base_dir = curr.parent
            ext = curr.suffix.lower()
            stem = curr.stem

        save_ext = ext if ext in (".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff") else ".png"
        suggested = base_dir / f"{stem}_rotated{save_ext}"

        selected, _ = QFileDialog.getSaveFileName(
            self,
            "将当前视图另存为新文件（不覆盖原图）",
            str(suggested),
            "PNG 图像 (*.png);;JPEG 图像 (*.jpg *.jpeg);;WebP 图像 (*.webp);;BMP 图像 (*.bmp);;TIFF 图像 (*.tiff)",
        )
        if not selected:
            return

        dest_path = Path(selected)
        if normalize_path_key(dest_path) == normalize_path_key(curr):
            QMessageBox.warning(
                self,
                "禁止覆盖原图",
                "为保护原始图片，KanTu 不允许直接覆盖原图文件。\n请指定一个新的文件名另存。",
            )
            return

        self._file_ops.submit_save_rotated_as(
            src_path=curr,
            dest_path=dest_path,
            rotation_deg=self._image_view.rotation_degrees,
            flip_h=self._image_view.is_flipped_horizontal,
            flip_v=self._image_view.is_flipped_vertical,
            fallback_image=self._image_view.get_current_display_qimage(),
            raw_options=self._current_raw_options(),
        )

    def set_current_as_wallpaper(self) -> None:
        curr = self._playlist.current_path
        if curr is None or not self._image_view.has_image:
            return
        self._file_ops.submit_set_wallpaper(
            src_path=curr,
            rotation_deg=self._image_view.rotation_degrees,
            flip_h=self._image_view.is_flipped_horizontal,
            flip_v=self._image_view.is_flipped_vertical,
            rendered_fallback=self._image_view.get_current_display_qimage(),
            raw_options=self._current_raw_options(),
        )

    def open_current_with_default_app(self) -> None:
        curr = self._playlist.current_path
        if curr is not None and not is_archive_member_path(curr) and curr.is_file():
            open_with_default_external_app(curr)

    def open_current_with_app_picker(self) -> None:
        curr = self._playlist.current_path
        if curr is not None and not is_archive_member_path(curr) and curr.is_file():
            open_with_system_app_picker(curr)

    def reveal_current_in_explorer(self) -> None:
        curr = self._playlist.current_path
        if curr is None:
            return
        split_arch = split_archive_member_path(curr)
        real_file = split_arch[0] if split_arch is not None else curr
        if real_file.exists():
            reveal_in_explorer(real_file)

    def _on_file_op_succeeded(
        self,
        op_type: str,
        src_path: Path,
        result_obj: object,
    ) -> None:
        dest_path = result_obj if isinstance(result_obj, Path) else None

        if op_type == "trash":
            deleted_paths = (
                [p for p in result_obj if isinstance(p, Path)]
                if isinstance(result_obj, list)
                else [src_path]
            )
            self._remove_files_from_active_view(deleted_paths)
            if len(deleted_paths) > 1:
                self._osd.show_toast(
                    f"🗑 已成对移入回收站: {deleted_paths[0].name} + {deleted_paths[1].name}"
                )
            else:
                self._osd.show_toast(f"🗑 已移入回收站: {src_path.name}")
            return

        if op_type in ("batch_copy", "batch_move"):
            pairs = result_obj if isinstance(result_obj, list) else []
            count = len(pairs)
            folder_name = (
                pairs[0][1].parent.name
                if count > 0 and isinstance(pairs[0], tuple) and isinstance(pairs[0][1], Path)
                else ""
            )
            if op_type == "batch_move" and pairs:
                moved_srcs: list[Path] = []
                for item in pairs:
                    if isinstance(item, tuple) and len(item) == 2:
                        s_p, d_p = item
                        if isinstance(s_p, Path) and isinstance(d_p, Path):
                            if normalize_path_key(s_p) != normalize_path_key(d_p):
                                self._rating_store.rename_path(s_p, d_p, auto_save=False)
                                moved_srcs.append(s_p)
                self._rating_store.save()
                if moved_srcs:
                    self._remove_files_from_active_view(moved_srcs)
                self._osd.show_toast(f"📦 已批量移动 {count} 个已标星文件到: {folder_name}")
            else:
                self._osd.show_toast(f"📤 已批量复制 {count} 个已标星文件到: {folder_name}")
            return

        if op_type.startswith("move"):
            tag = op_type.partition(":")[2]
            prefix = f"[{tag}] " if tag else ""
            if isinstance(result_obj, list):
                moved_srcs = []
                target_folder_name = ""
                for item in result_obj:
                    if isinstance(item, tuple) and len(item) == 2:
                        s_p, d_p = item
                        if isinstance(s_p, Path) and isinstance(d_p, Path):
                            target_folder_name = d_p.parent.name
                            if normalize_path_key(s_p) != normalize_path_key(d_p):
                                self._rating_store.rename_path(s_p, d_p, auto_save=False)
                                moved_srcs.append(s_p)
                self._rating_store.save()
                if moved_srcs:
                    self._remove_files_from_active_view(moved_srcs)
                self._osd.show_toast(
                    f"📦 {prefix}已成对移动 ({len(result_obj)} 个文件) 到: {target_folder_name}"
                )
                return

            if dest_path is None or normalize_path_key(dest_path) != normalize_path_key(src_path):
                if dest_path is not None:
                    self._rating_store.rename_path(src_path, dest_path)
                self._remove_files_from_active_view([src_path])
            target_folder_name = dest_path.parent.name if dest_path else ""
            self._osd.show_toast(f"📦 {prefix}已移动到: {target_folder_name}")
            return

        if op_type.startswith("copy"):
            tag = op_type.partition(":")[2]
            prefix = f"[{tag}] " if tag else ""
            if isinstance(result_obj, list):
                folder_name = (
                    result_obj[0][1].parent.name
                    if result_obj and isinstance(result_obj[0], tuple)
                    else ""
                )
                self._osd.show_toast(
                    f"📄 {prefix}已成对复制 ({len(result_obj)} 个文件) 到: {folder_name}"
                )
                return
            target_name = f"{dest_path.parent.name}/{dest_path.name}" if dest_path else ""
            self._osd.show_toast(f"📄 {prefix}已复制到: {target_name}")
            return

        if op_type == "save_as" and dest_path is not None:
            self._osd.show_toast(f"💾 已另存为: {dest_path.name}")
            return

        if op_type == "wallpaper":
            self._osd.show_toast("🖼 已成功设为桌面壁纸")

    def _on_file_op_failed(self, _op_type: str, error_msg: str) -> None:
        self._osd.show_toast(f"⚠ 操作失败: {error_msg}", duration_ms=2500)

    def _remove_files_from_active_view(self, removed_paths: list[Path]) -> None:
        for p in removed_paths:
            self._image_engine.invalidate_path(p)
            self._rating_store.remove_path(p, auto_save=False)
        self._rating_store.save()
        next_active = self._playlist.remove_paths(removed_paths)
        self._sync_all_list_views()

        if next_active is not None:
            self._load_playlist_current()
        else:
            self._current_decoded = None
            self._secondary_decoded = None
            self._compare_decoded = None
            self._current_metadata = None
            self._info_panel.clear_metadata()
            self._osd.clear_info_content()
            self._update_title_bar()

    def _remove_file_from_active_view(self, removed_path: Path) -> None:
        self._remove_files_from_active_view([removed_path])

    # -------------------- 主题与打开入口（含 ZIP / CBZ 漫画包） --------------------

    def apply_theme(self, theme_name: str) -> None:
        safe_name = "light" if theme_name == "light" else "dark"
        self._config.theme = safe_name
        qss_path = get_package_resource_path("ui", "theme", f"{safe_name}.qss")
        if qss_path.is_file():
            self.setStyleSheet(qss_path.read_text(encoding="utf-8"))
        is_dark = safe_name == "dark"
        if hasattr(self, "_playlist_panel"):
            self._playlist_panel.set_dark_mode(is_dark)
        if hasattr(self, "_thumbnail_strip"):
            self._thumbnail_strip.set_dark_mode(is_dark)

    def open_path(self, raw_path: str | Path, record_recent: bool = True) -> None:
        """统一打开入口：支持单张图片、本地文件夹、ZIP/CBZ 压缩包或压缩包内虚拟路径。"""
        raw_str = str(raw_path)
        if is_archive_member_path(raw_str):
            split_res = split_archive_member_path(raw_str)
            if split_res is not None and is_archive_file(split_res[0]):
                self._open_archive_container(
                    split_res[0].resolve(),
                    target_member_path=Path(raw_str),
                )
            return

        target = Path(raw_path).expanduser()
        try:
            target = target.resolve()
        except OSError:
            pass

        if is_archive_file(target):
            if record_recent:
                self._record_recent(target)
            self._open_archive_container(target)
        elif target.is_file():
            if record_recent:
                self._record_recent(target)
            self._open_single_file(target)
        elif target.is_dir():
            if record_recent:
                self._record_recent(target)
            self._open_directory(target, select_last=False)

    def open_multiple_dropped_paths(self, paths: list[Path]) -> None:
        clean: list[Path] = []
        for p in paths:
            try:
                rp = p.resolve()
            except OSError:
                rp = p
            if rp.exists():
                clean.append(rp)

        if not clean:
            return
        if len(clean) == 1:
            self.open_path(clean[0], record_recent=True)
            return

        file_entries: list[FileEntry] = []
        first_container: Path | None = None
        for item in clean:
            if is_archive_file(item) or item.is_dir():
                if first_container is None:
                    first_container = item
            elif item.is_file():
                file_entries.append(FileEntry.from_path(item))

        if not file_entries and first_container is not None:
            self.open_path(first_container, record_recent=True)
            return

        if file_entries:
            self.stop_slideshow(silent=True)
            self._folder_scanner.cancel()
            self._folder_watcher.stop()
            self._is_scanning_folder = False
            self._playlist_panel.reset_filters_silently()
            self._playlist.set_filter(None, "")

            parent_dir = file_entries[0].path.parent
            self._record_recent(file_entries[0].path)
            self._playlist.set_entries(
                file_entries,
                folder=parent_dir,
                target_path=file_entries[0].path,
            )
            self._folder_tree.set_current_folder(
                parent_dir,
                is_bookmarked=self._config.is_bookmarked(parent_dir),
            )
            self._sync_all_list_views()
            self._load_playlist_current()

    def prompt_open_file(self) -> None:
        sorted_exts = sorted(self._supported_exts | set(ARCHIVE_EXTENSIONS))
        ext_globs = " ".join(f"*{ext}" for ext in sorted_exts)
        file_filter = self._tr.tr("dialog.image_filter", exts=ext_globs)
        start_dir = self._get_initial_dialog_dir()

        selected, _ = QFileDialog.getOpenFileName(
            self,
            self._tr.tr("dialog.open_file"),
            start_dir,
            file_filter,
        )
        if selected:
            self.open_path(Path(selected))

    def prompt_open_folder(self) -> None:
        start_dir = self._get_initial_dialog_dir()
        selected = QFileDialog.getExistingDirectory(
            self,
            self._tr.tr("dialog.open_folder"),
            start_dir,
        )
        if selected:
            self.open_path(Path(selected))

    # -------------------- 浏览切图（自动适配单页 / 双页漫画步长） --------------------

    @staticmethod
    def _entries_share_pair_stem(e1: FileEntry, e2: FileEntry) -> bool:
        """判断两条相邻目录条目是否为同目录同主文件名的一对（如 P1011756.JPG 与 P1011756.RW2）。"""
        if is_archive_member_path(e1.path) or is_archive_member_path(e2.path):
            return False
        return (
            e1.path.stem.casefold() == e2.path.stem.casefold()
            and normalize_path_key(e1.path.parent) == normalize_path_key(e2.path.parent)
            and e1.ext != e2.ext
        )

    def show_prev_image(self) -> None:
        self._last_nav_forward = False
        total = self._playlist.total_count
        if total <= 0:
            return

        # 双页漫画模式下：后退一次跨越 2 页（若位于第 1 页则回到第 0 页）
        if self._config.dual_page_mode and total >= 2 and self._playlist.current_index > 0:
            step = 2 if self._playlist.current_index >= 2 else 1
            self._playlist.select_index(self._playlist.current_index - step)
            self._sync_selection_across_panels()
            self._load_playlist_current()
            return

        # AB 对比模式（未锁定基准且未开启折叠）下，若前两张恰为同名 RAW+JPG 一对，自动成对后退 2 张
        if (
            self._ab_compare_active
            and self._ab_pinned_path is None
            and not self._config.pair_raw_jpeg
            and self._playlist.current_index >= 2
        ):
            entries = self._playlist.entries
            cidx = self._playlist.current_index
            if self._entries_share_pair_stem(entries[cidx - 2], entries[cidx - 1]):
                self._playlist.select_index(cidx - 2)
                self._sync_selection_across_panels()
                self._load_playlist_current()
                return

        prev_path = self._playlist.prev(self._config.loop_mode)
        if prev_path is not None:
            self._sync_selection_across_panels()
            self._load_playlist_current()
        elif (
            self._config.loop_mode == LoopMode.NEXT_FOLDER
            and self._playlist.folder is not None
        ):
            self._adjacent_finder.find_adjacent(
                self._playlist.folder,
                self._supported_exts,
                forward=False,
                select_last=True,
            )
        else:
            self._osd.show_toast("已到达第一张")

    def show_next_image(self) -> None:
        self._last_nav_forward = True
        total = self._playlist.total_count
        if total <= 0:
            return

        # 双页漫画模式或 AB 对比同名 RAW+JPG 成对展示时，前进一次跨越 2 张直达下一组
        step = 1
        if self._config.dual_page_mode and self._image_view.is_dual_display_active:
            step = 2
        elif (
            self._ab_compare_active
            and self._ab_pinned_path is None
            and not self._config.pair_raw_jpeg
            and (self._playlist.current_index + 1) < total
        ):
            entries = self._playlist.entries
            cidx = self._playlist.current_index
            if self._entries_share_pair_stem(entries[cidx], entries[cidx + 1]):
                step = 2
        target_idx = self._playlist.current_index + step

        if target_idx < total:
            self._playlist.select_index(target_idx)
            self._sync_selection_across_panels()
            self._load_playlist_current()
            return

        # 已越过最后一张：按边界策略循环、跳下一卷/文件夹或停止
        if self._config.loop_mode == LoopMode.LOOP:
            self._playlist.select_index(0)
            self._sync_selection_across_panels()
            self._load_playlist_current()
        elif (
            self._config.loop_mode == LoopMode.NEXT_FOLDER
            and self._playlist.folder is not None
        ):
            self._adjacent_finder.find_adjacent(
                self._playlist.folder,
                self._supported_exts,
                forward=True,
                select_last=False,
            )
        else:
            self._osd.show_toast("已到达最后一张")

    def show_first_image(self) -> None:
        self._last_nav_forward = True
        if self._playlist.first() is not None:
            self._sync_selection_across_panels()
            self._load_playlist_current()

    def show_last_image(self) -> None:
        self._last_nav_forward = False
        if self._playlist.last() is not None:
            self._sync_selection_across_panels()
            self._load_playlist_current()

    def jump_to_playlist_index(self, index: int) -> None:
        self._last_nav_forward = index >= self._playlist.current_index
        if self._playlist.select_index(index) is not None:
            self._sync_selection_across_panels()
            self._load_playlist_current()

    def open_prev_folder(self) -> None:
        if self._playlist.folder is not None:
            self._adjacent_finder.find_adjacent(
                self._playlist.folder,
                self._supported_exts,
                forward=False,
                select_last=False,
            )

    def open_next_folder(self) -> None:
        if self._playlist.folder is not None:
            self._adjacent_finder.find_adjacent(
                self._playlist.folder,
                self._supported_exts,
                forward=True,
                select_last=False,
            )

    def toggle_animation_playback(self) -> None:
        if not self._image_view.is_animated:
            return
        playing = self._image_view.toggle_animation_playback()
        idx = self._image_view.animation_frame_index + 1
        cnt = self._image_view.animation_frame_count
        self._osd.show_toast(
            f"▶ 动图继续播放 ({idx}/{cnt})" if playing else f"⏸ 动图已暂停 ({idx}/{cnt})"
        )

    def step_frame_or_page(self, delta: int) -> None:
        if self._image_view.is_animated:
            new_idx = self._image_view.step_animation_frame(delta)
            cnt = self._image_view.animation_frame_count
            self._osd.show_toast(f"动图帧: {new_idx + 1} / {cnt}")
            return

        decoded = self._current_decoded
        if decoded is not None and decoded.is_multipage and decoded.page_count > 1:
            next_page = (decoded.page_index + delta) % decoded.page_count
            self._preserve_orientation_once = True
            self._image_engine.request_image(decoded.path, page_index=next_page)
            self._osd.show_toast(f"多页文档: 第 {next_page + 1} / {decoded.page_count} 页")

    def set_animation_speed(self, speed: float) -> None:
        actual = self._image_view.set_animation_speed(speed)
        self._osd.show_toast(f"动图播放速度: {actual:g}x")

    def cycle_animation_speed(self) -> None:
        if not self._image_view.is_animated:
            return
        actual = self._image_view.cycle_animation_speed()
        self._osd.show_toast(f"动图播放速度: {actual:g}x")

    # -------------------- 视图旋转、翻转与缩放策略 --------------------

    def rotate_left(self) -> None:
        if not self._image_view.has_image:
            return
        deg = self._image_view.rotate_left()
        if self._ab_compare_active and self._compare_view.has_image:
            self._compare_view.rotate_left()
        self._osd.show_toast(f"向左旋转 90° (当前 {deg}°)")

    def rotate_right(self) -> None:
        if not self._image_view.has_image:
            return
        deg = self._image_view.rotate_right()
        if self._ab_compare_active and self._compare_view.has_image:
            self._compare_view.rotate_right()
        self._osd.show_toast(f"向右旋转 90° (当前 {deg}°)")

    def rotate_180(self) -> None:
        if not self._image_view.has_image:
            return
        deg = self._image_view.rotate_180()
        if self._ab_compare_active and self._compare_view.has_image:
            self._compare_view.rotate_180()
        self._osd.show_toast(f"旋转 180° (当前 {deg}°)")

    def flip_horizontal(self) -> None:
        if not self._image_view.has_image:
            return
        state = self._image_view.flip_horizontal()
        if self._ab_compare_active and self._compare_view.has_image:
            self._compare_view.flip_horizontal()
        self._osd.show_toast("水平翻转: 开启" if state else "水平翻转: 关闭")

    def flip_vertical(self) -> None:
        if not self._image_view.has_image:
            return
        state = self._image_view.flip_vertical()
        if self._ab_compare_active and self._compare_view.has_image:
            self._compare_view.flip_vertical()
        self._osd.show_toast("垂直翻转: 开启" if state else "垂直翻转: 关闭")

    def reset_orientation(self) -> None:
        if not self._image_view.has_image:
            return
        self._image_view.reset_orientation()
        if self._ab_compare_active and self._compare_view.has_image:
            self._compare_view.reset_orientation()
        self._osd.show_toast("已重置旋转与翻转")

    def set_zoom_mode(self, mode: ZoomMode) -> None:
        if mode == ZoomMode.LOCKED:
            self._config.locked_zoom_factor = self._image_view.zoom_factor
        self._config.zoom_mode = mode
        self._image_view.set_zoom_mode(mode)
        label_map = {
            ZoomMode.SHRINK_LARGE: "仅缩小大图",
            ZoomMode.FIT_WINDOW: "适应窗口",
            ZoomMode.FILL_WINDOW: "填满窗口",
            ZoomMode.FIT_WIDTH: "适应宽度",
            ZoomMode.FIT_HEIGHT: "适应高度",
            ZoomMode.ORIGINAL_100: "原始大小 100%",
            ZoomMode.LOCKED: f"锁定缩放 ({round(self._image_view.zoom_factor * 100)}%)",
        }
        self._osd.show_toast(f"缩放模式: {label_map.get(mode, mode.value)}")

    def set_wheel_action(self, action: WheelAction) -> None:
        self._config.wheel_action = action
        self._image_view.set_wheel_action(action)
        msg = "滚轮行为: 切换图片" if action == WheelAction.NAVIGATE else "滚轮行为: 缩放画面"
        self._osd.show_toast(msg)

    def set_smooth_scaling(self, enabled: bool) -> None:
        self._config.smooth_scaling = enabled
        self._image_view.set_smooth_scaling(enabled)
        self._osd.show_toast("平滑缩放: 开启" if enabled else "平滑缩放: 关闭（像素锐化）")

    # -------------------- 幻灯片播放控制器 --------------------

    def toggle_slideshow(self) -> None:
        if self.is_slideshow_running:
            self.stop_slideshow(silent=False)
            return
        if self._playlist.total_count <= 0:
            return

        self._slideshow_deck.clear()
        interval_ms = max(500, round(self._config.slideshow_interval_sec * 1000))
        self._slideshow_timer.start(interval_ms)
        self._control_bar.set_slideshow_active(True)
        mode_txt = "随机" if self._config.slideshow_random else "顺序"
        self._osd.show_toast(
            f"▶ 幻灯片开始（{self._config.slideshow_interval_sec:g} 秒/张 · {mode_txt}）"
        )

    def stop_slideshow(self, silent: bool = False) -> None:
        if not self._slideshow_timer.isActive():
            return
        self._slideshow_timer.stop()
        self._control_bar.set_slideshow_active(False)
        if not silent:
            self._osd.show_toast("⏸ 幻灯片已暂停")

    def set_slideshow_interval(self, seconds: float) -> None:
        clamped = max(0.5, min(60.0, float(seconds)))
        self._config.slideshow_interval_sec = clamped
        if self.is_slideshow_running:
            self._slideshow_timer.setInterval(round(clamped * 1000))
        self._osd.show_toast(f"幻灯片间隔: {clamped:g} 秒")

    def prompt_custom_slideshow_interval(self) -> None:
        val, ok = QInputDialog.getDouble(
            self,
            "自定义幻灯片间隔",
            "请输入每张图片停留秒数 (0.5 ~ 60.0 秒)：",
            self._config.slideshow_interval_sec,
            0.5,
            60.0,
            1,
        )
        if ok:
            self.set_slideshow_interval(val)

    def set_slideshow_random(self, is_random: bool) -> None:
        self._config.slideshow_random = is_random
        self._slideshow_deck.clear()
        self._osd.show_toast("幻灯片顺序: 随机播放" if is_random else "幻灯片顺序: 顺序播放")

    def set_slideshow_loop(self, loop_enabled: bool) -> None:
        self._config.slideshow_loop = loop_enabled
        self._osd.show_toast("幻灯片循环: 开启" if loop_enabled else "幻灯片循环: 关闭")

    def set_slideshow_fade(self, fade_enabled: bool) -> None:
        self._config.slideshow_fade = fade_enabled
        self._osd.show_toast("幻灯片淡入淡出: 开启" if fade_enabled else "幻灯片淡入淡出: 关闭")

    def _on_slideshow_tick(self) -> None:
        total = self._playlist.total_count
        if total <= 0:
            self.stop_slideshow(silent=True)
            return

        if self._config.slideshow_random:
            if total == 1:
                if not self._config.slideshow_loop:
                    self.stop_slideshow(silent=True)
                    self._osd.show_toast("⏹ 幻灯片播放结束")
                return
            if not self._slideshow_deck:
                curr = self._playlist.current_index
                candidates = [i for i in range(total) if i != curr]
                random.shuffle(candidates)
                self._slideshow_deck = candidates
            next_idx = self._slideshow_deck.pop(0)
            if self._config.slideshow_fade:
                self._image_view.prepare_crossfade()
            self.jump_to_playlist_index(next_idx)
            if not self._slideshow_deck and not self._config.slideshow_loop:
                self.stop_slideshow(silent=True)
                self._osd.show_toast("⏹ 幻灯片随机轮播结束")
            return

        step = 2 if (self._config.dual_page_mode and self._image_view.is_dual_display_active) else 1
        next_idx = self._playlist.current_index + step

        if next_idx >= total:
            if not self._config.slideshow_loop:
                self.stop_slideshow(silent=True)
                self._osd.show_toast("⏹ 幻灯片播放结束")
                return
            next_idx = 0

        if self._config.slideshow_fade:
            self._image_view.prepare_crossfade()
        self.jump_to_playlist_index(next_idx)

    # -------------------- 窗口模式、面板显隐与 OSD 切换 --------------------

    def toggle_info_osd(self) -> None:
        visible = self._osd.toggle_info_visible()
        self._config.show_info_osd = visible
        if visible:
            self._refresh_info_osd_text()
            self._osd.show_toast("简要信息 OSD: 开启", duration_ms=1000)
        else:
            self._osd.show_toast("简要信息 OSD: 关闭", duration_ms=1000)

    def toggle_always_on_top(self) -> None:
        new_state = not self._config.always_on_top
        self._config.always_on_top = new_state
        geom = self.geometry()
        was_max = self.isMaximized()
        was_fs = self.isFullScreen()

        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, new_state)
        if was_fs:
            self.showFullScreen()
        elif was_max:
            self.showMaximized()
        else:
            self.setGeometry(geom)
            self.show()
        self._osd.show_toast("📌 窗口已置顶" if new_state else "已取消窗口置顶")

    def toggle_mini_mode(self) -> None:
        if self.isFullScreen():
            self.toggle_fullscreen()

        self._is_mini_mode = not self._is_mini_mode
        geom = self.geometry()

        if self._is_mini_mode:
            self._capture_splitter_sizes_if_windowed()
            self._folder_tree.setVisible(False)
            self._right_panel.setVisible(False)
            self._thumbnail_strip.setVisible(False)
            self._sync_panel_buttons()
            self._image_view.set_frameless_drag_mode(True)
            self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
            self.setGeometry(geom)
            self.show()
            self._osd.show_toast("无边框迷你模式（拖拽画面可移动窗口）")
        else:
            self._image_view.set_frameless_drag_mode(False)
            self.setWindowFlag(Qt.WindowType.FramelessWindowHint, False)
            self.setGeometry(geom)
            self.show()
            self._folder_tree.setVisible(self._config.show_folder_tree)
            self._right_panel.setVisible(self._config.show_playlist_panel)
            self._thumbnail_strip.setVisible(self._config.show_thumbnail_strip)
            self._sync_panel_buttons()
            self._osd.show_toast("已退出迷你模式")

    def toggle_folder_tree_panel(self) -> None:
        self._capture_splitter_sizes_if_windowed()
        new_vis = not self._folder_tree.isVisible()
        self._folder_tree.setVisible(new_vis)
        if not self.isFullScreen() and not self._is_mini_mode:
            self._config.show_folder_tree = new_vis
        self._sync_panel_buttons()

    def toggle_playlist_panel(self) -> None:
        self._capture_splitter_sizes_if_windowed()
        new_vis = not self._right_panel.isVisible()
        self._right_panel.setVisible(new_vis)
        if not self.isFullScreen() and not self._is_mini_mode:
            self._config.show_playlist_panel = new_vis
        self._sync_panel_buttons()

    def show_exif_info_tab(self) -> None:
        if not self._right_panel.isVisible():
            self._right_panel.setVisible(True)
            if not self.isFullScreen() and not self._is_mini_mode:
                self._config.show_playlist_panel = True
            self._sync_panel_buttons()
        self._right_panel.set_current_tab(1)

    def toggle_thumbnail_strip(self) -> None:
        self._capture_splitter_sizes_if_windowed()
        new_vis = not self._thumbnail_strip.isVisible()
        self._thumbnail_strip.setVisible(new_vis)
        if not self.isFullScreen() and not self._is_mini_mode:
            self._config.show_thumbnail_strip = new_vis
        self._sync_panel_buttons()

    def set_control_bar_autohide(self, enabled: bool) -> None:
        self._config.control_bar_autohide = enabled
        if not enabled:
            self._bar_hide_timer.stop()
            self._control_bar.show()
        elif self._image_view.has_image and not self._hovering_control_bar:
            self._bar_hide_timer.start()

    def toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            self._cursor_hide_timer.stop()
            self.unsetCursor()
            if self._was_maximized_before_fs:
                self.showMaximized()
            else:
                self.showNormal()

            if not self._is_mini_mode:
                self._folder_tree.setVisible(self._config.show_folder_tree)
                self._right_panel.setVisible(self._config.show_playlist_panel)
                self._thumbnail_strip.setVisible(self._config.show_thumbnail_strip)
            self._sync_panel_buttons()

            self._control_bar.set_fullscreen_state(False)
            self._summon_control_bar()
        else:
            self._capture_splitter_sizes_if_windowed()
            self._was_maximized_before_fs = self.isMaximized()

            self._folder_tree.setVisible(False)
            self._right_panel.setVisible(False)
            self._thumbnail_strip.setVisible(False)
            self._sync_panel_buttons()

            self.showFullScreen()
            self._control_bar.set_fullscreen_state(True)
            self._bar_hide_timer.start()
            self._cursor_hide_timer.start()

    def exit_fullscreen_or_close(self) -> None:
        if self.isFullScreen():
            self.toggle_fullscreen()
        elif self._is_mini_mode:
            self.toggle_mini_mode()
        elif self._ab_compare_active:
            self.set_ab_compare_mode(False)
        elif self._image_view.is_loupe_locked:
            self.toggle_loupe_lock()
        elif self.is_slideshow_running:
            self.stop_slideshow(silent=False)
        elif self._config.esc_closes_window:
            self.close()

    def toggle_checkerboard_background(self, enabled: bool | None = None) -> None:
        if enabled is None:
            next_mode = (
                TransparentBgMode.SOLID
                if self._image_view.transparent_bg_mode == TransparentBgMode.CHECKERBOARD
                else TransparentBgMode.CHECKERBOARD
            )
        else:
            next_mode = (
                TransparentBgMode.CHECKERBOARD if enabled else TransparentBgMode.SOLID
            )
        self._config.transparent_bg = next_mode
        self._image_view.set_transparent_bg_mode(next_mode)
        self._compare_view.set_transparent_bg_mode(next_mode)
        is_cb = next_mode == TransparentBgMode.CHECKERBOARD
        self._control_bar.set_checkerboard_checked(is_cb)
        self._osd.show_toast("透明背景: 棋盘格" if is_cb else "透明背景: 纯色底")

    # -------------------- 菜单辅助与剪贴板 --------------------

    def set_include_subfolders(self, checked: bool) -> None:
        self._folder_tree.set_recursive_checked(checked)
        self._on_recursive_toggled(checked)

    def toggle_folder_bookmark(self, folder: Path) -> None:
        self._on_bookmark_toggle(folder)

    def clear_recent_history(self) -> None:
        self._on_clear_recent()
        self._osd.show_toast("已清空最近打开记录")

    def apply_sort_from_menu(self, field: SortField, ascending: bool) -> None:
        self._on_sort_changed(field, ascending, field == SortField.RANDOM)

    def set_loop_mode(self, mode: LoopMode) -> None:
        self._config.loop_mode = mode
        labels = {
            LoopMode.LOOP: "循环回到第一张",
            LoopMode.STOP: "到最后一张停止",
            LoopMode.NEXT_FOLDER: "跳到下一个文件夹/漫画卷",
        }
        self._osd.show_toast(f"边界策略: {labels.get(mode, mode.value)}")

    def copy_current_image_to_clipboard(self) -> None:
        qimg = self._image_view.get_current_display_qimage()
        if qimg is None or qimg.isNull():
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setImage(qimg)
            self._osd.show_toast("📋 已复制图片到剪贴板")

    def copy_current_path_to_clipboard(self) -> None:
        curr = self._playlist.current_path
        if curr is None:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(str(curr))
            self._osd.show_toast(f"📋 已复制路径: {display_name_for_path(curr)}")

    def show_about_dialog(self) -> None:
        stats = self._image_engine.cache.stats()
        used_mb = stats.used_bytes / (1024.0 * 1024.0)
        max_mb = stats.max_bytes / (1024.0 * 1024.0)
        heif_txt = "已启用 (pillow-heif)" if HEIF_AVAILABLE else "未安装（可选）"
        raw_txt = "已启用 (rawpy)" if RAWPY_AVAILABLE else "未安装（可选）"
        arch_txt = describe_archive_backends()
        icc_txt = "已开启 (Display P3 / AdobeRGB → sRGB)" if self._config.icc_color_management else "已关闭"

        is_dark = self._config.theme != "light"
        fg_col = "#e4e4e7" if is_dark else "#1f2937"
        muted_col = "#71717a" if is_dark else "#6b7280"

        QMessageBox.about(
            self,
            f"关于 {__app_display_name__}",
            f"<div style='color:{fg_col};'>"
            f"<h3 style='margin-bottom:4px;'>{__app_display_name__} v{__version__}</h3>"
            f"<p style='margin-top:0;'>风格与交互参考 PotPlayer 的高性能本地图片、相机 RAW 与漫画查看器。</p>"
            f"<ul>"
            f"<li><b>内存缓存占用：</b>{used_mb:.1f} MB / {max_mb:.0f} MB（已缓存 {stats.item_count} 张）</li>"
            f"<li><b>漫画压缩包流式浏览：</b>{arch_txt}</li>"
            f"<li><b>ICC 广色域色彩管理：</b>{icc_txt}</li>"
            f"<li><b>HEIC / AVIF 插件：</b>{heif_txt}</li>"
            f"<li><b>相机 RAW 插件：</b>{raw_txt}（LibRaw 渐进真实解码 / 内嵌预览 / RAW+JPG 成对）</li>"
            f"</ul>"
            f"<p style='color:{muted_col}; font-size:11px; margin-top:8px;'>{__credits__}</p>"
            f"</div>",
        )

    # -------------------- 拖放与退出 --------------------

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        mime = event.mimeData()
        if mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile():
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        mime = event.mimeData()
        if not mime.hasUrls():
            event.ignore()
            return

        local_paths: list[Path] = []
        for url in mime.urls():
            if url.isLocalFile():
                p = Path(url.toLocalFile())
                if p.exists():
                    local_paths.append(p)

        if local_paths:
            event.acceptProposedAction()
            self.open_multiple_dropped_paths(local_paths)
        else:
            event.ignore()

    def closeEvent(self, event: QCloseEvent) -> None:
        self.stop_slideshow(silent=True)
        self._bar_hide_timer.stop()
        self._cursor_hide_timer.stop()
        self._ipc_server.stop()
        self._folder_watcher.stop()
        self._folder_scanner.cancel()
        self._image_engine.shutdown()
        self._thumb_provider.shutdown()
        QThreadPool.globalInstance().waitForDone(500)

        if not self.isFullScreen() and not self._is_mini_mode:
            self._capture_splitter_sizes_if_windowed()
            geom_b64 = bytes(self.saveGeometry().toBase64()).decode("ascii")
            self._config.window_geometry_b64 = geom_b64
        self._config_mgr.save()
        super().closeEvent(event)

    # -------------------- 内部注册与信号绑定 --------------------

    def _register_shortcuts(self) -> None:
        sm = self._shortcut_mgr
        sm.register("file.open", self.prompt_open_file)
        sm.register("file.open_folder", self.prompt_open_folder)
        sm.register("nav.prev", self.show_prev_image)
        sm.register("nav.next", self.show_next_image)
        sm.register("nav.first", self.show_first_image)
        sm.register("nav.last", self.show_last_image)
        sm.register("nav.prev_folder", self.open_prev_folder)
        sm.register("nav.next_folder", self.open_next_folder)
        sm.register("nav.single_step_prev", lambda: self.step_single_page(-1))
        sm.register("nav.single_step_next", lambda: self.step_single_page(1))
        sm.register("view.fullscreen", self.toggle_fullscreen)
        sm.register("view.mini_mode", self.toggle_mini_mode)
        sm.register("view.always_on_top", self.toggle_always_on_top)
        sm.register("view.exit_or_close", self.exit_fullscreen_or_close)
        sm.register("zoom.in", self._image_view.zoom_in)
        sm.register("zoom.out", self._image_view.zoom_out)
        sm.register("zoom.original", self._image_view.zoom_to_original)
        sm.register("zoom.fit", self._image_view.zoom_to_fit_toggle)
        sm.register("rotate.left", self.rotate_left)
        sm.register("rotate.right", self.rotate_right)
        sm.register("rotate.flip_h", self.flip_horizontal)
        sm.register("rotate.flip_v", self.flip_vertical)
        sm.register("slideshow.toggle", self.toggle_slideshow)
        sm.register("view.osd_info", self.toggle_info_osd)
        sm.register("view.checkerboard", lambda: self.toggle_checkerboard_background(None))
        sm.register("view.dual_page", self.toggle_dual_page_mode)
        sm.register("view.manga_direction", self.toggle_manga_direction)
        sm.register("view.loupe_toggle", self.toggle_loupe_lock)
        sm.register("view.pixel_hud", self.toggle_pixel_hud)
        sm.register("view.copy_pixel_hex", self.copy_cursor_pixel_hex)
        sm.register("view.ab_compare", self.toggle_ab_compare_mode)
        sm.register("view.ab_pin_ref", self.toggle_ab_pin_reference)
        sm.register("view.icc_toggle", self.toggle_icc_color_management)
        sm.register("pair.toggle_mode", self.toggle_pair_raw_jpeg_mode)
        sm.register("pair.swap_member", self.swap_current_raw_jpg_pair)
        sm.register("rating.toggle_pick", self.toggle_current_pick_star)
        sm.register("rating.clear", lambda: self.set_current_star_rating(0))
        for star_n in range(1, 6):
            sm.register(
                f"rating.rate_{star_n}",
                lambda n=star_n: self.set_current_star_rating(n),
            )
        sm.register("media.play_pause", self.toggle_animation_playback)
        sm.register("media.prev_frame", lambda: self.step_frame_or_page(-1))
        sm.register("media.next_frame", lambda: self.step_frame_or_page(1))
        sm.register("panel.folder_tree", self.toggle_folder_tree_panel)
        sm.register("panel.playlist", self.toggle_playlist_panel)
        sm.register("panel.info", self.show_exif_info_tab)
        sm.register("panel.thumbnails", self.toggle_thumbnail_strip)
        sm.register("file.delete", self.delete_current_to_trash)
        sm.register("file.rename", self.rename_current_file)
        sm.register("file.copy_to", self.prompt_copy_current_to)
        sm.register("file.move_to", self.prompt_move_current_to)
        sm.register("file.save_rotated_as", self.prompt_save_rotated_view_as)
        sm.register("file.copy_image", self.copy_current_image_to_clipboard)
        sm.register("file.copy_path", self.copy_current_path_to_clipboard)
        for s_idx in range(QUICK_SORT_SLOT_COUNT):
            sm.register(
                f"sort_slot.{s_idx + 1}",
                lambda idx=s_idx: self.trigger_quick_sort_slot(idx),
            )
        sm.register("app.settings", lambda: self.open_settings_dialog(0))

    def _connect_signals(self) -> None:
        self._canvas_container.resized.connect(self._reposition_overlays)

        self._ipc_server.activate_requested.connect(self.handle_external_instance_request)
        self._file_ops.operation_succeeded.connect(self._on_file_op_succeeded)
        self._file_ops.operation_failed.connect(self._on_file_op_failed)

        # 画布信号（主视口 A 与 AB 对比副视口 B 双向同步缩放与平移）
        self._image_view.open_file_requested.connect(self.prompt_open_file)
        self._image_view.open_folder_requested.connect(self.prompt_open_folder)
        self._image_view.prev_requested.connect(self.show_prev_image)
        self._image_view.next_requested.connect(self.show_next_image)
        self._image_view.fullscreen_toggle_requested.connect(self.toggle_fullscreen)
        self._image_view.context_menu_requested.connect(self._popup_context_menu)
        self._image_view.zoom_changed.connect(self._on_zoom_changed)
        self._image_view.viewport_synced_changed.connect(
            lambda: self._sync_ab_viewport(self._image_view, self._compare_view)
        )
        self._image_view.transform_changed.connect(self._refresh_info_osd_text)
        self._image_view.animation_state_changed.connect(self._on_media_state_changed)
        self._image_view.loupe_state_changed.connect(self._control_bar.set_loupe_checked)
        self._image_view.viewport_mouse_moved.connect(self._on_viewport_mouse_moved)
        self._image_view.roi_requested.connect(self._image_engine.request_roi)
        self._image_view.full_raw_requested.connect(self._on_full_raw_requested)

        self._compare_view.prev_requested.connect(self.show_prev_image)
        self._compare_view.next_requested.connect(self.show_next_image)
        self._compare_view.fullscreen_toggle_requested.connect(self.toggle_fullscreen)
        self._compare_view.context_menu_requested.connect(self._popup_context_menu)
        self._compare_view.viewport_mouse_moved.connect(self._on_viewport_mouse_moved)
        self._compare_view.viewport_synced_changed.connect(
            lambda: self._sync_ab_viewport(self._compare_view, self._image_view)
        )
        self._compare_view.full_raw_requested.connect(self._on_compare_full_raw_requested)

        # 控制栏信号
        self._control_bar.open_file_clicked.connect(self.prompt_open_file)
        self._control_bar.open_folder_clicked.connect(self.prompt_open_folder)
        self._control_bar.recent_clicked.connect(self._playlist_panel.popup_recent_menu_at)
        self._control_bar.prev_clicked.connect(self.show_prev_image)
        self._control_bar.next_clicked.connect(self.show_next_image)
        self._control_bar.slideshow_clicked.connect(self.toggle_slideshow)
        self._control_bar.rotate_left_clicked.connect(self.rotate_left)
        self._control_bar.rotate_right_clicked.connect(self.rotate_right)
        self._control_bar.zoom_out_clicked.connect(self._image_view.zoom_out)
        self._control_bar.zoom_in_clicked.connect(self._image_view.zoom_in)
        self._control_bar.zoom_100_clicked.connect(self._image_view.zoom_to_original)
        self._control_bar.zoom_fit_clicked.connect(self._image_view.zoom_to_fit_toggle)
        self._control_bar.anim_toggle_clicked.connect(self.toggle_animation_playback)
        self._control_bar.frame_prev_clicked.connect(lambda: self.step_frame_or_page(-1))
        self._control_bar.frame_next_clicked.connect(lambda: self.step_frame_or_page(1))
        self._control_bar.anim_speed_clicked.connect(self.cycle_animation_speed)
        self._control_bar.dual_page_toggled.connect(self.toggle_dual_page_mode)
        self._control_bar.ab_compare_toggled.connect(self.toggle_ab_compare_mode)
        self._control_bar.star_pick_clicked.connect(self.toggle_current_pick_star)
        self._control_bar.loupe_toggled.connect(self.toggle_loupe_lock)
        self._control_bar.checkerboard_toggled.connect(self.toggle_checkerboard_background)
        self._control_bar.folder_tree_toggled.connect(self.toggle_folder_tree_panel)
        self._control_bar.playlist_toggled.connect(self.toggle_playlist_panel)
        self._control_bar.thumbnails_toggled.connect(self.toggle_thumbnail_strip)
        self._control_bar.settings_clicked.connect(lambda: self.open_settings_dialog(0))
        self._control_bar.fullscreen_clicked.connect(self.toggle_fullscreen)
        self._control_bar.mouse_entered.connect(self._on_control_bar_entered)
        self._control_bar.mouse_left.connect(self._on_control_bar_left)

        # 左侧目录树
        self._folder_tree.folder_selected.connect(
            lambda folder: self.open_path(folder, record_recent=True)
        )
        self._folder_tree.recursive_toggled.connect(self._on_recursive_toggled)
        self._folder_tree.bookmark_toggle_requested.connect(self._on_bookmark_toggle)
        self._folder_tree.close_requested.connect(self.toggle_folder_tree_panel)

        # 右侧面板
        self._right_panel.tab_changed.connect(self._on_right_tab_changed)
        self._right_panel.close_requested.connect(self.toggle_playlist_panel)
        self._playlist_panel.row_activated.connect(self.jump_to_playlist_index)
        self._playlist_panel.sort_changed.connect(self._on_sort_changed)
        self._playlist_panel.filter_changed.connect(self._on_filter_changed)
        self._playlist_panel.min_rating_filter_changed.connect(self.set_min_rating_filter)
        self._playlist_panel.batch_export_rated_requested.connect(
            self.prompt_batch_export_rated
        )
        self._playlist_panel.clear_ratings_requested.connect(self.clear_current_list_ratings)
        self._playlist_panel.recent_path_selected.connect(
            lambda p: self.open_path(p, record_recent=True)
        )
        self._playlist_panel.clear_recent_requested.connect(self.clear_recent_history)
        self._info_panel.value_copied.connect(
            lambda key, _val: self._osd.show_toast(f"📋 已复制「{key}」")
        )

        # 底部缩略图条
        self._thumbnail_strip.item_activated.connect(self.jump_to_playlist_index)

        # 后台引擎（含 AB 对比副图、双页解码与直方图回调）
        self._image_engine.image_ready.connect(self._on_image_decoded)
        self._image_engine.compare_image_ready.connect(self._on_compare_image_decoded)
        self._image_engine.dual_images_ready.connect(self._on_dual_images_decoded)
        self._image_engine.roi_patch_ready.connect(self._image_view.apply_roi_patch)
        self._exif_extractor.metadata_ready.connect(self._on_exif_metadata_ready)
        self._hist_calculator.histogram_ready.connect(self._on_histogram_ready)
        self._folder_scanner.scan_completed.connect(self._on_folder_scan_completed)
        self._adjacent_finder.adjacent_found.connect(self._on_adjacent_folder_found)
        self._folder_watcher.folder_changed.connect(self._on_watched_folder_changed)

    def _popup_context_menu(self, global_pos: QPoint) -> None:
        menu = build_potplayer_context_menu(self)
        menu.exec(global_pos)

    def _on_right_tab_changed(self, tab_idx: int) -> None:
        self._config.right_panel_tab = tab_idx

    def _open_archive_container(
        self,
        archive_path: Path,
        target_member_path: Path | None = None,
        select_last: bool = False,
    ) -> None:
        """免解压异步扫描并打开 ZIP / CBZ 漫画压缩包。"""
        self.stop_slideshow(silent=True)
        self._config.last_open_dir = str(archive_path.parent)
        self._playlist_panel.reset_filters_silently()
        self._playlist.set_filter(None, "")
        self._playlist.set_min_rating_filter(0)

        self._folder_watcher.stop()
        self._folder_tree.set_current_folder(
            archive_path.parent,
            is_bookmarked=self._config.is_bookmarked(archive_path.parent),
        )

        self._is_scanning_folder = True
        self._scan_mode = "folder_open_last" if select_last else "archive_open"
        self._update_title_bar()
        self._folder_scanner.start_scan(
            folder=archive_path,
            supported_extensions=self._supported_exts,
            target_path=target_member_path,
            recursive=True,
        )

    def _open_single_file(self, file_path: Path) -> None:
        self.stop_slideshow(silent=True)
        parent_dir = file_path.parent
        self._config.last_open_dir = str(parent_dir)
        self._playlist_panel.reset_filters_silently()
        self._playlist.set_filter(None, "")
        self._playlist.set_min_rating_filter(0)

        seed_entry = FileEntry.from_path(file_path)
        self._playlist.set_entries(
            [seed_entry],
            folder=parent_dir,
            target_path=file_path,
            already_sorted_by_name=True,
        )
        self._folder_tree.set_current_folder(
            parent_dir,
            is_bookmarked=self._config.is_bookmarked(parent_dir),
        )
        self._folder_watcher.watch(parent_dir)
        self._sync_all_list_views()

        self._is_scanning_folder = True
        self._scan_mode = "single_seed"
        self._view_load_seq += 1
        self._primary_target_path = file_path
        self._osd.set_status_badge("")
        self._update_title_bar()
        self._image_engine.request_image(file_path, preload_neighbors=[])

        self._folder_scanner.start_scan(
            folder=parent_dir,
            supported_extensions=self._supported_exts,
            target_path=file_path,
            recursive=self._config.include_subfolders,
        )

    def _open_directory(self, folder_path: Path, select_last: bool = False) -> None:
        self.stop_slideshow(silent=True)
        self._config.last_open_dir = str(folder_path)
        self._playlist_panel.reset_filters_silently()
        self._playlist.set_filter(None, "")
        self._playlist.set_min_rating_filter(0)

        self._folder_tree.set_current_folder(
            folder_path,
            is_bookmarked=self._config.is_bookmarked(folder_path),
        )
        self._folder_watcher.watch(folder_path)

        self._is_scanning_folder = True
        self._scan_mode = "folder_open_last" if select_last else "folder_open"
        self._update_title_bar()
        self._folder_scanner.start_scan(
            folder=folder_path,
            supported_extensions=self._supported_exts,
            target_path=None,
            recursive=self._config.include_subfolders,
        )

    def _on_folder_scan_completed(
        self,
        folder: Path,
        entries: list[FileEntry],
        target_path: object,
    ) -> None:
        self._is_scanning_folder = False
        mode = self._scan_mode
        anchor: Path | None = target_path if isinstance(target_path, Path) else None

        if mode == "single_seed" and anchor is not None and anchor.is_file():
            anchor_key = normalize_path_key(anchor)
            if not any(normalize_path_key(e.path) == anchor_key for e in entries):
                entries.append(FileEntry.from_path(anchor))

        if not entries:
            self._playlist.clear()
            self._info_panel.clear_metadata()
            self._osd.clear_info_content()
            self._sync_all_list_views()
            self._update_title_bar()
            if is_archive_file(folder):
                self._osd.show_toast(f"压缩包内未找到支持的图片: {folder.name}")
            return

        previous_active = self._playlist.current_path
        if mode in ("single_seed", "watcher_refresh"):
            effective_anchor = previous_active or anchor
        else:
            effective_anchor = anchor

        selected_path = self._playlist.set_entries(
            entries,
            folder=folder,
            target_path=effective_anchor,
            already_sorted_by_name=True,
        )

        if mode == "folder_open_last" and self._playlist.total_count > 0:
            selected_path = self._playlist.last()
        elif (
            mode == "watcher_refresh"
            and previous_active is not None
            and self._playlist.index_of(previous_active) < 0
            and self._playlist.total_count > 0
        ):
            clamped_idx = max(
                0, min(self._fallback_index_on_refresh, self._playlist.total_count - 1)
            )
            selected_path = self._playlist.select_index(clamped_idx)

        self._sync_all_list_views()
        if self._config.sync_xmp_sidecar and self._playlist.entries:
            self._rating_store.import_xmp_ratings_for_entries(self._playlist.entries)
            self._playlist_panel.refresh_badges()
            self._thumbnail_strip.refresh_badges()
        if mode == "archive_open":
            self._osd.show_toast(f"📦 已载入漫画包: {folder.name}（共 {len(entries)} 页）")

        if (
            mode in ("single_seed", "watcher_refresh")
            and not self._config.dual_page_mode
            and selected_path is not None
            and previous_active is not None
            and normalize_path_key(selected_path) == normalize_path_key(previous_active)
        ):
            neighbors = self._playlist.get_neighbor_paths(
                radius=self._config.preload_count,
                prefer_forward=self._last_nav_forward,
                loop_mode=self._config.loop_mode,
            )
            self._image_engine.schedule_preloads_for_current(neighbors)
            self._update_title_bar()
            self._refresh_info_osd_text()
        elif selected_path is not None:
            self._load_playlist_current()

    def _on_watched_folder_changed(self, folder: Path) -> None:
        if self._playlist.folder is None or is_archive_file(self._playlist.folder):
            return
        if normalize_path_key(folder) != normalize_path_key(self._playlist.folder):
            return

        self._fallback_index_on_refresh = max(0, self._playlist.current_index)
        self._is_scanning_folder = True
        self._scan_mode = "watcher_refresh"
        self._folder_scanner.start_scan(
            folder=folder,
            supported_extensions=self._supported_exts,
            target_path=self._playlist.current_path,
            recursive=self._config.include_subfolders,
        )

    def _on_adjacent_folder_found(self, target_obj: object, select_last: bool) -> None:
        if isinstance(target_obj, Path):
            if is_archive_file(target_obj):
                self._record_recent(target_obj)
                self._open_archive_container(target_obj, select_last=select_last)
                self._osd.show_toast(f"📦 切换漫画卷: {target_obj.name}")
                return
            if target_obj.is_dir():
                self._record_recent(target_obj)
                self._open_directory(target_obj, select_last=select_last)
                self._osd.show_toast(f"📁 切换文件夹: {target_obj.name}")
                return
        self._osd.show_toast("没有更多相邻图片文件夹或漫画卷")

    def _on_recursive_toggled(self, checked: bool) -> None:
        self._config.include_subfolders = checked
        if (
            self._playlist.folder is not None
            and not is_archive_file(self._playlist.folder)
            and self._playlist.folder.is_dir()
        ):
            self._fallback_index_on_refresh = max(0, self._playlist.current_index)
            self._is_scanning_folder = True
            self._scan_mode = "watcher_refresh"
            self._folder_scanner.start_scan(
                folder=self._playlist.folder,
                supported_extensions=self._supported_exts,
                target_path=self._playlist.current_path,
                recursive=checked,
            )
        self._osd.show_toast("包含子文件夹: 开启" if checked else "包含子文件夹: 关闭")

    def _on_bookmark_toggle(self, folder: Path) -> None:
        if self._config.is_bookmarked(folder):
            self._config.remove_bookmark(folder)
            self._osd.show_toast(f"已取消收藏: {folder.name}")
        else:
            self._config.add_bookmark(folder)
            self._osd.show_toast(f"⭐ 已加入收藏夹: {folder.name}")

        self._folder_tree.refresh_bookmarks(self._config.bookmarks)
        if self._playlist.folder is not None:
            check_dir = (
                self._playlist.folder.parent
                if is_archive_file(self._playlist.folder)
                else self._playlist.folder
            )
            self._folder_tree.update_bookmark_star(self._config.is_bookmarked(check_dir))
        self._config_mgr.save()

    def _on_sort_changed(
        self,
        field_obj: object,
        ascending: bool,
        reshuffle: bool,
    ) -> None:
        if not isinstance(field_obj, SortField):
            return
        self._config.sort_field = field_obj
        self._config.sort_ascending = ascending
        prev_current = self._playlist.current_path
        new_current = self._playlist.set_sorting(
            field=field_obj,
            ascending=ascending,
            reshuffle=reshuffle,
        )
        self._sync_all_list_views()
        if new_current is not None and (new_current != prev_current or self._config.dual_page_mode):
            self._load_playlist_current()
        else:
            self._update_title_bar()
            self._refresh_info_osd_text()

    def _on_filter_changed(self, ext_set_obj: object, keyword: str) -> None:
        exts: set[str] | None = ext_set_obj if isinstance(ext_set_obj, set) else None
        prev_current = self._playlist.current_path
        new_current = self._playlist.set_filter(extensions=exts, keyword=keyword)
        self._sync_all_list_views()

        if new_current is None:
            self._update_title_bar()
        elif (
            prev_current is None
            or normalize_path_key(new_current) != normalize_path_key(prev_current)
            or self._config.dual_page_mode
        ):
            self._load_playlist_current()
        else:
            self._update_title_bar()
            self._refresh_info_osd_text()

    def _record_recent(self, path: Path) -> None:
        self._config.add_recent_path(path)
        self._playlist_panel.set_recent_paths(self._config.recent_paths)
        self._playlist_panel.set_rating_getter(self._rating_store.get_entry_rating)

    def _on_clear_recent(self) -> None:
        self._config.clear_recent_paths()
        self._playlist_panel.set_recent_paths([])
        self._config_mgr.save()

    def _sync_all_list_views(self) -> None:
        entries = self._playlist.entries
        curr_idx = self._playlist.current_index
        total = self._playlist.total_count

        self._playlist_panel.sync_playlist_view(
            entries=entries,
            current_index=curr_idx,
            raw_total_count=self._playlist.raw_count,
            available_exts=self._playlist.available_extensions(),
        )
        self._thumbnail_strip.set_entries(entries, current_index=curr_idx)
        self._control_bar.setNavigationEnabled(total > 0)
        self._control_bar.update_counter(curr_idx + 1 if curr_idx >= 0 else 0, total)
        self._control_bar.set_star_rating(self.get_current_star_rating())

    def _sync_selection_across_panels(self) -> None:
        curr_idx = self._playlist.current_index
        total = self._playlist.total_count
        self._playlist_panel.update_current_index(curr_idx)
        self._thumbnail_strip.update_current_index(curr_idx)
        self._control_bar.update_counter(curr_idx + 1 if curr_idx >= 0 else 0, total)
        self._control_bar.set_star_rating(self.get_current_star_rating())

    def _load_playlist_current(self) -> None:
        """请求解码当前选中的图片（兼容 AB 双视口同步对比与双页漫画模式）。"""
        current = self._playlist.current_path
        if current is None:
            return

        curr_idx = self._playlist.current_index
        total = self._playlist.total_count
        self._control_bar.setNavigationEnabled(True)
        self._control_bar.update_counter(curr_idx + 1, total)
        self._control_bar.set_star_rating(self.get_current_star_rating())

        self._view_load_seq += 1
        self._osd.set_status_badge("")

        # 双页模式下前后预加载半径自动翻倍到至少 3~4 页，确保双页连翻丝滑
        eff_radius = max(self._config.preload_count, 4 if self._config.dual_page_mode else 2)
        neighbors = self._playlist.get_neighbor_paths(
            radius=eff_radius,
            prefer_forward=self._last_nav_forward,
            loop_mode=self._config.loop_mode,
        )

        # 分支 1：AB 双视口同步缩放/平移细节对比模式
        if self._ab_compare_active:
            left_path, right_path = self._resolve_ab_paths()
            self._primary_target_path = left_path
            self._compare_target_path = right_path
            self._update_ab_corner_badges(left_path, right_path)
            if left_path is not None:
                # 若左侧为锁定基准图且已显示在同一路径且非强制重载，保留 A 视口不动，仅刷新右侧 B
                need_reload_left = (
                    self._preserve_view_on_reload_once
                    or self._image_view.is_dual_display_active
                    or self._current_decoded is None
                    or normalize_path_key(self._current_decoded.path) != normalize_path_key(left_path)
                )
                if need_reload_left:
                    self._image_engine.request_image(left_path, preload_neighbors=neighbors)
            if right_path is not None:
                self._image_engine.request_compare_image(right_path)
            self._update_title_bar()
            return

        self._primary_target_path = current
        self._compare_target_path = None

        if self._config.dual_page_mode and (curr_idx + 1) < total:
            second_path = self._playlist.entries[curr_idx + 1].path
            hit = self._image_engine.request_dual_images(
                current,
                second_path,
                preload_neighbors=neighbors,
            )
            if not hit:
                self._update_title_bar(pending_path=current)
            return

        hit = self._image_engine.request_image(current, preload_neighbors=neighbors)
        if not hit:
            self._update_title_bar(pending_path=current)

    def _on_full_raw_requested(self, path: Path) -> None:
        """当用户缩放到 ≥100% 或激活局部放大镜时，按需触发第三步 RAW 全尺寸精解。"""
        expected = self._primary_target_path or self._playlist.current_path
        if expected is None or normalize_path_key(expected) != normalize_path_key(path):
            return
        status = self._image_engine.request_full_raw(path)
        if status in ("started", "inflight"):
            self._osd.set_status_badge(f"⏳ {self._tr.tr('status.raw_full_decoding')}")
            self._update_title_bar()

    def _on_image_decoded(self, decoded_obj: object) -> None:
        if not isinstance(decoded_obj, DecodedImage):
            return
        expected = self._primary_target_path or self._playlist.current_path
        if expected is not None and normalize_path_key(decoded_obj.path) != normalize_path_key(expected):
            return

        is_same_seq_upgrade = (
            self._rendered_load_seq == self._view_load_seq
            and self._current_decoded is not None
            and normalize_path_key(self._current_decoded.path) == normalize_path_key(decoded_obj.path)
        )
        preserve_view_reload = self._preserve_view_on_reload_once and (
            self._preserve_view_cross_path_once
            or (
                self._current_decoded is not None
                and normalize_path_key(self._current_decoded.path) == normalize_path_key(decoded_obj.path)
            )
        )
        self._preserve_view_on_reload_once = False
        self._preserve_view_cross_path_once = False
        self._rendered_load_seq = self._view_load_seq

        self._current_decoded = decoded_obj
        self._secondary_decoded = None
        if not is_same_seq_upgrade:
            self._current_metadata = None

        if decoded_obj.is_raw_placeholder:
            self._osd.set_status_badge(f"⏳ {self._tr.tr('status.raw_decoding')}")
        elif self._image_engine.is_full_raw_decoding:
            self._osd.set_status_badge(f"⏳ {self._tr.tr('status.raw_full_decoding')}")
        else:
            self._osd.set_status_badge("")

        preserve = self._preserve_orientation_once
        self._preserve_orientation_once = False

        self._suppress_zoom_osd = True
        try:
            if is_same_seq_upgrade or preserve_view_reload:
                self._image_view.upgrade_decoded_image_in_place(decoded_obj)
            else:
                self._image_view.display_decoded_image(
                    decoded_obj,
                    preserve_orientation=preserve,
                )
        finally:
            self._suppress_zoom_osd = False

        if self._ab_compare_active:
            self._sync_ab_viewport(self._image_view, self._compare_view)
            self._update_ab_corner_badges(self._primary_target_path, self._compare_target_path)

        self._post_display_metadata_and_histogram(decoded_obj)

    def _on_dual_images_decoded(self, dec1_obj: object, dec2_obj: object) -> None:
        """双页图像对后台解码完成回调：智能判断宽幅跨页单张展示或左右并排成书展示。"""
        if not isinstance(dec1_obj, DecodedImage) or not isinstance(dec2_obj, DecodedImage):
            return
        current = self._playlist.current_path
        if current is None or normalize_path_key(dec1_obj.path) != normalize_path_key(current):
            return

        self._current_decoded = dec1_obj
        self._current_metadata = None
        self._preserve_orientation_once = False

        use_single_for_wide = self._config.auto_single_wide_page and (
            _is_wide_spread_image(dec1_obj) or _is_wide_spread_image(dec2_obj)
        )

        self._suppress_zoom_osd = True
        try:
            if use_single_for_wide or not dec2_obj.is_valid:
                self._secondary_decoded = None
                self._image_view.display_decoded_image(dec1_obj, preserve_orientation=False)
            else:
                self._secondary_decoded = dec2_obj
                self._image_view.display_dual_decoded_images(
                    primary=dec1_obj,
                    secondary=dec2_obj,
                    right_to_left=self._config.manga_right_to_left,
                )
        finally:
            self._suppress_zoom_osd = False

        self._post_display_metadata_and_histogram(dec1_obj)

    def _post_display_metadata_and_histogram(self, decoded_obj: DecodedImage) -> None:
        """主图/双页图上屏后触发异步 EXIF 元数据提取与 RGB/亮度直方图计算。"""
        self._on_media_state_changed()
        self._update_title_bar()
        self._refresh_info_osd_text()

        multi_desc = ""
        if decoded_obj.is_animated:
            multi_desc = f"动态图（共 {decoded_obj.frame_count} 帧）"
        elif decoded_obj.is_multipage:
            multi_desc = f"多页文档（第 {decoded_obj.page_index + 1} / {decoded_obj.page_count} 页）"
        elif self._image_view.is_dual_display_active and self._secondary_decoded is not None:
            sec_name = display_name_for_path(self._secondary_decoded.path)
            multi_desc = f"双页并排（配对页：{sec_name}）"

        self._exif_extractor.request_metadata(
            path=decoded_obj.path,
            width=decoded_obj.original_width,
            height=decoded_obj.original_height,
            format_name=decoded_obj.format_name,
            color_mode=decoded_obj.color_mode,
            multi_info=multi_desc,
            decode_source=decoded_obj.raw_source_label,
            icc_profile=decoded_obj.icc_profile_name,
            rating=self.get_current_star_rating(),
        )
        # 直方图严格基于最终真实解码图像计算：跳过 Stage 1 临时内嵌占位图，避免先闪出相机风格直方图
        if decoded_obj.is_valid and not decoded_obj.is_raw_placeholder:
            self._hist_calculator.request_histogram(decoded_obj.path, decoded_obj.image)
        elif not decoded_obj.is_valid or decoded_obj.is_raw_placeholder:
            self._info_panel.update_histogram(None)

        if self._config.control_bar_autohide and not self._hovering_control_bar:
            self._bar_hide_timer.start()

    def _on_exif_metadata_ready(self, meta_obj: object) -> None:
        if not isinstance(meta_obj, ImageMetadata):
            return
        expected = self._primary_target_path or self._playlist.current_path
        if expected is None or normalize_path_key(meta_obj.path) != normalize_path_key(expected):
            return
        self._current_metadata = meta_obj
        self._info_panel.display_metadata(meta_obj)
        self._refresh_info_osd_text()

    def _on_histogram_ready(self, hist_obj: object) -> None:
        if not isinstance(hist_obj, HistogramData):
            return
        expected = self._primary_target_path or self._playlist.current_path
        if expected is None or normalize_path_key(hist_obj.path) != normalize_path_key(expected):
            return
        self._info_panel.update_histogram(hist_obj)

    def _on_media_state_changed(self) -> None:
        decoded = self._current_decoded
        is_anim = self._image_view.is_animated
        is_mp = bool(decoded is not None and decoded.is_multipage)

        if is_anim:
            self._control_bar.update_media_controls(
                is_animated=True,
                is_playing=self._image_view.is_animation_playing,
                current_idx_one_based=self._image_view.animation_frame_index + 1,
                total_count=self._image_view.animation_frame_count,
                speed=self._image_view.animation_speed,
                is_multipage=False,
            )
        elif is_mp and decoded is not None:
            self._control_bar.update_media_controls(
                is_animated=False,
                is_playing=False,
                current_idx_one_based=decoded.page_index + 1,
                total_count=decoded.page_count,
                speed=1.0,
                is_multipage=True,
            )
        else:
            self._control_bar.update_media_controls(
                is_animated=False,
                is_playing=False,
                current_idx_one_based=1,
                total_count=1,
                speed=1.0,
                is_multipage=False,
            )
        self._reposition_overlays()
        if self._osd.is_info_visible:
            self._refresh_info_osd_text()

    def _on_zoom_changed(self, zoom_factor: float) -> None:
        if self._config.zoom_mode == ZoomMode.LOCKED:
            self._config.locked_zoom_factor = zoom_factor
        self._control_bar.update_zoom_percent(zoom_factor)
        self._update_title_bar()
        if not self._suppress_zoom_osd and self._image_view.has_image:
            self._osd.show_toast(f"缩放: {round(zoom_factor * 100)}%", duration_ms=1100)
        if self._osd.is_info_visible:
            self._refresh_info_osd_text()

    def _refresh_info_osd_text(self) -> None:
        current_path = self._playlist.current_path
        decoded = self._current_decoded
        if current_path is None:
            self._osd.clear_info_content()
            return

        idx = self._playlist.current_index + 1
        total = self._playlist.total_count
        disp_name = display_name_for_path(current_path)
        if self._image_view.is_dual_display_active and self._secondary_decoded is not None:
            sec_name = display_name_for_path(self._secondary_decoded.path)
            title_line = f"{disp_name} + {sec_name}   [{idx}-{idx + 1} / {total}]"
        else:
            title_line = f"{disp_name}   [{idx} / {total}]"

        lines: list[str] = []
        if (
            decoded is not None
            and normalize_path_key(decoded.path) == normalize_path_key(current_path)
        ):
            spec_parts: list[str] = []
            if decoded.is_valid and decoded.original_width > 0:
                spec_parts.append(f"{decoded.original_width} × {decoded.original_height}")
            if decoded.format_name:
                spec_parts.append(decoded.format_name)
            if decoded.file_size > 0:
                spec_parts.append(format_file_size(decoded.file_size))
            spec_parts.append(f"缩放 {round(self._image_view.zoom_factor * 100)}%")

            if self._config.dual_page_mode:
                dir_tag = "双页(右→左)" if self._config.manga_right_to_left else "双页(左→右)"
                spec_parts.append(dir_tag)
            if self._image_view.rotation_degrees != 0:
                spec_parts.append(f"旋转 {self._image_view.rotation_degrees}°")
            if self._image_view.is_flipped_horizontal:
                spec_parts.append("水平翻转")
            if self._image_view.is_flipped_vertical:
                spec_parts.append("垂直翻转")
            lines.append(" · ".join(spec_parts))

            if decoded.raw_source_label:
                lines.append(f"🎞 {decoded.raw_source_label}")
            if decoded.icc_profile_name:
                lines.append(f"🎨 ICC: {decoded.icc_profile_name}")

            if self._image_view.is_animated:
                st_txt = "播放中" if self._image_view.is_animation_playing else "已暂停"
                f_idx = self._image_view.animation_frame_index + 1
                f_cnt = self._image_view.animation_frame_count
                spd = self._image_view.animation_speed
                lines.append(f"🎬 动图{st_txt} · 帧 {f_idx}/{f_cnt} · 倍速 {spd:g}x")
            elif decoded.is_multipage:
                lines.append(
                    f"📑 多页文档 · 第 {decoded.page_index + 1} / {decoded.page_count} 页"
                )

        curr_entry = self._playlist.current_entry
        curr_star = self.get_current_star_rating()
        extra_tags: list[str] = []
        if curr_entry is not None and curr_entry.is_paired and curr_entry.companion_path is not None:
            extra_tags.append(
                f"🔗 {curr_entry.pair_badge_text}（按 G 切 {curr_entry.companion_path.suffix.upper().lstrip('.')}）"
            )
        if curr_star > 0:
            extra_tags.append(f"⭐ {format_stars_text(curr_star, show_empty=True)}")
        if extra_tags:
            lines.append(" · ".join(extra_tags))

        if self._current_metadata is not None and self._current_metadata.has_exif:
            summary = self._current_metadata.brief_exif_summary()
            if summary:
                lines.append(f"📷 {summary}")

        self._osd.update_info_content(title_line, lines)

    def _update_title_bar(self, pending_path: Path | None = None) -> None:
        current_path = pending_path or self._playlist.current_path
        if current_path is None:
            if self._is_scanning_folder:
                self.setWindowTitle(f"{self._tr.tr('status.loading')} — {__app_name__}")
            else:
                self.setWindowTitle(self._tr.tr("app.title"))
            return

        idx = self._playlist.current_index + 1
        total = self._playlist.total_count
        scan_suffix = "+" if self._is_scanning_folder else ""

        disp_name = display_name_for_path(current_path)
        split_arch = split_archive_member_path(current_path)
        if split_arch is not None:
            disp_name = f"[{split_arch[0].name}] {disp_name}"

        if (
            pending_path is None
            and self._image_view.is_dual_display_active
            and self._secondary_decoded is not None
        ):
            sec_short = Path(display_name_for_path(self._secondary_decoded.path)).name
            disp_name = f"{disp_name} + {sec_short}"
            index_part = f"{idx}-{min(total, idx + 1)}/{total}{scan_suffix}"
        else:
            index_part = f"{idx}/{total}{scan_suffix}" if total > 0 else "1/1"

        parts: list[str] = [disp_name, index_part]
        curr_entry = self._playlist.current_entry
        if curr_entry is not None and curr_entry.is_paired:
            parts.append(f"[{curr_entry.pair_badge_text}]")
        curr_star = self.get_current_star_rating()
        if curr_star > 0:
            parts.append("★" * curr_star)
        if self._ab_compare_active and self._compare_target_path is not None:
            parts.append(f"AB对比: {display_name_for_path(self._compare_target_path)}")

        decoded = self._current_decoded
        if (
            decoded is not None
            and normalize_path_key(decoded.path) == normalize_path_key(current_path)
        ):
            if decoded.is_valid and decoded.original_width > 0 and decoded.original_height > 0:
                parts.append(f"{decoded.original_width}×{decoded.original_height}")
            if decoded.is_multipage:
                parts.append(f"页 {decoded.page_index + 1}/{decoded.page_count}")
            if decoded.file_size > 0:
                parts.append(format_file_size(decoded.file_size))
            parts.append(f"{round(self._image_view.zoom_factor * 100)}%")
            if decoded.is_raw_placeholder:
                parts.append(self._tr.tr("status.raw_decoding"))
            elif self._image_engine.is_full_raw_decoding:
                parts.append(self._tr.tr("status.raw_full_decoding"))
        else:
            entry = self._playlist.current_entry
            if entry is not None and entry.size > 0:
                parts.append(format_file_size(entry.size))
            parts.append(self._tr.tr("status.loading"))

        self.setWindowTitle(f"{' · '.join(parts)} — {__app_name__}")

    def _apply_saved_panel_layout(self) -> None:
        self._folder_tree.setVisible(self._config.show_folder_tree)
        self._right_panel.setVisible(self._config.show_playlist_panel)
        self._thumbnail_strip.setVisible(self._config.show_thumbnail_strip)

        if len(self._config.h_splitter_sizes) == 3:
            self._h_splitter.setSizes(self._config.h_splitter_sizes)
        if len(self._config.v_splitter_sizes) == 2:
            self._v_splitter.setSizes(self._config.v_splitter_sizes)
        self._sync_panel_buttons()

    def _capture_splitter_sizes_if_windowed(self) -> None:
        if self.isFullScreen() or self._is_mini_mode:
            return
        h_sizes = self._h_splitter.sizes()
        if len(h_sizes) == 3:
            saved_h = list(self._config.h_splitter_sizes)
            if self._folder_tree.isVisible() and h_sizes[0] > 0:
                saved_h[0] = h_sizes[0]
            if h_sizes[1] > 0:
                saved_h[1] = h_sizes[1]
            if self._right_panel.isVisible() and h_sizes[2] > 0:
                saved_h[2] = h_sizes[2]
            self._config.h_splitter_sizes = saved_h

        v_sizes = self._v_splitter.sizes()
        if len(v_sizes) == 2:
            saved_v = list(self._config.v_splitter_sizes)
            if v_sizes[0] > 0:
                saved_v[0] = v_sizes[0]
            if self._thumbnail_strip.isVisible() and v_sizes[1] > 0:
                saved_v[1] = v_sizes[1]
            self._config.v_splitter_sizes = saved_v

    def _sync_panel_buttons(self) -> None:
        self._control_bar.sync_panel_buttons(
            tree_visible=self._folder_tree.isVisible(),
            playlist_visible=self._right_panel.isVisible(),
            thumbs_visible=self._thumbnail_strip.isVisible(),
        )

    def _reposition_overlays(self) -> None:
        cw = self._canvas_container.width()
        ch = self._canvas_container.height()

        self._osd.setGeometry(0, 0, max(260, cw - 12), max(160, min(320, ch - 60)))

        self._control_bar.adjustSize()
        bw = min(self._control_bar.sizeHint().width(), max(260, cw - 16))
        bh = self._control_bar.sizeHint().height()
        self._control_bar.resize(bw, bh)
        x = max(8, (cw - bw) // 2)
        y = max(8, ch - bh - 14)
        self._control_bar.move(x, y)

    def _on_viewport_mouse_moved(self, vp_pos: QPoint) -> None:
        if self.isFullScreen():
            self.unsetCursor()
            self._cursor_hide_timer.start()

        dist_from_bottom = self._image_view.viewport().height() - vp_pos.y()
        if dist_from_bottom <= 72:
            self._summon_control_bar()
        elif (
            self._image_view.has_image
            and self._config.control_bar_autohide
            and not self._hovering_control_bar
            and self._control_bar.isVisible()
            and not self._bar_hide_timer.isActive()
        ):
            self._bar_hide_timer.start()

    def _summon_control_bar(self) -> None:
        self._reposition_overlays()
        if not self._control_bar.isVisible():
            self._control_bar.show()
            self._control_bar.raise_()
        if not self._hovering_control_bar and self._image_view.has_image:
            self._bar_hide_timer.start()

    def _on_control_bar_entered(self) -> None:
        self._hovering_control_bar = True
        self._bar_hide_timer.stop()
        if self.isFullScreen():
            self.unsetCursor()
            self._cursor_hide_timer.stop()

    def _on_control_bar_left(self) -> None:
        self._hovering_control_bar = False
        if self._image_view.has_image and self._config.control_bar_autohide:
            self._bar_hide_timer.start()
        if self.isFullScreen():
            self._cursor_hide_timer.start()

    def _hide_control_bar_if_allowed(self) -> None:
        if not self._image_view.has_image:
            return
        if self._hovering_control_bar:
            return
        if self._config.control_bar_autohide or self.isFullScreen():
            self._control_bar.hide()

    def _hide_cursor_in_fullscreen(self) -> None:
        if self.isFullScreen() and not self._hovering_control_bar:
            self.setCursor(Qt.CursorShape.BlankCursor)

    def _get_initial_dialog_dir(self) -> str:
        if self._config.last_open_dir and Path(self._config.last_open_dir).is_dir():
            return self._config.last_open_dir
        pictures_dir = Path.home() / "Pictures"
        if pictures_dir.is_dir():
            return str(pictures_dir)
        return str(Path.home())

    def _restore_window_geometry(self) -> None:
        if not self._config.window_geometry_b64:
            return
        try:
            raw = QByteArray.fromBase64(self._config.window_geometry_b64.encode("ascii"))
            if not raw.isEmpty():
                self.restoreGeometry(raw)
        except Exception:
            pass
