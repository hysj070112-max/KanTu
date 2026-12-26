"""右侧图像属性、RGB/亮度直方图与 EXIF 信息面板，以及“播放列表 / 图片信息”双标签侧栏容器。

阶段五增强：
- 顶部集成可点击切换显示模式的 `HistogramWidget`（RGB+亮度 / RGB 分量 / 仅亮度），
  带 25%·50%·75% 曝光网格参考线与抗锯齿半透明曲线渲染。
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRect, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from kantu.app.i18n import Translator
from kantu.core.exif import ImageMetadata
from kantu.core.histogram import HistogramData
from kantu.ui.playlist_panel import PlaylistPanel


def _format_detailed_bytes(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    kb = num_bytes / 1024.0
    if kb < 1024.0:
        return f"{kb:.1f} KB ({num_bytes:,} 字节)"
    mb = kb / 1024.0
    if mb < 1024.0:
        return f"{mb:.2f} MB ({num_bytes:,} 字节)"
    gb = mb / 1024.0
    return f"{gb:.2f} GB ({num_bytes:,} 字节)"


class HistogramWidget(QFrame):
    """256 阶 RGB / 亮度直方图可视化组件（点击可在“RGB+亮度 / 仅RGB / 仅亮度”间循环切换）。"""

    _MODES: tuple[str, ...] = ("RGB + 亮度", "仅 RGB", "仅亮度")

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("HistogramWidget")
        self.setFixedHeight(106)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("点击切换直方图通道显示：RGB+亮度 / 仅RGB / 仅亮度")
        self._data: HistogramData | None = None
        self._mode_idx: int = 0
        self._badge_font = QFont("Microsoft YaHei UI", 8)

    @property
    def histogram_data(self) -> HistogramData | None:
        return self._data

    def set_histogram_data(self, data: HistogramData | None) -> None:
        self._data = data
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._mode_idx = (self._mode_idx + 1) % len(self._MODES)
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        outer = self.rect().adjusted(8, 6, -8, -6)
        painter.setBrush(QColor("#131318"))
        painter.setPen(QPen(QColor("#2d2d37"), 1))
        painter.drawRoundedRect(outer, 5, 5)

        plot = outer.adjusted(4, 16, -4, -4)
        if plot.width() <= 10 or plot.height() <= 10:
            painter.end()
            return

        # 曝光四等分垂直参考网格线（阴影 / 中间调 / 高光）
        grid_pen = QPen(QColor(63, 63, 74, 110), 1, Qt.PenStyle.DotLine)
        painter.setPen(grid_pen)
        for quarter in (0.25, 0.50, 0.75):
            gx = plot.left() + round(plot.width() * quarter)
            painter.drawLine(gx, plot.top(), gx, plot.bottom())

        # 顶部通道模式角标
        painter.setFont(self._badge_font)
        painter.setPen(QColor("#9ca3af"))
        painter.drawText(
            QRect(outer.left() + 6, outer.top() + 2, outer.width() - 12, 14),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            f"📊 直方图 ({self._MODES[self._mode_idx]})",
        )

        if self._data is None:
            painter.setPen(QColor("#52525b"))
            painter.drawText(plot, Qt.AlignmentFlag.AlignCenter, "无图像数据")
            painter.end()
            return

        peak = float(max(1, self._data.reference_peak))
        mode = self._MODES[self._mode_idx]

        channels: list[tuple[tuple[int, ...], QColor, QColor]] = []
        if mode in ("RGB + 亮度", "仅亮度"):
            channels.append(
                (self._data.luma_bins, QColor(228, 228, 231, 55), QColor(228, 228, 231, 175))
            )
        if mode in ("RGB + 亮度", "仅 RGB"):
            channels.extend(
                [
                    (self._data.r_bins, QColor(239, 68, 68, 65), QColor(248, 113, 113, 210)),
                    (self._data.g_bins, QColor(34, 197, 94, 65), QColor(74, 222, 128, 210)),
                    (self._data.b_bins, QColor(59, 130, 246, 75), QColor(96, 165, 250, 220)),
                ]
            )

        pw = float(plot.width())
        ph = float(plot.height())
        left = float(plot.left())
        bottom = float(plot.bottom())

        for bins, fill_color, stroke_color in channels:
            fill_path = QPainterPath()
            stroke_path = QPainterPath()
            fill_path.moveTo(left, bottom)

            for i in range(256):
                x = left + (i / 255.0) * pw
                norm_h = min(1.0, bins[i] / peak)
                y = bottom - norm_h * ph
                pt = QPointF(x, y)
                fill_path.lineTo(pt)
                if i == 0:
                    stroke_path.moveTo(pt)
                else:
                    stroke_path.lineTo(pt)

            fill_path.lineTo(left + pw, bottom)
            fill_path.closeSubpath()

            painter.fillPath(fill_path, fill_color)
            painter.setPen(QPen(stroke_color, 1.15))
            painter.drawPath(stroke_path)

        painter.end()


class InfoPanel(QFrame):
    """右侧图像直方图、基础属性与 EXIF 拍摄参数展示面板。"""

    value_copied = Signal(str, str)  # (字段名, 已复制文本)

    def __init__(
        self,
        translator: Translator,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("InfoPanel")
        self._tr = translator
        self._current_meta: ImageMetadata | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._histogram_widget = HistogramWidget(self)

        tip_bar = QFrame(self)
        tip_bar.setObjectName("PanelSubBar")
        tip_layout = QHBoxLayout(tip_bar)
        tip_layout.setContentsMargins(10, 4, 10, 4)
        self._lbl_tip = QLabel(self._tr.tr("info.copy_tip"), tip_bar)
        self._lbl_tip.setObjectName("PanelMetaLabel")
        tip_layout.addWidget(self._lbl_tip)
        tip_layout.addStretch(1)

        self._tree = QTreeWidget(self)
        self._tree.setObjectName("InfoTreeWidget")
        self._tree.setColumnCount(2)
        self._tree.setHeaderHidden(True)
        self._tree.setRootIsDecorated(True)
        self._tree.setIndentation(12)
        self._tree.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._tree.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._tree.setWordWrap(False)

        header = self._tree.header()
        header.setStretchLastSection(True)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)

        self._tree.itemDoubleClicked.connect(self._on_item_double_clicked)

        layout.addWidget(self._histogram_widget)
        layout.addWidget(tip_bar)
        layout.addWidget(self._tree, 1)

        self.clear_metadata()

    @property
    def current_metadata(self) -> ImageMetadata | None:
        return self._current_meta

    @property
    def histogram_widget(self) -> HistogramWidget:
        return self._histogram_widget

    def clear_metadata(self) -> None:
        self._current_meta = None
        self._histogram_widget.set_histogram_data(None)
        self._tree.clear()
        empty = QTreeWidgetItem([self._tr.tr("info.empty"), ""])
        empty.setFlags(Qt.ItemFlag.ItemIsEnabled)
        self._tree.addTopLevelItem(empty)

    def update_histogram(self, data: HistogramData | None) -> None:
        """更新顶部 RGB/亮度直方图曲线。"""
        self._histogram_widget.set_histogram_data(data)

    def display_metadata(self, meta: ImageMetadata) -> None:
        """填充结构化基础信息与 EXIF 详情树。"""
        self._current_meta = meta
        self._tree.clear()

        section_font = QFont("Microsoft YaHei UI", 9)
        section_font.setBold(True)

        sec_basic = QTreeWidgetItem([f"📄 {self._tr.tr('info.section_basic')}", ""])
        sec_basic.setFont(0, section_font)
        sec_basic.setFirstColumnSpanned(True)
        self._tree.addTopLevelItem(sec_basic)

        if meta.width > 0 and meta.height > 0:
            mp = (meta.width * meta.height) / 1_000_000.0
            mp_text = f" ({mp:.2f} MP)" if mp >= 0.1 else ""
            dim_str = f"{meta.width} × {meta.height}{mp_text}"
        else:
            dim_str = "-"

        basic_rows: list[tuple[str, str]] = [
            ("文件名", meta.file_name),
            ("路径", meta.full_path),
            ("尺寸", dim_str),
        ]
        if meta.multi_info:
            basic_rows.append(("帧 / 页数", meta.multi_info))
        basic_rows.extend(
            [
                ("文件大小", _format_detailed_bytes(meta.file_size)),
                ("格式", meta.format_name),
            ]
        )
        if meta.decode_source:
            basic_rows.append((self._tr.tr("info.decode_source"), meta.decode_source))
        basic_rows.append(("色彩模式", meta.color_mode))
        if meta.icc_profile:
            basic_rows.append((self._tr.tr("info.icc_profile"), meta.icc_profile))
        if meta.rating > 0:
            stars_vis = ("★" * meta.rating) + ("☆" * (5 - meta.rating))
            basic_rows.append((self._tr.tr("info.rating"), f"{stars_vis} ({meta.rating} 星)"))
        basic_rows.append(("修改时间", meta.modified_time or "-"))

        for key_label, val_text in basic_rows:
            row_item = QTreeWidgetItem([key_label, val_text])
            row_item.setToolTip(1, val_text)
            sec_basic.addChild(row_item)

        sec_exif = QTreeWidgetItem([f"📷 {self._tr.tr('info.section_exif')}", ""])
        sec_exif.setFont(0, section_font)
        sec_exif.setFirstColumnSpanned(True)
        self._tree.addTopLevelItem(sec_exif)

        if not meta.has_exif:
            no_item = QTreeWidgetItem([self._tr.tr("info.no_exif"), ""])
            no_item.setFirstColumnSpanned(True)
            sec_exif.addChild(no_item)
        else:
            exif_rows: list[tuple[str, str]] = [
                ("相机", meta.camera),
                ("镜头", meta.lens),
                ("光圈", meta.aperture),
                ("快门", meta.shutter),
                ("ISO", meta.iso),
                ("焦距", meta.focal_length),
                ("拍摄时间", meta.date_taken),
                ("GPS 坐标", meta.gps),
            ]
            for key_label, val_text in exif_rows:
                if not val_text:
                    continue
                row_item = QTreeWidgetItem([key_label, val_text])
                row_item.setToolTip(1, val_text)
                sec_exif.addChild(row_item)

        self._tree.expandAll()

    def _on_item_double_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        key_text = item.text(0).strip()
        val_text = item.text(1).strip()
        if not val_text:
            return
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(val_text)
            self.value_copied.emit(key_text, val_text)


class RightSidePanel(QFrame):
    """右侧可收起复合面板：顶部标签栏可在“播放列表”与“图片信息(EXIF+直方图)”间一键切换。"""

    tab_changed = Signal(int)      # 0 = 播放列表, 1 = 图片信息
    close_requested = Signal()     # 收起整个右侧栏 (F6)

    def __init__(
        self,
        translator: Translator,
        playlist_panel: PlaylistPanel,
        info_panel: InfoPanel,
        initial_tab: int = 0,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SidePanel")
        self._tr = translator
        self._playlist_panel = playlist_panel
        self._info_panel = info_panel

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        tab_bar = QFrame(self)
        tab_bar.setObjectName("PanelHeader")
        tab_layout = QHBoxLayout(tab_bar)
        tab_layout.setContentsMargins(8, 5, 6, 5)
        tab_layout.setSpacing(4)

        self._btn_tab_list = QPushButton(
            f"☰ {self._tr.tr('playlist.tab_list')}",
            tab_bar,
        )
        self._btn_tab_list.setObjectName("PanelTabBtn")
        self._btn_tab_list.setCheckable(True)
        self._btn_tab_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_tab_list.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_tab_list.clicked.connect(lambda: self.set_current_tab(0))

        self._btn_tab_info = QPushButton(
            f"ⓘ {self._tr.tr('playlist.tab_info')}",
            tab_bar,
        )
        self._btn_tab_info.setObjectName("PanelTabBtn")
        self._btn_tab_info.setCheckable(True)
        self._btn_tab_info.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_tab_info.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_tab_info.clicked.connect(lambda: self.set_current_tab(1))

        self._btn_close = QPushButton("✕", tab_bar)
        self._btn_close.setObjectName("PanelIconBtn")
        self._btn_close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_close.clicked.connect(self.close_requested.emit)

        tab_layout.addWidget(self._btn_tab_list)
        tab_layout.addWidget(self._btn_tab_info)
        tab_layout.addStretch(1)
        tab_layout.addWidget(self._btn_close)

        self._stack = QStackedWidget(self)
        self._stack.addWidget(self._playlist_panel)
        self._stack.addWidget(self._info_panel)

        root_layout.addWidget(tab_bar)
        root_layout.addWidget(self._stack, 1)

        self.set_current_tab(initial_tab if initial_tab in (0, 1) else 0)

    @property
    def current_tab(self) -> int:
        return self._stack.currentIndex()

    def set_current_tab(self, index: int) -> None:
        safe_idx = 1 if index == 1 else 0
        self._stack.setCurrentIndex(safe_idx)
        self._btn_tab_list.setChecked(safe_idx == 0)
        self._btn_tab_info.setChecked(safe_idx == 1)
        self.tab_changed.emit(safe_idx)
