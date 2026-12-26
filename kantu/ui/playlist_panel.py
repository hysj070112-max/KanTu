"""右侧虚拟化播放列表面板（含自然排序/多维排序、扩展名筛选、关键字搜索与最近文件菜单）。

性能设计：
1. 严格采用 `QListView` + `QAbstractListModel` + `QStyledItemDelegate` 虚拟化架构，
   开启 `setUniformItemSizes(True)`，即使加载 10,000+ 张图片也绝不为单张图创建 `QWidget`，
   列表滚动仅自绘视口内约 20~30 行，内存与帧率恒定。
2. 搜索框内置 120ms 防抖，按 `Esc` 或 `Enter` 自动归还主窗口键盘焦点，不影响方向键切图。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Final

from PySide6.QtCore import (
    QAbstractListModel,
    QModelIndex,
    QPersistentModelIndex,
    QRect,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QAction, QColor, QFont, QKeyEvent, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QMenu,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from kantu.app.config import SortField
from kantu.app.i18n import Translator
from kantu.core.playlist import FileEntry

ROLE_FILE_ENTRY: Final[int] = int(Qt.ItemDataRole.UserRole) + 1
ROLE_IS_CURRENT: Final[int] = int(Qt.ItemDataRole.UserRole) + 2
ROLE_RATING: Final[int] = int(Qt.ItemDataRole.UserRole) + 3
ROW_HEIGHT_PX: Final[int] = 28


def _short_size_text(num_bytes: int) -> str:
    if num_bytes <= 0:
        return ""
    if num_bytes < 1024:
        return f"{num_bytes} B"
    kb = num_bytes / 1024.0
    if kb < 1024.0:
        return f"{kb:.0f} KB"
    mb = kb / 1024.0
    return f"{mb:.1f} MB"


class PlaylistListModel(QAbstractListModel):
    """支持万级图片条目的虚拟化播放列表数据模型。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._entries: list[FileEntry] = []
        self._current_row: int = -1
        self._rating_getter: Callable[[FileEntry], int] | None = None

    def set_rating_getter(self, getter: Callable[[FileEntry], int] | None) -> None:
        self._rating_getter = getter

    @property
    def current_row(self) -> int:
        return self._current_row

    def rowCount(
        self,
        parent: QModelIndex | QPersistentModelIndex = QModelIndex(),
    ) -> int:
        if parent.isValid():
            return 0
        return len(self._entries)

    def data(
        self,
        index: QModelIndex | QPersistentModelIndex,
        role: int = int(Qt.ItemDataRole.DisplayRole),
    ) -> Any:
        if not index.isValid():
            return None
        row = index.row()
        if not (0 <= row < len(self._entries)):
            return None

        entry = self._entries[row]
        if role == Qt.ItemDataRole.DisplayRole:
            return entry.name
        if role == Qt.ItemDataRole.ToolTipRole:
            return str(entry.path)
        if role == ROLE_FILE_ENTRY:
            return entry
        if role == ROLE_IS_CURRENT:
            return row == self._current_row
        if role == ROLE_RATING:
            return self._rating_getter(entry) if self._rating_getter is not None else 0
        return None

    def set_entries(self, entries: list[FileEntry], current_row: int = -1) -> None:
        """批量替换列表数据（O(1) 级模型重置，无逐项信号风暴）。"""
        self.beginResetModel()
        self._entries = list(entries)
        self._current_row = current_row if 0 <= current_row < len(self._entries) else -1
        self.endResetModel()

    def set_current_row(self, new_row: int) -> None:
        """仅局部刷新旧高亮行与新高亮行（O(1) 局部重绘）。"""
        if new_row == self._current_row:
            return
        old_row = self._current_row
        self._current_row = new_row if 0 <= new_row < len(self._entries) else -1

        if 0 <= old_row < len(self._entries):
            old_idx = self.index(old_row, 0)
            self.dataChanged.emit(old_idx, old_idx, [ROLE_IS_CURRENT])
        if 0 <= self._current_row < len(self._entries):
            new_idx = self.index(self._current_row, 0)
            self.dataChanged.emit(new_idx, new_idx, [ROLE_IS_CURRENT])


