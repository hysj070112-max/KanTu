"""左侧懒加载文件目录树面板。

功能与性能特性：
1. 三段式清晰分区：⭐ 收藏夹（书签文件夹）、📌 常用位置（桌面/图片/下载/主目录）、💻 本地磁盘。
2. 只显示文件夹，采用“占位子节点 + 展开时后台 `os.scandir` 异步枚举”机制实现真正的懒加载，
   启动瞬间绝不递归扫描磁盘，点击展开目录时亦不阻塞 UI 主线程。
3. 支持一键收藏/取消收藏当前文件夹、右键菜单收藏管理、一键在树中展开定位当前目录，以及“包含子文件夹”递归开关。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Final

from PySide6.QtCore import (
    QDir,
    QModelIndex,
    QObject,
    QPoint,
    QRunnable,
    QStandardPaths,
    Qt,
    QThreadPool,
    Signal,
)
from PySide6.QtGui import QAction, QFont, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QStyle,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from kantu.app.i18n import Translator
from kantu.core.playlist import natural_sort_key, normalize_path_key

ROLE_FOLDER_PATH: Final[int] = int(Qt.ItemDataRole.UserRole) + 1
ROLE_LOAD_STATE: Final[int] = int(Qt.ItemDataRole.UserRole) + 2   # "unloaded" | "loading" | "loaded" | "header"
ROLE_NODE_TOKEN: Final[int] = int(Qt.ItemDataRole.UserRole) + 3
ROLE_IS_BOOKMARK: Final[int] = int(Qt.ItemDataRole.UserRole) + 4
ROLE_IS_DUMMY: Final[int] = int(Qt.ItemDataRole.UserRole) + 5


def list_direct_subfolders(folder: Path) -> list[Path]:
    """枚举 `folder` 下的直接子文件夹（过滤隐藏/系统 `$` 目录并按自然顺序排列）。"""
    subdirs: list[Path] = []
    try:
        with os.scandir(folder) as it:
            for entry in it:
                try:
                    name = entry.name
                    if name.startswith(".") or name.startswith("$"):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        subdirs.append(Path(entry.path))
                except OSError:
                    continue
    except OSError:
        return []

    subdirs.sort(key=lambda p: natural_sort_key(p.name))
    return subdirs


class _SubdirScanSignals(QObject):
    finished = Signal(int, list)  # node_token, list[Path]


class _SubdirScanRunnable(QRunnable):
    """后台子目录枚举任务。"""

    def __init__(
        self,
        token: int,
        folder: Path,
        signals: _SubdirScanSignals,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._token = token
        self._folder = folder
        self._signals = signals

    def run(self) -> None:
        subdirs = list_direct_subfolders(self._folder)
        try:
            self._signals.finished.emit(self._token, subdirs)
        except RuntimeError:
            pass


class FolderTreePanel(QFrame):
    """左侧可收起的文件目录树面板。"""

    folder_selected = Signal(Path)            # 用户点击选中某个文件夹
    recursive_toggled = Signal(bool)          # 切换“包含子文件夹”开关
    bookmark_toggle_requested = Signal(Path)  # 请求收藏或取消收藏指定目录
    close_requested = Signal()                # 点击右上角收起按钮

    def __init__(
        self,
        translator: Translator,
        bookmarks: list[str] | None = None,
        recursive: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SidePanel")
        self._tr = translator
        self._pool = QThreadPool.globalInstance()

        self._next_token: int = 1
        self._token_to_item: dict[int, QStandardItem] = {}
        self._active_signals: dict[int, _SubdirScanSignals] = {}
        self._current_folder: Path | None = None
        self._pending_locate_parts: list[Path] = []

        self._folder_icon = self.style().standardIcon(QStyle.StandardPixmap.SP_DirIcon)
        self._drive_icon = self.style().standardIcon(QStyle.StandardPixmap.SP_DriveHDIcon)

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # 顶部标题与工具按钮栏
        header = QFrame(self)
        header.setObjectName("PanelHeader")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(10, 6, 6, 6)
        header_layout.setSpacing(4)

        self._lbl_title = QLabel(self._tr.tr("tree.header"), header)
        self._lbl_title.setObjectName("PanelTitle")

        self._btn_bookmark = QPushButton("☆", header)
        self._btn_bookmark.setObjectName("PanelIconBtn")
        self._btn_bookmark.setToolTip(self._tr.tr("tree.bookmark_add"))
        self._btn_bookmark.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_bookmark.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_bookmark.clicked.connect(self._on_header_bookmark_clicked)

        self._btn_locate = QPushButton("◎", header)
        self._btn_locate.setObjectName("PanelIconBtn")
        self._btn_locate.setToolTip(self._tr.tr("tree.locate_current"))
        self._btn_locate.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_locate.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_locate.clicked.connect(self.locate_current_folder)

        self._btn_close = QPushButton("✕", header)
        self._btn_close.setObjectName("PanelIconBtn")
        self._btn_close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_close.clicked.connect(self.close_requested.emit)

        header_layout.addWidget(self._lbl_title)
        header_layout.addStretch(1)
        header_layout.addWidget(self._btn_bookmark)
        header_layout.addWidget(self._btn_locate)
        header_layout.addWidget(self._btn_close)

        # 次级选项栏（递归子文件夹开关）
        sub_bar = QFrame(self)
        sub_bar.setObjectName("PanelSubBar")
        sub_layout = QHBoxLayout(sub_bar)
        sub_layout.setContentsMargins(10, 4, 10, 5)

        self._chk_recursive = QCheckBox(self._tr.tr("tree.recursive"), sub_bar)
        self._chk_recursive.setChecked(recursive)
        self._chk_recursive.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._chk_recursive.toggled.connect(self.recursive_toggled.emit)
        sub_layout.addWidget(self._chk_recursive)
        sub_layout.addStretch(1)

        # 树形视图
        self._tree = QTreeView(self)
        self._tree.setObjectName("FolderTreeView")
        self._tree.setHeaderHidden(True)
        self._tree.setUniformRowHeights(True)
        self._tree.setAnimated(False)
        self._tree.setIndentation(16)
        self._tree.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._tree.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

        self._model = QStandardItemModel(self._tree)
        self._tree.setModel(self._model)

        self._bookmarks_root: QStandardItem | None = None
        self._drives_root: QStandardItem | None = None

        self._tree.expanded.connect(self._on_item_expanded)
        self._tree.clicked.connect(self._on_item_clicked)
        self._tree.customContextMenuRequested.connect(self._on_context_menu)

        root_layout.addWidget(header)
        root_layout.addWidget(sub_bar)
        root_layout.addWidget(self._tree, 1)

        self._populate_initial_roots(bookmarks or [])

    def set_current_folder(self, folder: Path | None, is_bookmarked: bool = False) -> None:
        """同步主窗口当前正在浏览的目录，更新收藏星标按钮状态。"""
        self._current_folder = folder
        self.update_bookmark_star(is_bookmarked)

    def update_bookmark_star(self, is_bookmarked: bool) -> None:
        """刷新顶部收藏按钮图标提示。"""
        self._btn_bookmark.setText("★" if is_bookmarked else "☆")
        self._btn_bookmark.setToolTip(
            self._tr.tr("tree.bookmark_remove")
            if is_bookmarked
            else self._tr.tr("tree.bookmark_add")
        )

    def set_recursive_checked(self, checked: bool) -> None:
        """同步包含子文件夹复选框状态（不重复发射信号）。"""
        self._chk_recursive.blockSignals(True)
        self._chk_recursive.setChecked(checked)
        self._chk_recursive.blockSignals(False)

    def refresh_bookmarks(self, bookmarks: list[str]) -> None:
        """重新渲染收藏夹分组节点。"""
        if self._bookmarks_root is None:
            return
        self._bookmarks_root.removeRows(0, self._bookmarks_root.rowCount())
        valid_added = 0
        for raw in bookmarks:
            p = Path(raw)
            if p.is_dir():
                label = f"{p.name or str(p)}  ({p.parent})" if p.name else str(p)
                node = self._create_folder_item(
                    display_text=label,
                    folder_path=p,
                    is_drive=False,
                    is_bookmark=True,
                )
                self._bookmarks_root.appendRow(node)
                valid_added += 1

        if valid_added == 0:
            empty_item = QStandardItem(self._tr.tr("tree.empty_bookmarks"))
            empty_item.setEditable(False)
            empty_item.setSelectable(False)
            empty_item.setData("", ROLE_FOLDER_PATH)
            empty_item.setData("header", ROLE_LOAD_STATE)
            self._bookmarks_root.appendRow(empty_item)

        self._tree.expand(self._model.indexFromItem(self._bookmarks_root))

    def locate_current_folder(self) -> None:
        """在本地磁盘分区下逐级异步展开并滚动高亮当前浏览目录。"""
        if self._current_folder is None or self._drives_root is None:
            return
        try:
            resolved = self._current_folder.resolve()
        except OSError:
            resolved = self._current_folder

        # 构造从盘符根到目标目录的路径链，例如 [C:\, C:\Pictures, C:\Pictures\Album]
        chain: list[Path] = []
        cur = resolved
        while True:
            chain.append(cur)
            if cur.parent == cur:
                break
            cur = cur.parent
        chain.reverse()
        if not chain:
            return

        self._pending_locate_parts = chain
        self._advance_locate_chain(self._drives_root)

    def _populate_initial_roots(self, bookmarks: list[str]) -> None:
        """初始化三大顶层分区节点。"""
        self._model.clear()
        self._token_to_item.clear()

        # 1. 收藏夹分组
        self._bookmarks_root = self._create_section_header(
            f"⭐ {self._tr.tr('tree.section_bookmarks')}"
        )
        self._model.appendRow(self._bookmarks_root)
        self.refresh_bookmarks(bookmarks)

        # 2. 常用位置分组（桌面、图片、下载、用户主目录）
        quick_root = self._create_section_header(
            f"📌 {self._tr.tr('tree.section_quick')}"
        )
        self._model.appendRow(quick_root)
        for label_key, std_loc in (
            ("tree.desktop", QStandardPaths.StandardLocation.DesktopLocation),
            ("tree.pictures", QStandardPaths.StandardLocation.PicturesLocation),
            ("tree.downloads", QStandardPaths.StandardLocation.DownloadLocation),
        ):
            loc_str = QStandardPaths.writableLocation(std_loc)
            if loc_str:
                loc_path = Path(loc_str)
                if loc_path.is_dir():
                    quick_root.appendRow(
                        self._create_folder_item(
                            self._tr.tr(label_key),
                            loc_path,
                            is_drive=False,
                        )
                    )
        home_dir = Path.home()
        if home_dir.is_dir():
            quick_root.appendRow(
                self._create_folder_item(
                    self._tr.tr("tree.home"),
                    home_dir,
                    is_drive=False,
                )
            )
        self._tree.expand(self._model.indexFromItem(quick_root))

        # 3. 本地磁盘分组
        self._drives_root = self._create_section_header(
            f"💻 {self._tr.tr('tree.section_drives')}"
        )
        self._model.appendRow(self._drives_root)
        for drive_info in QDir.drives():
            drive_path = Path(drive_info.absoluteFilePath())
            display = str(drive_path).rstrip("\\/") or str(drive_path)
            self._drives_root.appendRow(
                self._create_folder_item(display, drive_path, is_drive=True)
            )
        self._tree.expand(self._model.indexFromItem(self._drives_root))

    def _create_section_header(self, title: str) -> QStandardItem:
        item = QStandardItem(title)
        font = QFont("Microsoft YaHei UI", 9)
        font.setBold(True)
        item.setFont(font)
        item.setEditable(False)
        item.setSelectable(False)
        item.setData("", ROLE_FOLDER_PATH)
        item.setData("header", ROLE_LOAD_STATE)
        return item

    def _create_folder_item(
        self,
        display_text: str,
        folder_path: Path,
        is_drive: bool = False,
        is_bookmark: bool = False,
    ) -> QStandardItem:
        item = QStandardItem(
            self._drive_icon if is_drive else self._folder_icon,
            display_text,
        )
        item.setEditable(False)
        item.setToolTip(str(folder_path))
        item.setData(str(folder_path), ROLE_FOLDER_PATH)
        item.setData("unloaded", ROLE_LOAD_STATE)
        item.setData(is_bookmark, ROLE_IS_BOOKMARK)

        token = self._next_token
        self._next_token += 1
        item.setData(token, ROLE_NODE_TOKEN)
        self._token_to_item[token] = item

        # 插入轻量虚拟占位节点，让 Qt 显示展开三角箭头而不提前做任何磁盘扫描
        dummy = QStandardItem("...")
        dummy.setEditable(False)
        dummy.setSelectable(False)
        dummy.setData("", ROLE_FOLDER_PATH)
        dummy.setData(True, ROLE_IS_DUMMY)
        item.appendRow(dummy)
        return item

    def _on_item_expanded(self, index: QModelIndex) -> None:
        item = self._model.itemFromIndex(index)
        if item is None:
            return
        state = item.data(ROLE_LOAD_STATE)
        if state != "unloaded":
            return

        raw_path = item.data(ROLE_FOLDER_PATH)
        token = item.data(ROLE_NODE_TOKEN)
        if not raw_path or not isinstance(token, int):
            return

        item.setData("loading", ROLE_LOAD_STATE)
        sig = _SubdirScanSignals()
        sig.finished.connect(self._on_subdirs_loaded)
        self._active_signals[token] = sig

        runnable = _SubdirScanRunnable(
            token=token,
            folder=Path(raw_path),
            signals=sig,
        )
        self._pool.start(runnable, 20)

    def _on_subdirs_loaded(self, token: int, subdirs: list[Path]) -> None:
        self._active_signals.pop(token, None)
        parent_item = self._token_to_item.get(token)
        if parent_item is None:
            return

        parent_item.removeRows(0, parent_item.rowCount())
        for sub_path in subdirs:
            child = self._create_folder_item(
                display_text=sub_path.name or str(sub_path),
                folder_path=sub_path,
                is_drive=False,
            )
            parent_item.appendRow(child)
        parent_item.setData("loaded", ROLE_LOAD_STATE)

        # 若当前正处于“定位当前文件夹”异步展开链中，继续推进下一层
        if self._pending_locate_parts:
            self._advance_locate_chain(parent_item)

    def _advance_locate_chain(self, container_item: QStandardItem) -> None:
        """在已加载的父节点下匹配路径链下一段，必要时触发异步展开。"""
        if not self._pending_locate_parts:
            return

        target_step = self._pending_locate_parts[0]
        target_key = normalize_path_key(target_step)

        matched_item: QStandardItem | None = None
        for row in range(container_item.rowCount()):
            child = container_item.child(row)
            if child is None:
                continue
            raw_p = child.data(ROLE_FOLDER_PATH)
            if raw_p and normalize_path_key(Path(raw_p)) == target_key:
                matched_item = child
                break

        if matched_item is None:
            self._pending_locate_parts.clear()
            return

        self._pending_locate_parts.pop(0)
        matched_index = self._model.indexFromItem(matched_item)

        if not self._pending_locate_parts:
            # 已到达最终目标目录：高亮选中并居中滚动至可见区域
            self._tree.setCurrentIndex(matched_index)
            self._tree.scrollTo(
                matched_index,
                QAbstractItemView.ScrollHint.PositionAtCenter,
            )
            return

        # 还有更深层子目录：若已加载则直接递归，否则展开触发异步加载完成后自动续接
        state = matched_item.data(ROLE_LOAD_STATE)
        self._tree.expand(matched_index)
        if state == "loaded":
            self._advance_locate_chain(matched_item)

    def _on_item_clicked(self, index: QModelIndex) -> None:
        item = self._model.itemFromIndex(index)
        if item is None:
            return
        raw_path = item.data(ROLE_FOLDER_PATH)
        if not raw_path:
            # 点击分组标题时自动切换展开/折叠状态
            if item.data(ROLE_LOAD_STATE) == "header":
                self._tree.setExpanded(index, not self._tree.isExpanded(index))
            return

        folder = Path(raw_path)
        if folder.is_dir():
            self.folder_selected.emit(folder)

    def _on_header_bookmark_clicked(self) -> None:
        if self._current_folder is not None and self._current_folder.is_dir():
            self.bookmark_toggle_requested.emit(self._current_folder)

    def _on_context_menu(self, pos: QPoint) -> None:
        index = self._tree.indexAt(pos)
        if not index.isValid():
            return
        item = self._model.itemFromIndex(index)
        if item is None:
            return
        raw_path = item.data(ROLE_FOLDER_PATH)
        if not raw_path:
            return

        folder = Path(raw_path)
        if not folder.is_dir():
            return

        menu = QMenu(self)
        act_open = QAction(f"📂 {self._tr.tr('dialog.open_folder')}", menu)
        act_open.triggered.connect(lambda: self.folder_selected.emit(folder))
        menu.addAction(act_open)

        is_bm = bool(item.data(ROLE_IS_BOOKMARK))
        bm_label = (
            f"★ {self._tr.tr('tree.bookmark_remove')}"
            if is_bm
            else f"☆ {self._tr.tr('tree.bookmark_add')}"
        )
        act_bm = QAction(bm_label, menu)
        act_bm.triggered.connect(lambda: self.bookmark_toggle_requested.emit(folder))
        menu.addAction(act_bm)

        menu.exec(self._tree.viewport().mapToGlobal(pos))
