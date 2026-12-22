"""类 PotPlayer 分级完整右键上下文菜单构建器。

阶段四完整版功能分区：
打开、最近文件、收藏夹、浏览切图、动图/多页控制、幻灯片、视图与窗口、缩放模式与滚轮策略、
无损旋转与翻转、排序与循环策略、面板显隐、完整轻量文件操作（删除到回收站、重命名、复制到/移动到常用目录、
1~9 号数字快捷键快速分拣、复制图片/路径、旋转视图另存为、资源管理器定位、外部程序打开、设为桌面壁纸）、
设置对话框、关于与退出。
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenu

from kantu.app.config import (
    QUICK_SORT_SLOT_COUNT,
    LoopMode,
    RawDisplayMode,
    RawWhiteBalance,
    SortField,
    TransparentBgMode,
    WheelAction,
    ZoomMode,
)
from kantu.core.archive import is_archive_member_path
from kantu.ui.image_view import ANIM_SPEED_PRESETS

if TYPE_CHECKING:
    from kantu.ui.main_window import MainWindow

_SLIDESHOW_INTERVAL_PRESETS: tuple[float, ...] = (0.5, 1.0, 2.0, 3.0, 5.0, 10.0, 15.0, 30.0, 60.0)


def _label_with_key(label: str, key_text: str) -> str:
    """组装菜单文字与右对齐快捷键提示列。"""
    return f"{label}\t{key_text}" if key_text else label


def build_potplayer_context_menu(win: MainWindow) -> QMenu:
    """根据主窗口当前实时状态构建分级右键菜单。"""
    menu = QMenu(win)
    sm = win.shortcut_manager
    cfg = win.app_config
    has_img = win.image_view.has_image
    curr_path = win.playlist.current_path
    is_arch_item = curr_path is not None and is_archive_member_path(curr_path)
    has_file = curr_path is not None and (is_arch_item or curr_path.is_file())
    has_writable_local_file = curr_path is not None and (not is_arch_item) and curr_path.is_file()
    has_list = win.playlist.total_count > 0
    decoded = win.current_decoded

    # ==================== 1. 打开与目录 ====================
    act_open_file = QAction(
        _label_with_key("📂 打开图片 / ZIP·CBZ 漫画包...", sm.primary_key_text("file.open")),
        menu,
    )
    act_open_file.triggered.connect(win.prompt_open_file)
    menu.addAction(act_open_file)

    act_open_dir = QAction(
        _label_with_key("📁 打开文件夹...", sm.primary_key_text("file.open_folder")),
        menu,
    )
    act_open_dir.triggered.connect(win.prompt_open_folder)
    menu.addAction(act_open_dir)

    open_sub = menu.addMenu("打开与目录")

    recent_sub = open_sub.addMenu("最近打开的文件/文件夹")
    if not cfg.recent_paths:
        empty_act = QAction("（暂无最近打开记录）", recent_sub)
        empty_act.setEnabled(False)
        recent_sub.addAction(empty_act)
    else:
        for idx, raw_p in enumerate(cfg.recent_paths, start=1):
            p = Path(raw_p)
            icon_ch = "📁" if p.is_dir() else "🖼"
            act = QAction(f"{idx}. {icon_ch} {p.name or str(p)}  ({p.parent})", recent_sub)
            act.setToolTip(raw_p)
            act.triggered.connect(lambda _c=False, target=p: win.open_path(target))
            recent_sub.addAction(act)
        recent_sub.addSeparator()
        act_clear_recent = QAction("🗑 清空最近打开记录", recent_sub)
        act_clear_recent.triggered.connect(win.clear_recent_history)
        recent_sub.addAction(act_clear_recent)

    bm_sub = open_sub.addMenu("收藏夹（书签文件夹）")
    curr_folder = win.playlist.folder
    if curr_folder is not None and curr_folder.is_dir():
        is_bm = cfg.is_bookmarked(curr_folder)
        act_toggle_bm = QAction(
            "★ 取消收藏当前文件夹" if is_bm else "☆ 收藏当前文件夹",
            bm_sub,
        )
        act_toggle_bm.triggered.connect(lambda: win.toggle_folder_bookmark(curr_folder))
        bm_sub.addAction(act_toggle_bm)
        bm_sub.addSeparator()

    if not cfg.bookmarks:
        no_bm = QAction("（暂无收藏文件夹）", bm_sub)
        no_bm.setEnabled(False)
        bm_sub.addAction(no_bm)
    else:
        for raw_bm in cfg.bookmarks:
            bp = Path(raw_bm)
            act_bm = QAction(f"⭐ {bp.name or str(bp)}  ({bp})", bm_sub)
            act_bm.triggered.connect(lambda _c=False, target=bp: win.open_path(target))
            bm_sub.addAction(act_bm)

    open_sub.addSeparator()
    act_prev_dir = QAction(
        _label_with_key("上一个文件夹", sm.primary_key_text("nav.prev_folder")),
        open_sub,
    )
    act_prev_dir.setEnabled(curr_folder is not None)
    act_prev_dir.triggered.connect(win.open_prev_folder)
    open_sub.addAction(act_prev_dir)

    act_next_dir = QAction(
        _label_with_key("下一个文件夹", sm.primary_key_text("nav.next_folder")),
        open_sub,
    )
    act_next_dir.setEnabled(curr_folder is not None)
    act_next_dir.triggered.connect(win.open_next_folder)
    open_sub.addAction(act_next_dir)

    open_sub.addSeparator()
    act_rec = QAction("包含子文件夹（递归扫描）", open_sub)
    act_rec.setCheckable(True)
    act_rec.setChecked(cfg.include_subfolders)
    act_rec.triggered.connect(win.set_include_subfolders)
    open_sub.addAction(act_rec)

    menu.addSeparator()

    # ==================== 2. 切图与动图/多页控制 ====================
    act_prev = QAction(_label_with_key("◀ 上一张", sm.primary_key_text("nav.prev")), menu)
    act_prev.setEnabled(has_list)
    act_prev.triggered.connect(win.show_prev_image)
    menu.addAction(act_prev)

    act_next = QAction(_label_with_key("▶ 下一张", sm.primary_key_text("nav.next")), menu)
    act_next.setEnabled(has_list)
    act_next.triggered.connect(win.show_next_image)
    menu.addAction(act_next)

    act_first = QAction(_label_with_key("⏮ 第一张", sm.primary_key_text("nav.first")), menu)
    act_first.setEnabled(has_list)
    act_first.triggered.connect(win.show_first_image)
    menu.addAction(act_first)

    act_last = QAction(_label_with_key("⏭ 最后一张", sm.primary_key_text("nav.last")), menu)
    act_last.setEnabled(has_list)
    act_last.triggered.connect(win.show_last_image)
    menu.addAction(act_last)

    is_anim = win.image_view.is_animated
    is_mp = bool(decoded is not None and decoded.is_multipage)
    if is_anim or is_mp:
        media_sub = menu.addMenu("🎬 动图控制" if is_anim else "📑 多页 TIFF 翻页")
        if is_anim:
            play_txt = "⏸ 暂停动图" if win.image_view.is_animation_playing else "▶ 播放动图"
            act_play = QAction(
                _label_with_key(play_txt, sm.primary_key_text("media.play_pause")),
                media_sub,
            )
            act_play.triggered.connect(win.toggle_animation_playback)
            media_sub.addAction(act_play)

        prev_fp_txt = "上一帧" if is_anim else "上一页"
        next_fp_txt = "下一帧" if is_anim else "下一页"
        act_fp_prev = QAction(
            _label_with_key(prev_fp_txt, sm.primary_key_text("media.prev_frame")),
            media_sub,
        )
        act_fp_prev.triggered.connect(lambda: win.step_frame_or_page(-1))
        media_sub.addAction(act_fp_prev)

        act_fp_next = QAction(
            _label_with_key(next_fp_txt, sm.primary_key_text("media.next_frame")),
            media_sub,
        )
        act_fp_next.triggered.connect(lambda: win.step_frame_or_page(1))
        media_sub.addAction(act_fp_next)

        if is_anim:
            speed_sub = media_sub.addMenu("播放倍速")
            curr_spd = win.image_view.animation_speed
            for spd in ANIM_SPEED_PRESETS:
                lbl = f"{spd:g}x (正常)" if abs(spd - 1.0) < 1e-3 else f"{spd:g}x"
                act_spd = QAction(lbl, speed_sub)
                act_spd.setCheckable(True)
                act_spd.setChecked(abs(curr_spd - spd) < 0.02)
                act_spd.triggered.connect(
                    lambda _c=False, s=spd: win.set_animation_speed(s)
                )
                speed_sub.addAction(act_spd)

    # ==================== 3. 幻灯片 ====================
    slide_sub = menu.addMenu("幻灯片")
    slide_lbl = "⏸ 暂停幻灯片" if win.is_slideshow_running else "▶ 开始幻灯片"
    act_slide_toggle = QAction(
        _label_with_key(slide_lbl, sm.primary_key_text("slideshow.toggle")),
        slide_sub,
    )
    act_slide_toggle.setEnabled(has_list)
    act_slide_toggle.triggered.connect(win.toggle_slideshow)
    slide_sub.addAction(act_slide_toggle)

    interval_sub = slide_sub.addMenu(f"切换间隔（当前 {cfg.slideshow_interval_sec:g} 秒）")
    for sec in _SLIDESHOW_INTERVAL_PRESETS:
        act_sec = QAction(f"{sec:g} 秒", interval_sub)
        act_sec.setCheckable(True)
        act_sec.setChecked(abs(cfg.slideshow_interval_sec - sec) < 0.02)
        act_sec.triggered.connect(
            lambda _c=False, val=sec: win.set_slideshow_interval(val)
        )
        interval_sub.addAction(act_sec)
    interval_sub.addSeparator()
    act_custom_sec = QAction("自定义间隔 (0.5~60 秒)...", interval_sub)
    act_custom_sec.triggered.connect(win.prompt_custom_slideshow_interval)
    interval_sub.addAction(act_custom_sec)

    slide_sub.addSeparator()
    act_seq_order = QAction("顺序播放", slide_sub)
    act_seq_order.setCheckable(True)
    act_seq_order.setChecked(not cfg.slideshow_random)
    act_seq_order.triggered.connect(lambda: win.set_slideshow_random(False))
    slide_sub.addAction(act_seq_order)

    act_rnd_order = QAction("随机播放", slide_sub)
    act_rnd_order.setCheckable(True)
    act_rnd_order.setChecked(cfg.slideshow_random)
    act_rnd_order.triggered.connect(lambda: win.set_slideshow_random(True))
    slide_sub.addAction(act_rnd_order)

    slide_sub.addSeparator()
    act_slide_loop = QAction("循环播放", slide_sub)
    act_slide_loop.setCheckable(True)
    act_slide_loop.setChecked(cfg.slideshow_loop)
    act_slide_loop.triggered.connect(win.set_slideshow_loop)
    slide_sub.addAction(act_slide_loop)

    act_slide_fade = QAction("淡入淡出过渡效果", slide_sub)
    act_slide_fade.setCheckable(True)
    act_slide_fade.setChecked(cfg.slideshow_fade)
    act_slide_fade.triggered.connect(win.set_slideshow_fade)
    slide_sub.addAction(act_slide_fade)

    menu.addSeparator()

    # ==================== 4. 视图与窗口 ====================
    view_sub = menu.addMenu("视图与窗口")

    act_fs = QAction(
        _label_with_key("全屏模式", sm.primary_key_text("view.fullscreen")),
        view_sub,
    )
    act_fs.setCheckable(True)
    act_fs.setChecked(win.isFullScreen())
    act_fs.triggered.connect(win.toggle_fullscreen)
    view_sub.addAction(act_fs)

    act_mini = QAction(
        _label_with_key("无边框迷你模式", sm.primary_key_text("view.mini_mode")),
        view_sub,
    )
    act_mini.setCheckable(True)
    act_mini.setChecked(win.is_mini_mode)
    act_mini.triggered.connect(win.toggle_mini_mode)
    view_sub.addAction(act_mini)

    act_top = QAction(
        _label_with_key("窗口始终置顶", sm.primary_key_text("view.always_on_top")),
        view_sub,
    )
    act_top.setCheckable(True)
    act_top.setChecked(cfg.always_on_top)
    act_top.triggered.connect(win.toggle_always_on_top)
    view_sub.addAction(act_top)

    view_sub.addSeparator()
    act_osd = QAction(
        _label_with_key("画面简要信息 (OSD)", sm.primary_key_text("view.osd_info")),
        view_sub,
    )
    act_osd.setCheckable(True)
    act_osd.setChecked(win.osd_overlay.is_info_visible)
    act_osd.triggered.connect(win.toggle_info_osd)
    view_sub.addAction(act_osd)

    # 双页漫画模式与阅读方向
    act_dual = QAction(
        _label_with_key("📖 双页并排漫画模式", sm.primary_key_text("view.dual_page")),
        view_sub,
    )
    act_dual.setCheckable(True)
    act_dual.setChecked(cfg.dual_page_mode)
    act_dual.triggered.connect(win.toggle_dual_page_mode)
    view_sub.addAction(act_dual)

    manga_sub = view_sub.addMenu("双页漫画选项")
    act_ltr = QAction(
        _label_with_key("阅读顺序：从左到右 (1 | 2)", sm.primary_key_text("view.manga_direction")),
        manga_sub,
    )
    act_ltr.setCheckable(True)
    act_ltr.setChecked(not cfg.manga_right_to_left)
    act_ltr.triggered.connect(lambda: win.set_manga_right_to_left(False))
    manga_sub.addAction(act_ltr)

    act_rtl = QAction("阅读顺序：从右到左 · 日漫 (2 | 1)", manga_sub)
    act_rtl.setCheckable(True)
    act_rtl.setChecked(cfg.manga_right_to_left)
    act_rtl.triggered.connect(lambda: win.set_manga_right_to_left(True))
    manga_sub.addAction(act_rtl)

    manga_sub.addSeparator()
    act_auto_wide = QAction("宽幅横图自动单页独占显示", manga_sub)
    act_auto_wide.setCheckable(True)
    act_auto_wide.setChecked(cfg.auto_single_wide_page)
    act_auto_wide.triggered.connect(win.set_auto_single_wide_page)
    manga_sub.addAction(act_auto_wide)

    manga_sub.addSeparator()
    act_step_m1 = QAction(
        _label_with_key("单页后退微调（跨页对齐）", sm.primary_key_text("nav.single_step_prev")),
        manga_sub,
    )
    act_step_m1.setEnabled(has_list)
    act_step_m1.triggered.connect(lambda: win.step_single_page(-1))
    manga_sub.addAction(act_step_m1)

    act_step_p1 = QAction(
        _label_with_key("单页前进微调（跨页对齐）", sm.primary_key_text("nav.single_step_next")),
        manga_sub,
    )
    act_step_p1.setEnabled(has_list)
    act_step_p1.triggered.connect(lambda: win.step_single_page(1))
    manga_sub.addAction(act_step_p1)

    # 局部放大镜与像素坐标拾色
    view_sub.addSeparator()
    act_loupe = QAction(
        _label_with_key(
            "🔍 局部放大镜（按住 Z 或中键临时开启）",
            sm.primary_key_text("view.loupe_toggle"),
        ),
        view_sub,
    )
    act_loupe.setCheckable(True)
    act_loupe.setChecked(win.image_view.is_loupe_locked)
    act_loupe.setEnabled(has_img)
    act_loupe.triggered.connect(win.toggle_loupe_lock)
    view_sub.addAction(act_loupe)

    loupe_mag_sub = view_sub.addMenu(f"放大镜倍率（当前 {cfg.loupe_zoom:g}x）")
    for mag in (2.0, 4.0, 8.0, 12.0):
        act_mag = QAction(f"{mag:g}x", loupe_mag_sub)
        act_mag.setCheckable(True)
        act_mag.setChecked(abs(cfg.loupe_zoom - mag) < 0.1)
        act_mag.triggered.connect(lambda _c=False, m=mag: win.set_loupe_zoom(m))
        loupe_mag_sub.addAction(act_mag)

    act_pix_hud = QAction(
        _label_with_key("🎯 显示光标像素坐标与颜色值", sm.primary_key_text("view.pixel_hud")),
        view_sub,
    )
    act_pix_hud.setCheckable(True)
    act_pix_hud.setChecked(win.image_view.is_pixel_hud_enabled)
    act_pix_hud.triggered.connect(win.toggle_pixel_hud)
    view_sub.addAction(act_pix_hud)

    act_copy_hex = QAction(
        _label_with_key("🎨 复制光标处 #HEX 颜色值", sm.primary_key_text("view.copy_pixel_hex")),
        view_sub,
    )
    act_copy_hex.setEnabled(has_img)
    act_copy_hex.triggered.connect(win.copy_cursor_pixel_hex)
    view_sub.addAction(act_copy_hex)

    view_sub.addSeparator()

    act_checker = QAction(
        _label_with_key("透明通道棋盘格背景", sm.primary_key_text("view.checkerboard")),
        view_sub,
    )
    act_checker.setCheckable(True)
    act_checker.setChecked(
        win.image_view.transparent_bg_mode == TransparentBgMode.CHECKERBOARD
    )
    act_checker.triggered.connect(lambda checked: win.toggle_checkerboard_background(checked))
    view_sub.addAction(act_checker)

    act_smooth = QAction("平滑抗锯齿缩放", view_sub)
    act_smooth.setCheckable(True)
    act_smooth.setChecked(cfg.smooth_scaling)
    act_smooth.triggered.connect(win.set_smooth_scaling)
    view_sub.addAction(act_smooth)

    theme_sub = view_sub.addMenu("界面主题")
    act_dark = QAction("深色极简主题（默认）", theme_sub)
    act_dark.setCheckable(True)
    act_dark.setChecked(cfg.theme != "light")
    act_dark.triggered.connect(lambda: win.apply_theme("dark"))
    theme_sub.addAction(act_dark)

    act_light = QAction("浅色清爽主题", theme_sub)
    act_light.setCheckable(True)
    act_light.setChecked(cfg.theme == "light")
    act_light.triggered.connect(lambda: win.apply_theme("light"))
    theme_sub.addAction(act_light)

    # ==================== 5. 缩放模式 ====================
    zoom_sub = menu.addMenu("缩放")
    zoom_modes: list[tuple[ZoomMode, str, str]] = [
        (ZoomMode.SHRINK_LARGE, "仅缩小大图（默认）", ""),
        (ZoomMode.FIT_WINDOW, "适应窗口", sm.primary_key_text("zoom.fit")),
        (ZoomMode.FILL_WINDOW, "填满窗口", ""),
        (ZoomMode.FIT_WIDTH, "适应宽度", ""),
        (ZoomMode.FIT_HEIGHT, "适应高度", ""),
        (ZoomMode.ORIGINAL_100, "原始大小 100%", sm.primary_key_text("zoom.original")),
        (ZoomMode.LOCKED, "锁定缩放比例（切图保持）", ""),
    ]
    for zm, zm_label, zm_key in zoom_modes:
        act_zm = QAction(_label_with_key(zm_label, zm_key), zoom_sub)
        act_zm.setCheckable(True)
        act_zm.setChecked(cfg.zoom_mode == zm)
        act_zm.triggered.connect(lambda _c=False, m=zm: win.set_zoom_mode(m))
        zoom_sub.addAction(act_zm)

    zoom_sub.addSeparator()
    act_zin = QAction(_label_with_key("放大", sm.primary_key_text("zoom.in")), zoom_sub)
    act_zin.setEnabled(has_img)
    act_zin.triggered.connect(win.image_view.zoom_in)
    zoom_sub.addAction(act_zin)

    act_zout = QAction(_label_with_key("缩小", sm.primary_key_text("zoom.out")), zoom_sub)
    act_zout.setEnabled(has_img)
    act_zout.triggered.connect(win.image_view.zoom_out)
    zoom_sub.addAction(act_zout)

    wheel_sub = zoom_sub.addMenu("鼠标滚轮行为（Ctrl+滚轮始终缩放）")
    act_w_nav = QAction("切换上一张 / 下一张", wheel_sub)
    act_w_nav.setCheckable(True)
    act_w_nav.setChecked(cfg.wheel_action == WheelAction.NAVIGATE)
    act_w_nav.triggered.connect(lambda: win.set_wheel_action(WheelAction.NAVIGATE))
    wheel_sub.addAction(act_w_nav)

    act_w_zoom = QAction("直接以鼠标位置为中心缩放", wheel_sub)
    act_w_zoom.setCheckable(True)
    act_w_zoom.setChecked(cfg.wheel_action == WheelAction.ZOOM)
    act_w_zoom.triggered.connect(lambda: win.set_wheel_action(WheelAction.ZOOM))
    wheel_sub.addAction(act_w_zoom)

    # ==================== 6. 旋转与翻转 ====================
    rot_sub = menu.addMenu("旋转与翻转（仅改变显示）")
    act_rl = QAction(
        _label_with_key("⟲ 向左旋转 90°", sm.primary_key_text("rotate.left")),
        rot_sub,
    )
    act_rl.setEnabled(has_img)
    act_rl.triggered.connect(win.rotate_left)
    rot_sub.addAction(act_rl)

    act_rr = QAction(
        _label_with_key("⟳ 向右旋转 90°", sm.primary_key_text("rotate.right")),
        rot_sub,
    )
    act_rr.setEnabled(has_img)
    act_rr.triggered.connect(win.rotate_right)
    rot_sub.addAction(act_rr)

    act_r180 = QAction("↻ 旋转 180°", rot_sub)
    act_r180.setEnabled(has_img)
    act_r180.triggered.connect(win.rotate_180)
    rot_sub.addAction(act_r180)

    rot_sub.addSeparator()
    act_fh = QAction(
        _label_with_key("⇆ 水平翻转（左右镜像）", sm.primary_key_text("rotate.flip_h")),
        rot_sub,
    )
    act_fh.setCheckable(True)
    act_fh.setChecked(win.image_view.is_flipped_horizontal)
    act_fh.setEnabled(has_img)
    act_fh.triggered.connect(win.flip_horizontal)
    rot_sub.addAction(act_fh)

    act_fv = QAction(
        _label_with_key("⇅ 垂直翻转（上下镜像）", sm.primary_key_text("rotate.flip_v")),
        rot_sub,
    )
    act_fv.setCheckable(True)
    act_fv.setChecked(win.image_view.is_flipped_vertical)
    act_fv.setEnabled(has_img)
    act_fv.triggered.connect(win.flip_vertical)
    rot_sub.addAction(act_fv)

    rot_sub.addSeparator()
    act_r_reset = QAction("重置旋转与翻转", rot_sub)
    act_r_reset.setEnabled(has_img)
    act_r_reset.triggered.connect(win.reset_orientation)
    rot_sub.addAction(act_r_reset)

    # ==================== 6.5 相机 RAW 显示与洗印选项 ====================
    raw_sub = menu.addMenu("📷 RAW 显示方式")
    is_libraw_mode = cfg.raw_display_mode == RawDisplayMode.LIBRAW

    act_raw_real = QAction("真实 RAW 解码（LibRaw · 默认）", raw_sub)
    act_raw_real.setCheckable(True)
    act_raw_real.setChecked(is_libraw_mode)
    act_raw_real.triggered.connect(
        lambda: win.set_raw_display_mode(RawDisplayMode.LIBRAW)
    )
    raw_sub.addAction(act_raw_real)

    act_raw_emb = QAction("相机内嵌预览（最快 · 带相机风格）", raw_sub)
    act_raw_emb.setCheckable(True)
    act_raw_emb.setChecked(not is_libraw_mode)
    act_raw_emb.triggered.connect(
        lambda: win.set_raw_display_mode(RawDisplayMode.EMBEDDED)
    )
    raw_sub.addAction(act_raw_emb)

    raw_sub.addSeparator()
    act_wb_cam = QAction("白平衡：相机白平衡（默认）", raw_sub)
    act_wb_cam.setCheckable(True)
    act_wb_cam.setChecked(cfg.raw_white_balance == RawWhiteBalance.CAMERA)
    act_wb_cam.setEnabled(is_libraw_mode)
    act_wb_cam.triggered.connect(
        lambda: win.set_raw_white_balance(RawWhiteBalance.CAMERA)
    )
    raw_sub.addAction(act_wb_cam)

    act_wb_auto = QAction("白平衡：自动白平衡", raw_sub)
    act_wb_auto.setCheckable(True)
    act_wb_auto.setChecked(cfg.raw_white_balance == RawWhiteBalance.AUTO)
    act_wb_auto.setEnabled(is_libraw_mode)
    act_wb_auto.triggered.connect(
        lambda: win.set_raw_white_balance(RawWhiteBalance.AUTO)
    )
    raw_sub.addAction(act_wb_auto)

    raw_sub.addSeparator()
    act_raw_ab = QAction("自动亮度（默认开 · 贴近 Windows 照片观感）", raw_sub)
    act_raw_ab.setCheckable(True)
    act_raw_ab.setChecked(cfg.raw_auto_bright)
    act_raw_ab.setEnabled(is_libraw_mode)
    act_raw_ab.triggered.connect(win.set_raw_auto_bright)
    raw_sub.addAction(act_raw_ab)

    raw_sub.addSeparator()
    act_raw_thumb = QAction("缩略图也使用真实解码", raw_sub)
    act_raw_thumb.setCheckable(True)
    act_raw_thumb.setChecked(cfg.raw_thumbnail_use_libraw)
    act_raw_thumb.triggered.connect(win.set_raw_thumbnail_use_libraw)
    raw_sub.addAction(act_raw_thumb)

    # ==================== 7. 排序与循环策略 ====================
    sort_sub = menu.addMenu("排序与边界行为")
    sort_choices: list[tuple[SortField, str]] = [
        (SortField.NAME, "按文件名（自然排序）"),
        (SortField.MTIME, "按修改时间"),
        (SortField.CTIME, "按创建时间"),
        (SortField.SIZE, "按文件大小"),
        (SortField.EXT, "按文件类型"),
        (SortField.RANDOM, "随机排序"),
    ]
    for sf, sf_label in sort_choices:
        act_sf = QAction(sf_label, sort_sub)
        act_sf.setCheckable(True)
        act_sf.setChecked(cfg.sort_field == sf)
        act_sf.triggered.connect(
            lambda _c=False, f=sf: win.apply_sort_from_menu(f, cfg.sort_ascending)
        )
        sort_sub.addAction(act_sf)

    sort_sub.addSeparator()
    act_asc = QAction("↑ 升序排列", sort_sub)
    act_asc.setCheckable(True)
    act_asc.setChecked(cfg.sort_ascending)
    act_asc.triggered.connect(lambda: win.apply_sort_from_menu(cfg.sort_field, True))
    sort_sub.addAction(act_asc)

    act_desc = QAction("↓ 降序排列", sort_sub)
    act_desc.setCheckable(True)
    act_desc.setChecked(not cfg.sort_ascending)
    act_desc.triggered.connect(lambda: win.apply_sort_from_menu(cfg.sort_field, False))
    sort_sub.addAction(act_desc)

    loop_sub = sort_sub.addMenu("到最后一张图片时")
    for lm, lm_lbl in (
        (LoopMode.LOOP, "循环回到第一张"),
        (LoopMode.STOP, "停止在最后一张"),
        (LoopMode.NEXT_FOLDER, "自动跳到下一个文件夹"),
    ):
        act_lm = QAction(lm_lbl, loop_sub)
        act_lm.setCheckable(True)
        act_lm.setChecked(cfg.loop_mode == lm)
        act_lm.triggered.connect(lambda _c=False, m=lm: win.set_loop_mode(m))
        loop_sub.addAction(act_lm)

    # ==================== 8. 面板显隐 ====================
    panel_sub = menu.addMenu("面板显示")
    act_p_tree = QAction(
        _label_with_key("文件目录树", sm.primary_key_text("panel.folder_tree")),
        panel_sub,
    )
    act_p_tree.setCheckable(True)
    act_p_tree.setChecked(win.folder_tree.isVisible())
    act_p_tree.triggered.connect(win.toggle_folder_tree_panel)
    panel_sub.addAction(act_p_tree)

    act_p_right = QAction(
        _label_with_key("右侧面板（播放列表 / 信息）", sm.primary_key_text("panel.playlist")),
        panel_sub,
    )
    act_p_right.setCheckable(True)
    act_p_right.setChecked(win.right_panel.isVisible())
    act_p_right.triggered.connect(win.toggle_playlist_panel)
    panel_sub.addAction(act_p_right)

    act_p_info = QAction(
        _label_with_key("展开并查看 EXIF 图片信息", sm.primary_key_text("panel.info")),
        panel_sub,
    )
    act_p_info.triggered.connect(win.show_exif_info_tab)
    panel_sub.addAction(act_p_info)

    act_p_thumbs = QAction(
        _label_with_key("底部缩略图条", sm.primary_key_text("panel.thumbnails")),
        panel_sub,
    )
    act_p_thumbs.setCheckable(True)
    act_p_thumbs.setChecked(win.thumbnail_strip.isVisible())
    act_p_thumbs.triggered.connect(win.toggle_thumbnail_strip)
    panel_sub.addAction(act_p_thumbs)

    panel_sub.addSeparator()
    act_autohide = QAction("底部控制栏鼠标离开自动隐藏", panel_sub)
    act_autohide.setCheckable(True)
    act_autohide.setChecked(cfg.control_bar_autohide)
    act_autohide.triggered.connect(win.set_control_bar_autohide)
    panel_sub.addAction(act_autohide)

    menu.addSeparator()

    # ==================== 9. 完整轻量文件操作 ====================
    file_sub = menu.addMenu("文件操作")

    act_del = QAction(
        _label_with_key("🗑 删除到回收站", sm.primary_key_text("file.delete")),
        file_sub,
    )
    act_del.setEnabled(has_writable_local_file)
    act_del.triggered.connect(win.delete_current_to_trash)
    file_sub.addAction(act_del)

    act_ren = QAction(
        _label_with_key("✏ 重命名...", sm.primary_key_text("file.rename")),
        file_sub,
    )
    act_ren.setEnabled(has_writable_local_file)
    act_ren.triggered.connect(win.rename_current_file)
    file_sub.addAction(act_ren)

    # 复制到（记住常用目标文件夹）
    copy_to_sub = file_sub.addMenu("📄 复制到")
    copy_to_sub.setEnabled(has_writable_local_file)
    act_copy_browse = QAction(
        _label_with_key("选择目标文件夹...", sm.primary_key_text("file.copy_to")),
        copy_to_sub,
    )
    act_copy_browse.triggered.connect(win.prompt_copy_current_to)
    copy_to_sub.addAction(act_copy_browse)
    if cfg.recent_target_dirs:
        copy_to_sub.addSeparator()
        for raw_td in cfg.recent_target_dirs:
            td = Path(raw_td)
            act_td = QAction(f"📁 {td.name or str(td)}  ({td})", copy_to_sub)
            act_td.triggered.connect(
                lambda _c=False, dest=td: win.copy_or_move_current_to_dir(dest, move=False)
            )
            copy_to_sub.addAction(act_td)

    # 移动到（记住常用目标文件夹）
    move_to_sub = file_sub.addMenu("📦 移动到")
    move_to_sub.setEnabled(has_writable_local_file)
    act_move_browse = QAction(
        _label_with_key("选择目标文件夹...", sm.primary_key_text("file.move_to")),
        move_to_sub,
    )
    act_move_browse.triggered.connect(win.prompt_move_current_to)
    move_to_sub.addAction(act_move_browse)
    if cfg.recent_target_dirs:
        move_to_sub.addSeparator()
        for raw_td in cfg.recent_target_dirs:
            td = Path(raw_td)
            act_td = QAction(f"📁 {td.name or str(td)}  ({td})", move_to_sub)
            act_td.triggered.connect(
                lambda _c=False, dest=td: win.copy_or_move_current_to_dir(dest, move=True)
            )
            move_to_sub.addAction(act_td)

    # 数字快捷键快速分拣槽位 (1~9)
    slots_sub = file_sub.addMenu("⚡ 快速分拣槽位")
    slots_sub.setEnabled(has_writable_local_file)
    for s_idx in range(QUICK_SORT_SLOT_COUNT):
        slot = (
            cfg.quick_sort_slots[s_idx]
            if s_idx < len(cfg.quick_sort_slots)
            else None
        )
        key_txt = sm.primary_key_text(f"sort_slot.{s_idx + 1}")
        if slot and slot.folder:
            op_word = "移动到" if slot.action == "move" else "复制到"
            folder_name = Path(slot.folder).name or slot.folder
            slot_lbl = f"[{s_idx + 1}] {op_word}: {folder_name}"
        else:
            slot_lbl = f"[{s_idx + 1}] （点击选择分拣目录并执行）"
        act_slot = QAction(_label_with_key(slot_lbl, key_txt), slots_sub)
        act_slot.triggered.connect(
            lambda _c=False, idx=s_idx: win.trigger_quick_sort_slot(idx)
        )
        slots_sub.addAction(act_slot)
    slots_sub.addSeparator()
    act_cfg_slots = QAction("⚙ 管理快速分拣目录与模式...", slots_sub)
    act_cfg_slots.triggered.connect(lambda: win.open_settings_dialog(initial_tab=1))
    slots_sub.addAction(act_cfg_slots)

    file_sub.addSeparator()
    act_copy_img = QAction(
        _label_with_key("📋 复制图片到剪贴板", sm.primary_key_text("file.copy_image")),
        file_sub,
    )
    act_copy_img.setEnabled(has_img)
    act_copy_img.triggered.connect(win.copy_current_image_to_clipboard)
    file_sub.addAction(act_copy_img)

    act_copy_path = QAction(
        _label_with_key("🔗 复制文件路径", sm.primary_key_text("file.copy_path")),
        file_sub,
    )
    act_copy_path.setEnabled(has_file)
    act_copy_path.triggered.connect(win.copy_current_path_to_clipboard)
    file_sub.addAction(act_copy_path)

    act_save_rot = QAction(
        _label_with_key(
            "💾 将旋转/翻转后的视图另存为...",
            sm.primary_key_text("file.save_rotated_as"),
        ),
        file_sub,
    )
    act_save_rot.setEnabled(has_img and has_file)
    act_save_rot.triggered.connect(win.prompt_save_rotated_view_as)
    file_sub.addAction(act_save_rot)

    file_sub.addSeparator()
    act_explorer = QAction("📂 在资源管理器中显示", file_sub)
    act_explorer.setEnabled(has_file)
    act_explorer.triggered.connect(win.reveal_current_in_explorer)
    file_sub.addAction(act_explorer)

    ext_open_sub = file_sub.addMenu("🚀 用其他程序打开")
    ext_open_sub.setEnabled(has_writable_local_file)
    act_open_def = QAction("使用系统默认关联程序打开", ext_open_sub)
    act_open_def.triggered.connect(win.open_current_with_default_app)
    ext_open_sub.addAction(act_open_def)

    act_open_picker = QAction("选择其他应用程序 (打开方式)...", ext_open_sub)
    act_open_picker.triggered.connect(win.open_current_with_app_picker)
    ext_open_sub.addAction(act_open_picker)

    act_wallpaper = QAction("🖼 设为桌面壁纸", file_sub)
    act_wallpaper.setEnabled(has_img and has_file)
    act_wallpaper.triggered.connect(win.set_current_as_wallpaper)
    file_sub.addAction(act_wallpaper)

    menu.addSeparator()

    # ==================== 10. 设置、关于与退出 ====================
    act_settings = QAction(
        _label_with_key("⚙ 设置...", sm.all_keys_display_text("app.settings")),
        menu,
    )
    act_settings.triggered.connect(lambda: win.open_settings_dialog(initial_tab=0))
    menu.addAction(act_settings)

    act_about = QAction("关于 KanTu 看图器...", menu)
    act_about.triggered.connect(win.show_about_dialog)
    menu.addAction(act_about)

    act_exit = QAction(
        _label_with_key("退出", sm.primary_key_text("view.exit_or_close")),
        menu,
    )
    act_exit.triggered.connect(win.close)
    menu.addAction(act_exit)

    return menu
