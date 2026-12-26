"""底部虚拟化缩略图条组件。

核心特性：
1. 采用横向单行 `QListView` + `QAbstractListModel` + `QStyledItemDelegate`（`UniformItemSizes=True`），
   万张图片列表不创建任何逐图 `QWidget`。
2. 滚动或缩放窗口时动态计算视口可见索引区间 `[first - 6 .. last + 8]`，驱动 `AsyncThumbnailProvider`
   仅解码当前屏幕可见及紧邻项；后台完成后通过 O(1) 路径哈希表精准局部刷新对应单个格子。
3. 切图时当前图片蓝色高亮边框标记，并通过 `PositionAtCenter` 自动平滑居中。
4. 鼠标在缩略图条上方滚动普通垂直滚轮时，自动映射为横向平滑滚动。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final

from PySide6.QtCore import (
    QAbstractListModel,
    QModelIndex,
    QPersistentModelIndex,
    QPoint,
    QRect,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QImage,
    QPainter,
    QPen,
    QPixmap,
    QResizeEvent,
    QShowEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QListView,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QWidget,
)

from kantu.core.playlist import FileEntry, normalize_path_key
from kantu.core.thumbnail import AsyncThumbnailProvider

ROLE_THUMB_ENTRY: Final[int] = int(Qt.ItemDataRole.UserRole) + 1
ROLE_THUMB_CURRENT: Final[int] = int(Qt.ItemDataRole.UserRole) + 2


def _make_mini_checker_brush(cell: int = 5) -> QBrush:
    tile = QPixmap(cell * 2, cell * 2)
    c1 = QColor("#1f1f24")
    c2 = QColor("#2c2c33")
    tile.fill(c1)
    p = QPainter(tile)
    p.fillRect(0, 0, cell, cell, c2)
    p.fillRect(cell, cell, cell, cell, c2)
    p.end()
    return QBrush(tile)


class ThumbnailStripModel(QAbstractListModel):
    """支持 O(1) 路径反查局部刷新的虚拟化缩略图列表模型。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._entries: list[FileEntry] = []
        self._path_to_row: dict[str, int] = {}
        self._current_row: int = -1

    @property
    def entries(self) -> list[FileEntry]:
        return self._entries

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
            return f"{row + 1}. {entry.name}"
        if role == ROLE_THUMB_ENTRY:
            return entry
        if role == ROLE_THUMB_CURRENT:
            return row == self._current_row
        return None

    def set_entries(self, entries: list[FileEntry], current_row: int = -1) -> None:
        self.beginResetModel()
        self._entries = list(entries)
        self._path_to_row = {
            normalize_path_key(e.path): idx for idx, e in enumerate(self._entries)
        }
        self._current_row = current_row if 0 <= current_row < len(self._entries) else -1
        self.endResetModel()

    def set_current_row(self, new_row: int) -> None:
        if new_row == self._current_row:
            return
        old_row = self._current_row
        self._current_row = new_row if 0 <= new_row < len(self._entries) else -1

        if 0 <= old_row < len(self._entries):
            idx_old = self.index(old_row, 0)
            self.dataChanged.emit(idx_old, idx_old, [ROLE_THUMB_CURRENT])
        if 0 <= self._current_row < len(self._entries):
            idx_new = self.index(self._current_row, 0)
            self.dataChanged.emit(idx_new, idx_new, [ROLE_THUMB_CURRENT])

    def notify_thumbnail_loaded(self, path_key: str) -> None:
        """当后台某张缩略图就绪时，O(1) 定位对应格子触发单格重绘。"""
        row = self._path_to_row.get(path_key, -1)
        if 0 <= row < len(self._entries):
            idx = self.index(row, 0)
            self.dataChanged.emit(idx, idx, [Qt.ItemDataRole.DecorationRole])