class PlaylistItemDelegate(QStyledItemDelegate):
    """零 Widget 开销的自定义播放列表行绘制委托。"""

    def __init__(self, is_dark: bool = True, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._is_dark = is_dark
        self._font_main = QFont("Microsoft YaHei UI", 9)
        self._font_meta = QFont("Segoe UI", 8)

    def set_dark_mode(self, is_dark: bool) -> None:
        self._is_dark = is_dark

    def sizeHint(
        self,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> QSize:
        return QSize(max(120, option.rect.width()), ROW_HEIGHT_PX)

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        entry = index.data(ROLE_FILE_ENTRY)
        if not isinstance(entry, FileEntry):
            return

        is_current = bool(index.data(ROLE_IS_CURRENT))
        is_hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        row_rect: QRect = option.rect

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)

        # 1. 背景与当前播放项左侧蓝条高亮
        if is_current:
            bg = QColor(59, 130, 246, 55) if self._is_dark else QColor(37, 99, 235, 36)
            painter.fillRect(row_rect, bg)
            painter.fillRect(
                QRect(row_rect.left(), row_rect.top() + 3, 3, row_rect.height() - 6),
                QColor("#3b82f6"),
            )
        elif is_hovered:
            bg = QColor("#27272d") if self._is_dark else QColor("#e5e7eb")
            painter.fillRect(row_rect, bg)

        # 2. 序号文本
        num_str = f"{index.row() + 1}."
        painter.setFont(self._font_meta)
        num_color = (
            QColor("#60a5fa")
            if is_current
            else (QColor("#71717a") if self._is_dark else QColor("#6b7280"))
        )
        painter.setPen(num_color)
        num_width = max(32, painter.fontMetrics().horizontalAdvance(num_str) + 6)
        num_rect = QRect(row_rect.left() + 8, row_rect.top(), num_width, row_rect.height())
        painter.drawText(
            num_rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            num_str,
        )

        # 3. 右侧文件大小、星级与 RAW+JPG 成对徽章
        right_cursor = row_rect.right() - 6
        size_str = _short_size_text(entry.size)
        if size_str:
            size_width = painter.fontMetrics().horizontalAdvance(size_str) + 8
            size_rect = QRect(
                right_cursor - size_width,
                row_rect.top(),
                size_width,
                row_rect.height(),
            )
            painter.drawText(
                size_rect,
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                size_str,
            )
            right_cursor -= size_width + 4

        rating_val = int(index.data(ROLE_RATING) or 0)
        if rating_val > 0:
            star_txt = "★" * min(5, rating_val)
            star_w = painter.fontMetrics().horizontalAdvance(star_txt) + 6
            star_rect = QRect(right_cursor - star_w, row_rect.top(), star_w, row_rect.height())
            painter.setPen(QColor("#fbbf24"))
            painter.drawText(
                star_rect,
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                star_txt,
            )
            right_cursor -= star_w + 3

        if entry.is_paired:
            badge_txt = entry.pair_badge_text
            bw = painter.fontMetrics().horizontalAdvance(badge_txt) + 8
            bh = 16
            badge_rect = QRect(
                right_cursor - bw,
                row_rect.top() + (row_rect.height() - bh) // 2,
                bw,
                bh,
            )
            painter.setBrush(QColor(14, 116, 144, 185) if self._is_dark else QColor(2, 132, 199, 38))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(badge_rect, 3, 3)
            painter.setPen(QColor("#bae6fd") if self._is_dark else QColor("#0369a1"))
            painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, badge_txt)
            right_cursor -= bw + 4

        # 4. 中间文件名（超长自动省略）
        painter.setFont(self._font_main)
        if is_current:
            name_color = QColor("#93c5fd") if self._is_dark else QColor("#1d4ed8")
        else:
            name_color = QColor("#e4e4e7") if self._is_dark else QColor("#1f2937")
        painter.setPen(name_color)

        name_left = num_rect.right() + 4
        name_right = right_cursor - 4
        avail_w = max(24, name_right - name_left)
        elided_name = painter.fontMetrics().elidedText(
            entry.name,
            Qt.TextElideMode.ElideMiddle,
            avail_w,
        )
        name_rect = QRect(name_left, row_rect.top(), avail_w, row_rect.height())
        painter.drawText(
            name_rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            elided_name,
        )

        painter.restore()


