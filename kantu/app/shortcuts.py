"""快捷键注册表与绑定管理器。

集中维护所有操作 ID、中文说明及默认按键序列，支持一个动作绑定多个快捷键（如 ← 与 PageUp），
并在阶段四设置对话框中提供可视化按键录制、冲突检测与恢复默认功能。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QWidget

from kantu.app.config import AppConfig


@dataclass(frozen=True, slots=True)
class ShortcutSpec:
    """单个快捷键动作的元信息定义。"""

    action_id: str
    label_zh: str
    default_keys: tuple[str, ...]


# 全局常量规格表（只读元数据，全部可在设置对话框中可视化修改）
DEFAULT_SHORTCUT_SPECS: Final[tuple[ShortcutSpec, ...]] = (
    ShortcutSpec("file.open", "打开文件", ("Ctrl+O",)),
    ShortcutSpec("file.open_folder", "打开文件夹", ("Ctrl+Shift+O",)),
    ShortcutSpec("nav.prev", "上一张图片", ("Left", "PageUp")),
    ShortcutSpec("nav.next", "下一张图片", ("Right", "PageDown")),
    ShortcutSpec("nav.first", "第一张图片", ("Home",)),
    ShortcutSpec("nav.last", "最后一张图片", ("End",)),
    ShortcutSpec("nav.prev_folder", "上一个文件夹", ("Ctrl+PageUp",)),
    ShortcutSpec("nav.next_folder", "下一个文件夹", ("Ctrl+PageDown",)),
    ShortcutSpec("view.fullscreen", "全屏 / 退出全屏", ("Return", "Enter", "F11")),
    ShortcutSpec("view.mini_mode", "无边框迷你模式", ("Alt+Return", "Alt+Enter")),
    ShortcutSpec("view.always_on_top", "窗口始终置顶", ("Ctrl+T",)),
    ShortcutSpec("view.exit_or_close", "退出全屏 / 关闭窗口", ("Esc",)),
    ShortcutSpec("zoom.in", "放大画面", ("+", "=", "Ctrl++", "Ctrl+=")),
    ShortcutSpec("zoom.out", "缩小画面", ("-", "Ctrl+-")),
    ShortcutSpec("zoom.original", "原始大小 100%", ("1", "Ctrl+1")),
    ShortcutSpec("zoom.fit", "适应窗口 / 仅缩小大图", ("0", "Ctrl+0")),
    ShortcutSpec("rotate.left", "向左旋转 90°", ("Ctrl+Left",)),
    ShortcutSpec("rotate.right", "向右旋转 90°", ("Ctrl+Right",)),
    ShortcutSpec("rotate.flip_h", "水平翻转", ("H",)),
    ShortcutSpec("rotate.flip_v", "垂直翻转", ("V",)),
    ShortcutSpec("slideshow.toggle", "开始 / 暂停幻灯片", ("Space",)),
    ShortcutSpec("view.osd_info", "画面简要信息 OSD", ("Tab",)),
    ShortcutSpec("view.checkerboard", "切换透明棋盘格背景", ("Alt+B",)),
    ShortcutSpec("view.dual_page", "双页并排漫画模式", ("D",)),
    ShortcutSpec("view.manga_direction", "双页阅读方向（左→右 / 右→左）", ("Shift+D",)),
    ShortcutSpec("nav.single_step_prev", "双页模式下单页后退（跨页对齐）", ("Shift+Left",)),
    ShortcutSpec("nav.single_step_next", "双页模式下单页前进（跨页对齐）", ("Shift+Right",)),
    ShortcutSpec("view.loupe_toggle", "锁定/关闭局部放大镜（按住 Z 临时开启）", ("Shift+Z",)),
    ShortcutSpec("view.pixel_hud", "显示/隐藏光标像素坐标与色值", ("C",)),
    ShortcutSpec("view.copy_pixel_hex", "复制光标处像素 #HEX 颜色值", ("Alt+C",)),
    ShortcutSpec("view.ab_compare", "双图同步缩放平移 AB 细节对比", ("B",)),
    ShortcutSpec("view.ab_pin_ref", "锁定/解锁当前图为 AB 对比基准图 A", ("Shift+B",)),
    ShortcutSpec("view.icc_toggle", "开启/关闭 ICC 广色域色彩管理", ("Alt+I",)),
    ShortcutSpec("pair.toggle_mode", "开启/关闭 RAW+JPG 同名成对联动", ("Alt+G",)),
    ShortcutSpec("pair.swap_member", "成对模式下原地切换 RAW ↔ JPG", ("G",)),
    ShortcutSpec("rating.toggle_pick", "快速标记/取消精选星标 (★)", ("M",)),
    ShortcutSpec("rating.clear", "清除当前图片星级 (0 星)", ("Alt+0",)),
    ShortcutSpec("rating.rate_1", "评为 1 星 (★)", ("Ctrl+Shift+1",)),
    ShortcutSpec("rating.rate_2", "评为 2 星 (★★)", ("Ctrl+Shift+2",)),
    ShortcutSpec("rating.rate_3", "评为 3 星 (★★★)", ("Ctrl+Shift+3",)),
    ShortcutSpec("rating.rate_4", "评为 4 星 (★★★★)", ("Ctrl+Shift+4",)),
    ShortcutSpec("rating.rate_5", "评为 5 星 (★★★★★)", ("Ctrl+Shift+5",)),
    ShortcutSpec("media.play_pause", "动图暂停 / 播放", ("P",)),
    ShortcutSpec("media.prev_frame", "动图上一帧 / TIFF 上一页", ("[",)),
    ShortcutSpec("media.next_frame", "动图下一帧 / TIFF 下一页", ("]",)),
    ShortcutSpec("panel.folder_tree", "显示/隐藏文件目录树", ("F5",)),
    ShortcutSpec("panel.playlist", "显示/隐藏右侧面板", ("F6",)),
    ShortcutSpec("panel.info", "打开 EXIF 信息标签页", ("I",)),
    ShortcutSpec("panel.thumbnails", "显示/隐藏底部缩略图条", ("F7",)),
    ShortcutSpec("file.delete", "删除到回收站", ("Delete",)),
    ShortcutSpec("file.rename", "重命名当前文件", ("F2",)),
    ShortcutSpec("file.copy_to", "复制文件到...", ("Ctrl+Shift+V",)),
    ShortcutSpec("file.move_to", "移动文件到...", ("Ctrl+M",)),
    ShortcutSpec("file.save_rotated_as", "将旋转/翻转视图另存为...", ("Ctrl+S",)),
    ShortcutSpec("file.copy_image", "复制图片到剪贴板", ("Ctrl+C",)),
    ShortcutSpec("file.copy_path", "复制文件路径", ("Ctrl+Shift+C",)),
    ShortcutSpec("sort_slot.1", "快速分拣槽位 1", ("Alt+1",)),
    ShortcutSpec("sort_slot.2", "快速分拣槽位 2", ("Alt+2",)),
    ShortcutSpec("sort_slot.3", "快速分拣槽位 3", ("Alt+3",)),
    ShortcutSpec("sort_slot.4", "快速分拣槽位 4", ("Alt+4",)),
    ShortcutSpec("sort_slot.5", "快速分拣槽位 5", ("Alt+5",)),
    ShortcutSpec("sort_slot.6", "快速分拣槽位 6", ("Alt+6",)),
    ShortcutSpec("sort_slot.7", "快速分拣槽位 7", ("Alt+7",)),
    ShortcutSpec("sort_slot.8", "快速分拣槽位 8", ("Alt+8",)),
    ShortcutSpec("sort_slot.9", "快速分拣槽位 9", ("Alt+9",)),
    ShortcutSpec("app.settings", "打开设置对话框", ("Ctrl+,", "F10")),
)

SHORTCUT_SPEC_MAP: Final[dict[str, ShortcutSpec]] = {
    spec.action_id: spec for spec in DEFAULT_SHORTCUT_SPECS
}


def normalize_key_sequence_str(raw_key: str) -> str:
    """将按键字符串标准化为 Qt PortableText 格式，便于冲突比对。"""
    cleaned = raw_key.strip()
    if not cleaned:
        return ""
    seq = QKeySequence(cleaned)
    if seq.isEmpty():
        return ""
    return seq.toString(QKeySequence.SequenceFormat.PortableText)


class ShortcutManager:
    """窗口级快捷键绑定管理器。"""

    def __init__(self, host_widget: QWidget, config: AppConfig) -> None:
        self._host = host_widget
        self._config = config
        self._callbacks: dict[str, Callable[[], object]] = {}
        self._active_shortcuts: list[QShortcut] = []

    def get_keys(self, action_id: str) -> list[str]:
        """获取指定动作当前生效的按键序列列表（优先读取用户配置）。"""
        if action_id in self._config.shortcuts:
            return list(self._config.shortcuts[action_id])
        spec = SHORTCUT_SPEC_MAP.get(action_id)
        return list(spec.default_keys) if spec else []

    def primary_key_text(self, action_id: str) -> str:
        """返回指定动作的首选快捷键显示文本（用于菜单或提示）。"""
        keys = [k for k in self.get_keys(action_id) if k.strip()]
        return keys[0] if keys else ""

    def all_keys_display_text(self, action_id: str) -> str:
        """返回逗号拼接的全部快捷键文本（用于设置界面列表展示）。"""
        keys = [k.strip() for k in self.get_keys(action_id) if k.strip()]
        return " / ".join(keys)

    def register(self, action_id: str, callback: Callable[[], object]) -> None:
        """注册动作回调并立即绑定快捷键。"""
        self._callbacks[action_id] = callback
        self._bind_action(action_id, callback)

    def rebuild_all(self) -> None:
        """在用户修改快捷键配置后，销毁旧 QShortcut 并按最新配置重新绑定。"""
        self.clear_bindings()
        for action_id, callback in self._callbacks.items():
            self._bind_action(action_id, callback)

    def clear_bindings(self) -> None:
        """清理已创建的 QShortcut 实例。"""
        for sc in self._active_shortcuts:
            sc.setEnabled(False)
            sc.setParent(None)
            sc.deleteLater()
        self._active_shortcuts.clear()

    def _bind_action(self, action_id: str, callback: Callable[[], object]) -> None:
        """将单个动作的所有按键序列绑定到宿主窗口。"""
        seen: set[str] = set()
        for key_str in self.get_keys(action_id):
            norm = normalize_key_sequence_str(key_str)
            if not norm or norm in seen:
                continue
            seen.add(norm)
            seq = QKeySequence(norm)
            if seq.isEmpty():
                continue
            shortcut = QShortcut(seq, self._host)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.activated.connect(callback)
            self._active_shortcuts.append(shortcut)
