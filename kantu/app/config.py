"""应用配置定义与 JSON 持久化管理器。

默认存储路径为 `%APPDATA%\\KanTu\\config.json`，支持测试注入自定义路径。
采用原子文件替换写入（写临时文件后 os.replace），防止异常退出损坏配置。
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Final

MAX_RECENT_ITEMS: Final[int] = 20
MAX_TARGET_DIRS: Final[int] = 12
QUICK_SORT_SLOT_COUNT: Final[int] = 9


class ZoomMode(str, Enum):
    """图片缩放显示模式。"""

    SHRINK_LARGE = "shrink_large"  # 仅缩小大图（默认：小图 100%，大图适应窗口）
    FIT_WINDOW = "fit_window"      # 适应窗口（小图放大，大图缩小）
    FILL_WINDOW = "fill_window"    # 填满窗口（裁切溢出方向）
    FIT_WIDTH = "fit_width"        # 适应宽度
    FIT_HEIGHT = "fit_height"      # 适应高度
    ORIGINAL_100 = "original_100"  # 原始大小 100%
    LOCKED = "locked"              # 锁定缩放比例（切图时保持当前倍率）


class WheelAction(str, Enum):
    """鼠标滚轮默认行为（注：Ctrl+滚轮始终为缩放）。"""

    NAVIGATE = "navigate"  # 切换上一张 / 下一张
    ZOOM = "zoom"          # 以鼠标位置为中心缩放


class LoopMode(str, Enum):
    """浏览到首尾边界时的行为策略。"""

    LOOP = "loop"                # 循环到第一张 / 最后一张
    STOP = "stop"                # 停止在边界
    NEXT_FOLDER = "next_folder"  # 跳到相邻文件夹


class TransparentBgMode(str, Enum):
    """透明通道图片（PNG/WebP/SVG/ICO 等）底色显示方式。"""

    CHECKERBOARD = "checkerboard"  # 棋盘格背景
    SOLID = "solid"                # 纯色背景（使用画布背景色）


class RawDisplayMode(str, Enum):
    """相机 RAW 文件显示解码方式。"""

    LIBRAW = "libraw"      # 真实 RAW 解码（默认：LibRaw postprocess 还原传感器原始观感）
    EMBEDDED = "embedded"  # 相机内嵌预览（最快：直接显示机内照片风格 JPEG 预览）


class RawWhiteBalance(str, Enum):
    """LibRaw 真实解码时的白平衡策略。"""

    CAMERA = "camera"  # 相机白平衡（默认：使用拍摄时记录的白平衡系数）
    AUTO = "auto"      # 自动白平衡（由 LibRaw 基于全图统计自动计算）


class SortField(str, Enum):
    """播放列表排序字段。"""

    NAME = "name"      # 文件名自然排序（2.jpg < 10.jpg）
    MTIME = "mtime"    # 修改时间
    CTIME = "ctime"    # 创建时间
    SIZE = "size"      # 文件大小
    EXT = "ext"        # 文件扩展名类型
    RATING = "rating"  # 星级评分（高星优先或低星优先）
    RANDOM = "random"  # 随机排序


@dataclass
class QuickSortSlot:
    """数字快捷键快速分拣槽位配置（1~9 号槽位）。"""

    folder: str = ""
    action: str = "copy"  # "copy"（复制到）或 "move"（移动到）


def _default_quick_sort_slots() -> list[QuickSortSlot]:
    return [QuickSortSlot() for _ in range(QUICK_SORT_SLOT_COUNT)]


@dataclass
class AppConfig:
    """KanTu 全局配置数据模型（通过实例传递，不使用全局变量）。"""

    # 常规
    language: str = "zh_CN"
    theme: str = "dark"
    single_instance: bool = True
    esc_closes_window: bool = True
    always_on_top: bool = False
    confirm_delete: bool = True

    # 浏览与缩放
    zoom_mode: ZoomMode = ZoomMode.SHRINK_LARGE
    locked_zoom_factor: float = 1.0
    wheel_action: WheelAction = WheelAction.NAVIGATE
    loop_mode: LoopMode = LoopMode.LOOP
    sort_field: SortField = SortField.NAME
    sort_ascending: bool = True
    include_subfolders: bool = False

    # 显示与 OSD
    background_color: str = "#141414"
    transparent_bg: TransparentBgMode = TransparentBgMode.CHECKERBOARD
    smooth_scaling: bool = True
    control_bar_autohide: bool = True
    show_info_osd: bool = False
    dual_page_mode: bool = False
    manga_right_to_left: bool = False
    auto_single_wide_page: bool = True
    show_pixel_hud: bool = False
    loupe_zoom: float = 4.0

    # 相机 RAW 解码、ICC 色彩管理、RAW+JPG 成对与标星侧车策略
    raw_display_mode: RawDisplayMode = RawDisplayMode.LIBRAW
    raw_white_balance: RawWhiteBalance = RawWhiteBalance.CAMERA
    raw_auto_bright: bool = True           # True -> LibRaw no_auto_bright=False（默认开启，观感贴近 Windows 照片）
    raw_thumbnail_use_libraw: bool = False # 默认 False（缩略图使用内嵌预览提速），开启后缩略图也走 LibRaw 真实解码
    icc_color_management: bool = True      # 默认开启：后台自动将 Display P3 / AdobeRGB / CMYK ICC 转至 sRGB 显示
    pair_raw_jpeg: bool = False            # RAW+JPG 同名成对折叠与联动删除/重命名/分拣（快捷键 Alt+G 开关，G 切换）
    pair_prefer_raw: bool = False          # 成对模式下默认主显文件：False=优先显示 JPG（最快），True=优先显示 RAW
    sync_xmp_sidecar: bool = False         # 标星时同步读写标准 .xmp 侧车文件（兼容 Lightroom / Bridge，绝不改原图）

    # 幻灯片配置
    slideshow_interval_sec: float = 3.0
    slideshow_random: bool = False
    slideshow_loop: bool = True
    slideshow_fade: bool = True

    # 性能、内存缓存与缩略图磁盘缓存
    cache_limit_mb: int = 512
    preload_count: int = 2
    thumbnail_size: int = 120
    thumbnail_cache_dir: str = ""
    thumbnail_cache_limit_mb: int = 512

    # 面板显隐、右侧活动标签页（0=播放列表, 1=信息面板）与分割条布局状态
    show_folder_tree: bool = True
    show_playlist_panel: bool = True
    right_panel_tab: int = 0
    show_thumbnail_strip: bool = True
    h_splitter_sizes: list[int] = field(default_factory=lambda: [230, 740, 270])
    v_splitter_sizes: list[int] = field(default_factory=lambda: [660, 120])

    # 窗口、最近打开、收藏夹书签、常用复制/移动目标目录与快速分拣槽位
    last_open_dir: str = ""
    window_geometry_b64: str = ""
    recent_paths: list[str] = field(default_factory=list)
    bookmarks: list[str] = field(default_factory=list)
    recent_target_dirs: list[str] = field(default_factory=list)
    quick_sort_slots: list[QuickSortSlot] = field(default_factory=_default_quick_sort_slots)

    # 用户自定义快捷键覆盖表：action_id -> 按键序列列表
    shortcuts: dict[str, list[str]] = field(default_factory=dict)

    def add_recent_path(self, target_path: str | Path) -> None:
        """将新打开的文件或文件夹置顶加入最近列表（去重，上限 20 条）。"""
        normalized = str(Path(target_path))
        norm_cmp = os.path.normcase(os.path.normpath(normalized))
        filtered = [
            p for p in self.recent_paths
            if os.path.normcase(os.path.normpath(p)) != norm_cmp
        ]
        filtered.insert(0, normalized)
        self.recent_paths = filtered[:MAX_RECENT_ITEMS]

    def clear_recent_paths(self) -> None:
        """清空最近打开记录。"""
        self.recent_paths.clear()

    def add_recent_target_dir(self, folder_path: str | Path) -> None:
        """记录最近使用过的“复制到/移动到”目标文件夹（去重并置顶，上限 12 条）。"""
        normalized = str(Path(folder_path))
        norm_cmp = os.path.normcase(os.path.normpath(normalized))
        filtered = [
            p for p in self.recent_target_dirs
            if os.path.normcase(os.path.normpath(p)) != norm_cmp
        ]
        filtered.insert(0, normalized)
        self.recent_target_dirs = filtered[:MAX_TARGET_DIRS]

    def is_bookmarked(self, folder_path: str | Path) -> bool:
        """检查文件夹是否已在收藏夹中。"""
        norm_cmp = os.path.normcase(os.path.normpath(str(folder_path)))
        return any(
            os.path.normcase(os.path.normpath(p)) == norm_cmp
            for p in self.bookmarks
        )

    def add_bookmark(self, folder_path: str | Path) -> bool:
        """添加书签文件夹，已存在返回 False，新增成功返回 True。"""
        normalized = str(Path(folder_path))
        if self.is_bookmarked(normalized):
            return False
        self.bookmarks.append(normalized)
        return True

    def remove_bookmark(self, folder_path: str | Path) -> bool:
        """移除书签文件夹，成功移除返回 True。"""
        norm_cmp = os.path.normcase(os.path.normpath(str(folder_path)))
        before = len(self.bookmarks)
        self.bookmarks = [
            p for p in self.bookmarks
            if os.path.normcase(os.path.normpath(p)) != norm_cmp
        ]
        return len(self.bookmarks) < before


def get_default_config_path() -> Path:
    """返回标准配置路径 `%APPDATA%\\KanTu\\config.json`。"""
    appdata = os.environ.get("APPDATA")
    if appdata:
        base_dir = Path(appdata) / "KanTu"
    else:
        base_dir = Path.home() / ".config" / "KanTu"
    return base_dir / "config.json"


def get_default_ratings_path() -> Path:
    """返回默认星级与精选标记持久化路径 `%APPDATA%\\KanTu\\ratings.json`。"""
    return get_default_config_path().with_name("ratings.json")


def get_default_thumbnail_cache_dir() -> Path:
    """返回默认缩略图磁盘缓存目录 `%LOCALAPPDATA%\\KanTu\\thumbnails`。"""
    local_appdata = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    if local_appdata:
        return Path(local_appdata) / "KanTu" / "thumbnails"
    return Path.home() / ".cache" / "KanTu" / "thumbnails"


def _parse_enum(enum_cls: type[Enum], raw_value: Any, default: Any) -> Any:
    """安全解析枚举值，遇到非法配置项时回退默认值。"""
    try:
        return enum_cls(raw_value)
    except (ValueError, TypeError):
        return default


def _parse_int_list(raw_value: Any, expected_len: int, default: list[int]) -> list[int]:
    """安全解析整数尺寸列表（用于恢复 QSplitter 尺寸比例）。"""
    if not isinstance(raw_value, list) or len(raw_value) != expected_len:
        return list(default)
    parsed: list[int] = []
    for item in raw_value:
        if not isinstance(item, int) or item < 0:
            return list(default)
        parsed.append(item)
    return parsed if sum(parsed) > 0 else list(default)


def _parse_str_list(raw_value: Any, max_len: int = 200) -> list[str]:
    """安全解析字符串列表。"""
    if not isinstance(raw_value, list):
        return []
    result: list[str] = []
    for item in raw_value:
        if isinstance(item, str) and item.strip():
            result.append(item.strip())
            if len(result) >= max_len:
                break
    return result


def _parse_quick_sort_slots(raw_value: Any) -> list[QuickSortSlot]:
    """安全解析 9 个快速分拣槽位配置。"""
    slots = _default_quick_sort_slots()
    if not isinstance(raw_value, list):
        return slots
    for idx in range(min(len(raw_value), QUICK_SORT_SLOT_COUNT)):
        item = raw_value[idx]
        if isinstance(item, dict):
            folder = str(item.get("folder", "")).strip()
            act = str(item.get("action", "copy")).strip().lower()
            if act not in ("copy", "move"):
                act = "copy"
            slots[idx] = QuickSortSlot(folder=folder, action=act)
    return slots


class ConfigManager:
    """配置读写管理器。"""

    def __init__(self, config_path: Path | None = None) -> None:
        self._path: Path = config_path or get_default_config_path()
        self._config: AppConfig = AppConfig()

    @property
    def path(self) -> Path:
        """配置文件路径。"""
        return self._path

    @property
    def config(self) -> AppConfig:
        """当前内存中的配置实例。"""
        return self._config

    def load(self) -> AppConfig:
        """从磁盘加载配置；若文件不存在或损坏则平滑回退到默认配置。"""
        if not self._path.is_file():
            self._config = AppConfig()
            return self._config

        try:
            raw_text = self._path.read_text(encoding="utf-8")
            data: dict[str, Any] = json.loads(raw_text)
            if not isinstance(data, dict):
                raise ValueError("配置文件根节点不是 JSON 对象")
        except (OSError, ValueError, json.JSONDecodeError):
            self._config = AppConfig()
            return self._config

        defaults = AppConfig()
        raw_shortcuts = data.get("shortcuts", {})
        clean_shortcuts: dict[str, list[str]] = {}
        if isinstance(raw_shortcuts, dict):
            for k, v in raw_shortcuts.items():
                if isinstance(k, str) and isinstance(v, list):
                    clean_shortcuts[k] = [str(item) for item in v if isinstance(item, str)]

        cache_mb = data.get("cache_limit_mb", defaults.cache_limit_mb)
        if not isinstance(cache_mb, int):
            cache_mb = defaults.cache_limit_mb
        cache_mb = max(64, min(8192, cache_mb))

        preload_cnt = data.get("preload_count", defaults.preload_count)
        if not isinstance(preload_cnt, int):
            preload_cnt = defaults.preload_count
        preload_cnt = max(0, min(10, preload_cnt))

        thumb_size = data.get("thumbnail_size", defaults.thumbnail_size)
        if not isinstance(thumb_size, int):
            thumb_size = defaults.thumbnail_size
        thumb_size = max(64, min(320, thumb_size))

        thumb_cache_mb = data.get(
            "thumbnail_cache_limit_mb", defaults.thumbnail_cache_limit_mb
        )
        if not isinstance(thumb_cache_mb, int):
            thumb_cache_mb = defaults.thumbnail_cache_limit_mb
        thumb_cache_mb = max(64, min(16384, thumb_cache_mb))

        locked_zoom = data.get("locked_zoom_factor", defaults.locked_zoom_factor)
        try:
            locked_zoom_f = max(0.01, min(64.0, float(locked_zoom)))
        except (TypeError, ValueError):
            locked_zoom_f = 1.0

        slide_sec = data.get("slideshow_interval_sec", defaults.slideshow_interval_sec)
        try:
            slide_sec_f = max(0.5, min(60.0, float(slide_sec)))
        except (TypeError, ValueError):
            slide_sec_f = 3.0

        loupe_z = data.get("loupe_zoom", defaults.loupe_zoom)
        try:
            loupe_z_f = max(2.0, min(16.0, float(loupe_z)))
        except (TypeError, ValueError):
            loupe_z_f = 4.0

        right_tab = data.get("right_panel_tab", defaults.right_panel_tab)
        if not isinstance(right_tab, int) or right_tab not in (0, 1):
            right_tab = 0

        theme_val = str(data.get("theme", defaults.theme))
        if theme_val not in ("dark", "light"):
            theme_val = defaults.theme

        lang_val = str(data.get("language", defaults.language))
        if lang_val not in ("zh_CN", "en_US"):
            lang_val = defaults.language

        self._config = AppConfig(
            language=lang_val,
            theme=theme_val,
            single_instance=bool(data.get("single_instance", defaults.single_instance)),
            esc_closes_window=bool(data.get("esc_closes_window", defaults.esc_closes_window)),
            always_on_top=bool(data.get("always_on_top", defaults.always_on_top)),
            confirm_delete=bool(data.get("confirm_delete", defaults.confirm_delete)),
            zoom_mode=_parse_enum(ZoomMode, data.get("zoom_mode"), defaults.zoom_mode),
            locked_zoom_factor=locked_zoom_f,
            wheel_action=_parse_enum(WheelAction, data.get("wheel_action"), defaults.wheel_action),
            loop_mode=_parse_enum(LoopMode, data.get("loop_mode"), defaults.loop_mode),
            sort_field=_parse_enum(SortField, data.get("sort_field"), defaults.sort_field),
            sort_ascending=bool(data.get("sort_ascending", defaults.sort_ascending)),
            include_subfolders=bool(data.get("include_subfolders", defaults.include_subfolders)),
            background_color=str(data.get("background_color", defaults.background_color)),
            transparent_bg=_parse_enum(
                TransparentBgMode, data.get("transparent_bg"), defaults.transparent_bg
            ),
            smooth_scaling=bool(data.get("smooth_scaling", defaults.smooth_scaling)),
            control_bar_autohide=bool(
                data.get("control_bar_autohide", defaults.control_bar_autohide)
            ),
            show_info_osd=bool(data.get("show_info_osd", defaults.show_info_osd)),
            dual_page_mode=bool(data.get("dual_page_mode", defaults.dual_page_mode)),
            manga_right_to_left=bool(
                data.get("manga_right_to_left", defaults.manga_right_to_left)
            ),
            auto_single_wide_page=bool(
                data.get("auto_single_wide_page", defaults.auto_single_wide_page)
            ),
            show_pixel_hud=bool(data.get("show_pixel_hud", defaults.show_pixel_hud)),
            loupe_zoom=loupe_z_f,
            raw_display_mode=_parse_enum(
                RawDisplayMode, data.get("raw_display_mode"), defaults.raw_display_mode
            ),
            raw_white_balance=_parse_enum(
                RawWhiteBalance, data.get("raw_white_balance"), defaults.raw_white_balance
            ),
            raw_auto_bright=bool(data.get("raw_auto_bright", defaults.raw_auto_bright)),
            raw_thumbnail_use_libraw=bool(
                data.get("raw_thumbnail_use_libraw", defaults.raw_thumbnail_use_libraw)
            ),
            icc_color_management=bool(
                data.get("icc_color_management", defaults.icc_color_management)
            ),
            pair_raw_jpeg=bool(data.get("pair_raw_jpeg", defaults.pair_raw_jpeg)),
            pair_prefer_raw=bool(data.get("pair_prefer_raw", defaults.pair_prefer_raw)),
            sync_xmp_sidecar=bool(
                data.get("sync_xmp_sidecar", defaults.sync_xmp_sidecar)
            ),
            slideshow_interval_sec=slide_sec_f,
            slideshow_random=bool(
                data.get("slideshow_random", defaults.slideshow_random)
            ),
            slideshow_loop=bool(data.get("slideshow_loop", defaults.slideshow_loop)),
            slideshow_fade=bool(data.get("slideshow_fade", defaults.slideshow_fade)),
            cache_limit_mb=cache_mb,
            preload_count=preload_cnt,
            thumbnail_size=thumb_size,
            thumbnail_cache_dir=str(
                data.get("thumbnail_cache_dir", defaults.thumbnail_cache_dir)
            ),
            thumbnail_cache_limit_mb=thumb_cache_mb,
            show_folder_tree=bool(data.get("show_folder_tree", defaults.show_folder_tree)),
            show_playlist_panel=bool(
                data.get("show_playlist_panel", defaults.show_playlist_panel)
            ),
            right_panel_tab=right_tab,
            show_thumbnail_strip=bool(
                data.get("show_thumbnail_strip", defaults.show_thumbnail_strip)
            ),
            h_splitter_sizes=_parse_int_list(
                data.get("h_splitter_sizes"), 3, defaults.h_splitter_sizes
            ),
            v_splitter_sizes=_parse_int_list(
                data.get("v_splitter_sizes"), 2, defaults.v_splitter_sizes
            ),
            last_open_dir=str(data.get("last_open_dir", defaults.last_open_dir)),
            window_geometry_b64=str(
                data.get("window_geometry_b64", defaults.window_geometry_b64)
            ),
            recent_paths=_parse_str_list(data.get("recent_paths"), MAX_RECENT_ITEMS),
            bookmarks=_parse_str_list(data.get("bookmarks"), 200),
            recent_target_dirs=_parse_str_list(
                data.get("recent_target_dirs"), MAX_TARGET_DIRS
            ),
            quick_sort_slots=_parse_quick_sort_slots(data.get("quick_sort_slots")),
            shortcuts=clean_shortcuts,
        )
        return self._config

    def save(self) -> bool:
        """将当前配置原子化写入磁盘。成功返回 True，I/O 失败返回 False。"""
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            payload = asdict(self._config)
            for key, val in list(payload.items()):
                if isinstance(val, Enum):
                    payload[key] = val.value
            json_text = json.dumps(payload, ensure_ascii=False, indent=2)
            tmp_path = self._path.with_suffix(".json.tmp")
            tmp_path.write_text(json_text, encoding="utf-8")
            os.replace(tmp_path, self._path)
            return True
        except OSError:
            return False