class ThumbnailItemDelegate(QStyledItemDelegate):
    """底部缩略图单元格自绘委托（零 QWidget 开销）。"""

    def __init__(
        self,
        provider: AsyncThumbnailProvider,
        cell_size: QSize,
        is_dark: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._provider = provider
        self._cell_size = cell_size
        self._is_dark = is_dark
        self._checker_brush = _make_mini_checker_brush(5)
        self._caption_font = QFont("Microsoft YaHei UI", 8)
        self._badge_font = QFont("Segoe UI", 7)
        self._badge_font.setBold(True)
        self._rating_getter: Callable[[FileEntry], int] | None = None

    def set_rating_getter(self, getter: Callable[[FileEntry], int] | None) -> None:
        self._rating_getter = getter

    def set_cell_size(self, size: QSize) -> None:
        self._cell_size = size

    def set_dark_mode(self, is_dark: bool) -> None:
        self._is_dark = is_dark

    def sizeHint(
        self,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> QSize:
        return self._cell_size

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        entry = index.data(ROLE_THUMB_ENTRY)
        if not isinstance(entry, FileEntry):
            return

        is_current = bool(index.data(ROLE_THUMB_CURRENT))
        is_hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        card_rect: QRect = option.rect.adjusted(3, 4, -3, -4)
        if card_rect.width() <= 10 or card_rect.height() <= 10:
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        # 1. 卡片底色
        if is_current:
            bg_color = QColor("#25334a") if self._is_dark else QColor("#dbeafe")
        elif is_hovered:
            bg_color = QColor("#27272e") if self._is_dark else QColor("#e5e7eb")
        else:
            bg_color = QColor("#1e1e23") if self._is_dark else QColor("#f3f4f6")

        painter.setBrush(bg_color)
        if is_current:
            painter.setPen(QPen(QColor("#3b82f6"), 2.0))
        elif is_hovered:
            border_c = QColor("#52525b") if self._is_dark else QColor("#9ca3af")
            painter.setPen(QPen(border_c, 1.0))
        else:
            border_c = QColor("#2c2c34") if self._is_dark else QColor("#d1d5db")
            painter.setPen(QPen(border_c, 1.0))
        painter.drawRoundedRect(card_rect, 6, 6)

        # 2. 缩略图绘制区与底部文件名区划分
        caption_h = 18
        img_area = card_rect.adjusted(5, 5, -5, -(caption_h + 3))

        qimg: QImage | None = self._provider.get_cached_memory(entry)
        if qimg is not None and not qimg.isNull() and img_area.width() > 4 and img_area.height() > 4:
            iw, ih = qimg.width(), qimg.height()
            scale = min(img_area.width() / float(iw), img_area.height() / float(ih))
            dw = max(1, round(iw * scale))
            dh = max(1, round(ih * scale))
            dx = img_area.left() + (img_area.width() - dw) // 2
            dy = img_area.top() + (img_area.height() - dh) // 2
            target_rect = QRect(dx, dy, dw, dh)

            if qimg.hasAlphaChannel():
                painter.fillRect(target_rect, self._checker_brush)
            painter.drawImage(target_rect, qimg)
        else:
            # 尚未解码完成时的极简占位骨架框与序号
            skel_color = QColor("#26262d") if self._is_dark else QColor("#e5e7eb")
            painter.fillRect(img_area, skel_color)
            painter.setFont(self._caption_font)
            painter.setPen(QColor("#52525b") if self._is_dark else QColor("#9ca3af"))
            painter.drawText(
                img_area,
                Qt.AlignmentFlag.AlignCenter,
                f"#{index.row() + 1}",
            )

        # 2.5 右上角 RAW+JPG 成对角标与左上角金色星标角标
        if entry.is_paired and img_area.width() > 36:
            badge_txt = entry.pair_badge_text
            painter.setFont(self._badge_font)
            bw = painter.fontMetrics().horizontalAdvance(badge_txt) + 8
            bh = 15
            b_rect = QRect(img_area.right() - bw - 1, img_area.top() + 1, bw, bh)
            painter.setBrush(QColor(14, 116, 144, 218))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(b_rect, 3, 3)
            painter.setPen(QColor("#e0f2fe"))
            painter.drawText(b_rect, Qt.AlignmentFlag.AlignCenter, badge_txt)

        rating_val = self._rating_getter(entry) if self._rating_getter is not None else 0
        if rating_val > 0 and img_area.width() > 30:
            star_txt = "★" * min(5, rating_val)
            painter.setFont(self._badge_font)
            sw = painter.fontMetrics().horizontalAdvance(star_txt) + 8
            sh = 15
            s_rect = QRect(img_area.left() + 1, img_area.top() + 1, sw, sh)
            painter.setBrush(QColor(24, 20, 12, 215))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(s_rect, 3, 3)
            painter.setPen(QColor("#fbbf24"))
            painter.drawText(s_rect, Qt.AlignmentFlag.AlignCenter, star_txt)

        # 3. 底部文件名标签
        caption_rect = QRect(
            card_rect.left() + 5,
            card_rect.bottom() - caption_h,
            max(10, card_rect.width() - 10),
            caption_h - 2,
        )
        painter.setFont(self._caption_font)
        if is_current:
            txt_color = QColor("#93c5fd") if self._is_dark else QColor("#1d4ed8")
        else:
            txt_color = QColor("#a1a1aa") if self._is_dark else QColor("#4b5563")
        painter.setPen(txt_color)
        elided = painter.fontMetrics().elidedText(
            entry.name,
            Qt.TextElideMode.ElideMiddle,
            caption_rect.width(),
        )
        painter.drawText(
            caption_rect,
            Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextSingleLine,
            elided,
        )

        painter.restore()


class _HorizontalThumbListView(QListView):
    """将垂直鼠标滚轮自动转换为横向平滑滚动的缩略图列表视图。"""

    viewport_scrolled = Signal()

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta().y() or event.angleDelta().x()
        if delta != 0:
            hbar = self.horizontalScrollBar()
            # 每一格滚轮平滑横向滑动约 1.5 张缩略图宽度
            hbar.setValue(hbar.value() - round(delta * 1.1))
            self.viewport_scrolled.emit()
            event.accept()
            return
        super().wheelEvent(event)


class ThumbnailStrip(QFrame):
    """底部可收起缩略图条面板。"""

    item_activated = Signal(int)  # 点击第 row 张缩略图

    def __init__(
        self,
        provider: AsyncThumbnailProvider,
        is_dark: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("ThumbnailStrip")
        self.setMinimumHeight(88)
        self._provider = provider
        self._current_row: int = -1

        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 0, 4, 0)
        layout.setSpacing(0)

        self._list_view = _HorizontalThumbListView(self)
        self._list_view.setObjectName("ThumbnailListView")
        self._list_view.setFlow(QListView.Flow.LeftToRight)
        self._list_view.setWrapping(False)
        self._list_view.setUniformItemSizes(True)
        self._list_view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._list_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._list_view.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._list_view.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._list_view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._list_view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._list_view.setMouseTracking(True)

        self._model = ThumbnailStripModel(self._list_view)
        self._cell_size = QSize(116, 106)
        self._delegate = ThumbnailItemDelegate(
            provider=self._provider,
            cell_size=self._cell_size,
            is_dark=is_dark,
            parent=self._list_view,
        )
        self._list_view.setModel(self._model)
        self._list_view.setItemDelegate(self._delegate)
        layout.addWidget(self._list_view)

        # 视口滚动防抖合并（16ms 约 60fps 节流计算可见项）
        self._visible_fetch_timer = QTimer(self)
        self._visible_fetch_timer.setSingleShot(True)
        self._visible_fetch_timer.setInterval(16)
        self._visible_fetch_timer.timeout.connect(self._fetch_visible_thumbnails)

        self._list_view.clicked.connect(self._on_item_clicked)
        self._list_view.horizontalScrollBar().valueChanged.connect(
            lambda _: self._schedule_visible_fetch()
        )
        self._list_view.viewport_scrolled.connect(self._schedule_visible_fetch)
        self._provider.thumbnail_ready.connect(self._on_thumbnail_ready)

    @property
    def model(self) -> ThumbnailStripModel:
        return self._model

    @property
    def list_view(self) -> QListView:
        return self._list_view

    def set_dark_mode(self, is_dark: bool) -> None:
        self._delegate.set_dark_mode(is_dark)
        self._list_view.viewport().update()

    def set_rating_getter(self, getter: Callable[[FileEntry], int] | None) -> None:
        """注入星级查询函数，用于在缩略图左上角叠加显示金色星标。"""
        self._delegate.set_rating_getter(getter)
        self._list_view.viewport().update()

    def refresh_badges(self) -> None:
        """星级或 RAW+JPG 成对状态变化后即时重绘缩略图卡片角标。"""
        self._list_view.viewport().update()

    def set_entries(self, entries: list[FileEntry], current_index: int = -1) -> None:
        """更新缩略图列表并自动居中高亮当前项。"""
        self._current_row = current_index
        self._model.set_entries(entries, current_row=current_index)
        self._center_on_row(current_index)
        self._schedule_visible_fetch()

    def update_current_index(self, current_index: int) -> None:
        """切图时更新蓝色高亮框并将当前缩略图平滑居中。"""
        self._current_row = current_index
        self._model.set_current_row(current_index)
        self._center_on_row(current_index)
        self._schedule_visible_fetch()

    def refresh_thumbnails(self) -> None:
        """当缩略图尺寸或 RAW 缩略图解码模式变更时，触发可见区域缩略图重新拉取与重绘。"""
        self._list_view.viewport().update()
        self._schedule_visible_fetch()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        # 根据缩略图条高度自适应调整单元格高度，使拖动分割条调整高度时缩略图随之缩放
        avail_h = max(78, self._list_view.viewport().height() - 2)
        avail_w = max(88, round(avail_h * 1.12))
        new_size = QSize(avail_w, avail_h)
        if new_size != self._cell_size:
            self._cell_size = new_size
            self._delegate.set_cell_size(new_size)
            self._list_view.doItemsLayout()
            self._center_on_row(self._current_row)
        self._schedule_visible_fetch()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, lambda: self._center_on_row(self._current_row))
        self._schedule_visible_fetch()

    def _center_on_row(self, row: int) -> None:
        if 0 <= row < self._model.rowCount():
            idx = self._model.index(row, 0)
            self._list_view.scrollTo(
                idx,
                QAbstractItemView.ScrollHint.PositionAtCenter,
            )

    def _schedule_visible_fetch(self) -> None:
        if not self.isVisible():
            return
        if not self._visible_fetch_timer.isActive():
            self._visible_fetch_timer.start()

    def _fetch_visible_thumbnails(self) -> None:
        """精确提取视口当前可见范围（外扩前后预取缓冲）的条目交由后台线程池加载。"""
        total = self._model.rowCount()
        if total <= 0 or not self.isVisible():
            return

        vp = self._list_view.viewport()
        vp_w = max(1, vp.width())
        vp_h = max(1, vp.height())
        cell_w = max(1, self._cell_size.width())

        left_idx = self._list_view.indexAt(QPoint(4, vp_h // 2))
        right_idx = self._list_view.indexAt(QPoint(max(4, vp_w - 6), vp_h // 2))

        if left_idx.isValid():
            first_row = left_idx.row()
        else:
            first_row = max(0, self._list_view.horizontalScrollBar().value() // cell_w)

        if right_idx.isValid():
            last_row = right_idx.row()
        else:
            visible_cols = (vp_w // cell_w) + 2
            last_row = min(total - 1, first_row + visible_cols)

        start = max(0, first_row - 6)
        end = min(total - 1, last_row + 8)

        entries = self._model.entries
        prioritized: list[FileEntry] = []
        seen_rows: set[int] = set()

        # 1. 最优先：当前高亮主图
        if 0 <= self._current_row < total:
            prioritized.append(entries[self._current_row])
            seen_rows.add(self._current_row)

        # 2. 次优先：视口内直接可见项
        for r in range(max(0, first_row), min(total, last_row + 1)):
            if r not in seen_rows:
                prioritized.append(entries[r])
                seen_rows.add(r)

        # 3. 再次：左右滚动预热缓冲项
        for r in range(start, end + 1):
            if r not in seen_rows:
                prioritized.append(entries[r])
                seen_rows.add(r)

        self._provider.request_visible_entries(prioritized)

    def _on_thumbnail_ready(self, path_key: str, _image: QImage) -> None:
        self._model.notify_thumbnail_loaded(path_key)

    def _on_item_clicked(self, index: QModelIndex) -> None:
        if index.isValid():
            self.item_activated.emit(index.row())
