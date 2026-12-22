"""轻量级中/英文国际化文案模块。

不使用全局变量，通过 Translator 实例按语言代码查询界面文案，支持阶段四设置面板实时切换语言。
"""

from __future__ import annotations

from typing import Final

SUPPORTED_LANGUAGES: Final[dict[str, str]] = {
    "zh_CN": "简体中文",
    "en_US": "English",
}

_TRANSLATIONS: Final[dict[str, dict[str, str]]] = {
    "zh_CN": {
        "app.title": "KanTu 看图器",
        "welcome.title": "KanTu 看图器",
        "welcome.subtitle": "Ctrl+O 打开图片 · Ctrl+Shift+O 打开文件夹 · 右键唤出完整菜单 · 支持拖放打开",
        "welcome.open_file": "打开图片 (Ctrl+O)",
        "welcome.open_folder": "打开文件夹 (Ctrl+Shift+O)",
        "dialog.open_file": "打开图片或 ZIP/CBZ 漫画包",
        "dialog.open_folder": "打开图片文件夹",
        "dialog.image_filter": "支持的图片与漫画包 ({exts});;所有文件 (*.*)",
        "bar.open_file": "打开图片或 ZIP/CBZ 漫画包 (Ctrl+O)",
        "bar.open_folder": "打开文件夹 (Ctrl+Shift+O)",
        "bar.recent": "最近打开的文件/文件夹",
        "bar.prev": "上一张 (← / PageUp)",
        "bar.next": "下一张 (→ / PageDown)",
        "bar.slideshow": "开始 / 暂停幻灯片 (Space)",
        "bar.rotate_left": "向左旋转 90° (Ctrl+←)",
        "bar.rotate_right": "向右旋转 90° (Ctrl+→)",
        "bar.zoom_out": "缩小 (-)",
        "bar.zoom_in": "放大 (+)",
        "bar.zoom_100": "原始大小 100% (1)",
        "bar.zoom_fit": "适应窗口 / 仅缩小大图 (0)",
        "bar.checkerboard": "切换透明通道背景：棋盘格 / 纯色 (Alt+B)",
        "bar.dual_page": "切换双页并排漫画模式 (D)",
        "bar.loupe": "局部放大镜（按住 Z 或鼠标中键临时显示，点击常驻 Shift+Z）",
        "bar.toggle_tree": "显示/隐藏文件目录树 (F5)",
        "bar.toggle_playlist": "显示/隐藏右侧列表与信息面板 (F6)",
        "bar.toggle_thumbs": "显示/隐藏底部缩略图条 (F7)",
        "bar.settings": "打开设置 (Ctrl+, / F10)",
        "bar.fullscreen": "全屏 / 退出全屏 (Enter / F11)",
        "bar.anim_toggle": "暂停 / 播放动图 (P)",
        "bar.frame_prev": "上一帧 / 上一页 ([)",
        "bar.frame_next": "下一帧 / 下一页 (])",
        "bar.anim_speed": "切换动图倍速",
        "tree.header": "文件目录",
        "tree.section_bookmarks": "收藏夹",
        "tree.section_quick": "常用位置",
        "tree.section_drives": "本地磁盘",
        "tree.desktop": "桌面",
        "tree.pictures": "图片",
        "tree.downloads": "下载",
        "tree.home": "用户目录",
        "tree.bookmark_add": "收藏当前文件夹",
        "tree.bookmark_remove": "取消收藏该文件夹",
        "tree.locate_current": "在目录树中定位当前文件夹",
        "tree.recursive": "包含子文件夹",
        "tree.empty_bookmarks": "（暂无收藏）",
        "playlist.header": "播放列表",
        "playlist.tab_list": "播放列表",
        "playlist.tab_info": "图片信息",
        "playlist.search_placeholder": "搜索文件名关键字...",
        "playlist.ext_all": "全部格式",
        "playlist.sort_name": "文件名（自然）",
        "playlist.sort_mtime": "修改时间",
        "playlist.sort_ctime": "创建时间",
        "playlist.sort_size": "文件大小",
        "playlist.sort_ext": "文件类型",
        "playlist.sort_random": "随机顺序",
        "playlist.sort_asc": "当前升序（点击切换降序）",
        "playlist.sort_desc": "当前降序（点击切换升序）",
        "playlist.count_summary": "共 {shown} / {total} 张",
        "playlist.count_all": "共 {total} 张",
        "info.empty": "尚未打开图片",
        "info.section_basic": "基础属性",
        "info.section_exif": "EXIF 拍摄信息",
        "info.no_exif": "该图片不含相机 EXIF 元数据",
        "info.copy_tip": "双击任意行可复制对应内容",
        "info.decode_source": "显示来源",
        "recent.empty": "（暂无最近打开记录）",
        "recent.clear": "清空最近打开记录",
        "settings.title": "KanTu 设置",
        "status.loading": "正在加载...",
        "status.raw_decoding": "RAW 解码中…",
        "status.raw_full_decoding": "RAW 全尺寸解码中…",
        "status.downsampled": "大图预览（放大按需加载高清区域）",
        "error.load_failed": "无法加载图片",
        "error.corrupted_or_unsupported": "文件已损坏或当前格式不受支持",
        "zoom.shrink_large": "仅缩小大图",
        "zoom.fit_window": "适应窗口",
        "zoom.fill_window": "填满窗口",
        "zoom.fit_width": "适应宽度",
        "zoom.fit_height": "适应高度",
        "zoom.original_100": "原始大小 100%",
        "zoom.locked": "锁定缩放",
    },
    "en_US": {
        "app.title": "KanTu Viewer",
        "welcome.title": "KanTu Image Viewer",
        "welcome.subtitle": "Ctrl+O Open · Ctrl+Shift+O Open Folder · Right-Click Full Menu · Drag & Drop",
        "welcome.open_file": "Open Image (Ctrl+O)",
        "welcome.open_folder": "Open Folder (Ctrl+Shift+O)",
        "dialog.open_file": "Open Image",
        "dialog.open_folder": "Open Image Folder",
        "dialog.image_filter": "Supported Images ({exts});;All Files (*.*)",
        "bar.open_file": "Open Image (Ctrl+O)",
        "bar.open_folder": "Open Folder (Ctrl+Shift+O)",
        "bar.recent": "Recent Files & Folders",
        "bar.prev": "Previous (← / PageUp)",
        "bar.next": "Next (→ / PageDown)",
        "bar.slideshow": "Start / Pause Slideshow (Space)",
        "bar.rotate_left": "Rotate Left 90° (Ctrl+←)",
        "bar.rotate_right": "Rotate Right 90° (Ctrl+→)",
        "bar.zoom_out": "Zoom Out (-)",
        "bar.zoom_in": "Zoom In (+)",
        "bar.zoom_100": "Actual Size 100% (1)",
        "bar.zoom_fit": "Fit Window / Shrink Large (0)",
        "bar.checkerboard": "Toggle Transparency Background: Checkerboard / Solid (Alt+B)",
        "bar.dual_page": "Toggle Dual-Page Manga Mode (D)",
        "bar.loupe": "Magnifier Loupe (Hold Z or Middle-Click, Shift+Z to lock)",
        "bar.toggle_tree": "Show/Hide Folder Tree (F5)",
        "bar.toggle_playlist": "Show/Hide Right Panel (F6)",
        "bar.toggle_thumbs": "Show/Hide Thumbnail Strip (F7)",
        "bar.settings": "Settings (Ctrl+, / F10)",
        "bar.fullscreen": "Toggle Fullscreen (Enter / F11)",
        "bar.anim_toggle": "Play / Pause Animation (P)",
        "bar.frame_prev": "Previous Frame / Page ([)",
        "bar.frame_next": "Next Frame / Page (])",
        "bar.anim_speed": "Cycle Animation Speed",
        "tree.header": "Folders",
        "tree.section_bookmarks": "Bookmarks",
        "tree.section_quick": "Quick Access",
        "tree.section_drives": "Local Drives",
        "tree.desktop": "Desktop",
        "tree.pictures": "Pictures",
        "tree.downloads": "Downloads",
        "tree.home": "Home",
        "tree.bookmark_add": "Bookmark Current Folder",
        "tree.bookmark_remove": "Remove Bookmark",
        "tree.locate_current": "Locate Current Folder",
        "tree.recursive": "Include Subfolders",
        "tree.empty_bookmarks": "(No bookmarks)",
        "playlist.header": "Playlist",
        "playlist.tab_list": "Playlist",
        "playlist.tab_info": "Info / EXIF",
        "playlist.search_placeholder": "Filter by filename...",
        "playlist.ext_all": "All Formats",
        "playlist.sort_name": "Name (Natural)",
        "playlist.sort_mtime": "Modified Time",
        "playlist.sort_ctime": "Created Time",
        "playlist.sort_size": "File Size",
        "playlist.sort_ext": "File Type",
        "playlist.sort_random": "Random",
        "playlist.sort_asc": "Ascending (Click for Descending)",
        "playlist.sort_desc": "Descending (Click for Ascending)",
        "playlist.count_summary": "{shown} / {total} items",
        "playlist.count_all": "{total} items",
        "info.empty": "No image loaded",
        "info.section_basic": "File Properties",
        "info.section_exif": "EXIF Metadata",
        "info.no_exif": "No camera EXIF data found",
        "info.copy_tip": "Double-click any row to copy value",
        "info.decode_source": "Display Source",
        "recent.empty": "(No recent items)",
        "recent.clear": "Clear Recent History",
        "settings.title": "KanTu Settings",
        "status.loading": "Loading...",
        "status.raw_decoding": "Decoding RAW…",
        "status.raw_full_decoding": "Decoding Full-Size RAW…",
        "status.downsampled": "Preview (Zoom in for HD region)",
        "error.load_failed": "Failed to load image",
        "error.corrupted_or_unsupported": "File is corrupted or format is unsupported",
        "zoom.shrink_large": "Shrink Large Only",
        "zoom.fit_window": "Fit to Window",
        "zoom.fill_window": "Fill Window",
        "zoom.fit_width": "Fit Width",
        "zoom.fit_height": "Fit Height",
        "zoom.original_100": "Actual Size 100%",
        "zoom.locked": "Locked Zoom",
    },
}


class Translator:
    """无全局状态的文案翻译器。"""

    def __init__(self, language: str = "zh_CN") -> None:
        self._language = language if language in _TRANSLATIONS else "zh_CN"

    @property
    def language(self) -> str:
        """当前语言代码。"""
        return self._language

    def set_language(self, language: str) -> None:
        """切换当前语言代码。"""
        if language in _TRANSLATIONS:
            self._language = language

    def tr(self, key: str, **kwargs: object) -> str:
        """按 key 获取翻译文本，支持命名占位符格式化。"""
        table = _TRANSLATIONS.get(self._language, _TRANSLATIONS["zh_CN"])
        template = table.get(key) or _TRANSLATIONS["zh_CN"].get(key, key)
        if kwargs:
            return template.format(**kwargs)
        return template
