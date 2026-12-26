"""底部悬浮式自动隐藏控制栏组件。

阶段三升级：
1. 新增幻灯片播放/暂停按钮（`Space`）及左旋/右旋 90° 按钮（`Ctrl+←` / `Ctrl+→`）。
2. 新增动态媒体控制区：当浏览 GIF/WebP 动图或多页 TIFF 时自动展开显示“上一帧/页”、“播放/暂停”、
   “帧/页进度”、“下一帧/页”以及“倍速切换（1.0x）”按钮；浏览普通静态单页图时自动折叠隐藏，保持界面极简。
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QEnterEvent
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QWidget

from kantu.app.i18n import Translator


class ControlBar(QFrame):
    """类 PotPlayer 极简底部悬浮控制栏。"""

    open_file_clicked = Signal()
    open_folder_clicked = Signal()
    recent_clicked = Signal(QWidget)
    prev_clicked = Signal()
    next_clicked = Signal()
    slideshow_clicked = Signal()
    rotate_left_clicked = Signal()
    rotate_right_clicked = Signal()
    zoom_out_clicked = Signal()
    zoom_in_clicked = Signal()
    zoom_100_clicked = Signal()
    zoom_fit_clicked = Signal()
    anim_toggle_clicked = Signal()
    frame_prev_clicked = Signal()
    frame_next_clicked = Signal()
    anim_speed_clicked = Signal()
    dual_page_toggled = Signal()
    ab_compare_toggled = Signal()
    star_pick_clicked = Signal()
    loupe_toggled = Signal()
    checkerboard_toggled = Signal(bool)
    folder_tree_toggled = Signal()
    playlist_toggled = Signal()
    thumbnails_toggled = Signal()
    settings_clicked = Signal()
    fullscreen_clicked = Signal()
    mouse_entered = Signal()
    mouse_left = Signal()

    def __init__(
        self,
        translator: Translator,
        checkerboard_enabled: bool = True,
        dual_page_enabled: bool = False,
        show_tree: bool = True,
        show_playlist: bool = True,
        show_thumbs: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("ControlBar")
        self.setMouseTracking(True)
        self._tr = translator

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 5, 10, 5)
        layout.setSpacing(3)

        self._btn_open = self._make_button("📂 打开", self._tr.tr("bar.open_file"))
        self._btn_open.clicked.connect(self.open_file_clicked.emit)

        self._btn_open_dir = self._make_button("📁", self._tr.tr("bar.open_folder"))
        self._btn_open_dir.clicked.connect(self.open_folder_clicked.emit)

        self._btn_recent = self._make_button("最近 ▾", self._tr.tr("bar.recent"))
        self._btn_recent.clicked.connect(lambda: self.recent_clicked.emit(self._btn_recent))

        self._btn_prev = self._make_button("◀", self._tr.tr("bar.prev"))
        self._btn_prev.clicked.connect(self.prev_clicked.emit)

        self._lbl_counter = QLabel("0 / 0", self)
        self._lbl_counter.setObjectName("BarInfoLabel")
        self._lbl_counter.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_counter.setMinimumWidth(60)

        self._btn_next = self._make_button("▶", self._tr.tr("bar.next"))
        self._btn_next.clicked.connect(self.next_clicked.emit)

        self._btn_slideshow = self._make_button(
            "▶ 幻灯",
            self._tr.tr("bar.slideshow"),
            checkable=True,
        )
        self._btn_slideshow.clicked.connect(self.slideshow_clicked.emit)

        self._btn_rot_l = self._make_button("⟲", self._tr.tr("bar.rotate_left"))
        self._btn_rot_l.clicked.connect(self.rotate_left_clicked.emit)

        self._btn_rot_r = self._make_button("⟳", self._tr.tr("bar.rotate_right"))
        self._btn_rot_r.clicked.connect(self.rotate_right_clicked.emit)

        self._btn_zoom_out = self._make_button("－", self._tr.tr("bar.zoom_out"))
        self._btn_zoom_out.clicked.connect(self.zoom_out_clicked.emit)

        self._btn_zoom_pct = self._make_button("100%", self._tr.tr("bar.zoom_100"))
        self._btn_zoom_pct.setMinimumWidth(52)
        self._btn_zoom_pct.clicked.connect(self.zoom_100_clicked.emit)

        self._btn_zoom_in = self._make_button("＋", self._tr.tr("bar.zoom_in"))
        self._btn_zoom_in.clicked.connect(self.zoom_in_clicked.emit)

        self._btn_zoom_fit = self._make_button("适应", self._tr.tr("bar.zoom_fit"))
        self._btn_zoom_fit.clicked.connect(self.zoom_fit_clicked.emit)

        # 动态动图 / 多页 TIFF 控制区
        self._media_box = QWidget(self)
        media_layout = QHBoxLayout(self._media_box)
        media_layout.setContentsMargins(0, 0, 0, 0)
        media_layout.setSpacing(2)

        self._media_sep = self._make_separator()
        self._btn_frame_prev = self._make_button("⏮", self._tr.tr("bar.frame_prev"))
        self._btn_frame_prev.clicked.connect(self.frame_prev_clicked.emit)

        self._btn_anim_toggle = self._make_button("⏸", self._tr.tr("bar.anim_toggle"))
        self._btn_anim_toggle.clicked.connect(self.anim_toggle_clicked.emit)

        self._lbl_frame_info = QLabel("1/1", self._media_box)
        self._lbl_frame_info.setObjectName("BarInfoLabel")
        self._lbl_frame_info.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._btn_frame_next = self._make_button("⏭", self._tr.tr("bar.frame_next"))
        self._btn_frame_next.clicked.connect(self.frame_next_clicked.emit)

        self._btn_anim_speed = self._make_button("1.0x", self._tr.tr("bar.anim_speed"))
        self._btn_anim_speed.clicked.connect(self.anim_speed_clicked.emit)

        media_layout.addWidget(self._media_sep)
        media_layout.addWidget(self._btn_frame_prev)
        media_layout.addWidget(self._btn_anim_toggle)
        media_layout.addWidget(self._lbl_frame_info)
        media_layout.addWidget(self._btn_frame_next)
        media_layout.addWidget(self._btn_anim_speed)
        self._media_box.setVisible(False)

        self._btn_checker = self._make_button(
            "棋盘格",
            self._tr.tr("bar.checkerboard"),
            checkable=True,
        )
        self._btn_checker.setChecked(checkerboard_enabled)
        self._btn_checker.toggled.connect(self.checkerboard_toggled.emit)

        self._btn_dual = self._make_button(
            "双页",
            self._tr.tr("bar.dual_page"),
            checkable=True,
        )
        self._btn_dual.setChecked(dual_page_enabled)
        self._btn_dual.clicked.connect(self.dual_page_toggled.emit)

        self._btn_ab = self._make_button(
            "AB对比",
            self._tr.tr("bar.ab_compare"),
            checkable=True,
        )
        self._btn_ab.clicked.connect(self.ab_compare_toggled.emit)

        self._btn_star = self._make_button(
            "☆",
            self._tr.tr("bar.star_pick"),
            checkable=True,
        )
        self._btn_star.clicked.connect(self.star_pick_clicked.emit)

        self._btn_loupe = self._make_button(
            "🔍",
            self._tr.tr("bar.loupe"),
            checkable=True,
        )
        self._btn_loupe.clicked.connect(self.loupe_toggled.emit)

        self._btn_tree = self._make_button(
            "目录",
            self._tr.tr("bar.toggle_tree"),
            checkable=True,
        )
        self._btn_tree.setChecked(show_tree)
        self._btn_tree.clicked.connect(self.folder_tree_toggled.emit)

        self._btn_playlist = self._make_button(
            "列表",
            self._tr.tr("bar.toggle_playlist"),
            checkable=True,
        )
        self._btn_playlist.setChecked(show_playlist)
        self._btn_playlist.clicked.connect(self.playlist_toggled.emit)

        self._btn_thumbs = self._make_button(
            "缩略图",
            self._tr.tr("bar.toggle_thumbs"),
            checkable=True,
        )
        self._btn_thumbs.setChecked(show_thumbs)
        self._btn_thumbs.clicked.connect(self.thumbnails_toggled.emit)

        self._btn_settings = self._make_button("⚙", self._tr.tr("bar.settings"))
        self._btn_settings.clicked.connect(self.settings_clicked.emit)

        self._btn_fullscreen = self._make_button("⛶ 全屏", self._tr.tr("bar.fullscreen"))
        self._btn_fullscreen.clicked.connect(self.fullscreen_clicked.emit)

        layout.addWidget(self._btn_open)
        layout.addWidget(self._btn_open_dir)
        layout.addWidget(self._btn_recent)
        layout.addWidget(self._make_separator())
        layout.addWidget(self._btn_prev)
        layout.addWidget(self._lbl_counter)
        layout.addWidget(self._btn_next)
        layout.addWidget(self._btn_slideshow)
        layout.addWidget(self._make_separator())
        layout.addWidget(self._btn_rot_l)
        layout.addWidget(self._btn_rot_r)
        layout.addWidget(self._btn_zoom_out)
        layout.addWidget(self._btn_zoom_pct)
        layout.addWidget(self._btn_zoom_in)
        layout.addWidget(self._btn_zoom_fit)
        layout.addWidget(self._media_box)
        layout.addWidget(self._make_separator())
        layout.addWidget(self._btn_dual)
        layout.addWidget(self._btn_ab)
        layout.addWidget(self._btn_star)
        layout.addWidget(self._btn_loupe)
        layout.addWidget(self._btn_checker)
        layout.addWidget(self._btn_tree)
        layout.addWidget(self._btn_playlist)
        layout.addWidget(self._btn_thumbs)
        layout.addWidget(self._make_separator())
        layout.addWidget(self._btn_settings)
        layout.addWidget(self._btn_fullscreen)

        self.setNavigationEnabled(False)
        self.adjustSize()

    def setNavigationEnabled(self, has_playlist: bool) -> None:
        for btn in (
            self._btn_prev,
            self._btn_next,
            self._btn_slideshow,
            self._btn_rot_l,
            self._btn_rot_r,
            self._btn_zoom_out,
            self._btn_zoom_in,
            self._btn_zoom_pct,
            self._btn_zoom_fit,
            self._btn_star,
        ):
            btn.setEnabled(has_playlist)

    def update_counter(self, current_one_based: int, total: int) -> None:
        if total <= 0 or current_one_based <= 0:
            self._lbl_counter.setText("0 / 0")
        else:
            self._lbl_counter.setText(f"{current_one_based} / {total}")

    def update_zoom_percent(self, zoom_factor: float) -> None:
        pct = round(zoom_factor * 100)
        self._btn_zoom_pct.setText(f"{pct}%")

    def set_slideshow_active(self, running: bool) -> None:
        self._btn_slideshow.blockSignals(True)
        self._btn_slideshow.setChecked(running)
        self._btn_slideshow.setText("⏸ 幻灯" if running else "▶ 幻灯")
        self._btn_slideshow.blockSignals(False)

    def update_media_controls(
        self,
        is_animated: bool,
        is_playing: bool,
        current_idx_one_based: int,
        total_count: int,
        speed: float,
        is_multipage: bool,
    ) -> None:
        """动态切换显示动图播放区或多页 TIFF 翻页区，普通单页图自动隐藏。"""
        if not is_animated and not is_multipage:
            if self._media_box.isVisible():
                self._media_box.setVisible(False)
                self.adjustSize()
            return

        self._media_box.setVisible(True)
        self._btn_anim_toggle.setVisible(is_animated)
        self._btn_anim_speed.setVisible(is_animated)

        if is_animated:
            self._btn_anim_toggle.setText("⏸" if is_playing else "▶")
            self._lbl_frame_info.setText(f"帧 {current_idx_one_based}/{total_count}")
            speed_str = (
                f"{speed:.2f}x" if abs(speed * 10 - round(speed * 10)) > 0.01 else f"{speed:.1f}x"
            )
            self._btn_anim_speed.setText(speed_str)
        else:
            self._lbl_frame_info.setText(f"页 {current_idx_one_based}/{total_count}")
        self.adjustSize()

    def set_fullscreen_state(self, is_fullscreen: bool) -> None:
        self._btn_fullscreen.setText("❐ 退出" if is_fullscreen else "⛶ 全屏")

    def set_checkerboard_checked(self, checked: bool) -> None:
        self._btn_checker.blockSignals(True)
        self._btn_checker.setChecked(checked)
        self._btn_checker.blockSignals(False)

    def set_dual_page_checked(self, checked: bool) -> None:
        self._btn_dual.blockSignals(True)
        self._btn_dual.setChecked(checked)
        self._btn_dual.blockSignals(False)

    def set_ab_compare_checked(self, checked: bool) -> None:
        self._btn_ab.blockSignals(True)
        self._btn_ab.setChecked(checked)
        self._btn_ab.blockSignals(False)

    def set_star_rating(self, rating: int) -> None:
        self._btn_star.blockSignals(True)
        if rating > 0:
            self._btn_star.setChecked(True)
            self._btn_star.setText(f"★{rating}")
        else:
            self._btn_star.setChecked(False)
            self._btn_star.setText("☆")
        self._btn_star.blockSignals(False)

    def set_loupe_checked(self, checked: bool) -> None:
        self._btn_loupe.blockSignals(True)
        self._btn_loupe.setChecked(checked)
        self._btn_loupe.blockSignals(False)

    def sync_panel_buttons(
        self,
        tree_visible: bool,
        playlist_visible: bool,
        thumbs_visible: bool,
    ) -> None:
        for btn, state in (
            (self._btn_tree, tree_visible),
            (self._btn_playlist, playlist_visible),
            (self._btn_thumbs, thumbs_visible),
        ):
            btn.blockSignals(True)
            btn.setChecked(state)
            btn.blockSignals(False)

    def enterEvent(self, event: QEnterEvent) -> None:
        self.mouse_entered.emit()
        super().enterEvent(event)

    def leaveEvent(self, event: object) -> None:
        self.mouse_left.emit()
        super().leaveEvent(event)  # type: ignore[arg-type]

    def _make_button(
        self,
        text: str,
        tooltip: str,
        checkable: bool = False,
    ) -> QPushButton:
        btn = QPushButton(text, self)
        btn.setObjectName("BarButton")
        btn.setToolTip(tooltip)
        btn.setCheckable(checkable)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        return btn

    def _make_separator(self) -> QFrame:
        sep = QFrame(self)
        sep.setObjectName("BarSeparator")
        sep.setFrameShape(QFrame.Shape.VLine)
        return sep
