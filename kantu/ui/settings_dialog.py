"""KanTu 可视化设置对话框（六大功能分区）。

涵盖：
1. 常规：语言、深浅主题、单实例运行、Esc 关闭窗口、删除回收站确认、配置目录快捷打开。
2. 浏览与快速分拣：默认缩放模式、滚轮行为、首尾循环策略、内存缓存与预加载、1~9 号快速分拣目标目录与复制/移动模式。
3. 显示：画布背景色选择器、透明通道棋盘格/纯色切换、平滑抗锯齿算法、底部控制栏自动隐藏。
4. 缩略图：生成尺寸、磁盘缓存目录、磁盘缓存上限、一键清理磁盘缓存。
5. 快捷键：全部操作可视化按键录制（支持主按键 + 备用按键）、重复绑定冲突检测与自动解绑、单行恢复与全部恢复默认。
6. 文件关联：免管理员写入当前用户 `HKCU` 注册表的一键注册/取消注册及系统默认应用设置跳转。
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from kantu.app.config import (
    QUICK_SORT_SLOT_COUNT,
    AppConfig,
    LoopMode,
    QuickSortSlot,
    RawDisplayMode,
    RawWhiteBalance,
    TransparentBgMode,
    WheelAction,
    ZoomMode,
    get_default_thumbnail_cache_dir,
)
from kantu.app.file_assoc import (
    ALL_ASSOCIABLE_EXTENSIONS,
    ASSOC_GROUP_COMMON,
    ASSOC_GROUP_PLUGINS,
    ASSOC_GROUP_PRO,
    FileAssociationManager,
)
from kantu.app.shortcuts import (
    DEFAULT_SHORTCUT_SPECS,
    SHORTCUT_SPEC_MAP,
    normalize_key_sequence_str,
)


class SettingsDialog(QDialog):
    """KanTu 综合设置对话框。"""

    settings_applied = Signal()  # 用户点击“应用”或“确定”保存新配置后发出

    def __init__(
        self,
        config: AppConfig,
        config_file_path: Path,
        file_assoc_mgr: FileAssociationManager | None = None,
        clear_thumb_cache_cb: Callable[[], int] | None = None,
        initial_tab: int = 0,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SettingsDialog")
        self.setWindowTitle("KanTu 设置")
        self.resize(780, 580)
        self.setMinimumSize(680, 480)

        self._config = config
        self._config_file_path = config_file_path
        self._assoc_mgr = file_assoc_mgr or FileAssociationManager()
        self._clear_thumb_cache_cb = clear_thumb_cache_cb

        # 快捷键工作副本：action_id -> list[str]
        self._working_shortcuts: dict[str, list[str]] = {}
        for spec in DEFAULT_SHORTCUT_SPECS:
            if spec.action_id in self._config.shortcuts:
                self._working_shortcuts[spec.action_id] = list(
                    self._config.shortcuts[spec.action_id]
                )
            else:
                self._working_shortcuts[spec.action_id] = list(spec.default_keys)

        # 画布背景色工作副本
        self._working_bg_color: str = self._config.background_color

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(14, 14, 14, 12)
        root_layout.setSpacing(10)

        self._tabs = QTabWidget(self)
        self._tabs.setObjectName("SettingsTabs")
        self._tabs.addTab(self._build_general_tab(), "常规")
        self._tabs.addTab(self._build_browsing_tab(), "浏览与分拣")
        self._tabs.addTab(self._build_display_tab(), "显示")
        self._tabs.addTab(self._build_thumbnail_tab(), "缩略图")
        self._tabs.addTab(self._build_shortcuts_tab(), "快捷键")
        self._tabs.addTab(self._build_file_assoc_tab(), "文件关联")
        if 0 <= initial_tab < self._tabs.count():
            self._tabs.setCurrentIndex(initial_tab)

        # 底部确认栏
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)

        self._btn_ok = QPushButton("确定", self)
        self._btn_ok.setObjectName("DialogPrimaryBtn")
        self._btn_ok.clicked.connect(self._on_ok_clicked)

        self._btn_apply = QPushButton("应用", self)
        self._btn_apply.setObjectName("PanelSmallBtn")
        self._btn_apply.clicked.connect(self.apply_changes_to_config)

        self._btn_cancel = QPushButton("取消", self)
        self._btn_cancel.setObjectName("PanelSmallBtn")
        self._btn_cancel.clicked.connect(self.reject)

        btn_row.addWidget(self._btn_ok)
        btn_row.addWidget(self._btn_apply)
        btn_row.addWidget(self._btn_cancel)

        root_layout.addWidget(self._tabs, 1)
        root_layout.addLayout(btn_row)

    @property
    def working_shortcuts(self) -> dict[str, list[str]]:
        """返回对话框内编辑中的快捷键映射副本（便于测试校验）。"""
        return self._working_shortcuts

    # ==================== Tab 1: 常规 ====================

    def _build_general_tab(self) -> QWidget:
        page = QWidget(self)
        vbox = QVBoxLayout(page)
        vbox.setContentsMargins(16, 16, 16, 16)
        vbox.setSpacing(14)

        grp_ui = QGroupBox("界面与启动", page)
        form = QFormLayout(grp_ui)
        form.setSpacing(10)

        self._cmb_lang = QComboBox(grp_ui)
        self._cmb_lang.addItem("简体中文 (zh_CN)", "zh_CN")
        self._cmb_lang.addItem("English (en_US)", "en_US")
        self._cmb_lang.setCurrentIndex(1 if self._config.language == "en_US" else 0)

        self._cmb_theme = QComboBox(grp_ui)
        self._cmb_theme.addItem("深色极简主题（默认）", "dark")
        self._cmb_theme.addItem("浅色清爽主题", "light")
        self._cmb_theme.setCurrentIndex(1 if self._config.theme == "light" else 0)

        self._chk_single_inst = QCheckBox("单实例运行（新打开的图片在已有窗口中显示）", grp_ui)
        self._chk_single_inst.setChecked(self._config.single_instance)

        self._chk_esc_close = QCheckBox("窗口模式下按 Esc 键关闭程序", grp_ui)
        self._chk_esc_close.setChecked(self._config.esc_closes_window)

        self._chk_confirm_del = QCheckBox("删除文件到回收站前弹出确认提示", grp_ui)
        self._chk_confirm_del.setChecked(self._config.confirm_delete)

        form.addRow("界面语言：", self._cmb_lang)
        form.addRow("界面主题：", self._cmb_theme)
        form.addRow("", self._chk_single_inst)
        form.addRow("", self._chk_esc_close)
        form.addRow("", self._chk_confirm_del)

        grp_cfg = QGroupBox("配置文件持久化", page)
        cfg_row = QHBoxLayout(grp_cfg)
        lbl_cfg_path = QLabel(str(self._config_file_path), grp_cfg)
        lbl_cfg_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        btn_open_cfg_dir = QPushButton("打开配置目录", grp_cfg)
        btn_open_cfg_dir.setObjectName("PanelSmallBtn")
        btn_open_cfg_dir.clicked.connect(self._open_config_folder)
        cfg_row.addWidget(lbl_cfg_path, 1)
        cfg_row.addWidget(btn_open_cfg_dir)

        vbox.addWidget(grp_ui)
        vbox.addWidget(grp_cfg)
        vbox.addStretch(1)
        return page

    # ==================== Tab 2: 浏览与快速分拣 ====================

    def _build_browsing_tab(self) -> QWidget:
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)

        page = QWidget(scroll)
        vbox = QVBoxLayout(page)
        vbox.setContentsMargins(14, 14, 14, 14)
        vbox.setSpacing(12)

        grp_nav = QGroupBox("浏览与预加载", page)
        form = QFormLayout(grp_nav)
        form.setSpacing(9)

        self._cmb_zoom_mode = QComboBox(grp_nav)
        zoom_items = [
            (ZoomMode.SHRINK_LARGE, "仅缩小大图（默认）"),
            (ZoomMode.FIT_WINDOW, "适应窗口"),
            (ZoomMode.FILL_WINDOW, "填满窗口"),
            (ZoomMode.FIT_WIDTH, "适应宽度"),
            (ZoomMode.FIT_HEIGHT, "适应高度"),
            (ZoomMode.ORIGINAL_100, "原始大小 100%"),
            (ZoomMode.LOCKED, "锁定缩放比例"),
        ]
        for idx, (zm, label) in enumerate(zoom_items):
            self._cmb_zoom_mode.addItem(label, zm.value)
            if zm == self._config.zoom_mode:
                self._cmb_zoom_mode.setCurrentIndex(idx)

        self._cmb_wheel = QComboBox(grp_nav)
        self._cmb_wheel.addItem("切换上一张 / 下一张（Ctrl+滚轮缩放）", WheelAction.NAVIGATE.value)
        self._cmb_wheel.addItem("直接以鼠标位置为中心缩放", WheelAction.ZOOM.value)
        self._cmb_wheel.setCurrentIndex(
            1 if self._config.wheel_action == WheelAction.ZOOM else 0
        )

        self._cmb_loop = QComboBox(grp_nav)
        loop_items = [
            (LoopMode.LOOP, "循环回到第一张"),
            (LoopMode.STOP, "停止在首尾边界"),
            (LoopMode.NEXT_FOLDER, "自动跳到下一个文件夹"),
        ]
        for idx, (lm, label) in enumerate(loop_items):
            self._cmb_loop.addItem(label, lm.value)
            if lm == self._config.loop_mode:
                self._cmb_loop.setCurrentIndex(idx)

        self._spn_ram_cache = QSpinBox(grp_nav)
        self._spn_ram_cache.setRange(64, 4096)
        self._spn_ram_cache.setSingleStep(64)
        self._spn_ram_cache.setSuffix(" MB")
        self._spn_ram_cache.setValue(self._config.cache_limit_mb)

        self._spn_preload = QSpinBox(grp_nav)
        self._spn_preload.setRange(0, 6)
        self._spn_preload.setSuffix(" 张（前后各预解码张数）")
        self._spn_preload.setValue(self._config.preload_count)

        self._cmb_manga_dir = QComboBox(grp_nav)
        self._cmb_manga_dir.addItem("从左到右（标准画集 / 国漫 1|2）", False)
        self._cmb_manga_dir.addItem("从右到左（传统日漫 2|1）", True)
        self._cmb_manga_dir.setCurrentIndex(1 if self._config.manga_right_to_left else 0)

        self._chk_auto_wide = QCheckBox("双页模式下遇到宽幅跨页大图自动单页独占展示", grp_nav)
        self._chk_auto_wide.setChecked(self._config.auto_single_wide_page)

        self._chk_pair_raw_jpg = QCheckBox(
            "开启 RAW + JPG 同名成对折叠联动（删除/重命名/分拣同步作用于两文件，按 G 切换）",
            grp_nav,
        )
        self._chk_pair_raw_jpg.setChecked(self._config.pair_raw_jpeg)

        self._chk_pair_prefer_raw = QCheckBox(
            "成对折叠时默认优先展示 RAW（取消勾选则默认优先展示 JPG 极速翻片）",
            grp_nav,
        )
        self._chk_pair_prefer_raw.setChecked(self._config.pair_prefer_raw)

        self._chk_sync_xmp = QCheckBox(
            "标星时同步读写同名 .xmp 侧车文件（兼容 Adobe Lightroom / Bridge，绝不改原图）",
            grp_nav,
        )
        self._chk_sync_xmp.setChecked(self._config.sync_xmp_sidecar)

        form.addRow("默认缩放模式：", self._cmb_zoom_mode)
        form.addRow("鼠标滚轮行为：", self._cmb_wheel)
        form.addRow("首尾边界策略：", self._cmb_loop)
        form.addRow("LRU 内存缓存上限：", self._spn_ram_cache)
        form.addRow("后台预加载范围：", self._spn_preload)
        form.addRow("漫画双页阅读方向：", self._cmb_manga_dir)
        form.addRow("", self._chk_auto_wide)
        form.addRow("", self._chk_pair_raw_jpg)
        form.addRow("", self._chk_pair_prefer_raw)
        form.addRow("", self._chk_sync_xmp)

        # 快速分拣槽位（槽位 1~9）
        grp_slots = QGroupBox("快速分拣目标文件夹（默认快捷键 Alt+1 ~ Alt+9，可在快捷键页修改）", page)
        grid = QGridLayout(grp_slots)
        grid.setSpacing(6)

        self._slot_action_combos: list[QComboBox] = []
        self._slot_folder_edits: list[QLineEdit] = []

        for i in range(QUICK_SORT_SLOT_COUNT):
            slot_cfg = (
                self._config.quick_sort_slots[i]
                if i < len(self._config.quick_sort_slots)
                else QuickSortSlot()
            )
            lbl = QLabel(f"槽位 {i + 1}:", grp_slots)
            cmb_act = QComboBox(grp_slots)
            cmb_act.addItem("复制到", "copy")
            cmb_act.addItem("移动到", "move")
            cmb_act.setCurrentIndex(1 if slot_cfg.action == "move" else 0)

            edt_dir = QLineEdit(slot_cfg.folder, grp_slots)
            edt_dir.setPlaceholderText("未设置（首次触发时也将提示选择目标文件夹）")

            btn_pick = QPushButton("浏览...", grp_slots)
            btn_pick.setObjectName("PanelSmallBtn")
            btn_pick.clicked.connect(
                lambda _c=False, target_edit=edt_dir: self._pick_dir_into_edit(target_edit)
            )

            self._slot_action_combos.append(cmb_act)
            self._slot_folder_edits.append(edt_dir)

            grid.addWidget(lbl, i, 0)
            grid.addWidget(cmb_act, i, 1)
            grid.addWidget(edt_dir, i, 2)
            grid.addWidget(btn_pick, i, 3)

        grid.setColumnStretch(2, 1)

        vbox.addWidget(grp_nav)
        vbox.addWidget(grp_slots)
        vbox.addStretch(1)
        scroll.setWidget(page)
        return scroll

    # ==================== Tab 3: 显示 ====================

    def _build_display_tab(self) -> QWidget:
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)

        page = QWidget(scroll)
        vbox = QVBoxLayout(page)
        vbox.setContentsMargins(16, 16, 16, 16)
        vbox.setSpacing(14)

        grp_disp = QGroupBox("画布与渲染选项", page)
        form = QFormLayout(grp_disp)
        form.setSpacing(10)

        bg_row = QHBoxLayout()
        self._lbl_color_swatch = QLabel(grp_disp)
        self._lbl_color_swatch.setFixedSize(56, 24)
        self._update_color_swatch_ui()

        btn_pick_color = QPushButton("选择颜色...", grp_disp)
        btn_pick_color.setObjectName("PanelSmallBtn")
        btn_pick_color.clicked.connect(self._choose_bg_color)

        btn_reset_color = QPushButton("默认深灰 (#141414)", grp_disp)
        btn_reset_color.setObjectName("PanelSmallBtn")
        btn_reset_color.clicked.connect(lambda: self._set_working_bg_color("#141414"))

        bg_row.addWidget(self._lbl_color_swatch)
        bg_row.addWidget(btn_pick_color)
        bg_row.addWidget(btn_reset_color)
        bg_row.addStretch(1)

        self._cmb_trans_bg = QComboBox(grp_disp)
        self._cmb_trans_bg.addItem("棋盘格背景（清晰区分透明区域）", TransparentBgMode.CHECKERBOARD.value)
        self._cmb_trans_bg.addItem("纯色背景（使用画布背景色）", TransparentBgMode.SOLID.value)
        self._cmb_trans_bg.setCurrentIndex(
            1 if self._config.transparent_bg == TransparentBgMode.SOLID else 0
        )

        self._chk_smooth = QCheckBox("开启平滑抗锯齿缩放插值（放大至 800% 以上自动切换像素网格）", grp_disp)
        self._chk_smooth.setChecked(self._config.smooth_scaling)

        self._chk_autohide_bar = QCheckBox("浏览图片时鼠标离开底部自动隐藏悬浮控制栏", grp_disp)
        self._chk_autohide_bar.setChecked(self._config.control_bar_autohide)

        self._chk_icc_manage = QCheckBox(
            "开启 ICC 广色域色彩管理（后台自动将 Display P3 / AdobeRGB / CMYK ICC 转至 sRGB）",
            grp_disp,
        )
        self._chk_icc_manage.setChecked(self._config.icc_color_management)

        self._spn_loupe_zoom = QSpinBox(grp_disp)
        self._spn_loupe_zoom.setRange(2, 16)
        self._spn_loupe_zoom.setSuffix("x（按住 Z 键或鼠标中键局部放大倍率）")
        self._spn_loupe_zoom.setValue(round(self._config.loupe_zoom))

        form.addRow("主画布背景色：", bg_row)
        form.addRow("透明通道显示：", self._cmb_trans_bg)
        form.addRow("局部放大镜倍率：", self._spn_loupe_zoom)
        form.addRow("", self._chk_smooth)
        form.addRow("", self._chk_icc_manage)
        form.addRow("", self._chk_autohide_bar)

        grp_raw = QGroupBox("相机 RAW 显示与解码（RW2 / CR2 / CR3 / NEF / ARW / DNG / ORF / RAF）", page)
        raw_form = QFormLayout(grp_raw)
        raw_form.setSpacing(10)

        self._cmb_raw_mode = QComboBox(grp_raw)
        self._cmb_raw_mode.addItem(
            "真实 RAW 解码（默认 · LibRaw 还原传感器原始观感）",
            RawDisplayMode.LIBRAW.value,
        )
        self._cmb_raw_mode.addItem(
            "相机内嵌预览（最快 · 带相机照片风格）",
            RawDisplayMode.EMBEDDED.value,
        )
        self._cmb_raw_mode.setCurrentIndex(
            1 if self._config.raw_display_mode == RawDisplayMode.EMBEDDED else 0
        )

        self._cmb_raw_wb = QComboBox(grp_raw)
        self._cmb_raw_wb.addItem("相机白平衡（默认 · 使用拍摄时记录的白平衡）", RawWhiteBalance.CAMERA.value)
        self._cmb_raw_wb.addItem("自动白平衡（由 LibRaw 自动计算）", RawWhiteBalance.AUTO.value)
        self._cmb_raw_wb.setCurrentIndex(
            1 if self._config.raw_white_balance == RawWhiteBalance.AUTO else 0
        )

        self._chk_raw_auto_bright = QCheckBox(
            "自动亮度：开（保持 LibRaw 默认亮度，观感接近 Windows“照片”应用）",
            grp_raw,
        )
        self._chk_raw_auto_bright.setChecked(self._config.raw_auto_bright)

        self._cmb_raw_mode.currentIndexChanged.connect(self._sync_raw_sub_controls_enabled)
        self._sync_raw_sub_controls_enabled()

        raw_form.addRow("RAW 显示方式：", self._cmb_raw_mode)
        raw_form.addRow("白平衡：", self._cmb_raw_wb)
        raw_form.addRow("", self._chk_raw_auto_bright)

        vbox.addWidget(grp_disp)
        vbox.addWidget(grp_raw)
        vbox.addStretch(1)
        scroll.setWidget(page)
        return scroll

    # ==================== Tab 4: 缩略图 ====================

    def _build_thumbnail_tab(self) -> QWidget:
        page = QWidget(self)
        vbox = QVBoxLayout(page)
        vbox.setContentsMargins(16, 16, 16, 16)
        vbox.setSpacing(14)

        grp_thumb = QGroupBox("缩略图生成与磁盘缓存", page)
        form = QFormLayout(grp_thumb)
        form.setSpacing(10)

        self._spn_thumb_size = QSpinBox(grp_thumb)
        self._spn_thumb_size.setRange(64, 320)
        self._spn_thumb_size.setSingleStep(16)
        self._spn_thumb_size.setSuffix(" px")
        self._spn_thumb_size.setValue(self._config.thumbnail_size)

        dir_row = QHBoxLayout()
        self._edt_thumb_dir = QLineEdit(self._config.thumbnail_cache_dir, grp_thumb)
        self._edt_thumb_dir.setPlaceholderText(
            f"默认：{get_default_thumbnail_cache_dir()}"
        )
        btn_pick_tdir = QPushButton("浏览...", grp_thumb)
        btn_pick_tdir.setObjectName("PanelSmallBtn")
        btn_pick_tdir.clicked.connect(
            lambda: self._pick_dir_into_edit(self._edt_thumb_dir)
        )
        btn_reset_tdir = QPushButton("恢复默认", grp_thumb)
        btn_reset_tdir.setObjectName("PanelSmallBtn")
        btn_reset_tdir.clicked.connect(self._edt_thumb_dir.clear)
        dir_row.addWidget(self._edt_thumb_dir, 1)
        dir_row.addWidget(btn_pick_tdir)
        dir_row.addWidget(btn_reset_tdir)

        self._spn_thumb_limit = QSpinBox(grp_thumb)
        self._spn_thumb_limit.setRange(64, 8192)
        self._spn_thumb_limit.setSingleStep(64)
        self._spn_thumb_limit.setSuffix(" MB")
        self._spn_thumb_limit.setValue(self._config.thumbnail_cache_limit_mb)

        clean_row = QHBoxLayout()
        btn_clear_cache = QPushButton("🗑 立即清空缩略图磁盘缓存", grp_thumb)
        btn_clear_cache.setObjectName("PanelSmallBtn")
        btn_clear_cache.clicked.connect(self._on_clear_thumb_cache_clicked)
        self._lbl_thumb_clean_status = QLabel("", grp_thumb)
        clean_row.addWidget(btn_clear_cache)
        clean_row.addWidget(self._lbl_thumb_clean_status)
        clean_row.addStretch(1)

        self._chk_raw_thumb_libraw = QCheckBox(
            "缩略图也使用真实解码（默认关闭，使用相机内嵌预览提速）",
            grp_thumb,
        )
        self._chk_raw_thumb_libraw.setChecked(self._config.raw_thumbnail_use_libraw)

        form.addRow("缩略图解码长边：", self._spn_thumb_size)
        form.addRow("磁盘缓存位置：", dir_row)
        form.addRow("磁盘缓存上限：", self._spn_thumb_limit)
        form.addRow("", self._chk_raw_thumb_libraw)
        form.addRow("", clean_row)

        vbox.addWidget(grp_thumb)
        vbox.addStretch(1)
        return page

    # ==================== Tab 5: 快捷键自定义录制 ====================

    def _build_shortcuts_tab(self) -> QWidget:
        page = QWidget(self)
        vbox = QVBoxLayout(page)
        vbox.setContentsMargins(12, 12, 12, 12)
        vbox.setSpacing(8)

        # 搜索栏
        top_row = QHBoxLayout()
        self._edt_sc_filter = QLineEdit(page)
        self._edt_sc_filter.setPlaceholderText("输入操作名称或按键快速过滤...")
        self._edt_sc_filter.setClearButtonEnabled(True)
        self._edt_sc_filter.textChanged.connect(self._filter_shortcut_rows)

        btn_reset_all_sc = QPushButton("↺ 全部恢复默认快捷键", page)
        btn_reset_all_sc.setObjectName("PanelSmallBtn")
        btn_reset_all_sc.clicked.connect(self._reset_all_shortcuts_to_default)

        top_row.addWidget(self._edt_sc_filter, 1)
        top_row.addWidget(btn_reset_all_sc)

        # 快捷键表格
        self._tbl_shortcuts = QTableWidget(len(DEFAULT_SHORTCUT_SPECS), 3, page)
        self._tbl_shortcuts.setObjectName("ShortcutsTable")
        self._tbl_shortcuts.setHorizontalHeaderLabels(["操作功能", "当前快捷键", "默认快捷键"])
        self._tbl_shortcuts.verticalHeader().setVisible(False)
        self._tbl_shortcuts.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self._tbl_shortcuts.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self._tbl_shortcuts.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        hh = self._tbl_shortcuts.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)

        self._populate_shortcut_table()
        self._tbl_shortcuts.itemSelectionChanged.connect(
            self._on_shortcut_row_selected
        )

        # 底部可视化按键录制编辑区
        rec_box = QGroupBox("可视化快捷键录制（选中上方某一行后，点击输入框直接按下新组合键）", page)
        rec_layout = QHBoxLayout(rec_box)
        rec_layout.setSpacing(8)

        self._seq_primary = QKeySequenceEdit(rec_box)
        self._seq_secondary = QKeySequenceEdit(rec_box)

        btn_apply_seq = QPushButton("绑定到选中项", rec_box)
        btn_apply_seq.setObjectName("DialogPrimaryBtn")
        btn_apply_seq.clicked.connect(self._apply_recorded_shortcut)

        btn_clear_seq = QPushButton("清空此项", rec_box)
        btn_clear_seq.setObjectName("PanelSmallBtn")
        btn_clear_seq.clicked.connect(self._clear_selected_shortcut)

        btn_reset_one = QPushButton("恢复此项默认", rec_box)
        btn_reset_one.setObjectName("PanelSmallBtn")
        btn_reset_one.clicked.connect(self._reset_selected_shortcut)

        rec_layout.addWidget(QLabel("主按键:", rec_box))
        rec_layout.addWidget(self._seq_primary, 1)
        rec_layout.addWidget(QLabel("备用键:", rec_box))
        rec_layout.addWidget(self._seq_secondary, 1)
        rec_layout.addWidget(btn_apply_seq)
        rec_layout.addWidget(btn_clear_seq)
        rec_layout.addWidget(btn_reset_one)

        vbox.addLayout(top_row)
        vbox.addWidget(self._tbl_shortcuts, 1)
        vbox.addWidget(rec_box)

        if self._tbl_shortcuts.rowCount() > 0:
            self._tbl_shortcuts.selectRow(0)
        return page

    # ==================== Tab 6: 文件关联 (HKCU) ====================

    def _build_file_assoc_tab(self) -> QWidget:
        page = QWidget(self)
        vbox = QVBoxLayout(page)
        vbox.setContentsMargins(16, 16, 16, 16)
        vbox.setSpacing(12)

        desc = QLabel(
            "将 KanTu 注册到当前 Windows 用户的注册表（HKCU\\Software\\Classes），无需管理员权限。\n"
            "注册后可在资源管理器右键“打开方式”中直接选择 KanTu，也可在系统“默认应用”中设为双击默认看图器。",
            page,
        )
        desc.setWordWrap(True)

        self._lbl_assoc_status = QLabel("", page)
        self._lbl_assoc_status.setObjectName("PanelTitle")

        # 扩展名勾选分组
        grp_exts = QGroupBox("选择要关联的图片格式", page)
        ext_vbox = QVBoxLayout(grp_exts)

        quick_sel_row = QHBoxLayout()
        btn_sel_all = QPushButton("全选", grp_exts)
        btn_sel_all.setObjectName("PanelSmallBtn")
        btn_sel_common = QPushButton("仅选常规格式", grp_exts)
        btn_sel_common.setObjectName("PanelSmallBtn")
        btn_sel_none = QPushButton("全不选", grp_exts)
        btn_sel_none.setObjectName("PanelSmallBtn")

        btn_sel_all.clicked.connect(lambda: self._set_assoc_checkboxes(set(ALL_ASSOCIABLE_EXTENSIONS)))
        btn_sel_common.clicked.connect(lambda: self._set_assoc_checkboxes(set(ASSOC_GROUP_COMMON)))
        btn_sel_none.clicked.connect(lambda: self._set_assoc_checkboxes(set()))

        quick_sel_row.addWidget(btn_sel_all)
        quick_sel_row.addWidget(btn_sel_common)
        quick_sel_row.addWidget(btn_sel_none)
        quick_sel_row.addStretch(1)
        ext_vbox.addLayout(quick_sel_row)

        existing_exts = self._assoc_mgr.get_registered_extensions()
        default_checked = (
            existing_exts
            if existing_exts
            else (set(ASSOC_GROUP_COMMON) | set(ASSOC_GROUP_PRO))
        )

        self._assoc_checkboxes: dict[str, QCheckBox] = {}
        grid = QGridLayout()
        grid.setSpacing(6)

        all_groups = [
            ("常规：", ASSOC_GROUP_COMMON),
            ("专业：", ASSOC_GROUP_PRO),
            ("插件：", ASSOC_GROUP_PLUGINS),
        ]
        row_cursor = 0
        for group_title, ext_tuple in all_groups:
            lbl_g = QLabel(group_title, grp_exts)
            grid.addWidget(lbl_g, row_cursor, 0)
            for col_idx, ext in enumerate(ext_tuple):
                chk = QCheckBox(ext.upper().lstrip("."), grp_exts)
                chk.setChecked(ext in default_checked)
                self._assoc_checkboxes[ext] = chk
                grid.addWidget(chk, row_cursor + (col_idx // 6), 1 + (col_idx % 6))
            row_cursor += (len(ext_tuple) - 1) // 6 + 1

        ext_vbox.addLayout(grid)

        # 注册与注销动作按钮行
        action_row = QHBoxLayout()
        btn_reg = QPushButton("🔗 一键注册到“打开方式” (HKCU)", page)
        btn_reg.setObjectName("DialogPrimaryBtn")
        btn_reg.clicked.connect(self._on_register_assoc_clicked)

        btn_unreg = QPushButton("✖ 取消全部文件关联注册", page)
        btn_unreg.setObjectName("PanelSmallBtn")
        btn_unreg.clicked.connect(self._on_unregister_assoc_clicked)

        btn_sys_settings = QPushButton("⚙ 打开 Windows 默认应用设置", page)
        btn_sys_settings.setObjectName("PanelSmallBtn")
        btn_sys_settings.clicked.connect(self._open_windows_default_apps)

        action_row.addWidget(btn_reg)
        action_row.addWidget(btn_unreg)
        action_row.addWidget(btn_sys_settings)
        action_row.addStretch(1)

        vbox.addWidget(desc)
        vbox.addWidget(self._lbl_assoc_status)
        vbox.addWidget(grp_exts)
        vbox.addLayout(action_row)
        vbox.addStretch(1)

        self._refresh_assoc_status_label()
        return page

    # ==================== 交互逻辑与保存写回 ====================

    def apply_changes_to_config(self) -> None:
        """将所有标签页的用户设置写回 `AppConfig` 实例并发射 `settings_applied` 信号。"""
        cfg = self._config
        cfg.language = str(self._cmb_lang.currentData() or "zh_CN")
        cfg.theme = str(self._cmb_theme.currentData() or "dark")
        cfg.single_instance = self._chk_single_inst.isChecked()
        cfg.esc_closes_window = self._chk_esc_close.isChecked()
        cfg.confirm_delete = self._chk_confirm_del.isChecked()

        cfg.zoom_mode = ZoomMode(self._cmb_zoom_mode.currentData())
        cfg.wheel_action = WheelAction(self._cmb_wheel.currentData())
        cfg.loop_mode = LoopMode(self._cmb_loop.currentData())
        cfg.cache_limit_mb = self._spn_ram_cache.value()
        cfg.preload_count = self._spn_preload.value()
        cfg.manga_right_to_left = bool(self._cmb_manga_dir.currentData())
        cfg.auto_single_wide_page = self._chk_auto_wide.isChecked()
        cfg.pair_raw_jpeg = self._chk_pair_raw_jpg.isChecked()
        cfg.pair_prefer_raw = self._chk_pair_prefer_raw.isChecked()
        cfg.sync_xmp_sidecar = self._chk_sync_xmp.isChecked()

        new_slots: list[QuickSortSlot] = []
        for idx in range(QUICK_SORT_SLOT_COUNT):
            act = str(self._slot_action_combos[idx].currentData() or "copy")
            folder_str = self._slot_folder_edits[idx].text().strip()
            new_slots.append(QuickSortSlot(folder=folder_str, action=act))
        cfg.quick_sort_slots = new_slots

        cfg.background_color = self._working_bg_color
        cfg.transparent_bg = TransparentBgMode(self._cmb_trans_bg.currentData())
        cfg.loupe_zoom = float(self._spn_loupe_zoom.value())
        cfg.smooth_scaling = self._chk_smooth.isChecked()
        cfg.icc_color_management = self._chk_icc_manage.isChecked()
        cfg.control_bar_autohide = self._chk_autohide_bar.isChecked()
        cfg.raw_display_mode = RawDisplayMode(self._cmb_raw_mode.currentData())
        cfg.raw_white_balance = RawWhiteBalance(self._cmb_raw_wb.currentData())
        cfg.raw_auto_bright = self._chk_raw_auto_bright.isChecked()

        cfg.thumbnail_size = self._spn_thumb_size.value()
        cfg.thumbnail_cache_dir = self._edt_thumb_dir.text().strip()
        cfg.thumbnail_cache_limit_mb = self._spn_thumb_limit.value()
        cfg.raw_thumbnail_use_libraw = self._chk_raw_thumb_libraw.isChecked()

        # 仅将与默认快捷键存在差异的自定义条目写入 config.shortcuts，保持 JSON 精简
        custom_map: dict[str, list[str]] = {}
        for spec in DEFAULT_SHORTCUT_SPECS:
            curr_keys = self._working_shortcuts.get(spec.action_id, list(spec.default_keys))
            if tuple(curr_keys) != spec.default_keys:
                custom_map[spec.action_id] = list(curr_keys)
        cfg.shortcuts = custom_map

        self.settings_applied.emit()

    def _on_ok_clicked(self) -> None:
        self.apply_changes_to_config()
        self.accept()

    def _open_config_folder(self) -> None:
        folder = self._config_file_path.parent
        folder.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(str(folder))  # type: ignore[attr-defined]

    def _pick_dir_into_edit(self, target_edit: QLineEdit) -> None:
        initial = target_edit.text().strip() or str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "选择文件夹", initial)
        if chosen:
            target_edit.setText(chosen)

    def _choose_bg_color(self) -> None:
        picked = QColorDialog.getColor(
            QColor(self._working_bg_color),
            self,
            "选择主画布背景色",
        )
        if picked.isValid():
            self._set_working_bg_color(picked.name())

    def _set_working_bg_color(self, hex_color: str) -> None:
        self._working_bg_color = hex_color
        self._update_color_swatch_ui()

    def _update_color_swatch_ui(self) -> None:
        self._lbl_color_swatch.setText(self._working_bg_color)
        self._lbl_color_swatch.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_color_swatch.setStyleSheet(
            f"background-color: {self._working_bg_color}; color: #e4e4e7; "
            f"border: 1px solid #52525b; border-radius: 4px; font-size: 11px;"
        )

    def _sync_raw_sub_controls_enabled(self) -> None:
        is_libraw = self._cmb_raw_mode.currentData() == RawDisplayMode.LIBRAW.value
        self._cmb_raw_wb.setEnabled(is_libraw)
        self._chk_raw_auto_bright.setEnabled(is_libraw)

    def _on_clear_thumb_cache_clicked(self) -> None:
        if self._clear_thumb_cache_cb is None:
            return
        removed = self._clear_thumb_cache_cb()
        self._lbl_thumb_clean_status.setText(f"已清理 {removed} 个磁盘缓存文件")

    # -------------------- 快捷键表格与冲突检测 --------------------

    def _populate_shortcut_table(self) -> None:
        for row, spec in enumerate(DEFAULT_SHORTCUT_SPECS):
            act_item = QTableWidgetItem(spec.label_zh)
            act_item.setData(Qt.ItemDataRole.UserRole, spec.action_id)

            curr_keys = self._working_shortcuts.get(spec.action_id, [])
            curr_item = QTableWidgetItem(" / ".join(curr_keys) if curr_keys else "（未绑定）")
            def_item = QTableWidgetItem(" / ".join(spec.default_keys))

            self._tbl_shortcuts.setItem(row, 0, act_item)
            self._tbl_shortcuts.setItem(row, 1, curr_item)
            self._tbl_shortcuts.setItem(row, 2, def_item)

    def _selected_action_row_and_id(self) -> tuple[int, str] | None:
        row = self._tbl_shortcuts.currentRow()
        if row < 0:
            return None
        item = self._tbl_shortcuts.item(row, 0)
        if item is None:
            return None
        action_id = item.data(Qt.ItemDataRole.UserRole)
        return (row, str(action_id)) if action_id else None

    def _on_shortcut_row_selected(self) -> None:
        sel = self._selected_action_row_and_id()
        if sel is None:
            self._seq_primary.clear()
            self._seq_secondary.clear()
            return
        _, action_id = sel
        keys = self._working_shortcuts.get(action_id, [])
        self._seq_primary.setKeySequence(QKeySequence(keys[0]) if len(keys) >= 1 else QKeySequence())
        self._seq_secondary.setKeySequence(
            QKeySequence(keys[1]) if len(keys) >= 2 else QKeySequence()
        )

    def set_shortcut_for_action(
        self,
        action_id: str,
        new_keys: list[str],
        auto_resolve_conflict: bool = False,
    ) -> bool:
        """为指定动作设置新快捷键（支持冲突检测与自动解绑冲突旧项）。"""
        normalized_list: list[str] = []
        for raw in new_keys:
            norm = normalize_key_sequence_str(raw)
            if norm and norm not in normalized_list:
                normalized_list.append(norm)

        # 检查是否与其他动作现有的快捷键冲突
        conflicts: list[tuple[str, str, str]] = []  # (other_action_id, other_label, norm_key)
        for cand_key in normalized_list:
            for other_id, other_keys in self._working_shortcuts.items():
                if other_id == action_id:
                    continue
                other_norms = [normalize_key_sequence_str(k) for k in other_keys]
                if cand_key in other_norms:
                    spec = SHORTCUT_SPEC_MAP.get(other_id)
                    other_lbl = spec.label_zh if spec else other_id
                    conflicts.append((other_id, other_lbl, cand_key))

        if conflicts and not auto_resolve_conflict:
            conflict_desc = "\n".join(
                f"• 按键「{k}」已被「{lbl}」占用" for _, lbl, k in conflicts
            )
            ans = QMessageBox.question(
                self,
                "快捷键冲突提示",
                f"检测到以下快捷键冲突：\n\n{conflict_desc}\n\n是否将其从原功能解绑并分配给当前功能？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return False

        # 从冲突的旧动作中移除被抢占的按键
        for other_id, _, conflict_key in conflicts:
            self._working_shortcuts[other_id] = [
                k
                for k in self._working_shortcuts.get(other_id, [])
                if normalize_key_sequence_str(k) != conflict_key
            ]

        self._working_shortcuts[action_id] = normalized_list
        self._refresh_all_shortcut_table_cells()
        return True

    def _apply_recorded_shortcut(self) -> None:
        sel = self._selected_action_row_and_id()
        if sel is None:
            return
        _, action_id = sel
        k1 = self._seq_primary.keySequence().toString(
            QKeySequence.SequenceFormat.PortableText
        )
        k2 = self._seq_secondary.keySequence().toString(
            QKeySequence.SequenceFormat.PortableText
        )
        candidates = [k for k in (k1, k2) if k]
        self.set_shortcut_for_action(action_id, candidates)

    def _clear_selected_shortcut(self) -> None:
        sel = self._selected_action_row_and_id()
        if sel is None:
            return
        _, action_id = sel
        self._seq_primary.clear()
        self._seq_secondary.clear()
        self.set_shortcut_for_action(action_id, [], auto_resolve_conflict=True)

    def _reset_selected_shortcut(self) -> None:
        sel = self._selected_action_row_and_id()
        if sel is None:
            return
        _, action_id = sel
        spec = SHORTCUT_SPEC_MAP.get(action_id)
        if spec is None:
            return
        if self.set_shortcut_for_action(action_id, list(spec.default_keys)):
            self._on_shortcut_row_selected()

    def _reset_all_shortcuts_to_default(self) -> None:
        for spec in DEFAULT_SHORTCUT_SPECS:
            self._working_shortcuts[spec.action_id] = list(spec.default_keys)
        self._refresh_all_shortcut_table_cells()
        self._on_shortcut_row_selected()

    def _refresh_all_shortcut_table_cells(self) -> None:
        for row in range(self._tbl_shortcuts.rowCount()):
            act_item = self._tbl_shortcuts.item(row, 0)
            curr_item = self._tbl_shortcuts.item(row, 1)
            if act_item is None or curr_item is None:
                continue
            aid = str(act_item.data(Qt.ItemDataRole.UserRole))
            keys = self._working_shortcuts.get(aid, [])
            curr_item.setText(" / ".join(keys) if keys else "（未绑定）")

    def _filter_shortcut_rows(self, keyword: str) -> None:
        kw = keyword.strip().casefold()
        for row in range(self._tbl_shortcuts.rowCount()):
            if not kw:
                self._tbl_shortcuts.setRowHidden(row, False)
                continue
            t0 = (self._tbl_shortcuts.item(row, 0).text() if self._tbl_shortcuts.item(row, 0) else "").casefold()
            t1 = (self._tbl_shortcuts.item(row, 1).text() if self._tbl_shortcuts.item(row, 1) else "").casefold()
            t2 = (self._tbl_shortcuts.item(row, 2).text() if self._tbl_shortcuts.item(row, 2) else "").casefold()
            matched = kw in t0 or kw in t1 or kw in t2
            self._tbl_shortcuts.setRowHidden(row, not matched)

    # -------------------- 文件关联操作 --------------------

    def _set_assoc_checkboxes(self, target_exts: set[str]) -> None:
        for ext, chk in self._assoc_checkboxes.items():
            chk.setChecked(ext in target_exts)

    def _on_register_assoc_clicked(self) -> None:
        selected = [
            ext for ext, chk in self._assoc_checkboxes.items() if chk.isChecked()
        ]
        if not selected:
            QMessageBox.warning(self, "未选择格式", "请至少勾选一种需要关联的图片扩展名。")
            return
        try:
            registered = self._assoc_mgr.register_extensions(selected)
            self._refresh_assoc_status_label()
            QMessageBox.information(
                self,
                "文件关联成功",
                f"已成功将 {len(registered)} 种图片格式注册到当前用户“打开方式”列表中（HKCU）！\n"
                "现在您可以在资源管理器右键图片 -> 打开方式 中选择“KanTu 看图器”。",
            )
        except OSError as exc:
            QMessageBox.critical(self, "注册表写入失败", f"注册文件关联时出错：{exc}")

    def _on_unregister_assoc_clicked(self) -> None:
        try:
            self._assoc_mgr.unregister_all()
            self._refresh_assoc_status_label()
            QMessageBox.information(
                self,
                "已取消文件关联",
                "已从当前用户注册表清理全部 KanTu 文件关联项。",
            )
        except OSError as exc:
            QMessageBox.critical(self, "清理注册表失败", f"取消文件关联时出错：{exc}")

    def _open_windows_default_apps(self) -> None:
        if sys.platform == "win32":
            try:
                os.startfile("ms-settings:defaultapps")  # type: ignore[attr-defined]
            except OSError:
                pass

    def _refresh_assoc_status_label(self) -> None:
        if self._assoc_mgr.is_registered():
            exts = self._assoc_mgr.get_registered_extensions()
            self._lbl_assoc_status.setText(
                f"✅ 当前状态：已在当前用户注册表注册（共关联 {len(exts)} 种格式）"
            )
        else:
            self._lbl_assoc_status.setText("⚪ 当前状态：尚未注册系统文件关联")