class _SearchLineEdit(QLineEdit):
    """按 Esc 或回车时自动释放输入焦点回主窗口，避免搜索后抢占方向键。"""

    escape_pressed = Signal()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Escape, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.clearFocus()
            self.escape_pressed.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class PlaylistPanel(QFrame):
    """右侧播放列表面板（阶段三将在此容器旁无缝并入 EXIF 信息标签页）。"""

    row_activated = Signal(int)                     # 用户点击跳转到第 N 张
    sort_changed = Signal(object, bool, bool)       # SortField, ascending, reshuffle
    filter_changed = Signal(object, str)            # set[str] | None, keyword
    min_rating_filter_changed = Signal(int)         # 0=全部, 1~5=仅显示 ≥N 星
    batch_export_rated_requested = Signal(bool)     # False=批量复制到目录, True=批量移动到目录
    clear_ratings_requested = Signal()              # 清除当前列表所有星级
    recent_path_selected = Signal(Path)             # 选择打开某条最近文件/文件夹
    clear_recent_requested = Signal()               # 清空最近打开记录
    close_requested = Signal()                      # 收起右侧面板 (F6)

    def __init__(
        self,
        translator: Translator,
        initial_sort: SortField = SortField.NAME,
        initial_ascending: bool = True,
        is_dark: bool = True,
        show_close_button: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SidePanel")
        self._tr = translator
        self._sort_ascending: bool = initial_ascending
        self._available_exts: dict[str, int] = {}
        self._selected_exts: set[str] | None = None
        self._min_rating: int = 0
        self._recent_paths: list[str] = []

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # 1. 顶部标题栏 + 张数统计 + 最近文件菜单 + 关闭按钮
        header = QFrame(self)
        header.setObjectName("PanelHeader")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(10, 6, 6, 6)
        header_layout.setSpacing(4)

        self._lbl_title = QLabel(self._tr.tr("playlist.header"), header)
        self._lbl_title.setObjectName("PanelTitle")

        self._lbl_count = QLabel("", header)
        self._lbl_count.setObjectName("PanelMetaLabel")

        self._btn_recent = QPushButton("最近 ▾", header)
        self._btn_recent.setObjectName("PanelSmallBtn")
        self._btn_recent.setToolTip(self._tr.tr("bar.recent"))
        self._btn_recent.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_recent.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_recent.clicked.connect(self._popup_recent_menu)

        self._btn_close = QPushButton("✕", header)
        self._btn_close.setObjectName("PanelIconBtn")
        self._btn_close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_close.clicked.connect(self.close_requested.emit)
        self._btn_close.setVisible(show_close_button)

        header_layout.addWidget(self._lbl_title)
        header_layout.addWidget(self._lbl_count)
        header_layout.addStretch(1)
        header_layout.addWidget(self._btn_recent)
        header_layout.addWidget(self._btn_close)

        # 2. 排序与筛选工具区
        toolbar = QFrame(self)
        toolbar.setObjectName("PanelSubBar")
        tb_vbox = QVBoxLayout(toolbar)
        tb_vbox.setContentsMargins(8, 6, 8, 6)
        tb_vbox.setSpacing(5)

        # 第一行：排序字段下拉 + 升降序按钮 + 格式筛选菜单按钮
        sort_row = QHBoxLayout()
        sort_row.setSpacing(4)

        self._cmb_sort = QComboBox(toolbar)
        self._cmb_sort.setObjectName("PanelCombo")
        self._cmb_sort.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._sort_items: list[tuple[SortField, str]] = [
            (SortField.NAME, self._tr.tr("playlist.sort_name")),
            (SortField.MTIME, self._tr.tr("playlist.sort_mtime")),
            (SortField.CTIME, self._tr.tr("playlist.sort_ctime")),
            (SortField.SIZE, self._tr.tr("playlist.sort_size")),
            (SortField.EXT, self._tr.tr("playlist.sort_ext")),
            (SortField.RATING, self._tr.tr("playlist.sort_rating")),
            (SortField.RANDOM, self._tr.tr("playlist.sort_random")),
        ]
        for idx, (field_enum, label) in enumerate(self._sort_items):
            self._cmb_sort.addItem(label, field_enum.value)
            if field_enum == initial_sort:
                self._cmb_sort.setCurrentIndex(idx)
        self._cmb_sort.currentIndexChanged.connect(self._on_sort_combo_changed)

        self._btn_order = QPushButton(toolbar)
        self._btn_order.setObjectName("PanelSmallBtn")
        self._btn_order.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_order.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_order.clicked.connect(self._on_order_button_clicked)
        self._refresh_order_button_ui()

        self._btn_ext_filter = QPushButton(
            f"{self._tr.tr('playlist.ext_all')} ▾",
            toolbar,
        )
        self._btn_ext_filter.setObjectName("PanelSmallBtn")
        self._btn_ext_filter.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_ext_filter.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_ext_filter.clicked.connect(self._popup_ext_filter_menu)

        self._btn_star_filter = QPushButton("★ ▾", toolbar)
        self._btn_star_filter.setObjectName("PanelSmallBtn")
        self._btn_star_filter.setToolTip("按星级筛选过片篮 / 批量导出已标星图片")
        self._btn_star_filter.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_star_filter.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_star_filter.clicked.connect(self._popup_star_filter_menu)

        sort_row.addWidget(self._cmb_sort, 1)
        sort_row.addWidget(self._btn_order)
        sort_row.addWidget(self._btn_ext_filter)
        sort_row.addWidget(self._btn_star_filter)

        # 第二行：文件名关键字实时搜索框
        self._edit_search = _SearchLineEdit(toolbar)
        self._edit_search.setObjectName("PanelSearchEdit")
        self._edit_search.setPlaceholderText(self._tr.tr("playlist.search_placeholder"))
        self._edit_search.setClearButtonEnabled(True)
        self._edit_search.setFocusPolicy(Qt.FocusPolicy.ClickFocus)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(self._emit_filter_state)
        self._edit_search.textChanged.connect(lambda _: self._search_timer.start())

        tb_vbox.addLayout(sort_row)
        tb_vbox.addWidget(self._edit_search)

        # 3. 虚拟化 QListView
        self._list_view = QListView(self)
        self._list_view.setObjectName("PlaylistView")
        self._list_view.setUniformItemSizes(True)
        self._list_view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._list_view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._list_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._list_view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._list_view.setMouseTracking(True)

        self._model = PlaylistListModel(self._list_view)
        self._delegate = PlaylistItemDelegate(is_dark=is_dark, parent=self._list_view)
        self._list_view.setModel(self._model)
        self._list_view.setItemDelegate(self._delegate)
        self._list_view.clicked.connect(self._on_row_clicked)

        root_layout.addWidget(header)
        root_layout.addWidget(toolbar)
        root_layout.addWidget(self._list_view, 1)

    @property
    def model(self) -> PlaylistListModel:
        """返回底层虚拟化列表模型（便于测试验证）。"""
        return self._model

    def set_dark_mode(self, is_dark: bool) -> None:
        self._delegate.set_dark_mode(is_dark)
        self._list_view.viewport().update()

    def set_rating_getter(self, getter: Callable[[FileEntry], int] | None) -> None:
        """注入星级查询函数，用于在虚拟化列表行内 0ms 绘制金色星标。"""
        self._model.set_rating_getter(getter)
        self._list_view.viewport().update()

    def refresh_badges(self) -> None:
        """星级或 RAW+JPG 成对状态变化后即时重绘可见行。"""
        self._list_view.viewport().update()

    def set_recent_paths(self, paths: list[str]) -> None:
        """同步最近打开路径记录。"""
        self._recent_paths = list(paths)

    def sync_playlist_view(
        self,
        entries: list[FileEntry],
        current_index: int,
        raw_total_count: int,
        available_exts: dict[str, int],
    ) -> None:
        """将 `Playlist` 数据变化同步到虚拟化列表与统计标签。"""
        self._available_exts = dict(available_exts)
        # 若切换了新文件夹，清理已不存在于新文件夹中的旧扩展名过滤项
        if self._selected_exts is not None:
            valid_sel = self._selected_exts.intersection(self._available_exts.keys())
            if not valid_sel:
                self._selected_exts = None
            else:
                self._selected_exts = valid_sel
        self._refresh_ext_button_text()

        self._model.set_entries(entries, current_row=current_index)
        shown = len(entries)
        if shown == raw_total_count:
            self._lbl_count.setText(self._tr.tr("playlist.count_all", total=raw_total_count))
        else:
            self._lbl_count.setText(
                self._tr.tr("playlist.count_summary", shown=shown, total=raw_total_count)
            )
        self._scroll_to_row(current_index)

    def update_current_index(self, current_index: int) -> None:
        """切图时仅局部更新当前高亮行并自动滚动到可见范围。"""
        self._model.set_current_row(current_index)
        self._scroll_to_row(current_index)

    def reset_filters_silently(self) -> None:
        """切换全新目录时重置筛选框、格式与星级过滤器（不触发冗余信号）。"""
        self._search_timer.stop()
        self._selected_exts = None
        self._min_rating = 0
        self._edit_search.blockSignals(True)
        self._edit_search.clear()
        self._edit_search.blockSignals(False)
        self._refresh_ext_button_text()
        self._refresh_star_button_text()

    def set_min_rating_display(self, min_rating: int) -> None:
        self._min_rating = max(0, min(5, int(min_rating)))
        self._refresh_star_button_text()

    def _popup_star_filter_menu(self) -> None:
        """弹出星级筛选过片篮与批量导出菜单。"""
        menu = QMenu(self)
        choices = [
            (0, "显示全部图片（不限星级）"),
            (1, "★ 仅看已标星 (1 星及以上)"),
            (2, "★★ 2 星及以上"),
            (3, "★★★ 3 星及以上"),
            (4, "★★★★ 4 星及以上"),
            (5, "★★★★★ 仅看 5 星精选"),
        ]
        for val, label in choices:
            act = QAction(label, menu)
            act.setCheckable(True)
            act.setChecked(self._min_rating == val)
            act.triggered.connect(lambda _c=False, v=val: self._select_min_rating(v))
            menu.addAction(act)

        menu.addSeparator()
        act_exp_copy = QAction("📤 批量复制已标星图片到文件夹...", menu)
        act_exp_copy.triggered.connect(lambda: self.batch_export_rated_requested.emit(False))
        menu.addAction(act_exp_copy)

        act_exp_move = QAction("📦 批量移动已标星图片到文件夹...", menu)
        act_exp_move.triggered.connect(lambda: self.batch_export_rated_requested.emit(True))
        menu.addAction(act_exp_move)

        menu.addSeparator()
        act_clear = QAction("🧹 清除当前列表全部星级", menu)
        act_clear.triggered.connect(self.clear_ratings_requested.emit)
        menu.addAction(act_clear)

        pos = self._btn_star_filter.mapToGlobal(self._btn_star_filter.rect().bottomLeft())
        menu.exec(pos)

    def _select_min_rating(self, min_rating: int) -> None:
        self._min_rating = max(0, min(5, int(min_rating)))
        self._refresh_star_button_text()
        self.min_rating_filter_changed.emit(self._min_rating)

    def _refresh_star_button_text(self) -> None:
        if self._min_rating <= 0:
            self._btn_star_filter.setText("★ ▾")
        else:
            self._btn_star_filter.setText(f"★{self._min_rating}+ ▾")

    def popup_recent_menu_at(self, anchor_widget: QWidget) -> None:
        """在指定按钮下方弹出最近打开的文件/文件夹菜单（供控制栏和本面板共用）。"""
        menu = QMenu(self)
        if not self._recent_paths:
            empty_act = QAction(self._tr.tr("recent.empty"), menu)
            empty_act.setEnabled(False)
            menu.addAction(empty_act)
        else:
            for idx, raw_p in enumerate(self._recent_paths, start=1):
                p = Path(raw_p)
                prefix = "📁" if p.is_dir() else "🖼"
                display_name = p.name or str(p)
                label = f"{idx}. {prefix} {display_name}  ({p.parent})"
                act = QAction(label, menu)
                act.setToolTip(raw_p)
                act.triggered.connect(
                    lambda _checked=False, target=p: self.recent_path_selected.emit(target)
                )
                menu.addAction(act)

            menu.addSeparator()
            clear_act = QAction(f"🗑 {self._tr.tr('recent.clear')}", menu)
            clear_act.triggered.connect(self.clear_recent_requested.emit)
            menu.addAction(clear_act)

        pos = anchor_widget.mapToGlobal(anchor_widget.rect().bottomLeft())
        menu.exec(pos)

    def _popup_recent_menu(self) -> None:
        self.popup_recent_menu_at(self._btn_recent)

    def _popup_ext_filter_menu(self) -> None:
        """弹出动态统计的扩展名多选过滤菜单。"""
        menu = QMenu(self)
        total_cnt = sum(self._available_exts.values())

        act_all = QAction(f"{self._tr.tr('playlist.ext_all')} ({total_cnt})", menu)
        act_all.setCheckable(True)
        act_all.setChecked(self._selected_exts is None)
        act_all.triggered.connect(self._clear_ext_filter)
        menu.addAction(act_all)

        if self._available_exts:
            menu.addSeparator()
            for ext, cnt in self._available_exts.items():
                act = QAction(f"{ext}  ({cnt})", menu)
                act.setCheckable(True)
                is_checked = (
                    self._selected_exts is not None and ext in self._selected_exts
                )
                act.setChecked(is_checked)
                act.triggered.connect(
                    lambda checked, e=ext: self._toggle_single_ext(e, checked)
                )
                menu.addAction(act)

        pos = self._btn_ext_filter.mapToGlobal(self._btn_ext_filter.rect().bottomLeft())
        menu.exec(pos)

    def _clear_ext_filter(self) -> None:
        self._selected_exts = None
        self._refresh_ext_button_text()
        self._emit_filter_state()

    def _toggle_single_ext(self, ext: str, checked: bool) -> None:
        if self._selected_exts is None:
            self._selected_exts = {ext} if checked else None
        else:
            if checked:
                self._selected_exts.add(ext)
            else:
                self._selected_exts.discard(ext)
            if not self._selected_exts or len(self._selected_exts) == len(self._available_exts):
                self._selected_exts = None
        self._refresh_ext_button_text()
        self._emit_filter_state()

    def _refresh_ext_button_text(self) -> None:
        if not self._selected_exts:
            self._btn_ext_filter.setText(f"{self._tr.tr('playlist.ext_all')} ▾")
        elif len(self._selected_exts) == 1:
            only = next(iter(self._selected_exts))
            self._btn_ext_filter.setText(f"{only} ▾")
        else:
            self._btn_ext_filter.setText(f"{len(self._selected_exts)} 种格式 ▾")

    def _emit_filter_state(self) -> None:
        ext_arg = set(self._selected_exts) if self._selected_exts else None
        self.filter_changed.emit(ext_arg, self._edit_search.text())

    def _current_sort_field(self) -> SortField:
        raw = self._cmb_sort.currentData()
        try:
            return SortField(raw)
        except ValueError:
            return SortField.NAME

    def _on_sort_combo_changed(self, _index: int) -> None:
        field = self._current_sort_field()
        self._refresh_order_button_ui()
        self.sort_changed.emit(field, self._sort_ascending, field == SortField.RANDOM)

    def _on_order_button_clicked(self) -> None:
        field = self._current_sort_field()
        if field == SortField.RANDOM:
            # 随机模式下点击按钮重新洗牌
            self.sort_changed.emit(field, self._sort_ascending, True)
            return
        self._sort_ascending = not self._sort_ascending
        self._refresh_order_button_ui()
        self.sort_changed.emit(field, self._sort_ascending, False)

    def _refresh_order_button_ui(self) -> None:
        field = self._current_sort_field()
        if field == SortField.RANDOM:
            self._btn_order.setText("🎲")
            self._btn_order.setToolTip(self._tr.tr("playlist.sort_random"))
        elif self._sort_ascending:
            self._btn_order.setText("↑")
            self._btn_order.setToolTip(self._tr.tr("playlist.sort_asc"))
        else:
            self._btn_order.setText("↓")
            self._btn_order.setToolTip(self._tr.tr("playlist.sort_desc"))

    def _on_row_clicked(self, index: QModelIndex) -> None:
        if index.isValid():
            self.row_activated.emit(index.row())

    def _scroll_to_row(self, row: int) -> None:
        if 0 <= row < self._model.rowCount():
            idx = self._model.index(row, 0)
            self._list_view.scrollTo(idx, QAbstractItemView.ScrollHint.EnsureVisible)
