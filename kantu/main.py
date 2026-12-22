"""KanTu（看图器）应用程序主入口。

支持启动方式：
1. `python -m kantu.main`
2. `python kantu/main.py [图片或文件夹路径]`
支持基于 `QLocalServer` 命名管道的单实例运行（开启时新进程自动将目标图片转发给已运行的窗口并秒退）。
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

if __package__ is None or __package__ == "":
    _PROJECT_ROOT = Path(__file__).resolve().parent.parent
    if str(_PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(_PROJECT_ROOT))

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from kantu import (
    __app_display_name__,
    __app_name__,
    __version__,
    get_package_resource_path,
)
from kantu.app.config import ConfigManager
from kantu.app.single_instance import try_forward_to_running_instance
from kantu.ui.main_window import MainWindow


def parse_cli_args(argv: Sequence[str]) -> argparse.Namespace:
    """解析命令行参数（自动兼容 Qt 平台参数与 `python -m kantu.main` 调用方式）。"""
    parser = argparse.ArgumentParser(
        prog=__app_name__,
        description=f"{__app_display_name__} v{__version__} — 类 PotPlayer 本地图片查看器",
    )
    parser.add_argument(
        "path",
        nargs="?",
        default=None,
        help="启动时直接打开的图片文件或文件夹路径",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="自定义配置文件路径（默认使用 %%APPDATA%%\\KanTu\\config.json）",
    )
    parser.add_argument(
        "--new-instance",
        action="store_true",
        help="强制以独立新窗口运行，跳过单实例转发检查",
    )
    parser.add_argument(
        "--verify-bundle",
        default=None,
        help=argparse.SUPPRESS,
    )
    known_args, _ = parser.parse_known_args(list(argv))
    return known_args


def _run_bundle_self_verification(report_path: Path) -> int:
    """在打包后的独立 exe 内部自检全部解码插件（JPG/PNG/GIF/WebP/HEIC/RW2）、Qt 插件、主题与图标。"""
    from PIL import Image
    from PySide6.QtGui import QImageReader

    from kantu.app.i18n import Translator
    from kantu.core.image_loader import (
        HEIF_AVAILABLE,
        RAWPY_AVAILABLE,
        _numpy_rgb_to_qimage,
        decode_image_file,
    )

    checks: dict[str, Any] = {}
    errors: list[str] = []

    # 1. 检查静态资源（QSS 主题、应用图标、多语言词条）
    for qss_name in ("dark.qss", "light.qss"):
        p = get_package_resource_path("ui", "theme", qss_name)
        ok = p.is_file() and p.stat().st_size > 100
        checks[f"theme:{qss_name}"] = ok
        if not ok:
            errors.append(f"Missing theme resource: {p}")

    ico_path = get_package_resource_path("resources", "icons", "kantu.ico")
    ico_ok = ico_path.is_file() and not QIcon(str(ico_path)).isNull()
    checks["resource:kantu.ico"] = ico_ok
    if not ico_ok:
        errors.append(f"Invalid or missing icon: {ico_path}")

    tr_zh = Translator("zh_CN")
    tr_en = Translator("en_US")
    i18n_ok = ("看图" in tr_zh.tr("app.title")) and ("Viewer" in tr_en.tr("app.title"))
    checks["resource:i18n"] = i18n_ok
    if not i18n_ok:
        errors.append("i18n Translator check failed")

    # 2. 检查 Qt ImageFormats 插件（JPG/PNG/GIF/WebP/TIFF/ICO/SVG）
    qt_fmts = {
        bytes(b).decode("ascii", errors="ignore").lower()
        for b in QImageReader.supportedImageFormats()
    }
    for req_fmt in ("jpeg", "png", "gif", "webp", "tiff", "ico", "svg"):
        ok = req_fmt in qt_fmts
        checks[f"qt_plugin:{req_fmt}"] = ok
        if not ok:
            errors.append(f"Missing Qt imageformat plugin: {req_fmt}")

    # 3. 端到端实测解码 JPG、PNG、动图 GIF、WebP、HEIC/AVIF 及 RW2(rawpy+LibRaw+numpy)
    with tempfile.TemporaryDirectory(prefix="kantu_verify_") as tmp_dir:
        tmp = Path(tmp_dir)

        jpg_f = tmp / "t.jpg"
        Image.new("RGB", (48, 32), (210, 60, 40)).save(jpg_f, format="JPEG")
        dec_jpg = decode_image_file(jpg_f)
        checks["decode:jpg"] = dec_jpg.is_valid and dec_jpg.original_width == 48
        if not checks["decode:jpg"]:
            errors.append(f"JPG decode failed: {dec_jpg.error}")

        png_f = tmp / "t.png"
        Image.new("RGBA", (32, 48), (40, 180, 90, 128)).save(png_f, format="PNG")
        dec_png = decode_image_file(png_f)
        checks["decode:png"] = dec_png.is_valid and dec_png.image.hasAlphaChannel()
        if not checks["decode:png"]:
            errors.append(f"PNG decode failed: {dec_png.error}")

        gif_f = tmp / "t.gif"
        f1 = Image.new("RGB", (24, 24), (255, 0, 0))
        f2 = Image.new("RGB", (24, 24), (0, 255, 0))
        f1.save(gif_f, format="GIF", save_all=True, append_images=[f2], duration=80, loop=0)
        dec_gif = decode_image_file(gif_f)
        checks["decode:gif"] = dec_gif.is_valid and dec_gif.is_animated and dec_gif.frame_count == 2
        if not checks["decode:gif"]:
            errors.append(f"GIF decode failed: {dec_gif.error}")

        webp_f = tmp / "t.webp"
        Image.new("RGB", (40, 40), (30, 120, 240)).save(webp_f, format="WEBP")
        dec_webp = decode_image_file(webp_f)
        checks["decode:webp"] = dec_webp.is_valid and dec_webp.original_width == 40
        if not checks["decode:webp"]:
            errors.append(f"WebP decode failed: {dec_webp.error}")

        checks["plugin:pillow_heif"] = HEIF_AVAILABLE
        if not HEIF_AVAILABLE:
            errors.append("pillow_heif plugin is not available in bundle")
        else:
            try:
                heic_f = tmp / "t.heic"
                try:
                    Image.new("RGB", (48, 36), (180, 90, 220)).save(heic_f, format="HEIF")
                except Exception:
                    heic_f = tmp / "t.avif"
                    Image.new("RGB", (48, 36), (180, 90, 220)).save(heic_f, format="AVIF")
                dec_heic = decode_image_file(heic_f)
                checks["decode:heic"] = dec_heic.is_valid and dec_heic.original_width == 48
                if not checks["decode:heic"]:
                    errors.append(f"HEIC/AVIF decode failed: {dec_heic.error}")
            except Exception as exc:
                checks["decode:heic"] = False
                errors.append(f"HEIC/AVIF exception: {exc}")

        checks["plugin:rawpy"] = RAWPY_AVAILABLE
        if not RAWPY_AVAILABLE:
            errors.append("rawpy plugin is not available in bundle")
        else:
            try:
                import numpy as np
                import rawpy  # type: ignore[import-not-found]

                # 验证 LibRaw 原生 C++ 动态库加载、枚举常量与 numpy->QImage 转换管线
                raw_inst = rawpy.RawPy()
                raw_inst.close()
                arr = np.full((24, 36, 3), (65, 145, 115), dtype=np.uint8)
                qimg = _numpy_rgb_to_qimage(arr)
                rw2_ok = (
                    not qimg.isNull()
                    and qimg.width() == 36
                    and qimg.height() == 24
                    and hasattr(rawpy.ColorSpace, "sRGB")
                    and hasattr(rawpy.DemosaicAlgorithm, "AHD")
                )
                checks["decode:rw2_libraw"] = rw2_ok
                if not rw2_ok:
                    errors.append("RW2 LibRaw / numpy pipeline check failed")
            except Exception as exc:
                checks["decode:rw2_libraw"] = False
                errors.append(f"rawpy / LibRaw native DLL check failed: {exc}")

    overall_ok = len(errors) == 0
    payload = {
        "ok": overall_ok,
        "version": __version__,
        "frozen": bool(getattr(sys, "frozen", False)),
        "executable": sys.executable,
        "checks": checks,
        "errors": errors,
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if overall_ok else 1


def run_app(argv: Sequence[str] | None = None) -> int:
    """初始化 Qt 应用、处理单实例转发并启动主事件循环。"""
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    args = parse_cli_args(raw_argv)

    app = QApplication.instance()
    if app is None:
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
        app = QApplication(sys.argv)
    assert isinstance(app, QApplication)
    app.setApplicationName(__app_name__)
    app.setApplicationDisplayName(__app_display_name__)
    app.setApplicationVersion(__version__)
    ico_file = get_package_resource_path("resources", "icons", "kantu.ico")
    if ico_file.is_file():
        app.setWindowIcon(QIcon(str(ico_file)))

    if args.verify_bundle:
        return _run_bundle_self_verification(Path(args.verify_bundle).expanduser())

    custom_cfg_path = Path(args.config).expanduser() if args.config else None
    config_mgr = ConfigManager(config_path=custom_cfg_path)
    cfg = config_mgr.load()

    # 单实例检查：若已存在运行中的主实例，将命令行目标路径转发给它并直接退出
    if cfg.single_instance and not args.new_instance:
        if try_forward_to_running_instance(target_path=args.path):
            return 0

    window = MainWindow(config_manager=config_mgr)
    window.sync_single_instance_server()
    window.show()

    if args.path:
        target_path = Path(args.path)
        QTimer.singleShot(0, lambda: window.open_path(target_path))

    return app.exec()


def main() -> None:
    """标准 CLI 入口函数。"""
    raise SystemExit(run_app())


if __name__ == "__main__":
    main()
